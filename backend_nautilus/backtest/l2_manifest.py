"""Fail-closed authority and source validation for raw-L2 replay."""
from __future__ import annotations

import hashlib
import heapq
import json
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Iterator, Mapping

_COLUMNS = {
    "checkpoint": ("timestamp", "last_u", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys"),
    "diff": ("timestamp", "U", "u", "pu", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys"),
}

class ManifestError(ValueError):
    pass

@dataclass(frozen=True)
class BoundFile:
    path: Path
    kind: str

@dataclass(frozen=True)
class L2Manifest:
    version: int
    schema: str
    source_type: str
    binding_hash: str
    authority_hash: str
    manifest_hash: str
    files: tuple[BoundFile, ...]
    warmup_ms: int
    safety_margin_ms: int

def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()

def _load(path: str | Path) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"unreadable JSON: {path}") from exc
    if not isinstance(value, dict):
        raise ManifestError("JSON document must be an object")
    return value


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _no_redirect(path: Path) -> None:
    for candidate in (path, *path.parents):
        try:
            mode = candidate.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode) or getattr(candidate.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400:
            raise ManifestError("operator input redirects")


def validate_production_strategy_source(path: str | Path) -> Path:
    """Admit only a canonical repository production YAML, never test evidence."""
    candidate = Path(path)
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise ManifestError("production strategy source is unavailable") from exc
    repository_root = Path(__file__).parents[2]
    production_root = repository_root / "backend" / "signals" / "strategies"
    if (candidate.is_symlink() or resolved.parent != production_root
            or resolved.suffix not in {".yaml", ".yml"}
            or {"tests", "fixtures"} & set(resolved.parts)):
        raise ManifestError("production strategy source must be a non-fixture strategy YAML")
    return resolved


def validate_operator_input_authority(path: str | Path, *, project_id: str, capture_authority_sha256: str | None) -> dict:
    """Consume, never create, the canonical operator prerequisite for replay input."""
    document_path = Path(path)
    _no_redirect(document_path)
    try:
        raw = document_path.read_bytes()
        document = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError("operator input authority is unreadable") from exc
    keys = {"version", "project_id", "roots", "strategy", "execution", "derivation", "predecessor_capture_authority", "snapshot_receipt", "prepared_by", "self_approved", "scope"}
    if (not isinstance(document, dict) or set(document) != keys or raw != _canonical(document)
            or document_path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
            or document["version"] != 1 or document["project_id"] != project_id
            or document["prepared_by"] != "operator_authorized_prerequisite" or document["self_approved"] is not False
            or capture_authority_sha256 is not None and (not isinstance(capture_authority_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", capture_authority_sha256))
            or document["scope"] != {"result_class": "EXPERIMENTAL", "backtest_only": True, "sensitivity_only": True, "promotion_allowed": False}
            or not isinstance(document["derivation"], dict) or not document["derivation"]):
        raise ManifestError("operator input authority is invalid")
    roots: dict[str, Path] = {}
    if not isinstance(document["roots"], list) or not document["roots"]:
        raise ManifestError("operator input authority is invalid")
    for root in document["roots"]:
        if not _exact(root, {"id", "path", "project_id", "kind"}) or not isinstance(root["id"], str) or root["id"] in roots or root["project_id"] != project_id or root["kind"] != "immutable_input":
            raise ManifestError("operator input root is invalid")
        candidate = Path(root["path"])
        _no_redirect(candidate)
        if not candidate.is_absolute() or not candidate.is_dir():
            raise ManifestError("operator input root is invalid")
        roots[root["id"]] = candidate.resolve(strict=True)
    def bind(item: object, label: str, extra: set[str]) -> Path:
        if not _exact(item, {"root_id", "path", "sha256", "size"} | extra):
            raise ManifestError(f"operator {label} binding is invalid")
        root, relative = roots.get(item["root_id"]), item["path"]
        if root is None or not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts or Path(relative).as_posix() != relative:
            raise ManifestError(f"operator {label} binding is invalid")
        candidate = root / relative; _no_redirect(candidate)
        try: resolved = candidate.resolve(strict=True); resolved.relative_to(root)
        except (OSError, ValueError) as exc: raise ManifestError(f"operator {label} binding is invalid") from exc
        if (not resolved.is_file() or resolved.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
                or not isinstance(item["size"], int) or item["size"] != resolved.stat().st_size
                or not isinstance(item["sha256"], str) or item["sha256"] != _sha(resolved)):
            raise ManifestError(f"operator {label} bytes changed")
        return resolved
    strategy = bind(document["strategy"], "strategy", set())
    execution = bind(document["execution"], "execution", {"identity"})
    predecessor = bind(document["predecessor_capture_authority"], "predecessor capture authority", set())
    receipt_path = bind(document["snapshot_receipt"], "snapshot receipt", set())
    def canonical_document(candidate: Path, label: str, *, canonical: bool = True) -> tuple[bytes, dict]:
        try: raw_value = candidate.read_bytes(); value = json.loads(raw_value)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc: raise ManifestError(f"{label} is invalid") from exc
        if not isinstance(value, dict) or canonical and raw_value != _canonical(value): raise ManifestError(f"{label} is invalid")
        return raw_value, value
    predecessor_raw, predecessor_document = canonical_document(predecessor, "predecessor capture authority", canonical=False)
    predecessor_root = predecessor_document.get("root")
    if (not _exact(predecessor_document, {"version", "project_id", "issuer", "revision", "root"}) or predecessor_document.get("version") != 1 or predecessor_document.get("project_id") != project_id or predecessor_document.get("issuer") != "ramTraderBook" or predecessor_document.get("revision") != 1 or not _exact(predecessor_root, {"id", "path", "project_id", "kind"}) or predecessor_root["project_id"] != project_id or predecessor_root["kind"] != "captured_recorder"): raise ManifestError("predecessor capture authority is invalid")
    receipt_raw, receipt = canonical_document(receipt_path, "snapshot receipt")
    receipt_keys = {"version", "project_id", "authority_sha256", "acquisition_receipt_sha256", "interval", "files", "aggtrade_sha256", "evidence", "binding_sha256"}
    receipt_body = {key: receipt.get(key) for key in receipt_keys - {"binding_sha256"}}
    if (set(receipt) != receipt_keys or receipt.get("version") != 1 or receipt.get("project_id") != project_id or receipt.get("authority_sha256") != hashlib.sha256(predecessor_raw).hexdigest() or receipt.get("evidence") != "captured_market_input_snapshot_not_fifo_or_promotion" or receipt.get("binding_sha256") != hashlib.sha256(_canonical(receipt_body)).hexdigest() or not isinstance(receipt.get("files"), list) or not isinstance(receipt.get("interval"), list) or len(receipt["interval"]) != 2): raise ManifestError("snapshot receipt is invalid")
    if strategy.suffix not in {".yaml", ".yml"} or execution.suffix != ".json" or not isinstance(document["execution"]["identity"], dict) or not document["execution"]["identity"] or set(roots) != {item["root_id"] for item in (document["strategy"], document["execution"], document["predecessor_capture_authority"], document["snapshot_receipt"])}:
        raise ManifestError("operator input authority is invalid")
    canonical_roots = {root_id: root.resolve(strict=True) for root_id, root in roots.items()}
    return {"sha256": hashlib.sha256(raw).hexdigest(), "strategy_path": strategy, "execution_path": execution, "execution_identity": document["execution"]["identity"], "derivation": document["derivation"], "scope": document["scope"], "capture_authority_sha256": hashlib.sha256(predecessor_raw).hexdigest(), "capture_receipt_sha256": hashlib.sha256(receipt_raw).hexdigest(), "snapshot_receipt": receipt, "roots": canonical_roots, "root_ids": {root: root_id for root_id, root in canonical_roots.items()}}


def _parquet_rows(path: Path, kind: str, batch_size: int = 65_536) -> Iterator[dict]:
    import pyarrow as pa
    import pyarrow.parquet as pq
    try:
        parquet = pq.ParquetFile(path)
    except Exception as exc:
        raise ManifestError("source is not readable Parquet") from exc
    columns = _COLUMNS[kind]
    if not set(columns).issubset(parquet.schema_arrow.names):
        raise ManifestError("source does not match the required raw-L2 schema")
    schema = parquet.schema_arrow
    scalar = ("timestamp", "last_u") if kind == "checkpoint" else ("timestamp", "U", "u", "pu")
    lists = tuple(column for column in columns if column not in scalar)
    if (any(not pa.types.is_integer(schema.field(column).type) for column in scalar)
            or any(not pa.types.is_list(schema.field(column).type) or not pa.types.is_floating(schema.field(column).type.value_type) for column in lists)):
        raise ManifestError("source does not match raw-L2 column types")
    for batch in parquet.iter_batches(columns=columns, batch_size=batch_size):
        arrays = [batch.column(index) for index in range(len(columns))]
        for index in range(batch.num_rows):
            yield {name: array[index].as_py() for name, array in zip(columns, arrays)}


def validate_manifest(manifest_path: str | Path, authority_path: str | Path, *, project_id: str) -> L2Manifest:
    """Bind explicit raw files to operator-owned roots without discovery or copies."""
    authority, manifest = _load(authority_path), _load(manifest_path)
    authority_hash = hashlib.sha256(_canonical(authority)).hexdigest()
    if authority.get("version") != 1 or manifest.get("version") != 1:
        raise ManifestError("unsupported authority or manifest version")
    if manifest.get("schema") != "depth_l2_raw/v1" or manifest.get("source_type") != "raw_l2":
        raise ManifestError("only raw depth_l2_raw/v1 input is accepted")
    if manifest.get("authority_hash") != authority_hash:
        raise ManifestError("manifest is not bound to the supplied authority")
    fields = ("authority_hash", "files", "schema", "source_type", "version")
    binding = hashlib.sha256(_canonical({key: manifest.get(key) for key in fields})).hexdigest()
    if manifest.get("binding_hash") != binding:
        raise ManifestError("manifest binding hash mismatch")
    roots: dict[str, Path] = {}
    for root in authority.get("roots", []):
        if (not all(root.get(key) for key in ("id", "path", "project_id", "kind")) or root["id"] in roots
                or root["project_id"] != project_id or root["kind"] not in {"active", "archive"}):
            raise ManifestError("authority root is incomplete or duplicated")
        try:
            roots[root["id"]] = Path(root["path"]).resolve(strict=True)
        except OSError as exc:
            raise ManifestError("approved root is unavailable") from exc
    if not roots or not isinstance(manifest.get("files"), list) or not manifest["files"]:
        raise ManifestError("manifest must explicitly name at least one source file")
    for key, maximum in (("warmup_ms", 604_800_000), ("safety_margin_ms", 3_600_000)):
        value = manifest.get(key)
        if not isinstance(value, int) or not 0 <= value <= maximum:
            raise ManifestError(f"{key} is outside its bounded range")
    files: list[BoundFile] = []
    for item in manifest["files"]:
        root = roots.get(item.get("root_id"))
        relative, kind = item.get("path"), item.get("kind")
        if root is None or kind not in {"checkpoint", "diff"} or not isinstance(relative, str):
            raise ManifestError("source lacks an approved root, path, or kind")
        candidate = root / relative
        try:
            path = candidate.resolve(strict=True)
            path.relative_to(root)
        except (OSError, ValueError) as exc:
            raise ManifestError("source escapes its approved root") from exc
        if candidate.is_symlink() or path.suffix != ".parquet" or not path.is_file():
            raise ManifestError("source must be a regular parquet file")
        mode = path.stat().st_mode
        if mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
            raise ManifestError("source must be read-only")
        if item.get("size") != path.stat().st_size or item.get("sha256") != _sha(path):
            raise ManifestError("source bytes changed since manifest creation")
        try:
            with path.open("rb") as handle: handle.read(1)
        except OSError as exc:
            raise ManifestError("source is unreadable") from exc
        bounds = ("start_ms", "end_ms", "first_u", "last_u")
        if not all(isinstance(item.get(key), int) for key in bounds) or item["start_ms"] > item["end_ms"] or item["first_u"] > item["last_u"]:
            raise ManifestError("source requires valid time and sequence bounds")
        count = 0
        for row in _parquet_rows(path, kind):
            first = int(row["last_u"] if kind == "checkpoint" else row["U"])
            last = int(row["last_u"] if kind == "checkpoint" else row["u"])
            if not (item["start_ms"] <= int(row["timestamp"]) <= item["end_ms"] and item["first_u"] <= first <= last <= item["last_u"]):
                raise ManifestError("source event exceeds declared bounds")
            if kind == "diff" and not item["first_u"] - 1 <= int(row["pu"]) <= item["last_u"]:
                raise ManifestError("source previous sequence exceeds declared bounds")
            count += 1
        if not count:
            raise ManifestError("source contains no raw-L2 events")
        files.append(BoundFile(path, kind))
    return L2Manifest(manifest["version"], manifest["schema"], manifest["source_type"], manifest["binding_hash"], authority_hash, hashlib.sha256(_canonical(manifest)).hexdigest(), tuple(files), manifest["warmup_ms"], manifest["safety_margin_ms"])


def iter_manifest_rows(manifest: L2Manifest, batch_size: int = 65_536) -> Iterator[dict]:
    """Yield declared Parquet rows only; memory is one source batch plus one row."""
    for source_order, source in enumerate(manifest.files):
        for row in _parquet_rows(source.path, source.kind, batch_size):
            row["kind"], row["source_order"] = source.kind, source_order
            yield row

@dataclass(frozen=True)
class BundleFile:
    file_id: str
    path: Path
    kind: str
    start_ms: int
    end_ms: int

@dataclass(frozen=True)
class BundleSegment:
    segment_id: str
    start_ms: int
    end_ms: int
    checkpoint_shard_ids: tuple[str, ...]
    diff_shard_ids: tuple[str, ...]
    agg_trade_shard_ids: tuple[str, ...]

@dataclass(frozen=True)
class ReplayBundle:
    manifest_hash: str
    binding_hash: str
    authority_hash: str
    predecessor_capture_authority_sha256: str
    capture_receipt_sha256: str
    acquisition_receipt_sha256: str
    snapshot_binding_sha256: str
    checkpoint_shards: tuple[BundleFile, ...]
    diff_shards: tuple[BundleFile, ...]
    agg_trade_shards: tuple[BundleFile, ...]
    strategy: BundleFile
    loaded_strategy: object
    execution: Mapping[str, object]
    bar_types: tuple[str, ...]
    converter_identity: str
    segments: tuple[BundleSegment, ...]


@dataclass(frozen=True)
class ValidatedL2Context:
    """The immutable bundle authority carried to the productive composition seam."""
    bundle: ReplayBundle
    loaded_strategy: object
    execution_identity: Mapping[str, object]
    _provenance: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if (self._provenance is not _VALIDATED_CONTEXT_PROVENANCE
                or self.loaded_strategy is not self.bundle.loaded_strategy
                or self.execution_identity is not self.bundle.execution):
            raise ManifestError("validated L2 context identity mismatch")

    def __getattr__(self, name: str):
        """Keep existing bundle consumers source-compatible during the migration."""
        return getattr(self.bundle, name)


_VALIDATED_CONTEXT_PROVENANCE = object()

_FILE_KEYS = {"id", "root_id", "path", "size", "sha256", "kind", "schema", "source_type", "start_ms", "end_ms"}
_BUNDLE_KEYS = {"version", "authority_hash", "checkpoint_shards", "diff_shards", "agg_trade_shards", "strategy", "execution", "derivation", "segments", "binding_hash"}
_EMITTER_BUNDLE_KEYS = _BUNDLE_KEYS | {"scope", "evidence_class", "self_approved", "predecessor_capture_authority_sha256", "capture_receipt_sha256", "acquisition_receipt_sha256", "snapshot_binding_sha256"}
_IDENTITIES = {"checkpoint": ("depth_l2_raw/checkpoint-v1", "DepthL2RawRecorder"), "diff": ("depth_l2_raw/diff-v1", "DepthL2RawRecorder"), "agg_trade": ("agg_trade/v1", "DataDownloader.download_agg_trades")}
_PARQUET_SCHEMAS = {"checkpoint": {"timestamp": "int64", "last_u": "int64", "bid_prices": "list<element: double>", "bid_qtys": "list<element: double>", "ask_prices": "list<element: double>", "ask_qtys": "list<element: double>"}, "diff": {"timestamp": "int64", "U": "int64", "u": "int64", "pu": "int64", "bid_prices": "list<element: double>", "bid_qtys": "list<element: double>", "ask_prices": "list<element: double>", "ask_qtys": "list<element: double>"}, "agg_trade": {"agg_trade_id": "int64", "price": "double", "quantity": "double", "first_trade_id": "int64", "last_trade_id": "int64", "timestamp": "int64", "is_buyer_maker": "bool"}}

def _exact(value: object, keys: set[str]) -> bool: return isinstance(value, dict) and set(value) == keys

def _number(value: object, minimum: float = 0, maximum: float = 1) -> bool: return isinstance(value, (int, float)) and not isinstance(value, bool) and minimum <= value <= maximum

def _roots(authority: dict, project_id: str) -> dict[str, Path]:
    roots = {}
    for item in authority.get("roots", []):
        if not _exact(item, {"id", "path", "project_id", "kind"}) or item["id"] in roots or item["project_id"] != project_id or item["kind"] not in {"active", "archive", "immutable_input"}: raise ManifestError("producer root is untrusted")
        try: roots[item["id"]] = Path(item["path"]).resolve(strict=True)
        except OSError as exc: raise ManifestError("producer root is unavailable") from exc
    if not roots: raise ManifestError("producer bundle requires approved roots")
    return roots

def _bound(item: object, roots: dict[str, Path], kind: str) -> BundleFile:
    if not _exact(item, _FILE_KEYS) or item.get("kind") != kind or (item.get("schema"), item.get("source_type")) != _IDENTITIES[kind]: raise ManifestError("producer shard identity is invalid")
    relative, root = item.get("path"), roots.get(item.get("root_id"))
    if root is None or not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts or Path(relative).as_posix() != relative: raise ManifestError("producer shard path is not canonical")
    try:
        candidate = root / relative; path = candidate.resolve(strict=True); path.relative_to(root)
    except (OSError, ValueError) as exc: raise ManifestError("producer shard escapes root") from exc
    if candidate.is_symlink() or not path.is_file() or path.suffix != ".parquet" or path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH) or item.get("size") != path.stat().st_size or item.get("sha256") != _sha(path): raise ManifestError("producer shard is not immutable")
    start, end = item.get("start_ms"), item.get("end_ms")
    if not isinstance(item.get("id"), str) or not item["id"] or not isinstance(start, int) or not isinstance(end, int) or start > end: raise ManifestError("producer shard bounds are invalid")
    _validate_producer_parquet(path, kind, start, end)
    return BundleFile(item["id"], path, kind, start, end)

def _validate_producer_parquet(path: Path, kind: str, start: int, end: int) -> None:
    import pyarrow.parquet as pq
    try: parquet = pq.ParquetFile(path); schema = parquet.schema_arrow
    except Exception as exc: raise ManifestError("producer shard is unreadable parquet") from exc
    if {field.name: str(field.type) for field in schema} != _PARQUET_SCHEMAS[kind]: raise ManifestError("producer shard schema is not recorder-native")
    first = previous = None
    for batch in parquet.iter_batches(columns=["timestamp"]):
        for value in batch.column(0):
            timestamp = value.as_py()
            if previous is not None and timestamp < previous: raise ManifestError("producer shard timestamps are not monotonic")
            first, previous = timestamp if first is None else first, timestamp
    if first is None: raise ManifestError("producer shard schema is not recorder-native")
    if first != start or previous != end: raise ManifestError("producer shard measured bounds mismatch")

def _strategy(item: object, roots: dict[str, Path]):
    if not isinstance(item, dict) or set(item) != _FILE_KEYS | {"loaded_identity"}: raise ManifestError("strategy binding is invalid")
    raw = {key: item[key] for key in _FILE_KEYS}
    if raw["kind"] != "strategy_yaml" or (raw["schema"], raw["source_type"]) != ("yaml/v1", "load_loaded_strategy"): raise ManifestError("strategy source identity is invalid")
    # Strategy has the same immutable root rules as shards, but YAML is executable input.
    relative, root = raw.get("path"), roots.get(raw.get("root_id"))
    if root is None or not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts or Path(relative).as_posix() != relative: raise ManifestError("strategy path is not canonical")
    candidate = root / relative
    if candidate.is_symlink(): raise ManifestError("strategy path is not immutable")
    try: path = candidate.resolve(strict=True); path.relative_to(root)
    except (OSError, ValueError) as exc: raise ManifestError("strategy escapes root") from exc
    if path.suffix not in {".yaml", ".yml"} or not path.is_file() or path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH) or raw["size"] != path.stat().st_size or raw["sha256"] != _sha(path): raise ManifestError("strategy bytes changed")
    from backend_nautilus.signals.strategy_loader import load_loaded_strategy
    try: loaded = load_loaded_strategy(str(path))
    except Exception as exc: raise ManifestError("strategy YAML is not executable") from exc
    identity = item["loaded_identity"]
    if not _exact(identity, {"file_stem", "yaml_name", "strategy_names", "macro_entry_gate_enabled"}) or identity["file_stem"] != loaded.file_stem or identity["yaml_name"] != loaded.yaml_name or identity["strategy_names"] != list(loaded.strategies) or identity["macro_entry_gate_enabled"] is not loaded.macro_entry_gate_enabled or loaded.sha256 != raw["sha256"]: raise ManifestError("loaded macro strategy identity mismatch")
    return BundleFile(raw["id"], path, "strategy_yaml", raw["start_ms"], raw["end_ms"]), loaded

def _freeze(value: object) -> object:
    if isinstance(value, dict): return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list): return tuple(_freeze(item) for item in value)
    return value


def _execution(value: object, derivation: object) -> tuple[Mapping[str, object], tuple[str, ...], str]:
    keys = {"instrument_id", "warmup_ms", "safety_margin_ms", "base_latency_ms", "insert_latency_ms", "cancel_latency_ms", "maker_fee", "taker_fee", "bracket", "sizing"}
    limits = {"warmup_ms": 604_800_000, "safety_margin_ms": 3_600_000, "base_latency_ms": 3_600_000, "insert_latency_ms": 3_600_000, "cancel_latency_ms": 3_600_000}
    if not _exact(value, keys) or value["instrument_id"] != "BTCUSDT-PERP.BINANCE" or any(not isinstance(value[key], int) or isinstance(value[key], bool) or not 0 <= value[key] <= limits[key] for key in limits) or not _number(value["maker_fee"]) or not _number(value["taker_fee"]): raise ManifestError("execution identity is invalid")
    bracket, sizing = value["bracket"], value["sizing"]
    if not _exact(bracket, {"enabled", "stop_loss_type", "stop_loss_pct", "take_profit_type", "take_profit_pct"}) or not isinstance(bracket["enabled"], bool) or not all(isinstance(bracket[key], str) and bracket[key] for key in ("stop_loss_type", "take_profit_type")) or not _number(bracket["stop_loss_pct"], 0.0000001, 1_000_000_000) or not _number(bracket["take_profit_pct"], 0.0000001, 1_000_000_000) or not _exact(sizing, {"mode", "value"}) or sizing["mode"] not in {"fixed_usd", "strategy", "convergence"} or not _number(sizing["value"], 0.0000001, 1_000_000_000): raise ManifestError("execution sizing or brackets are invalid")
    from backend_nautilus.backtest.latency import latency_nanos_from_ms
    from backend_nautilus.data.catalog_helpers import bar_types_for, make_instrument
    instrument = make_instrument(taker_fee=value["taker_fee"], maker_fee=value["maker_fee"])
    actual_bars = [str(item) for item in bar_types_for(instrument)]
    actual_latency = latency_nanos_from_ms(value["base_latency_ms"], insert_ms=value["insert_latency_ms"], cancel_ms=value["cancel_latency_ms"])
    if str(instrument.id) != value["instrument_id"] or not _exact(derivation, {"converter_identity", "bar_types", "latency_nanos"}) or derivation["converter_identity"] != "backend_nautilus.data.catalog_helpers" or derivation["bar_types"] != actual_bars or derivation["latency_nanos"] != actual_latency: raise ManifestError("execution derivation identity mismatch")
    return _freeze(value), tuple(actual_bars), derivation["converter_identity"]


def _execution_matches_loaded_strategy(loaded: object, execution: Mapping[str, object]) -> bool:
    """Reject a bundle whose declared sizing/brackets differ from its executable YAML."""
    strategies = tuple(getattr(loaded, "strategies", {}).values())
    if not strategies:
        return False
    for strategy in strategies:
        position_size = getattr(strategy, "position_size", None)
        sizing = execution["sizing"]
        try:
            actual_mode = getattr(position_size, "sizing_mode", None)
            actual_value = float(getattr(position_size, "fixed_usd_amount" if actual_mode == "fixed_usd" else "base_pct", -1))
            matching_size = ((sizing["mode"] == "strategy" or actual_mode == sizing["mode"])
                             and actual_value == float(sizing["value"]))
        except (TypeError, ValueError):
            matching_size = False
        if not matching_size:
            return False
        bracket = execution["bracket"]
        stop_loss, take_profit = getattr(strategy, "stop_loss", None), getattr(strategy, "take_profit", None)
        if (any(getattr(item, "type", "none") != "none" for item in (stop_loss, take_profit)) != bracket["enabled"] or getattr(stop_loss, "type", None) != bracket["stop_loss_type"] or getattr(take_profit, "type", None) != bracket["take_profit_type"] or float(getattr(stop_loss, "value", -1)) != float(bracket["stop_loss_pct"]) or float(getattr(take_profit, "value", -1)) != float(bracket["take_profit_pct"])):
            return False
    return True

def _mapped(ids: object, sources: tuple[BundleFile, ...], start: int, end: int, label: str, *, seed: bool = False) -> tuple[str, ...]:
    by_id = {item.file_id: item for item in sources}
    if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)) or any(item not in by_id for item in ids): raise ManifestError(f"{label} segment mapping is invalid")
    ordered = tuple(ids)
    if ordered != tuple(item.file_id for item in sources if item.file_id in ordered): raise ManifestError(f"{label} shard order differs from declared source order")
    if seed:
        if not any(by_id[item].start_ms <= start for item in ordered): raise ManifestError("checkpoint seed is missing before segment start")
    elif not (by_id[ordered[0]].start_ms <= start <= by_id[ordered[0]].end_ms and by_id[ordered[-1]].start_ms <= end <= by_id[ordered[-1]].end_ms) or any(by_id[left].end_ms + 1 != by_id[right].start_ms for left, right in zip(ordered, ordered[1:])): raise ManifestError(f"{label} does not cover its segment")
    return ordered

def validate_replay_bundle(bundle_path: str | Path, authority_path: str | Path, *, project_id: str) -> ValidatedL2Context:
    """Validate version-3 producer files before any engine construction."""
    authority, bundle = _load(authority_path), _load(bundle_path); authority_hash = hashlib.sha256(_canonical(authority)).hexdigest()
    operator_input = validate_operator_input_authority(
        authority_path, project_id=project_id,
        capture_authority_sha256=None,
    )
    if not _exact(bundle, _EMITTER_BUNDLE_KEYS) or bundle.get("version") != 3 or bundle.get("authority_hash") != authority_hash: raise ManifestError("producer-native bundle required; v2 is unsupported")
    if (bundle["scope"] != operator_input["scope"] or bundle["evidence_class"] != "captured_market" or bundle["self_approved"] is not False or bundle["predecessor_capture_authority_sha256"] != operator_input["capture_authority_sha256"] or bundle["capture_receipt_sha256"] != operator_input["capture_receipt_sha256"] or any(bundle[key] != operator_input["snapshot_receipt"][source] for key, source in (("acquisition_receipt_sha256", "acquisition_receipt_sha256"), ("snapshot_binding_sha256", "binding_sha256"))) or any(not isinstance(bundle[key], str) or not re.fullmatch(r"[0-9a-f]{64}", bundle[key]) for key in ("predecessor_capture_authority_sha256", "capture_receipt_sha256", "acquisition_receipt_sha256", "snapshot_binding_sha256"))): raise ManifestError("emitter projection authority is invalid")
    binding = hashlib.sha256(_canonical({key: bundle[key] for key in bundle if key != "binding_hash"})).hexdigest()
    if bundle.get("binding_hash") != binding: raise ManifestError("bundle binding hash mismatch")
    roots = _roots(authority, project_id)
    groups = tuple(tuple(_bound(item, roots, kind) for item in bundle.get(key, [])) for key, kind in (("checkpoint_shards", "checkpoint"), ("diff_shards", "diff"), ("agg_trade_shards", "agg_trade")))
    if any(not group or len({item.file_id for item in group}) != len(group) for group in groups): raise ManifestError("producer shard list is invalid")
    strategy, loaded = _strategy(bundle["strategy"], roots); execution, bar_types, converter_identity = _execution(bundle["execution"], bundle["derivation"])
    if operator_input is not None and (strategy.path != operator_input["strategy_path"] or dict(execution) != operator_input["execution_identity"] or bundle["derivation"] != operator_input["derivation"]):
        raise ManifestError("bundle projection differs from operator input authority")
    if not _execution_matches_loaded_strategy(loaded, execution):
        raise ManifestError("execution does not match loaded strategy")
    if len({item.path for group in groups for item in group} | {strategy.path}) != sum(len(group) for group in groups) + 1: raise ManifestError("producer files may not be reused")
    segments, previous, segment_ids = [], None, set()
    for item in bundle["segments"]:
        if not _exact(item, {"segment_id", "start_ms", "end_ms", "checkpoint_shard_ids", "diff_shard_ids", "agg_trade_shard_ids"}) or not isinstance(item["segment_id"], str) or item["segment_id"] in segment_ids or not isinstance(item["start_ms"], int) or not isinstance(item["end_ms"], int) or item["start_ms"] > item["end_ms"] or previous is not None and item["start_ms"] <= previous: raise ManifestError("segment mapping overlaps or is invalid")
        start, end = item["start_ms"], item["end_ms"]
        segments.append(BundleSegment(item["segment_id"], start, end, _mapped(item["checkpoint_shard_ids"], groups[0], start, end, "checkpoint", seed=True), _mapped(item["diff_shard_ids"], groups[1], start, end, "diff"), _mapped(item["agg_trade_shard_ids"], groups[2], start, end, "agg_trade"))); previous = end; segment_ids.add(item["segment_id"])
    if not segments: raise ManifestError("bundle has no segments")
    replay_bundle = ReplayBundle(hashlib.sha256(_canonical(bundle)).hexdigest(), binding, authority_hash, bundle["predecessor_capture_authority_sha256"], bundle["capture_receipt_sha256"], bundle["acquisition_receipt_sha256"], bundle["snapshot_binding_sha256"], *groups, strategy, loaded, execution, bar_types, converter_identity, tuple(segments))
    return ValidatedL2Context(replay_bundle, loaded, replay_bundle.execution, _VALIDATED_CONTEXT_PROVENANCE)


def iter_bundle_segment_rows(bundle: ReplayBundle, segment: BundleSegment, batch_size: int = 65_536) -> Iterator[dict]:
    """Yield one latest seed then bounded checkpoint/diff rows in event order."""
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size <= 0:
        raise ManifestError("segment batch size is invalid")
    checkpoint_by_id = {shard.file_id: shard for shard in bundle.checkpoint_shards}
    latest: tuple[int, int, int, dict] | None = None
    for source_order, shard_id in enumerate(segment.checkpoint_shard_ids):
        for row_order, row in enumerate(_parquet_rows(checkpoint_by_id[shard_id].path, "checkpoint", batch_size)):
            candidate = (int(row["timestamp"]), source_order, row_order, row)
            if candidate[0] <= segment.start_ms and (latest is None or candidate[:3] > latest[:3]):
                latest = candidate
    if latest is None:
        raise ManifestError("segment has no checkpoint at or before start")
    _, source_order, row_order, row = latest
    yield row | {"kind": "checkpoint", "segment_role": "seed", "source_order": source_order, "row_order": row_order}

    def rows(kind: str, shard_ids: tuple[str, ...], by_id: dict[str, BoundFile], source_start: int) -> Iterator[tuple[int, int, int, str, dict]]:
        for source_order, shard_id in enumerate(shard_ids, start=source_start):
            for row_order, candidate in enumerate(_parquet_rows(by_id[shard_id].path, kind, batch_size)):
                timestamp = int(candidate["timestamp"])
                if (segment.start_ms < timestamp if kind == "checkpoint" else segment.start_ms <= timestamp) and timestamp <= segment.end_ms:
                    yield timestamp, source_order, row_order, kind, candidate

    diff_by_id = {shard.file_id: shard for shard in bundle.diff_shards}
    streams = [iter(rows("checkpoint", segment.checkpoint_shard_ids, checkpoint_by_id, 0)), iter(rows("diff", segment.diff_shard_ids, diff_by_id, len(segment.checkpoint_shard_ids)))]
    pending: list[tuple[int, int, int, int, int, str, dict]] = []
    for stream_index, stream in enumerate(streams):
        try:
            timestamp, source_order, row_order, kind, candidate = next(stream)
            heapq.heappush(pending, (timestamp, 0 if kind == "checkpoint" else 1, source_order, row_order, stream_index, kind, candidate))
        except StopIteration:
            pass
    accepted_checkpoint_u = int(row["last_u"])
    seen_checkpoints = {(int(row["timestamp"]), accepted_checkpoint_u)}
    while pending:
        timestamp, _, source_order, row_order, stream_index, kind, candidate = heapq.heappop(pending)
        stream = streams[stream_index]
        try:
            next_timestamp, next_source, next_row, next_kind, next_candidate = next(stream)
            heapq.heappush(pending, (next_timestamp, 0 if next_kind == "checkpoint" else 1, next_source, next_row, stream_index, next_kind, next_candidate))
        except StopIteration:
            pass
        if kind == "checkpoint":
            identity = (timestamp, int(candidate["last_u"]))
            if identity in seen_checkpoints or identity[1] <= accepted_checkpoint_u:
                continue
            seen_checkpoints.add(identity)
            accepted_checkpoint_u = identity[1]
            yield candidate | {"kind": "checkpoint", "segment_role": "reseed", "source_order": source_order, "row_order": row_order}
        else:
            yield candidate | {"kind": "diff", "segment_role": "continuous", "source_order": source_order, "row_order": row_order}

def merge_bundle_events(raw_events: Iterator[dict] | list[dict], auxiliary_events: Iterator[dict] | list[dict]) -> list[dict]:
    """Merge equal timestamps as CLEAR, aux, strategy/order, then L2."""
    def key(event: dict) -> tuple:
        kind = event.get("kind"); phase = 0 if kind == "clear" else 1 if kind in {"agg_trade", "bar"} else 2 if kind == "strategy" or kind == "order" or str(kind).startswith("order_") else 3
        return (int(event["timestamp"]), phase, int(event.get("u", event.get("last_u", event.get("U", 0)))), int(event.get("file_order", event.get("source_order", 0))), int(event.get("row_order", 0)))
    return sorted([*auxiliary_events, *raw_events], key=key)


def iter_bound_source_cycles(raw_events: Iterator[dict] | list[dict], auxiliary_events: Iterator[dict] | list[dict], *, max_aux_events: int = 4_096) -> Iterator[list[dict]]:
    """Partition ordered source events at unreplayed L2 anchors without lookahead."""
    if not isinstance(max_aux_events, int) or isinstance(max_aux_events, bool) or max_aux_events <= 0:
        raise ValueError("fixed auxiliary bound is invalid")
    auxiliary = iter(auxiliary_events)
    pending: list[dict] = []
    next_aux = next(auxiliary, None)
    for anchor in raw_events:
        timestamp = int(anchor["timestamp"])
        while next_aux is not None and int(next_aux["timestamp"]) <= timestamp:
            pending.append(next_aux)
            if len(pending) > max_aux_events:
                raise ValueError("pending auxiliary state reached fixed bound before source L2 anchor")
            next_aux = next(auxiliary, None)
        yield merge_bundle_events([anchor], pending)
        pending = []
    if pending:
        raise AssertionError("auxiliary pending state was not anchored")


def iter_validated_segment_cycles(context: ValidatedL2Context, segment: BundleSegment, *, max_aux_events: int = 4_096) -> Iterator[list[dict]]:
    """Lazily compose only validator-bound L2 and aggTrade sources at L2 anchors."""
    if not isinstance(context, ValidatedL2Context) or segment not in context.bundle.segments:
        raise ValueError("validated segment context is invalid")
    from backend_nautilus.backtest.data_loader import DataLoader
    from backend_nautilus.data.catalog_helpers import BoundBarAccumulator

    by_id = {item.file_id: item.path for item in context.bundle.agg_trade_shards}
    paths = tuple(by_id[item] for item in segment.agg_trade_shard_ids)
    accumulator = BoundBarAccumulator(start_ms=segment.start_ms, end_ms=segment.end_ms)
    loader = DataLoader(data_dir="")

    def auxiliary() -> Iterator[dict]:
        yield from loader.iter_agg_trades_from_files(paths, start_ms=segment.start_ms, end_ms=segment.end_ms)

    yield from iter_continuous_bound_cycles(iter_bundle_segment_rows(context.bundle, segment), auxiliary(), accumulator=accumulator, max_aux_events=max_aux_events)


def iter_continuous_bound_cycles(raw_events: Iterator[dict] | list[dict], auxiliary_events: Iterator[dict] | list[dict], *, accumulator: object, max_aux_events: int = 4_096) -> Iterator[list[dict]]:
    """Apply exact futures continuity and suppress auxiliary output across gaps.

    Binance USD-M futures: diffs folded into the seeding checkpoint
    (``u <= last_u``) are dropped, then a diff is continuous iff
    ``pu == previous u`` and ``u >= U``.  ``U == previous u + 1`` is the Spot
    rule and is not required (futures ``U`` may jump).
    """
    from backend_nautilus.backtest.l2_replay import is_folded_into_seed
    if not hasattr(accumulator, "push") or not hasattr(accumulator, "discard"):
        raise TypeError("bound accumulator is invalid")
    auxiliary = iter(auxiliary_events)
    pending: list[dict] = []
    next_aux = next(auxiliary, None)
    previous_u: int | None = None
    seed_u: int | None = None
    checkpoint_timestamp: int | None = None
    suppressed = True
    clear_emitted = False
    for raw in raw_events:
        timestamp, kind = int(raw["timestamp"]), raw["kind"]
        while next_aux is not None and int(next_aux["timestamp"]) <= timestamp:
            if previous_u is None or not suppressed:
                pending.append(next_aux)
                pending.extend(accumulator.push(next_aux))
                if len(pending) > max_aux_events:
                    raise ValueError("pending auxiliary state reached fixed bound before source L2 anchor")
            next_aux = next(auxiliary, None)
        if kind == "checkpoint":
            snapshot_u = int(raw["last_u"])
            is_initial_seed = previous_u is None
            is_genuine_reseed = (
                suppressed
                and checkpoint_timestamp is not None
                and timestamp > checkpoint_timestamp
                and snapshot_u > previous_u
            )
            if is_initial_seed or is_genuine_reseed:
                previous_u, checkpoint_timestamp, suppressed, clear_emitted = snapshot_u, timestamp, False, False
                seed_u = snapshot_u
                yield merge_bundle_events([raw], pending)
                pending = []
            continue
        if not suppressed and is_folded_into_seed(raw, seed_u):
            continue
        valid = (not suppressed and previous_u is not None and int(raw["u"]) >= int(raw["U"]) and int(raw["pu"]) == previous_u)
        if valid:
            previous_u = int(raw["u"])
            seed_u = None
            yield merge_bundle_events([raw], pending)
            pending = []
            continue
        if not clear_emitted:
            accumulator.discard()
            yield [{"kind": "clear", "timestamp": timestamp, "source_order": raw.get("source_order", 0), "row_order": raw.get("row_order", 0)}]
            clear_emitted = True
        pending = []
        suppressed = True
