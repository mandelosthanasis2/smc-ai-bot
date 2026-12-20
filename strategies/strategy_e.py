"""
strategy_e.py — Strategy E: Trend Breakout 4H (Turtle-style)  ·  PAPER only
═══════════════════════════════════════════════════════════════════════════
Αυτόνομη στρατηγική (scheduled scan), με dependency injection όπως οι A/B/CM.
Ίδιοι κανόνες με το Pine script "Trend Breakout" που δοκιμάστηκε στο TradingView.

ΦΙΛΟΣΟΦΙΑ: ακολούθηση τάσης. Μπαίνει όταν η τιμή σπάει το εύρος των 20
  προηγούμενων κεριών προς την κατεύθυνση της τάσης, και μένει μέσα όσο κρατάει
  η κίνηση. Χωρίς στόχο: βγαίνει μόνο με το αντίθετο σπάσιμο 10 κεριών ή με stop.

Κανόνες (σε ΚΛΕΙΣΤΑ κεριά 4H, ποτέ στο ανοιχτό):
  • Τάση:    close > EMA200 → μόνο LONG · close < EMA200 → μόνο SHORT
  • Είσοδος: LONG  αν close > highest(high) των 20 ΠΡΟΗΓΟΥΜΕΝΩΝ κεριών
             SHORT αν close < lowest(low)  των 20 ΠΡΟΗΓΟΥΜΕΝΩΝ κεριών
             Τιμή εισόδου (paper) = το close του κεριού-σήματος.
  • Stop:    2 × ATR(20) από την είσοδο (ATR με εξομάλυνση Wilder, = ta.atr).
             Ενεργό από το ΕΠΟΜΕΝΟ κερί. Αν το κερί ανοίξει πέρα από το stop
             (gap), γεμίζει στο open (όπως ο TradingView).
  • Έξοδος:  LONG  όταν close < lowest(low)  των 10 προηγούμενων κεριών
             SHORT όταν close > highest(high) των 10 προηγούμενων κεριών
             Στο κερί της εξόδου ΔΕΝ ανοίγει νέα θέση (όπως στο Pine).
             Μετά από stop, νέα είσοδος επιτρέπεται στο ίδιο κερί (όπως στο Pine).
  • Μέγεθος: balance × risk ÷ απόσταση stop (deps["calc_qty"]).
  • Πολλά σύμβολα, μία θέση ανά σύμβολο, κοινό balance.

Η συνάρτηση step() είναι ΚΑΘΑΡΗ και τη χρησιμοποιούν ΚΑΙ το live loop ΚΑΙ το
tools/backtest_strategy_e.py, ώστε backtest και bot να βγάζουν τα ίδια trades.

LIVE: ΔΕΝ υπάρχει live path. Το module δεν καλεί ποτέ συνάρτηση που στέλνει
εντολή στο exchange· όλα τα trades είναι paper μέχρι να γραφτεί και να
ελεγχθεί ξεχωριστό live κομμάτι.
"""

import contextlib
import logging
import time
from datetime import datetime, timezone

log = logging.getLogger(__name__)

_NULL = contextlib.nullcontext()

# ── Configuration ─────────────────────────────────────────────
CONFIG = {
    "granularity":       "4H",
    "bar_ms":            4 * 3600 * 1000,
    "entry_len":         20,      # breakout εισόδου (κεριά)
    "exit_len":          10,      # breakout εξόδου (κεριά)
    "ema_len":           200,     # φίλτρο τάσης
    "atr_len":           20,      # ATR (Wilder)
    "atr_mult":          2.0,     # αρχικό stop = 2 × ATR
    "candle_limit":      1000,    # κεριά που κατεβάζουμε (warm-up EMA200)
    "entry_max_delay_s": 15 * 60, # νέα είσοδος μόνο αν το κερί έκλεισε πριν ≤15'
}

DEFAULT_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")


# ═══════════════════════════════════════════════════════════════
# ΚΑΘΑΡΕΣ ΣΥΝΑΡΤΗΣΕΙΣ (ίδιες για live και backtest)
# ═══════════════════════════════════════════════════════════════

def ema_series(values, length):
    """EMA όπως το ta.ema του Pine: alpha = 2/(n+1), ξεκινά από την 1η τιμή."""
    out = []
    alpha = 2.0 / (length + 1)
    prev = None
    for v in values:
        prev = v if prev is None else alpha * v + (1 - alpha) * prev
        out.append(prev)
    return out


def atr_series(bars, length):
    """ATR όπως το ta.atr του Pine: RMA (Wilder) του true range, με seed το SMA
    των πρώτων `length` τιμών. Πριν από αυτό → None."""
    trs = []
    for i, b in enumerate(bars):
        if i == 0:
            trs.append(b["high"] - b["low"])
        else:
            pc = bars[i - 1]["close"]
            trs.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
    out = []
    prev = None
    for i, tr in enumerate(trs):
        if i < length - 1:
            out.append(None)
        elif i == length - 1:
            prev = sum(trs[:length]) / length
            out.append(prev)
        else:
            prev = (prev * (length - 1) + tr) / length
            out.append(prev)
    return out


def _prev_extreme(bars, i, n, key, fn):
    """max/min του `key` στα n κεριά ΠΡΙΝ από το i (χωρίς το i). None αν λείπουν."""
    if i < n:
        return None
    return fn(b[key] for b in bars[i - n:i])


def compute_indicators(bars, cfg=None):
    """Υπολογίζει όλους τους δείκτες για κάθε κερί. → dict από λίστες."""
    cfg = cfg or CONFIG
    closes = [b["close"] for b in bars]
    ema = ema_series(closes, cfg["ema_len"])
    atr = atr_series(bars, cfg["atr_len"])
    n = len(bars)
    return {
        "ema":     ema,
        "atr":     atr,
        "hi_entry": [_prev_extreme(bars, i, cfg["entry_len"], "high", max) for i in range(n)],
        "lo_entry": [_prev_extreme(bars, i, cfg["entry_len"], "low",  min) for i in range(n)],
        "hi_exit":  [_prev_extreme(bars, i, cfg["exit_len"],  "high", max) for i in range(n)],
        "lo_exit":  [_prev_extreme(bars, i, cfg["exit_len"],  "low",  min) for i in range(n)],
    }


def step(position, bars, ind, i, cfg=None):
    """
    Επεξεργάζεται το ΚΛΕΙΣΤΟ κερί bars[i]. Καθαρή συνάρτηση.

    position: None ή dict με τουλάχιστον {"type", "sl", "bar"} (bar = open time
              του κεριού-σήματος της εισόδου).
    → (events, position_after)
      events: λίστα από dicts
        {"kind": "stop",  "price": ..}                 stop χτύπησε μέσα στο κερί
        {"kind": "exit",  "price": ..}                 έξοδος 10 κεριών στο close
        {"kind": "enter", "side": "LONG"|"SHORT", "price": close, "sl": .., "atr": ..}
    Η νέα θέση (μετά από enter) ΔΕΝ περιέχει qty — το μέγεθος το βάζει ο caller.
    """
    cfg = cfg or CONFIG
    b = bars[i]
    events = []
    blocked = False

    # 1) Διαχείριση ανοιχτής θέσης — μόνο σε κεριά ΜΕΤΑ το κερί εισόδου
    if position is not None and b["time"] > position["bar"]:
        sl = position["sl"]
        if position["type"] == "LONG":
            if b["low"] <= sl:
                events.append({"kind": "stop", "price": min(b["open"], sl)})
                position = None
            elif ind["lo_exit"][i] is not None and b["close"] < ind["lo_exit"][i]:
                events.append({"kind": "exit", "price": b["close"]})
                position = None
                blocked = True
        else:
            if b["high"] >= sl:
                events.append({"kind": "stop", "price": max(b["open"], sl)})
                position = None
            elif ind["hi_exit"][i] is not None and b["close"] > ind["hi_exit"][i]:
                events.append({"kind": "exit", "price": b["close"]})
                position = None
                blocked = True

    # 2) Νέα είσοδος (μόνο αν δεν υπάρχει θέση και δεν βγήκαμε με κανάλι τώρα)
    if position is None and not blocked and i >= cfg["ema_len"]:
        ema = ind["ema"][i]; atr = ind["atr"][i]
        hi = ind["hi_entry"][i]; lo = ind["lo_entry"][i]
        if atr and hi is not None and lo is not None:
            side = None
            if b["close"] > hi and b["close"] > ema:
                side = "LONG"
            elif b["close"] < lo and b["close"] < ema:
                side = "SHORT"
            if side:
                dist = cfg["atr_mult"] * atr
                sl = b["close"] - dist if side == "LONG" else b["close"] + dist
                events.append({"kind": "enter", "side": side, "price": b["close"],
                               "sl": sl, "atr": atr})
                position = {"type": side, "entry": b["close"], "sl": sl, "bar": b["time"]}

    return events, position


def stop_hit(position, price):
    """True αν η τρέχουσα τιμή έχει περάσει το stop."""
    if position["type"] == "LONG":
        return price <= position["sl"]
    return price >= position["sl"]


def result_for(position, exit_price):
    gross_dir = (exit_price - position["entry"]) if position["type"] == "LONG" \
        else (position["entry"] - exit_price)
    return "WIN" if gross_dir > 0 else "LOSS"


# ═══════════════════════════════════════════════════════════════
# LIVE LOOP (paper)
# ═══════════════════════════════════════════════════════════════

def _ensure(state, symbols):
    if not isinstance(state.get("positions"), list):
        state["positions"] = [state["position"]] if state.get("position") else []
    if not isinstance(state.get("last_bar"), dict):
        state["last_bar"] = {}
    if not isinstance(state.get("symbols_status"), dict):
        state["symbols_status"] = {}
    for s in symbols:
        state["symbols_status"].setdefault(s, {"text": "Αναμονή για κλείσιμο 4H", "time": ""})


def _pos_for(state, symbol):
    for p in state["positions"]:
        if p.get("symbol") == symbol:
            return p
    return None


def _mirror(state):
    state["position"] = state["positions"][0] if state["positions"] else None


def _fmt(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _close(deps, state, pos, price, reason):
    """Κλείνει μία θέση μέσω deps["finalize"] (που την αφαιρεί από positions)."""
    result = result_for(pos, price)
    note = f"{pos['symbol']} · {reason}"
    deps["finalize"](price, result, note, pos)
    with deps.get("lock") or _NULL:
        if pos in state["positions"]:          # αν το finalize δεν την αφαίρεσε
            state["positions"].remove(pos)
        _mirror(state)
    log.info(f"[E] {note} @ {price} → {result}")


def check_stops(deps, state):
    """Κάθε κύκλο (~30s): stop από την τρέχουσα τιμή για κάθε ανοιχτή θέση."""
    for pos in list(state.get("positions") or []):
        try:
            price = deps["fetch_price"](pos["symbol"])
        except Exception as e:  # noqa: BLE001 — ένα σύμβολο δεν σταματά τα άλλα
            log.warning(f"[E] price error {pos.get('symbol')}: {e}")
            continue
        if not price:
            continue
        if stop_hit(pos, price):
            # Paper: γεμίζει στην τρέχουσα τιμή (ίδια ή χειρότερη από το stop).
            _close(deps, state, pos, price, "STOP LOSS")


def process_symbol(deps, state, symbol, now_s, cfg=None):
    """Επεξεργάζεται τα νέα κλειστά κεριά 4H ενός συμβόλου (αν υπάρχουν)."""
    cfg = cfg or CONFIG
    bar_ms = cfg["bar_ms"]
    now_ms = int(now_s * 1000)
    cur_open = (now_ms // bar_ms) * bar_ms
    last_closed = cur_open - bar_ms

    pos = _pos_for(state, symbol)
    done = state["last_bar"].get(symbol)
    if pos is not None:
        done = max(done or 0, pos.get("last_checked_bar") or pos["bar"])
    if done is not None and done >= last_closed:
        return                                  # τίποτα καινούριο

    bars = deps["fetch_candles"](symbol, cfg["granularity"], cfg["candle_limit"])
    bars = [b for b in (bars or []) if b["time"] < cur_open]   # ΜΟΝΟ κλειστά
    if not bars or bars[-1]["time"] != last_closed:
        return                                  # το exchange δεν έδωσε ακόμα το κερί — ξανά σε 30s
    if len(bars) < cfg["ema_len"] + 1:
        log.warning(f"[E] {symbol}: λίγα κεριά ({len(bars)})")
        return

    ind = compute_indicators(bars, cfg)
    last_i = len(bars) - 1

    # Ποια κεριά επεξεργαζόμαστε: για ανοιχτή θέση ΟΛΑ μετά το τελευταίο ελεγμένο
    # (αν το bot ήταν κάτω, δεν χάνουμε stop/έξοδο). Για είσοδο μόνο το τελευταίο.
    start = last_i
    if pos is not None:
        for j in range(last_i, -1, -1):
            if bars[j]["time"] <= done:
                start = j + 1
                break
        else:
            start = 0
    start = min(start, last_i)

    delay_s = now_s - (last_closed + bar_ms) / 1000
    skipped = False
    for j in range(start, last_i + 1):
        events, _ = step(pos, bars, ind, j, cfg)
        for ev in events:
            if ev["kind"] in ("stop", "exit") and pos is not None:
                _close(deps, state, pos, ev["price"],
                       "STOP LOSS" if ev["kind"] == "stop" else "EXIT 10")
                pos = None
            elif ev["kind"] == "enter":
                if j != last_i:
                    continue                   # παλιό κερί (catch-up) — όχι είσοδος
                if delay_s > cfg["entry_max_delay_s"]:
                    log.info(f"[E] {symbol}: σήμα {ev['side']} αλλά το κερί έκλεισε πριν "
                             f"{int(delay_s // 60)}' — παράλειψη (stale)")
                    _status(state, symbol, f"Σήμα {ev['side']} παραλείφθηκε (καθυστέρηση)")
                    skipped = True
                    continue
                pos = _open(deps, state, symbol, ev, bars[j]["time"])
        if pos is not None:
            pos["last_checked_bar"] = bars[j]["time"]

    with deps.get("lock") or _NULL:
        state["last_bar"][symbol] = last_closed
    b = bars[last_i]
    if pos is not None:
        ex = ind["lo_exit"][last_i] if pos["type"] == "LONG" else ind["hi_exit"][last_i]
        _status(state, symbol, f"{pos['type']} ανοιχτό · stop {pos['sl']:g} · έξοδος αν κλείσει "
                               f"{'κάτω' if pos['type'] == 'LONG' else 'πάνω'} από {ex:g}")
    elif not skipped:
        trend = "πάνω" if b["close"] > ind["ema"][last_i] else "κάτω"
        _status(state, symbol, f"Χωρίς θέση · τιμή {trend} από EMA200 · "
                               f"long > {ind['hi_entry'][last_i]:g} · short < {ind['lo_entry'][last_i]:g}")


def _status(state, symbol, text):
    state["symbols_status"][symbol] = {
        "text": text, "time": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
    }


def _open(deps, state, symbol, ev, bar_time):
    entry, sl = ev["price"], ev["sl"]
    qty = deps["calc_qty"](state["balance"], deps["risk_per_trade"], entry, sl)
    pos = {
        "type": ev["side"], "symbol": symbol, "entry": entry, "sl": sl, "qty": qty,
        "atr": round(ev["atr"], 6), "bar": bar_time, "last_checked_bar": bar_time,
        "time": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "signal_bar": _fmt(bar_time),
    }
    with deps.get("lock") or _NULL:
        state["positions"].append(pos)
        _mirror(state)
        state["last_signal"] = f"{symbol} {ev['side']} @ {entry:g}"
        state["last_signal_time"] = pos["time"]
    _status(state, symbol, f"{ev['side']} ανοιχτό · stop {sl:g}")
    risk_usd = abs(entry - sl) * qty
    deps["send_telegram"](
        f"{'🟢' if ev['side']=='LONG' else '🔴'} <b>[E] {symbol} {ev['side']}</b> (paper)\n"
        f"Entry: {entry:g}\nStop: {sl:g}\nQty: {qty}\nΡίσκο: ${risk_usd:,.2f}\n"
        f"Έξοδος: όταν κλείσει 4H {'κάτω από το χαμηλό' if ev['side']=='LONG' else 'πάνω από το υψηλό'} 10 κεριών"
    )
    log.info(f"[E] OPEN {symbol} {ev['side']} @ {entry} sl={sl} qty={qty}")
    deps["save_state"]()
    return pos


def on_tick(deps, state, now_s=None):
    """Καλείται από το scheduler κάθε ~30s."""
    symbols = deps.get("symbols") or DEFAULT_SYMBOLS
    now_s = now_s if now_s is not None else time.time()
    _ensure(state, symbols)
    check_stops(deps, state)
    for sym in symbols:
        try:
            process_symbol(deps, state, sym, now_s)
        except Exception as e:  # noqa: BLE001 — ένα σύμβολο δεν ρίχνει τα άλλα
            log.error(f"[E] {sym} error: {e}")
            with deps.get("lock") or _NULL:
                state.setdefault("errors", []).append(f"{sym} {str(e)[:70]}")
                state["errors"] = state["errors"][-10:]
