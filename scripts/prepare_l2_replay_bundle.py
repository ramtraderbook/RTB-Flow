"""Prepare an isolated auxiliary aggTrade acquisition for a later L2 replay bundle."""
from __future__ import annotations

import argparse
import datetime
import asyncio
import hashlib
import io
import json
import os
import shutil
import stat
import sys
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA_VISION_URL = "https://data.binance.vision"

MAX_DURATION_MS = 10 * 60 * 1000
HASH_CHUNK_BYTES = 1024 * 1024
MAX_RECEIPT_BYTES = 64 * 1024
REQUIRED_COLUMNS = ("timestamp", "price", "quantity", "is_buyer_maker")
LOCAL_APP_DATA = Path(os.environ["LOCALAPPDATA"]).resolve()
STAGING_ROOT = LOCAL_APP_DATA / "Temp" / "rtb-flow-l2"
CAPTURE_AUTHORITY = ROOT / "data" / "authorities" / "l2_capture_root_authority.json"


def _preopen_path_guard(path: Path) -> None:
    """Reject links/reparse points without resolving or following them."""
    for candidate in (Path(path), *Path(path).parents):
        try:
            metadata = os.lstat(candidate)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & 0x400:
            raise ValueError("path redirects through a symlink or reparse point")


def _day(start_ms: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(start_ms / 1000))


def _safe_staging(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("--staging must be an absolute, non-escaping path")
    for parent in (path, *path.parents):
        junction = getattr(parent, "is_junction", lambda: False)
        if parent.exists() and (parent.is_symlink() or junction()):
            raise ValueError("--staging must not traverse a symlink or junction")
    canonical = path.resolve(strict=False)
    if not canonical.is_relative_to(STAGING_ROOT):
        raise ValueError("--staging must remain within the canonical staging root")
    return canonical


def _plan_hash(plan: dict) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def acquire_plan(symbol: str, start_ms: int, end_ms: int, staging: str) -> dict:
    if symbol != "BTCUSDT":
        raise ValueError("only BTCUSDT aggTrade acquisition is supported")
    if start_ms < 0 or end_ms <= start_ms:
        raise ValueError("start-ms/end-ms must be ordered non-negative milliseconds")
    if end_ms - start_ms > MAX_DURATION_MS:
        raise ValueError("acquisition duration exceeds the 10-minute bound")
    if end_ms > int(time.time() * 1000):
        raise ValueError("future acquisition interval is not allowed")
    if _day(start_ms) != _day(end_ms - 1):
        raise ValueError("acquisition interval must remain within one UTC day")
    target = _safe_staging(staging)
    if target.exists():
        raise FileExistsError("staging collision: target must not already exist")
    day = _day(start_ms)
    plan = {
        "version": 1,
        "kind": "auxiliary_aggtrade_acquisition",
        "symbol": symbol,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "duration_ms": end_ms - start_ms,
        "staging": str(target),
        "endpoint": f"{DATA_VISION_URL}/data/futures/um/daily/aggTrades/{symbol}/{symbol}-aggTrades-{day}.zip",
        "expected_network_calls": 1,
        "expected_files": 2,
        "expected_bytes": None,
        "classification": "auxiliary_acquisition_only",
    }
    plan["plan_sha256"] = _plan_hash(plan)
    return plan


def _atomic_bytes(path: Path, value: bytes) -> None:
    _preopen_path_guard(path)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        temporary.write_bytes(value)
        with temporary.open("rb+") as handle:
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _bounded_sha256(path: Path) -> str:
    _preopen_path_guard(path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256(path: Path) -> str:
    return _bounded_sha256(path)


def _parquet_bounds(path: Path) -> tuple[int, int]:
    parquet = pq.ParquetFile(path)
    first = previous = None
    for batch in parquet.iter_batches(columns=["timestamp"], batch_size=1024):
        for value in batch.column(0):
            timestamp = value.as_py()
            first, previous = timestamp if first is None else first, timestamp
    if not isinstance(first, int) or not isinstance(previous, int):
        raise ValueError("aggTrade input has no timestamp bounds")
    return first, previous


def _bounded_json(path: Path) -> tuple[bytes, dict]:
    _preopen_path_guard(path)
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError("JSON source redirects")
    with path.open("rb") as handle:
        raw = handle.read(MAX_RECEIPT_BYTES + 1)
    if len(raw) > MAX_RECEIPT_BYTES:
        raise ValueError("receipt is too large")
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("receipt is invalid") from exc
    if not isinstance(value, dict):
        raise ValueError("receipt is invalid")
    return raw, value


def _public_fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=300) as response:
        if getattr(response, "status", 200) != 200:
            raise RuntimeError(f"public Binance Vision status {response.status}")
        return response.read()


async def _download(staging: Path, symbol: str, day: str) -> dict:
    url = f"{DATA_VISION_URL}/data/futures/um/daily/aggTrades/{symbol}/{symbol}-aggTrades-{day}.zip"
    blob = _public_fetch(url)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        with archive.open(f"{symbol}-aggTrades-{day}.csv") as csv_file:
            frame = pd.read_csv(csv_file)
    frame = frame.rename(columns={"transact_time": "timestamp"})
    target = staging / symbol.lower() / "aggTrades"
    target.mkdir(parents=True)
    frame.to_parquet(target / f"{day}.parquet", index=False)
    return {"days_downloaded": 1}


def _cleanup_owned(staging: Path, marker: Path, owner: str, symbol: str) -> None:
    if not marker.is_file() or marker.read_text(encoding="utf-8") != owner:
        return
    downloaded = staging / symbol.lower()
    if downloaded.is_dir() and not downloaded.is_symlink():
        shutil.rmtree(downloaded)
    for child in (staging / "aggtrades.parquet", staging / "acquisition-receipt.json", marker):
        if child.is_file() or child.is_symlink():
            child.unlink()
    try:
        staging.rmdir()
    except OSError:
        pass


def execute_acquisition(symbol: str, start_ms: int, end_ms: int, staging_path: str) -> dict:
    canonical = acquire_plan(symbol, start_ms, end_ms, staging_path)
    STAGING_ROOT.mkdir(parents=True, exist_ok=True)
    canonical = acquire_plan(symbol, start_ms, end_ms, staging_path)
    staging = Path(canonical["staging"])
    owner = uuid.uuid4().hex
    marker = staging / ".acquisition-owner"
    created = False
    try:
        staging.mkdir()
        created = True
        marker.write_text(owner, encoding="utf-8")
        result = asyncio.run(_download(staging, canonical["symbol"], _day(canonical["start_ms"])))
        source = staging / canonical["symbol"].lower() / "aggTrades" / f"{_day(canonical['start_ms'])}.parquet"
        if result.get("days_downloaded") != 1 or not source.is_file():
            raise RuntimeError("aggTrade download did not produce the requested UTC day")
        frame = pd.read_parquet(source)
        if not set(REQUIRED_COLUMNS).issubset(frame.columns):
            raise ValueError("downloaded aggTrade schema is incomplete")
        frame = frame[(frame.timestamp >= canonical["start_ms"]) & (frame.timestamp < canonical["end_ms"])].copy()
        if frame.empty:
            raise ValueError("downloaded aggTrade data has no rows in the requested interval")
        observed_start_ms, observed_end_ms = int(frame.timestamp.min()), int(frame.timestamp.max())
        output = staging / "aggtrades.parquet"
        frame.to_parquet(output, index=False)
        shutil.rmtree(staging / canonical["symbol"].lower())
        receipt = {**canonical, "aggtrade_file": output.name, "aggtrade_sha256": _sha256(output), "aggtrade_size": output.stat().st_size, "aggtrade_count": len(frame), "observed_start_ms": observed_start_ms, "observed_end_ms": observed_end_ms, "coverage_claim": "nonempty_auxiliary_rows_only_not_continuous_or_sequence_certified"}
        _atomic_bytes(staging / "acquisition-receipt.json", json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        marker.unlink()
        return receipt
    except Exception:
        if created:
            _cleanup_owned(staging, marker, owner, canonical["symbol"])
        raise


def _capture_authority(project_id: str) -> tuple[Path, str]:
    try:
        raw, authority = _bounded_json(CAPTURE_AUTHORITY)
    except (OSError, ValueError) as exc:
        raise ValueError("capture authority is invalid") from exc
    keys = {"version", "project_id", "issuer", "revision", "root"}; root_keys = {"id", "path", "project_id", "kind"}
    if set(authority) != keys or authority.get("version") != 1 or authority.get("project_id") != project_id or authority.get("issuer") != "ramTraderBook" or authority.get("revision") != 1 or not isinstance(authority.get("root"), dict) or set(authority["root"]) != root_keys:
        raise ValueError("capture authority is invalid")
    root = authority["root"]
    if root != {"id": "btcusdt-depth-l2-raw", "path": root.get("path"), "project_id": project_id, "kind": "captured_recorder"}:
        raise ValueError("capture root is untrusted")
    candidate = Path(root["path"])
    try:
        _preopen_path_guard(candidate)
    except ValueError as exc:
        raise ValueError("capture root redirects") from exc
    if candidate.is_symlink() or getattr(candidate, "is_junction", lambda: False)(): raise ValueError("capture root redirects")
    path = candidate.resolve(strict=True)
    return path, hashlib.sha256(raw).hexdigest()


def _writer_lock(root: Path, start_ms: int) -> str:
    lock = root / ".writer_lock"
    _preopen_path_guard(lock)
    if not lock.is_file() or lock.is_symlink():
        raise ValueError("writer lock is missing or redirects")
    raw, payload = _bounded_json(lock)
    if set(payload) != {"pid", "started_at", "nonce"} or not isinstance(payload["pid"], int) or isinstance(payload["pid"], bool) or payload["pid"] <= 0 or not isinstance(payload["nonce"], str) or len(payload["nonce"]) != 32:
        raise ValueError("writer lock is malformed")
    try:
        started = datetime.datetime.fromisoformat(payload["started_at"])
    except (TypeError, ValueError) as exc:
        raise ValueError("writer lock is malformed") from exc
    if started.tzinfo is None:
        raise ValueError("writer lock is malformed")
    if _day(start_ms) in {started.astimezone(datetime.timezone.utc).date().isoformat(), _day(int(time.time() * 1000))}:
        raise ValueError("writer lock excludes its active UTC day")
    return hashlib.sha256(raw).hexdigest()


def _capture_files(root: Path, kind: str, start_ms: int, end_ms: int) -> list[tuple[Path, int, int]]:
    _preopen_path_guard(root)
    selected = []
    dated = root / kind / _day(start_ms)
    _preopen_path_guard(dated)
    folder = dated if dated.is_dir() else root / kind
    _preopen_path_guard(folder)
    if not folder.is_dir() or folder.is_symlink() or getattr(folder, "is_junction", lambda: False)():
        raise ValueError("capture day directory is invalid")
    for path in folder.glob("*.closed.parquet"):
        _preopen_path_guard(path)
        if path.is_symlink() or any(getattr(parent, "is_junction", lambda: False)() for parent in (path.parent, *path.parents)) or not path.resolve().is_relative_to(root): raise ValueError("capture path redirects")
        integers = ("timestamp", "last_u") if kind == "checkpoint" else ("timestamp", "U", "u", "pu")
        columns = integers + ("bid_prices", "bid_qtys", "ask_prices", "ask_qtys")
        parquet = pq.ParquetFile(path)
        if set(parquet.schema_arrow.names) != set(columns) or parquet.metadata.num_rows < 1: raise ValueError("recorder metadata/schema is invalid")
        low = high = None
        for batch in parquet.iter_batches(batch_size=1024, columns=list(columns)):
            if any(not pa.types.is_integer(batch.column(name).type) or batch.column(name).null_count for name in integers): raise ValueError("recorder metadata/schema is invalid")
            for name in columns[len(integers):]:
                vector = batch.column(name)
                values = pc.list_flatten(vector)
                if (not (pa.types.is_list(vector.type) or pa.types.is_large_list(vector.type)) or vector.null_count or values.null_count or not (pa.types.is_integer(values.type) or pa.types.is_floating(values.type))): raise ValueError("recorder metadata/schema is invalid")
            bounds = pc.min_max(batch.column("timestamp")).as_py()
            batch_low, batch_high = int(bounds["min"]), int(bounds["max"])
            low = batch_low if low is None else min(low, batch_low); high = batch_high if high is None else max(high, batch_high)
        if not path.name.startswith(f"{low}-{high}."): raise ValueError("recorder filename metadata is invalid")
        if low < end_ms and high >= start_ms: selected.append((path, low, high))
    if not selected: raise ValueError("capture has no overlapping closed shards")
    return sorted(selected)


def _checkpoint_viable(files: list[tuple[Path, int, int]]) -> bool:
    rows = 0
    for path, _, _ in files:
        _preopen_path_guard(path)
        for batch in pq.ParquetFile(path).iter_batches(batch_size=1024, columns=["timestamp"]):
            rows += batch.num_rows
            if rows >= 42:
                return True
    return False


def _validate_acquisition(path: Path, project_start: int, project_end: int) -> tuple[bytes, dict, Path]:
    try:
        raw, receipt = _bounded_json(path)
    except (OSError, ValueError) as exc:
        raise ValueError("acquisition receipt is invalid") from exc
    required = {"version", "kind", "symbol", "start_ms", "end_ms", "duration_ms", "staging", "endpoint", "expected_network_calls", "expected_files", "expected_bytes", "classification", "plan_sha256", "aggtrade_file", "aggtrade_sha256", "aggtrade_size", "aggtrade_count", "observed_start_ms", "observed_end_ms", "coverage_claim"}
    if not required.issubset(receipt) or any(key not in required | {"migration_reissuance", "predecessor_receipt_sha256"} for key in receipt): raise ValueError("acquisition receipt is invalid")
    migration, predecessor = receipt.get("migration_reissuance"), receipt.get("predecessor_receipt_sha256")
    if (migration is None) != (predecessor is None) or migration is not None and (not isinstance(migration, dict) or migration != {"kind": "stable_canonical_location_reissue", "data_altered": False, "parquet_copy": "byte_identical", "predecessor_receipt_sha256": predecessor} or not isinstance(predecessor, str) or len(predecessor) != 64 or any(char not in "0123456789abcdef" for char in predecessor)):
        raise ValueError("acquisition receipt is invalid")
    plan = {key: receipt[key] for key in ("version", "kind", "symbol", "start_ms", "end_ms", "duration_ms", "staging", "endpoint", "expected_network_calls", "expected_files", "expected_bytes", "classification")}
    expected = {**plan, "version": 1, "kind": "auxiliary_aggtrade_acquisition", "symbol": "BTCUSDT", "start_ms": project_start, "end_ms": project_end, "duration_ms": project_end - project_start, "endpoint": f"{DATA_VISION_URL}/data/futures/um/daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-{_day(project_start)}.zip", "expected_network_calls": 1, "expected_files": 2, "expected_bytes": None, "classification": "auxiliary_acquisition_only"}
    if receipt["plan_sha256"] != _plan_hash(plan) or plan != expected or receipt["coverage_claim"] != "nonempty_auxiliary_rows_only_not_continuous_or_sequence_certified": raise ValueError("acquisition receipt is invalid")
    staging = Path(receipt["staging"])
    _preopen_path_guard(staging)
    if not staging.is_absolute() or staging.resolve(strict=False) != path.parent.resolve() or not staging.resolve(strict=False).is_relative_to(STAGING_ROOT): raise ValueError("acquisition receipt is invalid")
    if not isinstance(receipt["aggtrade_file"], str) or Path(receipt["aggtrade_file"]).is_absolute() or Path(receipt["aggtrade_file"]).name != receipt["aggtrade_file"]: raise ValueError("acquisition receipt is invalid")
    agg = path.parent / receipt["aggtrade_file"]
    _preopen_path_guard(agg)
    if agg.is_symlink() or getattr(agg, "is_junction", lambda: False)() or not agg.is_file() or not isinstance(receipt["aggtrade_size"], int) or receipt["aggtrade_size"] != agg.stat().st_size or not isinstance(receipt["aggtrade_count"], int) or receipt["aggtrade_count"] < 1 or not isinstance(receipt["aggtrade_sha256"], str) or len(receipt["aggtrade_sha256"]) != 64 or _sha256(agg) != receipt["aggtrade_sha256"]: raise ValueError("acquisition receipt is invalid")
    parquet = pq.ParquetFile(agg)
    types = {field.name: str(field.type) for field in parquet.schema_arrow}
    expected_types = {"timestamp": "int64", "price": "double", "quantity": "double", "is_buyer_maker": "bool"}
    if any(types.get(name) != kind for name, kind in expected_types.items()) or parquet.metadata.num_rows != receipt["aggtrade_count"]: raise ValueError("acquisition receipt is invalid")
    low = high = None
    for batch in parquet.iter_batches(batch_size=1024, columns=list(REQUIRED_COLUMNS)):
        for index in range(batch.num_rows):
            timestamp = batch.column(0)[index].as_py()
            if not isinstance(timestamp, int) or isinstance(timestamp, bool) or not project_start <= timestamp < project_end: raise ValueError("acquisition receipt is invalid")
            low = timestamp if low is None else min(low, timestamp); high = timestamp if high is None else max(high, timestamp)
    if low != receipt["observed_start_ms"] or high != receipt["observed_end_ms"] or not (project_start <= low <= high < project_end): raise ValueError("acquisition receipt is invalid")
    return raw, receipt, agg


def _validate_destination(target: Path, receipt: dict, records: list[dict], acquisition: dict) -> dict:
    _preopen_path_guard(target)
    expected_files = {item["path"] for item in records} | {"aggtrades.parquet", "capture-receipt.json"}
    expected_dirs = {str(parent) for name in expected_files for parent in Path(name).parents if parent != Path(".")}
    files, directories = set(), set()
    for entry in target.rglob("*"):
        relative = str(entry.relative_to(target))
        if entry.is_symlink() or getattr(entry, "is_junction", lambda: False)(): raise FileExistsError("snapshot destination differs")
        if entry.is_file(): files.add(relative)
        elif entry.is_dir(): directories.add(relative)
        else: raise FileExistsError("snapshot destination differs")
    if files != expected_files or directories != expected_dirs: raise FileExistsError("snapshot destination differs")
    receipt_path = target / "capture-receipt.json"
    try: raw, existing = _bounded_json(receipt_path)
    except (OSError, ValueError) as exc: raise FileExistsError("snapshot destination differs") from exc
    if existing != receipt or raw != json.dumps(existing, sort_keys=True, separators=(",", ":")).encode() or receipt_path.stat().st_mode & stat.S_IWRITE: raise FileExistsError("snapshot destination differs")
    for item in records:
        candidate = target / item["path"]
        _preopen_path_guard(candidate)
        if not candidate.is_file() or candidate.stat().st_mode & stat.S_IWRITE or candidate.stat().st_size != item["size"] or _sha256(candidate) != item["sha256"]: raise FileExistsError("snapshot destination differs")
    agg = target / "aggtrades.parquet"
    _preopen_path_guard(agg)
    if not agg.is_file() or agg.stat().st_mode & stat.S_IWRITE or agg.stat().st_size != acquisition["aggtrade_size"] or _sha256(agg) != acquisition["aggtrade_sha256"]: raise FileExistsError("snapshot destination differs")
    return existing

def snapshot(project_id: str, start_ms: int, end_ms: int, acquisition_path: str, output: str) -> dict:
    root, authority_hash = _capture_authority(project_id)
    lock_hash = _writer_lock(root, start_ms)
    if not (isinstance(start_ms, int) and isinstance(end_ms, int) and start_ms < end_ms and _day(start_ms) == _day(end_ms - 1)): raise ValueError("snapshot interval is invalid")
    acquisition_raw, acquisition, agg = _validate_acquisition(Path(acquisition_path), start_ms, end_ms)
    groups = {kind: _capture_files(root, kind, start_ms, end_ms) for kind in ("checkpoint", "diff")}
    if _writer_lock(root, start_ms) != lock_hash: raise RuntimeError("writer lock changed during snapshot admission")
    if not _checkpoint_viable(groups["checkpoint"]): raise ValueError("capture lacks 42-bar viability")
    records = [{"kind": kind, "path": str(path.relative_to(root)), "sha256": _sha256(path), "size": path.stat().st_size, "start_ms": low, "end_ms": high} for kind, files in groups.items() for path, low, high in files]
    receipt = {"version": 1, "project_id": project_id, "authority_sha256": authority_hash, "acquisition_receipt_sha256": hashlib.sha256(acquisition_raw).hexdigest(), "interval": [start_ms, end_ms], "files": records, "aggtrade_sha256": acquisition["aggtrade_sha256"], "evidence": "captured_market_input_snapshot_not_fifo_or_promotion"}
    receipt["binding_sha256"] = hashlib.sha256(json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    requested = Path(output)
    try:
        _preopen_path_guard(requested)
    except ValueError as exc:
        raise FileExistsError("snapshot destination differs") from exc
    if any(parent.exists() and (parent.is_symlink() or getattr(parent, "is_junction", lambda: False)()) for parent in (requested, *requested.parents)): raise FileExistsError("snapshot destination differs")
    target = requested.resolve()
    if target.exists(): return _validate_destination(target, receipt, records, acquisition)
    temp = target.with_name(target.name + ".tmp")
    _preopen_path_guard(temp)
    if temp.exists(): raise FileExistsError("snapshot temp collision")
    temp.mkdir(parents=True)
    try:
        for item in records:
            source, destination = root / item["path"], temp / item["path"]; _preopen_path_guard(source); _preopen_path_guard(destination); destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            if item["sha256"] != _sha256(source) or item["sha256"] != _sha256(destination): raise RuntimeError("capture source changed")
        copied_agg = temp / "aggtrades.parquet"; _preopen_path_guard(agg); _preopen_path_guard(copied_agg); shutil.copyfile(agg, copied_agg)
        if _sha256(copied_agg) != acquisition["aggtrade_sha256"]: raise RuntimeError("aggTrade copy differs")
        if _writer_lock(root, start_ms) != lock_hash: raise RuntimeError("writer lock changed during snapshot copy")
        _atomic_bytes(temp / "capture-receipt.json", json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode())
        os.replace(temp, target)
        for file in target.rglob("*"):
            if file.is_file(): file.chmod(stat.S_IREAD)
        return receipt
    except Exception:
        if temp.exists():
            _preopen_path_guard(temp)
            shutil.rmtree(temp)
        raise


def _canonical_json_bytes(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _readonly_regular(path: Path, label: str) -> Path:
    _preopen_path_guard(path)
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)() or not path.is_file() or path.stat().st_mode & stat.S_IWRITE:
        raise ValueError(f"{label} must be an immutable regular file")
    return path.resolve(strict=True)


def _loaded_strategy_identity(path: Path) -> dict:
    from backend_nautilus.signals.strategy_loader import load_loaded_strategy
    loaded = load_loaded_strategy(str(path))
    return {"file_stem": loaded.file_stem, "yaml_name": loaded.yaml_name,
            "strategy_names": list(loaded.strategies),
            "macro_entry_gate_enabled": loaded.macro_entry_gate_enabled}


def _operator_relative(path: Path, authority: dict, label: str) -> tuple[str, str]:
    for root, root_id in authority["root_ids"].items():
        try:
            return root_id, path.relative_to(root).as_posix()
        except ValueError:
            continue
    raise ValueError(f"{label} is outside operator-approved immutable roots")


def emit_replay_bundle(snapshot_path: str | Path, strategy_path: str | Path, execution_path: str | Path, project_id: str, *, input_authority_path: str | Path | None = None, output: str | Path | None = None, evidence_class: str | None = None) -> dict:
    """Project a v3 bundle from one immutable operator prerequisite and snapshot."""
    if evidence_class is not None:
        raise ValueError("classification is derived from the capture authority")
    if input_authority_path is None:
        raise ValueError("operator input authority is required")
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_operator_input_authority
    try:
        input_authority = validate_operator_input_authority(input_authority_path, project_id=project_id, capture_authority_sha256=_capture_authority(project_id)[1])
    except ManifestError as exc:
        raise ValueError("operator input authority is invalid") from exc
    snapshot = Path(snapshot_path)
    _preopen_path_guard(snapshot)
    if snapshot.is_symlink() or not snapshot.is_dir():
        raise ValueError("snapshot is invalid")
    raw_receipt, receipt = _bounded_json(snapshot / "capture-receipt.json")
    required = {"version", "project_id", "authority_sha256", "acquisition_receipt_sha256", "interval", "files", "aggtrade_sha256", "evidence", "binding_sha256"}
    body = {key: receipt.get(key) for key in required - {"binding_sha256"}}
    if (set(receipt) != required or receipt.get("version") != 1 or receipt.get("project_id") != project_id
            or receipt.get("evidence") != "captured_market_input_snapshot_not_fifo_or_promotion"
            or receipt.get("binding_sha256") != hashlib.sha256(_canonical_json_bytes(body)).hexdigest()
            or receipt["authority_sha256"] != _capture_authority(project_id)[1]):
        raise ValueError("snapshot receipt is invalid")
    strategy, execution = _readonly_regular(Path(strategy_path), "strategy input"), _readonly_regular(Path(execution_path), "execution input")
    if input_authority["strategy_path"] != strategy or input_authority["execution_path"] != execution:
        raise ValueError("operator input authority paths differ")
    _, execution_identity = _bounded_json(execution)
    if execution_identity != input_authority["execution_identity"]:
        raise ValueError("execution identity is invalid")
    def source(item: dict) -> dict:
        if not isinstance(item, dict) or set(item) != {"kind", "path", "sha256", "size", "start_ms", "end_ms"}:
            raise ValueError("snapshot receipt is invalid")
        kind = item["kind"]
        if kind not in {"checkpoint", "diff"}:
            raise ValueError("snapshot receipt is invalid")
        candidate = _readonly_regular(snapshot / item["path"], "snapshot input")
        root_id, relative = _operator_relative(candidate, input_authority, "snapshot input")
        if candidate.stat().st_size != item["size"] or _sha256(candidate) != item["sha256"]:
            raise ValueError("snapshot input differs")
        schema, producer = (("depth_l2_raw/checkpoint-v1", "DepthL2RawRecorder") if kind == "checkpoint" else ("depth_l2_raw/diff-v1", "DepthL2RawRecorder"))
        return {"id": f"{kind}:{relative}", "root_id": root_id, "path": relative, "size": item["size"], "sha256": item["sha256"], "kind": kind, "schema": schema, "source_type": producer, "start_ms": item["start_ms"], "end_ms": item["end_ms"]}
    checkpoints, diffs = [], []
    for item in receipt["files"]:
        (checkpoints if item.get("kind") == "checkpoint" else diffs).append(source(item))
    agg = _readonly_regular(snapshot / "aggtrades.parquet", "snapshot input")
    agg_root, agg_relative = _operator_relative(agg, input_authority, "snapshot input")
    if _sha256(agg) != receipt["aggtrade_sha256"]:
        raise ValueError("snapshot input differs")
    agg_start, agg_end = _parquet_bounds(agg)
    aggs = [{"id": f"agg_trade:{agg_relative}", "root_id": agg_root, "path": agg_relative, "size": agg.stat().st_size, "sha256": _sha256(agg), "kind": "agg_trade", "schema": "agg_trade/v1", "source_type": "DataDownloader.download_agg_trades", "start_ms": agg_start, "end_ms": agg_end}]
    strategy_root, strategy_relative = _operator_relative(strategy, input_authority, "strategy input")
    strategy_binding = {"id": f"strategy:{strategy_relative}", "root_id": strategy_root, "path": strategy_relative, "size": strategy.stat().st_size, "sha256": _sha256(strategy), "kind": "strategy_yaml", "schema": "yaml/v1", "source_type": "load_loaded_strategy", "start_ms": receipt["interval"][0], "end_ms": receipt["interval"][1], "loaded_identity": _loaded_strategy_identity(strategy)}
    segments = []
    for index, diff in enumerate(diffs):
        start, end = max(diff["start_ms"], aggs[0]["start_ms"]), min(diff["end_ms"], aggs[0]["end_ms"])
        starts = [item for item in checkpoints if item["start_ms"] <= start]
        if not starts or start > end:
            raise ValueError("snapshot sources cannot form a complete replay segment")
        segments.append({"segment_id": f"segment-{index:04d}", "start_ms": start, "end_ms": end, "checkpoint_shard_ids": [item["id"] for item in starts], "diff_shard_ids": [diff["id"]], "agg_trade_shard_ids": [aggs[0]["id"]]})
    if not checkpoints or not diffs or not segments:
        raise ValueError("snapshot sources cannot form a complete replay bundle")
    payload = {"version": 3, "authority_hash": input_authority["sha256"], "checkpoint_shards": checkpoints, "diff_shards": diffs, "agg_trade_shards": aggs, "strategy": strategy_binding, "execution": execution_identity, "derivation": input_authority["derivation"], "segments": segments, "scope": input_authority["scope"], "evidence_class": "captured_market" if receipt["evidence"] == "captured_market_input_snapshot_not_fifo_or_promotion" else "fixture", "self_approved": False, "predecessor_capture_authority_sha256": receipt["authority_sha256"], "capture_receipt_sha256": hashlib.sha256(raw_receipt).hexdigest(), "acquisition_receipt_sha256": receipt["acquisition_receipt_sha256"], "snapshot_binding_sha256": receipt["binding_sha256"]}
    payload["binding_hash"] = hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()
    target = Path(output) if output else snapshot.with_name(snapshot.name + "-replay-bundle")
    _preopen_path_guard(target)
    encoded = _canonical_json_bytes(payload)
    if target.exists():
        existing = target / "replay-bundle.json"
        if not existing.is_file() or existing.read_bytes() != encoded:
            raise FileExistsError("bundle destination differs")
        return payload
    temp = target.with_name(target.name + ".tmp")
    if temp.exists(): raise FileExistsError("bundle temp collision")
    try:
        temp.mkdir(parents=True); _atomic_bytes(temp / "replay-bundle.json", encoded); os.replace(temp, target); (target / "replay-bundle.json").chmod(stat.S_IREAD)
    except Exception:
        if temp.exists(): shutil.rmtree(temp)
        raise
    return payload

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    acquire = sub.add_parser("acquire")
    acquire.add_argument("--symbol", required=True)
    acquire.add_argument("--start-ms", type=int, required=True)
    acquire.add_argument("--end-ms", type=int, required=True)
    acquire.add_argument("--staging", required=True)
    mode = acquire.add_mutually_exclusive_group(required=True)
    mode.add_argument("--estimate", action="store_true")
    mode.add_argument("--execute-download", action="store_true")
    snap = sub.add_parser("snapshot"); snap.add_argument("--project-id", required=True); snap.add_argument("--start-ms", type=int, required=True); snap.add_argument("--end-ms", type=int, required=True); snap.add_argument("--acquisition", required=True); snap.add_argument("--output", required=True)
    emit = sub.add_parser("emit"); emit.add_argument("--snapshot", required=True); emit.add_argument("--strategy", required=True); emit.add_argument("--execution", required=True); emit.add_argument("--project-id", required=True); emit.add_argument("--input-authority", required=True); emit.add_argument("--output")
    args = parser.parse_args(argv)
    result = emit_replay_bundle(args.snapshot, args.strategy, args.execution, args.project_id, input_authority_path=args.input_authority, output=args.output) if args.command == "emit" else (snapshot(args.project_id, args.start_ms, args.end_ms, args.acquisition, args.output) if args.command == "snapshot" else (acquire_plan(args.symbol, args.start_ms, args.end_ms, args.staging) if args.estimate else execute_acquisition(args.symbol, args.start_ms, args.end_ms, args.staging)))
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
