from pathlib import Path

import pytest

from backend_nautilus.campaign.authoring import StrategyBrief, create_campaign
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.pre_mint import advance_pre_mint_step
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore


class Gate:
    def __init__(self, gate_id, verdict=Verdict.PASS):
        self.gate_id, self.verdict, self.calls = gate_id, verdict, []

    def evaluate(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        ctx = args[0] if args else None
        return GateResult(self.gate_id, ctx.campaign_id if ctx else kwargs['campaign_id'],
                          ctx.candidate_id if ctx else kwargs['candidate_id'],
                          self.verdict, None, None, {}, 10)


@pytest.fixture
def setup_step(tmp_path):
    store = CampaignStore(str(tmp_path / 'campaign.db'))
    store.ensure_schema()
    brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
        reference_capital=1000, sizing={}, execution={}, is_from='2024-01-01',
        is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01',
        parameters={}, logic='test')
    create_campaign(store, brief, campaign_id='campaign', candidate_id='candidate', ts_ms=10)
    gates = [Gate('static_validation'), Gate('smoke'), Gate('semantic_verification')]
    args = dict(campaign_id='campaign', candidate_id='candidate', yaml_dict={'name': 'alpha'},
        staged_yaml=Path(tmp_path / 'alpha.yaml'), now_ms=10, smoke_results_dir='results',
        acceptance_examples=('example',), static_gate=gates[0], smoke_gate=gates[1],
        semantic_gate=gates[2], actor='test-actor')
    yield store, gates, args
    store.close()


def test_dispatch_one_step_and_arguments(setup_step):
    store, gates, args = setup_step
    for source, target in [(CampaignState.IDEA, 'GENERATED'),
                           (CampaignState.GENERATED, 'STATIC_VALIDATED'),
                           (CampaignState.STATIC_VALIDATED, 'SMOKE_PASSED'),
                           (CampaignState.SMOKE_PASSED, 'SEMANTIC_VERIFIED')]:
        assert advance_pre_mint_step(store, state=source, **args) == {
            'status': 'ADVANCED', 'state': target, 'downstream_calls': 0}
    assert gates[0].calls == [((), {'campaign_id': 'campaign', 'candidate_id': 'candidate',
                                    'yaml_dict': {'name': 'alpha'}, 'produced_at_ms': 10})]
    smoke_args, smoke_kwargs = gates[1].calls[0]
    assert (smoke_args[0].campaign_id, smoke_args[0].candidate_id) == ('campaign', 'candidate')
    assert smoke_kwargs == {'results_dir': 'results'}
    assert gates[2].calls == [((), {'campaign_id': 'campaign', 'candidate_id': 'candidate',
        'examples': ('example',), 'produced_at_ms': 10})]
    before = (dict(store.get_candidate('candidate')), list(store.list_transitions('candidate')))
    assert advance_pre_mint_step(store, state=CampaignState.SEMANTIC_VERIFIED, **args) is None
    assert (dict(store.get_candidate('candidate')), list(store.list_transitions('candidate'))) == before
    assert [len(gate.calls) for gate in gates] == [1, 1, 1]


@pytest.mark.parametrize('gate_index,state', [
    (0, CampaignState.GENERATED), (1, CampaignState.STATIC_VALIDATED),
    (2, CampaignState.SMOKE_PASSED),
])
@pytest.mark.parametrize('verdict,status', [
    (Verdict.FAIL, 'PRODUCT_REJECTED'),
    (Verdict.ENGINE_ERROR, 'BLOCKED'),
    (Verdict.INCONCLUSIVE, 'BLOCKED'),
])
def test_gate_outcomes(setup_step, gate_index, state, verdict, status):
    store, gates, args = setup_step
    for previous in (CampaignState.IDEA, CampaignState.GENERATED,
                     CampaignState.STATIC_VALIDATED)[:gate_index + 1]:
        advance_pre_mint_step(store, state=previous, **args)
    gates[gate_index].verdict = verdict
    target = 'CANDIDATE_REJECTED' if verdict == Verdict.FAIL else state.value
    assert advance_pre_mint_step(store, state=state, **args) == {
        'status': status, 'state': target, 'downstream_calls': 0}
    assert store.get_candidate('candidate')['state'] == target
    assert len(store.list_gate_results('candidate')) == gate_index + 1
    assert [len(gate.calls) for gate in gates] == [1 if i <= gate_index else 0 for i in range(3)]

@pytest.mark.parametrize("state", [
    state for state in CampaignState
    if state not in {
        CampaignState.IDEA, CampaignState.GENERATED,
        CampaignState.STATIC_VALIDATED, CampaignState.SMOKE_PASSED,
    }
])
def test_unsupported_states_never_access_dependencies(setup_step, state):
    _, _, args = setup_step

    class Poison:
        def __getattribute__(self, name):
            raise AssertionError(f"unsupported dependency access: {name}")

    assert advance_pre_mint_step(
        Poison(), state=state,
        **{name: Poison() for name in args},
    ) is None
