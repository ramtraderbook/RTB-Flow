"""GPT judge follow-up — cache code_hash must ignore execution-only config fields.

_compute_hash_for_backend_nautilus() hashes backend_nautilus/backtest/config.py
wholesale. That file mixes cache-relevant fields (mode, imbalance_warmup_*,
timeframes, symbol, data_dir, indicator_update_interval) with pure
execution/fill fields (native_bracket_exits, execution_mode, maker_fee,
taker_fee, slippage_pct, leverage, sizing_mode_override, ...) that only affect
Replay Nautilus fills/PnL, never the cached INDICATOR values that Cribado
snapshots.

Before the fix: changing native_bracket_exits' default (as ADR-0008's flip
did) needlessly invalidates the Cribado cache, forcing a full rebuild for a
change that does not touch cached indicator output.

After the fix: the hash must be BLIND to execution-only fields but must STILL
change when a cache-relevant field (e.g. imbalance_warmup_enabled default, or
an indicator source file) changes.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus

CONFIG_PATH = (
    Path(__file__).resolve().parent.parent / "backtest" / "config.py"
)


def _with_patched_config(original: str, patched: str, fn):
    assert CONFIG_PATH.exists(), f"config.py not found: {CONFIG_PATH}"
    CONFIG_PATH.write_text(patched, encoding="utf-8")
    try:
        return fn()
    finally:
        CONFIG_PATH.write_text(original, encoding="utf-8")


def test_native_bracket_exits_default_does_not_change_cache_hash():
    """Execution-only field (native_bracket_exits) must NOT perturb the code hash."""
    original = CONFIG_PATH.read_text(encoding="utf-8")
    assert "native_bracket_exits: bool = True" in original

    h_before = _compute_hash_for_backend_nautilus()

    flipped = original.replace(
        "native_bracket_exits: bool = True",
        "native_bracket_exits: bool = False",
    )
    assert flipped != original

    h_after = _with_patched_config(
        original, flipped, _compute_hash_for_backend_nautilus
    )

    assert h_before == h_after, (
        "Flipping native_bracket_exits (execution-only, does not affect cached "
        "indicator values) changed the cache code_hash — needless Cribado "
        f"invalidation. h_before={h_before} h_after={h_after}"
    )


def test_execution_mode_default_does_not_change_cache_hash():
    """Execution-only field (execution_mode) must NOT perturb the code hash."""
    original = CONFIG_PATH.read_text(encoding="utf-8")
    assert 'execution_mode: ExecutionMode = "nautilus_trade_fill"' in original

    h_before = _compute_hash_for_backend_nautilus()

    flipped = original.replace(
        'execution_mode: ExecutionMode = "nautilus_trade_fill"',
        'execution_mode: ExecutionMode = "compat_fixed_slippage"',
    )
    assert flipped != original

    h_after = _with_patched_config(
        original, flipped, _compute_hash_for_backend_nautilus
    )

    assert h_before == h_after, (
        "Flipping execution_mode default changed the cache code_hash — "
        f"execution-only field must be excluded. h_before={h_before} h_after={h_after}"
    )


def test_slippage_pct_default_does_not_change_cache_hash():
    """Execution-only field (slippage_pct) must NOT perturb the code hash."""
    original = CONFIG_PATH.read_text(encoding="utf-8")
    assert "slippage_pct: float = 0.01" in original

    h_before = _compute_hash_for_backend_nautilus()

    flipped = original.replace(
        "slippage_pct: float = 0.01",
        "slippage_pct: float = 0.05",
    )
    assert flipped != original

    h_after = _with_patched_config(
        original, flipped, _compute_hash_for_backend_nautilus
    )

    assert h_before == h_after, (
        "Flipping slippage_pct default changed the cache code_hash — "
        f"execution-only field must be excluded. h_before={h_before} h_after={h_after}"
    )


def test_imbalance_warmup_enabled_default_still_changes_cache_hash():
    """Cache-relevant field (imbalance_warmup_enabled) MUST still perturb the hash."""
    original = CONFIG_PATH.read_text(encoding="utf-8")
    assert "imbalance_warmup_enabled: bool = False" in original

    h_before = _compute_hash_for_backend_nautilus()

    flipped = original.replace(
        "imbalance_warmup_enabled: bool = False",
        "imbalance_warmup_enabled: bool = True",
    )
    assert flipped != original

    h_after = _with_patched_config(
        original, flipped, _compute_hash_for_backend_nautilus
    )

    assert h_before != h_after, (
        "Flipping imbalance_warmup_enabled (cache-relevant — shapes warmup "
        "aggTrades replay fed into the cached registry stream) did NOT change "
        "the cache code_hash. The hash must not be blind to indicator-relevant "
        f"config changes. h_before={h_before} h_after={h_after}"
    )


def test_mode_default_still_changes_cache_hash():
    """Cache-relevant field (mode) MUST still perturb the hash."""
    original = CONFIG_PATH.read_text(encoding="utf-8")
    assert 'mode: str = "fast"' in original

    h_before = _compute_hash_for_backend_nautilus()

    flipped = original.replace(
        'mode: str = "fast"',
        'mode: str = "precise"',
    )
    assert flipped != original

    h_after = _with_patched_config(
        original, flipped, _compute_hash_for_backend_nautilus
    )

    assert h_before != h_after, (
        "Flipping the `mode` default (cache-relevant — selects data replay "
        "mode) did NOT change the cache code_hash. "
        f"h_before={h_before} h_after={h_after}"
    )


def test_indicator_dir_change_still_changes_hash_regression():
    """Regression: indicator dir changes must still change the hash (no over-exclusion)."""
    project_root = Path(__file__).resolve().parent.parent.parent
    general_dir = project_root / "backend_nautilus" / "indicators" / "general"
    py_files = sorted(general_dir.rglob("*.py"))
    if not py_files:
        pytest.skip("No .py files found in indicators/general — skip regression check")

    some_file = py_files[0]
    original_content = some_file.read_bytes()
    modified_content = original_content + b"\n# sentinel-regression\n"
    some_file.write_bytes(modified_content)
    try:
        h1 = _compute_hash_for_backend_nautilus()
    finally:
        some_file.write_bytes(original_content)

    h2 = _compute_hash_for_backend_nautilus()
    assert h1 != h2, (
        f"Indicator file change in {some_file.name} did NOT change the hash — "
        "regression in hash coverage."
    )
