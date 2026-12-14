"""
paper_sizing.py — όριο μόχλευσης για το PAPER sizing (pure, χωρίς I/O).

Το risk-based qty = (balance · risk_pct) / |entry − sl| εκτινάσσεται όταν το SL
είναι πολύ κοντά στο entry (π.χ. ~130 BTC σε balance ~$15k ≈ 400×). Το όριο:

    qty · entry ≤ balance · max_leverage

Το μέγιστο qty στρογγυλεύεται ΠΡΟΣ ΤΑ ΚΑΤΩ στα 4 δεκαδικά (ίδια ακρίβεια με το
calc_qty) ώστε το notional να μην ξεπερνά ποτέ το όριο.
"""
import math


def max_qty_for_leverage(balance, entry, max_leverage):
    """Μέγιστο qty (4 δεκαδικά, floor) ώστε qty · entry ≤ balance · max_leverage."""
    return math.floor(balance * max_leverage / entry * 10_000) / 10_000


def apply_leverage_cap(qty, balance, entry, max_leverage):
    """→ (qty_μετά, capped). Αν δεν ξεπερνά το όριο, επιστρέφει το qty ΑΥΤΟΥΣΙΟ.
    Με μη έγκυρα δεδομένα (balance/entry ≤ 0) δεν αγγίζει το qty."""
    if balance <= 0 or entry <= 0 or max_leverage <= 0:
        return qty, False
    cap = max_qty_for_leverage(balance, entry, max_leverage)
    if qty > cap:
        return cap, True
    return qty, False
