"""Tests for the opt-in conservative FillModel helper (WU4/H1).

Pure-python (no nautilus_trader import) so it runs under plain pytest AND
.venv-nautilus. The actual ``FillModel`` construction lives at the
run_backtest_nautilus.py call site; here we lock the kwargs-assembly and the
on/off (None) semantics that guard the default certain-fill behavior.
"""

from __future__ import annotations

from types import SimpleNamespace

from backend_nautilus.backtest.fill_model import (
    fill_model_kwargs_from_probs,
    fill_model_metrics,
)


def test_defaults_none_produce_no_fill_model_kwargs() -> None:
    # Both knobs unset -> None -> caller must NOT add a fill_model kwarg to the
    # venue at all (bit-identical to today's default certain-fill behavior).
    assert fill_model_kwargs_from_probs(None, None) is None
    assert fill_model_kwargs_from_probs(None, None, seed=42) is None


def test_metrics_default_certain_fill_at_defaults() -> None:
    assert fill_model_metrics(None, None) == "default_certain_fill"


def test_prob_fill_on_limit_only_fills_kwargs_with_zero_slippage_default() -> None:
    kwargs = fill_model_kwargs_from_probs(0.8, None, seed=42)
    assert kwargs == {
        "prob_fill_on_limit": 0.8,
        "prob_slippage": 0.0,
        "random_seed": 42,
    }


def test_prob_slippage_only_fills_kwargs_with_certain_fill_default() -> None:
    kwargs = fill_model_kwargs_from_probs(None, 0.2, seed=42)
    assert kwargs == {
        "prob_fill_on_limit": 1.0,
        "prob_slippage": 0.2,
        "random_seed": 42,
    }


def test_both_probs_set_carries_exact_values_and_seed() -> None:
    kwargs = fill_model_kwargs_from_probs(0.75, 0.15, seed=7)
    assert kwargs == {
        "prob_fill_on_limit": 0.75,
        "prob_slippage": 0.15,
        "random_seed": 7,
    }


def test_metrics_records_applied_values() -> None:
    m = fill_model_metrics(0.8, 0.1, seed=42)
    assert m == {"prob_fill_on_limit": 0.8, "prob_slippage": 0.1, "seed": 42}


def test_venue_kwargs_assembly_mirrors_run_backtest_wiring_at_defaults() -> None:
    """Mirrors the exact wiring in run_backtest_nautilus.py: when the CLI parses
    with --prob-fill-on-limit/--prob-slippage unset (argparse default None), the
    venue_kwargs dict passed to engine.add_venue(**venue_kwargs) must carry no
    'fill_model' key at all.
    """
    args = SimpleNamespace(prob_fill_on_limit=None, prob_slippage=None, fill_model_seed=42)
    venue_kwargs: dict = {"venue": "BINANCE"}

    fm_kwargs = fill_model_kwargs_from_probs(
        args.prob_fill_on_limit, args.prob_slippage, args.fill_model_seed
    )
    if fm_kwargs is not None:
        venue_kwargs["fill_model"] = object()  # would be FillModel(**fm_kwargs)

    assert "fill_model" not in venue_kwargs


def test_venue_kwargs_assembly_when_prob_fill_on_limit_parsed() -> None:
    """Mirrors the exact wiring: when --prob-fill-on-limit 0.8 is parsed, the
    kwargs dict carries the value ready for FillModel(**kwargs).
    """
    args = SimpleNamespace(prob_fill_on_limit=0.8, prob_slippage=None, fill_model_seed=42)

    fm_kwargs = fill_model_kwargs_from_probs(
        args.prob_fill_on_limit, args.prob_slippage, args.fill_model_seed
    )

    assert fm_kwargs is not None
    assert fm_kwargs["prob_fill_on_limit"] == 0.8
    assert fm_kwargs["prob_slippage"] == 0.0
    assert fm_kwargs["random_seed"] == 42
