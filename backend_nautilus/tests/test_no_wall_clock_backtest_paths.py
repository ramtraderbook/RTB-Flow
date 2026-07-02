from __future__ import annotations

import ast
import datetime as _dt
import sys
import time
from pathlib import Path

import pandas as pd
import pytest
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import (
    build_registry_and_actors,
    build_strategy,
    run_replay_loop,
)
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir


PROJECT_ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"
DAY = "2026-03-10"
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{DAY}.parquet",)
# Guard: resolve_data_dir raises FileNotFoundError only when BOTH local data/ and the
# committed fixture lack the required file (e.g. fixture not present on clean runner).
# On a normal CI checkout the committed fixture under tests/fixtures/data/ is found
# automatically, so _DATA_AVAILABLE stays True and all tests run.
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = PROJECT_ROOT / "data"  # placeholder — never accessed when _DATA_AVAILABLE=False
    _DATA_AVAILABLE = False
AGG_TRADES = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"
REPLAY_START_MS = 1_773_100_800_000
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
BACKTEST_PATHS = (
    PROJECT_ROOT / "backend_nautilus" / "signals",
    PROJECT_ROOT / "backend_nautilus" / "indicators",
    PROJECT_ROOT / "backend_nautilus" / "backtest",
)

# Known exceptions that are not in backtest decision paths (or are dead-code
# fallbacks covered by actor tests injecting sim-time). Keep this list explicit
# so new wall-clock calls are blocked unless justified.
ALLOWLIST: dict[str, str] = {
    # Tier 2a (nautilus-cache-hash-wallclock-fidelity) converted the silent
    # wall-clock fallbacks in market_mode.py, vwap.py, volume_profile.py,
    # aggressive.py, trapped.py, sweep.py, footprint.py, price_levels.py to
    # fail-loud MissingSimTimeError — those files no longer call
    # time.time()/time.monotonic()/datetime.now() in decision paths and were
    # removed from this allowlist.
    "backend_nautilus/indicators/general/vwap_multiperiod.py": "legacy/live REST init helpers (initialize, update_daily) — out of Tier 2a scope, untouched",
    "backend_nautilus/backtest/nautilus_cache.py": "perf telemetry and cache capture timestamp",
    "backend_nautilus/backtest/report.py": "filesystem/report naming timestamp only, not decision path",
}


class ASTBannedCallsScanner:
    """Find forbidden wall-clock calls in configured backtest decision paths."""

    banned = {"time.time", "time.monotonic", "datetime.now", "_time.time", "_time.monotonic"}

    def __init__(self, paths: tuple[Path, ...], allowlist: dict[str, str]) -> None:
        self.paths = paths
        self.allowlist = allowlist

    def iter_files(self) -> list[Path]:
        files: list[Path] = []
        for base in self.paths:
            files.extend(base.rglob("*.py"))
        return files

    def scan(self) -> list[str]:
        violations: list[str] = []
        for file in self.iter_files():
            rel = file.relative_to(PROJECT_ROOT).as_posix()
            tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                call = _call_name(node)
                if call not in self.banned:
                    continue
                if rel in self.allowlist:
                    continue
                violations.append(f"{rel}:{getattr(node, 'lineno', '?')} -> {call}()")
        return violations


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    return None


def test_no_wall_clock_calls_in_backtest_decision_paths_with_allowlist():
    violations = ASTBannedCallsScanner(BACKTEST_PATHS, ALLOWLIST).scan()

    assert not violations, (
        "Wall-clock calls found in non-allowlisted backtest paths:\n"
        + "\n".join(sorted(violations))
    )


def test_ast_scan_covers_signal_paths():
    """Unified scanner must include signal decision paths, not only indicators."""
    scanned = {
        file.relative_to(PROJECT_ROOT).as_posix()
        for file in ASTBannedCallsScanner(BACKTEST_PATHS, ALLOWLIST).iter_files()
    }

    expected = {
        "backend_nautilus/signals/yaml_signal_strategy.py",
        "backend_nautilus/signals/market_mode.py",
        "backend_nautilus/signals/context_evaluator.py",
        "backend_nautilus/signals/trigger_evaluator.py",
    }
    assert expected.issubset(scanned)
    # Tier 2a removed market_mode.py's wall-clock fallback (now fail-loud via
    # MissingSimTimeError), so it must NOT be in the allowlist anymore.
    assert "backend_nautilus/signals/market_mode.py" not in ALLOWLIST


# Depth screening slice (PR3 Task 6.3) — depth_actor.py is already covered by
# the indicators/ rglob in BACKTEST_PATHS above, but depth_data.py lives under
# backend_nautilus/data/, outside BACKTEST_PATHS' directory list. Scan both
# explicitly as individual files so the depth data-in layer is not silently
# excluded from the fidelity-critical no-wall-clock guard (design D5).
DEPTH_FILES: tuple[Path, ...] = (
    PROJECT_ROOT / "backend_nautilus" / "indicators" / "depth" / "depth_actor.py",
    PROJECT_ROOT / "backend_nautilus" / "data" / "depth_data.py",
)


def test_no_wall_clock_calls_in_depth_actor_and_depth_data():
    violations: list[str] = []
    for file in DEPTH_FILES:
        assert file.exists(), f"expected depth file not found: {file}"
        rel = file.relative_to(PROJECT_ROOT).as_posix()
        tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            call = _call_name(node)
            if call in ASTBannedCallsScanner.banned:
                violations.append(f"{rel}:{getattr(node, 'lineno', '?')} -> {call}()")

    assert not violations, (
        "Wall-clock calls found in depth screening files:\n" + "\n".join(sorted(violations))
    )


class TimeLeakError(AssertionError):
    """Raised when a replay decision path touches wall-clock time."""


def _raise_time_leak(*_args, **_kwargs):
    raise TimeLeakError("wall-clock access in bounded Nautilus replay")


class _NoNowDateTime(_dt.datetime):
    @classmethod
    def now(cls, *_args, **_kwargs):
        raise TimeLeakError("datetime.now() access in bounded Nautilus replay")


def _patch_loaded_datetime_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch backend modules that imported `datetime` as the datetime class.

    Static AST scanning remains the authoritative cross-tree detector. This
    runtime patch catches loaded modules that would still route through a
    module-level `datetime.now()` during the bounded replay.
    """
    for module_name, module in list(sys.modules.items()):
        if not module_name.startswith("backend_nautilus."):
            continue
        if getattr(module, "datetime", None) is _dt.datetime:
            monkeypatch.setattr(module, "datetime", _NoNowDateTime, raising=False)


@pytest.mark.slow
@pytest.mark.skipif(not _DATA_AVAILABLE, reason="aggTrades fixture data absent — skip runtime wall-clock check")
def test_wall_clock_monkeypatch_bounded_replay(monkeypatch):
    """Bounded replay must use sim-time even when wall-clock APIs raise."""
    registry, actors_with_bar, actors_tick = build_registry_and_actors(
        data_dir=DATA_DIR,
        replay_start_ms=REPLAY_START_MS,
        instrument_id=INSTRUMENT_ID,
        trader_id="NO-WALL-CLOCK-RUNTIME",
        verbose=False,
    )
    config = BacktestConfig(
        strategy_file=str(STRATEGIES_DIR),
        strategy_name="05152026_diagnostic_vwap_tap_fidelity",
        execution_mode="compat_fixed_slippage",
    )
    build_strategy(
        registry=registry,
        instrument_id=INSTRUMENT_ID,
        strategies_dir=str(STRATEGIES_DIR),
        backtest_config=config,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
    )
    df = pd.read_parquet(AGG_TRADES).head(50_000)

    monkeypatch.setattr(time, "time", _raise_time_leak)
    monkeypatch.setattr(time, "monotonic", _raise_time_leak)
    _patch_loaded_datetime_now(monkeypatch)

    result = run_replay_loop(
        df_trades=df,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
        instrument_id=INSTRUMENT_ID,
        strategy=actors_tick[-1],
        verbose=False,
    )

    assert result.final_capital is not None
