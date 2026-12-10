"""Non-blocking local aggTrade tape, independent of Data Vision files.

The current tape client publishes no first_trade_id or last_trade_id; those
columns are nullable until that source supplies them. A segment is visible only
after its complete parquet file has been atomically installed.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import queue
import threading
import time
import uuid

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

_LOG = logging.getLogger(__name__)
_SCHEMA = pa.schema([
    ('agg_trade_id', pa.int64()), ('price', pa.float64()),
    ('quantity', pa.float64()), ('first_trade_id', pa.int64()),
    ('last_trade_id', pa.int64()), ('timestamp', pa.int64()),
    ('is_buyer_maker', pa.bool_()),
])


def _day(row):
    return datetime.fromtimestamp(int(row['timestamp']) / 1000, timezone.utc).date().isoformat()


class TapeRecorder:
    def __init__(self, root_dir, *, flush_rows=50_000, flush_seconds=30,
                 max_queue=500_000, clock=time.monotonic):
        if flush_rows <= 0 or flush_seconds <= 0 or max_queue <= 0:
            raise ValueError('flush limits and queue capacity must be positive')
        self.root = Path(root_dir)
        self._flush_rows = flush_rows
        self._flush_seconds = flush_seconds
        self._clock = clock
        self._queue = queue.Queue(maxsize=max_queue)
        self._lock = threading.Lock()
        self._incomplete = set()
        self._overflow = 0
        self._rows = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name='aggtrade-recorder', daemon=True)
        self._thread.start()

    def record(self, row_dict):
        try:
            row = dict(row_dict)
            day = _day(row)
            with self._lock:
                if self._stop.is_set():
                    self._incomplete.add(day)
                    return
                try:
                    self._queue.put_nowait(row)
                except queue.Full:
                    self._incomplete.add(day)
                    self._overflow += 1
                    _LOG.error('aggTrade tape queue overflow for %s', day)
        except Exception:
            _LOG.exception('Invalid aggTrade tape row; recording incomplete')
            with self._lock:
                self._incomplete.add('unknown')

    def _flush(self, day, rows):
        if not rows:
            return
        try:
            directory = self.root / day
            directory.mkdir(parents=True, exist_ok=True)
            destination = directory / f"seg-{int(rows[0]['agg_trade_id'])}-{int(rows[-1]['agg_trade_id'])}.parquet"
            if destination.exists():
                raise FileExistsError(destination)
            temporary = directory / f'.{uuid.uuid4().hex}.tmp'
            pq.write_table(pa.Table.from_pylist(rows, schema=_SCHEMA), temporary)
            os.replace(temporary, destination)
            with self._lock:
                self._rows[day] = self._rows.get(day, 0) + len(rows)
        except Exception:
            with self._lock:
                self._incomplete.add(day)
            _LOG.exception('Failed to flush aggTrade tape for %s', day)

    def _run(self):
        buffers = {}
        last_flush = self._clock()
        while not self._stop.is_set() or not self._queue.empty():
            try:
                row = self._queue.get(timeout=min(self._flush_seconds, .1))
                day = _day(row)
                # Flush earlier days before accepting the next day's first row.
                for old in list(buffers):
                    if old != day:
                        self._flush(old, buffers.pop(old))
                batch = buffers.setdefault(day, [])
                batch.append(row)
                if len(batch) >= self._flush_rows:
                    self._flush(day, buffers.pop(day))
                    last_flush = self._clock()
            except queue.Empty:
                pass
            if self._clock() - last_flush >= self._flush_seconds:
                for day, batch in buffers.items():
                    self._flush(day, batch)
                buffers.clear()
                last_flush = self._clock()
        for day, batch in buffers.items():
            self._flush(day, batch)

    def stop(self):
        with self._lock:
            self._stop.set()
        self._thread.join()

    def _segments(self, day):
        # Only installed segments are candidates; temporary files are ignored.
        segments = []
        for path in (self.root / day).glob('seg-*-*.parquet'):
            try:
                _, first, last = path.stem.split('-')
                segments.append((int(first), int(last), path))
            except ValueError:
                continue
        return sorted(segments)

    def first_id(self, day):
        segments = self._segments(day)
        return segments[0][0] if segments else None

    def read_contiguous(self, day, from_id):
        tables = []
        expected = int(from_id)
        for first, last, path in self._segments(day):
            if last < expected:
                continue
            if first > expected:
                break
            table = pq.read_table(path)
            n = table.num_rows
            if n == 0:
                continue
            id_col = table.column('agg_trade_id')
            if id_col.null_count > 0:
                raise ValueError(f'agg_trade_id contains null values in {path}')
            ids = id_col.to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
            pos = 0
            stopped = False
            while pos < n:
                tail = ids[pos:]
                ge = tail >= expected
                if not ge.any():
                    break
                start = pos + int(np.argmax(ge))
                if ids[start] != expected:
                    stopped = True
                    break
                run = ids[start:]
                if len(run) == 1:
                    tables.append(table.slice(start, 1))
                    expected += 1
                    break
                diffs = np.diff(run)
                non_step = diffs != 1
                if not non_step.any():
                    tables.append(table.slice(start, len(run)))
                    expected += len(run)
                    break
                run_len = int(np.argmax(non_step)) + 1
                tables.append(table.slice(start, run_len))
                expected += run_len
                next_pos = start + run_len
                if ids[next_pos] > expected:
                    stopped = True
                    break
                pos = next_pos
            if stopped:
                break
        if not tables:
            return pd.DataFrame(columns=_SCHEMA.names)
        combined = tables[0] if len(tables) == 1 else pa.concat_tables(tables, promote_options='permissive')
        frame = combined.to_pandas()
        if list(frame.columns) != _SCHEMA.names:
            frame = frame.reindex(columns=_SCHEMA.names)
        return frame

    def state(self):
        today = datetime.now(timezone.utc).date().isoformat()
        with self._lock:
            return {'days': sorted(self._rows), 'rows_today': self._rows.get(today, 0),
                    'queue_depth': self._queue.qsize(),
                    'incomplete_days': sorted(self._incomplete), 'overflow_count': self._overflow}
