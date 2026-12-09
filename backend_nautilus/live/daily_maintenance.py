"""Hourly, isolated maintenance of closed-day trades and warm checkpoints."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


async def _download(root, day):
    from backend.backtest.data_downloader import DataDownloader
    await DataDownloader(data_dir=str(root), symbol='BTCUSDT').download_agg_trades(day, day)


def _latest(state_dir):
    from backend_nautilus.live import warm_checkpoint
    _, manifest = warm_checkpoint.load_latest(state_dir, warm_checkpoint._identity())
    return {'day': manifest['end_day'], 'id': manifest['last_trade_id']}


class DailyMaintenance:
    def __init__(self, data_dir, state_dir, *, download=_download, latest=None, extend=None, today=None, interval=3600):
        self.data_dir, self.state_dir = Path(data_dir), Path(state_dir)
        self.download = download
        self.latest = latest or (lambda: _latest(self.state_dir))
        if extend is None:
            from backend_nautilus.live.warm_checkpoint import extend as checkpoint_extend
            extend = lambda: checkpoint_extend(self.data_dir, self.state_dir)
        self.extend = extend
        self.today = today or (lambda: datetime.now(timezone.utc).date())
        self._lock = threading.Lock()
        self._state = {'last_downloaded_day': None, 'checkpoint_day': None, 'pending_days': [], 'last_error': None,
                       'tape_vs_datavision': {}, 'retained': [], 'removed': [], 'tape_removed_days': []}
        self._stop = threading.Event()
        self._pass_lock = threading.Lock()
        self.interval = interval
        self.thread = threading.Thread(target=self._loop, name='daily-maintenance', daemon=True)

    def health(self):
        with self._lock:
            return {**self._state, 'pending_days': list(self._state['pending_days']),
                    'retained': list(self._state['retained']), 'removed': list(self._state['removed']),
                    'tape_removed_days': list(self._state['tape_removed_days']),
                    'tape_vs_datavision': {day: dict(result) for day, result in self._state['tape_vs_datavision'].items()}}

    def _set(self, **values):
        with self._lock:
            self._state.update(values)

    def start(self):
        self.thread.start()

    def stop(self):
        self._stop.set()

    def download_before_startup(self, timeout=600):
        logger = logging.getLogger(__name__)
        logger.info('Starting closed-day downloads (budget %.1fs)', timeout)
        deadline = time.monotonic() + timeout
        worker = threading.Thread(target=lambda: self.run_once(downloads_only=True, deadline=deadline),
                                  name='startup-downloads', daemon=True)
        worker.start()
        worker.join(timeout=max(0, timeout))
        if worker.is_alive():
            logger.warning('Startup download budget exhausted; warm preparation will evaluate the remaining gap')
        else:
            logger.info('Startup download pass finished: %s', self.health())

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:
                logging.getLogger(__name__).exception('Unexpected maintenance failure')
            if self._stop.wait(self.interval):
                break

    def run_once(self, *, downloads_only=False, deadline=None):
        if not self._pass_lock.acquire(blocking=False):
            return
        try:
            self._run_pass(downloads_only, deadline)
        finally:
            self._pass_lock.release()

    def _compare_tape(self, day, target):
        import pandas as pd
        import pyarrow.parquet as pq
        from backend_nautilus.live.tape_recorder import TapeRecorder

        root = self.data_dir / 'btcusdt' / 'aggTrades_tape'
        coverage = {'first_id': None, 'last_id': None, 'rows_compared': 0,
                    'dv_rows': pq.ParquetFile(target).metadata.num_rows}
        recorder = TapeRecorder(root)
        try:
            first = recorder.first_id(day)
            if first is None:
                return {'status': 'unavailable', 'coverage': coverage}
            tape = recorder.read_contiguous(day, first)
        finally:
            recorder.stop()
        if tape.empty:
            return {'status': 'unavailable', 'coverage': coverage}
        data = pd.read_parquet(target).set_index('agg_trade_id')
        fields = ('price', 'quantity', 'first_trade_id', 'last_trade_id', 'timestamp', 'is_buyer_maker')
        for row in tape.to_dict('records'):
            trade_id = int(row['agg_trade_id'])
            if coverage['first_id'] is None:
                coverage['first_id'] = trade_id
            coverage['last_id'] = trade_id
            coverage['rows_compared'] += 1
            if trade_id not in data.index:
                return {'status': 'mismatch', 'id': trade_id, 'field': 'agg_trade_id', 'coverage': coverage}
            actual = data.loc[trade_id]
            for field in fields:
                if field in ('first_trade_id', 'last_trade_id') and (field not in data.columns or pd.isna(row[field]) or pd.isna(actual[field])):
                    continue
                if field not in data.columns or row[field] != actual[field]:
                    return {'status': 'mismatch', 'id': trade_id, 'field': field, 'coverage': coverage}
        return {'status': 'match', 'coverage': coverage}

    def _compare_day(self, day, target):
        try:
            result = self._compare_tape(day, target)
        except Exception:
            logging.getLogger(__name__).exception('Tape comparison unavailable for %s', day)
            result = {'status': 'unavailable', 'coverage': {'first_id': None, 'last_id': None,
                                                            'rows_compared': 0, 'dv_rows': None}}
        if result['status'] == 'mismatch':
            logging.getLogger(__name__).warning('Tape/Data Vision mismatch %s id=%s field=%s', day, result['id'], result['field'])
        return result

    def _prune_tape(self, checkpoint_day, yesterday, folder, comparisons):
        root = self.data_dir / 'btcusdt' / 'aggTrades_tape'
        if not root.is_dir():
            return
        days = []
        for path in root.iterdir():
            if path.is_symlink() or not path.is_dir():
                continue
            try:
                day = date.fromisoformat(path.name)
            except ValueError:
                continue
            if day.isoformat() == path.name:
                days.append((day, path))
        days.sort()
        candidates = []
        for day, path in days[:-2]:
            target = folder / (path.name + '.parquet')
            if day >= yesterday or day >= checkpoint_day or not target.is_file():
                continue
            result = comparisons.get(path.name)
            if result is None:
                result = self._compare_day(path.name, target)
                comparisons[path.name] = result
            if result['status'] == 'unavailable':
                return
            if result['status'] == 'match':
                candidates.append(path)
        for path in candidates:
            shutil.rmtree(path)
            with self._lock:
                self._state['tape_removed_days'].append(path.name)

    def _run_pass(self, downloads_only, deadline):
        self._set(tape_removed_days=[])
        try:
            from backend_nautilus.live.warm_checkpoint import _day
            checkpoint = self.latest()
            current = date.fromisoformat(checkpoint['day']) + timedelta(days=1)
            yesterday = self.today() - timedelta(days=1)
            pending = [(current + timedelta(days=i)).isoformat() for i in range(max(0, (yesterday-current).days+1))]
            self._set(checkpoint_day=checkpoint['day'], pending_days=pending, last_error=None)
            folder = self.data_dir / 'btcusdt' / 'aggTrades'
            folder.mkdir(parents=True, exist_ok=True)
            for day in pending:
                if self._stop.is_set() or (deadline is not None and time.monotonic() >= deadline):
                    break
                target = folder / (day + '.parquet')
                if not target.exists():
                    with tempfile.TemporaryDirectory(prefix='daily-trades-', dir=folder) as temp:
                        root = Path(temp)
                        asyncio.run(self.download(root, day))
                        source = root / 'btcusdt' / 'aggTrades' / target.name
                        if deadline is not None and time.monotonic() >= deadline:
                            break
                        if not source.exists():
                            self._set(last_error=f'{day}: download unavailable; retry next hour')
                            break
                        try:
                            os.link(source, target)  # Atomic create, never replace an existing day.
                            self._set(last_downloaded_day=day)
                        except FileExistsError:
                            pass
                if day < (yesterday - timedelta(days=6)).isoformat():
                    self._compare_day(day, target)
                if downloads_only:
                    continue
                _day(self.data_dir, 'BTCUSDT', day, checkpoint['id'])
                retention = self.extend()
                if retention is not None:
                    self._set(retained=retention['retained'], removed=retention['removed'])
                checkpoint = self.latest()
                if checkpoint['day'] != day:
                    raise ValueError(f'{day}: checkpoint did not advance')
                self._set(checkpoint_day=day, pending_days=pending[pending.index(day)+1:])
            comparisons = {}
            for offset in range(7):
                day = (yesterday - timedelta(days=offset)).isoformat()
                target = folder / (day + '.parquet')
                if not target.exists():
                    continue
                comparisons[day] = self._compare_day(day, target)
            if (not downloads_only and not self._stop.is_set() and
                    (deadline is None or time.monotonic() < deadline) and
                    self.health()['last_error'] is None and not self.health()['pending_days']):
                self._prune_tape(date.fromisoformat(checkpoint['day']), yesterday, folder, comparisons)
            self._set(tape_vs_datavision=comparisons)
        except Exception as exc:
            logging.getLogger(__name__).exception('Daily maintenance failed')
            self._set(last_error=f'{type(exc).__name__}: {exc}')
