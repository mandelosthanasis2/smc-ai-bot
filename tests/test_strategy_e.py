"""
tests/test_strategy_e.py
════════════════════════
Strategy E (Trend Breakout 4H, Turtle-style). Ελέγχει:
  • δείκτες ίδιους με το Pine (EMA seed από 1η τιμή, ATR = Wilder με SMA seed)
  • είσοδο/stop/έξοδο της καθαρής step()
  • το live loop: μόνο κλειστά κεριά, μία επεξεργασία ανά κερί, stale skip,
    catch-up μετά από downtime, stops από ticker
  • ότι bot (on_tick κερί-κερί) και backtest βγάζουν ΤΑ ΙΔΙΑ trades
"""

import random

import pytest

from strategies import strategy_e as E
from tools.backtest_strategy_e import run_backtest

BAR = E.CONFIG["bar_ms"]
T0 = 1_700_000_000_000 // BAR * BAR        # ευθυγραμμισμένο σε 4H


def make_bars(closes, spread=1.0, t0=T0):
    bars, prev = [], closes[0]
    for i, c in enumerate(closes):
        o = prev
        bars.append({"time": t0 + i * BAR, "open": o, "high": max(o, c) + spread,
                     "low": min(o, c) - spread, "close": c})
        prev = c
    return bars


# ── δείκτες ────────────────────────────────────────────────────────────────

def test_ema_matches_pine_recursion():
    vals = [10, 11, 12, 13, 14]
    out = E.ema_series(vals, 3)
    a = 2 / 4
    exp = [10]
    for v in vals[1:]:
        exp.append(a * v + (1 - a) * exp[-1])
    assert out == pytest.approx(exp)


def test_atr_is_wilder_with_sma_seed():
    bars = make_bars([100, 102, 101, 105, 103, 104])
    n = 3
    trs = [bars[0]["high"] - bars[0]["low"]]
    for i in range(1, len(bars)):
        pc = bars[i - 1]["close"]
        b = bars[i]
        trs.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
    atr = E.atr_series(bars, n)
    assert atr[:2] == [None, None]
    assert atr[2] == pytest.approx(sum(trs[:3]) / 3)
    assert atr[3] == pytest.approx((atr[2] * 2 + trs[3]) / 3)


def test_channels_exclude_current_bar():
    bars = make_bars([100] * 25 + [200])
    ind = E.compute_indicators(bars)
    assert ind["hi_entry"][25] == pytest.approx(101)   # το 200 ΔΕΝ μετράει
    assert ind["hi_entry"][24] == pytest.approx(101)


# ── step() ─────────────────────────────────────────────────────────────────

def _uptrend_then_breakout():
    closes = [100 + i * 0.5 for i in range(230)]          # ανοδική, πάνω από EMA
    closes += [closes[-1] - 3] * 25                       # μικρό range
    closes += [closes[-1] + 20]                           # breakout
    return make_bars(closes)


def test_long_entry_on_breakout_above_ema():
    bars = _uptrend_then_breakout()
    ind = E.compute_indicators(bars)
    i = len(bars) - 1
    events, pos = E.step(None, bars, ind, i)
    assert [e["kind"] for e in events] == ["enter"]
    ev = events[0]
    assert ev["side"] == "LONG" and ev["price"] == bars[i]["close"]
    assert ev["sl"] == pytest.approx(bars[i]["close"] - 2 * ind["atr"][i])
    assert pos["bar"] == bars[i]["time"]


def test_no_long_below_ema():
    closes = [300 - i for i in range(230)]                # πτωτική
    closes += [closes[-1]] * 25 + [closes[-1] + 5]        # σπάει το range αλλά κάτω από EMA
    bars = make_bars(closes)
    ind = E.compute_indicators(bars)
    i = len(bars) - 1
    assert bars[i]["close"] < ind["ema"][i]
    events, pos = E.step(None, bars, ind, i)
    assert not any(e["kind"] == "enter" and e["side"] == "LONG" for e in events)


def test_stop_not_checked_on_entry_bar():
    bars = make_bars([100] * 230)
    ind = E.compute_indicators(bars)
    pos = {"type": "LONG", "entry": 100, "sl": 150, "bar": bars[-1]["time"]}
    events, after = E.step(pos, bars, ind, len(bars) - 1)
    assert events == [] and after is pos


def test_stop_fills_at_stop_or_gap_open():
    bars = make_bars([100] * 230)
    ind = E.compute_indicators(bars)
    pos = {"type": "LONG", "entry": 100, "sl": 99.5, "bar": bars[-2]["time"]}
    events, after = E.step(pos, bars, ind, len(bars) - 1)
    assert events[0] == {"kind": "stop", "price": 99.5} and after is None
    bars[-1]["open"] = 90; bars[-1]["low"] = 89
    events, _ = E.step(pos, bars, ind, len(bars) - 1)
    assert events[0]["price"] == 90                        # gap → γεμίζει στο open


def test_channel_exit_blocks_reentry_same_bar():
    closes = [300 - i for i in range(230)] + [70] * 15 + [40]   # πτωτική, σπάει τα πάντα
    bars = make_bars(closes, spread=0.1)
    ind = E.compute_indicators(bars)
    i = len(bars) - 1
    pos = {"type": "LONG", "entry": 80, "sl": 10, "bar": bars[i - 1]["time"]}
    events, after = E.step(pos, bars, ind, i)
    kinds = [e["kind"] for e in events]
    assert kinds == ["exit"]                               # ΟΧΙ short στο ίδιο κερί
    assert after is None


# ── live loop ──────────────────────────────────────────────────────────────

class Deps:
    def __init__(self, state, series, price=None):
        self.state = state
        self.series = series            # symbol → λίστα κεριών (μπορεί να περιέχει και ανοιχτό)
        self.price = price or {}
        self.fetches = 0
        self.finals = []
        self.tg = []

    def as_dict(self, symbols):
        return {
            "fetch_candles": self.fetch_candles, "fetch_price": lambda s: self.price.get(s, 0.0),
            "calc_qty": lambda bal, risk, e, sl: round(bal * risk / abs(e - sl), 6),
            "finalize": self.finalize, "send_telegram": self.tg.append,
            "save_state": lambda: None, "risk_per_trade": 0.01, "symbols": symbols,
        }

    def fetch_candles(self, symbol, gran, limit):
        self.fetches += 1
        return list(self.series[symbol])

    def finalize(self, price, result, note="", pos=None):
        d = 1 if pos["type"] == "LONG" else -1
        pnl = (price - pos["entry"]) * d * pos["qty"]
        self.state["balance"] += pnl
        self.finals.append({"price": price, "result": result, "note": note,
                            "symbol": pos["symbol"], "type": pos["type"]})
        self.state["positions"].remove(pos)


def _state():
    return {"position": None, "positions": [], "balance": 10_000.0, "pnl_total": 0.0,
            "wins": 0, "losses": 0, "trades": [], "last_signal": "", "errors": []}


def _now_after_close(bar, seconds=20):
    return (bar["time"] + BAR) / 1000 + seconds


def test_on_tick_opens_once_per_bar_and_ignores_open_candle():
    bars = _uptrend_then_breakout()
    forming = {"time": bars[-1]["time"] + BAR, "open": 1, "high": 1, "low": 1, "close": 1}
    st = _state()
    d = Deps(st, {"BTCUSDT": bars + [forming]})
    deps = d.as_dict(("BTCUSDT",))
    now = _now_after_close(bars[-1])
    E.on_tick(deps, st, now)
    assert len(st["positions"]) == 1
    p = st["positions"][0]
    assert p["symbol"] == "BTCUSDT" and p["type"] == "LONG" and p["entry"] == bars[-1]["close"]
    assert p["qty"] == pytest.approx(10_000 * 0.01 / abs(p["entry"] - p["sl"]), rel=1e-4)
    E.on_tick(deps, st, now + 30)                          # ίδιο κερί → τίποτα
    assert len(st["positions"]) == 1 and d.fetches == 1


def test_stale_signal_is_skipped():
    bars = _uptrend_then_breakout()
    st = _state()
    d = Deps(st, {"BTCUSDT": bars})
    E.on_tick(d.as_dict(("BTCUSDT",)), st, _now_after_close(bars[-1], seconds=3600))
    assert st["positions"] == []
    assert "παραλείφθηκε" in st["symbols_status"]["BTCUSDT"]["text"]


def test_waits_if_exchange_has_not_published_last_candle():
    bars = _uptrend_then_breakout()
    st = _state()
    d = Deps(st, {"BTCUSDT": bars[:-1]})                   # λείπει το κερί που μόλις έκλεισε
    deps = d.as_dict(("BTCUSDT",))
    now = _now_after_close(bars[-1])
    E.on_tick(deps, st, now)
    assert st["positions"] == [] and "BTCUSDT" not in st["last_bar"]
    d.series["BTCUSDT"] = bars                             # εμφανίστηκε 30s μετά
    E.on_tick(deps, st, now + 30)
    assert len(st["positions"]) == 1


def test_ticker_stop_closes_position():
    bars = _uptrend_then_breakout()
    st = _state()
    d = Deps(st, {"BTCUSDT": bars})
    deps = d.as_dict(("BTCUSDT",))
    now = _now_after_close(bars[-1])
    E.on_tick(deps, st, now)
    sl = st["positions"][0]["sl"]
    d.price["BTCUSDT"] = sl - 0.5
    E.on_tick(deps, st, now + 60)
    assert st["positions"] == []
    assert d.finals[0]["result"] == "LOSS" and "STOP LOSS" in d.finals[0]["note"]


def test_symbols_are_independent():
    up = _uptrend_then_breakout()
    flat = make_bars([50.0] * len(up))
    st = _state()
    d = Deps(st, {"BTCUSDT": up, "ETHUSDT": flat})
    E.on_tick(d.as_dict(("BTCUSDT", "ETHUSDT")), st, _now_after_close(up[-1]))
    assert [p["symbol"] for p in st["positions"]] == ["BTCUSDT"]
    assert set(st["symbols_status"]) == {"BTCUSDT", "ETHUSDT"}


def test_catch_up_after_downtime_exits_on_the_right_bar():
    bars = _uptrend_then_breakout()
    st = _state()
    d = Deps(st, {"BTCUSDT": bars})
    deps = d.as_dict(("BTCUSDT",))
    E.on_tick(deps, st, _now_after_close(bars[-1]))
    pos = st["positions"][0]
    pos["sl"] = 1.0                                        # μόνο έξοδος καναλιού
    last = bars[-1]["close"]
    more = []
    for k, c in enumerate([last + 2, last - 60, last - 61, last - 62]):
        prev = (more[-1] if more else bars[-1])
        t = prev["time"] + BAR
        more.append({"time": t, "open": prev["close"], "high": max(prev["close"], c) + 1,
                     "low": min(prev["close"], c) - 1, "close": c})
    d.series["BTCUSDT"] = bars + more
    E.on_tick(deps, st, _now_after_close(more[-1], seconds=3 * 3600))   # bot ήταν κάτω
    assert len(d.finals) == 1
    assert d.finals[0]["price"] == more[1]["close"]       # βγήκε στο σωστό κερί
    assert st["positions"] == []                           # και δεν μπήκε σε παλιό σήμα


# ── bot == backtest ────────────────────────────────────────────────────────

def _random_walk(n=1400, seed=7):
    rnd = random.Random(seed)
    closes, c, drift = [], 100.0, 0.0
    for i in range(n):
        if i % 150 == 0:
            drift = rnd.choice([-0.4, 0.0, 0.4])
        c = max(5.0, c * (1 + drift / 100 + rnd.gauss(0, 0.012)))
        closes.append(c)
    bars, prev = [], closes[0]
    for i, c in enumerate(closes):
        hi = max(prev, c) * (1 + abs(rnd.gauss(0, 0.004)))
        lo = min(prev, c) * (1 - abs(rnd.gauss(0, 0.004)))
        bars.append({"time": T0 + i * BAR, "open": prev, "high": hi, "low": lo, "close": c})
        prev = c
    return bars


def test_live_loop_matches_backtest_trade_for_trade():
    bars = _random_walk()
    bt_trades, _ = run_backtest(bars, risk=0.01, fee=0.0)
    assert len(bt_trades) >= 10

    st = _state()
    d = Deps(st, {"X": []})
    deps = d.as_dict(("X",))
    deps["candles_limit"] = None
    for i in range(E.CONFIG["ema_len"], len(bars)):
        d.series["X"] = bars[max(0, i + 1 - 1000): i + 1]   # όπως το API: έως 1000 κεριά
        E.on_tick(deps, st, _now_after_close(bars[i]))
    live = [(f["type"], round(f["price"], 6)) for f in d.finals]
    bt = [(t["side"], round(t["exit"], 6)) for t in bt_trades]
    # Το bot βλέπει ≤1000 κεριά → η EMA200 διαφέρει ελάχιστα στην αρχή· ελέγχουμε από
    # το σημείο που τα παράθυρα ταυτίζονται πλήρως ως προς τα σήματα.
    assert live == bt
