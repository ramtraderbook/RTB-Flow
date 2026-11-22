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

from backend_nautilus.backtest.cache import (
    _compute_hash_for_backend_nautilus,
    _config_cache_relevant_source,
)

CONFIG_PATH = (
    Path(__file__).resolve().parent.parent / "backtest" / "config.py"
)


@pytest.fixture(autouse=True)
def isolated_hash_tree(tmp_path, monkeypatch):
    from backend_nautilus.tests.test_code_hash_coverage import _copy_hashed_inputs_to
    root = Path(__file__).resolve().parents[2]
    _copy_hashed_inputs_to(tmp_path, root)
    compute = _compute_hash_for_backend_nautilus
    monkeypatch.setitem(globals(), 'CONFIG_PATH', tmp_path / 'backend_nautilus/backtest/config.py')
    monkeypatch.setitem(globals(), '_compute_hash_for_backend_nautilus', lambda: compute(tmp_path))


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


def test_renamed_whitelisted_field_falls_back_to_whole_file_hash():
    """Partial whitelist match (a field renamed without updating the whitelist)
    must trigger the whole-file fallback, not silently drop the renamed field.

    If a future edit renames `mode` to `data_mode` without updating the
    (now-retired) cache-relevant whitelist, the AST walk still matches the
    other 7 whitelisted names, so a naive implementation never falls back — the
    renamed (cache-relevant) field silently drops out of the hash and a value
    change on it goes undetected, producing a stale Cribado cache. The
    integrity check must catch the partial match and fall back to hashing the
    whole file, so a value change on the renamed field DOES perturb the hash.
    """
    original = CONFIG_PATH.read_text(encoding="utf-8")
    assert 'mode: str = "fast"' in original

    renamed = original.replace(
        'mode: str = "fast"               # "precise" (tick-by-tick), "fast" (klines 1m), "full" (tick + depth)',
        'data_mode: str = "fast"          # "precise" (tick-by-tick), "fast" (klines 1m), "full" (tick + depth)',
    )
    assert renamed != original

    h_renamed = _with_patched_config(
        original, renamed, _compute_hash_for_backend_nautilus
    )

    renamed_and_changed = renamed.replace(
        'data_mode: str = "fast"          # "precise" (tick-by-tick), "fast" (klines 1m), "full" (tick + depth)',
        'data_mode: str = "precise"       # "precise" (tick-by-tick), "fast" (klines 1m), "full" (tick + depth)',
    )
    assert renamed_and_changed != renamed

    h_renamed_and_changed = _with_patched_config(
        original, renamed_and_changed, _compute_hash_for_backend_nautilus
    )

    assert h_renamed != h_renamed_and_changed, (
        "A whitelisted field renamed (mode -> data_mode) without updating "
        "the cache-relevant whitelist caused a partial whitelist match. The "
        "hash must fall back to whole-file hashing in this case, so a value "
        "change on the renamed field still perturbs the hash. Instead the "
        "renamed field was silently dropped and the value change went "
        f"undetected. h_renamed={h_renamed} h_renamed_and_changed={h_renamed_and_changed}"
    )


def test_new_unclassified_field_fails_closed_and_still_changes_hash():
    """A NEW BacktestConfig field that nobody classified must fail CLOSED.

    Judgment-day gap: the (now-retired) cache-relevant whitelist constant was
    a whitelist. It only guarded against a whitelisted field disappearing
    (whole-file fallback) or being renamed (partial-match fallback, hardened
    above). But it was fail-OPEN to a brand-new field: if a future
    BacktestConfig field is added that DOES shape the cached indicator
    stream, and nobody remembers to classify it, the field is invisible to
    the AST walk (it only ever looks for names inside the whitelist) — the field
    silently never enters the hash. A cache that should invalidate on that
    field's value changing stays stale — the worst failure class (stale
    cache serves wrong indicator data for edge screening) is silently masked
    while looking healthy (log-level warning at most, no test coverage).

    This test simulates exactly that: adds a brand-new field
    (`future_indicator_seed_days`) to config.py WITHOUT touching any
    classification set, then asserts the hash CHANGES when that new field's
    value changes. On the current whitelist-only implementation this FAILS
    (hash stays identical — the new field is invisible/fail-open). After the
    fix (fail-closed default), the new field must enter the hash by default.
    """
    original = CONFIG_PATH.read_text(encoding="utf-8")
    assert "imbalance_warmup_trades: Optional[List[dict[str, Any]]] = None" in original

    with_new_field = original.replace(
        "imbalance_warmup_trades: Optional[List[dict[str, Any]]] = None",
        (
            "imbalance_warmup_trades: Optional[List[dict[str, Any]]] = None\n"
            "\n"
            "    # NEW field added by this test, deliberately NOT added to any\n"
            "    # classification set (whitelist/blacklist) — simulates a future\n"
            "    # dev forgetting to classify a cache-relevant addition.\n"
            "    future_indicator_seed_days: int = 7"
        ),
    )
    assert with_new_field != original

    h_new_field = _with_patched_config(
        original, with_new_field, _compute_hash_for_backend_nautilus
    )

    with_new_field_changed = with_new_field.replace(
        "future_indicator_seed_days: int = 7",
        "future_indicator_seed_days: int = 14",
    )
    assert with_new_field_changed != with_new_field

    h_new_field_changed = _with_patched_config(
        original, with_new_field_changed, _compute_hash_for_backend_nautilus
    )

    assert h_new_field != h_new_field_changed, (
        "A brand-new, unclassified BacktestConfig field changed value but the "
        "cache code_hash stayed identical — the whitelist is fail-OPEN to new "
        "fields. A cache that should invalidate on this field's value stays "
        "stale, silently serving wrong indicator data for Cribado screening. "
        f"h_new_field={h_new_field} h_new_field_changed={h_new_field_changed}"
    )


def test_all_found_fields_blacklisted_falls_back_to_whole_file_hash(tmp_path):
    """JD-B-001 — if EVERY annotated field found is execution-only (blacklisted),
    `snippets` collapses to empty and the old code hashed b"" (an empty,
    permanently-blind cache-relevant hash). A config change could then never
    invalidate the cache. Must fall back to whole-file hashing instead,
    exactly like the found_fields-empty branch.
    """
    fake_config = tmp_path / "config.py"
    fake_config.write_text(
        "class BacktestConfig:\n"
        "    strategy_file: str = \"x\"\n"
        "    strategy_name: str = \"y\"\n"
        "    leverage: int = 5\n",
        encoding="utf-8",
    )
    # All three fields (strategy_file, strategy_name, leverage) are in
    # _CACHE_EXECUTION_ONLY_CONFIG_FIELDS — found_fields is non-empty but
    # snippets is empty.
    h1 = _config_cache_relevant_source(fake_config)
    assert h1 == fake_config.read_bytes(), (
        "Expected whole-file fallback (all found fields blacklisted), got a "
        f"different/empty hash source: {h1!r}"
    )

    # Changing an execution-only field's value must now ALSO perturb this
    # source hash (whole-file fallback is coarser than the snippet path —
    # acceptable per the fail-closed design: extra invalidation, never stale).
    fake_config.write_text(
        "class BacktestConfig:\n"
        "    strategy_file: str = \"x\"\n"
        "    strategy_name: str = \"y\"\n"
        "    leverage: int = 10\n",
        encoding="utf-8",
    )
    h2 = _config_cache_relevant_source(fake_config)
    assert h1 != h2, "Whole-file fallback must reflect the changed byte content"


def test_indicator_dir_change_still_changes_hash_regression():
    """Regression: indicator dir changes must still change the hash (no over-exclusion)."""
    project_root = CONFIG_PATH.parents[2]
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
