"""Pure rules: sizing, rounding, minimum, limits, funding, fees, data safety."""
from __future__ import annotations

import pytest


def test_default_config_bot_id_accounts_limits_and_paths(tmp_path):
    from backend_nautilus.model_bot.config import default_bot_config

    cfg = default_bot_config(state_root=str(tmp_path / "paper"))
    assert cfg.bot_id == "btc_multi_signal_v1"
    assert cfg.display_name == "MAREA"
    assert set(cfg.accounts) == {"A", "B"}
    a, b = cfg.accounts["A"], cfg.accounts["B"]
    assert (a.initial_capital, a.leverage) == (10000.0, 1)
    assert (a.day_loss_pause_pct, a.drawdown_warn_pct, a.drawdown_pause_pct, a.drawdown_end_pct) == (8, 10, 15, 20)
    assert (b.initial_capital, b.leverage) == (250.0, 3)
    assert (b.day_loss_pause_pct, b.drawdown_warn_pct, b.drawdown_pause_pct, b.drawdown_end_pct) == (24, 30, 45, 60)
    pa = cfg.account_paths("A")
    pb = cfg.account_paths("B")
    assert pa.root == tmp_path / "paper" / "btc_multi_signal_v1" / "A"
    assert pb.root == tmp_path / "paper" / "btc_multi_signal_v1" / "B"
    assert pa.state_path.name == "state.json"
    assert pa.events_path.name == "events.jsonl"
    assert pa.decisions_path.name == "decisions.jsonl"
    assert pa.orders_path.name == "orders.jsonl"
    assert pa.fills_path.name == "fills.jsonl"
    assert pa.equity_path.name == "equity.jsonl"
    assert pa.limits_path.name == "limits.jsonl"
    assert str(cfg.decision_source).replace("\\", "/").endswith("results/multi_signal/live")


def test_sizing_floor_rounding_and_sign():
    from backend_nautilus.model_bot.rules import floor_to_increment, target_signed_quantity

    assert target_signed_quantity(0.5, 1, 10000.0, 50000.0, 0.001) == pytest.approx(0.100)
    assert target_signed_quantity(-0.5, 1, 10000.0, 50000.0, 0.001) == pytest.approx(-0.100)
    # 0.333 * 3 * 250 / 50000 = 0.004995 -> nearest 0.001 = 0.005
    assert target_signed_quantity(0.333, 3, 250.0, 50000.0, 0.001) == pytest.approx(0.005)
    # 2.2x of capital from L3: exposure is capped -1..1, leverage gives 3x
    assert target_signed_quantity(0.7, 3, 1000.0, 100000.0, 0.001) == pytest.approx(0.021)
    assert floor_to_increment(0.0009, 0.001) == 0.0
    assert floor_to_increment(0.001, 0.001) == pytest.approx(0.001)
    with pytest.raises(ValueError):
        target_signed_quantity(0.1, 1, 1000.0, 0.0, 0.001)


def test_price_rounding_half_up_to_tick():
    from backend_nautilus.model_bot.rules import round_price

    assert round_price(50000.04, 0.1) == pytest.approx(50000.0)
    assert round_price(50000.05, 0.1) == pytest.approx(50000.1)
    assert round_price(49999.96, 0.1) == pytest.approx(50000.0)


def test_minimum_notional_only_for_open_or_increase_and_boundary():
    from backend_nautilus.model_bot.rules import plan_delta

    # 0.001 BTC * 40000 = 40 USDT < 50 -> skipped opening
    plan = plan_delta(0.0, 0.001, 40000.0, size_increment=0.001, min_notional=50.0)
    assert plan.skip_reason == "min_notional"
    assert plan.delta_qty == 0.0
    # exactly 50 USDT is allowed
    plan = plan_delta(0.0, 0.001, 50000.0, size_increment=0.001, min_notional=50.0)
    assert plan.skip_reason is None
    assert plan.side == "BUY"
    assert plan.quantity == pytest.approx(0.001)
    # increase below minimum skipped
    plan = plan_delta(0.001, 0.002, 40000.0, size_increment=0.001, min_notional=50.0)
    assert plan.skip_reason == "min_notional"
    # reduction/close below minimum is allowed
    plan = plan_delta(0.002, 0.001, 40000.0, size_increment=0.001, min_notional=50.0)
    assert plan.skip_reason is None
    assert plan.side == "SELL"
    assert plan.quantity == pytest.approx(0.001)
    plan = plan_delta(0.001, 0.0, 40000.0, size_increment=0.001, min_notional=50.0)
    assert plan.skip_reason is None
    assert plan.side == "SELL"
    # zero delta
    plan = plan_delta(0.1, 0.1, 50000.0, size_increment=0.001, min_notional=50.0)
    assert plan.skip_reason == "zero_delta"


def test_merge_unfilled_change_uses_actual_position_not_old_target():
    from backend_nautilus.model_bot.rules import merge_delta

    # Old target 0.10 unfilled, position still 0; new target 0.25 -> delta 0.25
    assert merge_delta(0.0, 0.25) == pytest.approx(0.25)
    # Partially filled old order (0.04 held), new target 0.25 -> delta 0.21
    assert merge_delta(0.04, 0.25) == pytest.approx(0.21)


@pytest.mark.parametrize(
    "account,equity,day_start,peak,action",
    [
        ("A", 9199.0, 10000.0, 10000.0, "pause"),             # > 8% day loss
        ("A", 10000.0 * 0.92, 10000.0, 10000.0, "pause"),      # exactly 8%
        ("A", 10000.0 * 0.92001, 10000.0, 10000.0, "none"),    # just under 8%
        ("A", 9000.0, 9000.0, 10000.0, "warn"),               # 10% below peak
        ("A", 9000.01, 9000.01, 10000.0, "none"),
        ("A", 8500.0, 8500.0, 10000.0, "pause"),              # 15% below peak
        ("A", 8500.01, 8500.01, 10000.0, "warn"),
        ("A", 8000.0, 8000.0, 10000.0, "end"),                # 20% below peak
        ("A", 8000.01, 8000.01, 10000.0, "pause"),
        ("B", 250.0 * 0.76, 250.0, 250.0, "pause"),            # 24% day loss
        ("B", 250.0 * 0.76001, 250.0, 250.0, "none"),
        ("B", 175.0, 175.0, 250.0, "warn"),                    # 30% peak
        ("B", 175.01, 175.01, 250.0, "none"),
        ("B", 137.5, 137.5, 250.0, "pause"),                   # 45% peak
        ("B", 137.51, 137.51, 250.0, "warn"),
        ("B", 100.0, 100.0, 250.0, "end"),                     # 60% peak
        ("B", 100.01, 100.01, 250.0, "pause"),
    ],
)
def test_limits_boundaries_both_accounts(account, equity, day_start, peak, action):
    from backend_nautilus.model_bot.config import default_bot_config
    from backend_nautilus.model_bot.rules import evaluate_limits

    cfg = default_bot_config()
    out = evaluate_limits(
        cfg.accounts[account], equity=equity, day_start_equity=day_start, peak_equity=peak
    )
    assert out["action"] == action


def test_limits_day_loss_uses_day_start_and_peak_separately():
    from backend_nautilus.model_bot.config import default_bot_config
    from backend_nautilus.model_bot.rules import evaluate_limits

    cfg = default_bot_config()
    # Peak 12000, today start 10000, equity 9100: day loss 9% (>8 pause) and
    # drawdown 24.17% (>15 pause). End is only at >=20% drawdown, so pause.
    out = evaluate_limits(cfg.accounts["A"], equity=9100.0, day_start_equity=10000.0, peak_equity=10500.0)
    assert out["day_loss_pct"] == pytest.approx(9.0)
    assert out["drawdown_pct"] == pytest.approx((10500 - 9100) / 10500 * 100)
    assert out["action"] == "pause"


def test_funding_sign_long_pays_short_receives():
    from backend_nautilus.model_bot.rules import funding_charge_usdt

    assert funding_charge_usdt(0.1, 50000.0, 0.0001) == pytest.approx(0.5)
    assert funding_charge_usdt(-0.1, 50000.0, 0.0001) == pytest.approx(-0.5)
    assert funding_charge_usdt(0.0, 50000.0, 0.0001) == pytest.approx(0.0)


def test_due_funding_settlements_utc_boundaries():
    from backend_nautilus.model_bot.rules import due_funding_settlements, utc_ms

    # 2026-12-26T08:00Z settlement
    t8 = utc_ms("2026-12-26T08:00:00Z")
    t0 = utc_ms("2026-12-26T00:00:00Z")
    t16 = utc_ms("2026-12-26T16:00:00Z")
    assert due_funding_settlements(t0, t8 - 1) == []
    assert due_funding_settlements(t0, t8) == [t8]
    assert due_funding_settlements(t8, t16) == [t16]
    assert due_funding_settlements(0, t8) == [t0, t8]


def test_fees_apply_fill_ledger_and_equity():
    from backend_nautilus.model_bot.rules import apply_fill_ledger, equity_from_ledger

    ledger = {"cash_usdt": 10000.0, "position_qty": 0.0, "avg_entry_price": 0.0, "realized_pnl": 0.0}
    # Buy 0.04 @ 50000, maker fee 0.02% = 0.4
    ledger = apply_fill_ledger(ledger, "BUY", 0.04, 50000.0, 0.4)
    assert ledger["cash_usdt"] == pytest.approx(9999.6)
    assert ledger["position_qty"] == pytest.approx(0.04)
    assert ledger["avg_entry_price"] == pytest.approx(50000.0)
    assert equity_from_ledger(ledger, 50000.0) == pytest.approx(9999.6)
    assert equity_from_ledger(ledger, 51000.0) == pytest.approx(9999.6 + 40.0)
    # Sell 0.04 @ 51000, taker fee 0.05% = 1.02; realized +40
    ledger = apply_fill_ledger(ledger, "SELL", 0.04, 51000.0, 1.02)
    assert ledger["position_qty"] == 0.0
    assert ledger["avg_entry_price"] == 0.0
    assert ledger["cash_usdt"] == pytest.approx(9999.6 + 40.0 - 1.02)
    assert ledger["realized_pnl"] == pytest.approx(38.98)


def test_data_safety_only_reductions_allowed():
    from backend_nautilus.model_bot.rules import safety_allows_change

    # safe data allows anything
    assert safety_allows_change(0.0, 0.1, data_safe=True) is True
    # unsafe: no opening, no increase, no flip
    assert safety_allows_change(0.0, 0.1, data_safe=False) is False
    assert safety_allows_change(0.1, 0.2, data_safe=False) is False
    assert safety_allows_change(0.2, 0.1, data_safe=False) is True
    assert safety_allows_change(0.1, 0.0, data_safe=False) is True
    assert safety_allows_change(0.2, -0.1, data_safe=False) is False
    assert safety_allows_change(-0.2, -0.1, data_safe=False) is True
