"""Compact local history state persisted inside the live logger state dir."""
from __future__ import annotations

from collections import deque
import json
import math
import os
from pathlib import Path
from typing import Iterable, Sequence

from .models import HistoryError, LiveConfig
from .timeutil import MINUTES, MS_DAY, ms_to_abs_minutes

SCHEMA_VERSION = 1


def dedupe_history(entries: Iterable[Sequence]) -> list[tuple[int, float]]:
    """Deduplicate (timestamp, feature) rows by timestamp (last wins)."""
    by_stamp: dict[int, float] = {}
    for item in entries:
        try:
            stamp = int(item[0])
            value = item[1]
        except (TypeError, ValueError, IndexError):
            continue
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            by_stamp[stamp] = number
    return [(stamp, by_stamp[stamp]) for stamp in sorted(by_stamp)]


def merge_intervals(intervals: Iterable[Sequence[int]]
                    ) -> list[list[int]]:
    cleaned = sorted((int(a), int(b)) for a, b in intervals if int(b) > int(a))
    merged: list[list[int]] = []
    for start, end in cleaned:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


class HistoryState:
    """Bounded local mirror of the inputs needed by the live code path."""

    def __init__(self, config: LiveConfig | None = None):
        self.config = config or LiveConfig()
        self.schema_version = SCHEMA_VERSION
        self.initialized_at_ms: int | None = None
        self.updated_at_ms: int | None = None
        self.history_cutoff_T_abs: int | None = None
        self.funding_rates: dict[int, float] = {}
        self.metrics_raw: dict[int, tuple[float | None, float | None]] = {}
        self.spot_rows: dict[int, float | None] = {}
        self.coinbase_rows: dict[int, float | None] = {}
        self.feature_histories: dict[str, deque] = {
            'C2': deque(), 'C3': deque(), 'C4': deque(),
        }
        self.daily_bars: dict[int, tuple[float, float, float, float]] = {}
        self.daily_marks: dict[int, float] = {}
        self.recent_opens: dict[int, float] = {}
        self.metrics_through_ms: int | None = None
        self.spot_through_ms: int | None = None
        self.coinbase_through_ms: int | None = None
        self.funding_through_ms: int | None = None
        self.kline_through_ms: int | None = None
        self.gaps: dict[str, list[list[int]]] = {}
        self.source_errors: list[dict] = []
        self.last_record_seq: int = 0
        self.last_record_hash: str = '0' * 64
        self.metrics_pending_ts: set[int] = set()
        self.pending_recompute: list[dict] = []
        self.funding_skipped: list[dict] = []
        self.metrics_pending_attempts: dict[int, int] = {}
        self.permanent_missing: set[tuple[str, int]] = set()
        self.blocked_hosts: dict[str, dict] = {}
        self._pending_attempted_this_run: set[int] = set()

    def add_gap(self, source: str, start_ms: int, end_ms: int) -> None:
        if int(end_ms) <= int(start_ms):
            return
        items = self.gaps.setdefault(source, [])
        items.append([int(start_ms), int(end_ms)])
        self.gaps[source] = merge_intervals(items)

    def normalize(self) -> None:
        self.funding_rates = {
            int(k): float(v) for k, v in self.funding_rates.items()
            if v is not None and math.isfinite(float(v))
        }
        cleaned_metrics: dict[int, tuple[float | None, float | None]] = {}
        for ts, pair in self.metrics_raw.items():
            try:
                a, b = pair
            except (TypeError, ValueError):
                continue
            def clean(v):
                if v is None:
                    return None
                number = float(v)
                return number if math.isfinite(number) else None
            cleaned_metrics[int(ts)] = (clean(a), clean(b))
        self.metrics_raw = cleaned_metrics
        for name in ('spot_rows', 'coinbase_rows'):
            mapping = getattr(self, name)
            cleaned = {}
            for ts, value in mapping.items():
                if value is None:
                    cleaned[int(ts)] = None
                else:
                    number = float(value)
                    cleaned[int(ts)] = (
                        number if math.isfinite(number) and number > 0.0
                        else None)
            setattr(self, name, cleaned)
        for comp in ('C2', 'C3', 'C4'):
            deduped = dedupe_history(self.feature_histories.get(comp, ()))
            self.feature_histories[comp] = deque(deduped)
        for source in list(self.gaps):
            self.gaps[source] = merge_intervals(self.gaps[source])

    def prune(self, now_ms: int, *, keep_opens: set[int] | None = None
              ) -> None:
        self.normalize()
        raw_cutoff = int(now_ms) - int(self.config.raw_days) * MS_DAY
        self.metrics_raw = {
            ts: pair for ts, pair in self.metrics_raw.items()
            if ts >= raw_cutoff
        }
        self.spot_rows = {
            ts: val for ts, val in self.spot_rows.items()
            if ts >= raw_cutoff
        }
        self.coinbase_rows = {
            ts: val for ts, val in self.coinbase_rows.items()
            if ts >= raw_cutoff
        }
        funding_cutoff = int(now_ms) - max(
            220, int(self.config.raw_days) * 2) * MS_DAY
        self.funding_rates = {
            ts: val for ts, val in self.funding_rates.items()
            if ts >= funding_cutoff
        }
        open_cutoff = int(now_ms) - (
            int(self.config.recent_kline_days) + 1) * MS_DAY
        keep = keep_opens or set()
        self.recent_opens = {
            ts: val for ts, val in self.recent_opens.items()
            if ts >= open_cutoff or ts in keep
        }
        now_day = ms_to_abs_minutes(now_ms) // MINUTES
        day_cutoff = now_day - int(self.config.max_events_age_days)
        self.daily_bars = {
            day: bar for day, bar in self.daily_bars.items()
            if day >= day_cutoff
        }
        self.daily_marks = {
            day: mark for day, mark in self.daily_marks.items()
            if day >= day_cutoff
        }
        if self.history_cutoff_T_abs is not None:
            lower = int(self.history_cutoff_T_abs) - 225 * MINUTES
            for comp in ('C2', 'C3', 'C4'):
                hist = self.feature_histories[comp]
                while hist and hist[0][0] < lower:
                    hist.popleft()
            keep_from = int(self.history_cutoff_T_abs) - 181 * MINUTES
            self.pending_recompute = [
                item for item in self.pending_recompute
                if int(item.get('T_abs', -10**18)) >= keep_from
            ]
            self.permanent_missing = {
                (str(comp), int(T_abs))
                for comp, T_abs in self.permanent_missing
                if int(T_abs) >= keep_from
            }
        pending_cutoff = int(now_ms) - 31 * MS_DAY
        expired_pending = {
            int(ts) for ts in self.metrics_pending_ts
            if int(ts) < pending_cutoff
        }
        self.metrics_pending_ts = {
            int(ts) for ts in self.metrics_pending_ts
            if int(ts) >= pending_cutoff
        }
        for ts in expired_pending:
            self.metrics_pending_attempts.pop(ts, None)
        self.metrics_pending_attempts = {
            int(ts): int(count)
            for ts, count in self.metrics_pending_attempts.items()
            if int(ts) in self.metrics_pending_ts
        }
        self.blocked_hosts = {
            str(host): dict(info)
            for host, info in self.blocked_hosts.items()
            if isinstance(info, dict)
            and int(info.get('until_ms', 0)) > int(now_ms)
        }
        self.funding_skipped = self.funding_skipped[-100:]

    def to_payload(self) -> dict:
        self.normalize()
        return {
            'schema_version': SCHEMA_VERSION,
            'initialized_at_ms': self.initialized_at_ms,
            'updated_at_ms': self.updated_at_ms,
            'history_cutoff_T_abs': self.history_cutoff_T_abs,
            'funding_rates': [[int(ts), float(self.funding_rates[ts])]
                              for ts in sorted(self.funding_rates)],
            'metrics_raw': [
                [int(ts)] + [
                    (None if value is None else float(value))
                    for value in self.metrics_raw[ts]
                ] for ts in sorted(self.metrics_raw)
            ],
            'spot_rows': [
                [int(ts), (None if self.spot_rows[ts] is None
                           else float(self.spot_rows[ts]))]
                for ts in sorted(self.spot_rows)
            ],
            'coinbase_rows': [
                [int(ts), (None if self.coinbase_rows[ts] is None
                           else float(self.coinbase_rows[ts]))]
                for ts in sorted(self.coinbase_rows)
            ],
            'feature_histories': {
                comp: [[int(stamp), float(value)]
                       for stamp, value in self.feature_histories[comp]]
                for comp in ('C2', 'C3', 'C4')
            },
            'daily_bars': [
                [int(day), float(bar[0]), float(bar[1]), float(bar[2]),
                 float(bar[3])]
                for day, bar in sorted(self.daily_bars.items())
            ],
            'daily_marks': [[int(day), float(mark)]
                            for day, mark in sorted(self.daily_marks.items())],
            'recent_1m_opens': [[int(ts), float(self.recent_opens[ts])]
                                for ts in sorted(self.recent_opens)],
            'metrics_through_ms': self.metrics_through_ms,
            'spot_through_ms': self.spot_through_ms,
            'coinbase_through_ms': self.coinbase_through_ms,
            'funding_through_ms': self.funding_through_ms,
            'kline_through_ms': self.kline_through_ms,
            'gaps': {key: merge_intervals(value)
                     for key, value in sorted(self.gaps.items())},
            'source_errors': self.source_errors,
            'last_record_seq': int(self.last_record_seq),
            'last_record_hash': str(self.last_record_hash),
            'metrics_pending_ts': sorted(
                int(ts) for ts in self.metrics_pending_ts),
            'pending_recompute': list(self.pending_recompute),
            'funding_skipped': list(self.funding_skipped),
            'metrics_pending_attempts': [
                [int(ts), int(count)]
                for ts, count in sorted(self.metrics_pending_attempts.items())
            ],
            'permanent_missing': [
                [str(comp), int(T_abs)]
                for comp, T_abs in sorted(self.permanent_missing)
            ],
            'blocked_hosts': {
                str(host): dict(info)
                for host, info in sorted(self.blocked_hosts.items())
            },
        }

    def save(self, state_dir: Path) -> None:
        state_dir = Path(state_dir)
        state_dir.mkdir(parents=True, exist_ok=True)
        payload = self.to_payload()
        temp = state_dir / f'.history.json.tmp.{os.getpid()}'
        data = json.dumps(payload, sort_keys=True, separators=(',', ':'),
                          ensure_ascii=False, allow_nan=False).encode('utf-8')
        with open(temp, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, state_dir / 'history.json')

    @classmethod
    def load(cls, state_dir: Path, config: LiveConfig | None = None
             ) -> 'HistoryState':
        path = Path(state_dir) / 'history.json'
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HistoryError(f'cannot load history {path}: {exc}') from None
        if not isinstance(payload, dict) or payload.get('schema_version') != \
                SCHEMA_VERSION:
            raise HistoryError(f'unexpected history schema: {path}')
        try:
            state = cls(config)
            state.initialized_at_ms = payload.get('initialized_at_ms')
            state.updated_at_ms = payload.get('updated_at_ms')
            state.history_cutoff_T_abs = payload.get('history_cutoff_T_abs')
            state.funding_rates = {
                int(row[0]): float(row[1])
                for row in payload.get('funding_rates', [])
            }
            state.metrics_raw = {
                int(row[0]): (
                    None if row[1] is None else float(row[1]),
                    None if row[2] is None else float(row[2]),
                ) for row in payload.get('metrics_raw', [])
            }
            state.spot_rows = {
                int(row[0]): (None if row[1] is None else float(row[1]))
                for row in payload.get('spot_rows', [])
            }
            state.coinbase_rows = {
                int(row[0]): (None if row[1] is None else float(row[1]))
                for row in payload.get('coinbase_rows', [])
            }
            histories = payload.get('feature_histories', {})
            for comp in ('C2', 'C3', 'C4'):
                state.feature_histories[comp] = deque(
                    dedupe_history(histories.get(comp, [])))
            state.daily_bars = {
                int(row[0]): (float(row[1]), float(row[2]), float(row[3]),
                              float(row[4]))
                for row in payload.get('daily_bars', [])
            }
            state.daily_marks = {
                int(row[0]): float(row[1])
                for row in payload.get('daily_marks', [])
            }
            state.recent_opens = {
                int(row[0]): float(row[1])
                for row in payload.get('recent_1m_opens', [])
            }
            state.metrics_through_ms = payload.get('metrics_through_ms')
            state.spot_through_ms = payload.get('spot_through_ms')
            state.coinbase_through_ms = payload.get('coinbase_through_ms')
            state.funding_through_ms = payload.get('funding_through_ms')
            state.kline_through_ms = payload.get('kline_through_ms')
            state.gaps = {
                str(key): merge_intervals(value)
                for key, value in (payload.get('gaps') or {}).items()
            }
            state.source_errors = list(payload.get('source_errors') or [])
            state.last_record_seq = int(payload.get('last_record_seq') or 0)
            state.last_record_hash = str(
                payload.get('last_record_hash') or ('0' * 64))
            state.metrics_pending_ts = {
                int(ts) for ts in (payload.get('metrics_pending_ts') or [])
            }
            state.pending_recompute = [
                dict(item) for item in (payload.get('pending_recompute') or [])
                if isinstance(item, dict)
            ]
            state.funding_skipped = list(
                payload.get('funding_skipped') or [])
            state.metrics_pending_attempts = {
                int(row[0]): int(row[1])
                for row in (payload.get('metrics_pending_attempts') or [])
                if isinstance(row, (list, tuple)) and len(row) >= 2
            }
            state.permanent_missing = {
                (str(row[0]), int(row[1]))
                for row in (payload.get('permanent_missing') or [])
                if isinstance(row, (list, tuple)) and len(row) >= 2
            }
            state.blocked_hosts = {
                str(host): dict(info)
                for host, info in (payload.get('blocked_hosts') or {}).items()
                if isinstance(info, dict)
            }
            state.normalize()
            return state
        except (TypeError, ValueError, IndexError) as exc:
            raise HistoryError(f'malformed history {path}: {exc}') from None


__all__ = ['HistoryState', 'SCHEMA_VERSION', 'dedupe_history',
           'merge_intervals']
