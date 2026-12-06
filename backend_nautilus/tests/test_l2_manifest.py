"""Fixture evidence for the manifest authority boundary; not production certification."""
import hashlib
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend_nautilus.backtest.l2_manifest import ManifestError, validate_manifest


def _hash(value): return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _write_manifest(tmp_path, **changes):
    root = tmp_path / "raw"; root.mkdir(); source = root / "diff.parquet"
    pq.write_table(pa.table({"timestamp": [1], "U": [1], "u": [1], "pu": [0], "bid_prices": [[100.0]], "bid_qtys": [[1.0]], "ask_prices": [[101.0]], "ask_qtys": [[1.0]]}), source); source.chmod(0o444)
    authority = {"version": 1, "roots": [{"id": "raw", "path": str(root), "project_id": "rtb", "kind": "active"}]}; auth_path = tmp_path / "authority.json"; auth_path.write_text(json.dumps(authority))
    manifest = {"version": 1, "schema": "depth_l2_raw/v1", "source_type": "raw_l2", "authority_hash": _hash(authority), "warmup_ms": 1, "safety_margin_ms": 2, "files": [{"root_id": "raw", "path": "diff.parquet", "size": source.stat().st_size, "sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "kind": "diff", "start_ms": 1, "end_ms": 1, "first_u": 1, "last_u": 1}]}
    manifest.update(changes); manifest["binding_hash"] = _hash({k: manifest[k] for k in ("authority_hash", "files", "schema", "source_type", "version")}); path = tmp_path / "manifest.json"; path.write_text(json.dumps(manifest)); return path, auth_path


def _validate(manifest, authority): return validate_manifest(manifest, authority, project_id="rtb")


def _rebind_source(manifest, source):
    body = json.loads(manifest.read_text()); item = body["files"][0]; item["size"], item["sha256"] = source.stat().st_size, hashlib.sha256(source.read_bytes()).hexdigest(); body["binding_hash"] = _hash({key: body[key] for key in ("authority_hash", "files", "schema", "source_type", "version")}); manifest.write_text(json.dumps(body))


def test_manifest_binds_independent_authority_and_readonly_source(tmp_path):
    manifest, authority = _write_manifest(tmp_path); result = _validate(manifest, authority); assert result.authority_hash == _hash(json.loads(authority.read_text())); assert result.files[0].path.name == "diff.parquet"


@pytest.mark.parametrize("change", [{"source_type": "bucketed_snapshot"}, {"warmup_ms": 604800001}, {"safety_margin_ms": 3600001}, {"files": [{"root_id": "raw", "path": "../escape.parquet", "size": 1, "sha256": "x", "kind": "diff"}]}])
def test_manifest_rejects_bucketed_bounds_and_escape(tmp_path, change):
    manifest, authority = _write_manifest(tmp_path, **change)
    with pytest.raises(ManifestError): _validate(manifest, authority)


def test_manifest_rejects_changed_or_writable_source(tmp_path):
    manifest, authority = _write_manifest(tmp_path); source = tmp_path / "raw" / "diff.parquet"; source.chmod(0o644)
    with pytest.raises(ManifestError): _validate(manifest, authority)
    source.write_bytes(b"changed"); source.chmod(0o444)
    with pytest.raises(ManifestError): _validate(manifest, authority)


@pytest.mark.parametrize("mutate", [lambda source: source.write_bytes(b"not parquet"), lambda source: pq.write_table(pa.table({"timestamp": [1]}), source)])
def test_manifest_rejects_non_parquet_and_missing_schema(tmp_path, mutate):
    manifest, authority = _write_manifest(tmp_path); source = tmp_path / "raw" / "diff.parquet"; source.chmod(0o644); mutate(source); source.chmod(0o444); _rebind_source(manifest, source)
    with pytest.raises(ManifestError): _validate(manifest, authority)


def test_manifest_rejects_parquet_with_wrong_column_types(tmp_path):
    manifest, authority = _write_manifest(tmp_path); source = tmp_path / "raw" / "diff.parquet"; source.chmod(0o644); pq.write_table(pa.table({"timestamp": ["1"], "U": [1], "u": [1], "pu": [0], "bid_prices": [[100.0]], "bid_qtys": [[1.0]], "ask_prices": [[101.0]], "ask_qtys": [[1.0]]}), source); source.chmod(0o444); _rebind_source(manifest, source)
    with pytest.raises(ManifestError): _validate(manifest, authority)


@pytest.mark.parametrize("field,value", [("project_id", "other"), ("kind", "fixture")])
def test_manifest_rejects_untrusted_authority_identity(tmp_path, field, value):
    manifest, authority = _write_manifest(tmp_path); body = json.loads(authority.read_text()); body["roots"][0][field] = value; authority.write_text(json.dumps(body))
    with pytest.raises(ManifestError): _validate(manifest, authority)


def test_manifest_rejects_events_outside_declared_time_or_sequence_bounds(tmp_path):
    manifest, authority = _write_manifest(tmp_path); body = json.loads(manifest.read_text()); body["files"][0]["end_ms"] = 0; body["binding_hash"] = _hash({key: body[key] for key in ("authority_hash", "files", "schema", "source_type", "version")}); manifest.write_text(json.dumps(body))
    with pytest.raises(ManifestError): _validate(manifest, authority)




def _bundle_hash(value): return _hash(value)


def _write_producer_parquet(path, kind, *, start=10, end=20):
    if kind == "checkpoint":
        table = pa.table({"timestamp": pa.array([start, end], type=pa.int64()), "bid_prices": pa.array([[100.0], [100.0]], type=pa.list_(pa.float64())), "bid_qtys": pa.array([[1.0], [1.0]], type=pa.list_(pa.float64())), "ask_prices": pa.array([[101.0], [101.0]], type=pa.list_(pa.float64())), "ask_qtys": pa.array([[1.0], [1.0]], type=pa.list_(pa.float64())), "last_u": pa.array([1, 3], type=pa.int64())})
    elif kind == "diff":
        table = pa.table({"timestamp": pa.array([start, end], type=pa.int64()), "U": pa.array([1, 3], type=pa.int64()), "u": pa.array([1, 3], type=pa.int64()), "pu": pa.array([0, 1], type=pa.int64()), "bid_prices": pa.array([[100.0], [100.0]], type=pa.list_(pa.float64())), "bid_qtys": pa.array([[1.0], [1.0]], type=pa.list_(pa.float64())), "ask_prices": pa.array([[101.0], [101.0]], type=pa.list_(pa.float64())), "ask_qtys": pa.array([[1.0], [1.0]], type=pa.list_(pa.float64()))})
    else:
        table = pa.table({"agg_trade_id": pa.array([1, 2], type=pa.int64()), "price": pa.array([100.0, 101.0], type=pa.float64()), "quantity": pa.array([1.0, 2.0], type=pa.float64()), "first_trade_id": pa.array([1, 2], type=pa.int64()), "last_trade_id": pa.array([1, 2], type=pa.int64()), "timestamp": pa.array([start, end], type=pa.int64()), "is_buyer_maker": pa.array([False, True], type=pa.bool_())})
    pq.write_table(table, path); path.chmod(0o444)


def _write_producer_bundle(tmp_path, strategy_fixture="parity_test.yaml", **changes):
    root = tmp_path / f"producer-{len(tuple(tmp_path.iterdir()))}"; root.mkdir()
    files = {name: root / f"{name}.parquet" for name in ("checkpoint", "diff", "agg")}
    for name, path in files.items(): _write_producer_parquet(path, name)
    strategy = root / strategy_fixture
    fixture = Path(__file__).parent / "fixtures" / "strategies" / strategy_fixture
    strategy.write_bytes(fixture.read_bytes()); strategy.chmod(0o444); files["strategy"] = strategy
    authority = {"version": 1, "project_id": "rtb", "roots": [{"id": "producer", "path": str(root), "project_id": "rtb", "kind": "immutable_input"}]}
    def entry(file_id, kind, schema, source):
        path = files[file_id]
        return {"id": file_id, "root_id": "producer", "path": path.name, "size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "kind": kind, "schema": schema, "source_type": source, "start_ms": 10, "end_ms": 20}
    stem = fixture.stem
    bundle = {"version": 3, "authority_hash": _bundle_hash(authority), "checkpoint_shards": [entry("checkpoint", "checkpoint", "depth_l2_raw/checkpoint-v1", "DepthL2RawRecorder")], "diff_shards": [entry("diff", "diff", "depth_l2_raw/diff-v1", "DepthL2RawRecorder")], "agg_trade_shards": [entry("agg", "agg_trade", "agg_trade/v1", "DataDownloader.download_agg_trades")], "strategy": {**entry("strategy", "strategy_yaml", "yaml/v1", "load_loaded_strategy"), "loaded_identity": {"file_stem": stem, "yaml_name": stem, "strategy_names": [stem], "macro_entry_gate_enabled": strategy_fixture != "l2_aggtrade_rsi_long.yaml"}}, "execution": {"instrument_id": "BTCUSDT-PERP.BINANCE", "warmup_ms": 1, "safety_margin_ms": 2, "base_latency_ms": 1, "insert_latency_ms": 2, "cancel_latency_ms": 3, "maker_fee": 0.0002, "taker_fee": 0.00055, "bracket": {"enabled": False, "stop_loss_type": "none", "stop_loss_pct": 0.5, "take_profit_type": "none", "take_profit_pct": 2.0}, "sizing": {"mode": "fixed_usd", "value": 100}}, "derivation": {"converter_identity": "backend_nautilus.data.catalog_helpers", "bar_types": ["BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL", "BTCUSDT-PERP.BINANCE-15-MINUTE-LAST-EXTERNAL", "BTCUSDT-PERP.BINANCE-1-HOUR-LAST-EXTERNAL", "BTCUSDT-PERP.BINANCE-4-HOUR-LAST-EXTERNAL", "BTCUSDT-PERP.BINANCE-1-DAY-LAST-EXTERNAL"], "latency_nanos": {"base_latency_nanos": 1000000, "insert_latency_nanos": 2000000, "update_latency_nanos": 0, "cancel_latency_nanos": 3000000}}, "segments": [{"segment_id": "10-20", "start_ms": 10, "end_ms": 20, "checkpoint_shard_ids": ["checkpoint"], "diff_shard_ids": ["diff"], "agg_trade_shard_ids": ["agg"]}]}
    execution_path = root / "execution.json"; execution_path.write_bytes(_hash(bundle["execution"]).encode()); execution_path.chmod(0o444)
    capture = root / "capture-authority.json"; capture.write_bytes(json.dumps({"version": 1, "project_id": "rtb", "issuer": "ramTraderBook", "revision": 1, "root": {"id": "producer", "path": str(root), "project_id": "rtb", "kind": "captured_recorder"}}, sort_keys=True, separators=(",", ":")).encode()); capture.chmod(0o444)
    receipt = {"version": 1, "project_id": "rtb", "authority_sha256": hashlib.sha256(capture.read_bytes()).hexdigest(), "acquisition_receipt_sha256": "b" * 64, "interval": [10, 20], "files": [{"kind": name, "path": files[name].name, "sha256": hashlib.sha256(files[name].read_bytes()).hexdigest(), "size": files[name].stat().st_size, "start_ms": 10, "end_ms": 20} for name in ("checkpoint", "diff")], "aggtrade_sha256": hashlib.sha256(files["agg"].read_bytes()).hexdigest(), "evidence": "captured_market_input_snapshot_not_fifo_or_promotion"}
    receipt["binding_sha256"] = _hash(receipt); receipt_path = root / "capture-receipt.json"; receipt_path.write_bytes(json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()); receipt_path.chmod(0o444)
    binding = lambda path: {"root_id": "producer", "path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "size": path.stat().st_size}
    authority.update({"strategy": {"root_id": "producer", "path": strategy.name, "sha256": hashlib.sha256(strategy.read_bytes()).hexdigest(), "size": strategy.stat().st_size}, "execution": {"root_id": "producer", "path": execution_path.name, "sha256": hashlib.sha256(execution_path.read_bytes()).hexdigest(), "size": execution_path.stat().st_size, "identity": bundle["execution"]}, "derivation": bundle["derivation"], "predecessor_capture_authority": binding(capture), "snapshot_receipt": binding(receipt_path), "prepared_by": "operator_authorized_prerequisite", "self_approved": False, "scope": {"result_class": "EXPERIMENTAL", "backtest_only": True, "sensitivity_only": True, "promotion_allowed": False}})
    bundle.update({"scope": authority["scope"], "evidence_class": "captured_market", "self_approved": False, "predecessor_capture_authority_sha256": hashlib.sha256(capture.read_bytes()).hexdigest(), "capture_receipt_sha256": hashlib.sha256(receipt_path.read_bytes()).hexdigest(), "acquisition_receipt_sha256": receipt["acquisition_receipt_sha256"], "snapshot_binding_sha256": receipt["binding_sha256"]})
    authority_path = tmp_path / f"authority-{root.name}.json"; authority_path.write_text(json.dumps(authority, sort_keys=True, separators=(",", ":"))); authority_path.chmod(0o444)
    bundle.update(changes); bundle["authority_hash"] = _bundle_hash(authority); bundle["binding_hash"] = _bundle_hash(bundle); path = tmp_path / "bundle.json"; path.write_text(json.dumps(bundle)); return path, authority_path, files


def _rebind_bundle(path, body):
    body.pop("binding_hash", None); body["binding_hash"] = _bundle_hash(body); path.write_text(json.dumps(body))


def test_producer_bundle_binds_real_shards_loaded_strategy_and_derivation(tmp_path):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    result = validate_replay_bundle(bundle, authority, project_id="rtb")
    assert [item.kind for item in result.checkpoint_shards] == ["checkpoint"]
    assert result.loaded_strategy.file_stem == "parity_test"
    assert result.execution["instrument_id"] == "BTCUSDT-PERP.BINANCE"
    assert result.converter_identity.endswith("catalog_helpers") and len(result.bar_types) == 5


def test_producer_bundle_context_binds_loaded_strategy_and_ordered_segment_rows(tmp_path):
    from backend_nautilus.backtest.l2_manifest import ValidatedL2Context, iter_bundle_segment_rows, validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    assert isinstance(context, ValidatedL2Context)
    rows = list(iter_bundle_segment_rows(context.bundle, context.bundle.segments[0], batch_size=1))
    assert [(row["kind"], row["segment_role"], row["source_order"], row["row_order"]) for row in rows] == [("checkpoint", "seed", 0, 0), ("diff", "continuous", 1, 0), ("checkpoint", "reseed", 0, 1), ("diff", "continuous", 1, 1)]


def test_bound_composition_rejects_unbound_actor_before_discovery(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    monkeypatch.setattr("backend_nautilus.backtest.actor_planner.plan_for_strategies", lambda *_args, **_kwargs: SimpleNamespace(actors=["FundingActor"], unsupported=[]))
    monkeypatch.setattr("backend_nautilus.backtest.engine_runner._resolve_imbalance_warmup_trades", lambda **_kwargs: (_ for _ in ()).throw(AssertionError("discovery ran")))
    with pytest.raises(ValueError, match="unbound external data"):
        build_raw_actors_and_strategy(None, None, None, 0, None, SimpleNamespace(), validated_l2=context)


def test_bound_composition_rejects_unsupported_source_before_discovery(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    monkeypatch.setattr("backend_nautilus.backtest.actor_planner.plan_for_strategies", lambda *_args, **_kwargs: SimpleNamespace(actors=[], unsupported=["unknown"]))
    monkeypatch.setattr("backend_nautilus.backtest.engine_runner._resolve_imbalance_warmup_trades", lambda **_kwargs: (_ for _ in ()).throw(AssertionError("discovery ran")))
    with pytest.raises(ValueError, match="unsupported actor sources"):
        build_raw_actors_and_strategy(None, None, None, 0, None, SimpleNamespace(), validated_l2=context)


def test_validated_context_rejects_forgery_and_freezes_execution(tmp_path):
    from backend_nautilus.backtest.l2_manifest import ManifestError, ValidatedL2Context, validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    with pytest.raises((ManifestError, TypeError)):
        ValidatedL2Context(context.bundle, context.loaded_strategy, context.execution_identity)
    with pytest.raises(TypeError):
        context.execution_identity["sizing"]["value"] = 999
    with pytest.raises(TypeError):
        context.bundle.execution["bracket"]["enabled"] = True


def test_bound_composition_requires_real_context_and_returns_exact_authority(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    monkeypatch.setattr("backend_nautilus.backtest.actor_planner.plan_for_strategies", lambda *_args, **_kwargs: SimpleNamespace(actors=[], unsupported=[]))
    monkeypatch.setattr("backend_nautilus.backtest.engine_runner._resolve_imbalance_warmup_trades", lambda **_kwargs: (_ for _ in ()).throw(AssertionError("discovery ran")))
    for forged in (SimpleNamespace(bundle=context.bundle, loaded_strategy=context.loaded_strategy, execution_identity=context.execution_identity), {"bundle": context.bundle}):
        with pytest.raises(ValueError, match="validated L2 context"):
            build_raw_actors_and_strategy(None, None, None, 0, None, SimpleNamespace(), validated_l2=forged)
    actors, composition = build_raw_actors_and_strategy(None, None, None, 0, None, SimpleNamespace(), validated_l2=context)
    assert actors == [] and composition.loaded_strategy is context.loaded_strategy and composition.actor_plan.actors == []


def test_bound_composition_rejects_parity_before_actor_import(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    monkeypatch.setattr("backend_nautilus.backtest.engine_runner._resolve_imbalance_warmup_trades", lambda **_kwargs: (_ for _ in ()).throw(AssertionError("discovery ran")))
    with pytest.raises(ValueError, match="legacy-kline"):
        build_raw_actors_and_strategy(SimpleNamespace(), None, None, 10, None, SimpleNamespace(), validated_l2=context)


def test_bound_composition_builds_compatible_rsi_plan_without_directory(tmp_path):
    from types import SimpleNamespace
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    actors, composition = build_raw_actors_and_strategy(SimpleNamespace(), None, None, 10, None, SimpleNamespace(), validated_l2=context)
    from backend_nautilus.backtest.engine_runner import _canonical_actor_name
    assert [_canonical_actor_name(actor) for actor in actors] == ["OHLCVActor", "TechnicalIndicatorsActor"]
    assert composition.context is context and composition.loaded_strategy is context.loaded_strategy and composition.actor_plan.actors == ["OHLCVActor", "TechnicalIndicatorsActor"]


@pytest.mark.parametrize("selected,blocked", [([], ("ohlcv_actor", "technical_actor")), (["OHLCVActor"], ("technical_actor",))])
def test_bound_composition_imports_only_selected_actor_modules(tmp_path, monkeypatch, selected, blocked):
    import builtins
    from types import SimpleNamespace
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    monkeypatch.setattr("backend_nautilus.backtest.actor_planner.plan_for_strategies", lambda *_a, **_k: SimpleNamespace(actors=selected[:], unsupported=[], indicator_refs=[]))
    original_import = builtins.__import__
    def guarded_import(name, *args, **kwargs):
        if any(name.endswith(module) for module in blocked):
            raise AssertionError(f"unselected actor imported: {name}")
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guarded_import)
    actors, _ = build_raw_actors_and_strategy(SimpleNamespace(), None, None, 10, None, SimpleNamespace(), validated_l2=context)
    from backend_nautilus.backtest.engine_runner import _canonical_actor_name
    assert [_canonical_actor_name(actor) for actor in actors] == selected


@pytest.mark.parametrize("field,value", [("stop_loss_pct", 99), ("take_profit_pct", 98)])
def test_producer_bundle_rejects_exact_loaded_bracket_values(tmp_path, field, value):
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    body = json.loads(bundle.read_text()); body["execution"]["bracket"][field] = value; _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


@pytest.mark.parametrize("path", ["requirements.txt", "CMakeLists.txt", "README.sh", "strategy.md", "strategy.mdx"])
def test_producer_bundle_rejects_executable_documents_before_strategy_loader(tmp_path, monkeypatch, path):
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_replay_bundle
    bundle, authority, files = _write_producer_bundle(tmp_path)
    target = files["strategy"].with_name(path); target.write_bytes(files["strategy"].read_bytes()); target.chmod(0o444)
    body = json.loads(bundle.read_text()); body["strategy"].update({"path": path, "size": target.stat().st_size, "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}); _rebind_bundle(bundle, body)
    monkeypatch.setattr("backend_nautilus.signals.strategy_loader.load_loaded_strategy", lambda _: (_ for _ in ()).throw(AssertionError("loader ran")))
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


@pytest.mark.parametrize("field,value", [("sizing", {"mode": "fixed_usd", "value": 101}), ("sizing", {"mode": "fixed_usd", "value": 999999999}), ("bracket", {"enabled": True, "stop_loss_type": "none", "stop_loss_pct": 0.5, "take_profit_type": "none", "take_profit_pct": 2.0})])
def test_producer_bundle_rejects_loaded_strategy_execution_mismatch(tmp_path, field, value):
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path); body = json.loads(bundle.read_text()); body["execution"][field] = value; _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


def test_producer_bundle_rejects_noncanonical_strategy_relative_path(tmp_path):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    body = json.loads(bundle.read_text()); body["strategy"]["path"] = "./parity_test.yaml"; _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


def test_producer_bundle_rejects_strategy_path_symlink(tmp_path):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, files = _write_producer_bundle(tmp_path)
    link = files["strategy"].with_name("linked_strategy.yaml")
    try: link.symlink_to(files["strategy"].name)
    except OSError as exc: pytest.skip(f"symlink creation unavailable: {exc}")
    body = json.loads(bundle.read_text()); body["strategy"]["path"] = link.name; body["strategy"]["size"] = link.stat().st_size; body["strategy"]["sha256"] = hashlib.sha256(link.read_bytes()).hexdigest(); _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


@pytest.mark.parametrize("mutate", [
    lambda body: body.update({"version": 2, "raw_l2": body.pop("diff_shards")[0], "auxiliary": []}),
    lambda body: body["diff_shards"][0].update({"schema": "depth_l2_raw/v1"}),
    lambda body: body["segments"][0].update({"diff_shard_ids": []}),
    lambda body: body["execution"].update({"warmup_ms": -1}),
])
def test_producer_bundle_rejects_v2_wrong_schema_unmapped_or_invalid_execution(tmp_path, mutate):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path); body = json.loads(bundle.read_text()); mutate(body); _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


def test_producer_bundle_rejects_hash_schema_bounds_overlap_and_loaded_identity(tmp_path):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, files = _write_producer_bundle(tmp_path); files["agg"].chmod(0o644); _write_producer_parquet(files["agg"], "agg", start=11, end=20); files["agg"].chmod(0o444)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")
    bundle, authority, _ = _write_producer_bundle(tmp_path); body = json.loads(bundle.read_text()); body["segments"].append(dict(body["segments"][0])); _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")
    bundle, authority, _ = _write_producer_bundle(tmp_path); body = json.loads(bundle.read_text()); body["strategy"]["loaded_identity"]["yaml_name"] = "wrong"; _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


def test_explicit_agg_trade_reader_uses_only_resolved_paths_and_stable_order(tmp_path, monkeypatch):
    from backend_nautilus.backtest.data_loader import DataLoader
    first, second = tmp_path / "a.parquet", tmp_path / "b.parquet"
    _write_producer_parquet(first, "agg", start=10, end=10); _write_producer_parquet(second, "agg", start=10, end=11)
    loader = DataLoader(data_dir="must-not-be-used")
    monkeypatch.setattr(loader, "_get_dir", lambda *_: (_ for _ in ()).throw(AssertionError("discovery")))
    rows = list(loader.iter_agg_trades_from_files((first, second), start_ms=10, end_ms=10))
    assert [(item["source_order"], item["row_order"], item["price"]) for item in rows] == [(0, 0, 100.0), (0, 1, 101.0), (1, 0, 100.0)]


def test_producer_bundle_same_timestamp_order_is_clear_auxiliary_strategy_then_l2_ties():
    from backend_nautilus.backtest.l2_manifest import merge_bundle_events
    events = merge_bundle_events([{"timestamp": 10, "kind": "diff", "u": 2, "source_order": 1, "row_order": 0}, {"timestamp": 10, "kind": "clear"}, {"timestamp": 10, "kind": "strategy"}, {"timestamp": 10, "kind": "diff", "u": 2, "source_order": 0, "row_order": 1}], [{"timestamp": 10, "kind": "agg_trade", "file_order": 0, "row_order": 0}])
    assert [item["kind"] for item in events] == ["clear", "agg_trade", "strategy", "diff", "diff"]
    assert [(item.get("source_order"), item.get("row_order")) for item in events[-2:]] == [(0, 1), (1, 0)]


@pytest.mark.parametrize("mutate", [
    lambda body: body["agg_trade_shards"][0].update({"source_type": "BinanceAggTradeDownloader"}),
    lambda body: body["execution"].update({"base_latency_ms": 10**30}),
    lambda body: body["derivation"]["latency_nanos"].update({"base_latency_nanos": 1}),
    lambda body: body["derivation"].update({"converter_identity": "wrong"}),
    lambda body: body["derivation"]["bar_types"].__setitem__(0, "wrong"),
    lambda body: body["segments"][0].update({"diff_shard_ids": ["missing"]}),
])
def test_producer_bundle_rejects_exact_producer_and_derivation_bindings(tmp_path, mutate):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path); body = json.loads(bundle.read_text()); mutate(body); _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


def test_producer_bundle_rejects_reversed_duplicate_ids_and_missing_checkpoint_seed(tmp_path):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, files = _write_producer_bundle(tmp_path)
    for name, kind in (("checkpoint2", "checkpoint"), ("diff2", "diff"), ("agg2", "agg")): _write_producer_parquet(files.setdefault(name, files["agg"].with_name(f"{name}.parquet")), kind)
    body = json.loads(bundle.read_text())
    for name, kind, schema, source in (("checkpoint2", "checkpoint", "depth_l2_raw/checkpoint-v1", "DepthL2RawRecorder"), ("diff2", "diff", "depth_l2_raw/diff-v1", "DepthL2RawRecorder"), ("agg2", "agg_trade", "agg_trade/v1", "DataDownloader.download_agg_trades")):
        path=files[name]; body[{"checkpoint":"checkpoint_shards","diff":"diff_shards","agg_trade":"agg_trade_shards"}[kind]].append({"id":name,"root_id":"producer","path":path.name,"size":path.stat().st_size,"sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"kind":kind,"schema":schema,"source_type":source,"start_ms":10,"end_ms":20})
    body["segments"][0]["diff_shard_ids"] = ["diff2", "diff"]; _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")
    bundle, authority, _ = _write_producer_bundle(tmp_path); body=json.loads(bundle.read_text()); body["segments"].append({**body["segments"][0], "segment_id":"10-20"}); _rebind_bundle(bundle,body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")
    bundle, authority, _ = _write_producer_bundle(tmp_path); body=json.loads(bundle.read_text()); body["segments"][0]["checkpoint_shard_ids"] = []; _rebind_bundle(bundle,body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


def test_producer_bundle_rejects_reduced_four_column_agg_trade_parquet(tmp_path):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, files = _write_producer_bundle(tmp_path)
    files["agg"].chmod(0o644)
    pq.write_table(pa.table({"timestamp": pa.array([10, 20], type=pa.int64()), "price": pa.array([100.0, 101.0], type=pa.float64()), "quantity": pa.array([1.0, 2.0], type=pa.float64()), "is_buyer_maker": pa.array([False, True], type=pa.bool_())}), files["agg"])
    files["agg"].chmod(0o444)
    body=json.loads(bundle.read_text()); item=body["agg_trade_shards"][0]; item["size"]=files["agg"].stat().st_size; item["sha256"]=hashlib.sha256(files["agg"].read_bytes()).hexdigest(); _rebind_bundle(bundle,body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


@pytest.mark.parametrize("kind,key", [("diff", "diff_shards"), ("agg", "agg_trade_shards")])
def test_producer_bundle_requires_adjacency_and_rejects_shared_boundary(tmp_path, kind, key):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, files = _write_producer_bundle(tmp_path); body=json.loads(bundle.read_text())
    for family, bundle_key, source, schema in (("diff", "diff_shards", "DepthL2RawRecorder", "depth_l2_raw/diff-v1"), ("agg", "agg_trade_shards", "DataDownloader.download_agg_trades", "agg_trade/v1")):
        extra=files["agg"].with_name(f"{family}2.parquet"); _write_producer_parquet(extra, family, start=21, end=30); original=body[bundle_key][0]
        body[bundle_key].append({**original, "id":f"{family}2", "path":extra.name, "size":extra.stat().st_size, "sha256":hashlib.sha256(extra.read_bytes()).hexdigest(), "schema":schema, "source_type":source, "start_ms":21, "end_ms":30})
        body["segments"][0][f"{'agg_trade' if family == 'agg' else family}_shard_ids"]=[original["id"], f"{family}2"]
    body["segments"][0]["end_ms"]=30; _rebind_bundle(bundle,body)
    assert validate_replay_bundle(bundle, authority, project_id="rtb").segments[0].end_ms == 30
    item=body[key][1]; path=files["agg"].with_name(f"{kind}2.parquet"); path.chmod(0o644); _write_producer_parquet(path,kind,start=20,end=30); path.chmod(0o444); item.update({"size":path.stat().st_size,"sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"start_ms":20}); _rebind_bundle(bundle,body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


@pytest.mark.parametrize("field", ["base_latency_ms", "insert_latency_ms", "cancel_latency_ms"])
def test_producer_bundle_rejects_each_latency_component_mutation(tmp_path, field):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path); body=json.loads(bundle.read_text()); body["execution"][field] += 1; _rebind_bundle(bundle,body)
    with pytest.raises(ManifestError): validate_replay_bundle(bundle, authority, project_id="rtb")


def test_v3_replay_bundle_rejects_reduced_emitter_shape(tmp_path):
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    body = json.loads(bundle.read_text())
    for field in ("scope", "evidence_class", "self_approved", "predecessor_capture_authority_sha256", "capture_receipt_sha256", "acquisition_receipt_sha256", "snapshot_binding_sha256"):
        body.pop(field)
    _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError, match="producer-native bundle"):
        validate_replay_bundle(bundle, authority, project_id="rtb")


def test_replay_bundle_rejects_v1_authority_bypass(tmp_path):
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    legacy = {"version": 1, "roots": [{"id": "producer", "path": str(authority.parent / "producer-0"), "project_id": "rtb", "kind": "active"}]}
    # Preserve the actual root while removing operator prerequisite fields.
    legacy["roots"][0]["path"] = json.loads(authority.read_text())["roots"][0]["path"]
    authority.chmod(0o644); authority.write_text(json.dumps(legacy)); authority.chmod(0o444)
    body = json.loads(bundle.read_text()); body["authority_hash"] = _bundle_hash(legacy); _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError, match="operator input authority"):
        validate_replay_bundle(bundle, authority, project_id="rtb")


def test_production_validator_rejects_predecessor_hash_projected_only_from_bundle(tmp_path):
    """A bundle projection cannot replace immutable predecessor capture-authority bytes."""
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    document = json.loads(authority.read_text())
    document["predecessor_capture_authority"]["sha256"] = "b" * 64
    authority.chmod(0o644); authority.write_bytes(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()); authority.chmod(0o444)
    body = json.loads(bundle.read_text())
    body["authority_hash"] = _bundle_hash(document)
    _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError, match="predecessor"):
        validate_replay_bundle(bundle, authority, project_id="rtb")

@pytest.mark.parametrize("tamper", range(20))
def test_production_validator_rejects_exact_authority_projection_tampers(tmp_path, tamper):
    """Every production projection relationship is exact, not merely well-shaped."""
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_replay_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path)
    document, body = json.loads(authority.read_text()), json.loads(bundle.read_text())
    if tamper < 4:
        body[("capture_receipt_sha256", "acquisition_receipt_sha256", "snapshot_binding_sha256", "predecessor_capture_authority_sha256")[tamper]] = "f" * 64
    elif tamper < 8:
        document["predecessor_capture_authority"]["sha256"] = "e" * 64
    elif tamper < 12:
        document["roots"].append({"id": f"extra{tamper}", "path": str(tmp_path), "project_id": "rtb", "kind": "immutable_input"})
    elif tamper < 16:
        capture = Path(document["roots"][0]["path"]) / "capture-authority.json"
        capture.chmod(0o644); item = json.loads(capture.read_text()); item["root"]["kind"] = "fixture"; capture.write_text(json.dumps(item, sort_keys=True, separators=(",", ":"))); capture.chmod(0o444)
        document["predecessor_capture_authority"]["sha256"] = hashlib.sha256(capture.read_bytes()).hexdigest()
    else:
        body["segments"] = []
    authority.chmod(0o644); authority.write_bytes(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()); authority.chmod(0o444)
    body["authority_hash"] = _bundle_hash(document); _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError):
        validate_replay_bundle(bundle, authority, project_id="rtb")
