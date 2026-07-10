"""Round-2 Judgment-Day SUGGESTION (JD-A-R2-003) — ``_build_parity_engine``
construction-failure leak.

If wiring fails AFTER ``BacktestEngine(...)`` is constructed (e.g.
``add_venue``/``add_actor``/``add_strategy`` raises), the engine used to leak:
every caller's ``finally: engine.dispose()`` only wraps code that runs AFTER
``_build_parity_engine`` returns, so a raise from inside this function never
reached that cleanup. The fix wraps the post-construction wiring in a
try/except that disposes the partially-built engine before re-raising.

``BacktestEngine`` (Cython/Rust, from ``nautilus_trader``) is an immutable
type — its methods cannot be monkeypatched in place — so these tests replace
the ``BacktestEngine`` NAME itself (imported locally inside
``_build_parity_engine``) with a lightweight duck-typed fake that raises at
the wiring step under test and records whether ``dispose()`` was called.
"""
from __future__ import annotations

import pytest

from backend_nautilus.backtest import cache_verify


class _FakeStrategy:
    pass


def _patch_actor_build(monkeypatch):
    monkeypatch.setattr(
        "backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy",
        lambda **kw: ([], _FakeStrategy()),
    )


def _make_fake_engine_class(*, fail_at: str, dispose_calls: list[str]):
    """Build a duck-typed fake BacktestEngine class that raises at `fail_at`
    (one of "add_venue", "add_strategy") and records dispose() calls."""

    class _FakeEngine:
        def __init__(self, *a, **kw):
            pass

        def add_venue(self, *a, **kw):
            if fail_at == "add_venue":
                raise RuntimeError(f"boom-{fail_at}")

        def add_instrument(self, *a, **kw):
            pass

        def add_actor(self, *a, **kw):
            pass

        def add_strategy(self, *a, **kw):
            if fail_at == "add_strategy":
                raise RuntimeError(f"boom-{fail_at}")

        def dispose(self):
            dispose_calls.append("dispose")

    return _FakeEngine


class TestBuildParityEngineDisposesOnConstructionFailure:
    def test_add_venue_failure_disposes_engine_before_raising(self, monkeypatch):
        _patch_actor_build(monkeypatch)
        dispose_calls: list[str] = []
        fake_cls = _make_fake_engine_class(fail_at="add_venue", dispose_calls=dispose_calls)
        monkeypatch.setattr(
            "nautilus_trader.backtest.engine.BacktestEngine", fake_cls
        )

        with pytest.raises(RuntimeError, match="boom-add_venue"):
            cache_verify._build_parity_engine(
                strategy_file="unused",
                strategy_name="unused",
                date_from="2026-03-10",
                date_to="2026-03-10",
                data_dir="unused",
                trader_id="RTB-TEST-LEAK-001",
                initial_capital=500.0,
                leverage=5,
                slippage_pct=0.01,
                taker_fee=0.00055,
                replay_start_ms=0,
            )

        assert dispose_calls == ["dispose"], (
            "a failure in add_venue (right after BacktestEngine construction) "
            "must dispose the partially-built engine before re-raising, not leak it"
        )

    def test_add_strategy_failure_disposes_engine_before_raising(self, monkeypatch):
        _patch_actor_build(monkeypatch)
        dispose_calls: list[str] = []
        fake_cls = _make_fake_engine_class(fail_at="add_strategy", dispose_calls=dispose_calls)
        monkeypatch.setattr(
            "nautilus_trader.backtest.engine.BacktestEngine", fake_cls
        )

        with pytest.raises(RuntimeError, match="boom-add_strategy"):
            cache_verify._build_parity_engine(
                strategy_file="unused",
                strategy_name="unused",
                date_from="2026-03-10",
                date_to="2026-03-10",
                data_dir="unused",
                trader_id="RTB-TEST-LEAK-002",
                initial_capital=500.0,
                leverage=5,
                slippage_pct=0.01,
                taker_fee=0.00055,
                replay_start_ms=0,
            )

        assert dispose_calls == ["dispose"], (
            "a failure in add_strategy (after venue/instrument/actor wiring) "
            "must still dispose the engine before re-raising"
        )
