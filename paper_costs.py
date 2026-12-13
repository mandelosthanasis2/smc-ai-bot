"""
paper_costs.py — κόστη (fees + slippage) για το PAPER P&L.

Ένα σημείο υπολογισμού για όλες τις στρατηγικές. Οι ρυθμοί (ανά πλευρά) ζουν
στο config.py (TAKER_FEE, SLIPPAGE) ώστε να αλλάζουν από ένα μέρος.

  gross = (close - entry) · qty   (LONG)  |  (entry - close) · qty   (SHORT)
  fees  = TAKER_FEE · (qty·entry + qty·close)      # είσοδος + έξοδος
  slip  = SLIPPAGE  · (qty·entry + qty·close)
  net   = gross - fees - slip

Στη βάση: `pnl` = net, `gross_pnl` = gross, `fees` = fees + slip (συνολικό
κόστος, ώστε gross_pnl - fees = pnl).
"""
from config import TAKER_FEE, SLIPPAGE


def calc_costs(qty, entry, close, gross, taker_fee=None, slippage=None):
    """Επιστρέφει dict με gross, fees, slip, net (όλα στρογγυλεμένα στα 2 δεκαδικά)."""
    tf = TAKER_FEE if taker_fee is None else taker_fee
    sl = SLIPPAGE if slippage is None else slippage
    notional = qty * entry + qty * close
    fees = round(tf * notional, 2)
    slip = round(sl * notional, 2)
    gross = round(gross, 2)
    return {"gross": gross, "fees": fees, "slip": slip,
            "net": round(gross - fees - slip, 2)}


def _opened_at(pos):
    """Ώρα ανοίγματος ως 'YYYY-MM-DD HH:MM' (από pos['time'] αν υπάρχει)."""
    t = (pos or {}).get("time")
    if not isinstance(t, str) or not t:
        return None
    return t.replace(" UTC", "").strip()[:20] or None


def cost_fields(pos, close, gross, qty=None, apply_costs=True):
    """
    Πεδία για το trade dict. Το `pnl` είναι το NET.
    apply_costs=False (live / pnl_override): το pnl μένει όπως είναι, χωρίς
    gross_pnl/fees (NULL) — δεν αλλάζει τίποτα στο live accounting.
    """
    q = pos["qty"] if qty is None else qty
    extra = {"qty": q, "sl": pos.get("sl"), "opened_at": _opened_at(pos)}
    if not apply_costs:
        extra.update({"pnl": round(gross, 2), "gross_pnl": None, "fees": None})
        return extra
    c = calc_costs(q, pos["entry"], close, gross)
    extra.update({"pnl": c["net"], "gross_pnl": c["gross"],
                  "fees": round(c["fees"] + c["slip"], 2)})
    return extra
