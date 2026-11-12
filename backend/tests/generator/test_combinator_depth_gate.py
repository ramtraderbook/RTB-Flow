"""Integration coverage: Cribado has no depth feed, even for ported actors."""
from __future__ import annotations

from backend.generator.combinator import StrategyCombinator
from backend.generator.models import CombinatorConfig
from backend.generator.nautilus_indicator_gate import is_cribado_supported


def _wide_depth_config() -> CombinatorConfig:
    # Widen direction/timeframes so the ONLY thing that can drop a depth entry is the
    # per-key Cribado gate (not a direction/tf mismatch).
    return CombinatorConfig(
        modules=["depth", "orderflow", "general"],
        backtest_mode="precise",
        direction="BOTH",
        timeframes=["5m", "15m", "1h", "4h", "1D"],
    )


def test_filter_catalog_drops_all_depth_entries_without_dropping_non_depth() -> None:
    combinator = StrategyCombinator()

    depth_entries = [e for e in combinator._catalog if e["module"] == "depth"]
    assert depth_entries, "the fixture must actually contain depth candidates"
    assert not any(is_cribado_supported("depth", e["name"]) for e in depth_entries)
    unported = depth_entries

    filtered_names = {e["name"] for e in combinator._filter_catalog(_wide_depth_config())}

    assert filtered_names, "valid non-depth candidates must still survive"
    assert not filtered_names.intersection(e["name"] for e in depth_entries)
    # No depth key survives: actor support does not provide a cache depth feed.
    for e in unported:
        assert e["name"] not in filtered_names, (
            f"unported depth key {e['name']!r} leaked into _filter_catalog output"
        )
    # Every depth entry that DID survive is Cribado-supported.
    for name in (n for n in filtered_names):
        # only assert on depth-module names actually in the catalog
        entry = next((e for e in depth_entries if e["name"] == name), None)
        if entry is not None:
            assert is_cribado_supported("depth", name), (
                f"unsupported depth key {name!r} survived the filter"
            )


def test_is_required_available_gates_depth_per_key() -> None:
    config = _wide_depth_config()
    combinator = StrategyCombinator()
    from backend.generator.combinator import _is_required_available

    depth_entries = [e for e in combinator._catalog if e["module"] == "depth"]
    for e in depth_entries:
        supported = is_cribado_supported("depth", e["name"])
        # An unported depth entry must never be reported available; a ported one may
        # still fail on direction/tf, so we only assert the negative direction here.
        if not supported:
            assert not _is_required_available(e, config, config.direction), (
                f"unported depth key {e['name']!r} reported available"
            )
