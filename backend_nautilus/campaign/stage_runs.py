"""Durable campaign stage ownership with conservative process recovery."""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from backend_nautilus.campaign.schema import CREATE_CAMPAIGN_STAGE_RUNS, CREATE_CAMPAIGN_STAGE_RUNS_ACTIVE_INDEX

from backend_nautilus.campaign.process_identity import ProbeError
from backend_nautilus.campaign.store import CampaignStore, _open_db


def dual_replay_evidence_ref(gate_result_id, models):
    """Seal the model-indexed receipt independently of its mutable details."""
    encoded = json.dumps(models, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('utf-8')
    return f'dual-replay-v1:{gate_result_id}:{hashlib.sha256(encoded).hexdigest()}'


def verify_replay_snapshots(models):
    """Verify producer-sealed model snapshots and reject cross-model companions."""
    if not isinstance(models, dict) or set(models) != {'native', 'legacy'}:
        raise ValueError('invalid dual replay models')
    payloads, companions = [], []
    for name, tag in (('native', 'native_bracket'), ('legacy', 'bar_close_heuristic')):
        model = models[name]
        raw = Path(model['artifact_path']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != model['artifact_sha256']:
            raise ValueError(f'{name} metrics snapshot digest mismatch')
        payload = json.loads(raw)
        if payload.get('exit_model') != tag:
            raise ValueError(f'{name} exit model mismatch')
        seals, refs = payload.get('companion_sha256'), model['companion_artifacts']
        if not isinstance(seals, dict) or not isinstance(refs, dict) or set(refs) != {'equity', 'trades'}:
            raise ValueError(f'{name} companion seals missing')
        content = {}
        for key in ('equity', 'trades'):
            data = Path(refs[key]['path']).read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if digest != refs[key]['sha256'] or digest != seals.get(key):
                raise ValueError(f'{name} {key} companion digest mismatch')
            content[key] = data
        payloads.append(payload)
        companions.append(content)
    from backend_nautilus.campaign.maker_replay import LIMIT_FILL_RULE, maker_metrics

    rules = [payload.get('limit_fill_rule') for payload in payloads]
    if any(rule is not None for rule in rules) and rules != [LIMIT_FILL_RULE, LIMIT_FILL_RULE]:
        raise ValueError('both maker Replay lanes must use the Campaign cross fill rule')
    duplicates = [key for key in ('equity', 'trades') if companions[0][key] == companions[1][key]]
    if duplicates:
        # Equal results are legitimate when neither run reaches an exit
        # governed by the differing models. Maker TP can rest in both lanes:
        # a legacy venue TP fill is the evidence, not just maker entry opt-in.
        bracket_exits = {'stop_loss', 'take_profit_1', 'take_profit_2', 'trailing_stop'}
        legacy_tp = maker_metrics(payloads[1]).get('limit_execution', {}).get('by_leg', {}).get('tp', {})
        if rules[1] == LIMIT_FILL_RULE and sum(legacy_tp.get(k, 0) for k in ('maker_fill_count', 'taker_fill_count')) > 0:
            bracket_exits -= {'take_profit_1', 'take_profit_2'}
        for content in companions:
            trades = json.loads(content['trades'])
            if not isinstance(trades, list) or any(
                not isinstance(trade, dict) or not isinstance(trade.get('exit_reason'), str)
                or not trade['exit_reason'] or trade['exit_reason'] in bracket_exits
                for trade in trades
            ):
                raise ValueError(f'legacy exit model failed: {duplicates[0]} duplicates native')
    return payloads


def verify_dual_pair(stage, models):
    """Verify both sealed snapshots and their common run identity."""
    if not isinstance(models, dict) or set(models) != {'native', 'legacy'}:
        raise ValueError('invalid dual models')
    source_key = 'source_results_dir' if stage == 'replay' else 'source_path'
    native, legacy = models['native'], models['legacy']
    if not native.get(source_key) or not legacy.get(source_key) or native[source_key] == legacy[source_key]:
        raise ValueError('exit model outputs share or lack a source path')
    if stage == 'replay':
        payloads = verify_replay_snapshots(models)
        keys = ('strategy', 'strategy_yaml_sha256', 'date_from', 'date_to',
                'execution_mode', 'capital', 'leverage', 'slippage_pct', 'fees_pct')
        mismatch = [key for key in keys if payloads[0].get(key) != payloads[1].get(key)]
        if mismatch:
            raise ValueError(f'replay identity mismatch: {", ".join(mismatch)}')
        return
    if stage != 'wfo':
        raise ValueError('invalid dual stage')
    payloads = []
    for name, tag in (('native', 'native_bracket'), ('legacy', 'bar_close_heuristic')):
        model = models[name]
        raw = Path(model['artifact_path']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != model['artifact_sha256']:
            raise ValueError(f'{name} snapshot digest mismatch')
        payload = json.loads(raw)
        if not wfo_exit_model_matches(payload, tag):
            raise ValueError(f'{name} snapshot exit model mismatch')
        payloads.append(payload)
    if not wfo_pair_matches(*payloads) or payloads[0].get('strategy_yaml_sha256') != payloads[1].get('strategy_yaml_sha256'):
        raise ValueError('WFO run identity or fold windows mismatch')


def verified_dual_replay(store, campaign_id, candidate_id, gate_id=None, *, require_seal=True):
    """Require a sealed, transition-backed PASS and revalidate its evidence."""
    conn = store._conn
    try:
        row = conn.execute("""SELECT g.* FROM campaign_gate_results g
            JOIN campaign_transitions t ON t.gate_result_id=g.id
            AND t.campaign_id=g.campaign_id AND t.candidate_id=g.candidate_id
            WHERE g.campaign_id=? AND g.candidate_id=? AND g.gate_id='replay'
            AND g.verdict='PASS' AND t.to_state='REPLAY_PASSED'
            ORDER BY g.id DESC LIMIT 1""", (campaign_id, candidate_id)).fetchone()
        if row is None or (gate_id is not None and row['id'] != gate_id):
            return False
        models = json.loads(row['details_json'])['exit_models']
        seal = dual_replay_evidence_ref(row['id'], models)
        if require_seal and not conn.execute("""SELECT 1 FROM campaign_stage_runs WHERE campaign_id=?
            AND candidate_id=? AND stage='replay' AND status='COMPLETE' AND evidence_ref=?""",
            (campaign_id, candidate_id, seal)).fetchone():
            return False
        verify_replay_snapshots(models)
        from backend_nautilus.campaign.reporting import _verify_artifact_hash, _verify_artifact_refs
        from backend_nautilus.campaign.performance import _companion_binding, _check_sealed_ref
        if not isinstance(models, dict) or set(models) != {'native', 'legacy'}:
            return False
        candidate = store.get_candidate(candidate_id)
        payloads = []
        for name, tag in (('native', 'native_bracket'), ('legacy', 'bar_close_heuristic')):
            model = models[name]
            if not isinstance(model, dict) or model.get('verdict') != 'PASS':
                return False
            metric_row = {'artifact_path': model['artifact_path'],
                          'artifact_sha256': model['artifact_sha256'], 'gate_id': 'replay'}
            raw = _verify_artifact_hash(candidate_id=candidate_id, gate_id='replay', row=metric_row)
            payload = json.loads(raw)
            if not isinstance(payload, dict) or payload.get('exit_model') != tag:
                return False
            if payload.get('strategy_yaml_sha256') != candidate['yaml_sha256']:
                return False
            refs = model['companion_artifacts']
            if not isinstance(refs, dict) or set(refs) != {'equity', 'trades'}:
                return False
            if not _companion_binding(metric_row, model, refs, candidate_id):
                return False
            _verify_artifact_refs(candidate_id=candidate_id, gate_id='replay', refs=refs,
                                  required=('equity', 'trades'))
            for key, ref in refs.items():
                _check_sealed_ref(payload, key, ref)
            payloads.append(payload)
        native, legacy = models['native'], models['legacy']
        if (native['artifact_path'] != row['artifact_path'] or native['artifact_sha256'] != row['artifact_sha256']
                or native['source_results_dir'] == legacy['source_results_dir']):
            return False
        return all(payloads[0].get(key) == payloads[1].get(key)
                   for key in ('strategy', 'date_from', 'date_to'))
    except Exception:
        return False


def wfo_policy_binding(brief):
    if not isinstance(brief, dict):
        raise ValueError('invalid campaign brief')
    if 'wfo_policy' not in brief:
        return None
    policy = brief['wfo_policy']
    if not isinstance(policy, dict) or not all(isinstance(policy.get(k), str) and policy[k] for k in ('version', 'usable_from', 'usable_to')):
        raise ValueError('invalid pinned WFO policy')
    if policy['version'] != 'btc-wfo-tf-v1':
        raise ValueError('unknown WFO policy version')
    encoded = json.dumps(policy, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('utf-8')
    return {'version': policy['version'], 'sha256': hashlib.sha256(encoded).hexdigest(),
            'usable_from': policy['usable_from'], 'usable_to': policy['usable_to']}


def attach_wfo_policy_binding(models, binding):
    if binding is None:
        return models
    return {name: {**model, 'wfo_policy_binding': binding} for name, model in models.items()}


def campaign_wfo_seal(conn, campaign_id):
    """Return policy and seal digest; no row retains the legacy brief behavior."""
    row = conn.execute('SELECT brief_json FROM campaigns WHERE campaign_id=?', (campaign_id,)).fetchone()
    if row is None:
        return None, None
    brief = json.loads(row['brief_json'])
    table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_wfo_policy_seals'").fetchone()
    seal = conn.execute('SELECT sealed_json, sha256 FROM campaign_wfo_policy_seals WHERE campaign_id=?', (campaign_id,)).fetchone() if table else None
    if seal is None:
        return brief.get('wfo_policy'), None
    raw, digest = seal['sealed_json'], seal['sha256']
    if hashlib.sha256(raw.encode('utf-8')).hexdigest() != digest:
        raise ValueError('WFO policy seal hash mismatch')
    document = json.loads(raw)
    if not isinstance(document, dict) or set(document) != {'policy'}:
        raise ValueError('invalid WFO policy seal')
    policy = document['policy']
    brief_policy = json.dumps(brief.get('wfo_policy'), sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
    sealed_policy = json.dumps(policy, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
    if brief_policy != sealed_policy or (policy is None and 'wfo_policy' in brief):
        raise ValueError('campaign WFO policy differs from immutable seal')
    if policy is not None and (not isinstance(policy, dict) or policy.get('version') != 'btc-wfo-tf-v1'):
        raise ValueError('unknown WFO policy version')
    return policy, digest


def _campaign_wfo_binding(conn, campaign_id, candidate_id):
    policy, digest = campaign_wfo_seal(conn, campaign_id)
    binding = wfo_policy_binding({'wfo_policy': policy}) if policy is not None else None
    if binding is not None and digest is not None:
        binding = {**binding, 'campaign_id': campaign_id, 'candidate_id': candidate_id, 'seal_sha256': digest, 'geometry': {key: policy[key] for key in ('n_folds', 'is_days', 'oos_days', 'purge', 'embargo')}}
    return binding


def _wfo_binding_matches(models, binding, payloads):
    for name, payload in zip(('native', 'legacy'), payloads):
        if models[name].get('wfo_policy_binding') != binding:
            logging.getLogger(__name__).warning('WFO policy binding mismatch for %s', name)
            return False
        if binding is not None:
            run = payload.get('run', {})
            if run.get('date_from') != binding['usable_from'] or run.get('date_to') != binding['usable_to']:
                logging.getLogger(__name__).warning('WFO policy bounds mismatch for %s', name)
                return False
            if 'geometry' in binding:
                from backend_nautilus.analysis.wfo.purged_folds import generate_folds
                geometry = binding['geometry']
                folds = generate_folds(binding['usable_from'], binding['usable_to'],
                    k_folds=geometry['n_folds'], is_days=geometry['is_days'], oos_days=geometry['oos_days'],
                    purge_days=geometry['purge'], embargo_days=geometry['embargo'])
                expected = [([fold.is_from, fold.is_to], [fold.oos_from, fold.oos_to]) for fold in folds]
                actual = [(fold['is_window'], fold['oos_window']) for fold in payload['folds']]
                if actual != expected:
                    return False
    return True


def dual_wfo_evidence_ref(gate_result_id, models):
    encoded = json.dumps(models, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('utf-8')
    return f'dual-wfo-v1:{gate_result_id}:{hashlib.sha256(encoded).hexdigest()}'


def wfo_exit_model_matches(payload, expected):
    folds = payload.get('folds') if isinstance(payload, dict) else None
    return (isinstance(folds, list) and bool(folds) and
            all(isinstance(fold, dict) and all(
                isinstance(fold.get(key), dict) and fold[key].get('exit_model') == expected
                for key in ('is_metrics', 'oos_metrics')) for fold in folds))


def wfo_pair_matches(native, legacy):
    """Use identical run identity and ordered fold windows for both models."""
    try:
        return (native.get('run') == legacy.get('run') and
                [(f['is_window'], f['oos_window']) for f in native['folds']] ==
                [(f['is_window'], f['oos_window']) for f in legacy['folds']])
    except (KeyError, TypeError, AttributeError):
        return False


def verified_dual_wfo(store, campaign_id, candidate_id, *, require_seal=True):
    try:
        row = store._conn.execute("""SELECT g.* FROM campaign_gate_results g
            JOIN campaign_transitions t ON t.gate_result_id=g.id
            AND t.campaign_id=g.campaign_id AND t.candidate_id=g.candidate_id
            WHERE g.campaign_id=? AND g.candidate_id=? AND g.gate_id='wfo'
            AND g.verdict='PASS' AND t.to_state='WFO_PASSED'
            ORDER BY g.id DESC LIMIT 1""", (campaign_id, candidate_id)).fetchone()
        if row is None:
            return False
        models = json.loads(row['details_json'])['exit_models']
        if not isinstance(models, dict) or set(models) != {'native', 'legacy'}:
            return False
        seal = dual_wfo_evidence_ref(row['id'], models)
        if require_seal and not store._conn.execute("""SELECT 1 FROM campaign_stage_runs WHERE campaign_id=?
            AND candidate_id=? AND stage='wfo' AND status='COMPLETE' AND evidence_ref=?""",
            (campaign_id, candidate_id, seal)).fetchone():
            return False
        candidate = store.get_candidate(candidate_id)
        payloads = []
        for name, tag in (('native', 'native_bracket'), ('legacy', 'bar_close_heuristic')):
            model = models[name]
            if model.get('verdict') != 'PASS':
                return False
            raw = Path(model['artifact_path']).read_bytes()
            if hashlib.sha256(raw).hexdigest() != model['artifact_sha256']:
                return False
            payload = json.loads(raw)
            if payload.get('strategy_yaml_sha256') != candidate['yaml_sha256'] or not wfo_exit_model_matches(payload, tag):
                return False
            payloads.append(payload)
        native, legacy = models['native'], models['legacy']
        if (native['artifact_path'] != row['artifact_path'] or native['artifact_sha256'] != row['artifact_sha256']
                or native['source_path'] == legacy['source_path']):
            return False
        return wfo_pair_matches(*payloads) and _wfo_binding_matches(models, _campaign_wfo_binding(store._conn, campaign_id, candidate_id), payloads)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def _verified_wfo_recovery(ref, input_sha256, binding=None):
    """Validate both sealed model snapshots before reusing an interrupted run."""
    try:
        if not ref.startswith('dual-wfo-recovery-v1:'):
            return None
        models = json.loads(ref[len('dual-wfo-recovery-v1:'):])
        if set(models) != {'native', 'legacy'}:
            return None
        payloads = []
        for name, tag in (('native', 'native_bracket'), ('legacy', 'bar_close_heuristic')):
            item = models[name]
            raw = Path(item['artifact_path']).read_bytes()
            if hashlib.sha256(raw).hexdigest() != item['artifact_sha256']:
                return None
            payload = json.loads(raw)
            if payload.get('strategy_yaml_sha256') != input_sha256 or not wfo_exit_model_matches(payload, tag):
                return None
            payloads.append(payload)
        if (models['native']['source_path'] == models['legacy']['source_path'] or
                models['native']['artifact_path'] == models['legacy']['artifact_path'] or
                not wfo_pair_matches(*payloads) or not _wfo_binding_matches(models, binding, payloads)):
            return None
        return models
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


class StageRunError(RuntimeError):
    """The requested transition is not authorized or cannot be proven safe."""


@dataclass(frozen=True)
class ClaimResult:
    run: dict | None
    acquired: bool
    reason: str


class StageRunStore:
    def __init__(self, db_path, clock, probe):
        self.db_path, self.clock, self.probe = str(db_path), clock, probe
        with CampaignStore(self.db_path) as store:
            store.ensure_schema()
        with self._transaction() as conn:
            conn.execute(CREATE_CAMPAIGN_STAGE_RUNS)
            conn.execute(CREATE_CAMPAIGN_STAGE_RUNS_ACTIVE_INDEX)
            columns = {r['name'] for r in conn.execute('PRAGMA table_info(campaign_stage_runs)')}
            if 'output_ref' not in columns:
                conn.execute('ALTER TABLE campaign_stage_runs ADD COLUMN output_ref TEXT')

    @contextmanager
    def _transaction(self):
        conn = _open_db(self.db_path)
        try:
            conn.execute('BEGIN IMMEDIATE')
            try:
                yield conn
                conn.execute('COMMIT')
            except BaseException:
                conn.execute('ROLLBACK')
                raise
        finally:
            conn.close()

    def _observed(self, pid, created_at):
        if pid is None:
            return 'gone'
        identity = self.probe.identity(pid)
        if not identity.alive:
            return 'gone'
        if identity.created_at is None or created_at is None:
            raise ProbeError('creation time unavailable')
        return 'alive' if identity.created_at == created_at else 'gone'

    def claim(self, campaign_id, candidate_id, stage, plan_sha256, input_sha256,
              owner_id, lease_ms, deadline_ms=None, expected_state=None):
        if lease_ms <= 0 or not all((campaign_id, candidate_id, stage, plan_sha256, input_sha256, owner_id)):
            raise ValueError('invalid claim')
        with self._transaction() as conn:
            now = self.clock()
            if expected_state is not None:
                candidate = conn.execute(
                    'SELECT state FROM campaign_candidates WHERE campaign_id=? AND candidate_id=?',
                    (campaign_id, candidate_id),
                ).fetchone()
                if candidate is None or candidate['state'] != expected_state:
                    return ClaimResult(None, False, 'state_changed')
            if deadline_ms is not None and now >= deadline_ms:
                return ClaimResult(None, False, 'deadline_exceeded')
            complete = conn.execute("SELECT * FROM campaign_stage_runs WHERE campaign_id=? AND candidate_id=? AND stage=? AND plan_sha256=? AND input_sha256=? AND status='COMPLETE' ORDER BY attempt DESC LIMIT 1", (campaign_id, candidate_id, stage, plan_sha256, input_sha256)).fetchone()
            if complete:
                return ClaimResult(dict(complete), False, 'already_complete')
            row = conn.execute("SELECT * FROM campaign_stage_runs WHERE candidate_id=? AND stage=? AND status IN ('SPAWNING','RUNNING')", (candidate_id, stage)).fetchone()
            proof = None
            if row:
                if row['recovery_proof_json']:
                    try:
                        if json.loads(row['recovery_proof_json']).get('cleanup_unconfirmed'):
                            return ClaimResult(dict(row), False, 'cleanup_unconfirmed')
                    except (ValueError, AttributeError):
                        return ClaimResult(dict(row), False, 'identity_unknown')
                try:
                    owner = self._observed(row['owner_pid'], row['owner_created_at'])
                    if owner == 'alive':
                        reason = 'deadline_exceeded' if row['deadline_at_ms'] is not None and now >= row['deadline_at_ms'] else 'in_progress'
                        return ClaimResult(dict(row), False, reason)
                    if row['status'] == 'SPAWNING':
                        return ClaimResult(dict(row), False, 'spawn_ambiguous')
                    child = self._observed(row['child_pid'], row['child_created_at'])
                    if child == 'alive':
                        return ClaimResult(dict(row), False, 'orphan_child_running')
                    proof = {'owner': {'pid': row['owner_pid'], 'created_at': row['owner_created_at'], 'observed': owner}, 'child': {'pid': row['child_pid'], 'created_at': row['child_created_at'], 'observed': child}, 'at_ms': now}
                except ProbeError:
                    return ClaimResult(dict(row), False, 'identity_unknown')
            try:
                pid, identity = self.probe.current_identity()
                if not identity.alive or identity.created_at is None:
                    raise ProbeError('current process identity unavailable')
            except ProbeError:
                return ClaimResult(dict(row) if row else None, False, 'identity_unknown')
            if (row and stage == 'wfo' and row['plan_sha256'] == plan_sha256 and
                    row['input_sha256'] == input_sha256 and row['output_ref'] and
                    _verified_wfo_recovery(row['output_ref'], input_sha256, _campaign_wfo_binding(conn, campaign_id, candidate_id))):
                proof['reused_output'] = row['output_ref']
                conn.execute("UPDATE campaign_stage_runs SET owner_id=?, owner_pid=?, owner_created_at=?, heartbeat_at_ms=?, lease_expires_at_ms=?, deadline_at_ms=?, recovery_proof_json=? WHERE run_id=?", (owner_id, pid, identity.created_at, now, now + lease_ms, deadline_ms, json.dumps(proof, sort_keys=True), row['run_id']))
                result = conn.execute('SELECT * FROM campaign_stage_runs WHERE run_id=?', (row['run_id'],)).fetchone()
                return ClaimResult(dict(result), True, 'recovered_dual_wfo')
            # A single Replay output cannot prove a dual-model stage. After
            # proving both old processes gone, abandon it and rerun both models.
            if row and stage not in ('replay', 'wfo') and row['plan_sha256'] == plan_sha256 and row['input_sha256'] == input_sha256 and row['output_ref']:
                path = Path(row['output_ref'])
                artifact = path / 'metrics.json' if row['stage'] in ('cribado', 'replay', 'oos') else path
                try:
                    with artifact.open(encoding='utf-8') as handle:
                        valid = isinstance(json.load(handle), dict)
                except (OSError, ValueError):
                    valid = False
                if valid:
                    proof['reused_output'] = row['output_ref']
                    conn.execute("UPDATE campaign_stage_runs SET owner_id=?, owner_pid=?, owner_created_at=?, heartbeat_at_ms=?, lease_expires_at_ms=?, deadline_at_ms=?, recovery_proof_json=? WHERE run_id=?", (owner_id, pid, identity.created_at, now, now + lease_ms, deadline_ms, json.dumps(proof, sort_keys=True), row['run_id']))
                    result = conn.execute('SELECT * FROM campaign_stage_runs WHERE run_id=?', (row['run_id'],)).fetchone()
                    return ClaimResult(dict(result), True, 'recovered_output')
            if row:
                conn.execute("UPDATE campaign_stage_runs SET status='ABANDONED', completed_at_ms=?, recovery_proof_json=? WHERE run_id=?", (now, json.dumps(proof, sort_keys=True), row['run_id']))
            attempt = conn.execute('SELECT COALESCE(MAX(attempt),0)+1 FROM campaign_stage_runs WHERE candidate_id=? AND stage=?', (candidate_id, stage)).fetchone()[0]
            run_id = uuid.uuid4().hex
            conn.execute("INSERT INTO campaign_stage_runs (run_id,campaign_id,candidate_id,stage,plan_sha256,input_sha256,status,owner_id,owner_pid,owner_created_at,heartbeat_at_ms,lease_expires_at_ms,deadline_at_ms,attempt,created_at_ms) VALUES (?,?,?,?,?,?,'SPAWNING',?,?,?,?,?,?,?,?)", (run_id, campaign_id, candidate_id, stage, plan_sha256, input_sha256, owner_id, pid, identity.created_at, now, now + lease_ms, deadline_ms, attempt, now))
            CampaignStore._append_event_on_connection(
                conn, campaign_id=campaign_id, candidate_id=candidate_id,
                kind='stage_started', stage=stage, payload={'attempt': attempt}, at_ms=now,
                stage_run_id=run_id, dedup_key='stage_started:' + run_id)
            result = conn.execute('SELECT * FROM campaign_stage_runs WHERE run_id=?', (run_id,)).fetchone()
            return ClaimResult(dict(result), True, 'acquired')

    def recover_committed(self, campaign_id, candidate_id, stage):
        """Seal a committed, independently reverified pair after an interrupted finish."""
        from types import SimpleNamespace
        verify = verified_dual_replay if stage == 'replay' else verified_dual_wfo
        state = 'REPLAY_PASSED' if stage == 'replay' else 'WFO_PASSED'
        prefix = dual_replay_evidence_ref if stage == 'replay' else dual_wfo_evidence_ref
        with self._transaction() as conn:
            candidate = conn.execute('SELECT * FROM campaign_candidates WHERE campaign_id=? AND candidate_id=?',
                                     (campaign_id, candidate_id)).fetchone()
            if not candidate or candidate['state'] != state:
                return False
            view = SimpleNamespace(_conn=conn, get_candidate=lambda cid: candidate if cid == candidate_id else None)
            if verify(view, campaign_id, candidate_id):
                return True
            row = conn.execute("""SELECT g.* FROM campaign_gate_results g JOIN campaign_transitions t
                ON t.gate_result_id=g.id AND t.candidate_id=g.candidate_id AND t.campaign_id=g.campaign_id
                WHERE g.campaign_id=? AND g.candidate_id=? AND g.gate_id=? AND g.verdict='PASS'
                AND t.to_state=? ORDER BY g.id DESC LIMIT 1""", (campaign_id, candidate_id, stage, state)).fetchone()
            run = conn.execute("""SELECT * FROM campaign_stage_runs WHERE campaign_id=? AND candidate_id=?
                AND stage=? ORDER BY attempt DESC LIMIT 1""", (campaign_id, candidate_id, stage)).fetchone()
            if not row or not run or run['input_sha256'] != candidate['yaml_sha256'] or run['status'] == 'COMPLETE':
                return False
            if run['status'] in ('SPAWNING', 'RUNNING'):
                try:
                    if self._observed(run['owner_pid'], run['owner_created_at']) != 'gone' or self._observed(run['child_pid'], run['child_created_at']) != 'gone':
                        return False
                except ProbeError:
                    return False
            elif run['status'] != 'FAILED':
                return False
            if not verify(view, campaign_id, candidate_id, require_seal=False):
                return False
            details = json.loads(row['details_json'])
            if details.get('stage_run_id') != run['run_id']:
                return False
            models = details['exit_models']
            seal = prefix(row['id'], models)
            conn.execute("UPDATE campaign_stage_runs SET status='COMPLETE', completed_at_ms=?, evidence_ref=? WHERE run_id=?",
                         (self.clock(), seal, run['run_id']))
            return True

    def _owned(self, conn, run_id, owner_id):
        row = conn.execute('SELECT * FROM campaign_stage_runs WHERE run_id=?', (run_id,)).fetchone()
        if not row or row['owner_id'] != owner_id or row['status'] not in ('SPAWNING', 'RUNNING'):
            raise StageRunError('run is not active or owned')
        try:
            pid, identity = self.probe.current_identity()
            if pid != row['owner_pid'] or not identity.alive or identity.created_at is None or identity.created_at != row['owner_created_at']:
                raise StageRunError('process is not the owner')
        except ProbeError as exc:
            raise StageRunError('owner identity unknown') from exc
        return row

    def mark_spawned(self, run_id, owner_id, child_pid, child_created_at):
        if not child_pid or child_created_at is None:
            raise ValueError('child identity required')
        with self._transaction() as conn:
            row = self._owned(conn, run_id, owner_id)
            if row['status'] != 'SPAWNING':
                raise StageRunError('run already spawned')
            conn.execute("UPDATE campaign_stage_runs SET status='RUNNING', child_pid=?, child_created_at=? WHERE run_id=?", (child_pid, child_created_at, run_id))

    def prepare_next_child(self, run_id, owner_id):
        """Rearm only after proving the previous child is gone."""
        with self._transaction() as conn:
            row = self._owned(conn, run_id, owner_id)
            if row['child_pid'] is not None:
                try:
                    if self._observed(row['child_pid'], row['child_created_at']) != 'gone':
                        raise StageRunError('previous child still alive')
                except ProbeError as exc:
                    raise StageRunError('previous child identity unknown') from exc
            conn.execute("UPDATE campaign_stage_runs SET status='SPAWNING', child_pid=NULL, child_created_at=NULL, output_ref=NULL WHERE run_id=?", (run_id,))

    def set_output(self, run_id, owner_id, output_ref):
        with self._transaction() as conn:
            self._owned(conn, run_id, owner_id)
            conn.execute('UPDATE campaign_stage_runs SET output_ref=? WHERE run_id=?', (str(Path(output_ref).resolve()), run_id))

    def set_dual_wfo_output(self, run_id, owner_id, models):
        ref = 'dual-wfo-recovery-v1:' + json.dumps(models, sort_keys=True, separators=(',', ':'))
        with self._transaction() as conn:
            row = self._owned(conn, run_id, owner_id)
            if row['stage'] != 'wfo' or not _verified_wfo_recovery(ref, row['input_sha256'], _campaign_wfo_binding(conn, row['campaign_id'], row['candidate_id'])):
                raise StageRunError('invalid dual WFO recovery evidence')
            conn.execute('UPDATE campaign_stage_runs SET output_ref=? WHERE run_id=?', (ref, run_id))

    def mark_cleanup_unconfirmed(self, run_id, owner_id):
        with self._transaction() as conn:
            self._owned(conn, run_id, owner_id)
            conn.execute('UPDATE campaign_stage_runs SET recovery_proof_json=? WHERE run_id=?',
                         (json.dumps({'cleanup_unconfirmed': True}), run_id))

    def heartbeat(self, run_id, owner_id, lease_ms):
        if lease_ms <= 0:
            raise ValueError('lease must be positive')
        with self._transaction() as conn:
            self._owned(conn, run_id, owner_id)
            now = self.clock()
            conn.execute('UPDATE campaign_stage_runs SET heartbeat_at_ms=?, lease_expires_at_ms=? WHERE run_id=?', (now, now + lease_ms, run_id))

    def _finish(self, run_id, owner_id, status, evidence_ref=None):
        with self._transaction() as conn:
            self._owned(conn, run_id, owner_id)
            conn.execute('UPDATE campaign_stage_runs SET status=?, completed_at_ms=?, evidence_ref=? WHERE run_id=?', (status, self.clock(), evidence_ref, run_id))

    def complete(self, run_id, owner_id, evidence_ref=None):
        self._finish(run_id, owner_id, 'COMPLETE', evidence_ref)

    def fail(self, run_id, owner_id):
        self._finish(run_id, owner_id, 'FAILED')

    def release(self, run_id, owner_id):
        self._finish(run_id, owner_id, 'RELEASED')

    def operator_release(self, run_id, confirm_no_child):
        if confirm_no_child is not True:
            raise StageRunError('confirmation required')
        with self._transaction() as conn:
            row = conn.execute('SELECT * FROM campaign_stage_runs WHERE run_id=?', (run_id,)).fetchone()
            if not row or row['status'] not in ('SPAWNING', 'RUNNING'):
                raise StageRunError('run is not active')
            try:
                if self._observed(row['owner_pid'], row['owner_created_at']) == 'alive':
                    raise StageRunError('owner still alive')
            except ProbeError as exc:
                raise StageRunError('owner identity unknown') from exc
            now = self.clock()
            proof = json.dumps({'operator_asserted_no_child': True, 'at_ms': now}, sort_keys=True)
            conn.execute("UPDATE campaign_stage_runs SET status='ABANDONED', completed_at_ms=?, recovery_proof_json=? WHERE run_id=?", (now, proof, run_id))

    def list_runs(self, candidate_id=None):
        conn = _open_db(self.db_path, read_only=True)
        try:
            if candidate_id is None:
                rows = conn.execute('SELECT * FROM campaign_stage_runs ORDER BY rowid').fetchall()
            else:
                rows = conn.execute('SELECT * FROM campaign_stage_runs WHERE candidate_id=? ORDER BY rowid', (candidate_id,)).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()
