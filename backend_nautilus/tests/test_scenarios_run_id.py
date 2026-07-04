"""Tests de `scripts/run_scenarios_nautilus.py::_run_id` — collision
hardening (G6, judgment-day round 1).

Scenarios' run-id already differentiated by fee/slippage multiplier (the
main stress axis), but two runs with the SAME strategy/dates/multipliers
and DIFFERENT baseline capital/leverage/fees_pct/slippage_pct would still
collide on `results/scenarios_<id>/` and silently overwrite the prior
run's `scenarios.json` audit report.
"""

from __future__ import annotations

import importlib.util
import os

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_scenarios_nautilus.py",
)


def _load_cli_module():
    spec = importlib.util.spec_from_file_location(
        "run_scenarios_nautilus_under_test_run_id", _SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _base_kwargs(**overrides):
    kwargs = dict(
        strategy="momentum_long",
        date_from="2026-03-01",
        date_to="2026-03-15",
        fee_multiplier=2.0,
        slippage_multiplier=5.0,
        capital=500.0,
        leverage=5,
        fees_pct=0.055,
        slippage_pct=0.01,
        symbol="btcusdt",
        data_dir="data/btcusdt",
        strategies_dir="backend/signals/strategies",
    )
    kwargs.update(overrides)
    return kwargs


def test_run_id_differs_by_symbol():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(symbol="btcusdt"))
    id_b = cli._run_id(**_base_kwargs(symbol="ethusdt"))
    assert id_a != id_b


def test_run_id_differs_by_capital():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(capital=500.0))
    id_b = cli._run_id(**_base_kwargs(capital=1000.0))
    assert id_a != id_b


def test_run_id_differs_by_baseline_fees_pct():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(fees_pct=0.055))
    id_b = cli._run_id(**_base_kwargs(fees_pct=0.10))
    assert id_a != id_b


def test_run_id_stable_for_identical_config():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs())
    id_b = cli._run_id(**_base_kwargs())
    assert id_a == id_b


def test_run_id_still_differs_by_multiplier():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(fee_multiplier=2.0))
    id_b = cli._run_id(**_base_kwargs(fee_multiplier=3.0))
    assert id_a != id_b
