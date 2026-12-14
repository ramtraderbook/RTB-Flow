"""Conservative search-cost accounting derived from persisted gate evidence."""
from __future__ import annotations

import hashlib
import json
import re
import uuid

from backend_nautilus.campaign.store import _open_db

# Version of the persisted `search_cost` identity payload written by the driver.
IDENTITY_VERSION = 2

# The YAML digest covers strategy parameters; campaign symbol scopes the query.
# Economics are candidate settings, not execution-producer metadata.
_CANDIDATE_ECONOMICS = ('capital', 'leverage', 'fees_pct', 'maker_fees_pct', 'slippage_pct')

_DDL = '''CREATE TABLE IF NOT EXISTS campaign_search_attempts (
    attempt_id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
    config_sha256 TEXT NOT NULL, stage_family TEXT NOT NULL, window_kind TEXT NOT NULL,
    window_digest TEXT NOT NULL, gate_result_id INTEGER NOT NULL, outcome TEXT NOT NULL,
    recorded_at_ms INTEGER NOT NULL, config_complete INTEGER NOT NULL,
    UNIQUE(campaign_id, config_sha256, stage_family, window_digest))'''


def execution_config_from_metrics(payload):
    """Project only candidate-defining economics, never producer metadata."""
    config = {key: float(payload[key]) if isinstance(payload[key], (int, float)) and not isinstance(payload[key], bool) else payload[key]
              for key in _CANDIDATE_ECONOMICS if key in payload}
    config.setdefault('maker_fees_pct', 0.02)
    return config

def dispatch_trial_identity(yaml_sha256, window_from, window_to, brief):
    """Canonical dispatch identity from the approved brief, not producer metadata."""
    if not isinstance(brief, dict) or not isinstance(brief.get('execution', {}), dict):
        raise ValueError('invalid execution brief')
    execution = brief.get('execution', {})
    config = execution_config_from_metrics(execution)
    if brief.get('reference_capital') is not None:
        if 'capital' in config and config['capital'] != brief['reference_capital']:
            raise ValueError('conflicting capital declarations')
        config['capital'] = float(brief['reference_capital'])
    return json.dumps({'yaml_sha256': yaml_sha256, 'window_from': window_from,
                       'window_to': window_to, 'execution_config': config},
                      sort_keys=True, separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _optimization_attempts(row):
    """One conservative trial per recorded dispatch, including failed runs."""
    try:
        details = json.loads(row['details_json'])
        if not isinstance(details, dict):
            raise ValueError('optimization details must be an object')
        if 'dispatches' not in details and isinstance(details.get('details'), dict):
            details = details['details']
        dispatches = details['dispatches']
        if not isinstance(dispatches, list):
            raise ValueError('optimization dispatches must be a list')
        for index, point in enumerate(dispatches):
            if not isinstance(point, dict):
                raise ValueError('invalid optimization dispatch')
            phase, point_id = point.get('phase'), point.get('point_id')
            start, end = point.get('window_from'), point.get('window_to')
            config, yaml_sha = point.get('execution_config'), point.get('yaml_sha256')
            if (phase not in ('cribado', 'replay') or not isinstance(point_id, str) or not point_id
                    or not isinstance(yaml_sha, str) or not yaml_sha
                    or not isinstance(start, str) or not isinstance(end, str)
                    or not row['is_from'] <= start <= end <= row['is_to']
                    or not isinstance(config, dict) or not config):
                raise ValueError('invalid optimization dispatch identity')
            # Same configuration tested again (an identical retry) is the same trial,
            # so the identity excludes the gate row and dispatch position (post-JD
            # follow-up to JD-A-106/B-104).
            if (point.get('identity_version') == IDENTITY_VERSION
                    and point.get('config_complete') is True
                    and all(config.get(key) is not None for key in ('capital', 'leverage', 'slippage_pct', 'fees_pct'))):
                identity = {'yaml_sha256': yaml_sha, 'window_from': start, 'window_to': end,
                            'execution_config': execution_config_from_metrics(config)}
            else:
                identity = {'optimization_dispatch': True,
                            'point_id': point_id, 'phase': phase, 'yaml_sha256': yaml_sha,
                            'window_from': start, 'window_to': end, 'execution_config': config}
            yield (uuid.uuid4().hex, row['campaign_id'], row['candidate_id'], _digest(identity),
                   phase, 'IS', _digest([start, end]), row['id'], row['verdict'],
                   row['produced_at_ms'], 1)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f'invalid optimization search-cost evidence: {exc}') from exc


def _attempts(conn, campaign_id):
    rows = conn.execute('''SELECT g.*, c.yaml_sha256, p.is_from, p.is_to, target.is_from AS target_from, target.is_to AS target_to
        FROM campaign_gate_results g JOIN campaign_candidates c ON c.candidate_id=g.candidate_id AND c.campaign_id=g.campaign_id
        JOIN campaigns p ON p.campaign_id=g.campaign_id
        JOIN campaigns target ON target.campaign_id=? AND target.symbol=p.symbol
        WHERE p.is_from <= target.is_to AND p.is_to >= target.is_from
        AND ((g.gate_id IN ('cribado','replay') AND g.verdict IN ('PASS','FAIL','INCONCLUSIVE'))
             OR g.gate_id = 'optimization') ORDER BY g.id''', (campaign_id,))
    for row in rows:
        if row['gate_id'] == 'optimization':
            # A ledger supersedes only receipts bound to the same candidate and
            # plan. Older unbound evidence remains conservatively countable.
            try:
                details = json.loads(row['details_json'])
                plan = details.get('plan_digest') if isinstance(details, dict) else None
            except (TypeError, ValueError):
                plan = None
            has_ledger = False
            if isinstance(plan, str) and plan:
                ledger_rows = conn.execute(
                    "SELECT trial_identity FROM campaign_dispatch_ledger WHERE campaign_id=? AND candidate_id=? "
                    "AND stage='optimization' AND (outcome IS NULL OR outcome != 'not_started')",
                    (row['campaign_id'], row['candidate_id']),
                )
                for ledger_row in ledger_rows:
                    try:
                        identity = json.loads(ledger_row['trial_identity'])
                    except (TypeError, ValueError):
                        continue
                    if isinstance(identity, dict) and identity.get('plan_digest') == plan:
                        has_ledger = True
                        break
            if not has_ledger:
                yield from _optimization_attempts(row)
            continue
        try:
            details = json.loads(row['details_json'])
            data = details.get('search_cost', {})
            if not isinstance(data, dict):
                data = {}
        except (ValueError, TypeError, AttributeError):
            data = {}
        start, end = data.get('window_from'), data.get('window_to')
        if isinstance(start, str) and isinstance(end, str):
            if not (row['is_from'] <= start <= end <= row['is_to']):
                start = end = None
        else:
            start = end = None
        # Solo la identidad v2 (reporte completo menos metadata de corrida) puede
        # fusionar trials; payloads sin version pueden omitir settings que los
        # distinguen, asi que cuentan solos (keyed por gate_result_id).
        config = data.get('execution_config') if data.get('identity_version') == IDENTITY_VERSION else None
        # Earlier dual-Replay receipts included the exit model in v2 identity;
        # it is validation evidence, not an additional search configuration.
        if isinstance(config, dict):
            config = execution_config_from_metrics(config)
        yaml_sha = data.get('yaml_sha256') or row['yaml_sha256']
        complete = (data.get('config_complete') is True and isinstance(config, dict)
                    and bool(config) and isinstance(yaml_sha, str) and bool(yaml_sha)
                    and start is not None)
        identity = {'yaml_sha256': yaml_sha, 'window_from': start, 'window_to': end}
        if isinstance(config, dict) and config:
            identity['execution_config'] = config
        else:
            identity['gate_result_id'] = row['id']
        try:
            config_hash = _digest(identity)
        except (TypeError, ValueError):
            complete = False
            config_hash = _digest({'gate_result_id': row['id']})
        yield (uuid.uuid4().hex, row['campaign_id'], row['candidate_id'], config_hash,
               row['gate_id'], 'IS', _digest([start, end]), row['id'], row['verdict'],
               row['produced_at_ms'], int(complete))


def _verified_cost_plans(conn, campaigns):
    """Derive budget-neutral plan identities only from independently bound rows."""
    from pathlib import Path
    from backend_nautilus.approval.optimization_checkpoint import plan_digest
    from backend_nautilus.analysis.optimization_grid import build_grid_plan
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.optimization_policy import validate_declaration
    from backend_nautilus.campaign.store import CampaignStore
    from backend_nautilus.campaign.true_wfo import pre_mint_base_yaml
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict

    class ReadView:
        _promotion_history = CampaignStore._promotion_history
        _promotion_link = CampaignStore._promotion_link
        _get_strategy_config = CampaignStore._get_strategy_config
        get_strategy_version = CampaignStore.get_strategy_version
        get_candidate_full = CampaignStore.get_candidate_full
        list_gate_results = CampaignStore.list_gate_results

        def __init__(self, connection):
            self._conn = connection

    view = ReadView(conn)
    grids = {}
    plans = {}
    for campaign in campaigns:
        cid = campaign['campaign_id']
        rows = conn.execute('''SELECT d.dispatch_id, d.candidate_id, d.trial_identity, c.params_json, c.approved_params_sha256,
                              p.is_from, p.is_to FROM campaign_dispatch_ledger d
                              JOIN campaign_candidates c ON c.candidate_id=d.candidate_id AND c.campaign_id=d.campaign_id
                              JOIN campaigns p ON p.campaign_id=d.campaign_id
                              WHERE d.campaign_id=? AND d.stage='true_wfo' ''', (cid,))
        for row in rows:
            try:
                payload = json.loads(row['trial_identity'])
                if payload.get('plan_bound') is not True:
                    continue
                grid, replay, actual = (payload[k] for k in ('grid_plan_sha256', 'replay_identity', 'plan_digest'))
                if not all(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value)
                           for value in (grid, replay, actual, payload.get('yaml_sha256'))):
                    continue
                hint = payload.get('selection_plan_digest')
                if ('selection_plan_digest' in payload
                        and (not isinstance(hint, str) or not re.fullmatch(r'[0-9a-f]{64}', hint))):
                    continue
                approval = row['approved_params_sha256']
                if not isinstance(approval, str) or not re.fullmatch(r'[0-9a-f]{64}', approval):
                    continue
                if compute_params_sha256(row['params_json']) != approval:
                    continue
                candidate_key = (cid, row['candidate_id'])
                if candidate_key not in grids:
                    try:
                        full = view.get_candidate_full(row['candidate_id'])
                        if (full is None or full['campaign_id'] != cid or full['owner_approval_ts_ms'] is None
                                or full['approved_params_sha256'] != approval):
                            raise ValueError('missing frozen grid approval')
                        version = view.get_strategy_version(full['yaml_sha256'])
                        minted = version['yaml_bytes'] if version is not None else Path(full['yaml_path']).read_bytes()
                        base = pre_mint_base_yaml(view, cid, row['candidate_id'], minted, full['yaml_sha256'])
                        declarations = json.loads(row['params_json'])
                        opt = validate_declaration({**declarations['optimization'],
                                                    'shortlist_k': declarations['optimization'].get('shortlist_k', 2)})
                        plan, _ = build_grid_plan(base, opt['parameters'], opt['max_points'], load_strategy=parse_strategy_dict)
                        grids[candidate_key] = plan['plan_sha256']
                    except Exception:
                        grids[candidate_key] = None
                if grid != grids[candidate_key]:
                    continue
                window = (row['is_from'], row['is_to'])
                if plan_digest(grid, window, replay, approval) != actual:
                    continue
                params = json.loads(row['params_json'])
                params['true_wfo']['budget_margin'] = 0.0
                neutral = compute_params_sha256(json.dumps(params))
                budget_free = plan_digest(grid, window, replay, neutral)
                if hint is not None and hint != budget_free:
                    continue
                plans[(cid, row['dispatch_id'])] = budget_free
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
    return plans


def projection(conn, campaign_id):
    """Calculate the same projection from atomic evidence without writing in read snapshots."""
    campaigns = conn.execute('''SELECT p.campaign_id FROM campaigns p
        JOIN campaigns target ON target.campaign_id=? AND target.symbol=p.symbol
        WHERE p.is_from <= target.is_to AND p.is_to >= target.is_from
        ORDER BY p.campaign_id''', (campaign_id,)).fetchall()
    sources = {}
    cost_plans = _verified_cost_plans(conn, campaigns)
    historical = list(_attempts(conn, campaign_id))
    identities = {attempt[3] for attempt in historical}
    stages = {stage: {attempt[3] for attempt in historical if attempt[4] == stage}
              for stage in ('cribado', 'replay')}
    validation_runs = 0
    for campaign in campaigns:
        cid = campaign['campaign_id']
        rows = conn.execute('SELECT * FROM campaign_dispatch_ledger WHERE campaign_id=?', (cid,)).fetchall()
        sources[cid] = 'ledger+historical' if rows else 'historical'
        for row in rows:
            outcome = row['outcome']
            if outcome == 'not_started':
                continue
            if row['trial_class'] == 'validation':
                validation_runs += 1
                continue
            # Count successful gate outcomes through their historical receipt only.
            # Crashed/ENGINE_ERROR work has no countable receipt: union its canonical
            # identity with historical hashes, including across campaigns.
            if row['stage'] not in ('optimization', 'true_wfo') and outcome not in (None, 'ENGINE_ERROR'):
                continue
            if row['stage'] == 'true_wfo' and (cid, row['dispatch_id']) not in cost_plans:
                # No row may inherit another dispatch's verified binding.
                identity = _digest({'unverified_true_wfo_dispatch': [cid, row['dispatch_id']]})
            elif row['trial_identity'].startswith('{'):
                try:
                    payload = json.loads(row['trial_identity'])
                    _digest(payload)
                except (TypeError, ValueError, OverflowError):
                    identity = _digest({'unprojectable_dispatch': [cid, row['dispatch_id']]})
                    identities.add(identity)
                    if row['stage'] in stages:
                        stages[row['stage']].add(identity)
                    continue
                if isinstance(payload, dict):
                    if row['stage'] == 'optimization':
                        payload.pop('plan_digest', None)
                    elif row['stage'] == 'true_wfo':
                        # Only a producer-verified bound plan can substitute for
                        # the Replay identity. Unknown/historical bindings keep it.
                        bound = payload.pop('plan_bound', None) is True
                        payload.pop('grid_plan_sha256', None)
                        payload.pop('selection_plan_digest', None)
                        budget_free = cost_plans.get((cid, row['dispatch_id'])) if bound else None
                        if budget_free is not None:
                            payload['plan_digest'] = budget_free
                            payload.pop('replay_identity', None)
                        elif bound:
                            # Never borrow another row's verification: an
                            # unverified claimed binding counts on its own.
                            payload = {'unverified_true_wfo_dispatch': [cid, row['dispatch_id']]}
                        for key in ('exit_model', 'output_hashes', 'output_hashes_json'):
                            payload.pop(key, None)
                identity = _digest(payload)
            else:
                identity = _digest(row['trial_identity'])
            identities.add(identity)
            if row['stage'] in stages:
                stages[row['stage']].add(identity)
    return {'trials': len(identities), 'selection_trials': len(identities),
            'validation_runs': validation_runs, 'sources': sources,
            'scope_note': 'search cost counts this database only',
            'by_stage_family': {stage: len(values) for stage, values in stages.items()}}


class SearchCostStore:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        conn = _open_db(self.db_path)
        try:
            conn.execute(_DDL)
        finally:
            conn.close()

    def record_attempt(self, campaign_id):
        """Idempotently materialize all eligible committed gate results."""
        conn = _open_db(self.db_path)
        try:
            conn.execute('BEGIN IMMEDIATE')
            for attempt in _attempts(conn, campaign_id):
                conn.execute('INSERT OR IGNORE INTO campaign_search_attempts VALUES (?,?,?,?,?,?,?,?,?,?,?)', attempt)
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise
        finally:
            conn.close()

    def count_trials(self, campaign_id):
        return self.summary(campaign_id)['trials']

    def summary(self, campaign_id):
        self.record_attempt(campaign_id)
        conn = _open_db(self.db_path, read_only=True)
        try:
            return projection(conn, campaign_id)
        finally:
            conn.close()
