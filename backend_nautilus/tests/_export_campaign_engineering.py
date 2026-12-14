"""Capture public dossier responses from the synthetic T4 fixture (Nautilus Python)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from backend_nautilus.api import campaign_actions, campaign_routes
from backend_nautilus.tests.test_campaign_engineering_composition import PROOF, compose_engineering_candidate


def capture(root: Path, patch: MonkeyPatch, *, valid_performance: bool = False) -> dict:
    evidence = compose_engineering_candidate(root, patch, valid_performance=valid_performance)
    assert evidence['proof_class'] == PROOF
    db = Path(evidence['db_path']).resolve(strict=True)
    assert db.is_relative_to(root.resolve())
    patch.setattr(campaign_routes, '_DB_PATH', str(db))
    patch.setattr(campaign_actions, '_RESULTS_ROOT', root / 'results')
    identity = {key: evidence[key] for key in ('campaign_id', 'candidate_id')}
    prefix = f"/api/campaigns/{identity['campaign_id']}/candidates/{identity['candidate_id']}"
    app = FastAPI()
    app.include_router(campaign_routes.router)
    before = db.read_bytes()
    responses = {}
    payloads = {}
    with TestClient(app) as client:
        for endpoint in ('report', 'run-report', 'performance', 'transitions'):
            response = client.get(f'{prefix}/{endpoint}')
            body = response.json()
            if endpoint == 'performance' and not valid_performance:
                assert response.status_code == 409, f'{endpoint}: HTTP {response.status_code}'
                # The composition's synthetic equity is not a valid balance series.
                # Keep the real fail-closed response, never repair the artifact for QA.
                assert body == {'detail': 'Campaign evidence integrity check failed'}
            else:
                assert response.status_code == 200, f'{endpoint}: HTTP {response.status_code}'
                if endpoint != 'transitions':
                    assert all(body[k] == v for k, v in identity.items()), f'{endpoint}: identity mismatch'
            responses[endpoint] = dict(status=response.status_code, body=response.text)
            payloads[endpoint] = body
    assert db.read_bytes() == before, 'Public GETs changed the fixture database'
    report, run = payloads['report'], payloads['run-report']
    stages = {stage['gate_id']: stage for stage in report['stages']}
    for gate in ('wfo', 'true_wfo', 'monte_carlo'):
        assert stages[gate]['verdict'] == 'PASS' and stages[gate]['integrity_checked'] is True
    policy = run['wfo_policy']
    assert policy == report['wfo_policy'] and len(policy['seal_sha256']) == 64
    assert all(policy[key] == evidence['policy'][key] for key in ('version', 'timeframe', 'n_folds', 'usable_from', 'usable_to'))
    true_wfo = stages['true_wfo']['details']
    assert true_wfo['verdict'] == evidence['true_wfo']['verdict'] and true_wfo['folds']
    mc = run['monte_carlo']
    assert mc['seed'] == evidence['monte_carlo']['seed']
    assert all(mc['models'][m]['verdict'] == evidence['monte_carlo']['models'][m]['verdict'] for m in ('native', 'legacy'))
    assert run['oos_status'] == 'reserved'
    assert [(r['from_state'], r['to_state'], r['gate_result_id']) for r in payloads['transitions']] == evidence['history']
    return dict(proof_class=PROOF, **identity, responses=responses)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out-dir', required=True, type=Path, help='System temp or results/b12-engineering-ui')
    parser.add_argument('--valid-performance', action='store_true', help='Export valid synthetic performance (HTTP 200)')
    args = parser.parse_args()
    output = args.out_dir.resolve()
    repo = Path(__file__).resolve().parents[2]
    allowed = (Path(gettempdir()).resolve(), repo / 'results' / 'b12-engineering-ui')
    if not any(output.is_relative_to(root) for root in allowed):
        parser.error('--out-dir must be in system temp or results/b12-engineering-ui')
    with TemporaryDirectory(prefix='campaign-engineering-') as scratch, MonkeyPatch.context() as patch:
        bundle = capture(Path(scratch), patch, valid_performance=args.valid_performance)
    output.mkdir(parents=True, exist_ok=True)
    path = output / f'{PROOF}.json'
    with path.open('x', encoding='utf-8') as file:
        json.dump(bundle, file, ensure_ascii=False)
    statuses = ', '.join(f'{name}={entry["status"]}' for name, entry in bundle['responses'].items())
    print(f'{PROOF}: {statuses}; isolated SQLite unchanged')


if __name__ == '__main__':
    main()
