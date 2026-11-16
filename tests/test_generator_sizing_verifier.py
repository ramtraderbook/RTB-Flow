"""Independent verifier probes for the fixed-USD sizing guard."""
import json

import pytest

from backend.generator.models import LLMRunConfig


def config(**overrides):
    values = dict(
        run_id="sizing-verifier",
        strategy_brief="Orderflow test",
        backtest_mode="precise",
        date_from="2026-08-31",
        date_to="2026-09-01",
        indicator_filters={"modules": ["orderflow"]},
    )
    values.update(overrides)
    return LLMRunConfig(**values)


def error(notional):
    return (
        f"sizing fixed_usd: el nocional {notional:.2f} USDT "
        "(monto x leverage) queda por debajo del minimo operable "
        "de Binance (100.10 USDT); el Replay Nautilus rechazaria "
        "todas las entradas. Subi el monto o el leverage."
    )


@pytest.mark.parametrize("key", ["fixed_usd_amount", "fixed_usd"])
@pytest.mark.parametrize(
    "amount,leverage",
    [
        ("bad", 1), (None, 1), (False, 1), (True, 125),
        (float("nan"), 1), (float("inf"), 1), (-1, 1),
    ],
)
def test_invalid_fixed_amount_returns_error(key, amount, leverage):
    errors = config(
        sizing_params={key: amount}, leverage=leverage
    ).validate()
    assert any(e.startswith("sizing fixed_usd:") for e in errors)


@pytest.mark.parametrize("key", ["fixed_usd_amount", "fixed_usd"])
@pytest.mark.parametrize(
    "amount,leverage,rejected",
    [
        (100.09, 1, True),
        (100.1, 1, False),
        (100.10000001, 1, False),
        (50, 2, True),
        (50.05, 2, False),
    ],
)
def test_exact_boundary_error(key, amount, leverage, rejected):
    errors = config(
        sizing_params={key: amount}, leverage=leverage
    ).validate()
    assert errors == ([error(amount * leverage)] if rejected else [])


@pytest.mark.parametrize("primary,legacy", [(50, 250), (250, 50)])
def test_primary_amount_takes_precedence(primary, legacy):
    errors = config(sizing_params={
        "fixed_usd_amount": primary,
        "fixed_usd": legacy,
    }).validate()
    assert errors == ([error(primary)] if primary < 100.1 else [])


@pytest.mark.parametrize("mode", ["pct_capital", "convergence"])
def test_other_modes_ignore_fixed_amount(mode):
    assert config(
        sizing_mode=mode, sizing_params={"fixed_usd_amount": None}
    ).validate() == []


def test_empty_sizing_parameters_validate():
    assert config().validate() == []


def test_historical_reconstruction_does_not_validate():
    old = config(sizing_params={"fixed_usd_amount": 100})
    restored = LLMRunConfig.from_db_row({
        "config_json": json.dumps(old.to_db_dict()),
    })
    assert restored.sizing_params == {"fixed_usd_amount": 100}
    assert restored.to_db_dict()["sizing_params"] == old.sizing_params
    assert restored.validate() == [error(100)]


@pytest.mark.parametrize("key", ["fixed_usd_amount", "fixed_usd"])
@pytest.mark.parametrize("amount,leverage", [
    (-float("inf"), 1),
    (1e308, 2),
])
def test_nonfinite_or_overflowing_notional_returns_error(key, amount, leverage):
    assert config(
        sizing_params={key: amount}, leverage=leverage
    ).validate() == [error(float("nan"))]
