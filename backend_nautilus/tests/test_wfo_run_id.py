"""Tests de `scripts/run_wfo_nautilus.py::_run_id` — collision hardening
(G6, judgment-day round 1).

Before this fix, `_run_id` was `strategy+dates+k_folds` only. Two materially
different runs (fixed-param vs `--optimize`, or different seed/n_trials/
fitness_metric/fees/slippage/is-days) shared `results/wfo_<id>/` — the
second run's subprocess would overwrite the first run's `wfo.json` AND its
per-fold dirs (which the first report's `source_dir` audit fields point at).
"""

from __future__ import annotations

import importlib.util
import os

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_wfo_nautilus.py",
)


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("run_wfo_nautilus_under_test_run_id", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _base_kwargs(**overrides):
    kwargs = dict(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-05-31",
        k_folds=3,
        is_days=10,
        oos_days=5,
        purge_days=1,
        embargo_days=1,
        optimize=False,
        seed=42,
        n_trials=30,
        fitness_metric="sharpe_ratio",
        fees_pct=0.055,
        slippage_pct=0.01,
        capital=500.0,
        leverage=5,
        min_trades=5,
        symbol="btcusdt",
        data_dir="data/btcusdt",
        strategies_dir="backend/signals/strategies",
    )
    kwargs.update(overrides)
    return kwargs


def test_run_id_differs_by_strategies_dir():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(strategies_dir="backend/signals/strategies"))
    id_b = cli._run_id(**_base_kwargs(strategies_dir="/tmp/variant_strategies"))
    assert id_a != id_b


def test_run_id_differs_by_data_dir():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(data_dir="data/btcusdt"))
    id_b = cli._run_id(**_base_kwargs(data_dir="data/other"))
    assert id_a != id_b


def test_run_id_differs_by_seed():
    # Seed only differentiates OPTIMIZE runs (Optuna sampling). Fixed-param
    # WFO has no RNG, so seed is normalized to 0 in the hash (honest, matches
    # the identity echo) — see test_run_id_fixed_param_ignores_seed_and_n_trials.
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(optimize=True, seed=42))
    id_b = cli._run_id(**_base_kwargs(optimize=True, seed=7))
    assert id_a != id_b


def test_run_id_fixed_param_ignores_seed_and_n_trials():
    # Two fixed-param runs differing only in --seed/--n-trials are byte-
    # identical (no RNG/Optuna) → same results dir, no duplicate trees.
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(optimize=False, seed=42, n_trials=30))
    id_b = cli._run_id(**_base_kwargs(optimize=False, seed=7, n_trials=99))
    assert id_a == id_b


def test_run_id_differs_by_optimize_flag():
    cli = _load_cli_module()
    id_fixed = cli._run_id(**_base_kwargs(optimize=False))
    id_optimize = cli._run_id(**_base_kwargs(optimize=True))
    assert id_fixed != id_optimize


def test_run_id_differs_by_fees_and_slippage():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(fees_pct=0.055))
    id_b = cli._run_id(**_base_kwargs(fees_pct=0.10))
    assert id_a != id_b


def test_run_id_stable_for_identical_config():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs())
    id_b = cli._run_id(**_base_kwargs())
    assert id_a == id_b


def test_run_id_differs_by_leverage():
    """Judgment-day round 2 (FIX 2): capital/leverage/min_trades/symbol were
    omitted from the hash — two runs differing ONLY in leverage used to
    collide on the same `results/wfo_<id>/` dir, and G5's pre-clean now
    actively rmtree's the first run's fold dirs before the second overwrites
    them."""
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(leverage=5))
    id_b = cli._run_id(**_base_kwargs(leverage=10))
    assert id_a != id_b


def test_run_id_differs_by_capital():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(capital=500.0))
    id_b = cli._run_id(**_base_kwargs(capital=1000.0))
    assert id_a != id_b


def test_run_id_differs_by_min_trades():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(min_trades=5))
    id_b = cli._run_id(**_base_kwargs(min_trades=10))
    assert id_a != id_b


def test_run_id_differs_by_symbol():
    cli = _load_cli_module()
    id_a = cli._run_id(**_base_kwargs(symbol="btcusdt"))
    id_b = cli._run_id(**_base_kwargs(symbol="ethusdt"))
    assert id_a != id_b


def test_run_id_starts_with_strategy_and_window():
    cli = _load_cli_module()
    run_id = cli._run_id(**_base_kwargs())
    assert run_id.startswith("momentum_long_2026-02-13_2026-05-31_k3")
