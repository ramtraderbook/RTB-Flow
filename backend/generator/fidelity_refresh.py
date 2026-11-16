"""Actualización de evidencia bajo el Python Nautilus, independiente del servidor.

El proceso mantiene un lock del SO durante toda la suite. La evidencia temporal
se aísla también para los backtests hijos; sólo un pase verificado se publica.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import uuid

from backend.utils.reclaim_lock import reclaim_lock

ROOT = Path(__file__).resolve().parents[2]


def paths() -> tuple[Path, Path]:
    summary = Path(os.environ.get('RTB_FIDELITY_GATES_SUMMARY', ROOT / 'fidelity_gates_summary.json')).resolve()
    work = summary.parent / (summary.name + '.refresh')
    work.mkdir(parents=True, exist_ok=True)
    return summary, work


def check_evidence(path: Path) -> dict:
    from scripts.run_backtest_nautilus import get_gate_status
    evidence = get_gate_status(path)
    # The native checker supplies environment and freshness semantics. Do not
    # accept partially untested evidence even if its top-level label says passed.
    if evidence.get('untested_gates') or evidence.get('failed_gates'):
        evidence = {**evidence, 'gate_status': 'untested'}
    return evidence


def write_state(state: dict) -> dict:
    _, work = paths()
    tmp = work / (uuid.uuid4().hex + '.tmp')
    state = {**state, 'generation': uuid.uuid4().hex}
    tmp.write_text(json.dumps(state), encoding='utf-8')
    os.replace(tmp, work / 'state.json')
    return state


def _unlocked_status() -> dict:
    summary, work = paths()
    evidence = check_evidence(summary)
    if evidence.get('gate_status') == 'passed':
        return {'status': 'ready'}
    try:
        state = json.loads((work / 'state.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        state = {}
    if state.get('status') == 'running':
        return {'status': 'interrupted', 'message': 'Gate worker interrupted. Check its log and remaining processes before recovery.'}
    if state.get('status') == 'failed':
        return state
    return {'status': 'needed', 'generation': state.get('generation', 'initial'), 'message': evidence.get('warning', 'Fidelity evidence missing or not passed')}


def status() -> dict:
    _, work = paths()
    with reclaim_lock(str(work / 'refresh.lock')) as acquired:
        if not acquired:
            return {'status': 'running'}
        return _unlocked_status()


def run_suite(candidate: Path) -> int:
    env = {**os.environ, 'RTB_FIDELITY_GATES_SUMMARY': str(candidate)}
    with (candidate.parent / 'gates.log').open('w', encoding='utf-8') as log:
        result = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/run_fidelity_gates.py'), '--summary', str(candidate)],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
    return result.returncode


def refresh(generation: str | None = None) -> dict:
    summary, work = paths()
    with reclaim_lock(str(work / 'refresh.lock')) as acquired:
        if not acquired:
            return {'status': 'running'}
        current = _unlocked_status()
        if current['status'] in {'ready', 'interrupted'} or (generation is not None and generation != current.get('generation')):
            return current
        write_state({'status': 'running'})
        candidate = work / 'candidate.json'
        try:
            candidate.unlink(missing_ok=True)
            code = run_suite(candidate)
            if code != 0 or check_evidence(candidate).get('gate_status') != 'passed':
                return write_state({'status': 'failed', 'message': f'Fidelity gates failed (exit {code}). See {work.name}/gates.log; no Replay launched.'})
            os.replace(candidate, summary)
            return write_state({'status': 'ready'})
        except Exception as exc:
            return write_state({'status': 'failed', 'message': f'Fidelity refresh failed: {type(exc).__name__}. See server log.'})


def request_status(python: str, *, start: bool = False) -> dict:
    """Consulta desde el backend Legacy; la verificación usa el Python Nautilus."""
    cmd = [python, '-m', 'backend.generator.fidelity_refresh']
    result = subprocess.run(cmd + ['--status'], cwd=ROOT, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError('Nautilus fidelity checker unavailable; verify the Nautilus environment')
    state = json.loads(result.stdout)
    if start and state['status'] in {'needed', 'failed'}:
        _, work = paths()
        with (work / 'worker.log').open('a', encoding='utf-8') as log:
            proc = subprocess.Popen(cmd + ['--refresh', '--generation', state['generation']], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        # No asyncio task ownership: changing page or restarting the backend must
        # not cancel the gate child. OS locking in the child deduplicates starts.
        threading.Thread(target=proc.wait, daemon=True).start()
        return {'status': 'running'}
    return state


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Inspect or refresh Generator fidelity evidence')
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--status', action='store_true', help='Inspect without starting tests')
    action.add_argument('--refresh', action='store_true', help='Run missing/stale gates once, then publish passing evidence')
    parser.add_argument('--generation', help='Observed state generation; prevents delayed duplicate retries')
    args = parser.parse_args()
    print(json.dumps(refresh(args.generation) if args.refresh else status()))
