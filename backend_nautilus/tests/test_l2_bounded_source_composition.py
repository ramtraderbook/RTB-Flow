"""Strict-TDD coverage for fixed-bound L2 source composition."""
from __future__ import annotations
from dataclasses import replace
import hashlib
import json
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
from backend_nautilus.tests.test_l2_manifest import _write_producer_bundle
def _trade(timestamp: int, price: float = 100.0):
    return {"timestamp": timestamp, "price": price, "quantity": 1.0, "kind": "agg_trade", "source_order": 0, "row_order": timestamp}
def _rewrite_bound_rows(bundle, files, *, checkpoints, diffs, trades):
    def replace_table(path, columns):
        path.chmod(0o644)
        pq.write_table(pa.table(columns), path)
        path.chmod(0o444)
    replace_table(files["checkpoint"], {
        "timestamp": [row[0] for row in checkpoints],
        "bid_prices": [[100.0] for _ in checkpoints], "bid_qtys": [[1.0] for _ in checkpoints],
        "ask_prices": [[101.0] for _ in checkpoints], "ask_qtys": [[1.0] for _ in checkpoints],
        "last_u": [row[1] for row in checkpoints],
    })
    replace_table(files["diff"], {
        "timestamp": [row[0] for row in diffs], "U": [row[1] for row in diffs],
        "u": [row[2] for row in diffs], "pu": [row[3] for row in diffs],
        "bid_prices": [[100.0] for _ in diffs], "bid_qtys": [[1.0] for _ in diffs],
        "ask_prices": [[101.0] for _ in diffs], "ask_qtys": [[1.0] for _ in diffs],
    })
    replace_table(files["agg"], {
        "agg_trade_id": list(range(1, len(trades) + 1)), "price": [row[1] for row in trades],
        "quantity": [row[2] for row in trades], "first_trade_id": list(range(1, len(trades) + 1)),
        "last_trade_id": list(range(1, len(trades) + 1)), "timestamp": [row[0] for row in trades],
        "is_buyer_maker": [False] * len(trades),
    })
    body = json.loads(bundle.read_text())
    bounds = {"checkpoint": (min(row[0] for row in checkpoints), max(row[0] for row in checkpoints)), "diff": (min(row[0] for row in diffs), max(row[0] for row in diffs)), "agg": (min(row[0] for row in trades), max(row[0] for row in trades))}
    for group in ("checkpoint_shards", "diff_shards", "agg_trade_shards"):
        for entry in body[group]:
            source = files[entry["id"]]
            entry["size"] = source.stat().st_size
            entry["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
            entry["start_ms"], entry["end_ms"] = bounds[entry["id"]]
    body["segments"][0]["start_ms"], body["segments"][0]["end_ms"] = bounds["diff"]
    body.pop("binding_hash")
    body["binding_hash"] = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    bundle.write_text(json.dumps(body))
def test_validated_cycles_aggregate_each_trade_once_with_exact_ohlcv_quantity(tmp_path):
    from backend_nautilus.backtest.l2_manifest import iter_validated_segment_cycles
    bundle, authority, files = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    _rewrite_bound_rows(bundle, files, checkpoints=[(0, 0), (300_000, 2)], diffs=[(0, 1, 1, 0), (300_000, 2, 2, 1)], trades=[(0, 100.0, 1.0), (300_000, 101.0, 1.0)])
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    cycles = list(iter_validated_segment_cycles(context, context.bundle.segments[0]))
    bars = [event for cycle in cycles for event in cycle if event["kind"] == "bar"]
    assert [(bar["open"], bar["high"], bar["low"], bar["close"], bar["quantity"]) for bar in bars] == [(100.0, 100.0, 100.0, 100.0, 1.0)]
def test_validated_bundle_streams_later_checkpoint_for_gap_reseed_in_timestamp_order(tmp_path):
    from backend_nautilus.backtest.l2_manifest import iter_bundle_segment_rows, iter_validated_segment_cycles
    bundle, authority, files = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    _rewrite_bound_rows(bundle, files, checkpoints=[(10, 0), (15, 3), (17, 4), (18, 6), (18, 6), (20, 8)], diffs=[(10, 1, 1, 0), (12, 3, 3, 2), (15, 4, 4, 3), (16, 6, 6, 5), (18, 7, 7, 6), (20, 8, 8, 7)], trades=[(10, 100.0, 1.0), (12, 101.0, 1.0), (15, 102.0, 1.0), (16, 103.0, 1.0), (18, 104.0, 1.0), (20, 105.0, 1.0)])
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    rows = list(iter_bundle_segment_rows(context.bundle, context.bundle.segments[0]))
    assert [(row["timestamp"], row["kind"], row["segment_role"]) for row in rows] == [(10, "checkpoint", "seed"), (10, "diff", "continuous"), (12, "diff", "continuous"), (15, "checkpoint", "reseed"), (15, "diff", "continuous"), (16, "diff", "continuous"), (17, "checkpoint", "reseed"), (18, "checkpoint", "reseed"), (18, "diff", "continuous"), (20, "checkpoint", "reseed"), (20, "diff", "continuous")]
    cycles = list(iter_validated_segment_cycles(context, context.bundle.segments[0]))
    # pu gaps at 12 (pu=2 != 1) and 16 (pu=5 != 4) clear and need a reseed.
    assert [[event["kind"] for event in cycle] for cycle in cycles] == [["agg_trade", "checkpoint"], ["diff"], ["clear"], ["checkpoint"], ["diff"], ["clear"], ["checkpoint"], ["diff"], ["agg_trade", "diff"]]
    assert list(iter_validated_segment_cycles(context, context.bundle.segments[0])) == cycles
def test_validated_cycles_prove_42_complete_single_owned_bars(tmp_path):
    from backend_nautilus.backtest.l2_manifest import iter_validated_segment_cycles
    bundle, authority, files = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    timestamps = [index * 300_000 for index in range(43)]
    _rewrite_bound_rows(bundle, files, checkpoints=[(timestamps[0], 0), (timestamps[-1], 43)], diffs=[(timestamp, index + 1, index + 1, index) for index, timestamp in enumerate(timestamps)], trades=[(timestamp, 100.0 + index, 1.0) for index, timestamp in enumerate(timestamps)])
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    bars = [event for cycle in iter_validated_segment_cycles(context, context.bundle.segments[0]) for event in cycle if event["kind"] == "bar" and event["timeframe"] == "5m"]
    assert len(bars) == 42
    assert all(bar["quantity"] == 1.0 for bar in bars)
@pytest.mark.parametrize("target", ("checkpoint", "diff", "agg_trade"))
def test_validated_bundle_rejects_nonmonotonic_producer_rows(tmp_path, target):
    bundle, authority, files = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    checkpoints, diffs, trades = [(10, 0), (20, 2)], [(10, 1, 1, 0), (20, 2, 2, 1)], [(10, 100.0, 1.0), (20, 101.0, 1.0)]
    if target == "checkpoint": checkpoints = [(10, 0), (5, 1), (20, 2)]
    elif target == "diff": diffs = [(10, 1, 1, 0), (5, 2, 2, 1), (20, 3, 3, 2)]
    else: trades = [(10, 100.0, 1.0), (5, 101.0, 1.0), (20, 102.0, 1.0)]
    _rewrite_bound_rows(bundle, files, checkpoints=checkpoints, diffs=diffs, trades=trades)
    with pytest.raises(ValueError, match="monotonic"):
        validate_replay_bundle(bundle, authority, project_id="rtb")
def test_validated_bundle_preserves_equal_timestamp_order_without_cycle_backtrack(tmp_path):
    from backend_nautilus.backtest.l2_manifest import iter_validated_segment_cycles
    bundle, authority, files = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    _rewrite_bound_rows(bundle, files, checkpoints=[(10, 0), (10, 1), (20, 4)], diffs=[(10, 2, 2, 1), (10, 3, 3, 2), (20, 4, 4, 3)], trades=[(10, 100.0, 1.0), (10, 101.0, 1.0), (20, 102.0, 1.0)])
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    timestamps = [event["timestamp"] for cycle in iter_validated_segment_cycles(context, context.bundle.segments[0]) for event in cycle]
    assert timestamps == sorted(timestamps)
def test_complete_contained_bars_require_next_source_trade_and_keep_one_bucket():
    from backend_nautilus.data.catalog_helpers import BoundBarAccumulator
    bars = BoundBarAccumulator(start_ms=0, end_ms=12_900_000, timeframes=("5m",))
    assert bars.push(_trade(0)) == []
    assert bars.push(_trade(299_999, 101.0)) == []
    emitted = bars.push(_trade(300_000, 102.0))
    assert [(bar["kind"], bar["timestamp"], bar["open"], bar["close"]) for bar in emitted] == [("bar", 300_000, 100.0, 101.0)]
    assert bars.retained_buckets == 1
def test_cross_gap_incomplete_bars_are_not_emitted_and_42_complete_5m_bars_are_viable():
    from backend_nautilus.data.catalog_helpers import BoundBarAccumulator
    bars = BoundBarAccumulator(start_ms=0, end_ms=12_900_000, timeframes=("5m",))
    emitted = []
    for index in range(43):
        emitted.extend(bars.push(_trade(index * 300_000, 100.0 + index)))
    assert len(emitted) == 42
    assert emitted[0]["timestamp"] == 300_000
    assert bars.finish() == []
    cross_gap = BoundBarAccumulator(start_ms=1, end_ms=600_000, timeframes=("5m",))
    assert cross_gap.push(_trade(1)) == []
    assert cross_gap.push(_trade(300_001)) == []
def test_bound_cycles_anchor_auxiliary_without_lookahead_and_fail_on_pending_overflow():
    from backend_nautilus.backtest.l2_manifest import iter_bound_source_cycles
    raw = [
        {"timestamp": 10, "kind": "clear", "source_order": 0, "row_order": 0},
        {"timestamp": 20, "kind": "diff", "u": 2, "source_order": 0, "row_order": 1},
    ]
    auxiliary = [_trade(10), _trade(11), _trade(21)]
    cycles = list(iter_bound_source_cycles(raw, auxiliary, max_aux_events=2))
    assert [[event["kind"] for event in cycle] for cycle in cycles] == [["clear", "agg_trade"], ["agg_trade", "diff"]]
    with pytest.raises(ValueError, match="pending auxiliary"):
        list(iter_bound_source_cycles(raw, [_trade(1), _trade(2), _trade(3)], max_aux_events=2))
    assert list(iter_bound_source_cycles(raw, auxiliary, max_aux_events=2)) == cycles
def test_validated_segment_cycles_use_only_bound_rows_and_aggtrade_paths(tmp_path):
    from backend_nautilus.backtest.l2_manifest import iter_validated_segment_cycles
    bundle, authority, _ = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    cycles = list(iter_validated_segment_cycles(context, context.bundle.segments[0]))
    kinds = [event["kind"] for cycle in cycles for event in cycle]
    # Futures procedure: the diff at 10 (u=1) is already folded into the seed
    # checkpoint (last_u=1) and is dropped; the diff at 20 chains pu=1 == u.
    assert kinds == ["agg_trade", "checkpoint", "agg_trade", "diff"]
    assert all(event.get("source_order") is not None for cycle in cycles for event in cycle if event["kind"] in {"agg_trade", "bar"})
def test_segment_rows_choose_only_the_latest_checkpoint_seed(tmp_path):
    from backend_nautilus.backtest.l2_manifest import iter_bundle_segment_rows
    bundle, authority, _ = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    segment = replace(context.bundle.segments[0], start_ms=20)
    selected = replace(context.bundle, segments=(segment,))
    rows = list(iter_bundle_segment_rows(selected, segment))
    checkpoints = [row for row in rows if row["kind"] == "checkpoint"]
    assert [(row["timestamp"], row["segment_role"], row["row_order"]) for row in checkpoints] == [(20, "seed", 1)]
def test_continuity_emits_one_clear_discards_bars_and_requires_later_checkpoint_reseed():
    from backend_nautilus.backtest.l2_manifest import iter_continuous_bound_cycles
    from backend_nautilus.data.catalog_helpers import BoundBarAccumulator
    bars = BoundBarAccumulator(start_ms=0, end_ms=1_000_000, timeframes=("5m",))
    raw = [
        {"timestamp": 0, "kind": "checkpoint", "last_u": 0, "source_order": 0, "row_order": 0},
        {"timestamp": 10, "kind": "diff", "U": 1, "u": 1, "pu": 0, "source_order": 0, "row_order": 1},
        {"timestamp": 20, "kind": "diff", "U": 3, "u": 3, "pu": 2, "source_order": 0, "row_order": 2},
        {"timestamp": 30, "kind": "diff", "U": 4, "u": 4, "pu": 3, "source_order": 0, "row_order": 3},
        {"timestamp": 35, "kind": "checkpoint", "last_u": 1, "source_order": 1, "row_order": 0},
        {"timestamp": 40, "kind": "checkpoint", "last_u": 9, "source_order": 1, "row_order": 1},
        {"timestamp": 50, "kind": "diff", "U": 10, "u": 10, "pu": 9, "source_order": 1, "row_order": 1},
    ]
    cycles = list(iter_continuous_bound_cycles(raw, [_trade(value) for value in range(0, 51, 10)], accumulator=bars))
    assert [[item["kind"] for item in cycle] for cycle in cycles] == [["agg_trade", "checkpoint"], ["agg_trade", "diff"], ["clear"], ["checkpoint"], ["agg_trade", "diff"]]
    assert bars.retained_buckets == 1
    assert bars.discarded_buckets == 1
    assert list(iter_continuous_bound_cycles(raw, [_trade(value) for value in range(0, 51, 10)], accumulator=BoundBarAccumulator(start_ms=0, end_ms=1_000_000, timeframes=("5m",)))) == cycles
