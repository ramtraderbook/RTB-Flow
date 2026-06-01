"""Guards for experimental Nautilus actor plans.

Strategy-specific minimal actors are profiling tools only. The canonical path must
not enable them unless an explicit opt-in is present.
"""
from __future__ import annotations

from backend_nautilus.backtest.engine_runner import (
    _experimental_minimal_plan_enabled,
    _is_vah_minimal_candidate,
)


def test_vah_minimal_candidate_detection():
    assert _is_vah_minimal_candidate({"vah_1D_position"})
    assert _is_vah_minimal_candidate({"vah_1D_position", "trades_15m_vol_divergence"})
    assert not _is_vah_minimal_candidate({"vah_1D_position", "rsi_5m"})


def test_experimental_minimal_plan_default_off(monkeypatch):
    monkeypatch.delenv("RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN", raising=False)
    assert not _experimental_minimal_plan_enabled()


def test_experimental_minimal_plan_requires_explicit_opt_in(monkeypatch):
    monkeypatch.setenv("RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN", "1")
    assert _experimental_minimal_plan_enabled()

    monkeypatch.setenv("RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN", "false")
    assert not _experimental_minimal_plan_enabled()
