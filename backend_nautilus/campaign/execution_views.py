"""Read-only indexes; the caller owns the store's read snapshot."""

from backend_nautilus.campaign.contracts import GATE_TARGETS, Verdict
from backend_nautilus.campaign.errors import ReportIntegrityError
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.library_views import list_library
from backend_nautilus.campaign.search_cost import projection

KNOWN_GATE_IDS = frozenset(GATE_TARGETS) | {'optimization'}


def refuse_hidden_candidates(store):
    """A candidate whose campaign row is gone must refuse the index, not vanish from it."""
    if store.has_candidate_without_campaign():
        raise ReportIntegrityError('invalid candidate campaign')


def _candidates(store):
    for campaign in store.list_campaigns():
        for candidate in store.list_candidates_for_campaign(campaign['campaign_id']):
            try:
                state = CampaignState(candidate['state']).value
            except ValueError as exc:
                raise ReportIntegrityError('invalid candidate state') from exc
            yield campaign['campaign_id'], candidate['candidate_id'], state


def _gate(row):
    """Keep only typed, known gate metadata; never expose evidence payloads."""
    if row['gate_id'] not in KNOWN_GATE_IDS:
        raise ReportIntegrityError('invalid gate identifier')
    try:
        verdict = Verdict(row['verdict']).value
    except ValueError as exc:
        raise ReportIntegrityError('invalid gate verdict') from exc
    return {'gate_result_id': row['id'], 'gate_id': row['gate_id'], 'verdict': verdict}


def _configurations(store):
    """Current validated request links, never historical gate certification."""
    index = {}
    for strategy in list_library(store):
        for version in strategy['versions']:
            for config in version['configurations']:
                for link in config['links']:
                    index.setdefault((link['campaign_id'], link['candidate_id']), []).append({
                        'config_id': config['config_id'], 'strategy_id': strategy['strategy_id'],
                        'yaml_sha256': version['yaml_sha256'], 'symbol': config['symbol'],
                        'primary_timeframe': config['primary_timeframe'],
                        'entry_cadence': config['entry_cadence'], 'link_status': link['status'],
                    })
    return index


def _latest_stage_run(store, candidate_id):
    """Return only public stage metadata, including for legacy databases."""
    has_runs = store._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_stage_runs'").fetchone()
    run = store._conn.execute(
        'SELECT stage,status,attempt,heartbeat_at_ms,deadline_at_ms FROM campaign_stage_runs WHERE candidate_id=? ORDER BY rowid DESC LIMIT 1',
        (candidate_id,)).fetchone() if has_runs else None
    return dict(run) if run else None


def list_executions(store):
    """List every candidate, including unlinked and early-rejected ones."""
    refuse_hidden_candidates(store)
    result = []
    configurations = _configurations(store)
    for campaign_id, candidate_id, state in _candidates(store):
        gates = store.list_gate_results(candidate_id)
        result.append({'campaign_id': campaign_id, 'candidate_id': candidate_id,
                       'state': state, 'latest_gate': _gate(gates[-1]) if gates else None,
                       'latest_stage_run': _latest_stage_run(store, candidate_id),
                       'search_cost': projection(store._conn, campaign_id),
                       'configurations': configurations.get((campaign_id, candidate_id), []),
                       'integrity_checked': False})
    return result


def list_results(store):
    """Separate persisted candidate outcomes from historical inconclusive attempts."""
    refuse_hidden_candidates(store)
    result = []
    configurations = _configurations(store)
    outcomes = {CampaignState.CANDIDATE_REJECTED, CampaignState.APPROVED_FOR_PAPER,
                CampaignState.APPROVED_FOR_REAL}
    for campaign_id, candidate_id, state in _candidates(store):
        identity = {'campaign_id': campaign_id, 'candidate_id': candidate_id,
                    'configurations': configurations.get((campaign_id, candidate_id), []),
                    'integrity_checked': False}
        if CampaignState(state) in outcomes:
            result.append({**identity, 'kind': 'candidate_result', 'candidate_outcome': state})
        for row in store.list_gate_results(candidate_id):
            gate = _gate(row)
            if gate['verdict'] == Verdict.INCONCLUSIVE.value:
                result.append({**identity, **gate, 'kind': 'gate_attempt',
                               'currentness': 'unknown', 'candidate_outcome': None})
    return result
