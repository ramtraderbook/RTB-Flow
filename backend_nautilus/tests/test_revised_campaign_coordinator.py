from dataclasses import replace

import pytest

from backend_nautilus.approval.contracts import StaleDecision, UnsafeArtifact, sha256_bytes
from backend_nautilus.approval.revised_campaign import (
    RevisedCampaignContext, RevisedCampaignCoordinator, candidate_parameter_vector,
)
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY


YAML = b'name: alpha\nparameters: {length: 20}\n'


class SyntheticGate:
    def __init__(self, gate_id):
        self.gate_id = gate_id
        self.seen = None

    def evaluate(self, *args, **kwargs):
        self.seen = kwargs.get('yaml_dict')
        ctx = args[0] if args else None
        return GateResult(self.gate_id, ctx.campaign_id if ctx else kwargs['campaign_id'],
                          ctx.candidate_id if ctx else kwargs['candidate_id'], Verdict.PASS,
                          None, None, {}, kwargs.get('produced_at_ms', 10))


@pytest.fixture
def workflow(tmp_path):
    approval = ApprovalStore(tmp_path / 'approval.db')
    operation = approval.start('root', 'original', 'a' * 64)
    campaign = CampaignStore(str(tmp_path / 'campaign.db'))
    campaign.ensure_schema()
    path = tmp_path / 'alpha.yaml'
    path.write_bytes(YAML)
    brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
        reference_capital=1000, sizing={}, execution={}, is_from='2024-01-01',
        is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01',
        parameters={'campaign_oos_policy': DEFAULT_OOS_POLICY}, logic='test')
    ctx = RevisedCampaignContext(operation.operation_id, 'campaign', 'candidate', path,
        sha256_bytes(YAML), 'b' * 64, 'c' * 64, 'd' * 64, brief, str(tmp_path), ())
    gates = dict(static_gate=SyntheticGate('static_validation'), smoke_gate=SyntheticGate('smoke'),
                 semantic_gate=SyntheticGate('semantic_verification'))
    yield approval, campaign, RevisedCampaignCoordinator(approval, campaign), ctx, gates
    campaign.close()


def advance(coordinator, ctx, gates):
    return coordinator.advance_pre_mint(ctx, now_ms=10, **gates)


def test_candidate_parameter_vector_is_component_exact():
    base = dict(parameters={'length': 20}, yaml_sha256='a' * 64, semantic_sha256='b' * 64,
                economics_sha256='c' * 64, windows_sha256='d' * 64)
    binding = candidate_parameter_vector(**base)
    for field in base:
        changed = dict(base, **{field: {'length': 21} if field == 'parameters' else 'e' * 64})
        assert binding != candidate_parameter_vector(**changed)


def test_public_coordinator_projects_and_binds_approved_bytes(workflow):
    approval, campaign, coordinator, ctx, gates = workflow
    for state in ('IDEA', 'GENERATED', 'STATIC_VALIDATED', 'SMOKE_PASSED', 'SEMANTIC_VERIFIED'):
        assert advance(coordinator, ctx, gates) == {'status': 'ADVANCED', 'state': state, 'downstream_calls': 0}
    assert gates['static_gate'].seen == {'name': 'alpha', 'parameters': {'length': 20}}
    pending = advance(coordinator, ctx, gates)
    checkpoint = pending['checkpoint']
    assert pending['status'] == 'AWAITING_OWNER'
    assert checkpoint['payload'] == {'candidate_id': ctx.candidate_id, 'parameters': {'length': 20, 'campaign_oos_policy': DEFAULT_OOS_POLICY},
        'yaml_sha256': ctx.yaml_sha256, 'semantic_sha256': ctx.semantic_sha256,
        'economics_sha256': ctx.economics_sha256, 'windows_sha256': ctx.windows_sha256}
    assert checkpoint['subject_sha256'] == candidate_parameter_vector(**{
        k: checkpoint['payload'][k] for k in ('parameters', 'yaml_sha256', 'semantic_sha256', 'economics_sha256', 'windows_sha256')})
    assert advance(coordinator, ctx, gates) == pending
    changed = advance(coordinator, replace(ctx, semantic_sha256='e' * 64), gates)
    assert changed['checkpoint']['subject_sha256'] != checkpoint['subject_sha256']
    assert changed['checkpoint']['status'] == 'PENDING'
    with pytest.raises(StaleDecision):
        approval.approve(ctx.operation_id, checkpoint['checkpoint_id'], 'e' * 64)
    assert approval.checkpoint(checkpoint['checkpoint_id']).status == 'PENDING'
    approval.approve(ctx.operation_id, checkpoint['checkpoint_id'], checkpoint['subject_sha256'])
    assert advance(coordinator, ctx, gates)['state'] == 'MINTED'
    assert approval.has_candidate_approval(ctx.candidate_id, 'PARAMETERS', checkpoint['subject_sha256'])
    assert campaign.get_candidate(ctx.candidate_id)['yaml_sha256'] == ctx.yaml_sha256
    before = [dict(row) for row in campaign.list_transitions(ctx.candidate_id)]
    assert advance(coordinator, ctx, gates)['state'] == 'MINTED'
    assert [dict(row) for row in campaign.list_transitions(ctx.candidate_id)] == before


def test_tamper_and_missing_input_preserve_public_state(workflow):
    approval, campaign, coordinator, ctx, gates = workflow
    assert advance(coordinator, ctx, gates)['state'] == 'IDEA'
    before = (dict(campaign.get_candidate(ctx.candidate_id)),
              [dict(row) for row in campaign.list_transitions(ctx.candidate_id)],
              approval.get(ctx.operation_id), approval.receipts(ctx.operation_id))
    ctx.staged_yaml.write_bytes(b'name: changed\n')
    with pytest.raises(UnsafeArtifact, match='staged YAML was mutated'):
        advance(coordinator, ctx, gates)
    assert ctx.staged_yaml.read_bytes() == b'name: changed\n'
    assert (dict(campaign.get_candidate(ctx.candidate_id)),
            [dict(row) for row in campaign.list_transitions(ctx.candidate_id)],
            approval.get(ctx.operation_id), approval.receipts(ctx.operation_id)) == before
    with pytest.raises(FileNotFoundError):
        advance(coordinator, replace(ctx, staged_yaml=ctx.staged_yaml.parent / 'missing.yaml'), gates)
    assert (dict(campaign.get_candidate(ctx.candidate_id)),
            [dict(row) for row in campaign.list_transitions(ctx.candidate_id)],
            approval.get(ctx.operation_id), approval.receipts(ctx.operation_id)) == before
