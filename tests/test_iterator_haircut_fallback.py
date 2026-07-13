"""Test: StrategyIterator._persist_iteration prefers *_haircut metric keys
when present (WU2 fidelity fix H-a/H-b), falling back to the raw key when a
Cribado/compat metrics dict lacks them.

Minimal-footprint construction: bypasses StrategyIterator.__init__ (which
wires up an LLM provider, prompt builder, etc. — irrelevant to this mapping)
via object.__new__ and sets only the two attributes _persist_iteration reads
(self._run.run_id, self._storage.save_llm_iteration).

Run with the main venv (needs aiosqlite via backend.generator.storage import
chain):
    python -m pytest tests/test_iterator_haircut_fallback.py -v
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import IterationOutcome, IterationResult


def _make_iterator(run_id: str = "run_test") -> tuple[StrategyIterator, AsyncMock]:
    """Bare StrategyIterator with only _run/_storage wired (no __init__)."""
    iterator = object.__new__(StrategyIterator)
    iterator._run = SimpleNamespace(run_id=run_id)
    iterator._cfg = SimpleNamespace(provider="anthropic", model="test-model")
    storage_mock = AsyncMock()
    iterator._storage = storage_mock
    return iterator, storage_mock


def _fitness_result_namespace(**overrides) -> SimpleNamespace:
    """A lightweight fitness_result WITHOUT to_dict — mirrors the Nautilus
    Cribado path's namespace (see _fitness_row_to_iteration_result)."""
    base = dict(fitness_score=0.5, passes_filters=True, filter_failures=[], direction="LONG")
    base.update(overrides)
    return SimpleNamespace(**base)


def _iteration_result() -> IterationResult:
    return IterationResult(
        iteration=1,
        outcome=IterationOutcome.PASS,
        yaml_content="strategy: x",
        strategy_name="test_strategy",
        fitness_score=0.5,
        passed=True,
    )


def test_persist_iteration_prefers_haircut_keys_when_present():
    iterator, storage_mock = _make_iterator()
    metrics = {
        "total_pnl": 45.0,
        "total_pnl_haircut": 30.0,
        "profit_factor": 1.5,
        "profit_factor_haircut": 1.1,
        "sharpe_ratio": 1.2,
        "sharpe_ratio_haircut": 0.8,
        "win_rate": 55.0,
        "max_drawdown_pct": 8.0,
        "total_trades": 50,
        "max_consecutive_losses": 5,
        "avg_duration_seconds": 1200.0,
    }

    asyncio.run(
        iterator._persist_iteration(
            result=_iteration_result(),
            iteration_number=1,
            metrics=metrics,
            equity_curve=[],
            trades=[],
            fitness_result=_fitness_result_namespace(),
        )
    )

    assert storage_mock.save_llm_iteration.await_count == 1
    kwargs = storage_mock.save_llm_iteration.await_args.kwargs
    fitness_payload = kwargs["fitness_result"]

    assert fitness_payload["net_profit"] == 30.0
    assert fitness_payload["profit_factor"] == 1.1
    assert fitness_payload["sharpe"] == 0.8


def test_persist_iteration_falls_back_to_raw_keys_when_haircut_absent():
    iterator, storage_mock = _make_iterator()
    metrics = {
        "total_pnl": 45.0,
        "profit_factor": 1.5,
        "sharpe_ratio": 1.2,
        "win_rate": 55.0,
        "max_drawdown_pct": 8.0,
        "total_trades": 50,
        "max_consecutive_losses": 5,
        "avg_duration_seconds": 1200.0,
    }

    asyncio.run(
        iterator._persist_iteration(
            result=_iteration_result(),
            iteration_number=1,
            metrics=metrics,
            equity_curve=[],
            trades=[],
            fitness_result=_fitness_result_namespace(),
        )
    )

    kwargs = storage_mock.save_llm_iteration.await_args.kwargs
    fitness_payload = kwargs["fitness_result"]

    assert fitness_payload["net_profit"] == 45.0
    assert fitness_payload["profit_factor"] == 1.5
    assert fitness_payload["sharpe"] == 1.2
