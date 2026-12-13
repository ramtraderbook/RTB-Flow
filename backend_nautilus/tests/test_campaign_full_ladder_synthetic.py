"""Synthetic promotion evidence only: no market data, sessions, or orders."""
import hashlib
import json
import os
import socket
from pathlib import Path

import httpx
import pytest

from backend_nautilus.approval.library_execution import execute_library
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
from backend_nautilus.campaign.evidence_signing import sign_snapshot
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _NOW_MS, _run,
)
from backend_nautilus.tests.test_campaign_final_integration import _seed_approval_replay
from backend_nautilus.tests.test_campaign_library_execution import inputs
from backend_nautilus.tests.test_campaign_library_execution_integration import mint_fixture


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.mark.parametrize('legacy_only', [False, True], ids=['signed-ladder', 'legacy-only-final'])
def test_synthetic_live_ladder(inputs, tmp_path, monkeypatch, legacy_only):
    def forbidden(*args, **kwargs):
        pytest.fail('network or order execution forbidden')

    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'evidence.key'))
    # Python's Windows asyncio loop uses a loopback socketpair; block application
    # network clients instead of breaking that event-loop implementation.
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    original_connect = socket.socket.connect
    def guarded_connect(sock, address):
        if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
            return original_connect(sock, address)  # Windows asyncio self-pipe
        forbidden()
    monkeypatch.setattr(socket.socket, 'connect', guarded_connect)
    monkeypatch.setattr(httpx.Client, 'send', forbidden)
    monkeypatch.setattr(httpx.AsyncClient, 'send', forbidden)
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    monkeypatch.setattr(YAMLSignalStrategy, 'submit_order', forbidden)
    for key in list(os.environ):
        if key.startswith('MAINNET_'):
            monkeypatch.delenv(key, raising=False)
    mainnet_before = {key: value for key, value in os.environ.items() if key.startswith('MAINNET_')}

    strategy, yaml_hash = mint_fixture(inputs)
    with CampaignStore(str(inputs['db_path'])) as store:
        _seed_approval_replay(store, tmp_path, yaml_hash, strategy)
        store.compare_and_swap_transition(campaign_id='c', candidate_id='d',
            from_state='WFO_PASSED', to_state='LATENCY_PASSED', ts_ms=0,
            actor='fixture', reason='synthetic earlier prerequisites')
        jobs = _FakeJobManager([])
        driver = CampaignDriver(store, campaign_id='c', candidate_id='d', strategy_name=strategy,
            strategies_dir=str(tmp_path / 'stage'), results_root=str(tmp_path / 'results'),
            logs_dir=str(tmp_path / 'logs'), job_manager=jobs)
        root, latency = tmp_path / 'results', tmp_path / 'results' / 'latency_stress'
        args = StageInputs(results_root=str(root), latency_results_root=str(latency))

        def advance(stage=args, allow=False):
            return _run(driver.advance(now_ms=_NOW_MS, stage_inputs=stage, allow_approved_for_real=allow))

        def check_pass(result, gate, before, state):
            assert (result.gate_id, result.verdict) == (gate, Verdict.PASS), result.details
            row = [r for r in store.list_gate_results('d') if r['gate_id'] == gate][-1]
            assert row['verdict'] == 'PASS'
            transition, = [t for t in store.list_transitions('d') if t['to_state'] == state]
            assert transition['from_state'] == before and transition['gate_result_id'] == row['id']
            assert store.get_candidate('d')['state'] == state
            if row['artifact_path']:
                assert digest(row['artifact_path']) == row['artifact_sha256']
            return row

        def refused(stage, state, allow=False):
            transitions = len(store.list_transitions('d'))
            result = advance(stage, allow)
            assert result.verdict == Verdict.INCONCLUSIVE, result.details
            row = store.list_gate_results('d')[-1]
            assert row['gate_id'] == result.gate_id and row['verdict'] == 'INCONCLUSIVE'
            assert store.get_candidate('d')['state'] == state
            assert len(store.list_transitions('d')) == transitions

        oos = tmp_path / 'oos'
        oos.mkdir()
        (oos / 'metrics.json').write_text(json.dumps({'strategy': strategy, 'strategy_yaml_sha256': yaml_hash,
            'date_from': '2024-03-01', 'date_to': '2024-04-01', 'result_class': 'VALIDATED', 'total_trades': 1}))
        check_pass(advance(StageInputs(oos_results_dir=str(oos))), 'oos', 'LATENCY_PASSED', 'OOS_PASSED')
        refused(args, 'OOS_PASSED')
        scenario = root / f'scenarios_{strategy}_20260101' / 'scenarios.json'
        scenario.parent.mkdir(parents=True)
        scenario.write_text('{')
        refused(args, 'OOS_PASSED')
        scenario.write_text(json.dumps({'promotion_gate': 'ROBUST', 'run': {'date_from': '2024-01-01', 'date_to': '2024-02-01'},
            'meta': {'strategy': strategy, 'strategy_yaml_sha256': yaml_hash, 'generated_at': '2026-01-01T00:00:00Z'}}))
        latency_file = latency / f'{strategy}_20260101_20260201' / 'summary.json'
        latency_file.parent.mkdir(parents=True)
        latency_file.write_text(json.dumps({'verdict': {'passes_latency_gate': True},
            'meta': {'strategy': strategy, 'strategy_yaml_sha256': yaml_hash, 'generated_at': '2026-01-01T00:00:00Z'}}))
        paper_approval = advance()
        row = check_pass(paper_approval, 'approved_for_paper', 'OOS_PASSED', 'APPROVED_FOR_PAPER')
        details = json.loads(row['details_json'])
        for name, path in (('scenarios', scenario), ('latency', latency_file)):
            assert details[name]['verdict'] == 'PASS'
            assert Path(details[name]['artifact_path']) == path
            assert path.is_file()  # aggregate records paths, not hashes

        replay = tmp_path / 'paper-replay'
        replay.mkdir()
        session_dir = tmp_path / 'paper-session'
        session_dir.mkdir()
        snapshot = session_dir / 'snapshot.json'
        trade = {'status': 'CLOSED', 'direction': 'LONG', 'exit_reason': 'stop_loss', 'entry_time': _NOW_MS}
        identity = {'campaign_id': 'c', 'candidate_id': 'd', 'strategy': strategy, 'strategy_yaml_sha256': yaml_hash}
        (replay / 'metrics.json').write_text(json.dumps({**identity, 'result_class': 'VALIDATED', 'date_from': '2026-01-01', 'date_to': '2026-01-01'}))
        (replay / 'trades.json').write_text(json.dumps([trade]))
        paper = {**identity, 'status': 'offline', 'mode': 'paper', 'session_id': 'paper1', 'trade_history': [trade]}
        paper_args = StageInputs(paper_session_snapshot_path=str(snapshot), paper_replay_results_dir=str(replay))
        refused(paper_args, 'APPROVED_FOR_PAPER')
        snapshot.write_text('{')
        refused(paper_args, 'APPROVED_FOR_PAPER')
        snapshot.write_text(json.dumps({**paper, 'trade_history': [trade] * 2000}))
        refused(paper_args, 'APPROVED_FOR_PAPER')
        snapshot.write_text(json.dumps(paper))
        ingest = EvidenceIngestStore(inputs['db_path'])
        evidence_root = root
        def library_step(stage, allow=False):
            return _run(execute_library(**{**inputs, 'now_ms': lambda: _NOW_MS,
                'stage_inputs': stage, 'allow_real_approval_evidence': allow}))

        def db_bytes():
            return tuple(Path(str(inputs['db_path']) + suffix).read_bytes()
                         if Path(str(inputs['db_path']) + suffix).exists() else None
                         for suffix in ('', '-wal'))

        before = db_bytes()
        with pytest.raises(EvidenceRejected, match='unsigned'):
            ingest.ingest('paper', 'c', 'd', session_dir, _NOW_MS, replay_dir=replay, evidence_root=evidence_root)
        assert db_bytes() == before
        missing = library_step(paper_args)
        assert (missing['status'], missing['state']) == ('AWAITING_EVIDENCE', 'APPROVED_FOR_PAPER')
        assert db_bytes() == before
        sign_snapshot(snapshot)
        paper_record = ingest.ingest('paper', 'c', 'd', session_dir, _NOW_MS, replay_dir=replay, evidence_root=evidence_root)
        signed_paper, signed_replay = ingest.verified_paper_inputs('c', 'd')
        assert signed_paper == paper_record['snapshot_copy_path']
        result = library_step(paper_args)
        assert (result['status'], result['state']) == ('STEP_LIMIT', 'PAPER_PASSED'), result
        paper_row = [r for r in store.list_gate_results('d') if r['gate_id'] == 'paper'][-1]
        assert paper_row['verdict'] == 'PASS'

        testnet_dir = tmp_path / 'testnet-session'
        testnet_dir.mkdir()
        testnet_snapshot = testnet_dir / 'snapshot.json'
        testnet = {**paper, 'mode': 'testnet', 'session_id': 'testnet1', 'heartbeat_ts': _NOW_MS,
                   'gate_status': {'enabled': True, 'dry_run': False}}
        manifest = tmp_path / 'missing-manifest.json'
        def testnet_args(path, sessions_root):
            return StageInputs(candidate_evidence_path=str(path), sessions_root=str(sessions_root),
                               testnet_min_sessions=1, testnet_max_age_days=30)
        refused(testnet_args(manifest, evidence_root), 'PAPER_PASSED')
        manifest.write_text('{')
        refused(testnet_args(manifest, evidence_root), 'PAPER_PASSED')
        legacy = tmp_path / 'logs' / 'mainnet_evidence.json'
        legacy.parent.mkdir(exist_ok=True)
        legacy.write_text(json.dumps({'sessions': [{'ended_at': '2026-01-01', 'passed': True}]}))
        refused(testnet_args(legacy, evidence_root), 'PAPER_PASSED')
        testnet_snapshot.write_text(json.dumps({**testnet, 'trade_history': [trade] * 2000}))
        sign_snapshot(testnet_snapshot)
        with pytest.raises(EvidenceRejected, match='trade history incomplete'):
            ingest.ingest('testnet', 'c', 'd', testnet_dir, _NOW_MS, evidence_root=evidence_root)
        assert store.get_candidate('d')['state'] == 'PAPER_PASSED'
        testnet_snapshot.write_text(json.dumps(testnet))
        unsigned = tmp_path / 'unsigned-session'
        unsigned.mkdir()
        (unsigned / 'snapshot.json').write_bytes(testnet_snapshot.read_bytes())
        before = db_bytes()
        with pytest.raises(EvidenceRejected, match='unsigned'):
            ingest.ingest('testnet', 'c', 'd', unsigned, _NOW_MS, evidence_root=evidence_root)
        assert db_bytes() == before
        result = library_step(testnet_args(legacy, evidence_root))
        assert (result['status'], result['state']) == ('AWAITING_EVIDENCE', 'PAPER_PASSED')
        assert db_bytes() == before
        if legacy_only:
            assert not any(t['to_state'] == 'APPROVED_FOR_REAL' for t in store.list_transitions('d'))
            return
        sign_snapshot(testnet_snapshot)
        testnet_record = ingest.ingest('testnet', 'c', 'd', testnet_dir, _NOW_MS, evidence_root=evidence_root)
        manifest_path, sessions_root = ingest.testnet_evidence_file('c', 'd', evidence_root)
        result = library_step(testnet_args(manifest_path, sessions_root))
        assert (result['status'], result['state']) == ('STEP_LIMIT', 'TESTNET_PASSED'), result
        testnet_row = [r for r in store.list_gate_results('d') if r['gate_id'] == 'testnet'][-1]
        assert testnet_row['verdict'] == 'PASS'
        accepted, = json.loads(testnet_row['details_json'])['accepted_sessions']
        assert accepted['snapshot_path'] == testnet_record['snapshot_copy_path']
        assert accepted['snapshot_sha256'] == digest(accepted['snapshot_path'])

        # An aggregate in a temporary logs tree cannot repair an invalid signed link.
        testnet_signature = Path(testnet_record['snapshot_copy_path'] + '.sig')
        testnet_signature_bytes = testnet_signature.read_bytes()
        testnet_signature.unlink()
        refused(args, 'TESTNET_PASSED', True)
        testnet_signature.write_bytes(testnet_signature_bytes)
        signature = Path(signed_paper + '.sig')
        original_signature = signature.read_bytes()
        bad_signature = json.loads(original_signature)
        bad_signature['mac'] = '0' * 64 if bad_signature['mac'] != '0' * 64 else '1' * 64
        signature.write_text(json.dumps(bad_signature))
        from backend_nautilus.campaign.evidence_signing import verify_snapshot
        assert verify_snapshot(signed_paper) == (False, 'bad_mac')
        refused(args, 'TESTNET_PASSED', True)
        signature.write_bytes(original_signature)
        result = advance(args, True)
        check_pass(result, 'approved_for_real', 'TESTNET_PASSED', 'APPROVED_FOR_REAL')
        for gate, link in result.details['evidence_links'].items():
            linked, = [r for r in store.list_gate_results('d') if r['id'] == link['id']]
            assert linked['gate_id'] == gate and linked['verdict'] == link['verdict'] == 'PASS'
            assert linked['artifact_sha256'] == link['sha256'] == digest(linked['artifact_path'])
        assert set(result.details['evidence_links']) == {'replay', 'paper', 'testnet'}
        assert not jobs.spawn_calls
        assert {k: v for k, v in os.environ.items() if k.startswith('MAINNET_')} == mainnet_before
        assert 'MAINNET_EXEC_ENABLED' not in os.environ and 'MAINNET_CONFIRM_TOKEN' not in os.environ
        assert 'MAINNET_EXEC_DRY_RUN' not in os.environ
        # LiveConfig defaults are the real execution config; no Settings/.env
        # loading is needed. The mainnet arming guard reads the isolated env.
        from backend_nautilus.live.config import LiveConfig
        from backend_nautilus.live.execution_gate import assert_mainnet_safe, check_mainnet_confirm_token
        config = LiveConfig()
        assert config.mainnet_exec is False
        assert config.mainnet_exec_enabled is False
        assert config.mainnet_exec_dry_run is True
        assert not check_mainnet_confirm_token(None, None)
        with pytest.raises(SystemExit) as blocked:
            assert_mainnet_safe('LIVE', legacy, config.mainnet_min_testnet_sessions)
        assert blocked.value.code == 2
