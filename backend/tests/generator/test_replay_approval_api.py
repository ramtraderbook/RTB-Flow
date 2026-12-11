"""Replay approval on promote and the save block (S16-S19).

"Approved" only comes from a fresh full-window Replay Nautilus where the
operator's filters are applied again on faithful numbers.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.api.generator_routes as _gr
from backend.generator.replay_approval import operator_filters_from_run_config

YAML = "name: probe\ndirection: LONG\n"
WINDOW = {"date_from": "2026-03-01", "date_to": "2026-03-31"}
AUTO_FILTERS = {
    "min_profit_factor": 1.0, "max_drawdown_pct": 15.0, "min_trades": 10,
    "min_win_rate": 40.0, "max_consecutive_losses": 15, "min_avg_trade_pnl": 0.0,
    "max_stagnation_pct": 90.0,
}
GOOD_METRICS = {
    "total_trades": 40, "profit_factor": 1.6, "max_drawdown_pct": 8.0, "win_rate": 55.0,
    "max_consecutive_losses": 4, "avg_trade": 1.2, "avg_win": 4.0, "avg_loss": -2.0,
    "total_pnl": 48.0, "result_class": "VALIDATED",
    "date_from": "2026-03-01", "date_to": "2026-03-31",
    "processed_aggtrade_days_utc": [f"2026-03-{day:02d}" for day in range(1, 32)],
}
EQUITY = [{"timestamp": i, "equity": 500.0 + i} for i in range(20)]


def _state():
    return {
        "status": "done", "cache_mode": "none", "execution_mode": "nautilus_trade_fill",
        "result_class": "VALIDATED", "yaml_fingerprint": "fp", **WINDOW,
        "capital": 500, "leverage": 5, "fees_pct": 0.055,
        "maker_fees_pct": 0.02, "slippage_pct": 0.01,
    }


def _call_promote(run_config, metrics, *, evidence_available=True):
    storage = MagicMock()
    storage.get_strategy_by_id = AsyncMock(
        return_value={"id": 42, "run_id": "gen_1", "yaml_content": YAML, "fitness_json": "{}"}
    )
    storage.get_run_config_dict = AsyncMock(return_value=run_config)
    storage.record_strategy_promotion = AsyncMock(return_value=None)
    _gr.set_generator_components(MagicMock(), storage, ws_manager=None)
    app = FastAPI()
    app.include_router(_gr.router)
    evidence = (
        {"run_id": "nautilus_fresh_1", "status": "done", "context": {**_state(),
         "generator_run_id": "gen_1", "strategy_id": 42}, "result_class": metrics.get('result_class'),
         "metrics": metrics, "equity_curve": EQUITY, "trades": []} if evidence_available else None
    )
    base = "backend_nautilus.api.backtest_routes."
    with patch(base + "get_run_validation_state", return_value=_state()), \
            patch(base + "yaml_identity_fingerprint", return_value="fp"), \
            patch(base + "get_run_replay_evidence", return_value=evidence), \
            TestClient(app) as client:
        response = client.post(
            "/api/generator/strategies/42/promote", json={"nautilus_run_id": "nautilus_fresh_1"}
        )
    return response, storage


def test_promote_approves_when_the_replay_meets_every_operator_filter():
    response, storage = _call_promote({**WINDOW, **AUTO_FILTERS}, GOOD_METRICS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "recorded" and body["promoted_to"] == "nautilus_fresh_1"
    approval = body["replay_approval"]
    assert approval["verdict"] == "APPROVED"
    assert approval["source"] == "fresh_replay"
    assert approval['defaulted_economics'] == ['fees_pct', 'maker_fees_pct', 'slippage_pct']
    assert approval["nautilus_run_id"] == "nautilus_fresh_1"
    assert (approval["date_from"], approval["date_to"]) == ("2026-03-01", "2026-03-31")
    assert all(check["passed"] for check in approval["checks"])
    args, kwargs = storage.record_strategy_promotion.call_args
    assert args[:2] == (42, "nautilus_fresh_1")
    assert kwargs["replay_approval"] == approval


def test_promote_records_persisted_nondefault_economics():
    state = {**_state(), 'fees_pct': 0.1, 'maker_fees_pct': 0.04, 'slippage_pct': 0.03}
    config = {**WINDOW, **AUTO_FILTERS, 'taker_fee': 0.001, 'maker_fee': 0.0004, 'slippage_pct': 0.03}
    with patch(__name__ + '._state', return_value=state):
        response, storage = _call_promote(config, GOOD_METRICS)
    assert response.status_code == 200
    approval = response.json()['replay_approval']
    assert approval['economics']['fees_pct'] == 0.1
    assert approval['economics']['maker_fees_pct'] == 0.04
    assert approval['economics']['slippage_pct'] == 0.03
    assert approval['defaulted_economics'] == []
    assert storage.record_strategy_promotion.called


def test_promote_rejects_replay_without_economics():
    with patch(__name__ + '._state', return_value={k: v for k, v in _state().items() if k != 'maker_fees_pct'}):
        response, storage = _call_promote({**WINDOW, **AUTO_FILTERS}, GOOD_METRICS)
    assert response.status_code == 422
    assert response.json()['detail']['error'] == 'PROMOTION_ECONOMICS_MISMATCH'
    assert not storage.record_strategy_promotion.called


@pytest.mark.parametrize('field', ['capital', 'leverage', 'fees_pct', 'maker_fees_pct', 'slippage_pct'])
def test_promote_rejects_economics_mismatch(field):
    state = {**_state(), field: 0}
    with patch(__name__ + '._state', return_value=state):
        response, storage = _call_promote({**WINDOW, **AUTO_FILTERS}, GOOD_METRICS)
    assert response.status_code == 422
    assert response.json()['detail']['error'] == 'PROMOTION_ECONOMICS_MISMATCH'
    assert field in response.json()['detail']['reason']
    assert not storage.record_strategy_promotion.called


def test_promote_rejects_and_names_the_failing_filter():
    metrics = {**GOOD_METRICS, "max_drawdown_pct": 22.5}
    response, storage = _call_promote({**WINDOW, **AUTO_FILTERS}, metrics)
    assert response.status_code == 200, response.text
    approval = response.json()["replay_approval"]
    assert approval["verdict"] == "REJECTED"
    failed = [check for check in approval["checks"] if not check["passed"]]
    assert failed == [{
        "filter": "max_drawdown_pct", "observed": 22.5, "required": 15.0,
        "comparison": "<=", "passed": False,
    }]
    assert storage.record_strategy_promotion.call_args.kwargs["replay_approval"] == approval


def test_promote_uses_llm_fitness_targets_of_the_owning_run():
    run_config = {**WINDOW, "fitness_targets": {"min_pf": 2.0, "max_dd": 25.0, "min_trades": 10}}
    response, _ = _call_promote(run_config, GOOD_METRICS)
    approval = response.json()["replay_approval"]
    assert approval["verdict"] == "REJECTED"
    failed = [check["filter"] for check in approval["checks"] if not check["passed"]]
    assert "min_profit_factor" in failed


@pytest.mark.parametrize("run_config", [dict(WINDOW), {**WINDOW, "fitness_targets": "broken"}])  # no usable filters
def test_promote_fails_closed_without_operator_filters(run_config):
    response, storage = _call_promote(run_config, GOOD_METRICS)
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "REPLAY_APPROVAL_UNAVAILABLE"
    assert not storage.record_strategy_promotion.called


def test_promote_fails_closed_without_replay_evidence():
    response, storage = _call_promote({**WINDOW, **AUTO_FILTERS}, GOOD_METRICS, evidence_available=False)
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "REPLAY_APPROVAL_UNAVAILABLE"
    assert not storage.record_strategy_promotion.called


def test_promote_fails_closed_on_a_missing_metric():
    metrics = {key: value for key, value in GOOD_METRICS.items() if key != "max_drawdown_pct"}
    response, storage = _call_promote({**WINDOW, **AUTO_FILTERS}, metrics)
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "REPLAY_APPROVAL_UNAVAILABLE"
    assert not storage.record_strategy_promotion.called


# ── operator filter resolution (S18) ─────────────────────────────────────────

def test_auto_mapping_matches_the_cribado_worker_mapping():
    import importlib
    import sys

    name = "backend_nautilus.generator.nautilus_batch_worker"
    loaded = name in sys.modules
    worker = importlib.import_module(name)
    try:
        config = {**AUTO_FILTERS, "min_payout_ratio": 1.2}
        assert operator_filters_from_run_config(config) == worker._build_fitness_filters(config)
    finally:
        if not loaded:
            sys.modules.pop(name, None)


def test_llm_mapping_matches_the_iterator_mapping():
    from types import SimpleNamespace

    from backend.generator.llm_designer.iterator import _make_fitness_filters

    targets = {"min_pf": 1.3, "max_dd": 20.0, "min_trades": 12, "min_win_rate": 35.0,
               "max_consec_loss": 9, "min_avg_pnl": 0.1, "max_stagnation": 60.0, "min_payout": 1.1}
    assert operator_filters_from_run_config({"fitness_targets": targets}) == _make_fitness_filters(
        SimpleNamespace(fitness_targets=targets)
    )


def test_no_operator_filters_resolves_to_none():
    assert operator_filters_from_run_config({"date_from": "2026-03-01"}) is None
    assert operator_filters_from_run_config({"fitness_targets": "broken"}) is None


@pytest.mark.parametrize("targets", [{}, {"target_passed": 3}])
def test_llm_run_with_default_targets_resolves_like_the_iterator(targets):
    # A default LLM run stores only target_passed; screening used the iterator
    # defaults, so the Replay must be judged with those same defaults.
    from types import SimpleNamespace

    from backend.generator.llm_designer.iterator import _make_fitness_filters

    assert operator_filters_from_run_config({"fitness_targets": targets}) == (
        _make_fitness_filters(SimpleNamespace(fitness_targets=targets))
    )


def test_promote_fails_closed_on_a_non_finite_threshold():
    response, storage = _call_promote(
        {**WINDOW, **AUTO_FILTERS, "min_profit_factor": float("nan")},
        {**GOOD_METRICS, "profit_factor": 0.1},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "REPLAY_APPROVAL_UNAVAILABLE"
    assert not storage.record_strategy_promotion.called


# ── save block (S19) ─────────────────────────────────────────────────────────

def _call_save(fitness):
    storage = MagicMock()
    storage.get_strategy_by_id = AsyncMock(return_value={
        "id": 42, "run_id": "gen_1", "yaml_content": YAML, "result_class": "SCREENING",
        "fitness_json": json.dumps(fitness),
    })
    storage.save_strategy_to_production = AsyncMock(return_value="backend/signals/strategies/probe.yaml")
    _gr.set_generator_components(MagicMock(), storage, ws_manager=None)
    app = FastAPI()
    app.include_router(_gr.router)
    with TestClient(app) as client:
        return client.post("/api/generator/strategies/42/save"), storage


def test_save_blocks_a_rejected_replay_approval():
    rejected = {
        "promoted_to_nautilus_run_id": "nautilus_fresh_1",
        "replay_approval": {"verdict": "REJECTED", "checks": [
            {"filter": "has_trades", "passed": True},
            {"filter": "max_drawdown_pct", "observed": 22.5, "required": 15.0,
             "comparison": "<=", "passed": False},
        ]},
    }
    response, storage = _call_save(rejected)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["error"] == "REPLAY_APPROVAL_REJECTED"
    assert detail["failed_filters"] == ["max_drawdown_pct"]
    assert not storage.save_strategy_to_production.called


def test_save_gate_is_unchanged_for_rows_without_a_replay_approval():
    # Regression: no lineage and no approval key -> the pre-existing gate answers.
    response, _ = _call_save({})
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "SCREENING_PRODUCTION_GATE"


def test_save_does_not_block_an_approved_replay():
    approved = {
        "promoted_to_nautilus_run_id": "nautilus_fresh_1",
        "replay_approval": {"verdict": "APPROVED", "checks": []},
    }
    response, _ = _call_save(approved)
    detail = response.json().get("detail") if response.status_code != 200 else {}
    error = detail.get("error") if isinstance(detail, dict) else None
    assert error not in ("REPLAY_APPROVAL_REJECTED", "SCREENING_PRODUCTION_GATE")


@pytest.mark.parametrize("checks", [1, None, "x", [1, "y", None]])
def test_save_blocks_a_rejected_approval_with_malformed_checks(checks):
    response, storage = _call_save({
        "promoted_to_nautilus_run_id": "nautilus_fresh_1",
        "replay_approval": {"verdict": "REJECTED", "checks": checks},
    })
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "REPLAY_APPROVAL_REJECTED"
    assert not storage.save_strategy_to_production.called


def test_promote_fails_closed_on_an_empty_equity_curve():
    # Trades without any equity observation is incomplete evidence, not a pass.
    storage = MagicMock()
    storage.get_strategy_by_id = AsyncMock(
        return_value={"id": 42, "run_id": "gen_1", "yaml_content": YAML, "fitness_json": "{}"}
    )
    storage.get_run_config_dict = AsyncMock(
        return_value={**WINDOW, **AUTO_FILTERS, "max_stagnation_pct": 100.0}
    )
    storage.record_strategy_promotion = AsyncMock(return_value=None)
    _gr.set_generator_components(MagicMock(), storage, ws_manager=None)
    app = FastAPI()
    app.include_router(_gr.router)
    base = "backend_nautilus.api.backtest_routes."
    evidence = {"run_id": "nautilus_fresh_1", "status": "done", "context": {**_state(),
                "generator_run_id": "gen_1", "strategy_id": 42}, "result_class": "VALIDATED",
                "metrics": GOOD_METRICS, "equity_curve": [], "trades": []}
    with patch(base + "get_run_validation_state", return_value=_state()), \
            patch(base + "yaml_identity_fingerprint", return_value="fp"), \
            patch(base + "get_run_replay_evidence", return_value=evidence), \
            TestClient(app) as client:
        response = client.post(
            "/api/generator/strategies/42/promote", json={"nautilus_run_id": "nautilus_fresh_1"}
        )
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "REPLAY_APPROVAL_UNAVAILABLE"
    assert not storage.record_strategy_promotion.called


# ── preflight: know BEFORE the hours-long Replay whether approval is possible ─

def _call_preflight(run_config, strategy=True, yaml_content=None):
    storage = MagicMock()
    storage.get_strategy_by_id = AsyncMock(
        return_value={"id": 42, "run_id": "gen_1", "yaml_content": yaml_content or YAML} if strategy else None
    )
    storage.get_run_config_dict = AsyncMock(return_value=run_config)
    _gr.set_generator_components(MagicMock(), storage, ws_manager=None)
    app = FastAPI()
    app.include_router(_gr.router)
    with TestClient(app) as client:
        return client.get("/api/generator/strategies/42/replay-approval-preflight")


UNMAPPED_YAML = """
name: unmapped_probe
version: "1.0"
direction: LONG
enabled: true
primary_timeframe: 5m
required_conditions:
  - module: depth
    indicator: lthttf_active
    operator: "=="
    value: true
    description: long-term high timeframe depth signal
  - module: general
    indicator: volume_5m_percentile
    operator: ">="
    value: 25
    description: volume floor
stop_loss: {type: fixed_pct, value: 0.5}
take_profit: {type: rr_ratio, value: 1.5}
"""


def test_preflight_refuses_a_strategy_the_replay_cannot_validate():
    response = _call_preflight({**WINDOW, **AUTO_FILTERS}, yaml_content=UNMAPPED_YAML)
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is False
    assert body["reason"] == "replay_cannot_validate"
    assert body["unsupported_indicators"] == ["lthttf_active"]


def test_preflight_does_not_block_when_the_strategy_cannot_be_planned():
    response = _call_preflight({**WINDOW, **AUTO_FILTERS}, yaml_content="not: [a, strategy")
    assert response.json()["ready"] is True


def test_preflight_reports_ready_with_the_filters_that_will_apply():
    response = _call_preflight({**WINDOW, **AUTO_FILTERS})
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["date_from"] == "2026-03-01" and body["date_to"] == "2026-03-31"
    assert body["filters"]["max_drawdown_pct"] == 15.0
    assert body["filters"]["min_trades"] == 10


@pytest.mark.parametrize("run_config,reason", [
    (dict(WINDOW), "no_operator_filters"),
    ({**AUTO_FILTERS}, "no_date_window"),
    ({**WINDOW, **AUTO_FILTERS, "min_profit_factor": float("nan")}, "invalid_operator_filters"),
])
def test_preflight_says_why_approval_cannot_work(run_config, reason):
    response = _call_preflight(run_config)
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is False
    assert body["reason"] == reason


def test_preflight_unknown_strategy_is_404():
    assert _call_preflight({**WINDOW, **AUTO_FILTERS}, strategy=False).status_code == 404
