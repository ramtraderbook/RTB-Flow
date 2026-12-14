"""On-demand diagnostics: the watchdog never modifies run or campaign state."""

import json
import logging

logger = logging.getLogger(__name__)


def evaluate(store, *, now_ms, heartbeat_ms, budgets, campaign_id=None, record=True):
    """Evaluate and record alert episodes in a single serialized snapshot."""
    if type(now_ms) is not int or (heartbeat_ms is not None and
            (type(heartbeat_ms) is not int or heartbeat_ms <= 0)):
        raise ValueError('invalid watchdog clock or heartbeat policy')
    if not isinstance(budgets, dict) or any(type(v) is not int or v <= 0 for v in budgets.values()):
        raise ValueError('invalid stage budgets')
    opened = []

    def operation():
        params = () if campaign_id is None else (campaign_id,)
        where = '' if campaign_id is None else ' WHERE campaign_id=?'
        runs = [dict(r) for r in store._conn.execute('SELECT * FROM campaign_stage_runs' + where, params)]
        events = (store._conn.execute("SELECT * FROM campaign_events WHERE kind IN ('stall_detected','stall_cleared')" +
                                      ('' if campaign_id is None else ' AND campaign_id=?') + ' ORDER BY id', params)
                  if record else ())
        active = {}
        for event in events:
            if event['kind'] == 'stall_detected':
                active[event['stage_run_id']] = dict(event)
            else:
                active.pop(event['stage_run_id'], None)
        alerts = []
        for run in runs:
            run_id = run['run_id']
            previous = active.get(run_id)
            reasons, uncertain = [], []
            is_active = run['status'] in ('SPAWNING', 'RUNNING')
            if is_active:
                for field in ('created_at_ms', 'heartbeat_at_ms', 'lease_expires_at_ms'):
                    if type(run[field]) is not int:
                        uncertain.append('invalid_' + field)
                created, heartbeat, lease = (run[x] for x in ('created_at_ms', 'heartbeat_at_ms', 'lease_expires_at_ms'))
                if type(created) is int and created > now_ms or type(heartbeat) is int and heartbeat > now_ms:
                    uncertain.append('clock_or_timestamp_in_future')
                if type(lease) is int and now_ms >= lease:
                    reasons.append('lease_expired')
                if heartbeat_ms is None:
                    uncertain.append('heartbeat_policy_missing')
                elif type(heartbeat) is int and now_ms - heartbeat >= heartbeat_ms:
                    reasons.append('heartbeat_expired')
                deadline = run['deadline_at_ms']
                if deadline is not None:
                    if type(deadline) is not int:
                        uncertain.append('invalid_deadline_at_ms')
                    elif now_ms >= deadline:
                        reasons.append('deadline_exceeded')
                budget = budgets.get(run['stage'])
                if budget is None:
                    uncertain.append('stage_budget_missing')
                elif type(created) is int and now_ms - created >= budget:
                    reasons.append('stage_budget_exceeded')
            if previous is not None and not reasons:
                try:
                    payload = json.loads(previous['payload_json'])
                    previous_reasons = payload['reasons']
                    if not isinstance(previous_reasons, list) or not all(isinstance(item, str) for item in previous_reasons):
                        raise ValueError('invalid historical stall reasons')
                    malformed = False
                except (ValueError, TypeError, KeyError):
                    previous_reasons = []
                    malformed = True
                    if is_active:
                        uncertain.append('malformed_stall_history')
                unresolved = malformed or any(item.startswith('invalid_') or item == 'clock_or_timestamp_in_future'
                                 for item in uncertain)
                unresolved |= heartbeat_ms is None and 'heartbeat_expired' in previous_reasons
                unresolved |= run['stage'] not in budgets and 'stage_budget_exceeded' in previous_reasons
                if not is_active or not unresolved:
                    store.append_event(campaign_id=run['campaign_id'], candidate_id=run['candidate_id'],
                        kind='stall_cleared', stage=run['stage'], stage_run_id=run_id,
                        payload={'attempt': run['attempt'], 'cause': 'run_finished' if not is_active else 'conditions_absent',
                                 'policy_version': 1}, at_ms=now_ms)
            if is_active and (reasons or uncertain):
                alert = {'campaign_id': run['campaign_id'], 'candidate_id': run['candidate_id'],
                         'run_id': run_id, 'stage': run['stage'], 'attempt': run['attempt'],
                         'status': 'stalled' if reasons else 'uncertain',
                         'reasons': reasons, 'uncertainty': uncertain, 'policy_version': 1}
                alerts.append(alert)
                if record and reasons and previous is None:
                    event_id = store.append_event(campaign_id=run['campaign_id'], candidate_id=run['candidate_id'],
                        kind='stall_detected', stage=run['stage'], stage_run_id=run_id,
                        payload={key: alert[key] for key in ('attempt', 'status', 'reasons', 'uncertainty', 'policy_version')}, at_ms=now_ms)
                    opened.append((event_id, alert))
        return alerts

    alerts = store._link_transaction(operation, write=record)
    for event_id, alert in opened:
        logger.warning('campaign watchdog alert event_id=%s %s', event_id, json.dumps(alert, sort_keys=True))
    return alerts
