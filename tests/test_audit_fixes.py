"""
tests/test_audit_fixes.py
═════════════════════════
Regression tests για τα ευρήματα του audit:

  (α) Paper sizing χωρίς όριο μόχλευσης — trade B #2057 άνοιξε ~130 BTC
      (~$7.75M) με balance ~$15k (~400×). Τώρα: qty × entry ≤ balance × MAX_LEVERAGE.
  (β) Check Mark άνοιγε θέσεις με SL στη λάθος πλευρά ή TP1 πάνω στο entry
      (κλείσιμο στο 1ο tick ως ψεύτικο WIN). Τώρα απορρίπτονται.
  (γ) Το partial TP1 του CM γραφόταν ως ξεχωριστό WIN. Τώρα result="PARTIAL",
      χωρίς wins/losses και εκτός win rate.

Τα tests που χρειάζονται το bot.py / analytics.py (βαριά imports) κάνουν skip
αν λείπουν τα runtime πακέτα.
"""

import logging
import sys
import types

import pytest

import config
from paper_sizing import apply_leverage_cap, max_qty_for_leverage
from strategies import strategy_checkmark as cm


# ── helpers: lazy import του bot.py / analytics.py ────────────────────────

def _import_bot():
    for mod in ("anthropic", "websocket", "requests", "psycopg2", "bcrypt"):
        pytest.importorskip(mod)
    # Το feedparser (news) δεν χρειάζεται εδώ και θέλει sgmllib για build.
    sys.modules.setdefault("feedparser", types.ModuleType("feedparser"))
    import bot
    return bot


def _import_analytics():
    for mod in ("flask", "psycopg2", "bcrypt"):
        pytest.importorskip(mod)
    import analytics
    return analytics


def _old_calc_qty(balance, risk_pct, entry, sl):
    """Η παλιά φόρμουλα (πριν το cap) — για σύγκριση ότι τα κανονικά trades δεν αλλάζουν."""
    risk_dist = abs(entry - sl)
    if risk_dist <= 0:
        return 0.001
    return max(round((balance * risk_pct) / risk_dist, 4), 0.001)


# ═══════════════════════════════════════════════════════════════════════════
# 1. Leverage cap
# ═══════════════════════════════════════════════════════════════════════════

@pytest.mark.risk
class TestLeverageCapPure:
    def test_config_max_leverage_is_20(self):
        assert config.MAX_LEVERAGE == 20

    def test_trade_2057_scenario_is_capped_to_20x(self):
        # ~130 BTC @ ~$59.6k με balance $15k ≈ 517× → κόβεται στο 20×.
        balance, entry = 15_000.0, 59_600.0
        qty, capped = apply_leverage_cap(130.0, balance, entry, 20)
        assert capped is True
        assert qty * entry <= balance * 20
        assert qty == pytest.approx(5.0335)          # floor(300000/59600, 4dp)

    def test_notional_never_exceeds_limit_after_rounding(self):
        for balance, entry in [(15_000, 59_600), (10_000, 97_123.45), (123.45, 101_010.1)]:
            cap = max_qty_for_leverage(balance, entry, 20)
            assert cap * entry <= balance * 20 + 1e-9

    def test_normal_qty_is_untouched(self):
        qty, capped = apply_leverage_cap(0.2, 10_000, 100_000, 20)
        assert (qty, capped) == (0.2, False)

    def test_exactly_at_limit_is_untouched(self):
        qty, capped = apply_leverage_cap(2.0, 10_000, 100_000, 20)   # $200k = 20×
        assert (qty, capped) == (2.0, False)

    @pytest.mark.parametrize("balance,entry", [(0, 100_000), (-5, 100_000), (10_000, 0)])
    def test_invalid_inputs_leave_qty_alone(self, balance, entry):
        assert apply_leverage_cap(1.5, balance, entry, 20) == (1.5, False)


@pytest.mark.risk
class TestCalcQtyInBot:
    def test_normal_trades_match_old_formula(self, caplog):
        bot = _import_bot()
        cases = [(10_000, 0.02, 100_000, 99_000), (10_000, 0.02, 100_000, 101_000),
                 (15_000, 0.005, 60_000, 59_400), (10_000, 0.02, 100_000, 100_000)]
        with caplog.at_level(logging.WARNING):
            for c in cases:
                assert bot.calc_qty(*c) == _old_calc_qty(*c)
        assert "leverage cap" not in caplog.text

    def test_tight_stop_is_capped_and_logged(self, caplog):
        bot = _import_bot()
        balance, entry, sl = 15_000.0, 59_600.0, 59_598.85      # ~$1.15 stop (B #2057)
        before = _old_calc_qty(balance, 0.01, entry, sl)
        assert before * entry > balance * 100                   # ο παλιός κώδικας: >100×
        with caplog.at_level(logging.WARNING):
            qty = bot.calc_qty(balance, 0.01, entry, sl, strategy="B")
        assert qty * entry <= balance * bot.MAX_LEVERAGE
        msg = caplog.text
        assert "[RISK][B]" in msg and "leverage cap 20x" in msg
        assert f"{before:.4f}" in msg and f"{qty:.4f}" in msg   # qty πριν / μετά

    def test_every_paper_strategy_is_tagged(self):
        bot = _import_bot()
        _, paper_calc_c, is_live = bot.c_order_deps()
        assert is_live is False
        assert paper_calc_c.keywords == {"strategy": "C"}

    def test_live_c_raw_sizing_is_not_paper_capped(self):
        # Το LIVE C έχει δικό του cap (prepare_live_size)· το _risk_qty μένει όπως ήταν.
        bot = _import_bot()
        assert bot._risk_qty(15_000, 0.01, 59_600, 59_598.85) == \
            _old_calc_qty(15_000, 0.01, 59_600, 59_598.85)


@pytest.mark.risk
class TestCheckMarkLeverageCap:
    def _entry(self):
        return {"side": "LONG", "entry": 72_746.80, "sl": 72_746.0,   # $0.80 stop
                "tp": 73_296.80, "tp1": 73_296.80, "tp2": 75_388.0}

    def _deps(self, orders, cap_qty=None):
        deps = {
            "place_order": lambda side, qty, entry, sl, tp: orders.append(qty) or "PAPER_1",
            "send_telegram": lambda m: None,
            "save_state": lambda: None,
        }
        if cap_qty:
            deps["cap_qty"] = cap_qty
        return deps

    def test_cm_qty_is_capped_when_cap_dep_given(self, fresh_state):
        orders = []
        cap = lambda q, bal, px: apply_leverage_cap(q, bal, px, 20)[0]
        cm._execute_entry(self._deps(orders, cap), fresh_state, self._entry(), {"stage": ""})
        assert orders[0] * 72_746.80 <= 10_000 * 20
        assert fresh_state["position"]["qty"] == orders[0]

    def test_cm_without_cap_dep_keeps_old_sizing(self, fresh_state):
        orders = []
        cm._execute_entry(self._deps(orders), fresh_state, self._entry(), {"stage": ""})
        assert orders[0] == round(10_000 * 0.02 / 0.80, 4)

    def test_bot_wires_cap_into_cm(self):
        bot = _import_bot()
        assert bot.cap_paper_leverage(130.0, 15_000, 59_600, "CM") == pytest.approx(5.0335)
        assert bot.cap_paper_leverage(0.2, 10_000, 100_000, "CM") == 0.2


# ═══════════════════════════════════════════════════════════════════════════
# 2. Check Mark: έλεγχος SL / TP1 πριν το άνοιγμα
# ═══════════════════════════════════════════════════════════════════════════

def _check(side, blowoff, day_high=75_388.0, day_low=71_000.0, open_price=72_950.0):
    return {"side": side, "open_price": open_price, "blowoff_level": blowoff,
            "day_high": day_high, "day_low": day_low}


@pytest.mark.strategy
class TestCheckMarkEntryValidation:
    @pytest.fixture(autouse=True)
    def _reset_dedup(self):
        cm._last_rejection = None

    def test_valid_long_still_opens(self):
        e = cm._build_entry(_check("LONG", 72_400.0), 72_746.80, cm.CONFIG)
        assert e is not None and e["sl"] < e["entry"] < e["tp1"]

    def test_valid_short_still_opens(self):
        e = cm._build_entry(_check("SHORT", 73_500.0, day_high=74_000.0), 73_200.0, cm.CONFIG)
        assert e is not None and e["sl"] > e["entry"] > e["tp1"]

    def test_long_with_sl_above_entry_is_rejected(self, caplog):
        with caplog.at_level(logging.WARNING):
            e = cm._build_entry(_check("LONG", 72_900.0), 72_746.80, cm.CONFIG)
        assert e is None
        assert "LONG requires SL < entry < TP1" in caplog.text

    def test_long_with_tp1_on_entry_is_rejected(self, caplog):
        with caplog.at_level(logging.WARNING):
            e = cm._build_entry(_check("LONG", 72_400.0, day_high=72_746.80), 72_746.80, cm.CONFIG)
        assert e is None
        assert "LONG requires SL < entry < TP1" in caplog.text

    def test_short_with_sl_below_entry_is_rejected(self, caplog):
        with caplog.at_level(logging.WARNING):
            e = cm._build_entry(_check("SHORT", 73_000.0, day_high=74_000.0), 73_200.0, cm.CONFIG)
        assert e is None
        assert "SHORT requires SL > entry > TP1" in caplog.text

    def test_short_with_tp1_above_entry_is_rejected(self):
        e = cm._build_entry(_check("SHORT", 73_500.0, day_high=74_000.0, day_low=73_300.0),
                            73_200.0, cm.CONFIG)
        assert e is None

    def test_sl_closer_than_0_1_pct_is_rejected(self, caplog):
        # SL = 72780·0.999 = 72707.22 → απόσταση ~$39.6 < 0.1% (~$72.7)
        with caplog.at_level(logging.WARNING):
            e = cm._build_entry(_check("LONG", 72_780.0), 72_746.80, cm.CONFIG)
        assert e is None
        assert "SL distance" in caplog.text

    def test_tp1_closer_than_0_1_pct_is_rejected(self, caplog):
        with caplog.at_level(logging.WARNING):
            e = cm._build_entry(_check("LONG", 72_400.0, day_high=72_796.80), 72_746.80, cm.CONFIG)
        assert e is None
        assert "TP1 distance" in caplog.text

    def test_rejection_is_logged_once_per_identical_setup(self, caplog):
        with caplog.at_level(logging.WARNING):
            for _ in range(5):
                cm._build_entry(_check("LONG", 72_900.0), 72_746.80, cm.CONFIG)
        assert caplog.text.count("entry rejected") == 1

    def test_detect_entry_does_not_trigger_on_invalid_levels(self):
        # Έγκυρο trigger candle (κόκκινο → πράσινο που κλείνει πάνω από το high)
        # αλλά SL πάνω από το entry → κανένα entry.
        candles = [
            {"open": 72_800.0, "high": 72_820.0, "low": 72_700.0, "close": 72_710.0},
            {"open": 72_800.0, "high": 72_740.0, "low": 72_650.0, "close": 72_700.0},
            {"open": 72_700.0, "high": 72_760.0, "low": 72_690.0, "close": 72_746.80},
        ]
        deps = {"get_candles": lambda tf, n: candles}
        cmstate = {"check": _check("LONG", 72_900.0)}
        assert cm._detect_entry(deps, cmstate, cm.CONFIG) is None


# ═══════════════════════════════════════════════════════════════════════════
# 3. CM partial TP1 → "PARTIAL" (όχι WIN), εκτός wins/losses και win rate
# ═══════════════════════════════════════════════════════════════════════════

@pytest.fixture
def bot_cm(monkeypatch):
    bot = _import_bot()
    saved = []
    monkeypatch.setattr(bot, "db_save_trade", lambda s, t: saved.append((s, t)))
    monkeypatch.setattr(bot, "send_telegram", lambda m: None)
    monkeypatch.setattr(bot, "save_state_cm", lambda: None)
    st = bot.state_cm
    backup = {k: st.get(k) for k in ("position", "balance", "pnl_total", "wins", "losses", "trades")}
    st.update(position=None, balance=10_000.0, pnl_total=0.0, wins=0, losses=0, trades=[])
    yield bot, saved
    st.update(backup)


def _cm_deps(bot):
    return {"finalize": bot.finalize_trade_cm, "finalize_partial": bot.finalize_partial_cm,
            "send_telegram": lambda m: None, "save_state": lambda: None}


def _cm_long(qty=0.5):
    return {"type": "LONG", "entry": 72_746.80, "sl": 72_400.0, "tp1": 73_296.80,
            "tp2": 75_388.0, "qty": qty, "phase1_done": False,
            "time": "2026-12-14 14:00 UTC"}


@pytest.mark.strategy
class TestCheckMarkPartial:
    def test_tp1_partial_is_recorded_as_partial_not_win(self, bot_cm):
        bot, saved = bot_cm
        bot.state_cm["position"] = _cm_long()
        cm._manage_position(_cm_deps(bot), bot.state_cm, 73_296.80)    # TP1

        assert [t["result"] for t in bot.state_cm["trades"]] == ["PARTIAL"]
        assert saved[0][0] == "CM" and saved[0][1]["result"] == "PARTIAL"
        assert bot.state_cm["wins"] == 0 and bot.state_cm["losses"] == 0
        # το PnL του partial μετράει κανονικά στο balance
        pnl = bot.state_cm["trades"][0]["pnl"]
        assert pnl > 0
        assert bot.state_cm["balance"] == pytest.approx(10_000.0 + pnl)

    def test_remainder_keeps_its_own_result_win(self, bot_cm):
        bot, _ = bot_cm
        bot.state_cm["position"] = _cm_long()
        deps = _cm_deps(bot)
        cm._manage_position(deps, bot.state_cm, 73_296.80)    # TP1
        cm._manage_position(deps, bot.state_cm, 75_388.0)     # TP2
        assert [t["result"] for t in bot.state_cm["trades"]] == ["PARTIAL", "WIN"]
        assert bot.state_cm["wins"] == 1 and bot.state_cm["losses"] == 0

    def test_remainder_keeps_its_own_result_break_even(self, bot_cm):
        bot, _ = bot_cm
        bot.state_cm["position"] = _cm_long()
        deps = _cm_deps(bot)
        cm._manage_position(deps, bot.state_cm, 73_296.80)    # TP1 → SL στο entry
        cm._manage_position(deps, bot.state_cm, 72_746.80)    # επιστροφή στο entry
        assert [t["result"] for t in bot.state_cm["trades"]] == ["PARTIAL", "BREAK EVEN"]
        assert bot.state_cm["wins"] == 0 and bot.state_cm["losses"] == 0

    def test_sl_before_tp1_is_loss_without_partial(self, bot_cm):
        bot, _ = bot_cm
        bot.state_cm["position"] = _cm_long()
        cm._manage_position(_cm_deps(bot), bot.state_cm, 72_400.0)
        assert [t["result"] for t in bot.state_cm["trades"]] == ["LOSS"]
        assert bot.state_cm["losses"] == 1


@pytest.mark.unit
class TestAnalyticsIgnoresPartial:
    def _t(self, result, pnl, time="2026-12-14 14:00"):
        return {"result": result, "pnl": pnl, "time": time, "type": "LONG",
                "entry": 0, "close": 0, "note": ""}

    def test_partial_excluded_from_win_rate_but_pnl_counted(self):
        analytics = _import_analytics()
        trades = [self._t("PARTIAL", 100.0), self._t("BREAK EVEN", -2.0),
                  self._t("LOSS", -200.0)]
        st = analytics.calc_stats(trades)
        assert st["total_trades"] == 2
        assert st["wins"] == 0 and st["losses"] == 1
        assert st["win_rate"] == 0
        assert st["total_pnl"] == pytest.approx(-102.0)
        assert st["equity_curve"][-1]["balance"] == pytest.approx(10_000 - 102.0)
        assert st["pnl_by_hour"]["14"]["trades"] == 2
        assert st["pnl_by_hour"]["14"]["pnl"] == pytest.approx(-102.0)

    def test_old_style_partial_win_would_inflate_win_rate(self):
        # Σύγκριση: με το παλιό "WIN" για το partial, ο ίδιος κύκλος έδινε 33% win rate.
        analytics = _import_analytics()
        old = analytics.calc_stats([self._t("WIN", 100.0), self._t("BREAK EVEN", -2.0),
                                    self._t("LOSS", -200.0)])
        new = analytics.calc_stats([self._t("PARTIAL", 100.0), self._t("BREAK EVEN", -2.0),
                                    self._t("LOSS", -200.0)])
        assert old["win_rate"] == pytest.approx(33.3)
        assert new["win_rate"] == 0
        assert old["total_pnl"] == new["total_pnl"]

    def test_only_partials_open_position(self):
        analytics = _import_analytics()
        st = analytics.calc_stats([self._t("PARTIAL", 50.0)])
        assert st["total_trades"] == 0 and st["win_rate"] == 0
        assert st["total_pnl"] == pytest.approx(50.0)
