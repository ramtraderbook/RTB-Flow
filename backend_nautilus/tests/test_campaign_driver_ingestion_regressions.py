"""Regression coverage for ingestion-bound driver gate reads."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import CampaignDriver, StageInputs
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.gates.live_gates import PaperParityGate, TestnetEvidenceGate
from backend_nautilus.tests.test_campaign_driver import _run
from backend_nautilus.tests.test_campaign_evidence_ingest import evidence, ingest
from backend_nautilus.tests.test_campaign_library_execution import inputs


def test_invalid_policy_raises_before_evidence_check(evidence):
    db, _, _, snapshot, root = evidence
    driver = CampaignDriver(SimpleNamespace(_db_path=str(db)), campaign_id='c', candidate_id='d',
                            strategy_name=snapshot['strategy'], strategies_dir=str(root))
    ctx = GateContext(campaign_id='c', candidate_id='d', strategy_name=snapshot['strategy'],
                      results_root=str(root), now_ms=1704067400000, minted_yaml_sha256=snapshot['strategy_yaml_sha256'])
    with pytest.raises(ValueError, match='min_sessions'):
        _run(driver._evaluate_stage('testnet', ctx, StageInputs(testnet_min_sessions=0, testnet_max_age_days=30), 0))


def test_paper_gate_never_consumes_swapped_replay(evidence, monkeypatch):
    db, _, _, snapshot, root = evidence
    row = ingest(evidence)
    replay = Path(row['replay_copy_dir'])
    trades = replay / 'trades.json'
    original = trades.read_bytes()
    evaluate = PaperParityGate.evaluate
    def swap(self, *args, **kwargs):
        trades.write_text(json.dumps(snapshot['trade_history']))
        try:
            return evaluate(self, *args, **kwargs)
        finally:
            trades.write_bytes(original)
    monkeypatch.setattr(PaperParityGate, 'evaluate', swap)
    driver = CampaignDriver(SimpleNamespace(_db_path=str(db)), campaign_id='c', candidate_id='d',
                            strategy_name=snapshot['strategy'], strategies_dir=str(root))
    ctx = GateContext(campaign_id='c', candidate_id='d', strategy_name=snapshot['strategy'],
                      results_root=str(root), now_ms=1704067400000, minted_yaml_sha256=snapshot['strategy_yaml_sha256'])
    stage = StageInputs(paper_session_snapshot_path=row['snapshot_copy_path'], paper_replay_results_dir=str(replay))
    result = _run(driver._evaluate_stage('paper', ctx, stage, 0))
    assert result.verdict != Verdict.PASS


def test_testnet_gate_never_consumes_swapped_manifest(evidence, monkeypatch):
    import hashlib
    db, _, _, snapshot, root = evidence
    root.mkdir()
    snapshot.update(mode='testnet')
    path = root / 'forged.json'
    path.write_text(json.dumps(snapshot))
    ref = {k: snapshot[k] for k in ('campaign_id', 'candidate_id', 'strategy', 'strategy_yaml_sha256', 'session_id')}
    ref.update(snapshot_path=path.name, snapshot_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    manifest = root / 'manifest.json'
    original = b'{"sessions": []}'
    manifest.write_bytes(original)
    evaluate = TestnetEvidenceGate.evaluate
    def swap(self, *args, **kwargs):
        manifest.write_text(json.dumps({'sessions': [ref]}))
        try:
            return evaluate(self, *args, **kwargs)
        finally:
            manifest.write_bytes(original)
    monkeypatch.setattr(TestnetEvidenceGate, 'evaluate', swap)
    driver = CampaignDriver(SimpleNamespace(_db_path=str(db)), campaign_id='c', candidate_id='d',
                            strategy_name=snapshot['strategy'], strategies_dir=str(root))
    ctx = GateContext(campaign_id='c', candidate_id='d', strategy_name=snapshot['strategy'],
                      results_root=str(root), now_ms=1704067400000, minted_yaml_sha256=snapshot['strategy_yaml_sha256'])
    stage = StageInputs(candidate_evidence_path=str(manifest), sessions_root=str(root),
                        testnet_min_sessions=1, testnet_max_age_days=30)
    assert _run(driver._evaluate_stage('testnet', ctx, stage, 0)).verdict == Verdict.INCONCLUSIVE
