"""Capture redacted public GETs from the fixed isolated R2 backup only."""
import argparse
import builtins
import contextlib
import io
import json
import os
import re
import sqlite3
from pathlib import Path
from unittest.mock import patch

CAMPAIGN = 'b12-engfix-r2'
CANDIDATE = 'b12-engfix-long-15e17997'
YAML_SHA = '15e17997500f9c74478d88f62475436ea8bd3d5b442cf807d220ea22c149c601'
REPO = Path(__file__).resolve().parents[2]
SNAPSHOT = REPO / 'results/b12-engineering-ui/r2/snapshot.db'
ROOTS = tuple(REPO / 'results/b12-engineering' / name for name in ('results', 'staging', 'inputs', 'proposal'))
_NATIVE_INPUTS = frozenset(
    ['Cargo.toml', 'Cargo.lock'] + [f'src/{name}.rs' for name in (
        'absorption', 'aggressive', 'bar_stats', 'changepoint', 'cvd', 'delta',
        'extras', 'flow_confluence', 'flow_ema', 'footprint', 'funding',
        'general_accumulators', 'imbalance', 'level_rejection', 'lib',
        'liquidation', 'net_positions', 'oi_signals', 'oi_tracker', 'price_levels',
        'pynum', 'sweep', 'technical', 'trapped', 'velocity', 'volume_profile',
        'vwap', 'vwap_multiperiod',
    )]
)


class BoundaryError(ValueError):
    """The proposed read or inventory is outside the diagnostic boundary."""


_GATES = frozenset({'optimization', 'static_validation', 'smoke', 'semantic_verification', 'cribado'})
_STATES = frozenset({'IDEA', 'GENERATED', 'STATIC_VALIDATED', 'SMOKE_PASSED',
                     'SEMANTIC_VERIFIED', 'MINTED', 'CRIBADO_PASSED'})


def check_artifact(path, roots):
    path = Path(path).absolute()
    if '..' in path.parts:
        raise BoundaryError('parent traversal')
    matching = [Path(root).absolute() for root in roots if path.is_relative_to(Path(root).absolute())]
    if not matching or any('oos' in part.casefold() for part in path.relative_to(matching[0]).parts):
        raise BoundaryError('outside roots or reserved path')
    for component in (path, *path.parents):
        if component.is_symlink():
            raise BoundaryError('symlink')
    if not path.is_file() or not any(path.is_relative_to(Path(root).absolute()) for root in roots):
        raise BoundaryError('outside roots or not a file')
    return path


def check_inventory(state, gates, stages, transitions):
    if state != 'CRIBADO_PASSED' or not set(gates) <= _GATES or not set(stages) <= _GATES:
        raise BoundaryError('unrecognized state, gate or stage')
    if any(source not in _STATES or target not in _STATES for source, target in transitions):
        raise BoundaryError('unrecognized transition')


def inspect_snapshot(db, roots):
    """Validate complete inventory without selecting reserved campaign metadata."""
    with contextlib.closing(sqlite3.connect(Path(db).resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        campaigns = conn.execute('SELECT campaign_id FROM campaigns').fetchall()
        candidates = conn.execute('SELECT campaign_id, candidate_id, state, yaml_sha256 FROM campaign_candidates').fetchall()
        if campaigns != [(CAMPAIGN,)] or candidates != [(CAMPAIGN, CANDIDATE, 'CRIBADO_PASSED', YAML_SHA)]:
            raise BoundaryError('unexpected inventory identity')
        gates = conn.execute('SELECT campaign_id, candidate_id, gate_id, artifact_path FROM campaign_gate_results').fetchall()
        stages = conn.execute('SELECT campaign_id, candidate_id, stage FROM campaign_stage_runs').fetchall()
        transitions = conn.execute('SELECT campaign_id, candidate_id, from_state, to_state FROM campaign_transitions').fetchall()
        if any(row[:2] != (CAMPAIGN, CANDIDATE) for row in (*gates, *stages, *transitions)):
            raise BoundaryError('foreign inventory')
        check_inventory('CRIBADO_PASSED', [r[2] for r in gates], [r[2] for r in stages], [(r[2], r[3]) for r in transitions])
        for row in gates:
            if row[3]:
                check_artifact(row[3], roots)


@contextlib.contextmanager
def observe_reads(roots, repo, extra_read=None):
    """Observe Python opens during GET; trusted code and imports are not sandboxed."""
    roots = tuple(Path(p).absolute() for p in roots)
    repo = Path(repo).absolute()
    original_open, original_io, original_os = builtins.open, io.open, os.open
    violations = []

    def verify(path, mode=None):
        if isinstance(path, int):
            return
        p = Path(os.fsdecode(path)).absolute()
        # Evidence and market inputs are not source files. Imports and the
        # interpreter's own trusted files remain available outside the repo.
        try:
            if any('oos' in part.casefold() for part in p.parts):
                raise BoundaryError('reserved read')
            if extra_read is not None and extra_read(path, mode):
                return
            if p.suffix.lower() not in ('.py', '.pyc', '.pyd', '.dll'):
                engine = repo / 'backend_nautilus/native/engine'
                mmr = repo / 'backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json'
                if (p == mmr or
                    (p.is_relative_to(engine) and p.relative_to(engine).as_posix() in _NATIVE_INPUTS)):
                    check_artifact(p, (p.parent,))
                else:
                    check_artifact(p, roots)
        except BoundaryError:
            violations.append(True)
            raise

    def open_builtin(file, *args, **kwargs):
        verify(file, args[0] if args else kwargs.get('mode', 'r'))
        return original_open(file, *args, **kwargs)

    def open_io(file, *args, **kwargs):
        verify(file, args[0] if args else kwargs.get('mode', 'r'))
        return original_io(file, *args, **kwargs)

    def open_os(file, flags, *args, **kwargs):
        verify(file)
        return original_os(file, flags, *args, **kwargs)

    with patch.object(builtins, 'open', open_builtin), patch.object(io, 'open', open_io), patch.object(os, 'open', open_os):
        yield
    if violations:
        raise BoundaryError('forbidden read attempted')


def redact_dates(value):
    if isinstance(value, str):
        return re.sub(r'(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)', '[date]', value)
    if isinstance(value, list):
        return [redact_dates(v) for v in value]
    if isinstance(value, dict):
        return {redact_dates(k): redact_dates(v) for k, v in value.items()}
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    # Import before observing reads; this is trusted project code, not a sandbox.
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend_nautilus.api import campaign_routes

    try:
        inspect_snapshot(SNAPSHOT, ROOTS)
        app = FastAPI()
        app.include_router(campaign_routes.router)
        prefix = f'/api/campaigns/{CAMPAIGN}/candidates/{CANDIDATE}'
        responses = {}
        with patch.object(campaign_routes, '_DB_PATH', str(SNAPSHOT)), observe_reads(ROOTS, REPO), TestClient(app) as client:
            for endpoint in ('report', 'run-report', 'transitions'):
                response = client.get(f'{prefix}/{endpoint}')
                if response.status_code != 200:
                    raise BoundaryError(f'{endpoint}: HTTP {response.status_code}')
                body = redact_dates(response.json())
                responses[endpoint] = {'status': response.status_code, 'body': json.dumps(body, ensure_ascii=False)}
        print(json.dumps({'proof_class': 'trusted-r2-snapshot', 'campaign_id': CAMPAIGN,
                          'candidate_id': CANDIDATE, 'responses': responses}, ensure_ascii=False))
    except Exception:
        parser.exit(1, 'capture refused or failed; no bundle emitted\n')


if __name__ == '__main__':
    main()
