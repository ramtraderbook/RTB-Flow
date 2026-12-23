"""Read-only inputs, validation and deterministic fingerprints."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Iterable

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pyarrow import types as arrow_types

from .models import Config, StudyPaths

MINUTES = 1440
MINUTE_MS = 60_000
HOUR_MS = 3_600_000
FUNDING_GRID_MS = 28_800_000
FUNDING_RATE_CAP = 0.0075
EPOCH = date(1970, 1, 1)
DISCOVERY_CUTOFF_DATE = date(2023, 12, 31)
SPOT_PREHISTORY_LAST = date(2019, 12, 31)

METRIC_COLUMNS = (
    'ts',
    'sum_open_interest',
    'sum_open_interest_value',
    'count_toptrader_long_short_ratio',
    'sum_toptrader_long_short_ratio',
    'count_long_short_ratio',
    'sum_taker_long_short_vol_ratio',
)
HOURLY_COLUMNS = (
    'open_time', 'open', 'high', 'low', 'close', 'volume',
    'close_time', 'quote_volume', 'trades', 'taker_buy_volume',
    'taker_buy_quote_volume',
)


def abs_minutes_to_ms(abs_minutes: int) -> int:
    return (abs_minutes - EPOCH.toordinal() * MINUTES) * MINUTE_MS


def abs_to_iso(abs_minutes: int) -> str:
    seconds = (abs_minutes - EPOCH.toordinal() * MINUTES) * 60
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


def require_file(value: Path | None, option: str) -> Path:
    if value is None:
        raise ValueError(f'{option} is required')
    resolved = Path(value)
    if not resolved.is_file():
        raise ValueError(f'{option} must be an existing file: {resolved}')
    return resolved


def require_directory(value: Path | None, option: str) -> Path:
    if value is None:
        raise ValueError(f'{option} is required')
    resolved = Path(value)
    if not resolved.is_dir():
        raise ValueError(f'{option} must be an existing directory: {resolved}')
    return resolved


def _schema_types(path: Path, required: dict[str, str]) -> None:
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
    for name, kind in required.items():
        arrow_type = schema.field(name).type
        if kind == 'int':
            ok = bool(arrow_types.is_integer(arrow_type))
        else:
            ok = bool(arrow_types.is_integer(arrow_type)
                      or arrow_types.is_floating(arrow_type))
        if not ok:
            raise ValueError(
                f'{path}: column {name} has unsupported type {arrow_type}')


@dataclass(slots=True)
class MetricSeries:
    ts_ms: np.ndarray
    columns: dict[str, np.ndarray]


def load_metrics(path: Path, cutoff_ms: int) -> MetricSeries:
    resolved = require_file(path, '--metrics-file')
    required = {name: ('int' if name == 'ts' else 'float')
                for name in METRIC_COLUMNS}
    _schema_types(resolved, required)
    try:
        table = pq.read_table(
            resolved, columns=list(METRIC_COLUMNS),
            filters=[('ts', '<', int(cutoff_ms))], use_threads=False)
    except (OSError, pa.ArrowException) as exc:
        raise ValueError(f'{resolved}: failed to read metrics: {exc}') from None
    ts = np.asarray(table['ts'].to_numpy(zero_copy_only=False), dtype=np.int64)
    arrays: dict[str, np.ndarray] = {}
    for name in METRIC_COLUMNS[1:]:
        raw = table[name].to_numpy(zero_copy_only=False)
        arr = np.asarray(raw, dtype=np.float64)
        arr = np.where(np.isfinite(arr), arr, np.nan)
        arrays[name] = arr
    if ts.size:
        order = np.argsort(ts, kind='stable')
        ts = ts[order]
        arrays = {name: arr[order] for name, arr in arrays.items()}
        if np.any(ts[1:] == ts[:-1]):
            raise ValueError(f'{resolved}: duplicate ts rows in metrics window')
    return MetricSeries(ts, arrays)


@dataclass(slots=True)
class HourlySeries:
    open_time_ms: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    close_time_ms: np.ndarray
    taker_buy: np.ndarray
    valid: np.ndarray


def load_hourly(path: Path, option: str, cutoff_ms: int) -> HourlySeries:
    resolved = require_file(path, option)
    required = {name: ('int' if name in ('open_time', 'close_time', 'trades')
                       else 'float')
                for name in HOURLY_COLUMNS}
    # trades is optional in synthetic fixtures and not used; validate the rest.
    req = dict(required)
    req.pop('trades')
    req.pop('quote_volume')
    req.pop('taker_buy_quote_volume')
    _schema_types(resolved, req)
    columns = [name for name in (
        'open_time', 'open', 'high', 'low', 'close', 'volume',
        'close_time', 'taker_buy_volume') if name in req]
    try:
        table = pq.read_table(
            resolved, columns=columns,
            filters=[('open_time', '<', int(cutoff_ms))], use_threads=False)
    except (OSError, pa.ArrowException) as exc:
        raise ValueError(f'{resolved}: failed to read hourly klines: {exc}') from None
    open_time = np.asarray(table['open_time'].to_numpy(zero_copy_only=False),
                           dtype=np.int64)
    numeric = {}
    for name in columns[1:]:
        if name == 'close_time':
            numeric[name] = np.asarray(
                table[name].to_numpy(zero_copy_only=False), dtype=np.int64)
        else:
            arr = np.asarray(table[name].to_numpy(zero_copy_only=False),
                             dtype=np.float64)
            numeric[name] = np.where(np.isfinite(arr), arr, np.nan)
    if open_time.size:
        order = np.argsort(open_time, kind='stable')
        open_time = open_time[order]
        numeric = {k: v[order] for k, v in numeric.items()}
        if np.any(open_time[1:] == open_time[:-1]):
            raise ValueError(f'{resolved}: duplicate open_time rows')
    o = numeric['open']
    h = numeric['high']
    l = numeric['low']
    c = numeric['close']
    v = numeric['volume']
    t = numeric['taker_buy_volume']
    ct = numeric['close_time']
    with np.errstate(invalid='ignore'):
        valid = (
            (open_time % HOUR_MS == 0)
            & (ct == open_time + HOUR_MS - 1)
            & np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c)
            & (o > 0) & (h >= np.maximum(o, c)) & (l <= np.minimum(o, c))
            & (l > 0) & np.isfinite(v) & (v >= 0)
            & np.isfinite(t) & (t >= 0) & (t <= v)
        )
    return HourlySeries(open_time, o, h, l, c, v, ct, t, valid)


def load_funding_rates(path: Path, cutoff_ms: int) -> dict[int, float]:
    resolved = require_file(path, '--funding-file')
    try:
        payload = json.loads(resolved.read_bytes().decode('utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f'failed to read funding table {resolved}: {exc}') from None
    if not isinstance(payload, dict):
        raise ValueError(f'funding table {resolved}: expected a JSON object')
    rows = payload.get('rows')
    if not isinstance(rows, list) or not rows:
        raise ValueError(f'funding table {resolved}: expected a non-empty rows array')
    rates: dict[int, float] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError(
                f'funding table {resolved} row {index}: expected [timestamp_ms, rate]')
        stamp, rate = row
        if type(stamp) is not int:
            raise ValueError(
                f'funding table {resolved} row {index}: timestamp_ms must be an integer')
        if stamp < 0:
            raise ValueError(
                f'funding table {resolved} row {index}: timestamp_ms must be non-negative')
        # Rows outside the requested window are ignored before any value check
        # so post-cutoff poison cannot influence a discovery run or fingerprint.
        if stamp >= int(cutoff_ms) + 60_000:
            continue
        if type(rate) not in (int, float):
            raise ValueError(
                f'funding table {resolved} row {index}: rate must be numeric')
        value = float(rate)
        if not math.isfinite(value):
            raise ValueError(
                f'funding table {resolved} row {index}: rate must be finite')
        if abs(value) > FUNDING_RATE_CAP:
            raise ValueError(
                f'funding table {resolved} row {index}: rate exceeds sanity cap')
        grid = int(round(stamp / FUNDING_GRID_MS)) * FUNDING_GRID_MS
        if abs(stamp - grid) > 60_000:
            raise ValueError(
                f'funding table {resolved} row {index}: timestamp_ms is off the '
                '00/08/16 UTC grid beyond tolerance')
        if grid >= cutoff_ms:
            continue
        if grid in rates:
            raise ValueError(
                f'funding table {resolved} row {index}: duplicate settlement')
        rates[grid] = value
    return {stamp: rates[stamp] for stamp in sorted(rates)}


def effective_spot_prehistory_dir(path: Path) -> Path:
    resolved = require_directory(path, '--spot-prehistory-dir')
    nested = resolved / 'spot_klines_1m_grid'
    if nested.is_dir():
        return nested
    return resolved


def _hash_bytes(h, data: bytes) -> None:
    h.update(len(data).to_bytes(8, 'little'))
    h.update(data)


def _hash_array(h, arr) -> None:
    array = np.ascontiguousarray(np.asarray(arr))
    h.update(str(array.dtype).encode('ascii'))
    h.update(str(array.shape).encode('ascii'))
    h.update(len(array.shape).to_bytes(8, 'little'))
    for dim in array.shape:
        h.update(int(dim).to_bytes(8, 'little'))
    _hash_bytes(h, array.tobytes())


def _hash_filtered_parquet(h, path: Path, time_column: str,
                           columns: Iterable[str], cutoff_ms: int) -> None:
    cols = list(columns)
    required = {name: ('int' if name in ('ts', 'open_time', 'close_time', 'trades')
                       else 'float') for name in cols}
    # Only validate/read columns needed by the fingerprint.
    req = {name: kind for name, kind in required.items()
           if name in cols}
    _schema_types(path, req)
    try:
        table = pq.read_table(
            path, columns=cols,
            filters=[(time_column, '<', int(cutoff_ms))], use_threads=False)
    except (OSError, pa.ArrowException) as exc:
        raise ValueError(f'{path}: failed to read parquet for fingerprint: {exc}') from None
    time = np.asarray(table[time_column].to_numpy(zero_copy_only=False),
                      dtype=np.int64)
    order = np.argsort(time, kind='stable')
    _hash_array(h, time[order])
    for name in cols:
        if name == time_column:
            continue
        arr = table[name].to_numpy(zero_copy_only=False)
        if arrow_types.is_integer(table.schema.field(name).type):
            arr = np.asarray(arr, dtype=np.int64)
        else:
            arr = np.asarray(arr, dtype=np.float64)
            arr = np.where(np.isfinite(arr), arr, np.nan)
        _hash_array(h, arr[order])


def _hash_kline_dir(h, root: Path, role: str, last_date: date) -> None:
    h.update(role.encode('ascii'))
    _hash_bytes(h, root.resolve().as_posix().encode('utf-8'))
    files = []
    if root.is_dir():
        for path in root.iterdir():
            if not path.is_file() or path.suffix != '.parquet':
                continue
            stem = path.stem
            try:
                day = datetime.strptime(stem, '%Y-%m-%d').date()
            except ValueError:
                continue
            if day <= last_date:
                files.append((day.isoformat(), path))
    files.sort(key=lambda item: item[0])
    h.update(len(files).to_bytes(8, 'little'))
    for name, path in files:
        h.update(name.encode('ascii'))
        _hash_bytes(h, path.read_bytes())


def _config_fingerprint_payload(config: Config) -> dict:
    return {
        'schema_version': 1,
        'cost_bps': float(config.cost_bps),
        'report_costs': [11.0, 13.0, 20.0],
        'p6_cost_bps': 6.5,
        'primary_hold_minutes': 1440,
        'holds': [720, 1440, 2880],
        'lookbacks': [5, 10, 20, 30, 60, 90, 150, 250, 360],
        'bootstrap_draws': int(config.bootstrap_draws),
        'timing_null_draws': int(config.timing_null_draws),
        'seed': int(config.seed),
        'stages': {
            'discovery': ['2021-03-01', '2023-12-31'],
            'confirmation': ['2024-01-01', '2026-12-20'],
        },
    }


def config_fingerprint(config: Config) -> str:
    payload = json.dumps(_config_fingerprint_payload(config), sort_keys=True,
                         separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def code_fingerprint(repo_root: Path) -> str:
    h = hashlib.sha256()
    relative_files = [
        'backend_nautilus/analysis/positioning_study/__init__.py',
        'backend_nautilus/analysis/positioning_study/models.py',
        'backend_nautilus/analysis/positioning_study/inputs.py',
        'backend_nautilus/analysis/positioning_study/engine.py',
        'backend_nautilus/analysis/positioning_study/report.py',
        'backend_nautilus/analysis/positioning_study/cli.py',
        'scripts/research/positioning_study.py',
        'backend_nautilus/analysis/compression_study/engine.py',
        'backend_nautilus/analysis/compression_study/source.py',
        'backend_nautilus/analysis/setup_lab/source.py',
        'backend_nautilus/analysis/swing_robustness/engine.py',
        'backend_nautilus/analysis/edge_scan/safety.py',
    ]
    for rel in relative_files:
        path = repo_root / rel
        h.update(rel.encode('ascii'))
        if path.is_file():
            data = path.read_bytes()
            h.update(b'1')
            _hash_bytes(h, data)
        else:
            h.update(b'0')
    return h.hexdigest()


def shared_input_fingerprint(paths: StudyPaths, config: Config) -> str:
    cutoff_ms = abs_minutes_to_ms(
        (DISCOVERY_CUTOFF_DATE + __import__('datetime').timedelta(days=1)).toordinal() * MINUTES)
    h = hashlib.sha256()
    _hash_filtered_parquet(h, paths.metrics_file, 'ts', METRIC_COLUMNS, cutoff_ms)
    _hash_filtered_parquet(h, paths.premium_file, 'open_time', HOURLY_COLUMNS,
                           cutoff_ms)
    _hash_filtered_parquet(h, paths.spot_1h_file, 'open_time', HOURLY_COLUMNS,
                           cutoff_ms)
    rates = load_funding_rates(paths.funding_file, cutoff_ms)
    h.update(b'funding')
    h.update(len(rates).to_bytes(8, 'little'))
    for stamp in sorted(rates):
        h.update(int(stamp).to_bytes(8, 'little'))
        h.update(repr(float(rates[stamp])).encode('ascii'))
    primary = paths.data_dir / 'btcusdt' / 'klines_1m'
    _hash_kline_dir(h, primary, 'primary_1m', DISCOVERY_CUTOFF_DATE)
    _hash_kline_dir(h, paths.extra_klines_dir, 'extra_1m', DISCOVERY_CUTOFF_DATE)
    pre = effective_spot_prehistory_dir(paths.spot_prehistory_dir)
    _hash_kline_dir(h, pre, 'spot_prehistory_1m', SPOT_PREHISTORY_LAST)
    return h.hexdigest()


def compute_fingerprints(paths: StudyPaths, config: Config,
                         repo_root: Path) -> dict:
    return {
        'config_sha256': config_fingerprint(config),
        'code_sha256': code_fingerprint(repo_root),
        'input_sha256': shared_input_fingerprint(paths, config),
    }
