"""Determinism + cache-hash-stability pins for funding-settlement modeling
(Group 4, T4.3). Mirrors test_cache_config_hash_execution_only.py's pattern
for the cache-hash pin, and unit-level gate checks for the byte-identical
disabled/no-crossing claims (no real Binance data available in this env —
see test_funding_settlement_seam.py for the full accrual behavior suite).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from backend_nautilus.backtest import funding_rates
from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

CONFIG_PATH = Path(__file__).resolve().parent.parent / "backtest" / "config.py"


def _with_patched_config(original: str, patched: str, fn):
    CONFIG_PATH.write_text(patched, encoding="utf-8")
    try:
        return fn()
    finally:
        CONFIG_PATH.write_text(original, encoding="utf-8")


def test_funding_settlement_enabled_default_does_not_change_cache_hash():
    """Q5: execution-only field must NOT perturb the code hash."""
    original = CONFIG_PATH.read_text(encoding="utf-8")
    assert "funding_settlement_enabled: bool = True" in original

    h_before = _compute_hash_for_backend_nautilus()

    flipped = original.replace(
        "funding_settlement_enabled: bool = True",
        "funding_settlement_enabled: bool = False",
    )
    assert flipped != original

    h_after = _with_patched_config(
        original, flipped, _compute_hash_for_backend_nautilus
    )

    assert h_before == h_after, (
        "Flipping funding_settlement_enabled (execution-only — funding books "
        "at the strategy PnL layer, never in the cached indicator stream) "
        f"changed the cache code_hash. h_before={h_before} h_after={h_after}"
    )


def test_funding_settlement_enabled_is_in_execution_only_blacklist():
    from backend_nautilus.backtest.cache import _CACHE_EXECUTION_ONLY_CONFIG_FIELDS

    assert "funding_settlement_enabled" in _CACHE_EXECUTION_ONLY_CONFIG_FIELDS


# ── Byte-identical-by-construction gates ─────────────────────────────────


_GRID_MS = funding_rates.FUNDING_GRID_MS  # R2-002: single source of truth
_NS_PER_MS = 1_000_000


def _bar(ts_event_ms: int, close: float) -> SimpleNamespace:
    return SimpleNamespace(ts_event=ts_event_ms * _NS_PER_MS, close=close)


def _bare_strategy(funding_settlement_enabled=True) -> YAMLSignalStrategy:
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._sim = None
    strat._config = SimpleNamespace(
        execution_mode="nautilus_trade_fill",
        live_mode=False,
        backtest_config=BacktestConfig(
            strategy_file="", funding_settlement_enabled=funding_settlement_enabled
        ),
    )
    strat._native_open_trade = None
    strat._native_ledger_trade_pending_close = None
    strat._pending_native_exit = None
    strat._funding_prev_bar_close_ms = None
    strat._funding_intrabar_fill_entry_time_ns = None
    strat._funding_table_error = None
    strat.funding_windows_charged = 0
    strat.funding_windows_missing = 0
    strat.funding_windows_skipped_inflight = 0
    strat.funding_windows_skipped_no_qty = 0
    strat.funding_ambiguous_charged = 0
    strat.liq_guard_skips_funding_depleted = 0
    strat.funding_total = 0.0
    strat._funding_missing_warned = False
    strat._funding_no_qty_warned = False
    strat._funding_depleted_warned = False
    return strat


def test_disabled_run_never_touches_loader(monkeypatch):
    calls = []
    monkeypatch.setattr(funding_rates, "get_rate", lambda b: calls.append(b) or 0.0001)
    strat = _bare_strategy(funding_settlement_enabled=False)
    strat._native_open_trade = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "status": "OPEN", "accrued_funding": 0.0,
    }
    for i in range(5):
        strat._accrue_funding(_bar(i * _GRID_MS, 60_000.0))
    assert calls == []
    assert strat.funding_windows_charged == 0
    assert strat._native_open_trade["accrued_funding"] == 0.0


def test_no_crossing_run_leaves_state_untouched(monkeypatch):
    monkeypatch.setattr(funding_rates, "get_rate", lambda b: 0.0001)
    strat = _bare_strategy()
    strat._native_open_trade = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "status": "OPEN", "accrued_funding": 0.0,
    }
    # Every subsequent bar stays strictly within the SAME 8h window (never
    # crosses a boundary) -> zero charges, zero mutation.
    strat._accrue_funding(_bar(0, 60_000.0))
    for i in range(1, 10):
        strat._accrue_funding(_bar(i * 300_000, 60_000.0))  # 5m steps, well under 8h
    assert strat.funding_windows_charged == 0
    assert strat._native_open_trade["accrued_funding"] == 0.0


def test_funding_active_run_deterministic_across_two_executions(monkeypatch):
    monkeypatch.setattr(funding_rates, "get_rate", lambda b: 0.0001)
    monkeypatch.setattr(funding_rates, "table_meta", lambda: {"rows": 1})

    def _run():
        strat = _bare_strategy()
        strat._native_open_trade = {
            "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
            "status": "OPEN", "accrued_funding": 0.0,
        }
        strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
        strat._accrue_funding(_bar(_GRID_MS * 3, 60_000.0))
        return (
            strat.funding_windows_charged,
            strat.funding_total,
            strat._native_open_trade["accrued_funding"],
        )

    r1 = _run()
    r2 = _run()
    assert r1 == r2
    # Sanity (JA-C-002/R1-002 regression): must not be vacuously equal
    # because the table-presence gate silently short-circuited all charging.
    assert r1[0] > 0  # funding_windows_charged


def test_missing_window_policy_skip_and_modeled_stays_true(monkeypatch):
    monkeypatch.setattr(funding_rates, "get_rate", lambda b: None)
    # JA-C-002/R1-002: this test exercises a PRESENT-but-gappy table (a real
    # boundary genuinely missing a rate), not the absent-table case — fake
    # table_meta() as present so `_accrue_funding`'s table-presence gate
    # doesn't short-circuit before reaching the per-window missing-rate path.
    monkeypatch.setattr(funding_rates, "table_meta", lambda: {"rows": 1})
    strat = _bare_strategy()
    strat._native_open_trade = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "status": "OPEN", "accrued_funding": 0.0,
    }
    strat._accrue_funding(_bar(_GRID_MS - 300_000, 60_000.0))
    strat._accrue_funding(_bar(_GRID_MS, 60_000.0))
    assert strat.funding_windows_missing == 1
    assert strat.funding_windows_charged == 0
    # funding_modeled itself is a runner-level derivation (table loaded +
    # flag + no table error) — strategy-side, missing windows alone never
    # flip _funding_table_error, so the run stays "modeling where data exists".
    assert strat._funding_table_error is None


def test_over_5pct_missing_would_trip_partial_coverage_threshold():
    """Pure arithmetic pin for the JA-011 coverage-tri-state threshold used
    by run_backtest_nautilus.py (>5% missing -> partial)."""
    charged, missing = 94, 6
    ratio = missing / (charged + missing)
    assert ratio > 0.05

    charged, missing = 96, 4
    ratio = missing / (charged + missing)
    assert ratio <= 0.05
