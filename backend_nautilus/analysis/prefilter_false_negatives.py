"""Read-only offline measurement of the Cribado financial prefilter."""
from __future__ import annotations

import json
import math
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date
from contextlib import closing
from pathlib import Path

from backend.generator.replay_approval import operator_filters_from_run_config, replay_approval, run_economics
from backend.generator.screening_priority import canonical_yaml_sha256

ROOT = Path(__file__).resolve().parents[2]


def _wilson(successes, n):
    if not n:
        return None
    z = 1.959963984540054
    p = successes / n
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return [max(0.0, center - margin), min(1.0, center + margin)]


def measure(db, sample, seed, runner, runs=None):
    """Sample persisted screening rejects and evaluate fresh runner evidence only."""
    if isinstance(sample, bool) or not isinstance(sample, int) or sample <= 0:
        raise ValueError('sample must be positive')
    path = Path(db).resolve()
    if not path.is_file():
        raise ValueError('database does not exist')
    # Even with mode=ro, SQLite creates -wal/-shm sidecars beside a WAL-mode
    # database. Read a private snapshot (main file + WAL) in system temp so
    # the source directory is never written.
    # The copy is only trusted when neither file changed while copying (a
    # concurrent write or checkpoint could tear it); otherwise fail closed.
    wal = path.with_name(path.name + '-wal')

    def _state():
        return tuple((f.stat().st_size, f.stat().st_mtime_ns) if f.is_file() else None
                     for f in (path, wal))

    with tempfile.TemporaryDirectory(prefix='prefilter-db-') as snap_dir:
        snapshot = Path(snap_dir) / path.name
        for _attempt in range(3):
            before = _state()
            shutil.copyfile(path, snapshot)
            snap_wal = snapshot.with_name(snapshot.name + '-wal')
            if snap_wal.exists():
                snap_wal.unlink()
            if wal.is_file():
                shutil.copyfile(wal, snap_wal)
            if _state() == before:
                break
        else:
            raise ValueError('database changed while copying; rerun when the generator is idle')
        with closing(sqlite3.connect(snapshot)) as conn:
            if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('database snapshot failed integrity check')
            conn.row_factory = sqlite3.Row
            rows = conn.execute('''SELECT s.id, s.run_id, s.yaml_content, s.fitness_json,
                r.config_json FROM generator_strategies s JOIN generator_runs r ON r.run_id=s.run_id
                WHERE s.result_class='SCREENING' ORDER BY s.run_id, s.id''').fetchall()
            rows = [dict(row) for row in rows]
    pool = []
    for row in rows:
        if runs is not None and row['run_id'] not in runs:
            continue
        try:
            evidence = json.loads(row['fitness_json'] or '{}')['screening_evidence']
            financial = evidence.get('financial_prefilter') or {}
            activity = evidence.get('activity_gate') or {}
            if financial.get('verdict') != 'rejected' or activity.get('verdict') == 'rejected':
                continue
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        pool.append(row)
    selected = random.Random(seed).sample(pool, min(sample, len(pool)))
    candidates, skipped = [], []
    for row in selected:
        item = {'run_id': row['run_id'], 'strategy_id': row['id']}
        try:
            content = row['yaml_content']
            if not content or not content.strip():
                raise ValueError('missing YAML')
            item['yaml_sha256'] = canonical_yaml_sha256(content)
            config = json.loads(row['config_json'])
            start, end = config.get('date_from'), config.get('date_to')
            if not start or not end:
                raise ValueError('missing window')
            if date.fromisoformat(start) > date.fromisoformat(end):
                raise ValueError('invalid window')
            economics, defaults = run_economics(config)
            capital, leverage = config.get('initial_capital'), config.get('leverage')
            if (isinstance(capital, bool) or not isinstance(capital, (int, float)) or not math.isfinite(capital) or capital <= 0
                    or isinstance(leverage, bool) or not isinstance(leverage, int) or leverage <= 0):
                raise ValueError('missing or invalid capital/leverage')
            filters = operator_filters_from_run_config(config)
            if filters is None:
                raise ValueError('missing operator filters')
            item.update(window={'date_from': start, 'date_to': end}, economics={**economics, 'initial_capital': capital, 'leverage': leverage}, economics_defaults=defaults)
            result = runner({**item, 'yaml_content': content})
            metrics = result['metrics']
            expected = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
            if (metrics.get('days_requested') != expected or metrics.get('days_covered') != expected
                    or metrics.get('days_missing') != []):
                raise ValueError('incomplete or unavailable Replay coverage')
            verdict = replay_approval(result['metrics'], result['equity_curve'], result.get('trades'), filters, start, end, result['nautilus_run_id'])
            item['replay_verdict'] = verdict
            candidates.append(item)
        except Exception as exc:
            skipped.append({**item, 'reason': str(exc) or type(exc).__name__})
    n = len(candidates)
    false_negatives = sum(x['replay_verdict']['verdict'] == 'APPROVED' for x in candidates)
    return {'population_size': len(pool), 'selected_count': len(selected), 'sample_size': n,
            'false_negatives': false_negatives, 'false_negative_rate': false_negatives / n if n else None,
            'wilson_95': _wilson(false_negatives, n), 'seed': seed,
            'candidates': candidates, 'skipped': skipped}


def replay_subprocess(candidate, data_dir):
    """Run fresh native Replay in system scratch; never use a cache flag."""
    with tempfile.TemporaryDirectory(prefix='prefilter-replay-') as scratch:
        base = Path(scratch)
        (base / 'candidate.yaml').write_text(candidate['yaml_content'], encoding='utf-8')
        output = base / 'output'
        econ, window = candidate['economics'], candidate['window']
        command = [sys.executable, '-B', str(ROOT / 'scripts/run_backtest_nautilus.py'),
                   '--strategy', 'candidate', '--strategies-dir', str(base),
                   '--from', window['date_from'], '--to', window['date_to'],
                   '--capital', str(econ['initial_capital']), '--leverage', str(econ['leverage']),
                   '--fees-pct', str(econ['fees_pct']), '--maker-fees-pct', str(econ['maker_fees_pct']),
                   '--slippage-pct', str(econ['slippage_pct']), '--data-dir', str(Path(data_dir).resolve()),
                   '--execution-mode', 'nautilus_trade_fill', '--output', str(output)]
        env = os.environ.copy()
        env.pop('RTB_FRESH_ARTIFACT_DIR', None)
        env.pop('RTB_FRESH_GENERATION_ID', None)
        proc = subprocess.run(command, cwd=base, capture_output=True, text=True, env=env)
        if proc.returncode:
            raise ValueError(f'Replay failed (exit {proc.returncode}): {proc.stderr[-1000:]}')
        def load(name):
            return json.loads((output / name).read_text(encoding='utf-8'))
        return {'metrics': load('metrics.json'), 'equity_curve': load('equity.json'),
                'trades': load('trades.json'), 'nautilus_run_id': f"offline:{candidate['run_id']}:{candidate['strategy_id']}"}
