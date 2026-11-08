"""Strict-TDD coverage for isolated auxiliary aggTrade acquisition."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from scripts import prepare_l2_replay_bundle as bundle

START = 1787406600000
END = START + 600000


def _acquisition_payload(agg: Path, staging: Path) -> dict:
    plan = {"version": 1, "kind": "auxiliary_aggtrade_acquisition", "symbol": "BTCUSDT", "start_ms": START, "end_ms": END, "duration_ms": END - START, "staging": str(staging), "endpoint": "https://data.binance.vision/data/futures/um/daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2026-08-22.zip", "expected_network_calls": 1, "expected_files": 2, "expected_bytes": None, "classification": "auxiliary_acquisition_only"}
    return {**plan, "plan_sha256": bundle._plan_hash(plan), "aggtrade_file": agg.name, "aggtrade_sha256": hashlib.sha256(agg.read_bytes()).hexdigest(), "aggtrade_size": agg.stat().st_size, "aggtrade_count": 1, "observed_start_ms": START + 2, "observed_end_ms": START + 2, "coverage_claim": "nonempty_auxiliary_rows_only_not_continuous_or_sequence_certified"}


@pytest.fixture(autouse=True)
def isolated_staging_root(tmp_path, monkeypatch):
    original = bundle.STAGING_ROOT
    monkeypatch.setattr(bundle, "STAGING_ROOT", tmp_path.resolve())
    return original


def test_acquire_plan_rejects_symbol_order_duration_future_and_staging(tmp_path, monkeypatch):
    good = str((tmp_path / "stage").resolve())
    with pytest.raises(ValueError, match="BTCUSDT"):
        bundle.acquire_plan("ETHUSDT", START, END, good)
    with pytest.raises(ValueError, match="ordered"):
        bundle.acquire_plan("BTCUSDT", END, START, good)
    with pytest.raises(ValueError, match="10-minute"):
        bundle.acquire_plan("BTCUSDT", START, END + 1, good)
    monkeypatch.setattr(bundle.time, "time", lambda: 1)
    with pytest.raises(ValueError, match="future"):
        bundle.acquire_plan("BTCUSDT", START, END, good)
    monkeypatch.undo()
    with pytest.raises(ValueError, match="absolute"):
        bundle.acquire_plan("BTCUSDT", START, END, "relative")


def test_acquire_estimate_is_deterministic_and_has_no_side_effects(tmp_path):
    stage = (tmp_path / "stage").resolve()
    one = bundle.acquire_plan("BTCUSDT", START, END, str(stage))
    two = bundle.acquire_plan("BTCUSDT", START, END, str(stage))
    assert one == two
    assert one["expected_network_calls"] == 1
    assert one["expected_bytes"] is None
    assert one["classification"] == "auxiliary_acquisition_only"
    assert not stage.exists()
    stage.mkdir()
    with pytest.raises(FileExistsError, match="collision"):
        bundle.acquire_plan("BTCUSDT", START, END, str(stage))


def test_acquire_execute_clips_validates_and_writes_receipt(tmp_path, monkeypatch):
    stage = (tmp_path / "stage").resolve()
    async def fake_download(staging, symbol, date_from):
        target = staging / "btcusdt" / "aggTrades"
        target.mkdir(parents=True)
        pd.DataFrame({"timestamp": [START + 1, END - 2], "price": [1.0, 2.0], "quantity": [1.0, 1.0], "is_buyer_maker": [True, False]}).to_parquet(target / f"{date_from}.parquet", index=False)
        return {"days_downloaded": 1}
    monkeypatch.setattr(bundle, "_download", fake_download)
    receipt = bundle.execute_acquisition("BTCUSDT", START, END, str(stage))
    assert receipt["aggtrade_count"] == 2
    assert (stage / "aggtrades.parquet").is_file()
    assert (stage / "acquisition-receipt.json").is_file()
    assert not (stage / "btcusdt").exists()


def test_acquire_execute_cleans_owned_partial_on_bad_coverage(tmp_path, monkeypatch):
    stage = (tmp_path / "stage").resolve()
    async def fake_download(staging, symbol, date_from):
        target = staging / "btcusdt" / "aggTrades"
        target.mkdir(parents=True)
        pd.DataFrame({"timestamp": [START - 1], "price": [1.0], "quantity": [1.0], "is_buyer_maker": [True]}).to_parquet(target / f"{date_from}.parquet", index=False)
        return {"days_downloaded": 1}
    monkeypatch.setattr(bundle, "_download", fake_download)
    with pytest.raises(ValueError, match="no rows"):
        bundle.execute_acquisition("BTCUSDT", START, END, str(stage))
    assert not stage.exists()


def test_acquire_public_fetch_reaches_injected_vision_seam_without_backend(tmp_path, monkeypatch):
    stage = (tmp_path / "stage").resolve()
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("BTCUSDT-aggTrades-2026-08-22.csv", "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker\n1,1,1,1,1,1787406600000,true\n2,2,1,2,2,1787407199999,false\n")
    calls = []
    monkeypatch.setattr(bundle, "_public_fetch", lambda url: calls.append(url) or payload.getvalue())
    sys.modules.pop("backend.backtest", None)
    receipt = bundle.execute_acquisition("BTCUSDT", START, END, str(stage))
    assert calls == [receipt["endpoint"]]
    assert "backend.backtest" not in sys.modules
    assert receipt["aggtrade_count"] == 2


def test_execute_race_collision_preserves_other_owner_staging(tmp_path, monkeypatch):
    stage = (tmp_path / "stage").resolve()
    plan = bundle.acquire_plan("BTCUSDT", START, END, str(stage))
    stage.mkdir()
    sentinel = stage / "other-owner.txt"
    sentinel.write_text("preserve", encoding="utf-8")
    monkeypatch.setattr(bundle, "_download", lambda *_: (_ for _ in ()).throw(AssertionError("must not fetch")))
    with pytest.raises(FileExistsError, match="collision"):
        bundle.execute_acquisition("BTCUSDT", START, END, str(stage))
    assert sentinel.read_text(encoding="utf-8") == "preserve"


def test_execute_rejects_rehashed_caller_plan_before_fetch_or_write(tmp_path, monkeypatch):
    forged = dict(bundle.acquire_plan("BTCUSDT", START, END, str((tmp_path / "a").resolve())))
    forged["staging"] = str((tmp_path / "b").resolve())
    forged["plan_sha256"] = hashlib.sha256(json.dumps({k: v for k, v in forged.items() if k != "plan_sha256"}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    monkeypatch.setattr(bundle, "_download", lambda *_: pytest.fail("must not fetch"))
    with pytest.raises(TypeError):
        bundle.execute_acquisition(forged)
    assert not Path(forged["staging"]).exists()


def test_execute_rebuilds_deterministic_plan_from_direct_args(tmp_path, monkeypatch):
    stage = (tmp_path / "stage").resolve()
    expected = bundle.acquire_plan("BTCUSDT", START, END, str(stage))
    async def fake_download(staging, symbol, date_from):
        target = staging / "btcusdt" / "aggTrades"; target.mkdir(parents=True)
        pd.DataFrame({"timestamp": [START + 1], "price": [1.0], "quantity": [1.0], "is_buyer_maker": [True]}).to_parquet(target / f"{date_from}.parquet", index=False)
        return {"days_downloaded": 1}
    monkeypatch.setattr(bundle, "_download", fake_download)
    assert bundle.execute_acquisition("BTCUSDT", START, END, str(stage))["plan_sha256"] == expected["plan_sha256"]


@pytest.mark.skipif(os.name != "nt", reason="junctions are unavailable")
def test_staging_rejects_existing_junction_before_fetch(tmp_path, monkeypatch):
    target, link = tmp_path / "foreign", tmp_path / "junction"
    target.mkdir()
    if os.system(f'cmd /c mklink /J "{link}" "{target}" >nul 2>nul'):
        pytest.skip("junction creation unavailable")
    calls = []
    monkeypatch.setattr(bundle, "_download", lambda *_: calls.append(True))
    with pytest.raises(ValueError, match="symlink"):
        bundle.execute_acquisition("BTCUSDT", START, END, str(link / "stage"))
    assert calls == [] and target.exists()

def test_stable_staging_root_ignores_temp_redirect(tmp_path, monkeypatch, isolated_staging_root):
    expected_import_root = (Path(os.environ["LOCALAPPDATA"]) / "Temp" / "rtb-flow-l2").resolve()
    assert isolated_staging_root == expected_import_root
    canonical = (tmp_path / "canonical" / "Temp" / "rtb-flow-l2").resolve()
    monkeypatch.setattr(bundle, "STAGING_ROOT", canonical)
    monkeypatch.setenv("TEMP", str(tmp_path / "session")); monkeypatch.setenv("TMP", str(tmp_path / "session"))
    stage = canonical / "rtb-l2-acquire-20260822"
    stage.mkdir(parents=True)
    sentinel = stage / "other-owner.txt"
    sentinel.write_bytes(b"preserve collision owner")
    assert bundle._safe_staging(str(stage)) == stage
    with pytest.raises(FileExistsError, match="collision"):
        bundle.acquire_plan("BTCUSDT", START, END, str(stage))
    with pytest.raises(ValueError, match="staging root"):
        bundle.acquire_plan("BTCUSDT", START, END, str(tmp_path / "outside"))
    assert sentinel.read_bytes() == b"preserve collision owner"
    assert list(stage.iterdir()) == [sentinel]
    assert not (tmp_path / "outside").exists()

def test_snapshot_consumes_fixed_authority_and_freezes_identical_copy(tmp_path, monkeypatch):
    raw, out = tmp_path / "raw", tmp_path / "snapshot"
    for kind in ("checkpoint", "diff"): (raw / kind).mkdir(parents=True)
    times = list(range(START, END, 10_000))
    pd.DataFrame({"timestamp": times, "last_u": range(len(times)), "bid_prices": [[1.0]] * len(times), "bid_qtys": [[1.0]] * len(times), "ask_prices": [[2.0]] * len(times), "ask_qtys": [[1.0]] * len(times)}).to_parquet(raw / "checkpoint" / f"{times[0]}-{times[-1]}.closed.parquet", index=False)
    pd.DataFrame({"timestamp": [START + 1], "U": [1], "u": [1], "pu": [0], "bid_prices": [[1.0]], "bid_qtys": [[1.0]], "ask_prices": [[2.0]], "ask_qtys": [[1.0]]}).to_parquet(raw / "diff" / f"{START + 1}-{START + 1}.closed.parquet", index=False)
    (raw / ".writer_lock").write_text(json.dumps({"pid": 17, "started_at": "2026-08-27T14:36:35.476786+00:00", "nonce": "a" * 32}), encoding="utf-8")
    authority = tmp_path / "authority.json"; authority.write_text(json.dumps({"version": 1, "project_id": "rtb", "issuer": "ramTraderBook", "revision": 1, "root": {"id": "btcusdt-depth-l2-raw", "path": str(raw), "project_id": "rtb", "kind": "captured_recorder"}}), encoding="utf-8")
    agg = tmp_path / "aggtrades.parquet"; pd.DataFrame({"timestamp": [START + 2], "price": [1.0], "quantity": [1.0], "is_buyer_maker": [True]}).to_parquet(agg, index=False)
    acquisition = tmp_path / "acquisition.json"; acquisition.write_text(json.dumps(_acquisition_payload(agg, tmp_path)), encoding="utf-8")
    monkeypatch.setattr(bundle, "CAPTURE_AUTHORITY", authority)
    guarded, original_guard = [], bundle._preopen_path_guard
    monkeypatch.setattr(bundle, "_preopen_path_guard", lambda path: (guarded.append(Path(path)), original_guard(path))[1])
    monkeypatch.setattr(bundle.pd, "read_parquet", lambda *_a, **_k: pytest.fail("snapshot must not materialize pandas"))
    original_parquet_file = bundle.pq.ParquetFile
    class NoPandasParquetFile:
        def __init__(self, *args, **kwargs): self._file = original_parquet_file(*args, **kwargs)
        def __getattr__(self, name): return getattr(self._file, name)
        def iter_batches(self, *args, **kwargs):
            for batch in self._file.iter_batches(*args, **kwargs):
                yield type("NoPandasBatch", (), {"to_pandas": lambda *_: pytest.fail("snapshot must not materialize RecordBatch"), "__getattr__": lambda _, name: getattr(batch, name)})()
    monkeypatch.setattr(bundle.pq, "ParquetFile", NoPandasParquetFile)
    receipt = bundle.snapshot("rtb", START, END, str(acquisition), str(out))
    assert receipt["authority_sha256"] == hashlib.sha256(authority.read_bytes()).hexdigest()
    assert {authority, raw, raw / ".writer_lock", acquisition, agg, raw / "checkpoint" / f"{times[0]}-{times[-1]}.closed.parquet", out}.issubset(guarded)
    assert (out / "capture-receipt.json").is_file() and (out / ".writer_lock").exists() is False
    assert hashlib.sha256((out / "aggtrades.parquet").read_bytes()).hexdigest() == hashlib.sha256(agg.read_bytes()).hexdigest()
    (out / "unexpected").mkdir()
    with pytest.raises(FileExistsError, match="destination"):
        bundle.snapshot("rtb", START, END, str(acquisition), str(out))
    (out / "unexpected").rmdir()
    receipt_path = out / "capture-receipt.json"; receipt_path.chmod(0o600)
    with pytest.raises(FileExistsError, match="destination"):
        bundle.snapshot("rtb", START, END, str(acquisition), str(out))
    receipt_path.write_text("{}", encoding="utf-8")
    with pytest.raises(FileExistsError, match="destination"):
        bundle.snapshot("rtb", START, END, str(acquisition), str(out))
    pd.DataFrame({"timestamp": times, "last_u": range(len(times)), "bid_prices": [["bad"]] * len(times), "bid_qtys": [[1.0]] * len(times), "ask_prices": [[2.0]] * len(times), "ask_qtys": [[1.0]] * len(times)}).to_parquet(raw / "checkpoint" / f"{times[0]}-{times[-1]}.closed.parquet", index=False)
    with pytest.raises(ValueError, match="recorder metadata/schema"):
        bundle.snapshot("rtb", START, END, str(acquisition), str(tmp_path / "invalid-schema"))


def test_snapshot_accepts_real_lock_for_prior_closed_day_without_invented_shard_authority(tmp_path, monkeypatch):
    raw, out = tmp_path / "raw", tmp_path / "snapshot"
    for kind in ("checkpoint", "diff"):
        (raw / kind).mkdir(parents=True)
    times = list(range(START, END, 10_000))
    active = raw / "checkpoint" / f"{times[0]}-{times[-1]}.active.parquet"
    frame = pd.DataFrame({"timestamp": times, "last_u": range(len(times)), "bid_prices": [[1.0]] * len(times), "bid_qtys": [[1.0]] * len(times), "ask_prices": [[2.0]] * len(times), "ask_qtys": [[1.0]] * len(times)})
    frame.to_parquet(active, index=False)
    closed = raw / "checkpoint" / f"{times[0]}-{times[-1]}.closed.parquet"
    frame.to_parquet(closed, index=False)
    pd.DataFrame({"timestamp": [START + 1], "U": [1], "u": [1], "pu": [0], "bid_prices": [[1.0]], "bid_qtys": [[1.0]], "ask_prices": [[2.0]], "ask_qtys": [[1.0]]}).to_parquet(raw / "diff" / f"{START + 1}-{START + 1}.closed.parquet", index=False)
    (raw / ".writer_lock").write_text(json.dumps({"pid": 17, "started_at": "2026-08-27T14:36:35.476786+00:00", "nonce": "a" * 32}), encoding="utf-8")
    authority = tmp_path / "authority.json"; authority.write_text(json.dumps({"version": 1, "project_id": "rtb", "issuer": "ramTraderBook", "revision": 1, "root": {"id": "btcusdt-depth-l2-raw", "path": str(raw), "project_id": "rtb", "kind": "captured_recorder"}}), encoding="utf-8")
    agg = tmp_path / "aggtrades.parquet"; pd.DataFrame({"timestamp": [START + 2], "price": [1.0], "quantity": [1.0], "is_buyer_maker": [True]}).to_parquet(agg, index=False)
    acquisition = tmp_path / "acquisition.json"; acquisition.write_text(json.dumps(_acquisition_payload(agg, tmp_path)), encoding="utf-8")
    monkeypatch.setattr(bundle, "CAPTURE_AUTHORITY", authority)
    receipt = bundle.snapshot("rtb", START, END, str(acquisition), str(out))
    assert {item["path"] for item in receipt["files"]} == {str(closed.relative_to(raw)), str((raw / "diff" / f"{START + 1}-{START + 1}.closed.parquet").relative_to(raw))}
    assert not (out / active.relative_to(raw)).exists()


def test_writer_lock_rejects_current_event_day_after_midnight_rollover(tmp_path, monkeypatch):
    root = tmp_path / "raw"; root.mkdir()
    (root / ".writer_lock").write_text(json.dumps({
        "pid": 17, "started_at": "2026-08-21T23:59:59+00:00", "nonce": "a" * 32,
    }), encoding="utf-8")
    monkeypatch.setattr(bundle.time, "time", lambda: START / 1000)
    with pytest.raises(ValueError, match="active UTC day"):
        bundle._writer_lock(root, START)


def test_bounded_sha256_never_uses_whole_file_read(tmp_path, monkeypatch):
    candidate = tmp_path / "attacker-controlled.parquet"
    candidate.write_bytes(b"x" * (bundle.HASH_CHUNK_BYTES + 1))
    monkeypatch.setattr(Path, "read_bytes", lambda *_: pytest.fail("whole-file read"))
    assert bundle._bounded_sha256(candidate) == hashlib.sha256(b"x" * (bundle.HASH_CHUNK_BYTES + 1)).hexdigest()


def test_snapshot_rejects_incomplete_or_tampered_acquisition_receipt_before_destination(tmp_path, monkeypatch):
    raw = tmp_path / "raw"; raw.mkdir()
    (raw / ".writer_lock").write_text(json.dumps({"pid": 17, "started_at": "2026-08-27T14:36:35.476786+00:00", "nonce": "a" * 32}), encoding="utf-8")
    authority = tmp_path / "authority.json"; authority.write_text(json.dumps({"version": 1, "project_id": "rtb", "issuer": "ramTraderBook", "revision": 1, "root": {"id": "btcusdt-depth-l2-raw", "path": str(raw), "project_id": "rtb", "kind": "captured_recorder"}}), encoding="utf-8")
    receipt = tmp_path / "receipt.json"; receipt.write_text(json.dumps({"aggtrade_file": "missing.parquet"}), encoding="utf-8")
    monkeypatch.setattr(bundle, "CAPTURE_AUTHORITY", authority)
    with pytest.raises(ValueError, match="acquisition receipt"):
        bundle.snapshot("rtb", START, END, str(receipt), str(tmp_path / "out"))
    assert not (tmp_path / "out").exists()


def test_snapshot_rejects_missing_or_malformed_real_writer_lock(tmp_path, monkeypatch):
    root = tmp_path / "raw"
    root.mkdir()
    authority = tmp_path / "authority.json"
    authority.write_text(json.dumps({"version": 1, "project_id": "rtb", "issuer": "ramTraderBook", "revision": 1, "root": {"id": "btcusdt-depth-l2-raw", "path": str(root), "project_id": "rtb", "kind": "captured_recorder"}}), encoding="utf-8")
    agg = tmp_path / "aggtrades.parquet"
    pd.DataFrame({"timestamp": [START + 2], "price": [1.0], "quantity": [1.0], "is_buyer_maker": [True]}).to_parquet(agg, index=False)
    acquisition = tmp_path / "acquisition.json"
    acquisition.write_text(json.dumps(_acquisition_payload(agg, tmp_path)), encoding="utf-8")
    monkeypatch.setattr(bundle, "CAPTURE_AUTHORITY", authority)
    for lock in (None, "{}", json.dumps({"pid": 1, "started_at": "bad", "nonce": "x"})):
        marker = root / ".writer_lock"
        if lock is None:
            marker.unlink(missing_ok=True)
        else:
            marker.write_text(lock, encoding="utf-8")
        with pytest.raises(ValueError, match="writer lock"):
            bundle.snapshot("rtb", START, END, str(acquisition), str(tmp_path / f"out-{str(lock)!r}"))


def test_acquisition_validation_rejects_noncanonical_endpoint_coverage_or_types(tmp_path):
    agg = tmp_path / "aggtrades.parquet"
    pd.DataFrame({"timestamp": [START + 2], "price": [1.0], "quantity": [1.0], "is_buyer_maker": [True]}).to_parquet(agg, index=False)
    for key, value in (("endpoint", "https://evil.invalid/x"), ("coverage_claim", "continuous"), ("migration_reissuance", {"kind": "wrong"})):
        payload = _acquisition_payload(agg, tmp_path)
        payload[key] = value
        if key == "migration_reissuance": payload["predecessor_receipt_sha256"] = "x" * 64
        payload["plan_sha256"] = bundle._plan_hash({name: payload[name] for name in ("version", "kind", "symbol", "start_ms", "end_ms", "duration_ms", "staging", "endpoint", "expected_network_calls", "expected_files", "expected_bytes", "classification")})
        receipt = tmp_path / f"{key}.json"; receipt.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ValueError, match="acquisition receipt"):
            bundle._validate_acquisition(receipt, START, END)


def test_snapshot_rejects_oversized_authority_and_receipt_without_unbounded_read(tmp_path, monkeypatch):
    oversized = tmp_path / "oversized.json"
    oversized.write_bytes(b"x" * (bundle.MAX_RECEIPT_BYTES + 1))
    monkeypatch.setattr(bundle, "CAPTURE_AUTHORITY", oversized)
    with pytest.raises(ValueError, match="capture authority"):
        bundle._capture_authority("rtb")
    with pytest.raises(ValueError, match="acquisition receipt"):
        bundle._validate_acquisition(oversized, START, END)


def test_snapshot_rejects_acquisition_and_destination_parent_redirects(tmp_path, monkeypatch):
    raw, foreign = tmp_path / "raw", tmp_path / "foreign"
    for kind in ("checkpoint", "diff"): (raw / kind).mkdir(parents=True)
    foreign.mkdir()
    times = list(range(START, END, 10_000))
    pd.DataFrame({"timestamp": times, "last_u": range(len(times)), "bid_prices": [[1.0]] * len(times), "bid_qtys": [[1.0]] * len(times), "ask_prices": [[2.0]] * len(times), "ask_qtys": [[1.0]] * len(times)}).to_parquet(raw / "checkpoint" / f"{times[0]}-{times[-1]}.closed.parquet", index=False)
    pd.DataFrame({"timestamp": [START + 1], "U": [1], "u": [1], "pu": [0], "bid_prices": [[1.0]], "bid_qtys": [[1.0]], "ask_prices": [[2.0]], "ask_qtys": [[1.0]]}).to_parquet(raw / "diff" / f"{START + 1}-{START + 1}.closed.parquet", index=False)
    (raw / ".writer_lock").write_text(json.dumps({"pid": 17, "started_at": "2026-08-27T14:36:35.476786+00:00", "nonce": "a" * 32}), encoding="utf-8")
    authority = tmp_path / "authority.json"; authority.write_text(json.dumps({"version": 1, "project_id": "rtb", "issuer": "ramTraderBook", "revision": 1, "root": {"id": "btcusdt-depth-l2-raw", "path": str(raw), "project_id": "rtb", "kind": "captured_recorder"}}), encoding="utf-8")
    agg = tmp_path / "aggtrades.parquet"; pd.DataFrame({"timestamp": [START + 2], "price": [1.0], "quantity": [1.0], "is_buyer_maker": [True]}).to_parquet(agg, index=False)
    acquisition = tmp_path / "acquisition.json"; acquisition.write_text(json.dumps(_acquisition_payload(agg, tmp_path)), encoding="utf-8")
    redirected_receipt = tmp_path / "receipt-link.json"; redirected_receipt.symlink_to(acquisition)
    monkeypatch.setattr(bundle, "CAPTURE_AUTHORITY", authority)
    with pytest.raises(ValueError, match="acquisition receipt"):
        bundle.snapshot("rtb", START, END, str(redirected_receipt), str(tmp_path / "out"))
    parent_link = tmp_path / "output-link"; parent_link.symlink_to(foreign, target_is_directory=True)
    with pytest.raises(FileExistsError, match="destination"):
        bundle.snapshot("rtb", START, END, str(acquisition), str(parent_link / "out"))
    assert not (foreign / "out").exists()


@pytest.mark.skipif(os.name != "nt", reason="junctions are unavailable")
def test_snapshot_rejects_capture_root_and_destination_junctions(tmp_path, monkeypatch):
    raw, foreign = tmp_path / "raw", tmp_path / "foreign"
    raw.mkdir(); foreign.mkdir()
    root_link, output_link = tmp_path / "root-junction", tmp_path / "output-junction"
    if os.system(f'cmd /c mklink /J "{root_link}" "{raw}" >nul 2>nul') or os.system(f'cmd /c mklink /J "{output_link}" "{foreign}" >nul 2>nul'):
        pytest.skip("junction creation unavailable")
    authority = tmp_path / "authority.json"
    authority.write_text(json.dumps({"version": 1, "project_id": "rtb", "issuer": "ramTraderBook", "revision": 1, "root": {"id": "btcusdt-depth-l2-raw", "path": str(root_link), "project_id": "rtb", "kind": "captured_recorder"}}), encoding="utf-8")
    monkeypatch.setattr(bundle, "CAPTURE_AUTHORITY", authority)
    with pytest.raises(ValueError, match="capture root redirects"):
        bundle.snapshot("rtb", START, END, "unused", str(tmp_path / "unused"))
    source = raw / "checkpoint.parquet"; pd.DataFrame({"timestamp": list(range(42))}).to_parquet(source, index=False)
    agg = tmp_path / "agg.parquet"; agg.write_bytes(b"x")
    monkeypatch.setattr(bundle, "_capture_authority", lambda _: (raw, "authority"))
    monkeypatch.setattr(bundle, "_writer_lock", lambda *_: "lock")
    monkeypatch.setattr(bundle, "_validate_acquisition", lambda *_: (b"receipt", {"aggtrade_size": 1, "aggtrade_sha256": hashlib.sha256(b"x").hexdigest()}, agg))
    monkeypatch.setattr(bundle, "_capture_files", lambda *_: [(source, 0, 41)])
    with pytest.raises(FileExistsError, match="destination"):
        bundle.snapshot("rtb", START, END, "unused", str(output_link / "snapshot"))
    assert not (foreign / "snapshot").exists()


def test_snapshot_rejects_tampered_aggtrade_column_types_in_bounded_validation(tmp_path):
    for column, value in (("timestamp", "bad"), ("price", "bad"), ("quantity", "bad"), ("is_buyer_maker", 1)):
        agg = tmp_path / f"{column}.parquet"
        pd.DataFrame({"timestamp": [START + 2], "price": [1.0], "quantity": [1.0], "is_buyer_maker": [True]}).assign(**{column: [value]}).to_parquet(agg, index=False)
        receipt = tmp_path / f"{column}.json"
        receipt.write_text(json.dumps(_acquisition_payload(agg, tmp_path)), encoding="utf-8")
        with pytest.raises(ValueError, match="acquisition receipt"):
            bundle._validate_acquisition(receipt, START, END)


def test_snapshot_copy_failure_cleans_owned_temp_and_preserves_source_and_lock(tmp_path, monkeypatch):
    raw, out = tmp_path / "raw", tmp_path / "snapshot"
    for kind in ("checkpoint", "diff"): (raw / kind).mkdir(parents=True)
    times = list(range(START, END, 10_000))
    pd.DataFrame({"timestamp": times, "last_u": range(len(times)), "bid_prices": [[1.0]] * len(times), "bid_qtys": [[1.0]] * len(times), "ask_prices": [[2.0]] * len(times), "ask_qtys": [[1.0]] * len(times)}).to_parquet(raw / "checkpoint" / f"{times[0]}-{times[-1]}.closed.parquet", index=False)
    pd.DataFrame({"timestamp": [START + 1], "U": [1], "u": [1], "pu": [0], "bid_prices": [[1.0]], "bid_qtys": [[1.0]], "ask_prices": [[2.0]], "ask_qtys": [[1.0]]}).to_parquet(raw / "diff" / f"{START + 1}-{START + 1}.closed.parquet", index=False)
    lock = raw / ".writer_lock"; lock.write_text(json.dumps({"pid": 17, "started_at": "2026-08-27T14:36:35.476786+00:00", "nonce": "a" * 32}), encoding="utf-8")
    authority = tmp_path / "authority.json"; authority.write_text(json.dumps({"version": 1, "project_id": "rtb", "issuer": "ramTraderBook", "revision": 1, "root": {"id": "btcusdt-depth-l2-raw", "path": str(raw), "project_id": "rtb", "kind": "captured_recorder"}}), encoding="utf-8")
    agg = tmp_path / "aggtrades.parquet"; pd.DataFrame({"timestamp": [START + 2], "price": [1.0], "quantity": [1.0], "is_buyer_maker": [True]}).to_parquet(agg, index=False)
    acquisition = tmp_path / "acquisition.json"; acquisition.write_text(json.dumps(_acquisition_payload(agg, tmp_path)), encoding="utf-8")
    source_hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in raw.rglob("*") if path.is_file()}
    monkeypatch.setattr(bundle, "CAPTURE_AUTHORITY", authority)
    monkeypatch.setattr(bundle.shutil, "copyfile", lambda *_: (_ for _ in ()).throw(OSError("injected copy failure")))
    with pytest.raises(OSError, match="injected copy failure"):
        bundle.snapshot("rtb", START, END, str(acquisition), str(out))
    assert not out.exists() and not out.with_name(out.name + ".tmp").exists()
    assert source_hashes == {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in raw.rglob("*") if path.is_file()}


def test_preopen_guard_rejects_ancestor_symlinks_for_every_snapshot_role(tmp_path):
    foreign, redirected = tmp_path / "foreign", tmp_path / "redirected"
    foreign.mkdir()
    sentinel = foreign / "untouched.txt"; sentinel.write_text("foreign", encoding="utf-8")
    redirected.symlink_to(foreign, target_is_directory=True)
    roles = {
        "authority": redirected / "authority.json",
        "writer lock": redirected / ".writer_lock",
        "acquisition receipt": redirected / "receipt.json",
        "acquisition artifact": redirected / "aggtrades.parquet",
        "selected raw source": redirected / "checkpoint.parquet",
        "destination": redirected / "snapshot",
    }
    for role, path in roles.items():
        with pytest.raises(ValueError, match="redirect"):
            bundle._preopen_path_guard(path)
        assert sentinel.read_text(encoding="utf-8") == "foreign", role


@pytest.mark.skipif(os.name != "nt", reason="junctions are unavailable")
def test_preopen_guard_rejects_ancestor_junctions_without_touching_foreign_target(tmp_path):
    foreign, redirected = tmp_path / "foreign", tmp_path / "redirected"
    foreign.mkdir()
    sentinel = foreign / "untouched.txt"; sentinel.write_text("foreign", encoding="utf-8")
    if os.system(f'cmd /c mklink /J "{redirected}" "{foreign}" >nul 2>nul'):
        pytest.skip("junction creation unavailable")
    for name in ("authority.json", ".writer_lock", "receipt.json", "aggtrades.parquet", "checkpoint.parquet", "snapshot"):
        with pytest.raises(ValueError, match="redirect"):
            bundle._preopen_path_guard(redirected / name)
        assert sentinel.read_text(encoding="utf-8") == "foreign"


def test_checkpoint_viability_and_capture_admission_are_bounded_and_complete(tmp_path, monkeypatch):
    root = tmp_path / "raw"; folder = root / "checkpoint"; folder.mkdir(parents=True)
    good = folder / f"{START}-{START + 41}.closed.parquet"
    pd.DataFrame({"timestamp": range(START, START + 42), "last_u": range(42), "bid_prices": [[1.0]] * 42, "bid_qtys": [[1.0]] * 42, "ask_prices": [[2.0]] * 42, "ask_qtys": [[1.0]] * 42}).to_parquet(good, index=False)
    monkeypatch.setattr(bundle.pd, "read_parquet", lambda *_a, **_k: pytest.fail("full-column materialization"))
    assert bundle._checkpoint_viable([(good, START, START + 41)])
    assert bundle._capture_files(root, "checkpoint", START, END) == [(good, START, START + 41)]
    empty = tmp_path / "empty.parquet"; pd.DataFrame({"timestamp": []}).to_parquet(empty, index=False)
    assert not bundle._checkpoint_viable([(empty, 0, 0)])
    bad_type = folder / f"{START}-{START}.closed.parquet"
    pd.DataFrame({"timestamp": ["bad"], "last_u": [1], "bid_prices": [[1.0]], "bid_qtys": [[1.0]], "ask_prices": [[2.0]], "ask_qtys": [[1.0]]}).to_parquet(bad_type, index=False)
    with pytest.raises(ValueError, match="recorder metadata/schema"):
        bundle._capture_files(root, "checkpoint", START, END)
    bad_type.unlink(); good.unlink()
    pd.DataFrame({"timestamp": range(42), "last_u": range(42), "bid_prices": [[1.0]] * 42, "bid_qtys": [[1.0]] * 42, "ask_prices": [[2.0]] * 42, "ask_qtys": [[1.0]] * 42}).to_parquet(folder / "0-41.closed.parquet", index=False)
    with pytest.raises(ValueError, match="no overlapping"):
        bundle._capture_files(root, "checkpoint", START, END)


def test_emit_rejects_missing_or_redirected_snapshot_before_output(tmp_path):
    strategy = tmp_path / "strategy.yaml"; strategy.write_text("strategies: []\n", encoding="utf-8")
    execution = tmp_path / "execution.json"; execution.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="input authority"):
        bundle.emit_replay_bundle(tmp_path / "missing", strategy, execution, "rtb")
    redirected = tmp_path / "redirected"; redirected.symlink_to(tmp_path / "foreign", target_is_directory=True)
    with pytest.raises(ValueError, match="input authority"):
        bundle.emit_replay_bundle(redirected, strategy, execution, "rtb")


def test_emit_classification_is_authority_derived_not_caller_text(tmp_path):
    with pytest.raises(ValueError, match="classification"):
        bundle.emit_replay_bundle(tmp_path / "snapshot", tmp_path / "fixture.yaml", tmp_path / "execution.json", "rtb", evidence_class="captured_market")


def _operator_input_authority(tmp_path, **changes):
    root = tmp_path / "approved-inputs"; root.mkdir()
    strategy, execution = root / "strategy.yaml", root / "execution.json"
    strategy.write_text("strategies: []\n", encoding="utf-8")
    execution.write_text(json.dumps({"instrument_id": "BTCUSDT-PERP.BINANCE"}), encoding="utf-8")
    strategy.chmod(0o444); execution.chmod(0o444)
    predecessor = root / "capture-authority.json"; predecessor.write_bytes(json.dumps({"version": 1, "project_id": "rtb", "issuer": "ramTraderBook", "revision": 1, "root": {"id": "operator-inputs", "path": str(root), "project_id": "rtb", "kind": "captured_recorder"}}, sort_keys=True, separators=(",", ":")).encode()); predecessor.chmod(0o444)
    receipt = {"version": 1, "project_id": "rtb", "authority_sha256": hashlib.sha256(predecessor.read_bytes()).hexdigest(), "acquisition_receipt_sha256": "b" * 64, "interval": [1, 2], "files": [], "aggtrade_sha256": "c" * 64, "evidence": "captured_market_input_snapshot_not_fifo_or_promotion"}; receipt["binding_sha256"] = hashlib.sha256(bundle._canonical_json_bytes(receipt)).hexdigest()
    receipt_path = root / "capture-receipt.json"; receipt_path.write_bytes(bundle._canonical_json_bytes(receipt)); receipt_path.chmod(0o444)
    binding = lambda candidate: {"root_id": "operator-inputs", "path": candidate.name, "sha256": hashlib.sha256(candidate.read_bytes()).hexdigest(), "size": candidate.stat().st_size}
    document = {
        "version": 1, "project_id": "rtb",
        "roots": [{"id": "operator-inputs", "path": str(root), "project_id": "rtb", "kind": "immutable_input"}],
        "strategy": {"root_id": "operator-inputs", "path": strategy.name, "sha256": hashlib.sha256(strategy.read_bytes()).hexdigest(), "size": strategy.stat().st_size},
        "execution": {"root_id": "operator-inputs", "path": execution.name, "sha256": hashlib.sha256(execution.read_bytes()).hexdigest(), "size": execution.stat().st_size, "identity": {"instrument_id": "BTCUSDT-PERP.BINANCE"}},
        "derivation": {"converter_identity": "backend_nautilus.data.catalog_helpers"},
        "predecessor_capture_authority": binding(predecessor), "snapshot_receipt": binding(receipt_path),
        "prepared_by": "operator_authorized_prerequisite", "self_approved": False,
        "scope": {"result_class": "EXPERIMENTAL", "backtest_only": True, "sensitivity_only": True, "promotion_allowed": False},
    }
    document.update(changes)
    path = tmp_path / "input-authority.json"
    path.write_bytes(json.dumps(document, sort_keys=True, separators=(",", ":")).encode())
    path.chmod(0o444)
    return path, strategy, execution


def test_operator_input_authority_is_canonical_immutable_and_exact(tmp_path):
    from backend_nautilus.backtest.l2_manifest import validate_operator_input_authority
    path, strategy, execution = _operator_input_authority(tmp_path)
    admitted = validate_operator_input_authority(path, project_id="rtb", capture_authority_sha256="a" * 64)
    assert admitted["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert admitted["strategy_path"] == strategy.resolve() and admitted["execution_path"] == execution.resolve()
    assert admitted["scope"] == {"result_class": "EXPERIMENTAL", "backtest_only": True, "sensitivity_only": True, "promotion_allowed": False}


@pytest.mark.parametrize("changes", [
    {"unknown": True}, {"project_id": "other"}, {"prepared_by": "producer"}, {"self_approved": True},
    {"predecessor_capture_authority_sha256": "b" * 64}, {"scope": {"result_class": "EXPERIMENTAL", "backtest_only": True, "promotion_allowed": False}},
])
def test_operator_input_authority_rejects_unknown_identity_and_scope_mutations(tmp_path, changes):
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_operator_input_authority
    path, _, _ = _operator_input_authority(tmp_path, **changes)
    with pytest.raises(ManifestError):
        validate_operator_input_authority(path, project_id="rtb", capture_authority_sha256="a" * 64)


def test_operator_input_authority_rejects_writable_redirected_or_substituted_inputs(tmp_path):
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_operator_input_authority
    path, strategy, _ = _operator_input_authority(tmp_path)
    strategy.chmod(0o644)
    with pytest.raises(ManifestError): validate_operator_input_authority(path, project_id="rtb", capture_authority_sha256="a" * 64)
    strategy.chmod(0o444); path.chmod(0o644)
    with pytest.raises(ManifestError): validate_operator_input_authority(path, project_id="rtb", capture_authority_sha256="a" * 64)
    path.chmod(0o444); link = tmp_path / "authority-link.json"; link.symlink_to(path.name)
    with pytest.raises(ManifestError): validate_operator_input_authority(link, project_id="rtb", capture_authority_sha256="a" * 64)


def test_emit_requires_operator_input_authority_before_opening_snapshot(tmp_path):
    strategy = tmp_path / "strategy.yaml"; execution = tmp_path / "execution.json"
    strategy.write_text("strategies: []\n", encoding="utf-8"); execution.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="input authority"):
        bundle.emit_replay_bundle(tmp_path / "missing", strategy, execution, "rtb")
    with pytest.raises(SystemExit):
        bundle.main(["emit", "--snapshot", "missing", "--strategy", str(strategy), "--execution", str(execution), "--project-id", "rtb"])


def test_emit_projects_canonical_v3_with_root_relative_operator_bindings(tmp_path, monkeypatch):
    snapshot, inputs, output = tmp_path / "snapshot", tmp_path / "inputs", tmp_path / "out"
    snapshot.mkdir(); inputs.mkdir()
    checkpoint = snapshot / "checkpoint.parquet"; diff = snapshot / "diff.parquet"; agg = snapshot / "aggtrades.parquet"
    for path in (checkpoint, diff, agg): path.write_bytes(path.name.encode()); path.chmod(0o444)
    strategy = inputs / "strategy.yaml"; execution = inputs / "execution.json"
    strategy.write_text("strategies: []\n", encoding="utf-8"); execution.write_text('{"instrument_id":"BTCUSDT-PERP.BINANCE"}', encoding="utf-8")
    strategy.chmod(0o444); execution.chmod(0o444)
    authority_sha = "a" * 64
    receipt = {"version": 1, "project_id": "rtb", "authority_sha256": authority_sha, "acquisition_receipt_sha256": "b" * 64, "interval": [START + 1, END - 1], "files": [
        {"kind": "checkpoint", "path": checkpoint.name, "sha256": bundle._sha256(checkpoint), "size": checkpoint.stat().st_size, "start_ms": START, "end_ms": END},
        {"kind": "diff", "path": diff.name, "sha256": bundle._sha256(diff), "size": diff.stat().st_size, "start_ms": START, "end_ms": END},
    ], "aggtrade_sha256": bundle._sha256(agg), "evidence": "captured_market_input_snapshot_not_fifo_or_promotion"}
    receipt["binding_sha256"] = hashlib.sha256(bundle._canonical_json_bytes(receipt)).hexdigest()
    (snapshot / "capture-receipt.json").write_bytes(bundle._canonical_json_bytes(receipt)); (snapshot / "capture-receipt.json").chmod(0o444)
    monkeypatch.setattr(bundle, "_capture_authority", lambda project: (tmp_path, authority_sha))
    monkeypatch.setattr(bundle, "_parquet_bounds", lambda path: (START + 1, END - 1))
    monkeypatch.setattr(bundle, "_loaded_strategy_identity", lambda path: {"file_stem": "strategy", "yaml_name": "strategy.yaml", "strategy_names": [], "macro_entry_gate_enabled": True})
    monkeypatch.setattr("backend_nautilus.backtest.l2_manifest.validate_operator_input_authority", lambda *_a, **_k: {"sha256": "c" * 64, "strategy_path": strategy.resolve(), "execution_path": execution.resolve(), "execution_identity": json.loads(execution.read_text()), "derivation": {"converter_identity": "backend_nautilus.data.catalog_helpers"}, "scope": {"result_class": "EXPERIMENTAL", "backtest_only": True, "sensitivity_only": True, "promotion_allowed": False}, "roots": {"snapshot": snapshot.resolve(), "inputs": inputs.resolve()}, "root_ids": {snapshot.resolve(): "snapshot", inputs.resolve(): "inputs"}})
    payload = bundle.emit_replay_bundle(snapshot, strategy, execution, "rtb", input_authority_path=tmp_path / "authority.json", output=output)
    assert payload["version"] == 3 and payload["authority_hash"] == "c" * 64
    assert payload["strategy"]["root_id"] == "inputs" and payload["strategy"]["path"] == "strategy.yaml"
    assert payload["checkpoint_shards"][0]["root_id"] == "snapshot"
    assert payload["segments"] == [{"segment_id": "segment-0000", "start_ms": START + 1, "end_ms": END - 1, "checkpoint_shard_ids": [f"checkpoint:{checkpoint.name}"], "diff_shard_ids": [f"diff:{diff.name}"], "agg_trade_shard_ids": [f"agg_trade:{agg.name}"]}]
    assert payload["scope"] == {"result_class": "EXPERIMENTAL", "backtest_only": True, "sensitivity_only": True, "promotion_allowed": False}
    assert (output / "replay-bundle.json").read_bytes() == bundle._canonical_json_bytes(payload)
    assert bundle.emit_replay_bundle(snapshot, strategy, execution, "rtb", input_authority_path=tmp_path / "authority.json", output=output) == payload
