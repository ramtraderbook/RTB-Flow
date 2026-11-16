"""Fixed-USD sizing must be able to clear the venue minimum in Replay Nautilus.

Real run naut_1794845271_e1652e: fixed_usd 100 at leverage 1 traded in Cribado
but every Replay entry was rejected ("notional 78.67 USDT < required 100.10 USDT").
"""
import pytest

from backend.api.generator_routes import CombinatorConfigBody
from backend.generator.llm_designer.iterator import _apply_position_size_override
from backend.generator.models import CombinatorConfig, LLMRunConfig


def _run(**overrides):
    params = dict(
        run_id="sizing-test", direction="LONG", trigger_timeframes=["5m"],
        context_timeframes=["4h"], backtest_mode="precise",
        date_from="2026-08-31", date_to="2026-09-01", max_iterations=1,
        indicator_filters={"modules": ["orderflow"]},
    )
    params.update(overrides)
    return LLMRunConfig(**params)


def _sizing_errors(run):
    return [e for e in run.validate() if "fixed_usd" in e]


def test_fixed_usd_defaults_are_250():
    assert CombinatorConfig().fixed_usd_amount == 250.0
    assert CombinatorConfigBody().fixed_usd_amount == 250.0
    sized = _apply_position_size_override({}, _run())
    assert sized["position_size"] == {"sizing_mode": "fixed_usd", "fixed_usd_amount": 250.0}


def test_explicit_fixed_usd_amount_is_kept():
    for params in ({"fixed_usd_amount": 400}, {"fixed_usd": 400}):
        sized = _apply_position_size_override({}, _run(sizing_params=params))
        assert sized["position_size"]["fixed_usd_amount"] == 400.0


def test_default_sizing_passes_validation():
    assert _sizing_errors(_run()) == []


@pytest.mark.parametrize("params, leverage", [
    ({"fixed_usd_amount": 100}, 1),
    ({"fixed_usd": 100}, 1),
    ({"fixed_usd_amount": 50}, 2),
    ({"fixed_usd_amount": 100.09}, 1),
])
def test_notional_that_can_never_clear_the_venue_minimum_is_rejected(params, leverage):
    run = _run(sizing_params=params, leverage=leverage)
    notional = float(next(iter(params.values()))) * leverage
    assert _sizing_errors(run) == [
        f"sizing fixed_usd: el nocional {notional:.2f} USDT (monto x leverage) queda por "
        "debajo del minimo operable de Binance (100.10 USDT); el Replay Nautilus "
        "rechazaria todas las entradas. Subi el monto o el leverage."
    ]


@pytest.mark.parametrize("params, leverage", [
    ({"fixed_usd_amount": 100.1}, 1),
    ({"fixed_usd_amount": 100}, 2),
    ({"fixed_usd_amount": 250}, 1),
])
def test_notional_at_or_above_the_minimum_is_accepted(params, leverage):
    assert _sizing_errors(_run(sizing_params=params, leverage=leverage)) == []


@pytest.mark.parametrize("mode", ["pct_capital", "convergence"])
def test_other_sizing_modes_are_not_checked(mode):
    run = _run(sizing_mode=mode, sizing_params={"fixed_usd_amount": 1})
    assert _sizing_errors(run) == []
