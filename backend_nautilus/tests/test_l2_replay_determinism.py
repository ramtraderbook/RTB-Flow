"""Fixture composition proof; it is not raw-production certification."""
from __future__ import annotations

import hashlib
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.l2_runner import L2ReplayRequest, _feed_native_batches, l2_request_from_config
from scripts.run_backtest_nautilus import run_l2_manifest_backtest


def _sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _manifest(tmp_path, rows=3):
    root = tmp_path / "raw"; root.mkdir(); files = []
    tables = [
        ("checkpoint", {"timestamp": [1], "last_u": [1], "bid_prices": [[100.0]], "bid_qtys": [[1.0]], "ask_prices": [[101.0]], "ask_qtys": [[1.0]]}),
        ("diff", {"timestamp": list(range(2, rows + 2)), "U": list(range(2, rows + 2)), "u": list(range(2, rows + 2)), "pu": list(range(1, rows + 1)), "bid_prices": [[100.0]] * rows, "bid_qtys": [[1.0]] * rows, "ask_prices": [[101.0]] * rows, "ask_qtys": [[1.0]] * rows}),
    ]
    for index, (kind, data) in enumerate(tables):
        path = root / f"{index}-{kind}.parquet"; pq.write_table(pa.table(data), path); path.chmod(0o444)
        first = 1 if kind == "checkpoint" else 2; last = 1 if kind == "checkpoint" else rows + 1
        files.append({"root_id": "raw", "path": path.name, "size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "kind": kind, "start_ms": first, "end_ms": last, "first_u": first, "last_u": last})
    authority = {"version": 1, "roots": [{"id": "raw", "path": str(root), "project_id": "rtb", "kind": "active"}]}
    authority_path = tmp_path / "authority.json"; authority_path.write_text(json.dumps(authority))
    manifest = {"version": 1, "schema": "depth_l2_raw/v1", "source_type": "raw_l2", "authority_hash": _sha(authority), "warmup_ms": 1, "safety_margin_ms": 1, "files": files}
    manifest["binding_hash"] = _sha({key: manifest[key] for key in ("authority_hash", "files", "schema", "source_type", "version")})
    manifest_path = tmp_path / "manifest.json"; manifest_path.write_text(json.dumps(manifest))
    return manifest_path, authority_path


def _run(manifest, authority):
    request = L2ReplayRequest(str(manifest), str(authority), "rtb", evidence_class="fixture")
    return run_l2_manifest_backtest(request, gate_evidence={"determinism": "passed"})


def _source(root, name, kind, data, first, last):
    path = root / name; pq.write_table(pa.table(data), path); path.chmod(0o444)
    return {"root_id": "raw", "path": name, "size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "kind": kind, "start_ms": first, "end_ms": last, "first_u": first, "last_u": last}


def test_fixture_l2_composition_is_byte_identical_and_never_promotes(tmp_path):
    manifest, authority = _manifest(tmp_path)
    first, second = _run(manifest, authority), _run(manifest, authority)
    assert first.normalized_bytes == second.normalized_bytes
    assert first.audit["result_class"] == "EXPERIMENTAL"
    assert first.audit["promotion_allowed"] is False
    assert first.audit["clean_segments"] == [{"segment_id": "00000001-00000004", "duration_ms": 3, "contained_pnl": 0, "fills": 1}]
    assert first.audit["native_fills"] == [{"kind": "fill_leg", "price": 101.0, "quantity": 1.0, "ts_ns": 4_999_999}]
    assert first.audit["partial_orders"] == 1
    assert first.audit["consumed_levels"] == [101.0]
    assert first.audit["version"] == 1 and first.audit["schema"] == "depth_l2_raw/v1"
    assert first.audit["source_type"] == "raw_l2" and first.audit["binding_hash"]
    assert first.audit["fixture_vs_production"] == "fixture_only_not_production_certification"
    assert first.audit["bucket_archive_disclaimer"] == "1 Hz $100 bucketed archive was not used as fill input."


def test_l2_composition_streams_one_native_timestamp_batch_at_a_time(tmp_path):
    manifest, authority = _manifest(tmp_path, rows=200)
    result = _run(manifest, authority)
    assert result.audit["streaming"]["native_events"] == 403
    assert result.audit["streaming"]["peak_native_batch_events"] == 1
    assert result.audit["source_hashes"] == [hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted((tmp_path / "raw").iterdir())]


def test_real_engine_streaming_clears_retained_data_between_batches(tmp_path):
    manifest, authority = _manifest(tmp_path, rows=200)
    streaming = _run(manifest, authority).audit["streaming"]
    assert streaming["engine_cycles"] > 200
    assert streaming["max_engine_retained_data"] <= 2
    assert streaming["retained_data_after_clear"] == 0


def test_l2_gap_reseed_and_engine_feed_stay_explicit_and_streamed(tmp_path):
    manifest, authority = _manifest(tmp_path); body = json.loads(manifest.read_text()); root = tmp_path / "raw"
    body["files"].append(_source(root, "2-gap.parquet", "diff", {"timestamp": [5], "U": [6], "u": [6], "pu": [1], "bid_prices": [[100.0]], "bid_qtys": [[1.0]], "ask_prices": [[101.0]], "ask_qtys": [[1.0]]}, 1, 6))
    body["files"].append(_source(root, "3-reseed.parquet", "checkpoint", {"timestamp": [7], "last_u": [10], "bid_prices": [[100.0]], "bid_qtys": [[1.0]], "ask_prices": [[101.0]], "ask_qtys": [[1.0]]}, 7, 10))
    body["files"].append(_source(root, "4-after.parquet", "diff", {"timestamp": [8, 10], "U": [11, 12], "u": [11, 12], "pu": [10, 11], "bid_prices": [[100.0], [100.0]], "bid_qtys": [[1.0], [1.0]], "ask_prices": [[101.0], [101.0]], "ask_qtys": [[1.0], [1.0]]}, 8, 12))
    body["binding_hash"] = _sha({key: body[key] for key in ("authority_hash", "files", "schema", "source_type", "version")}); manifest.write_text(json.dumps(body))
    assert _run(manifest, authority).audit["gaps"] == 1
    assert _run(manifest, authority).audit["reseeds"] == 1
    seen = []
    def batches():
        for value in range(3):
            yield value
            assert seen == list(range(value + 1)), "consumer retained the complete stream before feeding"
    class Engine:
        def add_data(self, batch, sort=False): seen.append(batch[0])
    assert _feed_native_batches(Engine(), batches()) == 3


def test_l2_config_requires_explicit_manifest_identity_and_failed_gates_block(tmp_path):
    manifest, authority = _manifest(tmp_path)
    config = BacktestConfig(strategy_file="fixture.yaml", execution_mode="nautilus_l2_fill", l2_manifest_path=str(manifest), l2_authority_path=str(authority), l2_project_id="rtb")
    assert l2_request_from_config(config) == L2ReplayRequest(str(manifest), str(authority), "rtb")
    with pytest.raises(RuntimeError, match="L2 replay blocked by failed fidelity gates: wall_clock"):
        run_l2_manifest_backtest(L2ReplayRequest(str(manifest), str(authority), "rtb"), gate_evidence={"wall_clock": "failed"})
    with pytest.raises(RuntimeError, match=r"raw L2 replay requires configured strategy composition \(task 2.4\)"):
        run_l2_manifest_backtest(L2ReplayRequest(str(manifest), str(authority), "rtb", evidence_class="raw"), gate_evidence={"determinism": "passed"})
