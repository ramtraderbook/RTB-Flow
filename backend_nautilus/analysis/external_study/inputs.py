"""Read-only external inputs, validation and deterministic fingerprints."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pyarrow import types as arrow_types

from backend_nautilus.analysis.positioning_study.inputs import (
    DISCOVERY_CUTOFF_DATE, EPOCH, HOUR_MS, MINUTE_MS, MINUTES,
    _hash_array, _hash_bytes, _schema_types, abs_minutes_to_ms,
    effective_spot_prehistory_dir, load_funding_rates, load_hourly,
    require_directory, require_file, shared_input_fingerprint as _pos_input_fp,
)
from backend_nautilus.analysis.positioning_study.models import (
    StudyPaths as PositioningStudyPaths,
)

from .models import Config, StudyPaths

DAY_MS = 86_400_000
QQQ_SESSION_MS = 390 * MINUTE_MS  # 6.5h regular US session

COINBASE_FILE = 'coinbase_btcusd_1h.parquet'
DVOL_FILE = 'deribit_dvol_1h.parquet'
CM_FILE = 'cm_btcusd_1h.parquet'
STABLE_FILE = 'stablecoin_supply_1d.parquet'
QQQ_FILE = 'qqq_1d.parquet'
EXTERNAL_FILES = (COINBASE_FILE, DVOL_FILE, CM_FILE, STABLE_FILE, QQQ_FILE)

_CUTOFF_MS = abs_minutes_to_ms(
    (DISCOVERY_CUTOFF_DATE + timedelta(days=1)).toordinal() * MINUTES)


def discovery_cutoff_ms() -> int:
    return _CUTOFF_MS


def external_file(paths: StudyPaths, name: str) -> Path:
    return require_file(Path(paths.external_dir) / name,
                        f'--external-dir/{name}')


@dataclass(slots=True)
class HourlyCloseRows:
    rows: dict[int, float | None]

    def get(self, ts_ms: int) -> float | None:
        return self.rows.get(int(ts_ms))

    def __contains__(self, ts_ms: int) -> bool:
        return int(ts_ms) in self.rows


@dataclass(slots=True)
class CmContract:
    symbol: str
    expiry_ms: int
    rows: HourlyCloseRows


@dataclass(slots=True)
class CmMarket:
    perp: HourlyCloseRows
    contracts: list[CmContract]


@dataclass(slots=True)
class QqqSession:
    date: date
    open_ms: int
    close_ms: int
    adjclose: float | None


@dataclass(slots=True)
class QqqSeries:
    sessions: list[QqqSession]
    by_date: dict[date, QqqSession]
    returns_by_date: dict[date, float | None]


def _float_array(table: pa.Table, name: str) -> np.ndarray:
    column = table[name]
    try:
        arr = np.asarray(column.to_numpy(zero_copy_only=False),
                         dtype=np.float64)
    except (TypeError, ValueError):
        arr = np.asarray(
            [np.nan if v is None else float(v) for v in column.to_pylist()],
            dtype=np.float64)
    return np.where(np.isfinite(arr), arr, np.nan)


def _int_array(table: pa.Table, name: str) -> np.ndarray:
    return np.asarray(table[name].to_numpy(zero_copy_only=False),
                      dtype=np.int64)


def _read_filtered(path: Path, columns: list[str], time_col: str,
                   cutoff_ms: int) -> pa.Table:
    try:
        return pq.read_table(
            path, columns=columns,
            filters=[(time_col, '<', int(cutoff_ms))], use_threads=False)
    except (OSError, pa.ArrowException) as exc:
        raise ValueError(f'{path}: failed to read parquet: {exc}') from None


def _load_hourly_prices(path: Path, option: str, cutoff_ms: int,
                        *, volume: bool,
                        symbol: bool = False) -> tuple[dict, list[tuple]]:
    resolved = require_file(path, option)
    required = {
        'ts': 'int', 'open': 'float', 'high': 'float',
        'low': 'float', 'close': 'float',
    }
    if volume:
        required['volume'] = 'float'
    _schema_types(resolved, required)
    if symbol:
        with pq.ParquetFile(resolved) as reader:
            schema = reader.schema_arrow
        if 'symbol' not in schema.names:
            raise ValueError(f'{resolved}: missing required columns: symbol')
        kind = schema.field('symbol').type
        if not (arrow_types.is_string(kind) or arrow_types.is_large_string(kind)):
            raise ValueError(
                f'{resolved}: column symbol has unsupported type {kind}')
    columns = list(required) + (['symbol'] if symbol else [])
    table = _read_filtered(resolved, columns, 'ts', cutoff_ms)
    ts = _int_array(table, 'ts')
    arrays = {name: _float_array(table, name)
              for name in required if name != 'ts'}
    symbols = table['symbol'].to_pylist() if symbol else None
    if ts.size:
        if symbol:
            order = sorted(range(ts.size),
                           key=lambda i: (int(ts[i]), str(symbols[i])))
            ts = ts[order]
            arrays = {k: v[order] for k, v in arrays.items()}
            symbols = [symbols[i] for i in order]
        else:
            order = np.argsort(ts, kind='stable')
            ts = ts[order]
            arrays = {k: v[order] for k, v in arrays.items()}
    rows: dict[int, float | None] = {}
    seen = set()
    for i in range(ts.size):
        stamp = int(ts[i])
        key = (str(symbols[i]), stamp) if symbol else stamp
        if key in seen:
            raise ValueError(f'{resolved}: duplicate timestamp rows')
        seen.add(key)
        o = float(arrays['open'][i])
        h = float(arrays['high'][i])
        l = float(arrays['low'][i])
        c = float(arrays['close'][i])
        with np.errstate(invalid='ignore'):
            ok = (
                stamp >= 0 and stamp % HOUR_MS == 0
                and np.isfinite(o) and np.isfinite(h)
                and np.isfinite(l) and np.isfinite(c)
                and l > 0.0 and l <= min(o, c) and h >= max(o, c)
                and math.isfinite(c) and c > 0.0
            )
            if volume:
                v = float(arrays['volume'][i])
                ok = bool(ok and np.isfinite(v) and v >= 0.0)
        rows[stamp] = float(c) if bool(ok) else None
        if symbol:
            rows[(str(symbols[i]), stamp)] = (
                float(c) if bool(ok) else None)
    if symbol:
        # Return per-row lists; callers group by symbol.
        return rows, list(zip(ts.tolist(), symbols))
    return rows, []


def load_coinbase_1h(path: Path, cutoff_ms: int) -> HourlyCloseRows:
    rows, _ = _load_hourly_prices(
        path, '--external-dir/' + COINBASE_FILE, cutoff_ms, volume=True)
    return HourlyCloseRows(rows)


def load_dvol_1h(path: Path, cutoff_ms: int) -> HourlyCloseRows:
    rows, _ = _load_hourly_prices(
        path, '--external-dir/' + DVOL_FILE, cutoff_ms, volume=False)
    return HourlyCloseRows(rows)


def _parse_cm_symbol(symbol: str, path: Path) -> int | None:
    if symbol == 'BTCUSD_PERP':
        return None
    match = re.fullmatch(r'BTCUSD_(\d{2})(\d{2})(\d{2})', symbol)
    if not match:
        raise ValueError(f'{path}: unsupported COIN-M symbol {symbol!r}')
    year = 2000 + int(match.group(1))
    month = int(match.group(2))
    day = int(match.group(3))
    try:
        expiry_day = date(year, month, day)
    except ValueError:
        raise ValueError(
            f'{path}: invalid expiry in COIN-M symbol {symbol!r}') from None
    dt = datetime(expiry_day.year, expiry_day.month, expiry_day.day,
                  8, 0, tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def load_cm_1h(path: Path, cutoff_ms: int) -> CmMarket:
    resolved = require_file(path, '--external-dir/' + CM_FILE)
    required = {
        'ts': 'int', 'open': 'float', 'high': 'float',
        'low': 'float', 'close': 'float', 'volume': 'float',
    }
    _schema_types(resolved, required)
    with pq.ParquetFile(resolved) as reader:
        schema = reader.schema_arrow
    if 'symbol' not in schema.names:
        raise ValueError(f'{resolved}: missing required columns: symbol')
    kind = schema.field('symbol').type
    if not (arrow_types.is_string(kind) or arrow_types.is_large_string(kind)):
        raise ValueError(
            f'{resolved}: column symbol has unsupported type {kind}')
    columns = ['ts', *required.keys() - {'ts'}, 'symbol']
    # Stable deterministic column order independent of set ordering.
    columns = ['ts', 'open', 'high', 'low', 'close', 'volume', 'symbol']
    table = _read_filtered(resolved, columns, 'ts', cutoff_ms)
    ts = _int_array(table, 'ts')
    o = _float_array(table, 'open')
    h = _float_array(table, 'high')
    l = _float_array(table, 'low')
    c = _float_array(table, 'close')
    v = _float_array(table, 'volume')
    symbols = table['symbol'].to_pylist()
    order = sorted(range(ts.size),
                   key=lambda i: (str(symbols[i]), int(ts[i])))
    perp: dict[int, float | None] = {}
    quarterlies: dict[str, tuple[int, dict[int, float | None]]] = {}
    seen = set()
    expiry_cache: dict[str, int | None] = {}
    for idx in order:
        stamp = int(ts[idx])
        sym = str(symbols[idx])
        if sym not in expiry_cache:
            expiry_cache[sym] = _parse_cm_symbol(sym, resolved)
        expiry_ms = expiry_cache[sym]
        key = (sym, stamp)
        if key in seen:
            raise ValueError(f'{resolved}: duplicate timestamp rows')
        seen.add(key)
        oo = float(o[idx]); hh = float(h[idx]); ll = float(l[idx])
        cc = float(c[idx]); vv = float(v[idx])
        with np.errstate(invalid='ignore'):
            ok = (
                stamp >= 0 and stamp % HOUR_MS == 0
                and np.isfinite(oo) and np.isfinite(hh)
                and np.isfinite(ll) and np.isfinite(cc)
                and np.isfinite(vv)
                and ll > 0.0 and ll <= min(oo, cc) and hh >= max(oo, cc)
                and cc > 0.0 and vv >= 0.0
            )
        if expiry_ms is not None and stamp >= expiry_ms:
            ok = False  # rows stamped after the 08:00 UTC expiry never used
        value = float(cc) if bool(ok) else None
        if sym == 'BTCUSD_PERP':
            perp[stamp] = value
        else:
            assert expiry_ms is not None
            if sym not in quarterlies:
                quarterlies[sym] = (int(expiry_ms), {})
            quarterlies[sym][1][stamp] = value
    contracts = [
        CmContract(sym, expiry, HourlyCloseRows(rows))
        for sym, (expiry, rows) in sorted(
            quarterlies.items(), key=lambda item: (item[1][0], item[0]))
    ]
    return CmMarket(HourlyCloseRows(perp), contracts)


def load_stablecoin_1d(path: Path, cutoff_ms: int) -> HourlyCloseRows:
    resolved = require_file(path, '--external-dir/' + STABLE_FILE)
    _schema_types(resolved, {'ts': 'int', 'usd_pegged': 'float'})
    table = _read_filtered(resolved, ['ts', 'usd_pegged'], 'ts', cutoff_ms)
    ts = _int_array(table, 'ts')
    values = _float_array(table, 'usd_pegged')
    if ts.size:
        order = np.argsort(ts, kind='stable')
        ts = ts[order]
        values = values[order]
        if np.any(ts[1:] == ts[:-1]):
            raise ValueError(f'{resolved}: duplicate timestamp rows')
    rows: dict[int, float | None] = {}
    for stamp, value in zip(ts.tolist(), values.tolist()):
        value = float(value)
        rows[int(stamp)] = (value if math.isfinite(value) and value > 0.0
                            else None)
    return HourlyCloseRows(rows)


def load_qqq_1d(path: Path, cutoff_ms: int) -> QqqSeries:
    resolved = require_file(path, '--external-dir/' + QQQ_FILE)
    _schema_types(resolved, {'ts': 'int', 'close': 'float',
                             'adjclose': 'float'})
    table = _read_filtered(
        resolved, ['ts', 'close', 'adjclose'], 'ts', cutoff_ms)
    ts = _int_array(table, 'ts')
    adj = _float_array(table, 'adjclose')
    if ts.size:
        order = np.argsort(ts, kind='stable')
        ts = ts[order]
        adj = adj[order]
    seen_days: set[date] = set()
    sessions: list[QqqSession] = []
    for stamp, adj_v in zip(ts.tolist(), adj.tolist()):
        stamp = int(stamp)
        if stamp < 0:
            raise ValueError(f'{resolved}: negative session timestamp')
        day = datetime.fromtimestamp(stamp / 1000.0, tz=timezone.utc).date()
        if day in seen_days:
            raise ValueError(f'{resolved}: duplicate session date {day}')
        seen_days.add(day)
        value = float(adj_v)
        adjclose = (value if math.isfinite(value) and value > 0.0 else None)
        sessions.append(QqqSession(day, stamp, stamp + QQQ_SESSION_MS,
                                   adjclose))
    sessions.sort(key=lambda s: s.date)
    by_date = {s.date: s for s in sessions}
    returns: dict[date, float | None] = {}
    prev: QqqSession | None = None
    for session in sessions:
        r: float | None = None
        if (prev is not None and prev.adjclose is not None
                and session.adjclose is not None):
            r = float(session.adjclose / prev.adjclose - 1.0)
        returns[session.date] = r
        prev = session
    return QqqSeries(sessions, by_date, returns)


# ------------------------------------------------------------------ fingerprints


def _config_fingerprint_payload(config: Config) -> dict:
    return {
        'schema_version': 1,
        'study': 'btc-external',
        'cost_bps': float(config.cost_bps),
        'report_costs': [11.0, 13.0, 20.0],
        'primary_hold_minutes': 1440,
        'holds': [720, 1440, 2880],
        'bootstrap_draws': int(config.bootstrap_draws),
        'timing_null_draws': int(config.timing_null_draws),
        'seed': int(config.seed),
        'window_days': 180,
        'min_sample_fraction': 0.8,
        'stages': {
            'discovery': ['2021-03-01', '2023-12-31'],
            'confirmation': ['2024-01-01', '2026-12-20'],
        },
        'ideas': ['Q1', 'Q2', 'Q3', 'Q4', 'Q5'],
        'q1': {'hours': [0, 4, 8, 12, 16, 20], 'recent_hours': 24,
               'recent_min': 22, 'full_hours': 168, 'full_min': 150,
               'levels': [10, 90]},
        'q2': {'hours': [0, 4, 8, 12, 16, 20], 'returns': 720,
               'min_fraction': 0.95, 'vol_days': 30,
               'dvol_max_age_hours': 3, 'levels': [90]},
        'q3': {'hours': [0, 4, 8, 12, 16, 20], 'recent_hours': 24,
               'min_hours': 22, 'min_days_to_expiry': 30,
               'levels': [10, 90]},
        'q4': {'hour': 0, 'lag_hours': 24, 'week_days': 7,
               'levels': [20, 80]},
        'q5': {'hour': 22, 'levels': [20, 80],
               'session_close_minutes': 390},
        'neighbours': {
            'loose': {'Q1': [15, 85], 'Q2': [85], 'Q3': [15, 85],
                      'Q4': [30, 70], 'Q5': [30, 70]},
            'tight': {'Q1': [5, 95], 'Q2': [95], 'Q3': [5, 95],
                      'Q4': [10, 90], 'Q5': [10, 90]},
        },
        'discovery_floors': {'default': 80, 'Q4': 60, 'Q5': 60},
        'confirmation_floor': 60,
        'discovery_p_max': 0.05,
        'confirmation_p_max': 0.05,
        'previous_confirmation_p_values': [
            0.07529, 0.2176, 0.08529, 0.3228],
        'running_ideas_this_study': 5,
        'running_ideas_with_positioning_study': 11,
        'earlier_rule_variants_caveat': (
            'Earlier studies in this search screened thousands of rule '
            'variants on the same BTC prices, so nominal p-values understate '
            'the chance of a false positive.'
        ),
    }


def config_fingerprint(config: Config) -> str:
    payload = json.dumps(_config_fingerprint_payload(config), sort_keys=True,
                         separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def code_fingerprint(repo_root: Path) -> str:
    h = hashlib.sha256()
    relative_files = [
        'backend_nautilus/analysis/external_study/__init__.py',
        'backend_nautilus/analysis/external_study/models.py',
        'backend_nautilus/analysis/external_study/inputs.py',
        'backend_nautilus/analysis/external_study/features.py',
        'backend_nautilus/analysis/external_study/engine.py',
        'backend_nautilus/analysis/external_study/report.py',
        'backend_nautilus/analysis/external_study/cli.py',
        'scripts/research/external_study.py',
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
        'backend_nautilus/analysis/edge_scan/safety.py',
    ]
    for rel in relative_files:
        path = repo_root / rel
        h.update(rel.encode('ascii'))
        if path.is_file():
            h.update(b'1')
            _hash_bytes(h, path.read_bytes())
        else:
            h.update(b'0')
    return h.hexdigest()


_EXTERNAL_HASH_SPECS = (
    (COINBASE_FILE, 'coinbase_1h',
     ['ts', 'low', 'high', 'open', 'close', 'volume'], 'ts', None),
    (DVOL_FILE, 'dvol_1h',
     ['ts', 'open', 'high', 'low', 'close'], 'ts', None),
    (CM_FILE, 'cm_1h',
     ['ts', 'open', 'high', 'low', 'close', 'volume', 'symbol'],
     'ts', 'symbol'),
    (STABLE_FILE, 'stablecoin_1d', ['ts', 'usd_pegged'], 'ts', None),
    (QQQ_FILE, 'qqq_1d', ['ts', 'close', 'adjclose'], 'ts', None),
)


def _hash_external_parquet(h, path: Path, role: str, columns: list[str],
                           time_col: str, string_col: str | None,
                           cutoff_ms: int) -> None:
    resolved = require_file(path, role)
    required = {name: ('int' if name in ('ts', 'open_time', 'close_time',
                                         'trades') else 'float')
                for name in columns if name != string_col}
    _schema_types(resolved, required)
    if string_col is not None:
        with pq.ParquetFile(resolved) as reader:
            schema = reader.schema_arrow
        if string_col not in schema.names:
            raise ValueError(
                f'{resolved}: missing required columns: {string_col}')
        kind = schema.field(string_col).type
        if not (arrow_types.is_string(kind) or arrow_types.is_large_string(kind)):
            raise ValueError(
                f'{resolved}: column {string_col} has unsupported type {kind}')
    table = _read_filtered(resolved, columns, time_col, cutoff_ms)
    time = _int_array(table, time_col)
    if string_col is None:
        order = np.argsort(time, kind='stable')
    else:
        syms = np.asarray(table[string_col].to_pylist(), dtype=object)
        order = np.lexsort((syms, time))
    h.update(role.encode('ascii'))
    _hash_array(h, time[order])
    for name in columns:
        if name == time_col:
            continue
        if name == string_col:
            values = [str(table[name][int(idx)].as_py())
                      for idx in order]
            h.update(name.encode('ascii'))
            h.update(len(values).to_bytes(8, 'little'))
            for value in values:
                data = value.encode('utf-8')
                _hash_bytes(h, data)
            continue
        if arrow_types.is_integer(table.schema.field(name).type):
            arr = np.asarray(table[name].to_numpy(zero_copy_only=False),
                             dtype=np.int64)[order]
        else:
            arr = _float_array(table, name)[order]
        _hash_array(h, arr)


def shared_input_fingerprint(paths: StudyPaths, config: Config) -> str:
    cutoff_ms = discovery_cutoff_ms()
    positioning_paths = PositioningStudyPaths(
        data_dir=paths.data_dir,
        extra_klines_dir=paths.extra_klines_dir,
        metrics_file=paths.metrics_file,
        funding_file=paths.funding_file,
        premium_file=paths.premium_file,
        spot_1h_file=paths.spot_1h_file,
        spot_prehistory_dir=paths.spot_prehistory_dir,
    )
    pos_fp = _pos_input_fp(positioning_paths, config)
    h = hashlib.sha256()
    h.update(b'positioning-shared')
    h.update(pos_fp.encode('ascii'))
    for filename, role, columns, time_col, string_col in _EXTERNAL_HASH_SPECS:
        _hash_external_parquet(
            h, Path(paths.external_dir) / filename, role, columns,
            time_col, string_col, cutoff_ms)
    return h.hexdigest()


def compute_fingerprints(paths: StudyPaths, config: Config,
                         repo_root: Path) -> dict:
    return {
        'config_sha256': config_fingerprint(config),
        'code_sha256': code_fingerprint(repo_root),
        'input_sha256': shared_input_fingerprint(paths, config),
    }
