import copy

from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.generator.screening_priority import canonical_yaml_sha256

import pytest

from backend_nautilus.api.fresh_run_artifacts import _json_hash

from backend.api import generator_routes


@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('changed', ['none', 'run_id', 'strategy_id', 'dispatch_id', 'missing_run_id', 'missing_strategy_id', 'malformed'])
def test_production_binding_identity_and_bad_yaml_http(monkeypatch, nested, changed):
    yaml_content = 'name: candidate\ndirection: LONG\n'
    yaml_hash = canonical_yaml_sha256(yaml_content)
    def make_attempt(rank, strategy_id):
        binding = {'schema_version': '1.0', 'run_id': 'run', 'strategy_id': strategy_id,
                   'dispatch_id': f'dispatch-{rank}', 'yaml_sha256': yaml_hash,
                   'date_from': '2026-01-01', 'date_to': '2026-01-08', 'economics': {'leverage': 2}}
        if rank == 1 and changed in ('run_id', 'strategy_id', 'dispatch_id'):
            binding[changed] = {'run_id': 'other', 'strategy_id': 9, 'dispatch_id': 'other'}[changed]
        if rank == 1 and changed.startswith('missing_'):
            binding.pop(changed.removeprefix('missing_'))
        source = {'expected_binding_sha256': _json_hash(binding), 'metrics': {'profit_factor_haircut': 1.5, 'total_trades': 2}}
        source['receipt_sha256'] = _json_hash(source)
        return {'run_id': 'run', 'rank': rank, 'strategy_id': strategy_id, 'dispatch_id': f'dispatch-{rank}',
                'status': 'REJECTED', 'expected_binding': binding,
                'receipt': {'verified_receipt': source} if nested else source}
    attempts = [make_attempt(1, 7), make_attempt(2, 8)]
    class Storage:
        async def get_milestone(self, run_id): return {'state': 'COMPLETED_NO_VALIDATED_CANDIDATE'}
        async def get_run_config_dict(self, run_id): return {}
        async def get_llm_run_config(self, run_id): raise KeyError(run_id)
        async def get_run_iterations(self, run_id): return []
        async def get_shortlist(self, run_id): return [{'run_id': run_id, 'rank': rank, 'strategy_id': sid, 'yaml_sha256': yaml_hash} for rank, sid in ((1, 7), (2, 8))]
        async def get_validation_attempts(self, run_id): return attempts
        async def get_validated_candidate(self, run_id): return None
        async def get_strategy_detail(self, strategy_id): return {'yaml_content': 'name: [broken' if strategy_id == 7 and changed == 'malformed' else yaml_content}
    monkeypatch.setattr(generator_routes, '_storage', Storage())
    app = FastAPI()
    app.include_router(generator_routes.router)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get('/api/generator/llm/milestones/run')
    assert response.status_code == 200
    data = response.json()
    assert data['state'] == 'COMPLETED_NO_VALIDATED_CANDIDATE'
    first, second = data['shortlist']
    assert (first['replay_pf'], first['replay_trades']) == ((1.5, 2) if changed == 'none' else (None, None))
    assert (second['replay_pf'], second['replay_trades']) == (1.5, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['foreign', 'missing', 'valid', 'infinity', 'invalid_haircut'])
async def test_bound_rejected_evidence(monkeypatch, case):
    binding = {'yaml_sha256': 'a' * 64, 'fidelity_gate_sha256': 'b' * 64}
    digest = _json_hash(binding)
    metrics = {'profit_factor': 3.1, 'profit_factor_haircut': 3, 'total_trades': 2}
    if case == 'infinity':
        metrics.update(profit_factor='Infinity', profit_factor_haircut='Infinity')
    if case == 'invalid_haircut':
        metrics['profit_factor_haircut'] = 'inf'
    verified = {'accepted': True, 'result_class': 'VALIDATED', 'expected_binding_sha256': digest, 'artifact_hashes': {}, 'process_identity': {}, 'metrics': metrics}
    if case == 'foreign': verified['expected_binding_sha256'] = _json_hash({**binding, 'yaml_sha256': 'c' * 64})
    if case == 'missing': verified.pop('expected_binding_sha256')
    verified['receipt_sha256'] = _json_hash(verified)
    attempt = {'run_id': 'run', 'strategy_id': 7, 'rank': 1, 'attempt_no': 1, 'status': 'REJECTED', 'expected_binding': binding, 'receipt': {'accepted': False, 'reason': 'fresh_replay_below_targets: trades 2 < 5', 'verified_receipt': verified}}
    class Storage:
        async def get_milestone(self, run_id): return {'state': 'VALIDATING'}
        async def get_run_config_dict(self, run_id): return {}
        async def get_llm_run_config(self, run_id): raise KeyError(run_id)
        async def get_run_iterations(self, run_id): return []
        async def get_shortlist(self, run_id): return [{'rank': 1, 'strategy_id': 7, 'yaml_sha256': 'a' * 64}]
        async def get_validation_attempts(self, run_id): return [attempt]
        async def get_validated_candidate(self, run_id): return None
        async def get_strategy_detail(self, strategy_id): return {}
    monkeypatch.setattr(generator_routes, '_storage', Storage())
    result = await generator_routes.get_screening_milestone('run')
    row = result['shortlist'][0]
    assert row['replay_status'] == 'REJECTED'
    assert row['result_class'] == 'SCREENING'
    assert result['candidate'] is None
    assert row['replay_trades'] == (None if case in ('foreign', 'missing') else 2)
    assert row['replay_pf'] == ({'valid': 3, 'infinity': 'Infinity'}.get(case))


@pytest.mark.asyncio
@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('change', ['none', 'profit_factor_haircut', 'total_trades', 'missing_digest', 'bad_digest', 'extra_field'])
async def test_bound_receipt_digest_covers_projected_metrics(monkeypatch, nested, change):
    binding = {'yaml_sha256': 'a' * 64}
    source = {'schema_version': '1.0', 'accepted': True, 'result_class': 'VALIDATED',
              'expected_binding_sha256': _json_hash(binding), 'artifact_hashes': {},
              'process_identity': {}, 'metrics': {'profit_factor_haircut': 1.5, 'total_trades': 2}}
    source['receipt_sha256'] = _json_hash(source)
    if change in ('profit_factor_haircut', 'total_trades'):
        source['metrics'][change] = 9
    elif change == 'missing_digest':
        source.pop('receipt_sha256')
    elif change == 'bad_digest':
        source['receipt_sha256'] = '0' * 64
    elif change == 'extra_field':
        source['extra'] = 'tampered'
    receipt = {'accepted': False, 'reason': 'insuficiente', 'verified_receipt': source} if nested else source
    attempt = {'rank': 1, 'strategy_id': 7, 'status': 'REJECTED', 'expected_binding': binding, 'receipt': receipt}

    class Storage:
        async def get_milestone(self, run_id): return {'state': 'VALIDATING'}
        async def get_run_config_dict(self, run_id): return {}
        async def get_llm_run_config(self, run_id): raise KeyError(run_id)
        async def get_run_iterations(self, run_id): return []
        async def get_shortlist(self, run_id): return [{'rank': 1, 'strategy_id': 7, 'yaml_sha256': 'a' * 64}]
        async def get_validation_attempts(self, run_id): return [attempt]
        async def get_validated_candidate(self, run_id): return None
        async def get_strategy_detail(self, strategy_id): return {}

    monkeypatch.setattr(generator_routes, '_storage', Storage())
    row = (await generator_routes.get_screening_milestone('run'))['shortlist'][0]
    assert row['replay_metrics'] == ({'profit_factor_haircut': 1.5, 'total_trades': 2} if change == 'none' else {})
    assert row['result_class'] == 'SCREENING'


@pytest.mark.asyncio
async def test_rejected_receipt_projects_verified_replay_metrics(monkeypatch):
    class Storage:
        async def get_milestone(self, run_id): return {"run_id": run_id, "state": "COMPLETED_NO_VALIDATED_CANDIDATE"}
        async def get_run_config_dict(self, run_id): return {}
        async def get_llm_run_config(self, run_id): raise KeyError(run_id)
        async def get_run_iterations(self, run_id): return []
        async def get_shortlist(self, run_id): return [{"rank": 1, "strategy_id": 7, "yaml_sha256": "a" * 64}]
        async def get_validation_attempts(self, run_id):
            return [{"rank": 1, "status": "REJECTED", "receipt": {"accepted": False, "reason": "insuficiente", "verified_receipt": {"metrics": {"profit_factor_haircut": 0, "profit_factor": 1.2, "total_trades": 0}}}}]
        async def get_validated_candidate(self, run_id): return None
        async def get_strategy_detail(self, strategy_id): return {"profit_factor": 9, "total_trades": 50}

    monkeypatch.setattr(generator_routes, "_storage", Storage())
    result = await generator_routes.get_screening_milestone("run")
    row = result["shortlist"][0]
    assert row["replay_pf"] == 0
    assert row["replay_trades"] == 0
    assert row["result_class"] == "SCREENING"
    assert result["attempts"][0]["receipt"]["reason"] == "insuficiente"
    assert result["candidate"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt,expected_reason,expect_metrics", [
    ({"accepted": False, "error": "ArtifactVerificationError", "message": "fresh result is not VALIDATED"}, "El resultado fresco no está VALIDATED.", False),
    ({"accepted": False, "error": "ArtifactVerificationError", "message": "fresh result is not VALIDATED", "metrics": {"profit_factor": 9, "total_trades": 9}}, "El resultado fresco no está VALIDATED.", False),
    ({"accepted": False, "error": "OtherError", "message": "private exception text", "reason": "private exception text"}, "No se pudo verificar el Replay fresco.", False),
    ({"accepted": False, "error": "ArtifactVerificationError", "message": "private exception text"}, "No se pudo verificar el Replay fresco.", False),
    ({"accepted": False, "reason": "insuficiente", "metrics": {"profit_factor": 2}}, "insuficiente", True),
])
async def test_rejected_receipt_safe_reason_and_unchanged_attempt(monkeypatch, receipt, expected_reason, expect_metrics):
    attempt = {"run_id": "run", "rank": 1, "strategy_id": 7, "status": "REJECTED", "receipt": receipt}
    original = copy.deepcopy(attempt)

    class Storage:
        async def get_milestone(self, run_id): return {"state": "VALIDATING"}
        async def get_run_config_dict(self, run_id): return {}
        async def get_llm_run_config(self, run_id): raise KeyError(run_id)
        async def get_run_iterations(self, run_id): return []
        async def get_shortlist(self, run_id): return [{"run_id": run_id, "rank": 1, "strategy_id": 7, "yaml_sha256": "a" * 64}]
        async def get_validation_attempts(self, run_id): return [attempt]
        async def get_validated_candidate(self, run_id): return None
        async def get_strategy_detail(self, strategy_id): return {}

    monkeypatch.setattr(generator_routes, "_storage", Storage())
    result = await generator_routes.get_screening_milestone("run")
    row = result["shortlist"][0]
    assert row["replay_reason"] == expected_reason
    assert row["replay_status"] == "REJECTED"
    assert row["replay_metrics"] == ({"profit_factor": 2} if expect_metrics else {})
    assert row["replay_pf"] == (2 if expect_metrics else None)
    assert row["replay_trades"] is None
    assert row["result_class"] == "SCREENING"
    assert result["candidate"] is None
    assert result["attempts"] == [original]
    assert attempt == original


@pytest.mark.asyncio
async def test_invalid_haircut_never_falls_back_to_raw(monkeypatch):
    class Storage:
        async def get_milestone(self, run_id): return {"state": "VALIDATING"}
        async def get_run_config_dict(self, run_id): return {}
        async def get_llm_run_config(self, run_id): raise KeyError(run_id)
        async def get_run_iterations(self, run_id): return []
        async def get_shortlist(self, run_id): return [{"rank": 1, "strategy_id": 7, "yaml_sha256": "a" * 64}]
        async def get_validation_attempts(self, run_id): return [{"rank": 1, "status": "REJECTED", "receipt": {"metrics": {"profit_factor": 2, "profit_factor_haircut": "bad", "extra": {"untrusted": True}}}}]
        async def get_validated_candidate(self, run_id): return None
        async def get_strategy_detail(self, strategy_id): return {}
    monkeypatch.setattr(generator_routes, "_storage", Storage())
    row = (await generator_routes.get_screening_milestone("run"))["shortlist"][0]
    assert row["replay_pf"] is None
    assert row["replay_metrics"] == {"profit_factor": 2, "profit_factor_haircut": None}
    assert row["result_class"] == "SCREENING"


@pytest.mark.asyncio
async def test_latest_attempt_identity_and_direct_metrics_preserved(monkeypatch):
    class Storage:
        async def get_milestone(self, run_id): return {"state": "VALIDATING"}
        async def get_run_config_dict(self, run_id): return {}
        async def get_llm_run_config(self, run_id): raise KeyError(run_id)
        async def get_run_iterations(self, run_id): return []
        async def get_shortlist(self, run_id): return [{"run_id": run_id, "rank": 1, "strategy_id": 7, "yaml_sha256": "a" * 64}]
        async def get_validation_attempts(self, run_id):
            return [
                {"run_id": run_id, "rank": 1, "strategy_id": 7, "attempt_no": 2, "status": "REJECTED", "receipt": {"reason": "nuevo", "verified_receipt": {"metrics": {"profit_factor": 1.2, "profit_factor_haircut": 0, "total_trades": 3}}}},
                {"run_id": run_id, "rank": 1, "strategy_id": 7, "attempt_no": 1, "status": "REJECTED", "receipt": {"reason": "viejo", "metrics": {"profit_factor": 9}}},
            ]
        async def get_validated_candidate(self, run_id): return None
        async def get_strategy_detail(self, strategy_id): return {}
    monkeypatch.setattr(generator_routes, "_storage", Storage())
    row = (await generator_routes.get_screening_milestone("run"))["shortlist"][0]
    assert row["replay_pf"] == 0
    assert row["replay_trades"] == 3
    assert row["replay_metrics"]["profit_factor"] == 1.2
    assert row["replay_reason"] == "nuevo"


@pytest.mark.asyncio
@pytest.mark.parametrize("latest", [
    {"rank": 1, "strategy_id": 8, "status": "REJECTED", "receipt": {"accepted": False, "error": "ArtifactVerificationError", "message": "fresh result is not VALIDATED", "metrics": {"profit_factor": 2, "total_trades": 3}}},
    {"rank": 1, "strategy_id": 7, "status": "RUNNING"},
    {"rank": 1, "strategy_id": 7, "status": "REJECTED", "receipt": {"metrics": {"profit_factor": 2}, "verified_receipt": {"metrics": {"profit_factor": 3}}}},
    {"rank": 1, "strategy_id": 7, "status": "REJECTED", "receipt": {"verified_receipt": {"metrics": {"profit_factor": "bad", "total_trades": True}}}},
])
async def test_invalid_or_newer_attempt_never_reuses_old_evidence(monkeypatch, latest):
    class Storage:
        async def get_milestone(self, run_id): return {"state": "VALIDATING"}
        async def get_run_config_dict(self, run_id): return {}
        async def get_llm_run_config(self, run_id): raise KeyError(run_id)
        async def get_run_iterations(self, run_id): return []
        async def get_shortlist(self, run_id): return [{"rank": 1, "strategy_id": 7, "yaml_sha256": "a" * 64}]
        async def get_validation_attempts(self, run_id): return [{"rank": 1, "status": "REJECTED", "receipt": {"metrics": {"profit_factor": 9, "total_trades": 9}}}, latest]
        async def get_validated_candidate(self, run_id): return None
        async def get_strategy_detail(self, strategy_id): return {}

    monkeypatch.setattr(generator_routes, "_storage", Storage())
    row = (await generator_routes.get_screening_milestone("run"))["shortlist"][0]
    assert row["replay_pf"] is None
    assert row["replay_trades"] is None
    assert row["replay_reason"] is None
    assert not row["replay_metrics"]
