"""Pure comparison primitives for lookahead audits."""

from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Iterable

_FEEDS = {'aggTrades': 'timestamp', 'oi_history': 'timestamp',
          'liquidations': 'timestamp', 'net_positions': 'timestamp',
          'klines_1m': 'open_time', 'depth_snapshots': 'timestamp'}
_ROOT = Path(__file__).resolve().parents[2]
_DISCLAIMER = 'Evidence, not proof of absence of lookahead or leakage.'


def compare_entries(
    baseline: Iterable[tuple[int, str]],
    clipped: Iterable[tuple[int, str]],
    cutoff: int,
) -> dict | None:
    """Return the first differing timestamp strictly before cutoff, if any."""
    expected = Counter((timestamp, side) for timestamp, side in baseline if timestamp < cutoff)
    observed = Counter((timestamp, side) for timestamp, side in clipped if timestamp < cutoff)
    for timestamp in sorted({t for t, _ in expected.keys() | observed.keys()}):
        left = sorted(side for (t, side), count in expected.items() if t == timestamp for _ in range(count))
        right = sorted(side for (t, side), count in observed.items() if t == timestamp for _ in range(count))
        if left != right:
            return {"cutoff": cutoff, "timestamp": timestamp, "expected": left, "observed": right}
    return None


def clip_inputs(source: Path, destination: Path, cutoff: int | None, *, start: date | None = None, end: date | None = None) -> None:
    """Copy supported Replay feeds into an isolated directory, clipping at T in UTC ms."""
    import pandas as pd

    source, destination = Path(source).resolve(), Path(destination).resolve()
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError('source and destination must be disjoint')
    if destination.exists():
        raise ValueError('destination must not already exist')
    symbol = source / 'btcusdt'
    if not symbol.is_dir():
        raise ValueError('data directory must contain btcusdt')
    destination.mkdir(parents=True)
    for feed in sorted(symbol.iterdir()):
        if feed.is_symlink():
            raise ValueError(f'symlink input not supported: {feed}')
        if feed.name == 'funding_rate':
            continue  # funding settlement is explicitly disabled for every run
        if not feed.is_dir() or feed.name not in _FEEDS:
            raise ValueError(f'unsupported input: {feed}')
        for path in sorted(feed.iterdir()):
            if path.is_symlink() or not path.is_file() or path.suffix != '.parquet':
                raise ValueError(f'unsupported input: {path}')
            try:
                day = date.fromisoformat(path.stem)
                if day.isoformat() != path.stem:
                    raise ValueError
            except ValueError:
                raise ValueError(f'unsupported input: {path}') from None
            if (start is not None and day < start) or (end is not None and day > end):
                continue
            target = destination / 'btcusdt' / feed.name / path.name
            target.parent.mkdir(parents=True, exist_ok=True)
            if cutoff is None:
                shutil.copyfile(path, target)
                continue
            frame = pd.read_parquet(path)
            column = _FEEDS[feed.name]
            if column not in frame:
                raise ValueError(f'missing {column}: {path}')
            mask = frame[column] < cutoff
            if feed.name == 'klines_1m':
                # A candle opening before T may contain prices from after T.
                candle_end = frame['close_time'] if 'close_time' in frame else frame[column] + 59_999
                mask &= candle_end < cutoff
            frame.loc[mask].to_parquet(target, index=False)


def run_replay(strategy: Path, start: str, end: str, data_dir: Path, output: Path) -> None:
    """Run the existing fresh replay in an isolated working directory."""
    cmd = [sys.executable, '-B', str(_ROOT / 'scripts/run_backtest_nautilus.py'),
           '--strategy', strategy.stem, '--strategies-dir', str(strategy.parent),
           '--from', start, '--to', end, '--data-dir', str(data_dir),
           '--output', str(output), '--no-funding-settlement']
    env = os.environ.copy()
    # Never publish a child receipt into an unrelated parent Replay's artifact directory.
    env.pop('RTB_FRESH_ARTIFACT_DIR', None)
    env.pop('RTB_FRESH_GENERATION_ID', None)
    result = subprocess.run(cmd, cwd=str(output.parent), capture_output=True, text=True, env=env)
    if result.returncode:
        raise ValueError(f'replay failed ({result.returncode}): {result.stderr}\n{result.stdout}')


def _signals(output: Path) -> list[tuple[int, str]]:
    metrics = json.loads((output / 'metrics.json').read_text(encoding='utf-8'))
    receipt = metrics['entry_signal_observations']
    observations = receipt['observations']
    if not isinstance(observations, list) or receipt['count'] != len(observations):
        raise ValueError('invalid entry signal observations')
    entries = []
    for item in observations:
        timestamp, side = item['timestamp_ms'], item['side']
        if isinstance(timestamp, bool) or not isinstance(timestamp, int) or side not in ('LONG', 'SHORT'):
            raise ValueError('invalid entry signal observation')
        entries.append((timestamp, side))
    return entries


def audit(strategy: Path, start: str, end: str, data_dir: Path, cutoffs: int, *, runner=None) -> dict:
    """Compare fresh replay entry signals against deterministic truncated replays."""
    strategy, data_dir = Path(strategy).resolve(), Path(data_dir).resolve()
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if last < first or cutoffs < 1 or not strategy.is_file() or not data_dir.is_dir():
        raise ValueError('invalid strategy, data directory, date range, or cutoffs')
    begin = int(datetime.combine(first, datetime.min.time(), timezone.utc).timestamp() * 1000)
    finish = int(datetime.combine(last + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp() * 1000)
    import pandas as pd

    # A capture may cover only a small part of the calendar window. Calendar
    # cutoffs can precede its first trade and produce an unusable empty replay.
    first_tick, last_tick = None, None
    for offset in range((last - first).days + 1):
        day = (first + timedelta(days=offset)).isoformat()
        path = data_dir / 'btcusdt' / 'aggTrades' / f'{day}.parquet'
        if not path.is_file():
            raise ValueError(f'missing aggTrades for {day}')
        timestamps = pd.read_parquet(path, columns=['timestamp'])['timestamp']
        if not pd.api.types.is_integer_dtype(timestamps.dtype) or timestamps.isna().any():
            raise ValueError(f'invalid millisecond aggTrades timestamps: {day}')
        timestamps = timestamps[(timestamps >= begin) & (timestamps < finish)]
        if not timestamps.empty:
            low, high = int(timestamps.min()), int(timestamps.max())
            first_tick = low if first_tick is None else min(first_tick, low)
            last_tick = high if last_tick is None else max(last_tick, high)
    if first_tick is None or last_tick - first_tick <= cutoffs:
        raise ValueError('not enough distinct elapsed time for requested cutoffs')
    points = [first_tick + (last_tick - first_tick) * i // (cutoffs + 1)
              for i in range(1, cutoffs + 1)]
    if len(set(points)) != cutoffs or points[0] <= first_tick:
        raise ValueError('too many cutoffs')
    runner = runner or run_replay
    with tempfile.TemporaryDirectory(prefix='lookahead-audit-') as tmp:
        root = Path(tmp)
        clip_inputs(data_dir, root / 'baseline-data', None, start=first, end=last)
        runner(strategy, start, end, root / 'baseline-data', root / 'baseline-output')
        baseline = _signals(root / 'baseline-output')
        divergences = []
        for index, cutoff in enumerate(points):
            clipped, output = root / f'data-{index}', root / f'output-{index}'
            clip_inputs(data_dir, clipped, cutoff, start=first, end=last)
            cutoff_day = datetime.fromtimestamp((cutoff - 1) / 1000, timezone.utc).date().isoformat()
            runner(strategy, start, cutoff_day, clipped, output)
            difference = compare_entries(baseline, _signals(output), cutoff)
            if difference:
                divergences.append(difference)
    return {'status': 'divergence' if divergences else 'clean', 'disclaimer': _DISCLAIMER,
            'strategy': str(strategy), 'date_from': start, 'date_to': end,
            'cutoffs_ms': points, 'baseline_signal_count': len(baseline),
            'first_divergence': divergences[0] if divergences else None}
