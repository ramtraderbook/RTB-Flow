"""SQL-paged state projections in an owned read-only snapshot."""
from backend_nautilus.campaign.contracts import GATE_TARGETS, Verdict
from backend_nautilus.campaign.execution_views import KNOWN_GATE_IDS, _configurations, _gate, _latest_stage_run, refuse_hidden_candidates
from backend_nautilus.campaign.errors import ReportIntegrityError
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.search_cost import projection
from backend_nautilus.campaign.performance import build_summary


def page_index(store, *, results, page, page_size, q, state, sort):
    # The existing library walk validates even links outside the requested page.
    refuse_hidden_candidates(store)
    configurations = _configurations(store)
    invalid = store.first_invalid_index_metadata(
        gate_ids=tuple(sorted(KNOWN_GATE_IDS)), verdicts=tuple(v.value for v in Verdict),
        states=tuple(s.value for s in CampaignState), results=results)
    if invalid is not None:
        try:
            CampaignState(invalid['state'])
        except ValueError as exc:
            raise ReportIntegrityError('invalid candidate state') from exc
        _gate(invalid)
    total, rows = store.select_campaign_page(results=results, page=page,
        page_size=page_size, q=q, state=state, sort=sort)
    items = []
    for row in rows:
        try:
            candidate_state = CampaignState(row['state']).value
        except ValueError as exc:
            raise ReportIntegrityError('invalid candidate state') from exc
        identity = {'campaign_id': row['campaign_id'], 'candidate_id': row['candidate_id'],
                    'configurations': configurations.get((row['campaign_id'], row['candidate_id']), []),
                    'integrity_checked': False}
        if not results:
            latest = store.latest_gate_metadata(row['candidate_id'])
            items.append({**identity, 'state': candidate_state,
                          'latest_gate': _gate(latest) if latest is not None else None,
                          'latest_stage_run': _latest_stage_run(store, row['candidate_id']),
                          'search_cost': projection(store._conn, row['campaign_id'])})
        elif row['kind'] == 'candidate_result':
            try:
                summary = build_summary(store, campaign_id=row['campaign_id'], candidate_id=row['candidate_id'])
                extra = {'summary': summary}
            except ReportIntegrityError:
                extra = {'summary': None, 'summary_error': 'integrity'}
            items.append({**identity, 'kind': 'candidate_result', 'candidate_outcome': candidate_state, **extra})
        else:
            gate = _gate({'id': row['gate_result_id'], 'gate_id': row['gate_id'], 'verdict': row['verdict']})
            items.append({**identity, **gate, 'kind': 'gate_attempt', 'currentness': 'unknown',
                          'candidate_outcome': None})
    return {'items': items, 'page': page, 'page_size': page_size, 'total': total,
            'total_pages': (total + page_size - 1) // page_size}
