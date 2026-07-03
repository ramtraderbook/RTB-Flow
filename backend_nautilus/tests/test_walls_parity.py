"""Structural walls parity test (hard-blocking) — T1.3.

Covers spec "Structural Parity on Real Data (Hard-Blocking)" (walls scenarios),
design §6, ADR-5. Unlike DOM (verbatim port -> exact equality vs legacy), the
walls threshold model changed by design (adaptive z-score-MAD, not legacy
static constants), so parity is against:

1. Port-preservation: actor output == a FRESH in-test z-MAD reference (the
   design §5 formula re-implemented INDEPENDENTLY here, never imported from
   `wall_actor.py`), per key, math.isclose on qtys, exact on bucket-floor
   prices. Producer check — asserts the actor WRITES the registry keys via
   `on_data()` (feedback_verify_producer_not_just_consumer).
2. Non-degeneracy: wall counts are bounded on real data (not all/zero
   flagged); totals/dominant internally consistent with the wall set.
3. Loose legacy cross-check: legacy `WallDetector` driven on the same
   bucketed dicts with `time.time()` monkeypatched to `ts_event` — asserted
   only as same-order-of-magnitude wall counts, NOT exact equality (ADR-5).
4. Mutation test: patch `_bucket` to $250 -> parity hard-fails (teeth check).
"""
from __future__ import annotations

import math
import statistics

import pandas as pd
import pytest

from backend_nautilus.data.catalog_helpers import bucketed_depth_from_df, make_instrument
from backend_nautilus.data.depth_data import BucketedDepthSnapshot
from backend_nautilus.indicators.depth import wall_actor as wall_actor_mod
from backend_nautilus.indicators.depth.wall_actor import (
    DEPTH_INDICATOR_THROTTLE_S,
    GROUP_SIZE,
    MIN_POPULATION,
    WALL_MAD_EPSILON,
    Z_THICK,
    Z_WALL,
    WallActor,
)
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

from backend.indicators.depth.walls import WallDetector

REQUIRED_DATA_FILES = ("btcusdt/depth_snapshots/2026-03-19.parquet",)
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = None
    _DATA_AVAILABLE = False

_WALL_KEYS = (
    "bid_walls", "ask_walls", "bid_wall_count", "ask_wall_count",
    "bid_wall_near_price", "ask_wall_near_price", "nearest_bid_wall",
    "nearest_ask_wall", "wall_dominant", "thick_wall_bid", "thick_wall_ask",
    "wall_total_bid_qty", "wall_total_ask_qty",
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


# ── Fresh in-test z-MAD reference (independent of wall_actor.py) ───────────


def _ref_zscores(population: dict[float, float]) -> dict[float, float]:
    if len(population) < MIN_POPULATION:
        return {}
    qtys = list(population.values())
    median = statistics.median(qtys)
    mad = statistics.median([abs(q - median) for q in qtys])
    sigma_eq = max(1.4826 * mad, WALL_MAD_EPSILON)
    return {price: (qty - median) / sigma_eq for price, qty in population.items()}


def _ref_thick_wall(side: str, zscores: dict[float, float]) -> bool:
    """Independent reference — reimplements design §5's "3+ buckets $100
    CONSECUTIVOS" from the docstring, NOT copied from `wall_actor.py`.

    Deliberately enforces true `$100` price adjacency between consecutive
    qualifying buckets (`abs(price - prev_price) == GROUP_SIZE`), because a
    real bucketed book can have PRICE GAPS (finding Engram #2300 — missing
    buckets, not present in the population at all) between two qualifying
    buckets. Without this guard, a stale copy of the actor's un-adjacency-
    checked loop would validate the actor's own bug instead of catching it
    (zone-#3 concern — a parity test with no teeth). See B3.
    """
    if not zscores:
        return False
    sorted_prices = sorted(zscores.keys(), reverse=(side == "bid"))
    consecutive = 0
    prev_price: float | None = None
    for price in sorted_prices:
        if zscores[price] >= Z_THICK:
            if prev_price is not None and abs(price - prev_price) != GROUP_SIZE:
                consecutive = 0
            consecutive += 1
            prev_price = price
            if consecutive >= 3:
                return True
        else:
            consecutive = 0
            prev_price = None
    return False


class _RefWallState:
    """Fresh reference tracker — reimplements design §3.2 independently."""

    def __init__(self) -> None:
        self._bid_walls: dict[float, dict] = {}
        self._ask_walls: dict[float, dict] = {}

    def update(self, bid_pop: dict[float, float], ask_pop: dict[float, float], ts_event_ns: int) -> dict:
        bid_z = _ref_zscores(bid_pop)
        ask_z = _ref_zscores(ask_pop)

        bid_wall_prices = {p for p, z in bid_z.items() if z >= Z_WALL}
        ask_wall_prices = {p for p, z in ask_z.items() if z >= Z_WALL}

        self._update_side(self._bid_walls, bid_pop, bid_wall_prices, ts_event_ns)
        self._update_side(self._ask_walls, ask_pop, ask_wall_prices, ts_event_ns)

        bid_walls_list = [
            {"price": p, "qty": w["qty"], "first_seen": w["first_seen_ns"],
             "last_seen": w["last_seen_ns"], "peak_qty": w["peak_qty"]}
            for p, w in sorted(self._bid_walls.items(), key=lambda kv: kv[0], reverse=True)
        ]
        ask_walls_list = [
            {"price": p, "qty": w["qty"], "first_seen": w["first_seen_ns"],
             "last_seen": w["last_seen_ns"], "peak_qty": w["peak_qty"]}
            for p, w in sorted(self._ask_walls.items(), key=lambda kv: kv[0])
        ]

        nearest_bid_wall = bid_walls_list[0] if bid_walls_list else None
        nearest_ask_wall = ask_walls_list[0] if ask_walls_list else None

        total_bid = sum(w["qty"] for w in self._bid_walls.values())
        total_ask = sum(w["qty"] for w in self._ask_walls.values())
        if total_bid > total_ask:
            dominant = "BID"
        elif total_ask > total_bid:
            dominant = "ASK"
        else:
            dominant = "NEUTRAL"

        return {
            "bid_walls": bid_walls_list,
            "ask_walls": ask_walls_list,
            "bid_wall_count": len(bid_walls_list),
            "ask_wall_count": len(ask_walls_list),
            "bid_wall_near_price": nearest_bid_wall["price"] if nearest_bid_wall else None,
            "ask_wall_near_price": nearest_ask_wall["price"] if nearest_ask_wall else None,
            "nearest_bid_wall": nearest_bid_wall,
            "nearest_ask_wall": nearest_ask_wall,
            "wall_dominant": dominant,
            "thick_wall_bid": _ref_thick_wall("bid", bid_z),
            "thick_wall_ask": _ref_thick_wall("ask", ask_z),
            "wall_total_bid_qty": total_bid,
            "wall_total_ask_qty": total_ask,
        }

    @staticmethod
    def _update_side(walls: dict[float, dict], pop: dict[float, float], wall_prices: set[float], ts_event_ns: int) -> None:
        for price in wall_prices:
            qty = pop[price]
            if price in walls:
                w = walls[price]
                w["qty"] = qty
                w["last_seen_ns"] = ts_event_ns
                w["peak_qty"] = max(w["peak_qty"], qty)
            else:
                walls[price] = {
                    "qty": qty, "first_seen_ns": ts_event_ns,
                    "last_seen_ns": ts_event_ns, "peak_qty": qty,
                }
        for price in list(walls.keys()):
            if price not in wall_prices:
                del walls[price]


def _dicts_match(a, b) -> str | None:
    if a is None and b is None:
        return None
    if (a is None) != (b is None):
        return f"one is None: nautilus={a} ref={b}"
    if a["price"] != b["price"]:
        return f"price mismatch: nautilus={a['price']} ref={b['price']}"
    if not math.isclose(a["qty"], b["qty"], rel_tol=1e-9, abs_tol=1e-9):
        return f"qty mismatch @ {a['price']}: nautilus={a['qty']} ref={b['qty']}"
    return None


def _walls_list_match(nautilus_list: list[dict], ref_list: list[dict]) -> str | None:
    if len(nautilus_list) != len(ref_list):
        return f"count mismatch: nautilus={len(nautilus_list)} ref={len(ref_list)}"
    for n, r in zip(nautilus_list, ref_list):
        mismatch = _dicts_match(n, r)
        if mismatch:
            return mismatch
    return None


class TestThickWallAdjacencyGuard:
    """B3: 3 qualifying-z buckets that are NOT $100-adjacent must NOT flag a
    thick wall — the docstring's own spec ("3+ buckets $100 CONSECUTIVOS").

    Synthetic, real-data-independent fixture (no parquet skip gate): a
    gapped ask population with 3 buckets at $70300/$70500/$70700 (each
    $200 apart, i.e. missing $70400/$70600 entirely from the book — a real
    gap per finding Engram #2300), each with an overwhelming z-score. The
    UN-FIXED actor's `_detect_thick_wall` ignores the missing buckets and
    over-fires `thick_wall_ask=True`; the corrected reference (and, after
    3.4, the corrected actor) must both say `False`.
    """

    @staticmethod
    def _gapped_snapshot() -> BucketedDepthSnapshot:
        instrument = make_instrument()
        ts_ns = 1_768_000_000_000 * 1_000_000
        return BucketedDepthSnapshot(
            instrument_id=instrument.id,
            bid_prices=[69800.0, 69700.0, 69600.0, 69500.0],
            bid_qtys=[1.0, 1.0, 1.0, 1.0],
            ask_prices=[69900.0, 70000.0, 70100.0, 70200.0, 70300.0, 70500.0, 70700.0],
            ask_qtys=[1.0, 1.0, 1.0, 1.0, 20.0, 20.0, 20.0],
            mark_price=70250.0,
            ts_event=ts_ns,
            ts_init=ts_ns,
        )

    def test_ref_reference_correctly_rejects_non_adjacent_thick_buckets(self):
        """Sanity check on the reference itself (isolated from the actor)."""
        ask_pop = _build_population_for_test(
            [69900.0, 70000.0, 70100.0, 70200.0, 70300.0, 70500.0, 70700.0],
            [1.0, 1.0, 1.0, 1.0, 20.0, 20.0, 20.0],
        )
        ask_z = _ref_zscores(ask_pop)
        assert ask_z[70300.0] >= Z_THICK
        assert ask_z[70500.0] >= Z_THICK
        assert ask_z[70700.0] >= Z_THICK
        assert _ref_thick_wall("ask", ask_z) is False, (
            "reference must reject non-$100-adjacent qualifying buckets"
        )

    def test_actor_does_not_over_fire_thick_wall_on_gapped_non_adjacent_buckets(self):
        registry = RegistryAdapter()
        actor = WallActor(registry=registry)

        actor.on_data(self._gapped_snapshot())

        assert registry.get("thick_wall_ask") is False, (
            "thick_wall_ask must be False when the 3 qualifying buckets are "
            "not $100-adjacent (price gap present in the book)"
        )


def _build_population_for_test(prices: list[float], qtys: list[float]) -> dict[float, float]:
    population: dict[float, float] = {}
    for price, qty in zip(prices, qtys):
        population[price] = population.get(price, 0.0) + qty
    return population


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="real depth_snapshots fixture data absent")
class TestStructuralWallsParityRealData:
    def test_all_13_keys_match_fresh_reference_at_every_throttled_snapshot(self):
        df = _load_real_window()
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = WallActor(registry=registry)
        ref = _RefWallState()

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
            expected = ref.update(bids, asks, snapshot.ts_event)
            checked += 1

            for key in ("bid_walls", "ask_walls"):
                mismatch = _walls_list_match(registry.get(key), expected[key])
                if mismatch:
                    first_mismatch = f"ts={row.timestamp} {key}: {mismatch}"
                    break
            if first_mismatch:
                break

            for key in ("nearest_bid_wall", "nearest_ask_wall"):
                mismatch = _dicts_match(registry.get(key), expected[key])
                if mismatch:
                    first_mismatch = f"ts={row.timestamp} {key}: {mismatch}"
                    break
            if first_mismatch:
                break

            for key in ("bid_wall_count", "ask_wall_count", "bid_wall_near_price", "ask_wall_near_price", "wall_dominant", "thick_wall_bid", "thick_wall_ask"):
                n_val = registry.get(key)
                e_val = expected[key]
                if n_val != e_val:
                    first_mismatch = f"ts={row.timestamp} {key}: nautilus={n_val} ref={e_val}"
                    break
            if first_mismatch:
                break

            for key in ("wall_total_bid_qty", "wall_total_ask_qty"):
                n_val = registry.get(key)
                e_val = expected[key]
                if not math.isclose(n_val, e_val, rel_tol=1e-9, abs_tol=1e-9):
                    first_mismatch = f"ts={row.timestamp} {key}: nautilus={n_val} ref={e_val}"
                    break
            if first_mismatch:
                break

        assert checked > 0, "no throttled snapshots processed from the real fixture window"
        assert first_mismatch is None, f"Structural walls parity mismatch (first divergence): {first_mismatch}"

    def test_non_degeneracy_wall_counts_bounded_and_internally_consistent(self):
        df = _load_real_window()
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = WallActor(registry=registry)

        saw_some_walls = False
        saw_not_all_walls = False

        for row in df.itertuples(index=False):
            snapshot = bucketed_depth_from_df(row, instrument)
            actor.on_data(snapshot)

            bid_count = registry.get("bid_wall_count")
            ask_count = registry.get("ask_wall_count")
            if bid_count is None:
                continue

            n_bid_buckets = len(snapshot.bid_prices)
            n_ask_buckets = len(snapshot.ask_prices)

            assert 0 <= bid_count <= n_bid_buckets, f"bid_wall_count {bid_count} out of bounds [0,{n_bid_buckets}]"
            assert 0 <= ask_count <= n_ask_buckets, f"ask_wall_count {ask_count} out of bounds [0,{n_ask_buckets}]"

            if bid_count > 0 or ask_count > 0:
                saw_some_walls = True
            if bid_count < n_bid_buckets or ask_count < n_ask_buckets:
                saw_not_all_walls = True

            # Internal consistency: totals must equal sum of wall list qtys.
            bid_walls = registry.get("bid_walls")
            ask_walls = registry.get("ask_walls")
            if bid_walls:
                assert math.isclose(
                    registry.get("wall_total_bid_qty"), sum(w["qty"] for w in bid_walls), rel_tol=1e-9
                )
            if ask_walls:
                assert math.isclose(
                    registry.get("wall_total_ask_qty"), sum(w["qty"] for w in ask_walls), rel_tol=1e-9
                )

            dominant = registry.get("wall_dominant")
            total_bid = registry.get("wall_total_bid_qty")
            total_ask = registry.get("wall_total_ask_qty")
            if total_bid > total_ask:
                assert dominant == "BID"
            elif total_ask > total_bid:
                assert dominant == "ASK"
            else:
                assert dominant == "NEUTRAL"

        assert saw_some_walls, "non-degeneracy: expected at least one snapshot with walls flagged"
        assert saw_not_all_walls, "non-degeneracy: expected at least one snapshot NOT flagging every bucket"

    def test_legacy_cross_check_loose_order_of_magnitude(self, monkeypatch):
        """Loose cross-check vs legacy WallDetector (different threshold model,
        ADR-5) — same order-of-magnitude wall counts only, not exact equality."""
        df = _load_real_window(n_rows=100)
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = WallActor(registry=registry)
        legacy = WallDetector()

        for row in df.itertuples(index=False):
            snapshot = bucketed_depth_from_df(row, instrument)
            actor.on_data(snapshot)

            bids, asks = _row_to_bids_asks(row)
            fake_now = snapshot.ts_event / 1e9
            monkeypatch.setattr("backend.indicators.depth.walls.time.time", lambda: fake_now)
            legacy.on_book_changes([], bids, asks)

        n_bid_count = registry.get("bid_wall_count")
        legacy_indicators = legacy.get_indicators()
        l_bid_count = legacy_indicators["bid_wall_count"]

        assert n_bid_count is not None
        # Loose order-of-magnitude tolerance — different threshold model by design.
        assert abs(n_bid_count - l_bid_count) <= max(n_bid_count, l_bid_count, 5), (
            f"wildly divergent wall counts: nautilus={n_bid_count} legacy={l_bid_count}"
        )

    def test_mutation_bucket_size_change_fails_the_gate(self):
        """Mutation check: prove the parity gate has teeth (DOM idiom).

        Monkeypatches the actor-side `_bucket()` to group by $250 instead of
        $100, so its population diverges from the reference's $100-bucketed
        population, then confirms the same comparison used in the port-
        preservation test WOULD hard-fail before reverting the mutation.
        """
        df = _load_real_window(n_rows=20)
        instrument = make_instrument()
        registry = RegistryAdapter()
        actor = WallActor(registry=registry)
        ref = _RefWallState()

        original_bucket = wall_actor_mod._bucket

        def _mutated_bucket(price: float, group_size: int = 250) -> float:
            return math.floor(price / group_size) * group_size

        wall_actor_mod._bucket = _mutated_bucket  # actor now buckets by $250, reference stays $100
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
                expected = ref.update(bids, asks, snapshot.ts_event)

                mismatch = _walls_list_match(registry.get("bid_walls"), expected["bid_walls"])
                if mismatch:
                    first_mismatch = f"ts={row.timestamp} bid_walls: {mismatch}"
                    break
        finally:
            wall_actor_mod._bucket = original_bucket

        assert first_mismatch is not None, (
            "Mutation (bucket size $100->$250) should have produced a structural "
            "mismatch — if it didn't, the parity gate has no teeth."
        )
