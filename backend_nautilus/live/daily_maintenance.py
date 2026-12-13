"""Hourly, isolated maintenance of closed-day trades and warm checkpoints."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


def _copy_comparison_result(result):
    copied = dict(result)
    if isinstance(copied.get('coverage'), dict):
        copied['coverage'] = dict(copied['coverage'])
    return copied


def _isna_mask(values, np_module, pd_module):
    if isinstance(values, np_module.ndarray):
        kind = values.dtype.kind
        if kind in ('i', 'u', 'b'):
            return None
        if kind == 'f':
            return np_module.isnan(values)
    return np_module.asarray(pd_module.isna(values), dtype=bool)


def _column_mismatch_mask(left_arr, right_arr, *, skip_na, np_module, pd_module):
    left_na = _isna_mask(left_arr, np_module, pd_module)
    right_na = _isna_mask(right_arr, np_module, pd_module)
    if left_na is None and right_na is None:
        return np_module.asarray(left_arr != right_arr, dtype=bool)
    if left_na is None:
        any_na = right_na
    elif right_na is None:
        any_na = left_na
    else:
        any_na = left_na | right_na
    if not any_na.any():
        return np_module.asarray(left_arr != right_arr, dtype=bool)
    valid = ~any_na
    if skip_na:
        mismatch = np_module.zeros(len(left_arr), dtype=bool)
    else:
        mismatch = any_na.copy()
    if valid.any():
        mismatch[valid] = np_module.asarray(left_arr[valid] != right_arr[valid], dtype=bool)
    return mismatch


def _terminate_process(proc):
    try:
        proc.terminate()
        proc.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    except OSError:
        return
    try:
        proc.kill()
        proc.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _extend_in_subprocess(data_dir, state_dir, *, stop_event=None, keep=2, poll_interval=0.5, on_proc=None):
    if stop_event is not None and stop_event.is_set():
        raise RuntimeError('warm checkpoint extend aborted due to stop signal')
    data_dir = Path(os.path.abspath(data_dir))
    state_dir = Path(os.path.abspath(state_dir))
    repo_root = str(Path(__file__).resolve().parents[2])
    norm_root = os.path.normcase(os.path.normpath(repo_root))
    env = os.environ.copy()
    existing_pp = env.get('PYTHONPATH', '')
    pp_parts = [
        part for part in existing_pp.split(os.pathsep)
        if part and os.path.normcase(os.path.normpath(part)) != norm_root
    ]
    env['PYTHONPATH'] = os.pathsep.join([repo_root, *pp_parts])
    with tempfile.TemporaryDirectory(prefix='warm-extend-', ignore_cleanup_errors=True) as temp_dir:
        temp_path = Path(temp_dir)
        result_path = temp_path / 'result.json'
        stdout_path = temp_path / 'stdout.log'
        stderr_path = temp_path / 'stderr.log'
        cmd = [
            sys.executable, '-m', 'backend_nautilus.live.warm_checkpoint',
            '--extend',
            '--data-dir', str(data_dir),
            '--out-dir', str(state_dir),
            '--keep', str(keep),
            '--result-file', str(result_path),
        ]
        popen_kwargs = {}
        if os.name == 'nt':
            popen_kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
        with stdout_path.open('wb') as stdout_file, stderr_path.open('wb') as stderr_file:
            proc = subprocess.Popen(
                cmd,
                cwd=repo_root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                **popen_kwargs,
            )
            try:
                if on_proc is not None:
                    on_proc(proc)
                while True:
                    rc = proc.poll()
                    if rc is not None:
                        break
                    if stop_event is not None:
                        if stop_event.wait(poll_interval):
                            if proc.poll() is None:
                                _terminate_process(proc)
                            raise RuntimeError('warm checkpoint extend aborted due to stop signal')
                    else:
                        time.sleep(poll_interval)
            except BaseException:
                if proc.poll() is None:
                    _terminate_process(proc)
                raise
            finally:
                if on_proc is not None:
                    on_proc(None)
        if rc != 0:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError('warm checkpoint extend aborted due to stop signal')
            stderr_text = stderr_path.read_text(encoding='utf-8', errors='replace').strip()
            tail = '\n'.join(stderr_text.splitlines()[-20:]) if stderr_text else '(no stderr)'
            raise RuntimeError(f'warm checkpoint extend subprocess exited with code {rc}: {tail}')
        if not result_path.is_file():
            raise RuntimeError('warm checkpoint extend subprocess did not produce a result file')
        return json.loads(result_path.read_text(encoding='utf-8'))


async def _download(root, day):
    from backend.backtest.data_downloader import DataDownloader
    await DataDownloader(data_dir=str(root), symbol='BTCUSDT').download_agg_trades(day, day)


def _latest(state_dir):
    from backend_nautilus.live import warm_checkpoint
    _, manifest = warm_checkpoint.load_latest(state_dir, warm_checkpoint._identity())
    return {'day': manifest['end_day'], 'id': manifest['last_trade_id']}


class DailyMaintenance:
    def __init__(self, data_dir, state_dir, *, download=_download, latest=None, extend=None, today=None, interval=3600):
        self.data_dir = Path(os.path.abspath(data_dir))
        self.state_dir = Path(os.path.abspath(state_dir))
        self.download = download
        self.latest = latest or (lambda: _latest(self.state_dir))
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._active_proc = None
        self._uses_subprocess_extend = extend is None
        if extend is None:
            extend = lambda: _extend_in_subprocess(
                self.data_dir, self.state_dir, stop_event=self._stop, on_proc=self._set_active_proc
            )
        self.extend = extend
        self.today = today or (lambda: datetime.now(timezone.utc).date())
        self._state = {'last_downloaded_day': None, 'checkpoint_day': None, 'pending_days': [], 'last_error': None,
                       'tape_vs_datavision': {}, 'retained': [], 'removed': [], 'tape_removed_days': []}
        self._pass_lock = threading.Lock()
        self._comparison_cache = {}
        self.interval = interval
        self.thread = threading.Thread(target=self._loop, name='daily-maintenance', daemon=True)

    def _set_active_proc(self, proc):
        should_terminate = False
        with self._lock:
            self._active_proc = proc
            if proc is not None and self._stop.is_set():
                should_terminate = True
        if should_terminate and proc.poll() is None:
            _terminate_process(proc)

    def health(self):
        with self._lock:
            return {**self._state, 'pending_days': list(self._state['pending_days']),
                    'retained': list(self._state['retained']), 'removed': list(self._state['removed']),
                    'tape_removed_days': list(self._state['tape_removed_days']),
                    'tape_vs_datavision': {day: _copy_comparison_result(result)
                                           for day, result in self._state['tape_vs_datavision'].items()}}

    def _set(self, **values):
        with self._lock:
            self._state.update(values)

    def start(self):
        self.thread.start()

    def stop(self):
        with self._lock:
            self._stop.set()
            proc = self._active_proc
        if proc is not None and proc.poll() is None:
            _terminate_process(proc)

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

    def _compare_fingerprint(self, day, target):
        try:
            target_stat = Path(target).stat()
        except OSError:
            return None
        day_dir = self.data_dir / 'btcusdt' / 'aggTrades_tape' / day
        segments = []
        if day_dir.is_dir():
            for path in sorted(day_dir.glob('seg-*-*.parquet')):
                try:
                    st = path.stat()
                except OSError:
                    return None
                segments.append((path.name, st.st_size, st.st_mtime_ns))
        return ((target_stat.st_size, target_stat.st_mtime_ns), tuple(segments))

    def _compare_tape(self, day, target):
        import numpy as np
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
        data = pd.read_parquet(target)
        if pd.isna(data['agg_trade_id']).any():
            raise ValueError('Null agg_trade_id in Data Vision parquet')
        tape_ids = tape['agg_trade_id'].to_numpy(dtype=np.int64, copy=False)
        dv_ids = data['agg_trade_id'].to_numpy(dtype=np.int64, copy=False)
        if dv_ids.size == 0:
            pos = np.full(len(tape_ids), -1, dtype=np.intp)
        elif dv_ids.size == 1 or bool(np.all(np.diff(dv_ids) > 0)):
            idx = np.searchsorted(dv_ids, tape_ids)
            in_bounds = idx < dv_ids.size
            found = np.zeros(len(tape_ids), dtype=bool)
            found[in_bounds] = dv_ids[idx[in_bounds]] == tape_ids[in_bounds]
            pos = np.where(found, idx, -1)
        else:
            dv_index = pd.Index(dv_ids)
            if not dv_index.is_unique:
                raise ValueError('Duplicate agg_trade_id in Data Vision parquet')
            pos = dv_index.get_indexer(tape_ids)

        best_idx = None
        best_field = None
        missing_mask = pos < 0
        if missing_mask.any():
            best_idx = int(np.argmax(missing_mask))
            best_field = 'agg_trade_id'

        limit = len(tape_ids) if best_idx is None else best_idx
        fields = ('price', 'quantity', 'first_trade_id', 'last_trade_id', 'timestamp', 'is_buyer_maker')
        optional_fields = {'first_trade_id', 'last_trade_id'}
        if limit > 0:
            pos_prefix = pos[:limit]
            contiguous_slice = (
                limit == 1
                or (pos_prefix[-1] - pos_prefix[0] == limit - 1 and bool(np.all(np.diff(pos_prefix) == 1)))
            )
            slice_start = int(pos_prefix[0]) if contiguous_slice else 0
            for field in fields:
                if limit == 0:
                    break
                is_optional = field in optional_fields
                if field not in data.columns:
                    if is_optional:
                        continue
                    best_idx = 0
                    best_field = field
                    limit = 0
                    break
                left_arr = tape[field].to_numpy()[:limit]
                right_col = data[field].to_numpy()
                if contiguous_slice:
                    right_arr = right_col[slice_start:slice_start + limit]
                else:
                    right_arr = right_col[pos[:limit]]
                mismatch = _column_mismatch_mask(
                    left_arr, right_arr, skip_na=is_optional, np_module=np, pd_module=pd
                )
                if mismatch.any():
                    idx_hit = int(np.argmax(mismatch))
                    best_idx = idx_hit
                    best_field = field
                    limit = idx_hit

        if best_idx is not None:
            coverage['first_id'] = int(tape_ids[0])
            coverage['last_id'] = int(tape_ids[best_idx])
            coverage['rows_compared'] = int(best_idx + 1)
            return {'status': 'mismatch', 'id': int(tape_ids[best_idx]), 'field': best_field, 'coverage': coverage}

        coverage['first_id'] = int(tape_ids[0])
        coverage['last_id'] = int(tape_ids[-1])
        coverage['rows_compared'] = int(len(tape_ids))
        return {'status': 'match', 'coverage': coverage}

    def _compare_day(self, day, target):
        fingerprint = self._compare_fingerprint(day, target)
        if fingerprint is not None:
            cached = self._comparison_cache.get(day)
            if cached is not None and cached[0] == fingerprint:
                result = _copy_comparison_result(cached[1])
                if result['status'] == 'mismatch':
                    logging.getLogger(__name__).warning('Tape/Data Vision mismatch %s id=%s field=%s', day, result['id'], result['field'])
                return result
        try:
            result = self._compare_tape(day, target)
        except Exception:
            self._comparison_cache.pop(day, None)
            logging.getLogger(__name__).exception('Tape comparison unavailable for %s', day)
            result = {'status': 'unavailable', 'coverage': {'first_id': None, 'last_id': None,
                                                            'rows_compared': 0, 'dv_rows': None}}
        else:
            coverage = result.get('coverage')
            if fingerprint is not None and not (isinstance(coverage, dict) and coverage.get('dv_rows') is None):
                self._comparison_cache[day] = (fingerprint, _copy_comparison_result(result))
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
            self._comparison_cache.pop(path.name, None)
            with self._lock:
                self._state['tape_removed_days'].append(path.name)

    def _run_pass(self, downloads_only, deadline):
        self._set(tape_removed_days=[])
        try:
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
                if not self._uses_subprocess_extend:
                    from backend_nautilus.live.warm_checkpoint import _day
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
            for cached_day in list(self._comparison_cache):
                if cached_day not in comparisons:
                    self._comparison_cache.pop(cached_day, None)
            self._set(tape_vs_datavision=comparisons)
        except Exception as exc:
            logging.getLogger(__name__).exception('Daily maintenance failed')
            self._set(last_error=f'{type(exc).__name__}: {exc}')
