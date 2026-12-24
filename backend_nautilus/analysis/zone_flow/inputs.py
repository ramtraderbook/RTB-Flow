"""Read-only inputs, validation and deterministic fingerprints for zone flow."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pyarrow import types as arrow_types

from backend_nautilus.analysis.positioning_study.inputs import (
    abs_minutes_to_ms as _positioning_abs_ms,
    load_funding_rates as _positioning_load_funding,
    require_directory, require_file,
)
from .models import Config, StudyPaths

MINUTES = 1440
MINUTE_MS = 60_000
EPOCH = date(1970, 1, 1)
DISCOVERY_CUTOFF_DATE = date(2023, 12, 31)
DISCOVERY_STAGE = (date(2020, 3, 1), date(2023, 12, 31))
CONFIRMATION_STAGE = (date(2024, 1, 1), date(2026, 12, 15))
STAGES = {'discovery': DISCOVERY_STAGE, 'confirmation': CONFIRMATION_STAGE}
CONFIG_COST_BPS = 13.0
REPORT_COSTS = (8.0, 13.0, 20.0)

FP_COLUMNS = ('minute_ms', 'bucket', 'buy', 'sell', 'n')
SZ_VALUE_COLUMNS = tuple(
    f'{side}_t{k}'
    for side in ('q_buy', 'q_sell') for k in range(4))
SZ_COUNT_COLUMNS = tuple(
    f'{side}_t{k}'
    for side in ('n_buy', 'n_sell') for k in range(4))
SZ_COLUMNS = ('minute_ms',) + SZ_VALUE_COLUMNS + SZ_COUNT_COLUMNS


def abs_minutes_to_ms(abs_minutes: int) -> int:
    return _positioning_abs_ms(int(abs_minutes))


def abs_minute(day: date, minute: int = 0) -> int:
    return day.toordinal() * MINUTES + int(minute)


@dataclass(slots=True)
class FootprintDay:
    complete: bool
    buy: np.ndarray | None = None          # (1440,) per-minute taker buy BTC
    sell: np.ndarray | None = None         # (1440,) per-minute taker sell BTC
    buy_t: np.ndarray | None = None        # (4, 1440) by tier
    sell_t: np.ndarray | None = None       # (4, 1440) by tier
    bucket_volumes: dict[int, float] | None = None  # bucket index -> buy+sell


def _validate_parquet_schema(path: Path, required: tuple[str, ...]) -> None:
    try:
        with pq.ParquetFile(path) as reader:
            schema = reader.schema_arrow
    except (OSError, pa.ArrowException) as exc:
        raise ValueError(f'{path}: invalid parquet file: {exc}') from None
    names = set(schema.names)
    missing = [name for name in required if name not in names]
    if missing:
        raise ValueError(
            f'{path}: missing required columns: {", ".join(missing)}')
    for name in required:
        kind = schema.field(name).type
        if name == 'minute_ms':
            ok = bool(arrow_types.is_integer(kind))
        elif name == 'bucket':
            ok = bool(arrow_types.is_integer(kind)
                      or arrow_types.is_floating(kind))
        else:
            ok = bool(arrow_types.is_integer(kind)
                      or arrow_types.is_floating(kind))
        if not ok:
            raise ValueError(
                f'{path}: column {name} has unsupported type {kind}')


def _empty_incomplete() -> FootprintDay:
    return FootprintDay(False, None, None, None, None, None)


def load_footprint_day(footprint_dir: Path, day: date) -> FootprintDay | None:
    """Load one UTC day footprint; None if either file is absent.

    Malformed schemas raise ValueError. Incomplete/invalid value days return an
    object with complete=False (its zones and statistics are treated missing).
    """
    fp_path = Path(footprint_dir) / f'{day}.fp.parquet'
    sz_path = Path(footprint_dir) / f'{day}.sz.parquet'
    if not fp_path.is_file() or not sz_path.is_file():
        return None
    _validate_parquet_schema(fp_path, FP_COLUMNS)
    _validate_parquet_schema(sz_path, SZ_COLUMNS)
    start = abs_minutes_to_ms(abs_minute(day))
    try:
        fp_table = pq.read_table(fp_path, columns=list(FP_COLUMNS),
                                 use_threads=False)
        sz_table = pq.read_table(sz_path, columns=list(SZ_COLUMNS),
                                 use_threads=False)
    except (OSError, pa.ArrowException) as exc:
        raise ValueError(f'failed to read footprint day {day}: {exc}') from None
    try:
        minute_ms = np.asarray(fp_table['minute_ms'].to_numpy(zero_copy_only=False),
                               dtype=np.int64)
        buckets = np.asarray(fp_table['bucket'].to_numpy(zero_copy_only=False),
                             dtype=np.float64)
        buy = np.asarray(fp_table['buy'].to_numpy(zero_copy_only=False),
                         dtype=np.float64)
        sell = np.asarray(fp_table['sell'].to_numpy(zero_copy_only=False),
                          dtype=np.float64)
        counts = np.asarray(fp_table['n'].to_numpy(zero_copy_only=False),
                            dtype=np.float64)
    except (TypeError, ValueError, pa.ArrowException):
        return _empty_incomplete()
    delta = minute_ms - start
    minute_idx = np.floor_divide(delta, MINUTE_MS)
    valid_rows = (
        np.isfinite(buy) & np.isfinite(sell) & np.isfinite(counts)
        & (buy >= 0.0) & (sell >= 0.0) & (counts >= 0.0)
        & np.isfinite(buckets) & (delta % MINUTE_MS == 0)
        & (minute_idx >= 0) & (minute_idx < MINUTES)
    )
    if not bool(valid_rows.all()):
        return _empty_incomplete()
    bucket_scaled = buckets / 10.0
    if not bool(np.all(np.abs(bucket_scaled - np.round(bucket_scaled)) < 1e-6)):
        return _empty_incomplete()
    bucket_idx = np.round(bucket_scaled).astype(np.int64)
    if bucket_idx.size and bool(np.any(bucket_idx < 0)):
        return _empty_incomplete()
    minute_idx = minute_idx.astype(np.int64)
    keys = minute_idx * 10_000_000 + bucket_idx
    if keys.size != np.unique(keys).size:
        return _empty_incomplete()
    # Aggregate per-minute flow and per-bucket volume. Minutes without rows
    # in an existing day file are zero flow (not missing data).
    minute_buy = np.bincount(minute_idx, weights=buy, minlength=MINUTES)
    minute_sell = np.bincount(minute_idx, weights=sell, minlength=MINUTES)
    unique_buckets, inverse = np.unique(bucket_idx, return_inverse=True)
    bucket_sum = np.bincount(inverse, weights=buy + sell,
                             minlength=unique_buckets.size)
    bucket_volumes = {
        int(key): float(value)
        for key, value in zip(unique_buckets.tolist(), bucket_sum.tolist())
        if value > 0.0
    }
    # Size file: validate values and map present minutes; absent minutes are
    # zero flow as long as the day file exists (duplicate minutes are invalid).
    try:
        sz_min = np.asarray(sz_table['minute_ms'].to_numpy(zero_copy_only=False),
                            dtype=np.int64)
    except (TypeError, ValueError, pa.ArrowException):
        return _empty_incomplete()
    if sz_min.size != np.unique(sz_min).size:
        return _empty_incomplete()
    sz_delta = sz_min - start
    sz_slots = np.floor_divide(sz_delta, MINUTE_MS)
    if (not bool(np.all(sz_delta % MINUTE_MS == 0))
            or not bool(np.all((sz_slots >= 0) & (sz_slots < MINUTES)))):
        return _empty_incomplete()
    buy_t = np.zeros((4, MINUTES), dtype=np.float64)
    sell_t = np.zeros((4, MINUTES), dtype=np.float64)
    try:
        for tier in range(4):
            qb = np.asarray(
                sz_table[f'q_buy_t{tier}'].to_numpy(zero_copy_only=False),
                dtype=np.float64)
            qs = np.asarray(
                sz_table[f'q_sell_t{tier}'].to_numpy(zero_copy_only=False),
                dtype=np.float64)
            nb = np.asarray(
                sz_table[f'n_buy_t{tier}'].to_numpy(zero_copy_only=False),
                dtype=np.float64)
            ns = np.asarray(
                sz_table[f'n_sell_t{tier}'].to_numpy(zero_copy_only=False),
                dtype=np.float64)
            valid = (np.isfinite(qb) & np.isfinite(qs)
                     & np.isfinite(nb) & np.isfinite(ns)
                     & (qb >= 0.0) & (qs >= 0.0)
                     & (nb >= 0.0) & (ns >= 0.0))
            if not bool(valid.all()):
                return _empty_incomplete()
            buy_t[tier, sz_slots] = qb
            sell_t[tier, sz_slots] = qs
    except (KeyError, TypeError, ValueError, pa.ArrowException):
        return _empty_incomplete()
    return FootprintDay(
        True, minute_buy, minute_sell, buy_t, sell_t, bucket_volumes)


def validate_inputs(paths: StudyPaths) -> None:
    require_directory(paths.data_dir, '--data-dir')
    if paths.extra_klines_dir is not None:
        require_directory(paths.extra_klines_dir, '--extra-klines-dir')
    require_directory(paths.footprint_dir, '--footprint-dir')
    require_file(paths.funding_file, '--funding-file')


def load_funding(paths: StudyPaths, stage_last: date) -> dict[int, float]:
    boundary_abs = abs_minute(stage_last + timedelta(days=1))
    cutoff_ms = abs_minutes_to_ms(boundary_abs)
    return _positioning_load_funding(require_file(paths.funding_file,
                                                  '--funding-file'),
                                     cutoff_ms)


# ------------------------------------------------------------------ fingerprints


def resolved_stage(config: Config) -> tuple[date, date]:
    if config.stage not in STAGES:
        raise ValueError(f'unsupported stage: {config.stage}')
    first, last = STAGES[config.stage]
    if config.stage_first is not None:
        first = config.stage_first
    if config.stage_last is not None:
        last = config.stage_last
    if not isinstance(first, date) or not isinstance(last, date) or first > last:
        raise ValueError('invalid stage date range')
    return first, last


def config_fingerprint(config: Config) -> str:
    payload = {
        'schema_version': 1,
        'stage_ranges': {
            'discovery': [DISCOVERY_STAGE[0].isoformat(),
                          DISCOVERY_STAGE[1].isoformat()],
            'confirmation': [CONFIRMATION_STAGE[0].isoformat(),
                             CONFIRMATION_STAGE[1].isoformat()],
        },
        'cost_bps': float(config.cost_bps),
        'report_costs': list(REPORT_COSTS),
        'null_draws': int(config.null_draws),
        'bootstrap_draws': int(config.bootstrap_draws),
        'seed': int(config.seed),
        'rules': {
            'holds_minutes': [1440, 2880, 4320, 7200],
            'trigger_window_minutes': [120, 240],
            'stop_buffers_atr': [0.10, 0.25],
            'skip_stop_distance_atr': [0.15, 1.0],
            'touch_atr': 0.05, 'merge_atr': 0.10, 'death_atr': 0.25,
            'value_fraction': 0.7, 'bucket_width': 10.0,
            'trailing_days': 30, 'trailing_min_fraction': 0.8,
            'discovery_floor': 80, 'confirmation_floor': 50,
            'discovery_p_g1': 0.0125, 'discovery_p_g0': 0.05,
            'confirmation_alpha': 0.05,
        },
    }
    raw = json.dumps(payload, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def code_fingerprint(repo_root: Path) -> str:
    h = hashlib.sha256()
    relative_files = [
        'backend_nautilus/analysis/zone_flow/__init__.py',
        'backend_nautilus/analysis/zone_flow/models.py',
        'backend_nautilus/analysis/zone_flow/profile.py',
        'backend_nautilus/analysis/zone_flow/inputs.py',
        'backend_nautilus/analysis/zone_flow/engine.py',
        'backend_nautilus/analysis/zone_flow/report.py',
        'backend_nautilus/analysis/zone_flow/cli.py',
        'scripts/research/zone_flow_study.py',
        'backend_nautilus/analysis/compression_study/source.py',
        'backend_nautilus/analysis/setup_lab/source.py',
        'backend_nautilus/analysis/positioning_study/inputs.py',
        'backend_nautilus/analysis/positioning_study/engine.py',
        'backend_nautilus/analysis/positioning_study/report.py',
        'backend_nautilus/analysis/external_study/engine.py',
        'backend_nautilus/analysis/edge_scan/safety.py',
    ]
    for relative in relative_files:
        h.update(relative.encode('ascii'))
        path = Path(repo_root) / relative
        if path.is_file():
            h.update(b'1')
            h.update(path.read_bytes())
        else:
            h.update(b'0')
    return h.hexdigest()


def _hash_file(h, role: str, path: Path, day: date) -> None:
    h.update(role.encode('ascii'))
    h.update(day.isoformat().encode('ascii'))
    h.update(path.name.encode('utf-8'))
    h.update(path.stat().st_size.to_bytes(8, 'little'))
    with path.open('rb') as handle:
        while True:
            chunk = handle.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)


def _kline_files(root: Path, cutoff: date) -> list[tuple[date, Path]]:
    files: list[tuple[date, Path]] = []
    if not root.is_dir():
        return files
    for path in root.iterdir():
        if not path.is_file() or path.suffix != '.parquet':
            continue
        try:
            day = datetime.strptime(path.stem, '%Y-%m-%d').date()
        except ValueError:
            continue
        if day <= cutoff:
            files.append((day, path))
    files.sort(key=lambda item: (item[0].isoformat(), item[1].name))
    return files


def _footprint_files(root: Path, cutoff: date) -> list[tuple[date, Path]]:
    files: list[tuple[date, Path]] = []
    if not root.is_dir():
        return files
    for path in root.iterdir():
        if not path.is_file():
            continue
        name = path.name
        if not (name.endswith('.fp.parquet') or name.endswith('.sz.parquet')):
            continue
        try:
            day = datetime.strptime(name[:10], '%Y-%m-%d').date()
        except ValueError:
            continue
        if day <= cutoff:
            files.append((day, path))
    files.sort(key=lambda item: (item[0].isoformat(), item[1].name))
    return files


def input_fingerprint(paths: StudyPaths,
                      cutoff: date = DISCOVERY_CUTOFF_DATE) -> str:
    """Fingerprint discovery-prefix klines, footprint and funding only."""
    h = hashlib.sha256()
    primary = Path(paths.data_dir) / 'btcusdt' / 'klines_1m'
    for day, path in _kline_files(primary, cutoff):
        _hash_file(h, 'primary_klines_1m', path, day)
    extra_files: list[tuple[date, Path]] = []
    if paths.extra_klines_dir is not None:
        extra_files = _kline_files(Path(paths.extra_klines_dir), cutoff)
        for day, path in extra_files:
            _hash_file(h, 'extra_klines_1m', path, day)
    for day, path in _footprint_files(Path(paths.footprint_dir), cutoff):
        role = ('footprint_fp_1m' if path.name.endswith('.fp.parquet')
                else 'footprint_sz_1m')
        _hash_file(h, role, path, day)
    # Funding prefix through the discovery cutoff only.
    cutoff_abs = abs_minute(cutoff + timedelta(days=1))
    rates = _positioning_load_funding(
        require_file(paths.funding_file, '--funding-file'),
        abs_minutes_to_ms(cutoff_abs))
    h.update(b'funding_prefix')
    h.update(len(rates).to_bytes(8, 'little'))
    for stamp in sorted(rates):
        h.update(int(stamp).to_bytes(8, 'little'))
        h.update(repr(float(rates[stamp])).encode('ascii'))
    return h.hexdigest()


def compute_fingerprints(paths: StudyPaths, config: Config,
                         repo_root: Path,
                         discovery_cutoff: date = DISCOVERY_CUTOFF_DATE) -> dict:
    return {
        'config_sha256': config_fingerprint(config),
        'code_sha256': code_fingerprint(repo_root),
        'input_sha256': input_fingerprint(paths, discovery_cutoff),
    }
