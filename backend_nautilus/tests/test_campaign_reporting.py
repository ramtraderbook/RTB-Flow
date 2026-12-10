"""Tests for backend_nautilus/campaign/reporting.py (Fase 5, tarea 5.1).

Mirrors the local-fixture pattern already used by
`test_campaign_driver.py`/`test_campaign_authoring.py` (`_make_store`,
`_seed_campaign`, `_seed_candidate_at`) -- no shared conftest fixtures exist
for this package, so each test file builds its own temp-DB helpers.

Run:
    C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_campaign_reporting.py -v
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from backend_nautilus.campaign import authoring
from backend_nautilus.campaign import machine
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.errors import (
    CampaignNotFound,
    CandidateNotFound,
    ReportIntegrityError,
)
from backend_nautilus.campaign.reporting import (
    build_candidate_status_report,
    build_run_report,
)
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore

def test_monte_carlo_engine_error_renders_without_claiming_integrity(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', CampaignState.MINTED.value)
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='monte_carlo',
                        verdict='ENGINE_ERROR', details={'reason': 'private/path failure'})
    status = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    panel = next(stage for stage in status.stages if stage.gate_id == 'monte_carlo')
    assert panel.verdict == 'ENGINE_ERROR' and not panel.integrity_checked
    assert 'private/path' not in json.dumps(panel.details)
    assert build_run_report(store, campaign_id='camp1', candidate_id='cand1').monte_carlo is None


@pytest.mark.parametrize("details", [
    {"reason": "other_rejection", "live_trade_count": 1, "replay_trade_count": 1, "comparisons": []},
    {"reason": "direction_mismatch", "comparisons": [{"matched": True}]},
])
def test_paper_rejects_unsupported_or_inconsistent_reason(details):
    from backend_nautilus.campaign.reporting import _recompute_verdict
    with pytest.raises(ReportIntegrityError):
        _recompute_verdict("paper", details, candidate_id="cand1")


@pytest.mark.parametrize('details', [{'reason': 'no closed trades'}, {'reason': 'no closed trades', 'live_trade_count': 0}])
def test_inconclusive_paper_reason_renders(tmp_path, details):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', CampaignState.MINTED.value)
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='paper', verdict='INCONCLUSIVE', details=details)
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    panel = next(stage for stage in report.stages if stage.gate_id == 'paper')
    assert panel.verdict == 'INCONCLUSIVE'
    assert panel.details == {**details, 'reason': 'Motivo registrado no público (ver logs)'}


@pytest.mark.parametrize('details', [{}, {'reason': ''}, {'reason': '   '}, {'reason': 42}])
def test_inconclusive_paper_missing_reason_refused(tmp_path, details):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', CampaignState.MINTED.value)
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='paper', verdict='INCONCLUSIVE', details=details)
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')


def test_paper_count_mismatch_is_a_failure():
    from backend_nautilus.campaign.reporting import _recompute_verdict
    assert _recompute_verdict("paper", {"reason": "trade_count_mismatch", "live_trade_count": 1,
                                        "replay_trade_count": 0}, candidate_id="cand1") == Verdict.FAIL


@pytest.mark.parametrize('verdict,fraction', [('PASS', 1.0), ('FAIL', 0.0)])
def test_oat_report_verified_and_sanitized(tmp_path, verdict, fraction):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', CampaignState.MINTED.value)
    from backend_nautilus.campaign.oat_policy import oat_summary
    evaluation = {'baseline': {'status': 'VALID', 'pnl': 20, 'trades': 10},
                  'n_invalid': 0, 'n_neighbours': 2, 'n_robust': int(2 * fraction), 'robust_fraction': fraction,
                  'per_point': [{'point_id': 'p', 'parameter': 'x', 'value': 1234.56, 'offset': 1,
                                 'trades': 10, 'pnl': 20, 'robust': True, 'status': 'VALID',
                                 'secret': 'discard'}]}
    artifact = tmp_path / 'oat.json'
    artifact.write_text(json.dumps({'evaluation': evaluation, 'threshold': 0.5}), encoding='utf-8')
    oat = {**oat_summary(evaluation, 0.5, Verdict(verdict)),
           'artifact_path': str(artifact), 'artifact_sha256': hashlib.sha256(artifact.read_bytes()).hexdigest()}
    details = {'criteria': {'dsr': {'status': 'PASS'}}, 'oat': oat}
    if verdict == 'FAIL':
        details['reason'] = 'oat_not_robust'
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='sensitivity', verdict=verdict, details=details)
    panel = next(s for s in build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1').stages if s.gate_id == 'sensitivity')
    assert panel.verdict == verdict and panel.integrity_checked
    assert 'artifact_path' not in panel.details['oat'] and 'artifact_sha256' not in panel.details['oat']
    assert 'secret' not in panel.details['oat']['points'][0]
    artifact.write_text('{}', encoding='utf-8')
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')


def test_oat_summary_edited_after_the_fact_is_refused(tmp_path):
    from backend_nautilus.campaign.oat_policy import oat_summary
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', CampaignState.MINTED.value)
    evaluation = {'baseline': {'status': 'VALID', 'pnl': 20, 'trades': 10}, 'n_invalid': 0,
                  'n_neighbours': 2, 'n_robust': 2, 'robust_fraction': 1.0, 'per_point': []}
    artifact = tmp_path / 'oat.json'
    artifact.write_text(json.dumps({'evaluation': evaluation, 'threshold': 0.5}), encoding='utf-8')
    oat = {**oat_summary(evaluation, 0.5, Verdict.PASS), 'n_robust': 99,
           'artifact_path': str(artifact), 'artifact_sha256': hashlib.sha256(artifact.read_bytes()).hexdigest()}
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='sensitivity', verdict='PASS',
                        details={'criteria': {'dsr': {'status': 'PASS'}}, 'oat': oat})
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')


def test_oat_skipped_after_dsr_failure_renders_and_is_refused_on_dsr_pass(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', CampaignState.MINTED.value)
    skipped = {'status': 'skipped', 'reason': 'dsr_failed'}
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='sensitivity', verdict='FAIL',
                        details={'criteria': {'dsr': {'status': 'FAIL'}}, 'oat': skipped})
    panel = next(s for s in build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1').stages if s.gate_id == 'sensitivity')
    assert panel.verdict == 'FAIL' and panel.details['oat'] == skipped
    (tmp_path / 'b').mkdir()
    db2, store2 = _make_store(tmp_path / 'b')
    _seed_campaign(db2, 'camp1')
    _seed_candidate_at(db2, 'camp1', 'cand1', CampaignState.MINTED.value)
    _insert_gate_result(db2, campaign_id='camp1', candidate_id='cand1', gate_id='sensitivity', verdict='PASS',
                        details={'criteria': {'dsr': {'status': 'PASS'}}, 'oat': skipped})
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store2, campaign_id='camp1', candidate_id='cand1')


def test_sensitivity_without_oat_preserves_details(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', CampaignState.MINTED.value)
    details = {'criteria': {'dsr': {'status': 'PASS'}}}
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='sensitivity', verdict='PASS', details=details)
    panel = next(s for s in build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1').stages if s.gate_id == 'sensitivity')
    assert panel.details == details and 'oat' not in panel.details


@pytest.mark.parametrize('steps,k,rejected,discarded,not_shortlisted,dispatches', [
    (1, 3, None, 0, 0, 6), (2, 2, 'p0001', 1, 2, 7),
])
def test_optimization_real_checkpoint_report(tmp_path, monkeypatch, steps, k, rejected, discarded, not_shortlisted, dispatches):
    from backend_nautilus.tests.test_campaign_optimization_integration import (
        _opt_store, _run, _Child, opt_wrapper as wrapper,
    )
    from backend_nautilus.approval import optimization_checkpoint as checkpoint
    from pathlib import Path

    # Patch the exact module _Child calls; cache tests can re-import scripts during collection.
    monkeypatch.setattr(checkpoint, 'replay_identity', lambda *_: 'identity')
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'identity')
    monkeypatch.setattr(checkpoint, '_load_strategy', lambda x: x)
    monkeypatch.setattr(wrapper, 'parse_strategy_dict', lambda x: x)
    def stage(root, name, data, _version):
        Path(root).mkdir(parents=True, exist_ok=True)
        path = Path(root) / f'{name}.yaml'
        path.write_bytes(data)
        return path
    monkeypatch.setattr(checkpoint, 'stage_validated_yaml', stage)
    monkeypatch.setattr(checkpoint, 'read_verified_staged_yaml', lambda *_: None)
    _, store, config, _ = _opt_store(tmp_path)
    params = json.dumps({'optimization': {'parameters': {'stop_loss': {'step': 1, 'n_steps': steps}}, 'shortlist_k': k}})
    store._conn.execute('UPDATE campaign_candidates SET params_json=?, approved_params_sha256=? WHERE candidate_id=?',
                        (params, authoring.compute_params_sha256(params), 'd'))
    store._conn.commit()
    original_execute = wrapper.execute
    def execute(args, runner):
        def filtered(command):
            result = runner(command)
            directory = Path(command[command.index('--output') + 1])
            if rejected and '--use-nautilus-cache' in command and directory.name == rejected:
                metrics = directory / 'metrics.json'
                data = json.loads(metrics.read_text())
                data['total_trades'] = 0
                metrics.write_text(json.dumps(data))
            return result
        return original_execute(args, filtered)
    monkeypatch.setattr(wrapper, 'execute', execute)
    outcome = _run(tmp_path, store, config, _Child(lambda data: 30 if b'stop_loss: 3' in data else 10), [])
    panel = build_candidate_status_report(store, campaign_id='c', candidate_id='d').stages[0]
    assert panel.gate_id == 'optimization' and panel.integrity_checked
    assert panel.details['winner']['point_id'] and panel.details['dispatch_count'] == dispatches
    assert panel.details['discarded_by_prefilter'] == discarded
    assert panel.details['not_shortlisted'] == not_shortlisted
    assert 'discarded' not in panel.details
    assert panel.details['base_config_id'] == config and panel.details['promoted_config_id'] == outcome['config_id']


def test_optimization_corrupt_artifact_refused(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', CampaignState.IDEA.value)
    artifact = tmp_path / 'optimization.json'
    artifact.write_text('{}', encoding='utf-8')
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='optimization',
                        verdict='PASS', details={}, artifact_path=str(artifact), artifact_sha256='wrong')
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')


_IS_FROM, _IS_TO = "2026-01-01", "2026-04-30"
_OOS_FROM, _OOS_TO = "2026-05-01", "2026-05-31"


# ---------------------------------------------------------------------
# Fixtures / helpers locales
# ---------------------------------------------------------------------


def _make_store(tmp_path, name: str = "campaign.db") -> tuple[str, CampaignStore]:
    db_path = str(tmp_path / name)
    store = CampaignStore(db_path)
    store.ensure_schema()
    return db_path, store


def _seed_campaign(db_path: str, campaign_id: str) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, "
        "is_from, is_to, oos_from, oos_to) VALUES (?, 0, 'BTCUSDT', '{}', ?, ?, ?, ?)",
        (campaign_id, _IS_FROM, _IS_TO, _OOS_FROM, _OOS_TO),
    )
    con.commit()
    con.close()


def _seed_candidate_at(
    db_path: str,
    campaign_id: str,
    candidate_id: str,
    state: str,
    *,
    yaml_sha256: str | None = "fixture-hash",
    params_json: str | None = None,
    approved_params_sha256: str | None = None,
    owner_approval_ts_ms: int | None = None,
) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "yaml_sha256, params_json, approved_params_sha256, "
        "owner_approval_ts_ms, created_at_ms, updated_at_ms) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0)",
        (
            candidate_id, campaign_id, state, yaml_sha256, params_json,
            approved_params_sha256, owner_approval_ts_ms,
        ),
    )
    con.commit()
    con.close()


def _insert_gate_result(
    db_path: str,
    *,
    campaign_id: str,
    candidate_id: str,
    gate_id: str,
    verdict: str,
    details: dict,
    artifact_path: str | None = None,
    artifact_sha256: str | None = None,
    produced_at_ms: int = 0,
) -> int:
    if gate_id in {"smoke", "cribado"} and verdict != "ENGINE_ERROR" and artifact_path is None:
        from pathlib import Path
        artifact = Path(db_path).parent / f"{gate_id}-{len(list(Path(db_path).parent.glob('*.json')))}.json"
        count = details.get("total_trades", 1 if details.get("signals_present", True) else 0)
        candidate = CampaignStore(db_path).get_candidate_full(candidate_id)
        artifact.write_text(json.dumps({"total_trades": count, "result_class": details.get("result_class"),
                                        "strategy_yaml_sha256": candidate["yaml_sha256"]}), encoding="utf-8")
        artifact_path = str(artifact)
        artifact_sha256 = hashlib.sha256(artifact.read_bytes()).hexdigest()
    con = sqlite3.connect(db_path)
    cur = con.execute(
        "INSERT INTO campaign_gate_results (campaign_id, candidate_id, gate_id, "
        "verdict, artifact_path, artifact_sha256, details_json, produced_at_ms) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            campaign_id, candidate_id, gate_id, verdict, artifact_path,
            artifact_sha256, json.dumps(details), produced_at_ms,
        ),
    )
    con.commit()
    gate_result_id = cur.lastrowid
    con.close()
    return gate_result_id


def _insert_transition(
    db_path: str,
    *,
    campaign_id: str,
    candidate_id: str,
    from_state: str,
    to_state: str,
    ts_ms: int = 0,
    actor: str = "test",
    reason: str | None = None,
    gate_result_id: int | None = None,
) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_transitions (campaign_id, candidate_id, from_state, "
        "to_state, ts_ms, actor, reason, gate_result_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (campaign_id, candidate_id, from_state, to_state, ts_ms, actor, reason, gate_result_id),
    )
    con.commit()
    con.close()


def _insert_gate_result_raw_details(
    db_path: str,
    *,
    campaign_id: str,
    candidate_id: str,
    gate_id: str,
    verdict: str,
    raw_details_json: str,
    produced_at_ms: int = 0,
) -> int:
    """Como `_insert_gate_result`, pero estampa `details_json` VERBATIM en
    vez de pasarlo por `json.dumps` -- unico camino para sembrar un
    `details_json` que ni siquiera parsea como JSON (Finding B)."""
    con = sqlite3.connect(db_path)
    cur = con.execute(
        "INSERT INTO campaign_gate_results (campaign_id, candidate_id, gate_id, "
        "verdict, artifact_path, artifact_sha256, details_json, produced_at_ms) "
        "VALUES (?, ?, ?, ?, NULL, NULL, ?, ?)",
        (campaign_id, candidate_id, gate_id, verdict, raw_details_json, produced_at_ms),
    )
    con.commit()
    gate_result_id = cur.lastrowid
    con.close()
    return gate_result_id


# ---------------------------------------------------------------------
# Identity guards -- espejo de machine._guard_identity
# ---------------------------------------------------------------------


@pytest.mark.parametrize("gate_id", ["smoke", "cribado"])
@pytest.mark.parametrize("reporter", [build_candidate_status_report, build_run_report])
def test_report_refuses_persisted_boolean_activity(tmp_path, gate_id, reporter):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    state = CampaignState.STATIC_VALIDATED if gate_id == "smoke" else CampaignState.MINTED
    _seed_candidate_at(db_path, "camp1", "cand1", state.value, yaml_sha256="h")
    artifact = tmp_path / "metrics.json"
    artifact.write_text(json.dumps({"strategy": "s", "strategy_yaml_sha256": "h",
                                    "total_trades": True}), encoding="utf-8")
    details = ({"total_trades": True, "loaded_ok": True, "has_evaluation_evidence": True}
               if gate_id == "smoke" else {"result_class": "SCREENING", "signals_present": True})
    result = GateResult(gate_id=gate_id, campaign_id="camp1", candidate_id="cand1",
                        verdict=Verdict.PASS, artifact_path=str(artifact),
                        artifact_sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),
                        details=details, produced_at_ms=1)
    machine.apply_gate_result(store, result, ts_ms=1)
    before_db = hashlib.sha256((tmp_path / "campaign.db").read_bytes()).hexdigest()
    before_artifact = artifact.read_bytes()
    with pytest.raises(ReportIntegrityError):
        reporter(store, campaign_id="camp1", candidate_id="cand1")
    assert hashlib.sha256((tmp_path / "campaign.db").read_bytes()).hexdigest() == before_db
    assert artifact.read_bytes() == before_artifact


@pytest.mark.parametrize("mutation", ["binding", "result_class", "negative_smoke"])
def test_report_refuses_activity_artifact_disagreement(tmp_path, mutation):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    gate_id = "smoke" if mutation == "negative_smoke" else "cribado"
    state = CampaignState.STATIC_VALIDATED if gate_id == "smoke" else CampaignState.MINTED
    _seed_candidate_at(db_path, "camp1", "cand1", state.value, yaml_sha256="h")
    metrics = {"total_trades": -1 if gate_id == "smoke" else 1,
               "strategy_yaml_sha256": "wrong" if mutation == "binding" else "h",
               "result_class": "EXPERIMENTAL" if mutation == "result_class" else "SCREENING"}
    artifact = tmp_path / "metrics.json"
    artifact.write_text(json.dumps(metrics), encoding="utf-8")
    details = ({"total_trades": -1} if gate_id == "smoke" else
               {"result_class": "SCREENING", "signals_present": True})
    result = GateResult(gate_id=gate_id, campaign_id="camp1", candidate_id="cand1",
                        verdict=Verdict.PASS, artifact_path=str(artifact),
                        artifact_sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),
                        details=details, produced_at_ms=1)
    machine.apply_gate_result(store, result, ts_ms=1)
    before = (store.get_candidate_full("cand1")["state"],
              hashlib.sha256((tmp_path / "campaign.db").read_bytes()).hexdigest(), artifact.read_bytes())
    for reporter in (build_candidate_status_report, build_run_report):
        with pytest.raises(ReportIntegrityError):
            reporter(store, campaign_id="camp1", candidate_id="cand1")
        assert (store.get_candidate_full("cand1")["state"],
                hashlib.sha256((tmp_path / "campaign.db").read_bytes()).hexdigest(), artifact.read_bytes()) == before


@pytest.mark.parametrize("gate_id", ["smoke", "cribado"])
@pytest.mark.parametrize("count", [False, 1.5, "1", None])
def test_persisted_malformed_activity_is_refused_without_mutation(tmp_path, gate_id, count):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    state = CampaignState.STATIC_VALIDATED if gate_id == "smoke" else CampaignState.MINTED
    _seed_candidate_at(db_path, "camp1", "cand1", state.value, yaml_sha256="h")
    payload = {"result_class": "SCREENING", "strategy_yaml_sha256": "h"}
    if count is not None:
        payload["total_trades"] = count
    artifact = tmp_path / "metrics.json"
    artifact.write_text(json.dumps(payload), encoding="utf-8")
    details = ({"total_trades": count} if gate_id == "smoke" else
               {"result_class": "SCREENING", "signals_present": True})
    machine.apply_gate_result(store, GateResult(
        gate_id=gate_id, campaign_id="camp1", candidate_id="cand1", verdict=Verdict.PASS,
        artifact_path=str(artifact), artifact_sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),
        details=details, produced_at_ms=1), ts_ms=1)
    before = (store.get_candidate_full("cand1")["state"], len(store.list_gate_results("cand1")),
              len(store.list_transitions("cand1")), store.get_oos_status("camp1"),
              hashlib.sha256((tmp_path / "campaign.db").read_bytes()).hexdigest(), artifact.read_bytes())
    for reporter in (build_candidate_status_report, build_run_report):
        with pytest.raises(ReportIntegrityError):
            reporter(store, campaign_id="camp1", candidate_id="cand1")
        assert (store.get_candidate_full("cand1")["state"], len(store.list_gate_results("cand1")),
                len(store.list_transitions("cand1")), store.get_oos_status("camp1"),
                hashlib.sha256((tmp_path / "campaign.db").read_bytes()).hexdigest(), artifact.read_bytes()) == before


@pytest.mark.parametrize("gate_id,count", [("smoke", 1), ("cribado", 2), ("cribado", 0), ("cribado", -1)])
def test_valid_legacy_activity_receipts_render_without_mutation(tmp_path, gate_id, count):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    state = CampaignState.STATIC_VALIDATED if gate_id == "smoke" else CampaignState.MINTED
    _seed_candidate_at(db_path, "camp1", "cand1", state.value, yaml_sha256="h")
    artifact = tmp_path / "metrics.json"
    artifact.write_text(json.dumps({"total_trades": count, "result_class": "SCREENING",
                                    "strategy_yaml_sha256": "h"}), encoding="utf-8")
    details = ({"total_trades": count, "loaded_ok": True, "has_evaluation_evidence": True}
               if gate_id == "smoke" else {"result_class": "SCREENING", "signals_present": count >= 1})
    verdict = Verdict.PASS if count >= 1 else Verdict.FAIL
    machine.apply_gate_result(store, GateResult(
        gate_id=gate_id, campaign_id="camp1", candidate_id="cand1", verdict=verdict,
        artifact_path=str(artifact), artifact_sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),
        details=details, produced_at_ms=1), ts_ms=1)
    before = (store.get_candidate_full("cand1")["state"], len(store.list_gate_results("cand1")),
              len(store.list_transitions("cand1")), store.get_oos_status("camp1"),
              hashlib.sha256((tmp_path / "campaign.db").read_bytes()).hexdigest(), artifact.read_bytes())
    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")
    panel = next(stage for stage in report.stages if stage.gate_id == gate_id)
    assert panel.verdict == verdict.value and panel.details == details
    assert panel.integrity_checked is (gate_id == "cribado")
    run = build_run_report(store, campaign_id="camp1", candidate_id="cand1")
    assert run.in_sample_metrics == (details if gate_id == "smoke" else None)
    assert (store.get_candidate_full("cand1")["state"], len(store.list_gate_results("cand1")),
            len(store.list_transitions("cand1")), store.get_oos_status("camp1"),
            hashlib.sha256((tmp_path / "campaign.db").read_bytes()).hexdigest(), artifact.read_bytes()) == before


def test_status_report_refuses_unknown_campaign(tmp_path):
    db_path, store = _make_store(tmp_path)
    with pytest.raises(CampaignNotFound):
        build_candidate_status_report(store, campaign_id="ghost", candidate_id="c1")


def test_status_report_refuses_unknown_candidate(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    with pytest.raises(CandidateNotFound):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="ghost")


def test_status_report_refuses_cross_campaign_candidate(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_campaign(db_path, "camp2")
    _seed_candidate_at(db_path, "camp2", "cand1", CampaignState.MINTED.value)
    with pytest.raises(CandidateNotFound):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_run_report_refuses_unknown_campaign(tmp_path):
    db_path, store = _make_store(tmp_path)
    with pytest.raises(CampaignNotFound):
        build_run_report(store, campaign_id="ghost", candidate_id="c1")


def test_run_report_refuses_unknown_candidate(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    with pytest.raises(CandidateNotFound):
        build_run_report(store, campaign_id="camp1", candidate_id="ghost")


# ---------------------------------------------------------------------
# Absent stage -- reported, never invented (spec: "A stage with no row is
# REPORTED AS ABSENT and skipped")
# ---------------------------------------------------------------------


def test_absent_stage_is_reported_as_absent_never_invented(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)

    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")

    assert report.current_state == CampaignState.MINTED.value
    assert len(report.stages) > 0
    for stage in report.stages:
        assert stage.present is False
        assert stage.verdict is None
        assert stage.gate_result_id is None
        assert stage.details is None
        assert stage.linked_to_transition is False


def test_absent_stage_ids_match_gate_targets_keys(tmp_path):
    from backend_nautilus.campaign.contracts import GATE_TARGETS

    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.IDEA.value)

    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")

    reported_ids = {stage.gate_id for stage in report.stages}
    assert reported_ids == set(GATE_TARGETS.keys())


# ---------------------------------------------------------------------
# Happy path -- real evidence via machine.apply_gate_result(), never
# invented, never refused (proves the recompute logic agrees with the real
# gate logic it mirrors).
# ---------------------------------------------------------------------


def test_consistent_evidence_renders_without_refusal(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value, yaml_sha256="abc123")

    artifact = tmp_path / "metrics.json"
    artifact.write_text('{"total_trades": 1, "result_class": "SCREENING", "strategy_yaml_sha256": "abc123"}', encoding="utf-8")
    gate_result = GateResult(
        gate_id="cribado",
        campaign_id="camp1",
        candidate_id="cand1",
        verdict=Verdict.PASS,
        artifact_path=str(artifact),
        artifact_sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),
        details={"result_class": "SCREENING", "signals_present": True},
        produced_at_ms=1000,
    )
    machine.apply_gate_result(store, gate_result, ts_ms=1000)

    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")

    cribado_panel = next(s for s in report.stages if s.gate_id == "cribado")
    assert cribado_panel.present is True
    assert cribado_panel.verdict == "PASS"
    assert cribado_panel.linked_to_transition is True
    assert cribado_panel.details == {"result_class": "SCREENING", "signals_present": True}
    assert report.current_state == CampaignState.CRIBADO_PASSED.value

    # Every OTHER stage remains ABSENT -- nothing invented for stages this
    # candidate never reached.
    for stage in report.stages:
        if stage.gate_id != "cribado":
            assert stage.present is False


@pytest.mark.parametrize(
    "gate_id,details,verdict",
    [
        ("semantic_verification", {"examples": [{"example_id": "e1", "matched": True}]}, Verdict.PASS),
        ("cribado", {"result_class": "SCREENING", "signals_present": True}, Verdict.PASS),
        ("replay", {"result_class": "VALIDATED"}, Verdict.PASS),
        ("oos", {"result_class": "VALIDATED"}, Verdict.PASS),
        ("wfo", {"wfo_verdict": "PASS", "accept_warning_opt_in": False}, Verdict.PASS),
        (
            # Phase 7: DSR is the sole gating criterion; `pbo` is a
            # diagnostic-only entry (status="DIAGNOSTIC") that must NOT
            # affect the recomputed verdict.
            "sensitivity",
            {"criteria": {"dsr": {"status": "PASS"}, "pbo": {"status": "DIAGNOSTIC"}}},
            Verdict.PASS,
        ),
        ("scenarios", {"accept_caution_opt_in": False}, Verdict.PASS),
        ("latency", {"age_days": 1.0}, Verdict.PASS),
        (
            "approved_for_paper",
            {
                "scenarios": {"verdict": "PASS"},
                "latency": {"verdict": "PASS"},
            },
            Verdict.PASS,
        ),
    ],
)
def test_recompute_agrees_with_matching_evidence(tmp_path, gate_id, details, verdict):
    """For every gate_id whose details shape supports recompute, a
    genuinely-consistent row never raises -- the refusal fires ONLY on
    disagreement, not on every recomputable gate_id."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    artifact_path = artifact_sha256 = None
    if gate_id == 'replay':
        artifact = tmp_path / 'replay.json'
        artifact.write_text(json.dumps({'strategy_yaml_sha256': 'fixture-hash', 'result_class': 'VALIDATED'}), encoding='utf-8')
        artifact_path = str(artifact)
        artifact_sha256 = hashlib.sha256(artifact.read_bytes()).hexdigest()
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id=gate_id,
        verdict=verdict.value, details=details, artifact_path=artifact_path, artifact_sha256=artifact_sha256,
    )

    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")
    panel = next(s for s in report.stages if s.gate_id == gate_id)
    assert panel.verdict == verdict.value


# ---------------------------------------------------------------------
# Refusal case 1: aggregate rebuilt from persisted per-item evidence
# disagrees with the verdict stored beside it.
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "gate_id,stored_verdict,details",
    [
        # cribado: result_class != SCREENING but stored verdict says PASS.
        ("cribado", "PASS", {"result_class": "EXPERIMENTAL", "signals_present": False}),
        # replay: result_class != VALIDATED but stored verdict says PASS.
        ("replay", "PASS", {"result_class": "EXPERIMENTAL"}),
        # semantic_verification: an unmatched example but stored PASS.
        (
            "semantic_verification",
            "PASS",
            {"examples": [{"example_id": "e1", "matched": False}]},
        ),
        # wfo: FAIL raw verdict but stored PASS.
        ("wfo", "PASS", {"wfo_verdict": "FAIL"}),
        # sensitivity: a FAIL criterion but stored PASS.
        ("sensitivity", "PASS", {"criteria": {"dsr": {"status": "FAIL"}}}),
        # scenarios: bound_fresh_verdicts non-empty but stored PASS.
        ("scenarios", "PASS", {"bound_fresh_verdicts": ["scenarios_x"], "best_verdict": "CAUTION"}),
        # latency: any_bound_fresh_but_failing True but stored PASS.
        ("latency", "PASS", {"any_bound_fresh_but_failing": True, "reason": "failed"}),
        # approved_for_paper: nested scenarios verdict FAIL but stored PASS.
        (
            "approved_for_paper",
            "PASS",
            {"scenarios": {"verdict": "FAIL"}, "latency": {"verdict": "PASS"}},
        ),
    ],
)
def test_recompute_mismatch_refuses_to_render(tmp_path, gate_id, stored_verdict, details):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id=gate_id,
        verdict=stored_verdict, details=details,
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_engine_error_row_is_never_recomputed(tmp_path):
    """ENGINE_ERROR rows are trusted verbatim -- there is nothing to
    'rebuild' from a crash record, and this must never raise."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict=Verdict.ENGINE_ERROR.value,
        details={"reason": "metrics.json ausente"},
    )

    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")
    panel = next(s for s in report.stages if s.gate_id == "cribado")
    assert panel.verdict == "ENGINE_ERROR"


def test_non_recomputable_gate_ids_never_raise_on_odd_looking_evidence(tmp_path):
    """`static_validation`/`smoke` are never recomputed (see reporting.py's
    `_recompute_verdict` docstring) -- this module never invents a check it
    cannot prove against the real gate's code, even when the evidence
    LOOKS internally inconsistent to a naive reader."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.GENERATED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="static_validation",
        verdict="PASS", details={"errors": ["some error still listed"]},
    )
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict="PASS", details={"total_trades": 0, "loaded_ok": True},
    )

    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")
    static_panel = next(s for s in report.stages if s.gate_id == "static_validation")
    smoke_panel = next(s for s in report.stages if s.gate_id == "smoke")
    assert static_panel.verdict == "PASS"
    assert smoke_panel.verdict == "PASS"


# ---------------------------------------------------------------------
# Refusal case 2: a gate-owned current_state without a linked transition.
# ---------------------------------------------------------------------


def test_gate_owned_state_without_linked_transition_refuses(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    # State is gate-owned (CRIBADO_PASSED) but NO campaign_transitions row
    # exists at all -- the candidate got here without any trace of evidence.
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.CRIBADO_PASSED.value)

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_generic_states_never_trigger_the_gate_owned_backstop(tmp_path):
    """IDEA/GENERATED/CANDIDATE_REJECTED (manual)/MINTED are never
    gate-owned -- the backstop must never fire for them, even with zero
    transitions."""
    db_path, store = _make_store(tmp_path)
    for state in (
        CampaignState.IDEA,
        CampaignState.GENERATED,
        CampaignState.MINTED,
    ):
        campaign_id = f"camp_{state.value}"
        candidate_id = f"cand_{state.value}"
        _seed_campaign(db_path, campaign_id)
        _seed_candidate_at(db_path, campaign_id, candidate_id, state.value)
        # Must not raise.
        build_candidate_status_report(store, campaign_id=campaign_id, candidate_id=candidate_id)


# ---------------------------------------------------------------------
# Run report -- both windows, in-sample metrics, not_modeled skip counter,
# inferred parameters, minted candidate id (design.md D-7).
# ---------------------------------------------------------------------


def test_run_report_carries_is_window_oos_status_and_candidate_id(tmp_path):
    """Finding A, judgment day round de fix (BLOCKER/CRITICAL): el reporte
    de run nunca incluye `oos_from`/`oos_to` -- solo el ESTADO de la ventana
    reservada. Ninguna mirada fue revelada para esta campana, asi que el
    estado es `"reserved"`."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value, yaml_sha256="hash123")

    report = build_run_report(store, campaign_id="camp1", candidate_id="cand1")

    assert report.campaign_id == "camp1"
    assert report.candidate_id == "cand1"
    assert report.is_from == _IS_FROM
    assert report.is_to == _IS_TO
    assert report.oos_status == "reserved"
    assert not hasattr(report, "oos_from")
    assert not hasattr(report, "oos_to")
    assert report.minted_yaml_sha256 == "hash123"
    assert report.search_cost == {'trials': 0, 'selection_trials': 0, 'validation_runs': 0,
        'sources': {'camp1': 'historical'}, 'scope_note': 'search cost counts this database only',
        'by_stage_family': {'cribado': 0, 'replay': 0}}


# ---------------------------------------------------------------------
# Finding A, judgment day round 2 de fix (BLOCKER): defensa en profundidad
# -- `details` NUNCA puede contener `oos_from`/`oos_to`, sin importar que
# gate_id escribio la fila (ni siquiera `oos`, cuyo gate real ya no las
# estampa desde el fix -- pero este chequeo no confia SOLO en eso).
# ---------------------------------------------------------------------


@pytest.mark.parametrize("gate_id", ["cribado", "oos", "replay"])
@pytest.mark.parametrize("reserved_key", ["oos_from", "oos_to"])
def test_status_report_refuses_details_carrying_reserved_window_keys(
    tmp_path, gate_id, reserved_key
):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    forged_details = {"result_class": "VALIDATED", "signals_present": True, reserved_key: "2026-05-01"}
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id=gate_id,
        verdict="PASS", details=forged_details,
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_run_report_refuses_smoke_details_carrying_reserved_window_keys(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.SMOKE_PASSED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict="PASS", details={"total_trades": 1, "oos_from": "2026-05-01"},
    )

    with pytest.raises(ReportIntegrityError):
        build_run_report(store, campaign_id="camp1", candidate_id="cand1")


def test_run_report_unsatisfiable_risk_skips_is_always_the_literal_never_zero(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)

    report = build_run_report(store, campaign_id="camp1", candidate_id="cand1")

    assert report.unsatisfiable_risk_skips == "not_modeled"
    assert report.unsatisfiable_risk_skips != 0
    assert report.unsatisfiable_risk_skips != "0"
    assert isinstance(report.unsatisfiable_risk_skips, str)


def test_run_report_in_sample_metrics_absent_when_no_smoke_evidence(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.GENERATED.value)

    report = build_run_report(store, campaign_id="camp1", candidate_id="cand1")

    assert report.in_sample_metrics is None


def test_run_report_in_sample_metrics_reflects_latest_smoke_evidence_verbatim(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.SMOKE_PASSED.value)

    smoke_details = {
        "total_trades": 3,
        "gate_status": "passed",
        "validation_status": "OK",
        "loaded_ok": True,
        "has_evaluation_evidence": True,
    }
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict="PASS", details=smoke_details,
    )

    report = build_run_report(store, campaign_id="camp1", candidate_id="cand1")

    assert report.in_sample_metrics == smoke_details
    # Structural guarantee, not just this fixture: SmokeGate's own contract
    # never stamps PnL/WR (spec "SMOKE_PASSED... MUST NOT read or report
    # any PnL figure") -- this report only ever reflects what's persisted.
    assert "pnl" not in (report.in_sample_metrics or {})
    assert "win_rate" not in (report.in_sample_metrics or {})


def test_run_report_uses_latest_smoke_row_on_retry(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.STATIC_VALIDATED.value)

    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict="ENGINE_ERROR", details={"reason": "crashed"},
    )
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict="PASS", details={"total_trades": 1, "gate_status": "passed", "validation_status": "OK"},
    )

    report = build_run_report(store, campaign_id="camp1", candidate_id="cand1")

    assert report.in_sample_metrics is not None
    assert report.in_sample_metrics["total_trades"] == 1


def test_run_report_inferred_parameters_reflects_approval_state(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")

    _seed_candidate_at(db_path, "camp1", "cand_pending", CampaignState.SEMANTIC_VERIFIED.value)
    pending_report = build_run_report(store, campaign_id="camp1", candidate_id="cand_pending")
    assert pending_report.inferred_parameters_approved is False
    assert pending_report.owner_approval_ts_ms is None

    params_json = json.dumps({"threshold": {"min": 1, "max": 10, "step": 1}}, sort_keys=True)
    approved_hash = authoring.compute_params_sha256(params_json)
    _seed_candidate_at(
        db_path, "camp1", "cand_approved", CampaignState.SEMANTIC_VERIFIED.value,
        params_json=params_json, approved_params_sha256=approved_hash,
        owner_approval_ts_ms=5000,
    )
    approved_report = build_run_report(store, campaign_id="camp1", candidate_id="cand_approved")
    assert approved_report.inferred_parameters_approved is True
    assert approved_report.owner_approval_ts_ms == 5000
    assert approved_report.inferred_parameters_json == params_json


# ---------------------------------------------------------------------
# Finding B (judgment day round de fix -- CRITICAL): a raw
# `json.JSONDecodeError` must never escape this module -- corrupt
# `details_json` is a `ReportIntegrityError`, same taxonomy as every other
# refusal in this module.
# ---------------------------------------------------------------------


def test_status_report_refuses_corrupt_details_json(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result_raw_details(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict="PASS", raw_details_json="{not valid json",
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_run_report_refuses_corrupt_smoke_details_json(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.SMOKE_PASSED.value)
    _insert_gate_result_raw_details(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict="PASS", raw_details_json="{not valid json",
    )

    with pytest.raises(ReportIntegrityError):
        build_run_report(store, campaign_id="camp1", candidate_id="cand1")


# ---------------------------------------------------------------------
# Finding B, judgment day round 2 de fix (CRITICAL -- fix incompleto en
# round 1): `details_json` que ES JSON valido pero NO un objeto (`null`,
# `[]`, `42`, `"x"`) pasaba `json.loads` sin levantar -- `_recompute_verdict`
# entonces llamaba `.get(...)`/`in` sobre un `None`/lista/escalar y crasheaba
# con `AttributeError`/`TypeError` crudos, ninguno de los dos en el
# catch-set de `campaign_routes.py`. Round 1 solo probo `'{not valid json'`
# (JSON invalido) -- este bloque prueba las cuatro formas validas-pero-no-
# objeto, tanto contra la funcion como contra el endpoint HTTP.
# ---------------------------------------------------------------------


@pytest.mark.parametrize("non_mapping_json", ["null", "[]", "42", '"x"'])
def test_status_report_refuses_valid_json_that_is_not_a_mapping(tmp_path, non_mapping_json):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result_raw_details(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict="PASS", raw_details_json=non_mapping_json,
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


@pytest.mark.parametrize("non_mapping_json", ["null", "[]", "42", '"x"'])
def test_run_report_refuses_valid_json_smoke_details_that_is_not_a_mapping(
    tmp_path, non_mapping_json
):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.SMOKE_PASSED.value)
    _insert_gate_result_raw_details(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict="PASS", raw_details_json=non_mapping_json,
    )

    with pytest.raises(ReportIntegrityError):
        build_run_report(store, campaign_id="camp1", candidate_id="cand1")


# ---------------------------------------------------------------------
# Finding C (judgment day round de fix -- WARNING): malformed evidence on a
# recompute-covered gate must REFUSE, never silently skip the integrity
# check. Each case below is a bypass judge A traced concretely.
# ---------------------------------------------------------------------


def test_sensitivity_garbage_criterion_status_refuses(tmp_path):
    """A `criteria.dsr.status` value outside PASS/FAIL/INCONCLUSIVE used to
    fall through `_recompute_verdict`'s final `return None` and render the
    stored PASS unchecked."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="sensitivity",
        verdict="PASS", details={"criteria": {"dsr": {"status": "GARBAGE"}}},
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_sensitivity_diagnostic_masquerading_as_gating_status_refuses(tmp_path):
    """Phase 7: a diagnostic entry (`bootstrap_pnl_ci_low`/`mc_p_value`/
    `pbo`) whose persisted `status` is anything other than `"DIAGNOSTIC"`
    is corrupted evidence -- `SensitivityGate` never stamps any other
    value there, so a row claiming `pbo.status="FAIL"` cannot legitimately
    exist and must refuse rather than silently ignore it."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="sensitivity",
        verdict="PASS",
        details={"criteria": {"dsr": {"status": "PASS"}, "pbo": {"status": "FAIL"}}},
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_sensitivity_missing_dsr_criterion_refuses(tmp_path):
    """Phase 7: `criteria` present but without a `dsr` key at all (e.g. an
    evidence row from a pre-Phase-7 shape, or a hand-edited one) is
    corrupted evidence -- `SensitivityGate` always stamps `dsr` (it is the
    sole gating criterion), so its absence can never be legitimate."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="sensitivity",
        verdict="PASS",
        details={"criteria": {"pbo": {"status": "DIAGNOSTIC", "value": 0.2}}},
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_wfo_unrecognized_verdict_refuses(tmp_path):
    """A `wfo_verdict` outside PASS/WARNING/FAIL used to render the stored
    PASS unchecked instead of refusing corrupt evidence."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="wfo",
        verdict="PASS", details={"wfo_verdict": "GARBAGE"},
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_semantic_verification_missing_examples_key_refuses(tmp_path):
    """`details` with the `examples` key deleted entirely used to render the
    stored PASS unchecked."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="semantic_verification",
        verdict="PASS", details={},
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


@pytest.mark.parametrize(
    "gate_id,details",
    [
        # cribado: 'result_class' key deleted entirely.
        ("cribado", {"signals_present": True}),
        # cribado: 'signals_present' key deleted entirely.
        ("cribado", {"result_class": "SCREENING"}),
        # replay: 'result_class' key deleted entirely.
        ("replay", {}),
        # oos: 'result_class' key deleted entirely.
        ("oos", {}),
    ],
)
def test_cribado_replay_oos_missing_key_refuses(tmp_path, gate_id, details):
    """Round 2, Finding C (WARNING -- fix incompleto en round 1): a
    diferencia de `semantic_verification`/`sensitivity`/`wfo`/`scenarios`/
    `latency`/`approved_for_paper` (todos corregidos en round 1), las ramas
    `cribado`/`replay`/`oos` seguian usando `.get(...)` puro -- una clave
    ausente degradaba en silencio a FAIL en vez de rehusar. Aca la clave
    critica esta AUSENTE, no solo con un valor 'raro' -- antes esto NUNCA
    levantaba `ReportIntegrityError`."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id=gate_id,
        verdict="PASS", details=details,
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_cribado_non_boolean_signals_present_refuses(tmp_path):
    """`signals_present` presente pero de tipo incorrecto (no booleano) --
    CribadoGate SIEMPRE la estampa como `bool` (`isinstance(total_trades,
    int) and total_trades >= 1`)."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict="PASS", details={"result_class": "SCREENING", "signals_present": "yes"},
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


@pytest.mark.parametrize(
    "gate_id,details,stored_verdict",
    [
        # Round 2, Finding C: BEFORE the fix, a missing key degraded to
        # FAIL via `.get(...) -> None/False`, and a stored FAIL matched it
        # -- rendering `integrity_checked=True` for evidence that was never
        # genuinely re-derived (the exact regression Finding C names).
        ("cribado", {}, "FAIL"),
        ("replay", {}, "FAIL"),
        ("oos", {}, "FAIL"),
    ],
)
def test_missing_key_never_renders_as_verified_fail(tmp_path, gate_id, details, stored_verdict):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id=gate_id,
        verdict=stored_verdict, details=details,
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_approved_for_paper_non_mapping_subblocks_refuses(tmp_path):
    """`scenarios`/`latency` sub-blocks replaced by non-mappings used to
    render the stored PASS unchecked."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="approved_for_paper",
        verdict="PASS", details={"scenarios": "not-a-mapping", "latency": "not-a-mapping"},
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


# ---------------------------------------------------------------------
# Finding D (judgment day round de fix -- WARNING): SmokeGate can only ever
# produce PASS or ENGINE_ERROR -- a persisted `FAIL`/`INCONCLUSIVE` smoke
# row is a checkable contradiction and must refuse, both in the status
# report and (never publishing forged details) in the run report.
# ---------------------------------------------------------------------


@pytest.mark.parametrize("forged_verdict", ["FAIL", "INCONCLUSIVE"])
def test_forged_smoke_verdict_refuses_status_report(tmp_path, forged_verdict):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.GENERATED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict=forged_verdict, details={"total_trades": 3, "loaded_ok": True},
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


@pytest.mark.parametrize("forged_verdict", ["FAIL", "INCONCLUSIVE"])
def test_forged_smoke_verdict_refuses_run_report_never_publishes_details(
    tmp_path, forged_verdict
):
    """A forged smoke row must refuse BEFORE `build_run_report` ever
    publishes its `details_json` verbatim as `in_sample_metrics` --
    including a row mutated to carry fabricated `pnl`/`win_rate` keys."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.GENERATED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict=forged_verdict,
        details={"total_trades": 3, "pnl": 999999.0, "win_rate": 1.0},
    )

    with pytest.raises(ReportIntegrityError):
        build_run_report(store, campaign_id="camp1", candidate_id="cand1")


# ---------------------------------------------------------------------
# Finding E (judgment day round de fix -- WARNING, both judges): each
# `StagePanel` must disclose whether its verdict was independently
# re-derived and verified, or merely shown verbatim on trust.
# ---------------------------------------------------------------------


def test_integrity_checked_true_for_recomputed_matching_gate(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict="PASS", details={"result_class": "SCREENING", "signals_present": True},
    )

    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")
    panel = next(s for s in report.stages if s.gate_id == "cribado")
    assert panel.integrity_checked is True


def test_integrity_checked_false_for_not_recomputable_by_design_gates(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.GENERATED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="static_validation",
        verdict="PASS", details={"errors": []},
    )
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict="PASS", details={"total_trades": 0, "loaded_ok": True},
    )

    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")
    static_panel = next(s for s in report.stages if s.gate_id == "static_validation")
    smoke_panel = next(s for s in report.stages if s.gate_id == "smoke")
    assert static_panel.integrity_checked is False
    assert smoke_panel.integrity_checked is False


def test_integrity_checked_false_for_engine_error_rows(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict="ENGINE_ERROR", details={"reason": "crashed"},
    )

    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")
    panel = next(s for s in report.stages if s.gate_id == "cribado")
    assert panel.integrity_checked is False


def test_integrity_checked_false_for_absent_stage(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)

    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")
    for panel in report.stages:
        assert panel.integrity_checked is False


def test_reporting_refuses_mutated_testnet_evidence_artifact(tmp_path):
    """A stored TESTNET PASS cannot survive evidence-byte drift."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value, yaml_sha256="h")
    evidence = tmp_path / "candidate-evidence.json"
    evidence.write_text(json.dumps({"sessions": []}), encoding="utf-8")
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="testnet",
        verdict="PASS", details={"session_ids": ["s1"], "min_sessions": 1, "max_age_days": 1},
        artifact_path=str(evidence), artifact_sha256=hashlib.sha256(evidence.read_bytes()).hexdigest(),
    )
    evidence.write_text(json.dumps({"sessions": ["mutated"]}), encoding="utf-8")

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


@pytest.mark.parametrize("comparisons", [None, []])
def test_reporting_paper_count_mismatch_is_readable(tmp_path, comparisons):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.CANDIDATE_REJECTED.value)
    details = {"reason": "trade_count_mismatch", "live_trade_count": 1,
               "replay_trade_count": 0, "live_content_bound": False,
               "session_snapshot_path": "snapshot.json"}
    if comparisons is not None:
        details["comparisons"] = comparisons
    result_id = _insert_gate_result(db_path, campaign_id="camp1", candidate_id="cand1",
                                    gate_id="paper", verdict="FAIL", details=details)
    _insert_transition(db_path, campaign_id="camp1", candidate_id="cand1",
                       from_state="APPROVED_FOR_PAPER", to_state="CANDIDATE_REJECTED",
                       gate_result_id=result_id)
    report = build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")
    panel = next(stage for stage in report.stages if stage.gate_id == "paper")
    assert panel.verdict == "FAIL"
    assert panel.details == {k: v for k, v in details.items() if k != 'session_snapshot_path'}
    assert panel.details['reason'] == 'trade_count_mismatch'
    assert 'session_snapshot_path' not in panel.details


@pytest.mark.parametrize("changes", [
    {"reason": ""}, {"reason": None}, {"live_trade_count": None},
    {"replay_trade_count": True}, {"replay_trade_count": -1},
    {"replay_trade_count": 1}, {"comparisons": None},
])
def test_reporting_refuses_malformed_paper_rejection(tmp_path, changes):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    details = {"reason": "trade_count_mismatch", "live_trade_count": 1,
               "replay_trade_count": 0, "comparisons": []}
    details.update(changes)
    _insert_gate_result(db_path, campaign_id="camp1", candidate_id="cand1",
                        gate_id="paper", verdict="FAIL", details=details)
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_reporting_refuses_paper_snapshot_provenance_mismatch(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    replay, snapshot = tmp_path / "trades.json", tmp_path / "snapshot.json"
    replay.write_text("[]", encoding="utf-8")
    snapshot.write_text(json.dumps({"campaign_id": "camp1", "candidate_id": "cand1",
        "strategy": "s", "strategy_yaml_sha256": "h"}), encoding="utf-8")
    replay_ref = {"path": str(replay), "sha256": hashlib.sha256(replay.read_bytes()).hexdigest()}
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="paper",
        verdict="PASS", details={"comparisons": [{"matched": True}],
            "snapshot_provenance": {"campaign_id": "other", "candidate_id": "cand1",
                "strategy": "s", "strategy_yaml_sha256": "h"},
            "artifact_refs": {"metrics": replay_ref, "trades": replay_ref, "snapshot": {
                "path": str(snapshot), "sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest()}}},
        artifact_path=str(replay), artifact_sha256=hashlib.sha256(replay.read_bytes()).hexdigest(),
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_reporting_refuses_approval_link_to_wrong_evidence_row(tmp_path):
    """APPROVED_FOR_REAL must resolve its exact recorded evidence IDs, not latest rows."""
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    paper_artifact = tmp_path / "paper-trades.json"
    paper_artifact.write_text("[]", encoding="utf-8")
    testnet_artifact = tmp_path / "testnet-evidence.json"
    testnet_artifact.write_text('{"sessions": []}', encoding="utf-8")
    replay_id = _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="replay", verdict="PASS",
        details={"result_class": "VALIDATED"}, artifact_sha256="replay-hash",
    )
    paper_id = _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="paper", verdict="PASS",
        details={"trade_count": 1, "bar_window_tolerance": 1,
                 "comparisons": [{"matched": True}]}, artifact_path=str(paper_artifact),
        artifact_sha256=hashlib.sha256(paper_artifact.read_bytes()).hexdigest(),
    )
    testnet_id = _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="testnet", verdict="PASS",
        details={"session_ids": ["s1"], "min_sessions": 1, "max_age_days": 1},
        artifact_path=str(testnet_artifact), artifact_sha256=hashlib.sha256(testnet_artifact.read_bytes()).hexdigest(),
    )
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="approved_for_real",
        verdict="PASS", details={"evidence_links": {
            "replay": {"id": replay_id, "sha256": "replay-hash", "verdict": "PASS"},
            "paper": {"id": paper_id + 999, "sha256": hashlib.sha256(paper_artifact.read_bytes()).hexdigest(), "verdict": "PASS"},
            "testnet": {"id": testnet_id, "sha256": hashlib.sha256(testnet_artifact.read_bytes()).hexdigest(), "verdict": "PASS"},
        }},
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


@pytest.mark.parametrize("mutation", ["policy", "snapshot", "session_id", "alias"])
def test_reporting_refuses_testnet_policy_or_snapshot_drift(tmp_path, mutation):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value)
    evidence = tmp_path / "evidence.json"
    snapshot = tmp_path / "snapshot.json"
    evidence.write_text('{"sessions": []}', encoding="utf-8")
    snapshot.write_text(json.dumps({"session_id": "s1", "campaign_id": "camp1",
                                    "candidate_id": "cand1", "strategy": "s",
                                    "strategy_yaml_sha256": "h"}), encoding="utf-8")
    snapshot_hash = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    details = {
        "session_ids": ["s1"], "min_sessions": 1, "max_age_days": 1,
        "policy": {"min_sessions": 1, "max_age_days": 1, "now_ms": 1},
        "sessions_root": str(tmp_path),
        "accepted_sessions": [{"session_id": "s1", "snapshot_path": str(snapshot),
                               "snapshot_sha256": snapshot_hash, "campaign_id": "camp1",
                               "candidate_id": "cand1", "strategy": "s", "strategy_yaml_sha256": "h"}],
    }
    if mutation == "policy":
        details["policy"]["max_age_days"] = 2
    elif mutation == "snapshot":
        snapshot.write_text('{"session": "forged"}', encoding="utf-8")
    elif mutation == "session_id":
        details["accepted_sessions"][0]["session_id"] = "other"
    else:
        details["accepted_sessions"].append(dict(details["accepted_sessions"][0], session_id="alias"))
        details["session_ids"].append("alias")
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="testnet", verdict="PASS",
        details=details, artifact_path=str(evidence),
        artifact_sha256=hashlib.sha256(evidence.read_bytes()).hexdigest(),
    )
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


def test_sensitivity_stress_read_from_verified_artifact(tmp_path):
    db, store = _seed_reporting_candidate(tmp_path)
    stress = {'n_sims': 1234, 'risk_of_ruin': 0.1, 'drawdown_p95': 23.4}
    ref = _json_ref(tmp_path / 'robustness.json', {'strategy_yaml_sha256': 'h', 'montecarlo': {'stress_paths': stress}})
    _insert_gate_result(db, campaign_id='camp1', candidate_id='cand1', gate_id='sensitivity', verdict='PASS',
                        details={'criteria': {'dsr': {'status': 'PASS'}}}, artifact_path=ref['path'], artifact_sha256=ref['sha256'])
    report = build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')
    panel = next(s for s in report.stages if s.gate_id == 'sensitivity')
    assert panel.mc_stress == stress
    (tmp_path / 'robustness.json').write_text('{}', encoding='utf-8')
    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id='camp1', candidate_id='cand1')


def _seed_reporting_candidate(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", CampaignState.MINTED.value, yaml_sha256="h")
    return db_path, store


def _json_ref(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
def test_reporting_refuses_paper_authoritative_strategy_disagreement(tmp_path):
    db_path, store = _seed_reporting_candidate(tmp_path)
    refs = {
        "metrics": _json_ref(tmp_path / "metrics.json", {"strategy": "authoritative"}),
        "trades": _json_ref(tmp_path / "trades.json", []),
        "snapshot": _json_ref(tmp_path / "snapshot.json", {"campaign_id": "camp1", "candidate_id": "cand1", "strategy": "forged", "strategy_yaml_sha256": "h"}),
    }
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="paper",
        verdict="PASS", details={"comparisons": [{"matched": True}],
            "snapshot_provenance": {"campaign_id": "camp1", "candidate_id": "cand1", "strategy": "forged", "strategy_yaml_sha256": "h"}, "artifact_refs": refs},
        artifact_path=refs["trades"]["path"], artifact_sha256=refs["trades"]["sha256"],
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")
def _testnet_reporting_details(tmp_path, claimed, accepted, minimum):
    accepted_sessions = []
    for session_id in accepted:
        session_dir = tmp_path / session_id
        session_dir.mkdir()
        identity = {"session_id": session_id, "campaign_id": "camp1", "candidate_id": "cand1", "strategy": "s", "strategy_yaml_sha256": "h"}
        ref = _json_ref(session_dir / "snapshot.json", identity)
        accepted_sessions.append(identity | {"snapshot_path": ref["path"], "snapshot_sha256": ref["sha256"]})
    return {"session_ids": claimed, "min_sessions": minimum, "max_age_days": 1, "policy": {"min_sessions": minimum, "max_age_days": 1, "now_ms": 1},
        "sessions_root": str(tmp_path), "accepted_sessions": accepted_sessions}


@pytest.mark.parametrize(("claimed", "accepted", "minimum"), [
    (["claimed"], ["accepted"], 1), (["s1", "unsupported"], ["s1"], 2)],
    ids=["claimed-vs-accepted-disagreement", "insufficient-independently-validated-sessions"],
)
def test_reporting_refuses_testnet_session_evidence(tmp_path, claimed, accepted, minimum):
    db_path, store = _seed_reporting_candidate(tmp_path)
    evidence = _json_ref(tmp_path / "evidence.json", {"sessions": []})
    _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="testnet",
        verdict="PASS", details=_testnet_reporting_details(tmp_path, claimed, accepted, minimum),
        artifact_path=evidence["path"],
        artifact_sha256=evidence["sha256"],
    )

    with pytest.raises(ReportIntegrityError):
        build_candidate_status_report(store, campaign_id="camp1", candidate_id="cand1")


@pytest.mark.parametrize("gate_id", ["replay", "oos"])
def test_legacy_nonvalidated_evidence_rederives_fail(gate_id):
    from backend_nautilus.campaign.reporting import _recompute_verdict
    from backend_nautilus.campaign.contracts import Verdict
    details = {"result_class": "EXPERIMENTAL", "execution_mode": "nautilus_trade_fill",
               "total_trades": 38, "min_trades_check": {"below_min": False}}
    assert _recompute_verdict(gate_id, details, candidate_id="cand1") == Verdict.FAIL
