"""
tools/backtest_strategy_e.py — backtest της Strategy E με τον ΙΔΙΟ κώδικα που τρέχει το bot
════════════════════════════════════════════════════════════════════════════════════════
Χρησιμοποιεί τη strategies.strategy_e.step() — την ίδια συνάρτηση που καλεί το
live loop — άρα αν η λίστα trades εδώ ταιριάζει με το TradingView, ταιριάζει και
το bot.

Χρήση (τοπικά, όχι στο Railway):

  1) Από CSV που κατέβασες από το TradingView (Export chart data):
       python tools/backtest_strategy_e.py --csv BITGET_BTCUSDT.P_240.csv

  2) Κατευθείαν από exchange μέσω ccxt (pip install ccxt):
       python tools/backtest_strategy_e.py --exchange bitget --symbol BTC/USDT:USDT --since 2022-01-01

Επιλογές: --risk 0.01  --fee 0.0004 (ανά πλευρά)  --from 2022-01-01  --out trades_e.csv
Βγάζει λίστα trades (ώρες σε UTC) και σύνοψη: trades, win rate, profit factor,
net %, max drawdown. Για σύγκριση με το TradingView, βάλε στον Strategy Tester
το ίδιο fee και την ίδια ημερομηνία έναρξης.
"""

import argparse
import csv
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strategies.strategy_e import CONFIG, compute_indicators, step  # noqa: E402


def run_backtest(bars, risk=0.01, fee=0.0004, start_ms=None, capital=5000.0, cfg=None):
    """
    Τρέχει τη στρατηγική κερί-κερί. → (trades, summary)
    Κάθε trade: entry_time, side, entry, sl, exit_time, exit, reason, r (μετά fees),
    pnl, equity. Fees = fee × notional σε είσοδο και έξοδο (όπως ο TradingView).
    Νέες είσοδοι μόνο από start_ms και μετά (οι δείκτες ζεσταίνονται πριν).
    """
    cfg = cfg or CONFIG
    ind = compute_indicators(bars, cfg)
    equity = capital
    peak = capital
    max_dd = 0.0
    pos = None
    trades = []
    for i in range(len(bars)):
        events, after = step(pos, bars, ind, i, cfg)
        for ev in events:
            if ev["kind"] in ("stop", "exit") and pos is not None:
                d = 1 if pos["type"] == "LONG" else -1
                gross = (ev["price"] - pos["entry"]) * d * pos["qty"]
                fees = fee * pos["qty"] * (pos["entry"] + ev["price"])
                pnl = gross - fees
                equity += pnl
                trades.append({
                    "entry_time": _fmt(pos["bar"]), "side": pos["type"],
                    "entry": pos["entry"], "sl": round(pos["sl"], 6),
                    "exit_time": _fmt(bars[i]["time"]), "exit": ev["price"],
                    "reason": "STOP" if ev["kind"] == "stop" else "EXIT 10",
                    "r": round(pnl / pos["risk_usd"], 3) if pos["risk_usd"] else 0.0,
                    "pnl": round(pnl, 2), "equity": round(equity, 2),
                })
                peak = max(peak, equity)
                max_dd = max(max_dd, (peak - equity) / peak)
                pos = None
            elif ev["kind"] == "enter":
                if start_ms is not None and bars[i]["time"] < start_ms:
                    after = None
                    continue
                dist = abs(ev["price"] - ev["sl"])
                risk_usd = equity * risk
                pos = dict(after, qty=risk_usd / dist, risk_usd=risk_usd)
    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    gp = sum(t["pnl"] for t in wins)
    gl = -sum(t["pnl"] for t in losses)
    summary = {
        "trades": len(trades),
        "win_rate": round(len(wins) / len(trades) * 100, 2) if trades else 0.0,
        "profit_factor": round(gp / gl, 3) if gl > 0 else None,
        "net_pct": round((equity - capital) / capital * 100, 2),
        "max_dd_pct": round(max_dd * 100, 2),
        "total_r": round(sum(t["r"] for t in trades), 2),
        "open_position": pos["type"] if pos else None,
    }
    return trades, summary


def _fmt(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _parse_time(v):
    v = str(v).strip()
    if v.isdigit():
        n = int(v)
        return n if n > 10**11 else n * 1000          # sec → ms
    return int(datetime.fromisoformat(v.replace("Z", "+00:00")).replace(
        tzinfo=timezone.utc).timestamp() * 1000)


def load_csv(path):
    """CSV με στήλες time, open, high, low, close (όπως το export του TradingView)."""
    bars = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            r = {k.strip().lower(): v for k, v in row.items()}
            bars.append({"time": _parse_time(r["time"]), "open": float(r["open"]),
                         "high": float(r["high"]), "low": float(r["low"]),
                         "close": float(r["close"])})
    bars.sort(key=lambda b: b["time"])
    return bars


def load_ccxt(exchange, symbol, since_ms, timeframe="4h"):
    import ccxt  # τοπικά μόνο
    ex = getattr(ccxt, exchange)({"enableRateLimit": True})
    out, cursor = [], since_ms
    while True:
        chunk = ex.fetch_ohlcv(symbol, timeframe, since=cursor, limit=200)
        if not chunk:
            break
        for t, o, h, l, c, _v in chunk:
            if not out or t > out[-1]["time"]:
                out.append({"time": t, "open": o, "high": h, "low": l, "close": c})
        if len(chunk) < 2 or chunk[-1][0] <= cursor:
            break
        cursor = chunk[-1][0] + 1
    # Το τελευταίο κερί μπορεί να είναι ανοιχτό — το bot δεν το βλέπει ποτέ.
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    return [b for b in out if b["time"] + CONFIG["bar_ms"] <= now_ms]


def main():
    ap = argparse.ArgumentParser(description="Backtest Strategy E (Trend Breakout 4H)")
    ap.add_argument("--csv")
    ap.add_argument("--exchange")
    ap.add_argument("--symbol", default="BTC/USDT:USDT")
    ap.add_argument("--since", default="2021-01-01", help="από πότε κατεβάζουμε (warm-up)")
    ap.add_argument("--from", dest="start", default=None, help="νέες είσοδοι από αυτή την ημερομηνία")
    ap.add_argument("--risk", type=float, default=0.01)
    ap.add_argument("--fee", type=float, default=0.0004)
    ap.add_argument("--capital", type=float, default=5000.0)
    ap.add_argument("--out", default="trades_e.csv")
    a = ap.parse_args()

    if a.csv:
        bars = load_csv(a.csv)
    elif a.exchange:
        bars = load_ccxt(a.exchange, a.symbol, _parse_time(a.since))
    else:
        ap.error("δώσε --csv ή --exchange")
    start_ms = _parse_time(a.start) if a.start else None
    trades, summary = run_backtest(bars, a.risk, a.fee, start_ms, a.capital)

    print(f"{len(bars)} κεριά: {_fmt(bars[0]['time'])} → {_fmt(bars[-1]['time'])}")
    print(f"{'#':>3} {'είσοδος':16} {'side':5} {'entry':>12} {'έξοδος':16} {'exit':>12} {'λόγος':8} {'R':>7}")
    for n, t in enumerate(trades, 1):
        print(f"{n:>3} {t['entry_time']:16} {t['side']:5} {t['entry']:>12g} {t['exit_time']:16} "
              f"{t['exit']:>12g} {t['reason']:8} {t['r']:>7.2f}")
    print("\n", summary)
    if trades:
        with open(a.out, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(trades[0].keys()))
            w.writeheader(); w.writerows(trades)
        print(f"→ {a.out}")


if __name__ == "__main__":
    main()
