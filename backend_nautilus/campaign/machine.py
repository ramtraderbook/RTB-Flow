"""Maquina de estados de la capa de gobierno de campanas (design.md D-2/D-3;
spec `campaign-state-machine` + `campaign-gate-writeonce`).

Tres entrypoints publicos, cada uno el UNICO camino hacia su porcion del
mapa de ownership (spec `campaign-gate-writeonce` "Exhaustive And
Non-Overlapping State Ownership Map"):

- `transition()` -- camino generico, permitido SOLO para
  `to_state in {GENERATED, CANDIDATE_REJECTED}` (D-3). El caller provee su
  propio snapshot `from_state` (patron CAS optimista clasico).
- `apply_gate_result()` -- entrypoint FUSIONADO (D-3): persiste la evidencia
  del gate Y la transicion en UNA transaccion. Deriva `to_state` del mapa
  estatico `GATE_TARGETS` (`contracts.py`) -- nunca de un parametro que el
  caller pueda controlar directamente. Lee el `from_state` actual del
  candidato (el caller -- un gate -- no sostiene un snapshot de la maquina).
- `mint()` -- entrypoint dedicado para `MINTED` (no es una evaluacion: no
  produce `GateResult`). Precondicion G5 `OwnerApprovalMissing` + hash
  freeze del YAML. Como `transition()`, el caller provee su propio
  `from_state`.

Los TRES evaluan el mismo orden de guards G1..G6 (design.md D-2, spec
"Ordered Fail-Closed Guards Shared By Every Entrypoint"), consultando
`states.TRANSITIONS` como UNICA autoridad de legalidad de arista -- ningun
guard de este modulo decide legalidad por su cuenta.

REGLA DE IMPORTS (design.md, tabla de capas): SOLO `contracts`, `errors`,
`states`, `store` -- nunca `backend_nautilus/backtest/`,
`backend_nautilus/indicators/`, ni el motor de senales. `hashlib`/`json` son
stdlib puro (computo, no I/O de artefactos -- los bytes del YAML los lee el
caller, nunca este modulo, ver docstring de `mint()`).

Este modulo no lee reloj ni fuente aleatoria: `ts_ms` SIEMPRE lo provee el
caller, parametro requerido y sin default en los tres entrypoints (spec
`campaign-state-machine` "No Clock, No Random Source").
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace

from backend_nautilus.campaign.contracts import GATE_TARGETS, GateResult, Verdict
from backend_nautilus.campaign.errors import (
    ApprovedParametersStale,
    CampaignNotFound,
    CandidateNotFound,
    CorruptPersistedState,
    GateOwnershipError,
    IllegalTransition,
    OwnerApprovalMissing,
    UnrecognizedVerdict,
)
from backend_nautilus.campaign.states import CampaignState, TRANSITIONS
from backend_nautilus.campaign.store import CampaignStore

# G4 (design.md D-2): unicos dos targets que el camino generico puede
# escribir. Todo lo demas es gate-owned (spec campaign-gate-writeonce,
# "Exhaustive And Non-Overlapping State Ownership Map").
_GENERIC_ALLOWED_TARGETS: frozenset[CampaignState] = frozenset(
    {CampaignState.GENERATED, CampaignState.CANDIDATE_REJECTED}
)


def _guard_identity(store: CampaignStore, campaign_id: str, candidate_id: str):
    """G1 + G2 (design.md D-2). Identidad SIEMPRE antes que legalidad: no
    tiene sentido razonar sobre una arista para una fila fantasma."""
    if store.get_campaign(campaign_id) is None:
        raise CampaignNotFound(f"campaign_id={campaign_id!r} no existe")
    candidate_row = store.get_candidate(candidate_id)
    if candidate_row is None or candidate_row["campaign_id"] != campaign_id:
        # Mismatch cross-campana tratado SIEMPRE como "no existe tal
        # candidato bajo esta campana" -- nunca como escritura obsoleta
        # (spec "Cross-campaign candidate mismatch is CandidateNotFound").
        raise CandidateNotFound(
            f"candidate_id={candidate_id!r} no existe bajo "
            f"campaign_id={campaign_id!r}"
        )
    return candidate_row


def _guard_legal_edge(from_state: CampaignState, to_state: CampaignState) -> None:
    """G3 (design.md D-2). Unica fuente de legalidad: `states.TRANSITIONS`.
    Ambos terminales tienen conjunto saliente vacio -- un intento desde un
    estado terminal falla ACA, nunca via un guard dedicado."""
    if to_state not in TRANSITIONS[from_state]:
        raise IllegalTransition(
            f"{from_state.value} -> {to_state.value} no es una arista "
            f"declarada en la tabla frozen"
        )


def _guard_not_terminal(from_state: CampaignState) -> None:
    """G3, version adelantada (design.md D-2; Finding C, judgment day round
    1): un estado terminal no tiene NINGUNA arista saliente en
    `states.TRANSITIONS`, sin importar el `to_state` -- asi que se puede
    rehusar ANTES de resolver cual seria ese `to_state`. `apply_gate_result`
    necesita esta version parcial porque, para el verdict `PASS`, resolver
    `to_state` requiere primero mirar `GATE_TARGETS[gate_id]` (G4): sin este
    guard adelantado, un `gate_id` desconocido sobre un candidato YA terminal
    reportaria `GateOwnershipError` (G4) en vez de `IllegalTransition` (G3),
    invirtiendo el orden G3->G4 que el resto del modulo respeta."""
    if not TRANSITIONS[from_state]:
        raise IllegalTransition(
            f"{from_state.value} es un estado terminal, no tiene aristas "
            f"salientes -- ningun to_state es alcanzable"
        )


def _guard_verdict_recognized(verdict: Verdict) -> None:
    """Guard de entrada de `apply_gate_result` (Finding C, judgment day round
    2), anterior a G1..G6: `GateResult.verdict` no tiene validacion en
    runtime -- `dataclass(frozen=True)` no aplica el type hint `Verdict`, asi
    que un caller puede construir un `GateResult` con `verdict="ALGO_RARO"`
    (o cualquier otro valor). Sin este guard, el dispatch de mas abajo caia
    por default en la rama PASS para cualquier valor que no fuera
    `Verdict.FAIL` -- avanzando el estado del candidato ante un verdict
    inventado, exactamente lo opuesto al `fail-closed` que el resto de este
    modulo garantiza. `isinstance(verdict, Verdict)` alcanza: los 4 miembros
    de `Verdict` son los UNICOS valores que satisfacen esa identidad -- un
    string plano igual a `"PASS"` (no el miembro enum) tambien se rehusa,
    porque el contrato de `GateResult.verdict` exige el enum, no su valor."""
    if not isinstance(verdict, Verdict):
        raise UnrecognizedVerdict(
            f"verdict={verdict!r} no es un miembro de Verdict "
            f"({[v.value for v in Verdict]}) -- rehusado, nunca se asume PASS"
        )


def _resolve_persisted_state(raw_state: str) -> CampaignState:
    """Convierte el TEXT crudo de `campaign_candidates.state` a
    `CampaignState`, envolviendo cualquier valor fuera del enum de 18
    miembros en la taxonomia de errores del modulo (Finding E, judgment day
    round 1) -- nunca deja escapar el `ValueError` crudo de `Enum()`, que
    violaria la garantia de que todo guard levanta EXACTAMENTE una subclase
    de `CampaignError` (docstring de `errors.py`)."""
    try:
        return CampaignState(raw_state)
    except ValueError as exc:
        raise CorruptPersistedState(
            f"state={raw_state!r} persistido en campaign_candidates no es "
            f"un CampaignState valido (enum de 18 miembros)"
        ) from exc


def transition(
    store: CampaignStore,
    *,
    campaign_id: str,
    candidate_id: str,
    from_state: CampaignState,
    to_state: CampaignState,
    ts_ms: int,
    actor: str,
    reason: str | None = None,
) -> None:
    """Camino generico (design.md D-2/D-3). Guards G1->G2->G3->G4->G6, en
    ese orden fijo -- G4 se levanta INCONDICIONALMENTE para cualquier
    `to_state` gate-owned, sin importar si la arista es legal en la tabla,
    si el snapshot CAS es fresco, o si las precondiciones del target se
    cumplirian (spec "Gate-owned target refuses the generic entrypoint even
    when its own preconditions and CAS snapshot are otherwise
    satisfiable"). No hay G5 para este camino: ninguno de los dos targets
    permitidos (`GENERATED`, `CANDIDATE_REJECTED` via rechazo manual)
    declara precondiciones propias (spec campaign-gate-writeonce, mapa de
    ownership).
    """
    _guard_identity(store, campaign_id, candidate_id)
    _guard_legal_edge(from_state, to_state)
    if to_state not in _GENERIC_ALLOWED_TARGETS:
        raise GateOwnershipError(
            f"to_state={to_state.value!r} es gate-owned; alcanzable SOLO via "
            f"apply_gate_result()/mint(), nunca via transition()"
        )
    store.compare_and_swap_transition(
        campaign_id=campaign_id,
        candidate_id=candidate_id,
        from_state=from_state.value,
        to_state=to_state.value,
        ts_ms=ts_ms,
        actor=actor,
        reason=reason,
    )


def _verify_true_wfo_dispatch_anchors(store, gate_result, evidence, grid, economics, replay):
    """Require every evidence run to reference its replay-bound dispatch row."""
    from backend_nautilus.campaign.search_cost import dispatch_trial_identity
    from backend_nautilus.campaign.true_wfo import selection_identity

    rows = {row['dispatch_id']: row for row in store.list_dispatches(gate_result.campaign_id)}
    if (evidence.get('partial') is True
            and (type(evidence.get('stopped_at', {}).get('fold')) is not int
                 or evidence['stopped_at']['fold'] != len(evidence['folds']) - 1)):
        raise ValueError('invalid partial stop')
    approved = {point['point_id']: point for point in grid}
    seen = set()
    forward_seals = {}
    def check(ref, point, window, kind, trial_class, trades=None, exit_model=None):
        dispatch_id = ref.get('dispatch_id')
        if type(dispatch_id) is not int or dispatch_id in seen:
            raise ValueError('missing or invalid dispatch identity reference')
        if dispatch_id <= 0:
            raise ValueError('missing dispatch identity row')
        seen.add(dispatch_id)
        fold_seen.add(dispatch_id)
        row = rows.get(dispatch_id)
        if row is None:
            raise ValueError('missing dispatch identity row')
        if (row['campaign_id'] != gate_result.campaign_id or row['candidate_id'] != gate_result.candidate_id
                or row['stage'] != 'true_wfo' or row['dispatch_type'] != kind
                or row['trial_class'] != trial_class or row['outcome'] == 'not_started'):
            raise ValueError('dispatch identity binding mismatch')
        payload = json.loads(row['trial_identity'])
        if payload.pop('replay_identity', None) != replay:
            raise ValueError('dispatch replay identity mismatch or unanchored')
        if payload.pop('point_id', None) != point['point_id']:
            raise ValueError('dispatch point identity mismatch')
        if payload.pop('exit_model', 'missing') != exit_model:
            raise ValueError('dispatch exit model identity mismatch')
        payload.pop('plan_digest', None)
        payload.pop('plan_bound', None)
        payload.pop('grid_plan_sha256', None)
        payload.pop('selection_plan_digest', None)
        if trial_class == 'selection':
            expected = json.loads(selection_identity(point, window, economics, kind))
        else:
            expected = json.loads(dispatch_trial_identity(point['yaml_sha256'], *window, {'execution': economics}))
        if json.dumps(payload, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True, allow_nan=False):
            raise ValueError('dispatch trial identity mismatch')
        hashes = {'metrics': ref['sha256']}
        if trades is not None:
            hashes['trades'] = trades['sha256']
        if store.get_dispatch_output_hashes(dispatch_id) != hashes:
            raise ValueError('dispatch replay identity mismatch or unanchored')

    for index, fold in enumerate(evidence['folds']):
        fold_seen = set()
        if ('started_dispatches' in fold and (evidence.get('partial') is not True
                or evidence.get('stopped_at', {}).get('fold') != index)):
            raise ValueError('invalid partial dispatches')
        train_window, forward_window = fold['train_window'], fold['forward_window']
        for point_id, ref in fold['cribado'].items():
            check(ref, approved[point_id], train_window, 'cribado', 'selection')
        for point_id, run in fold['train'].items():
            check(run['metrics'], approved[point_id], train_window, 'replay', 'selection', run['trades'], 'native')
        selection = fold['selection']
        if selection and selection['verdict'] == 'PASS':
            winner = approved[selection['winner']['point_id']]
            for key, window in (('legacy_train', train_window), ('forward_native', forward_window),
                                ('forward_legacy', forward_window)):
                if key in fold:
                    model = 'native' if key == 'forward_native' else 'legacy_bar_exits'
                    check(fold[key]['metrics'], winner, window, 'replay', 'validation', fold[key]['trades'], model)
        forward_models = []
        for ref in fold.get('started_dispatches', []):
            dispatch_id = ref['dispatch_id']
            if type(dispatch_id) is not int or dispatch_id <= 0:
                raise ValueError('missing dispatch identity row')
            row = rows.get(dispatch_id)
            if row is None or store.get_dispatch_output_hashes(dispatch_id) != ref['output_hashes']:
                raise ValueError('partial dispatch output seal mismatch')
            if dispatch_id in fold_seen:
                continue
            if dispatch_id in seen:
                raise ValueError('partial forward identity mismatch')
            if not selection or selection['verdict'] != 'PASS':
                raise ValueError('unexpected partial dispatch')
            payload = json.loads(row['trial_identity'])
            if (row['campaign_id'] != gate_result.campaign_id or row['candidate_id'] != gate_result.candidate_id
                    or row['stage'] != 'true_wfo' or row['dispatch_type'] != 'replay'
                    or row['trial_class'] != 'validation' or row['outcome'] == 'not_started'
                    or payload.pop('replay_identity', None) != replay
                    or payload.pop('point_id', None) != winner['point_id']):
                raise ValueError('partial forward identity mismatch')
            payload.pop('plan_digest', None)
            payload.pop('plan_bound', None)
            payload.pop('grid_plan_sha256', None)
            payload.pop('selection_plan_digest', None)
            model = payload.pop('exit_model', None)
            if model not in ('native', 'legacy_bar_exits') or model in forward_models:
                raise ValueError('partial forward identity mismatch')
            forward_models.append(model)
            expected = json.loads(dispatch_trial_identity(winner['yaml_sha256'], *forward_window, {'execution': economics}))
            if json.dumps(payload, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True, allow_nan=False):
                raise ValueError('partial forward identity mismatch')
            forward_seals[(index, model)] = ref['output_hashes']
            seen.add(dispatch_id)
            fold_seen.add(dispatch_id)
    return forward_seals, seen


def verify_true_wfo_gate(store, gate_result, *, capture=None):
    """Reconstruct and verify the machine's true-WFO evidence bindings."""
    from pathlib import Path
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.true_wfo import folds, verify_stage_evidence, brief_initial_capital, brief_trial_economics, pre_mint_base_yaml, runtime_engine_provenance
    from backend_nautilus.campaign.optimization_policy import validate_true_wfo, validate_declaration
    from backend_nautilus.analysis.optimization_grid import build_grid_plan
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict

    seals = {}
    def read_verified(path):
        path = Path(path)
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if path in seals and seals[path] != digest:
            raise ValueError('verified file changed during verification')
        seals[path] = digest
        return raw

    def dispatch_snapshot():
        return {row['dispatch_id']: (dict(row), store.get_dispatch_output_hashes(row['dispatch_id']))
                for row in store.list_dispatches(gate_result.campaign_id)}

    bindings = dispatch_snapshot() if capture is not None else None
    if capture is not None and gate_result.artifact_path is not None:
        raw = read_verified(gate_result.artifact_path)
        if hashlib.sha256(raw).hexdigest() != gate_result.artifact_sha256:
            raise ValueError('true WFO artifact hash mismatch')
    full = store.get_candidate_full(gate_result.candidate_id)
    campaign = store.get_campaign_full(gate_result.campaign_id)
    params_json = full['params_json']
    if (full['owner_approval_ts_ms'] is None or not full['yaml_sha256']
            or compute_params_sha256(params_json) != full['approved_params_sha256']):
        raise ValueError('missing or stale approved bindings')
    params = json.loads(params_json)
    declaration = params['true_wfo']
    validate_true_wfo(declaration, params['optimization'])
    config = validate_declaration({**params['optimization'], 'shortlist_k': params['optimization'].get('shortlist_k', 2)})
    version = store.get_strategy_version(full['yaml_sha256'])
    source = version['yaml_bytes'] if version is not None else read_verified(full['yaml_path'])
    if hashlib.sha256(source).hexdigest() != full['yaml_sha256']:
        raise ValueError('minted YAML mismatch')
    grid_source = pre_mint_base_yaml(store, gate_result.campaign_id, gate_result.candidate_id, source, full['yaml_sha256'])
    plan, _ = build_grid_plan(grid_source, config['parameters'], config['max_points'], load_strategy=parse_strategy_dict)
    specs = folds(campaign['is_from'], campaign['is_to'],
                  purge_days=declaration['purge_days'], embargo_days=declaration['embargo_days'])
    expected = {'campaign_id': gate_result.campaign_id, 'candidate_id': gate_result.candidate_id,
                'yaml_sha256': full['yaml_sha256'],
                'plan_sha256': plan['plan_sha256'],
                'base_yaml_sha256': hashlib.sha256(grid_source).hexdigest(),
                'declaration_sha256': compute_params_sha256(json.dumps(declaration)),
                'grid_points': plan['points'], 'shortlist_k': config['shortlist_k'],
                'shortlist_policy': config.get('shortlist_policy', 'cribado-rank-v2'),
                'min_trades': config['min_trades'],
                'economics': brief_trial_economics(json.loads(campaign['brief_json'])),
                'engine_provenance': runtime_engine_provenance(),
                'fold_windows': [{'train_window': [s.is_from, s.is_to],
                                  'forward_window': [s.oos_from, s.oos_to]} for s in specs]}
    evidence = gate_result.to_plain_dict()['true_wfo_evidence']
    from backend_nautilus.campaign.oat_policy import replay_identity
    current_replay = replay_identity(campaign['is_from'], campaign['is_to'])
    if evidence.get('replay_identity') != current_replay:
        raise ValueError('replay identity mismatch')
    progress_identity = json.loads(evidence['progress_identity'])
    progress_bindings = progress_identity['bindings']
    def same_json(left, right):
        return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)
    progress_declaration = progress_identity.get('declaration')
    progress_points = progress_identity.get('points')
    if (not isinstance(progress_declaration, dict)
            or any(type(progress_declaration.get(k)) is not type(declaration[k]) for k in declaration)
            or not isinstance(progress_points, list)
            or any(not isinstance(p, dict) or ('offsets' in p and
                   (not isinstance(p['offsets'], list) or any(type(offset) is not int for offset in p['offsets'])))
                   for p in progress_points)):
        raise ValueError('progress identity mismatch')
    if (progress_bindings.get('replay_identity') != current_replay
            or not same_json(progress_identity.get('points'), plan['points'])
            or not same_json(progress_identity.get('declaration'), declaration)
            or progress_identity.get('is_window') != [campaign['is_from'], campaign['is_to']]
            or any(not same_json(progress_bindings.get(k), expected[k]) for k in ('campaign_id', 'candidate_id', 'yaml_sha256', 'plan_sha256', 'base_yaml_sha256', 'shortlist_policy', 'min_trades', 'economics', 'engine_provenance'))
            or not same_json(progress_bindings.get('initial_capital'), brief_initial_capital(json.loads(campaign['brief_json'])))):
        raise ValueError('progress identity mismatch')
    forward_seals, dispatch_ids = _verify_true_wfo_dispatch_anchors(store, gate_result, evidence, plan['points'], expected['economics'], current_replay)
    if any(type(fold['holding_bound_days']) is not int or fold['holding_bound_days'] != declaration['holding_bound_days'] for fold in evidence['folds']):
        raise ValueError('holding bound mismatch')
    ok, derived, reason = verify_stage_evidence(evidence, expected=expected,
                                                 initial_capital=brief_initial_capital(json.loads(campaign['brief_json'])),
                                                 read_bytes=read_verified)
    if not ok or derived != gate_result.verdict.value:
        raise ValueError(reason or 'recorded verdict mismatch')
    from backend_nautilus.approval.true_wfo_checkpoint import _check_economics
    out = Path(gate_result.artifact_path).parent if gate_result.artifact_path is not None else None
    _check_economics(out, evidence, json.loads(campaign['brief_json']), forward_seals, read_bytes=read_verified)
    if capture is not None:
        current = dispatch_snapshot()
        bindings = {ident: bindings[ident] for ident in dispatch_ids}
        if any(current.get(ident) != binding for ident, binding in bindings.items()):
            raise ValueError('dispatch binding changed during verification')
        capture.update(seals=seals, bindings=bindings)
    return dispatch_ids


def apply_gate_result(
    store: CampaignStore,
    gate_result: GateResult,
    *,
    ts_ms: int,
    before_commit=None,
) -> int:
    """Entrypoint fusionado (design.md D-3): la UNICA via publica hacia los
    14 estados gate-owned de la cadena (todo salvo `IDEA`, `GENERATED`,
    `CANDIDATE_REJECTED`-manual y `MINTED`). El `to_state` se deriva SIEMPRE
    de `GATE_TARGETS[gate_result.gate_id]` -- nunca de un parametro que el
    caller controle -- asi que no hay firma publica capaz de alcanzar un
    estado gate-owned sin evidencia (spec "No Public Call Signature Can
    Reach A Gate-Owned State Without Evidence").

    Devuelve el `gate_result_id` (autoincrement de `campaign_gate_results`)
    de la fila de evidencia recien insertada -- extension Fase 4
    (design.md D-8, `campaign/driver.py`): el gate OOS necesita este id para
    linkear `campaign_oos_looks.gate_result_id` via `store.bind_oos_verdict()`
    (una escritura SEPARADA e independiente del CAS de estado, nunca
    reemplaza ni se fusiona con el -- ver spec `campaign-oos-onelook`, la
    tabla de presupuesto OOS es ortogonal a `campaign_candidates.state`).
    Ningun caller existente de este slice (Fase 1-3) leia el valor de
    retorno anterior (`None`) -- extension aditiva, backward-compatible.

    Mapeo de verdict (design.md D-3): `PASS` avanza al target del gate;
    `FAIL` transiciona a `CANDIDATE_REJECTED` (con la MISMA evidencia
    linkeada -- nunca se registra como si fuera un rechazo manual);
    `INCONCLUSIVE`/`ENGINE_ERROR` NO transicionan -- la evidencia se
    persiste igual (auditoria) pero no consume presupuesto ni rechaza.

    Orden de guards (Findings C/D, judgment day round 1): `gate_id` se
    valida contra `GATE_TARGETS` para LOS CUATRO verdicts -- incluidos
    `INCONCLUSIVE`/`ENGINE_ERROR` -- ANTES de cualquier persistencia (spec
    campaign-gate-writeonce, "no impersonar un gate": sin esto, un `gate_id`
    inventado podia dejar una fila de evidencia, o incluso una de
    `campaign_transitions` con `actor='gate:<inventado>'`, como si un gate
    declarado la hubiera producido). Para los verdicts que mutan estado
    (`PASS`/`FAIL`), el guard G3 adelantado (`_guard_not_terminal`) corre
    ANTES de resolver esa validacion de `gate_id`: un candidato ya terminal
    se rehusa incondicionalmente sin importar si el `gate_id` es real o no
    -- G3 le gana a G4, igual que en `transition()` (design.md D-2).

    Guard de entrada (Finding C, judgment day round 2): `verdict` se valida
    contra el enum `Verdict` ANTES que cualquier otro guard, incluida la
    identidad G1/G2 -- un `GateResult.verdict` no reconocido es un input
    malformado, no una pregunta sobre el estado on-disk, y el dispatch de
    mas abajo nunca debe tratarlo como PASS por default (`_guard_verdict_
    recognized`).
    """
    _guard_verdict_recognized(gate_result.verdict)
    _guard_identity(store, gate_result.campaign_id, gate_result.candidate_id)
    wfo_check = None
    if gate_result.gate_id == 'wfo':
        from backend_nautilus.campaign.stage_runs import _campaign_wfo_binding, _verified_wfo_recovery
        def wfo_check(conn, result_id):
            binding = _campaign_wfo_binding(conn, gate_result.campaign_id, gate_result.candidate_id)
            if binding is not None and 'seal_sha256' in binding:
                models = gate_result.to_plain_dict().get('exit_models')
                ref = 'dual-wfo-recovery-v1:' + json.dumps(models, sort_keys=True, separators=(',', ':'))
                candidate = conn.execute('SELECT yaml_sha256 FROM campaign_candidates WHERE candidate_id=? AND campaign_id=?',
                                         (gate_result.candidate_id, gate_result.campaign_id)).fetchone()
                if candidate is None or not _verified_wfo_recovery(ref, candidate['yaml_sha256'], binding):
                    raise ValueError('WFO gate missing valid pinned evidence')
        wfo_check(store._conn, None)
        previous_callback = before_commit
        def verify_wfo_before_commit(conn, result_id):
            if previous_callback is not None:
                previous_callback(conn, result_id)
            wfo_check(conn, result_id)
        before_commit = verify_wfo_before_commit
    if (gate_result.gate_id == 'replay' and gate_result.verdict in (Verdict.PASS, Verdict.FAIL)
            and 'exit_models' in gate_result.details):
        from backend_nautilus.campaign.stage_runs import verify_replay_snapshots
        try:
            verify_replay_snapshots(gate_result.to_plain_dict()['exit_models'])
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            gate_result = replace(gate_result, verdict=Verdict.ENGINE_ERROR,
                                  details={**gate_result.to_plain_dict(),
                                           'reason': f'replay snapshot verification failed: {exc}'})
    def finalizer(dispatch_ids, capture, previous_callback):
        def finalize_true_wfo(conn, result_id):
            from pathlib import Path
            for path, digest in capture['seals'].items():
                if hashlib.sha256(Path(path).read_bytes()).hexdigest() != digest:
                    raise ValueError('verified file seal changed before commit')
            rows = {row['dispatch_id']: row for row in store.list_dispatches(gate_result.campaign_id)}
            for ident, binding in capture['bindings'].items():
                if (ident not in rows or (dict(rows[ident]), store.get_dispatch_output_hashes(ident)) != binding):
                    raise ValueError('dispatch binding changed before commit')
            for dispatch_id in sorted(dispatch_ids):
                if rows[dispatch_id]['outcome'] is None:
                    store.record_dispatch_outcome(dispatch_id, 'PASS', ts_ms)
            if previous_callback is not None:
                previous_callback(conn, result_id)
        return finalize_true_wfo

    if (gate_result.gate_id == 'true_wfo' and gate_result.verdict is Verdict.INCONCLUSIVE
            and 'true_wfo_evidence' in gate_result.details):
        try:
            capture = {}
            dispatch_ids = verify_true_wfo_gate(store, gate_result, capture=capture)
            before_commit = finalizer(dispatch_ids, capture, before_commit)
        except Exception as exc:
            gate_result = replace(gate_result, verdict=Verdict.ENGINE_ERROR,
                                  details={**gate_result.to_plain_dict(), 'reason': f'true WFO evidence verification failed: {exc}'})
    details_json = json.dumps(gate_result.to_plain_dict())
 
    if gate_result.verdict in (Verdict.INCONCLUSIVE, Verdict.ENGINE_ERROR):
        if gate_result.gate_id not in GATE_TARGETS:
            raise GateOwnershipError(
                f"gate_id={gate_result.gate_id!r} no tiene destino declarado "
                f"en GATE_TARGETS -- ningun estado autorizado a alcanzar"
            )
        return store.record_gate_evidence_only(
            campaign_id=gate_result.campaign_id,
            candidate_id=gate_result.candidate_id,
            gate_id=gate_result.gate_id,
            verdict=gate_result.verdict.value,
            artifact_path=gate_result.artifact_path,
            artifact_sha256=gate_result.artifact_sha256,
            details_json=details_json,
            produced_at_ms=gate_result.produced_at_ms,
            before_commit=before_commit if gate_result.gate_id in ('wfo', 'true_wfo') else None,
        )

    candidate_row = store.get_candidate(gate_result.candidate_id)
    from_state = _resolve_persisted_state(candidate_row["state"])
    if (from_state in (CampaignState.SENSITIVITY_PASSED, CampaignState.MONTE_CARLO_PASSED)
            and (gate_result.gate_id == 'monte_carlo'
                 or gate_result.gate_id == 'scenarios' and gate_result.verdict == Verdict.PASS)):
        try:
            from backend_nautilus.campaign.monte_carlo import approved_parameters, verify_committed_pass
            params = approved_parameters(store, gate_result.campaign_id, gate_result.candidate_id)
            if from_state == CampaignState.MONTE_CARLO_PASSED:
                verify_committed_pass(store, gate_result.campaign_id, gate_result.candidate_id)
        except Exception as exc:
            raise GateOwnershipError('invalid approved parameters or monte carlo receipt') from exc
        declared = 'monte_carlo' in params
        if (gate_result.gate_id == 'monte_carlo' and not declared
                or gate_result.gate_id == 'scenarios' and declared and from_state == CampaignState.SENSITIVITY_PASSED):
            raise GateOwnershipError('monte carlo declaration does not permit this gate')
    if gate_result.gate_id == 'monte_carlo':
        if from_state is not CampaignState.SENSITIVITY_PASSED:
            raise GateOwnershipError('monte carlo requires SENSITIVITY_PASSED')
        try:
            from backend_nautilus.campaign.monte_carlo import evaluate_candidate, input_snapshot, _hash
            snapshot_before = input_snapshot(store, gate_result.campaign_id, gate_result.candidate_id,
                                             gate_result.to_plain_dict()['monte_carlo_evidence'])
            derived = evaluate_candidate(store, gate_result.campaign_id, gate_result.candidate_id)
            if derived != gate_result.to_plain_dict().get('monte_carlo_evidence') or derived.get('verdict') != gate_result.verdict.value:
                raise ValueError('monte carlo evidence mismatch')
            snapshot = input_snapshot(store, gate_result.campaign_id, gate_result.candidate_id, derived)
            if snapshot != snapshot_before:
                raise ValueError('monte carlo inputs changed during verification')
            gate_result = replace(gate_result, artifact_sha256=_hash({'evidence': derived, 'snapshot': snapshot}),
                                  details={**gate_result.to_plain_dict(), 'monte_carlo_snapshot': snapshot})
            details_json = json.dumps(gate_result.to_plain_dict())
        except Exception as exc:
            error = replace(gate_result, verdict=Verdict.ENGINE_ERROR,
                            details={**gate_result.to_plain_dict(), 'reason': f'monte carlo verification failed: {exc}'})
            return apply_gate_result(store, error, ts_ms=ts_ms)
    if from_state in (CampaignState.WFO_PASSED, CampaignState.TRUE_WFO_PASSED):
        full = store.get_candidate_full(gate_result.candidate_id)
        try:
            params = json.loads(full['params_json']) if full['params_json'] else {}
            if not isinstance(params, dict):
                raise ValueError('parameters must be an object')
        except (ValueError, TypeError) as exc:
            raise GateOwnershipError('invalid approved parameters') from exc
        declared = 'true_wfo' in params
        if (gate_result.gate_id == 'true_wfo' and not declared
                or gate_result.gate_id == 'sensitivity' and declared and from_state == CampaignState.WFO_PASSED):
            raise GateOwnershipError('true WFO declaration does not permit this gate')

    # G3 adelantado (Finding C): un `from_state` terminal se rehusa
    # incondicionalmente ANTES de resolver ownership del gate -- ningun
    # `to_state`, real o inventado, es alcanzable desde ahi.
    _guard_not_terminal(from_state)

    # G4 (Finding D): `gate_id` debe ser un gate declarado para `PASS` Y
    # `FAIL` por igual -- un `gate_id` inventado en un `FAIL` tambien
    # comitearia evidencia + una fila de log con `actor='gate:<inventado>'`
    # si no se corta aca.
    if gate_result.gate_id not in GATE_TARGETS:
        raise GateOwnershipError(
            f"gate_id={gate_result.gate_id!r} no tiene destino declarado "
            f"en GATE_TARGETS -- ningun estado autorizado a alcanzar"
        )

    # Dispatch explicito (Finding C, judgment day round 2): PASS se
    # selecciona MATCHEANDO `Verdict.PASS`, nunca por default de no matchear
    # FAIL -- `_guard_verdict_recognized` ya rehuso cualquier verdict que no
    # sea uno de los 4 miembros del enum, asi que en este punto SOLO puede
    # ser PASS o FAIL (INCONCLUSIVE/ENGINE_ERROR ya retornaron arriba); el
    # `else` final es una red de seguridad que nunca deberia dispararse.
    if gate_result.verdict is Verdict.FAIL:
        to_state = CampaignState.CANDIDATE_REJECTED
    elif gate_result.verdict is Verdict.PASS:
        to_state = CampaignState(GATE_TARGETS[gate_result.gate_id])
    else:
        raise UnrecognizedVerdict(
            f"verdict={gate_result.verdict!r} llego al dispatch PASS/FAIL "
            f"sin ser ninguno de los dos -- esto es inalcanzable si "
            f"_guard_verdict_recognized corrio antes, y se rehusa en vez de "
            f"asumir PASS"
        )

    _guard_legal_edge(from_state, to_state)

    if gate_result.gate_id == 'true_wfo':
        try:
            capture = {}
            dispatch_ids = verify_true_wfo_gate(store, gate_result, capture=capture)
            if 'true_wfo_evidence' in gate_result.details:
                before_commit = finalizer(dispatch_ids, capture, before_commit)
        except Exception as exc:
            error = replace(gate_result, verdict=Verdict.ENGINE_ERROR,
                            details={**gate_result.to_plain_dict(),
                                     'reason': f'true WFO evidence verification failed: {exc}'})
            return apply_gate_result(store, error, ts_ms=ts_ms)

    if (gate_result.gate_id == 'scenarios' and gate_result.verdict is Verdict.PASS
            and from_state in (CampaignState.SENSITIVITY_PASSED, CampaignState.MONTE_CARLO_PASSED)):
        previous_callback = before_commit
        def verify_scenario_admission(conn, result_id):
            if previous_callback is not None:
                previous_callback(conn, result_id)
            try:
                current = approved_parameters(store, gate_result.campaign_id, gate_result.candidate_id)
                if current != params:
                    raise ValueError('approved parameters changed')
                if from_state is CampaignState.MONTE_CARLO_PASSED:
                    verify_committed_pass(store, gate_result.campaign_id, gate_result.candidate_id)
                elif 'monte_carlo' in current:
                    raise ValueError('monte carlo is required')
            except Exception as exc:
                raise SnapshotVerificationError(f'monte carlo admission changed: {exc}') from exc
        before_commit = verify_scenario_admission

    if gate_result.gate_id == 'monte_carlo':
        previous_callback = before_commit
        def verify_mc_before_commit(conn, result_id):
            if previous_callback is not None:
                previous_callback(conn, result_id)
            try:
                evidence = gate_result.to_plain_dict()['monte_carlo_evidence']
                stored = conn.execute('SELECT details_json, artifact_sha256 FROM campaign_gate_results WHERE id=?', (result_id,)).fetchone()
                details = json.loads(stored['details_json'])
                if (details.get('monte_carlo_evidence') != evidence or details.get('monte_carlo_snapshot') != snapshot
                        or input_snapshot(store, gate_result.campaign_id, gate_result.candidate_id, evidence) != snapshot
                        or stored['artifact_sha256'] != _hash({'evidence': evidence, 'snapshot': snapshot})):
                    raise ValueError('monte carlo inputs or evidence changed')
            except Exception as exc:
                raise SnapshotVerificationError(f'monte carlo commit verification failed: {exc}') from exc
        before_commit = verify_mc_before_commit
    try:
        return _apply_gate_transition(store, gate_result, details_json, from_state, to_state, ts_ms, before_commit)
    except SnapshotVerificationError as exc:
        error = replace(gate_result, verdict=Verdict.ENGINE_ERROR,
                        details={**gate_result.to_plain_dict(), 'reason': str(exc)})
        return apply_gate_result(store, error, ts_ms=ts_ms)


class SnapshotVerificationError(ValueError):
    """The stage evidence changed before its transaction committed."""


def _apply_gate_transition(store, gate_result, details_json, from_state, to_state, ts_ms, before_commit):
    return store.apply_gate_evidence_and_transition(
        campaign_id=gate_result.campaign_id,
        candidate_id=gate_result.candidate_id,
        gate_id=gate_result.gate_id,
        verdict=gate_result.verdict.value,
        artifact_path=gate_result.artifact_path,
        artifact_sha256=gate_result.artifact_sha256,
        details_json=details_json,
        produced_at_ms=gate_result.produced_at_ms,
        from_state=from_state.value,
        to_state=to_state.value,
        ts_ms=ts_ms,
        actor=f"gate:{gate_result.gate_id}",
        reason=None,
        before_commit=before_commit,
    )


def mint(
    store: CampaignStore,
    *,
    campaign_id: str,
    candidate_id: str,
    from_state: CampaignState,
    yaml_bytes: bytes,
    params_sha256: str,
    ts_ms: int,
    actor: str,
    reason: str | None = None,
) -> str:
    """Entrypoint dedicado de `MINTED` (design.md D-3/D-7): minting no es
    una evaluacion (sin `GateResult`) -- su evidencia es el checkpoint de
    aprobacion del owner (`owner_approval_ts_ms` + `approved_params_sha256`)
    mas el hash del YAML congelado en la MISMA transaccion que la
    transicion. `yaml_bytes` los lee y provee el CALLER (p.ej.
    `authoring.py`, fuera de este slice) -- este modulo solo computa el
    sha256 (calculo puro, nunca I/O de artefactos, ver la regla de imports
    del docstring de modulo).

    `params_sha256` (Finding A, judgment day round 1 -- CRITICAL) es el hash
    de contenido (`authoring.compute_params_sha256()`) del espacio de
    parametros REALMENTE embebido en el YAML que `yaml_bytes` representa --
    OBLIGATORIO, sin default, igual que `yaml_bytes`. Antes, `mint()` nunca
    leia `params_json` en absoluto: el checkpoint del owner
    (`owner_approval_ts_ms`) era "presence-only", nunca atado al contenido
    especifico de la propuesta que aprobaba, asi que una aprobacion sobre un
    espacio V1 seguia "satisfaciendo" el mint de un espacio V2
    silenciosamente revisado despues. Este modulo NO parsea JSON (regla de
    imports: stdlib puro, sin logica de parseo de propuestas) -- solo
    compara el hash recibido contra `approved_params_sha256` persistido,
    caracter por caracter.

    Guards G1->G2->G3->G5->G6: identidad, arista legal (`from_state` es el
    snapshot que el caller cree vigente, igual que `transition()`), las DOS
    precondiciones de G5 -- `OwnerApprovalMissing` (existe una aprobacion) Y
    `ApprovedParametersStale` (esa aprobacion es de ESTE contenido, Finding
    A) -- SIEMPRE se evaluan antes del CAS (G6), en ese orden, y ganan
    incluso si el snapshot tambien resultaria obsoleto (spec "A target
    precondition failure wins over a stale snapshot"). Devuelve el
    `yaml_sha256` recien estampado.
    """
    candidate_row = _guard_identity(store, campaign_id, candidate_id)
    _guard_legal_edge(from_state, CampaignState.MINTED)
    if candidate_row["owner_approval_ts_ms"] is None:
        raise OwnerApprovalMissing(
            f"candidate_id={candidate_id!r} no tiene owner_approval_ts_ms "
            f"registrado -- checkpoint pre-MINTED pendiente"
        )
    approved_params_sha256 = candidate_row["approved_params_sha256"]
    if approved_params_sha256 is None or approved_params_sha256 != params_sha256:
        raise ApprovedParametersStale(
            f"candidate_id={candidate_id!r}: el espacio de parametros que se "
            f"esta por mintear (params_sha256={params_sha256!r}) no "
            f"coincide con el aprobado por el owner (approved_params_sha256="
            f"{approved_params_sha256!r}) -- la aprobacion quedo obsoleta "
            f"(la propuesta se reviso despues de aprobar, o nunca se aprobo "
            f"el espacio actual); rehusado antes de tocar el CAS de estado"
        )
    yaml_sha256 = hashlib.sha256(yaml_bytes).hexdigest()
    store.mint_candidate(
        campaign_id=campaign_id,
        candidate_id=candidate_id,
        from_state=from_state.value,
        to_state=CampaignState.MINTED.value,
        yaml_sha256=yaml_sha256,
        ts_ms=ts_ms,
        actor=actor,
        reason=reason,
    )
    return yaml_sha256
