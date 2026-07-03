"""Structural DOM parity test (hard-blocking) — PR3 Task 6.1.

Covers spec "Structural DOM Parity on Real Data (Hard-Blocking)" + fidelity
spec "Depth Structural Parity Gate (DOM), Real-Data Fixtures Only"; design D6.

Scope statement (per tasks.md Task 6.1): because `_build_dom_aggregate()`
(backend_nautilus/indicators/depth/depth_actor.py) is a near-verbatim port of
legacy `DOMProcessor.update()`/`_build_levels()` (backend/indicators/depth/
dom.py), this test is a **structural port-preservation check**, not two
independently-authored implementations converging by accident. Genuine
independence still exists at the harness level:

- The reference side drives the **legacy `DOMProcessor` directly**
  (`update()` + `get_indicators()`), a completely separate code path from
  `DepthSnapshotActor.on_data(...)` under test.
- Both run on the identical bucketed bytes read from the same real recorded
  parquet window (`backend_nautilus/tests/fixtures/data/btcusdt/
  depth_snapshots/2026-03-19.parquet` — a genuine 300-row slice of production
  depth_snapshots data, not synthetic; per finding Engram #2300, synthetic
  fixtures previously hid the raw-vs-bucketed data-model mismatch).

This satisfies:
- `feedback_verify_final_outputs_not_just_artifacts` — open real outputs
  (registry values written by the actor), don't just compare two views of
  one code path.
- `feedback_verify_producer_not_just_consumer` — assert the actor actually
  **writes** the registry keys via `on_data()`, not just that the calculator
  function returns correct numbers in isolation.
"""
from __future__ import annotations

import math

import pandas as pd
import pytest

from backend_nautilus.data.catalog_helpers import bucketed_depth_from_df, make_instrument
from backend_nautilus.indicators.depth import depth_actor as depth_actor_mod
from backend_nautilus.indicators.depth.depth_actor import (
    DEPTH_INDICATOR_THROTTLE_S,
    DepthSnapshotActor,
)
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

from backend.indicators.depth.dom import DOMProcessor

REQUIRED_DATA_FILES = ("btcusdt/depth_snapshots/2026-03-19.parquet",)
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = None
    _DATA_AVAILABLE = False

_RECOVERABLE_KEYS = (
    "dom_levels",
    "dom_bid_total",
    "dom_ask_total",
    "dom_ratio",
    "dom_imbalance_pct",
    "dom_pressure",
    "dom_mid_price",
    "dom_best_ask",
)
_UNRECOVERABLE_KEYS = ("dom_best_bid", "dom_spread", "dom_spread_ticks")


def _load_real_window(n_rows: int = 300) -> pd.DataFrame:
    """Real recorded depth_snapshots rows — NOT synthetic (spec rejection scenario)."""
    path = DATA_DIR / "btcusdt" / "depth_snapshots" / "2026-03-19.parquet"
    df = pd.read_parquet(path)
    return df.sort_values("timestamp").reset_index(drop=True).iloc[:n_rows]


def _row_to_bids_asks(row) -> tuple[dict[float, float], dict[float, float]]:
    """Rebuild the {price: qty} dicts the recorder split into bid_price_N/bid_qty_N
    columns — the same shape DOMProcessor.update() expects. Drops the recorder's
    price<=0/qty<=0 padding, matching bucketed_depth_from_df()'s `_valid_buckets`.
    """
    bids: dict[float, float] = {}
    asks: dict[float, float] = {}
    for i in range(20):
        bp = float(getattr(row, f"bid_price_{i}"))
        bq = float(getattr(row, f"bid_qty_{i}"))
        if bp > 0 and bq > 0:
            bids[bp] = bids.get(bp, 0.0) + bq
        ap = float(getattr(row, f"ask_price_{i}"))
        aq = float(getattr(row, f"ask_qty_{i}"))
        if ap > 0 and aq > 0:
            asks[ap] = asks.get(ap, 0.0) + aq
    return bids, asks


def _levels_match(nautilus_levels: list[dict], legacy_levels: list[dict]) -> str | None:
    """Return None if structurally identical, else a diagnostic string naming the mismatch."""
    if len(nautilus_levels) != len(legacy_levels):
        return f"level count mismatch: nautilus={len(nautilus_levels)} legacy={len(legacy_levels)}"
    for n_lvl, l_lvl in zip(nautilus_levels, legacy_levels):
        if n_lvl["price"] != l_lvl["price"]:
            return f"price mismatch at bucket: nautilus={n_lvl['price']} legacy={l_lvl['price']}"
        if not math.isclose(n_lvl["bid_qty"], l_lvl["bid_qty"], rel_tol=1e-9, abs_tol=1e-9):
            return f"bid_qty mismatch @ {n_lvl['price']}: nautilus={n_lvl['bid_qty']} legacy={l_lvl['bid_qty']}"
        if not math.isclose(n_lvl["ask_qty"], l_lvl["ask_qty"], rel_tol=1e-9, abs_tol=1e-9):
            return f"ask_qty mismatch @ {n_lvl['price']}: nautilus={n_lvl['ask_qty']} legacy={l_lvl['ask_qty']}"
    return None


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
class TestStructuralDomParityRealData:
    def test_eight_recoverable_keys_match_legacy_at_every_timestamp(self):
        """Throttle-discipline note (G4a, zone-#3): `DepthSnapshotActor.on_data`
        publishes at most once every `DEPTH_INDICATOR_THROTTLE_S` (sim-time) —
        rows within the throttle window leave the registry UNCHANGED (stale,
        from the previous publish). Comparing every input row against a FRESH
        per-row legacy value (as this test previously did) can compare a stale
        actor snapshot vs a fresh legacy one when fixture rows are <500ms
        apart, producing false green/red. Mirrors the throttle-discipline
        filtering already used in `test_walls_parity.py` /
        `test_stacking_parity.py`: only compare on rows where the actor
        actually publishes.
        """
        df = _load_real_window()
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)
        legacy_dom = DOMProcessor(group_size=depth_actor_mod.GROUP_SIZE)

        last_publish_s = float("-inf")
        first_mismatch: str | None = None
        checked = 0
        for row in df.itertuples(index=False):
            snapshot = bucketed_depth_from_df(row, instrument)
            actor.on_data(snapshot)

            now_s = snapshot.ts_event / 1e9
            if now_s - last_publish_s < DEPTH_INDICATOR_THROTTLE_S:
                continue
            last_publish_s = now_s

            bids, asks = _row_to_bids_asks(row)
            legacy_dom.update(bids, asks)
            legacy = legacy_dom.get_indicators()

            checked += 1

            n_levels = registry.get("dom_levels")
            mismatch = _levels_match(n_levels, legacy["dom_levels"])
            if mismatch:
                first_mismatch = f"ts={row.timestamp} dom_levels: {mismatch}"
                break

            for key in ("dom_bid_total", "dom_ask_total"):
                n_val = registry.get(key)
                l_val = legacy[key]
                if not math.isclose(n_val, l_val, rel_tol=1e-9, abs_tol=1e-9):
                    first_mismatch = f"ts={row.timestamp} {key}: nautilus={n_val} legacy={l_val}"
                    break
            if first_mismatch:
                break

            for key in ("dom_ratio", "dom_imbalance_pct"):
                n_val = registry.get(key)
                l_val = legacy[key]
                if not math.isclose(n_val, l_val, rel_tol=1e-6, abs_tol=1e-6):
                    first_mismatch = f"ts={row.timestamp} {key}: nautilus={n_val} legacy={l_val}"
                    break
            if first_mismatch:
                break

            if registry.get("dom_pressure") != legacy["dom_pressure"]:
                first_mismatch = (
                    f"ts={row.timestamp} dom_pressure: "
                    f"nautilus={registry.get('dom_pressure')} legacy={legacy['dom_pressure']}"
                )
                break

            # dom_mid_price is sourced from mark_price (design D2), NOT the legacy
            # bucket-floor mid — verify against the row's own mark_price, not legacy_dom.
            n_mid = registry.get("dom_mid_price")
            if not math.isclose(n_mid, float(row.mark_price), rel_tol=1e-9, abs_tol=1e-9):
                first_mismatch = f"ts={row.timestamp} dom_mid_price: nautilus={n_mid} row.mark_price={row.mark_price}"
                break

            # dom_best_ask — nearest ask bucket, bucket-granular (design D2 asymmetry).
            n_best_ask = registry.get("dom_best_ask")
            l_best_ask = legacy["dom_best_ask"]
            if n_best_ask["price"] != l_best_ask["price"] or not math.isclose(
                n_best_ask["qty"], l_best_ask["qty"], rel_tol=1e-9, abs_tol=1e-9
            ):
                first_mismatch = f"ts={row.timestamp} dom_best_ask: nautilus={n_best_ask} legacy={l_best_ask}"
                break

        assert checked > 0, "no rows processed from the real fixture window"
        assert first_mismatch is None, (
            f"Structural DOM parity mismatch (first divergence): {first_mismatch}"
        )

    def test_three_unrecoverable_keys_none_and_warning_fires(self, caplog):
        import logging

        df = _load_real_window()
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)

        with caplog.at_level(logging.WARNING, logger="backend_nautilus.indicators.depth.depth_actor"):
            for row in df.itertuples(index=False):
                snapshot = bucketed_depth_from_df(row, instrument)
                actor.on_data(snapshot)

                for key in _UNRECOVERABLE_KEYS:
                    assert registry.get(key) is None, (
                        f"ts={row.timestamp} {key} should be None (unrecoverable from bucketed source)"
                    )

        warnings = [r for r in caplog.records if "unavailable from" in r.message]
        assert len(warnings) >= 1, "coverage warning must fire at least once over the real window"

    def test_mutation_bucket_size_change_fails_the_gate(self):
        """Mutation check: prove the parity gate has teeth.

        Temporarily patches the Nautilus-side bucketing function (`_bucket`)
        to group by $250 instead of $100 so its aggregation diverges from
        legacy's fixed $100 grouping, then confirms the same comparison used
        above WOULD hard-fail — naming the first divergent timestamp/bucket —
        before reverting the mutation. Note: `GROUP_SIZE` alone can't be
        monkeypatched here — `_bucket`'s `group_size` default is bound at
        def-time, not re-read at call-time — so `_bucket` itself is replaced.
        """
        df = _load_real_window(n_rows=20)
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = DepthSnapshotActor(registry=registry)
        legacy_dom = DOMProcessor(group_size=100)

        original_bucket = depth_actor_mod._bucket

        def _mutated_bucket(price: float, group_size: int = 250) -> float:
            return math.floor(price / group_size) * group_size

        depth_actor_mod._bucket = _mutated_bucket  # mutate: actor now buckets by $250, legacy stays $100
        try:
            first_mismatch: str | None = None
            for row in df.itertuples(index=False):
                snapshot = bucketed_depth_from_df(row, instrument)
                actor.on_data(snapshot)

                bids, asks = _row_to_bids_asks(row)
                legacy_dom.update(bids, asks)
                legacy = legacy_dom.get_indicators()

                mismatch = _levels_match(registry.get("dom_levels"), legacy["dom_levels"])
                if mismatch:
                    first_mismatch = f"ts={row.timestamp} dom_levels: {mismatch}"
                    break
        finally:
            depth_actor_mod._bucket = original_bucket

        assert first_mismatch is not None, (
            "Mutation (bucket size $100->$250) should have produced a structural "
            "mismatch — if it didn't, the parity gate has no teeth."
        )
