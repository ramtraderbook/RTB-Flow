"""Structural exhaustion parity test (hard-blocking) — slice 2 PR3.

Unlike DOM/walls, `ExhaustionActor` keeps the legacy `mean(qtys) *
EXHAUSTION_RATIO` threshold VERBATIM (scale-invariant, bucket-safe as-is —
no z-MAD switch). Parity is therefore against EXACT EQUALITY vs the legacy
`ExhaustionDetector` (backend/indicators/depth/exhaustion.py), driven on the
SAME bucketed bids/asks/mid_price built from the real fixture:

1. Producer check: the actor must WRITE all 7 registry keys via `on_data()`
   (feedback_verify_producer_not_just_consumer).
2. Exact equality per throttled snapshot: bools/signal/nearest exact, zone
   qtys via math.isclose.
3. Non-degeneracy: some snapshots show exhaustion, not all/none.
4. Mutation test: patch `EXHAUSTION_RATIO` -> parity hard-fails (teeth check).
"""
from __future__ import annotations

import math

import pandas as pd
import pytest

from backend_nautilus.data.catalog_helpers import bucketed_depth_from_df, make_instrument
from backend_nautilus.indicators.depth import exhaustion_actor as exhaustion_actor_mod
from backend_nautilus.indicators.depth.exhaustion_actor import (
    DEPTH_INDICATOR_THROTTLE_S,
    ExhaustionActor,
)
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

from backend.indicators.depth.exhaustion import ExhaustionDetector

REQUIRED_DATA_FILES = ("btcusdt/depth_snapshots/2026-03-19.parquet",)
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = None
    _DATA_AVAILABLE = False

_EXHAUSTION_KEYS = (
    "exhaustion_above", "exhaustion_below", "exhaustion_above_zones",
    "exhaustion_below_zones", "exhaustion_nearest_above",
    "exhaustion_nearest_below", "exhaustion_signal",
)


def _load_real_window(n_rows: int = 300) -> pd.DataFrame:
    path = DATA_DIR / "btcusdt" / "depth_snapshots" / "2026-03-19.parquet"
    df = pd.read_parquet(path)
    return df.sort_values("timestamp").reset_index(drop=True).iloc[:n_rows]


def _row_to_bids_asks(row) -> tuple[dict[float, float], dict[float, float]]:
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


def _zones_match(a: list[dict], b: list[dict]) -> str | None:
    if len(a) != len(b):
        return f"zone count mismatch: nautilus={len(a)} legacy={len(b)}"
    for za, zb in zip(a, b):
        if za["start"] != zb["start"] or za["end"] != zb["end"] or za["count"] != zb["count"]:
            return f"zone mismatch: nautilus={za} legacy={zb}"
        if not math.isclose(za["avg_qty"], zb["avg_qty"], rel_tol=1e-9, abs_tol=1e-9):
            return f"zone avg_qty mismatch: nautilus={za['avg_qty']} legacy={zb['avg_qty']}"
    return None


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
class TestStructuralExhaustionParityRealData:
    def test_all_7_keys_exact_match_legacy_detector_at_every_throttled_snapshot(self):
        df = _load_real_window()
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = ExhaustionActor(registry=registry)
        legacy = ExhaustionDetector()

        last_publish_s = float("-inf")
        first_mismatch: str | None = None
        checked = 0

        for row in df.itertuples(index=False):
            snapshot = bucketed_depth_from_df(row, instrument)
            actor.on_data(snapshot)  # producer check: actor must WRITE keys via on_data

            now_s = snapshot.ts_event / 1e9
            if now_s - last_publish_s < DEPTH_INDICATOR_THROTTLE_S:
                continue
            last_publish_s = now_s

            bids, asks = _row_to_bids_asks(row)
            legacy.update(bids, asks, snapshot.mark_price)
            expected = legacy.get_indicators()
            checked += 1

            for key in ("exhaustion_above", "exhaustion_below", "exhaustion_signal"):
                n_val = registry.get(key)
                e_val = expected[key]
                if n_val != e_val:
                    first_mismatch = f"ts={row.timestamp} {key}: nautilus={n_val} legacy={e_val}"
                    break
            if first_mismatch:
                break

            for key in ("exhaustion_nearest_above", "exhaustion_nearest_below"):
                n_val = registry.get(key)
                e_val = expected[key]
                if n_val is None or e_val is None:
                    if n_val != e_val:
                        first_mismatch = f"ts={row.timestamp} {key}: nautilus={n_val} legacy={e_val}"
                        break
                    continue
                if not math.isclose(n_val, e_val, rel_tol=1e-9, abs_tol=1e-9):
                    first_mismatch = f"ts={row.timestamp} {key}: nautilus={n_val} legacy={e_val}"
                    break
            if first_mismatch:
                break

            for key in ("exhaustion_above_zones", "exhaustion_below_zones"):
                mismatch = _zones_match(registry.get(key), expected[key])
                if mismatch:
                    first_mismatch = f"ts={row.timestamp} {key}: {mismatch}"
                    break
            if first_mismatch:
                break

        assert checked > 0, "no throttled snapshots processed from the real fixture window"
        assert first_mismatch is None, f"Structural exhaustion parity mismatch (first divergence): {first_mismatch}"

    def test_producer_check_actor_writes_all_7_keys(self):
        """The actor must WRITE the registry keys via on_data() — not merely
        expose them if pre-populated (feedback_verify_producer_not_just_consumer)."""
        df = _load_real_window(n_rows=5)
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = ExhaustionActor(registry=registry)

        for key in _EXHAUSTION_KEYS:
            assert registry.get(key) is None, f"'{key}' must be unset before on_data()"

        row = next(df.itertuples(index=False))
        snapshot = bucketed_depth_from_df(row, instrument)
        actor.on_data(snapshot)

        for key in _EXHAUSTION_KEYS:
            # NOT None-degradation: all 7 keys are recoverable and must be
            # written to a concrete value (bool/list/str), never left unset.
            assert key in registry._store, f"'{key}' was never written by on_data()"

    def test_non_degeneracy_some_snapshots_flag_exhaustion_not_all_or_none(self):
        df = _load_real_window()
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = ExhaustionActor(registry=registry)

        saw_exhaustion = False
        saw_no_exhaustion = False

        for row in df.itertuples(index=False):
            snapshot = bucketed_depth_from_df(row, instrument)
            actor.on_data(snapshot)

            signal = registry.get("exhaustion_signal")
            if signal is None:
                continue
            if signal != "NONE":
                saw_exhaustion = True
            else:
                saw_no_exhaustion = True

        assert saw_exhaustion, "non-degeneracy: expected at least one snapshot flagging exhaustion"
        assert saw_no_exhaustion, "non-degeneracy: expected at least one snapshot NOT flagging exhaustion"

    def test_mutation_exhaustion_ratio_change_fails_the_gate(self):
        """Mutation check: prove the parity gate has teeth (DOM/walls idiom).

        Monkeypatches the actor-side `EXHAUSTION_RATIO` to a wildly different
        value, so its threshold diverges from the legacy detector's verbatim
        constant, then confirms the same comparison used in the exact-equality
        test WOULD hard-fail before reverting the mutation.
        """
        df = _load_real_window(n_rows=50)
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = ExhaustionActor(registry=registry)
        legacy = ExhaustionDetector()

        original_ratio = exhaustion_actor_mod.EXHAUSTION_RATIO
        exhaustion_actor_mod.EXHAUSTION_RATIO = 0.9  # actor now diverges from legacy's 0.2
        try:
            first_mismatch: str | None = None
            last_publish_s = float("-inf")
            for row in df.itertuples(index=False):
                snapshot = bucketed_depth_from_df(row, instrument)
                actor.on_data(snapshot)

                now_s = snapshot.ts_event / 1e9
                if now_s - last_publish_s < DEPTH_INDICATOR_THROTTLE_S:
                    continue
                last_publish_s = now_s

                bids, asks = _row_to_bids_asks(row)
                legacy.update(bids, asks, snapshot.mark_price)
                expected = legacy.get_indicators()

                n_signal = registry.get("exhaustion_signal")
                e_signal = expected["exhaustion_signal"]
                if n_signal != e_signal:
                    first_mismatch = f"ts={row.timestamp} exhaustion_signal: nautilus={n_signal} legacy={e_signal}"
                    break
        finally:
            exhaustion_actor_mod.EXHAUSTION_RATIO = original_ratio

        assert first_mismatch is not None, (
            "Mutation (EXHAUSTION_RATIO 0.2->0.9) should have produced a structural "
            "mismatch — if it didn't, the parity gate has no teeth."
        )
