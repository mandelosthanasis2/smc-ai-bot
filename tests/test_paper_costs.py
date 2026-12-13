"""
tests/test_paper_costs.py
═════════════════════════
Fees + slippage στο paper P&L (paper_costs.py, ρυθμοί από config.py).

Παράδειγμα: LONG qty=0.5 BTC, entry=60,000, close=60,600
  gross    = (60,600 - 60,000) · 0.5                 = 300.00
  notional = 0.5·60,000 + 0.5·60,600 = 30,000+30,300 = 60,300
  fees     = 0.0006 · 60,300                         =  36.18
  slip     = 0.0001 · 60,300                         =   6.03
  net      = 300.00 - 36.18 - 6.03                   = 257.79
"""
import pytest

import config
from paper_costs import calc_costs, cost_fields


def test_rates_come_from_config():
    assert config.TAKER_FEE == 0.0006
    assert config.SLIPPAGE == 0.0001


def test_long_example_gross_fees_net():
    c = calc_costs(qty=0.5, entry=60_000.0, close=60_600.0, gross=300.0)
    assert c["gross"] == 300.00
    assert c["fees"] == 36.18
    assert c["slip"] == 6.03
    assert c["net"] == 257.79


def test_short_loss_costs_still_deducted():
    # SHORT, close above entry → gross -100 ; costs αφαιρούνται κι εδώ.
    gross = round((60_000.0 - 60_200.0) * 0.5, 2)           # -100.00
    c = calc_costs(0.5, 60_000.0, 60_200.0, gross)
    assert c["gross"] == -100.00
    assert c["fees"] == 36.06 and c["slip"] == 6.01          # 0.0006/0.0001 · 60,100
    assert c["net"] == -142.07


def test_cost_fields_paper_net_is_pnl_and_fees_include_slippage():
    pos = {"type": "LONG", "entry": 60_000.0, "sl": 59_800.0, "qty": 0.5,
           "time": "2026-12-13 04:33 UTC"}
    f = cost_fields(pos, 60_600.0, 300.0)
    assert f["pnl"] == 257.79
    assert f["gross_pnl"] == 300.00
    assert f["fees"] == 42.21                                # 36.18 + 6.03
    assert round(f["gross_pnl"] - f["fees"], 2) == f["pnl"]
    assert f["qty"] == 0.5 and f["sl"] == 59_800.0
    assert f["opened_at"] == "2026-12-13 04:33"


def test_partial_uses_partial_qty():
    pos = {"type": "LONG", "entry": 60_000.0, "sl": 59_800.0, "qty": 1.0}
    f = cost_fields(pos, 60_600.0, 300.0, qty=0.5)
    assert f["qty"] == 0.5 and f["pnl"] == 257.79
    assert f["opened_at"] is None                            # δεν υπάρχει pos["time"]


def test_live_is_unchanged():
    pos = {"type": "LONG", "entry": 60_000.0, "sl": 59_800.0, "qty": 0.5, "live": True}
    f = cost_fields(pos, 60_600.0, 123.456, apply_costs=False)
    assert f["pnl"] == 123.46
    assert f["gross_pnl"] is None and f["fees"] is None
