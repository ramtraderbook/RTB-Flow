"""Capture redacted public GETs from the fixed isolated R4 backup only."""
import argparse
import contextlib
import json
import os
import sqlite3
import sys
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend_nautilus.tests._engineering_r2_reader import (
    BoundaryError, REPO, YAML_SHA, check_artifact, observe_reads, redact_dates,
)

CAMPAIGN = 'b12-engfix-r4'
CANDIDATE = 'b12-engfix-long-r4'
YAML_SHA = 'f9956cdc5f96fea78f608f13bce5e7fc9f5469cbebc24aa5116b8519ddd9e350'
SNAPSHOT = REPO / 'results/b12-engineering-ui/r4/snapshot.db'
ROOTS = tuple(REPO / 'results/b12-engineering/r4' / name for name in ('results', 'staging'))
_GATES = frozenset({'optimization', 'static_validation', 'smoke', 'semantic_verification', 'cribado', 'replay', 'wfo', 'true_wfo', 'sensitivity', 'monte_carlo', 'scenarios', 'latency'})
_STATES = frozenset({'IDEA', 'GENERATED', 'STATIC_VALIDATED', 'SMOKE_PASSED', 'SEMANTIC_VERIFIED', 'MINTED', 'CRIBADO_PASSED', 'REPLAY_PASSED', 'WFO_PASSED', 'TRUE_WFO_PASSED', 'SENSITIVITY_PASSED', 'MONTE_CARLO_PASSED', 'SCENARIOS_PASSED', 'LATENCY_PASSED'})


@contextlib.contextmanager
def unavailable_funding(qa_dir):
    """Use the real loader with an absent QA-local table; restore its singleton."""
    from backend_nautilus.backtest import funding_rates

    missing = Path(qa_dir).absolute() / 'unavailable-funding.json'
    if (funding_rates._TABLE_LOADED or funding_rates._TABLE is not None
            or funding_rates._TABLE_ERROR is not None or missing.exists() or missing.is_symlink()):
        raise BoundaryError('funding QA precondition failed')
    original = funding_rates._DATA_PATH
    try:
        funding_rates._DATA_PATH = str(missing)
        yield
    finally:
        funding_rates._DATA_PATH = original
        funding_rates._TABLE = None
        funding_rates._TABLE_LOADED = False
        funding_rates._TABLE_ERROR = None


@contextlib.contextmanager
def observe_r4_reads(roots, repo):
    """Permit bounded replay identity hashing only from its actual call frame."""
    from backend_nautilus.campaign import oat_policy

    repo = Path(repo).resolve()

    def identity_read(requested, mode):
        if mode != 'rb' or isinstance(requested, int):
            return False
        raw = Path(os.fsdecode(requested))
        if not raw.is_absolute() or '..' in raw.parts:
            return False
        frame = sys._getframe()
        while frame and frame.f_code is not oat_policy.replay_identity.__code__:
            frame = frame.f_back
        if frame is None:
            return False
        values = frame.f_locals
        if (values.get('is_from'), values.get('is_to')) != ('2026-07-25', '2026-08-31'):
            return False
        if Path(values.get('root', '')).resolve() != repo:
            return False
        if not any(raw == values.get(key) for key in ('path', 'funding')):
            return False
        if not raw.is_relative_to(repo):
            return False
        relative = raw.relative_to(repo)
        parts = relative.parts
        allowed = False
        if len(parts) == 4 and parts[:2] == ('data', 'btcusdt'):
            if parts[2] in {'aggTrades', 'klines_1m', 'net_positions', 'oi_history', 'liquidations'} and raw.suffix == '.parquet':
                try:
                    day = date.fromisoformat(raw.stem)
                    allowed = raw.stem == day.isoformat() and '2026-07-25' <= raw.stem <= '2026-08-31'
                except ValueError:
                    pass
            elif parts[2:] == ('funding_rate', 'funding_rates.json'):
                allowed = True
        elif parts and parts[0] == 'backend_nautilus':
            allowed = (not any(part.startswith('.') and part != '.gitignore' for part in parts)
                       and not any(part.casefold() in {'tests', '__pycache__'} or any(word in part.casefold() for word in ('secret', 'credential', 'token', 'private', 'password')) for part in parts)
                       and (raw.suffix in {'.py', '.rs', '.pyd', '.toml', '.lock', '.md'} or raw.name == '.gitignore'
                            or relative.as_posix() == 'backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json'))
        if allowed:
            check_artifact(raw, (repo,))
        return allowed

    with observe_reads(roots, repo, extra_read=identity_read):
        yield


def check_inventory(state, gates, stages, transitions):
    if state != 'LATENCY_PASSED' or not set(gates) <= _GATES or not set(stages) <= _GATES:
        raise BoundaryError('unrecognized state, gate or stage')
    if any(source not in _STATES or target not in _STATES for source, target in transitions):
        raise BoundaryError('unrecognized transition')


def inspect_snapshot(db, roots):
    with contextlib.closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        campaigns = conn.execute('SELECT campaign_id FROM campaigns').fetchall()
        candidates = conn.execute('SELECT campaign_id, candidate_id, state, yaml_sha256 FROM campaign_candidates').fetchall()
        if campaigns != [(CAMPAIGN,)] or candidates != [(CAMPAIGN, CANDIDATE, 'LATENCY_PASSED', YAML_SHA)]:
            raise BoundaryError('unexpected inventory identity')
        gates = conn.execute('SELECT campaign_id, candidate_id, gate_id, artifact_path FROM campaign_gate_results').fetchall()
        stages = conn.execute('SELECT campaign_id, candidate_id, stage FROM campaign_stage_runs').fetchall()
        transitions = conn.execute('SELECT campaign_id, candidate_id, from_state, to_state FROM campaign_transitions').fetchall()
        if any(row[:2] != (CAMPAIGN, CANDIDATE) for row in (*gates, *stages, *transitions)):
            raise BoundaryError('foreign inventory')
        check_inventory('LATENCY_PASSED', [r[2] for r in gates], [r[2] for r in stages], [(r[2], r[3]) for r in transitions])
        for row in gates:
            if row[3]:
                check_artifact(row[3], roots)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend_nautilus.api import campaign_routes
    from backend_nautilus.campaign.true_wfo import runtime_engine_provenance
    try:
        # Resolve real runtime metadata and its lazy imports before observation.
        runtime_engine_provenance()
        check_artifact(SNAPSHOT, (SNAPSHOT.parent,))
        inspect_snapshot(SNAPSHOT, ROOTS)
        app = FastAPI()
        app.include_router(campaign_routes.router)
        prefix = f'/api/campaigns/{CAMPAIGN}/candidates/{CANDIDATE}'
        responses = {}
        with unavailable_funding(SNAPSHOT.parent), patch.object(campaign_routes, '_DB_PATH', str(SNAPSHOT)), observe_r4_reads(ROOTS, REPO), TestClient(app) as client:
            for endpoint in ('report', 'run-report', 'transitions'):
                response = client.get(f'{prefix}/{endpoint}')
                print(f'{endpoint}: HTTP {response.status_code}', file=sys.stderr)
                responses[endpoint] = {'status': response.status_code, 'body': json.dumps(redact_dates(response.json()), ensure_ascii=False)}
        if any(response['status'] != 200 for response in responses.values()):
            raise BoundaryError('one or more public GETs failed')
        print(json.dumps({'proof_class': 'trusted-r4-snapshot-unavailable-funding', 'campaign_id': CAMPAIGN, 'candidate_id': CANDIDATE, 'responses': responses}, ensure_ascii=False))
    except Exception:
        parser.exit(1, 'capture refused or failed; no bundle emitted\n')


if __name__ == '__main__':
    main()
