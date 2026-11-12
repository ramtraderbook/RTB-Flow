"""Activity gate wiring in the Cribado batch worker (AUTO + LLM share it)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import importlib
import sys

import pytest

from backend.generator.llm_designer.iterator import _summarize_metrics_for_feedback

WORKER = "backend_nautilus.generator.nautilus_batch_worker"


@pytest.fixture(autouse=True)
def worker():
    # The dispatch tests assert the worker module is never imported into the
    # main process (venv isolation), so do not leave it behind in sys.modules.
    already_loaded = WORKER in sys.modules
    module = importlib.import_module(WORKER)
    yield module
    if not already_loaded:
        sys.modules.pop(WORKER, None)

BASE = datetime(2026, 3, 1, tzinfo=timezone.utc)


def _config(days=10, **gates):
    end = (BASE + timedelta(days=days - 1)).date().isoformat()
    config = {"date_from": "2026-03-01", "date_to": end}
    if gates:
        config["screening_gates"] = gates
    return config


def _metrics(day_offsets, **extra):
    observations = [
        {"side": "LONG", "timestamp_ms": int((BASE + timedelta(days=d, hours=1)).timestamp() * 1000)}
        for d in day_offsets
    ]
    metrics = {
        "eval_clean": True,
        "result_class": "SCREENING",
        "cache_stats": {"requested_dates": ["2026-03-01"], "validated_dates": ["2026-03-01"]},
        "entry_signal_count": len(observations),
        "entry_signal_observations": {"count": len(observations), "observations": observations},
    }
    metrics.update(extra)
    return metrics


def _build_activity_gate(config, metrics):
    return sys.modules[WORKER]._build_activity_gate(config, metrics)


def _judge(config, metrics):
    result = SimpleNamespace(passes_filters=True, fitness_score=7.0, filter_failures=[])
    sys.modules[WORKER]._apply_screening_authority(
        result, metrics, _build_activity_gate(config, metrics)
    )
    return result


def test_run_without_gates_keeps_previous_behavior():
    # MANUAL (and any config persisted before this change) does not opt in.
    config, metrics = _config(), _metrics([0])
    assert _build_activity_gate(config, metrics) is None
    result = _judge(config, metrics)
    assert result.passes_filters is True
    assert result.filter_failures == []
    assert "activity_gate" not in result.screening_evidence


def test_disabled_gates_keep_previous_behavior():
    assert _build_activity_gate(_config(enabled=False), _metrics([0])) is None


def test_single_signal_strategy_is_rejected():
    result = _judge(_config(enabled=True), _metrics([0]))
    assert result.passes_filters is False
    assert result.fitness_score == 0.0
    assert result.screening_evidence["eligible"] is False
    assert result.filter_failures == [
        "screening_activity_min_trades(observed=1,required=5,window_days=10)"
    ]


def test_spread_signals_make_a_candidate():
    result = _judge(_config(enabled=True), _metrics([0, 1, 4, 4, 8]))
    assert result.passes_filters is True
    assert result.filter_failures == []
    gate = result.screening_evidence["activity_gate"]
    assert (gate["verdict"], gate["window_days"], gate["coverage_unavailable"]) == ("candidate", 10, False)


def test_signals_bunched_in_one_day_are_rejected():
    result = _judge(_config(enabled=True), _metrics([3, 3, 3, 3, 3]))
    assert result.passes_filters is False
    assert result.filter_failures == [
        "screening_activity_active_buckets(observed=1,required=3,window_days=10)"
    ]


def test_operator_minimum_is_authoritative_and_zero_means_auto():
    offsets = [i * 30 for i in range(10)]
    assert _judge(_config(300, enabled=True, min_trades=10), _metrics(offsets)).passes_filters is True
    auto = _judge(_config(300, enabled=True, min_trades=0), _metrics(offsets))
    assert auto.filter_failures == [
        "screening_activity_min_trades(observed=10,required=45,window_days=300)"
    ]


def test_financial_metrics_cannot_change_the_gate():
    good = _metrics([0, 1, 4, 4, 8], profit_factor=9.0, max_drawdown_pct=-1.0, win_rate=90.0)
    bad = _metrics([0, 1, 4, 4, 8], profit_factor=0.01, max_drawdown_pct=-99.0, win_rate=1.0)
    config = _config(enabled=True)
    assert _build_activity_gate(config, good) == _build_activity_gate(config, bad)
    assert _judge(config, bad).passes_filters is True


def test_unevaluable_gate_fails_closed():
    config = _config(enabled=True)
    config["date_from"] = "not-a-date"
    result = _judge(config, _metrics([0, 1, 4, 4, 8]))
    assert result.passes_filters is False
    assert result.filter_failures == [
        "screening_activity_gate_unavailable(observed=None,required=None,window_days=None)"
    ]


def test_ineligible_evidence_is_not_rescued_by_the_gate():
    result = _judge(_config(enabled=True), _metrics([0, 1, 4, 4, 8], eval_clean=False))
    assert result.passes_filters is False


def test_llm_feedback_carries_the_gate_and_no_financial_metric():
    result = _judge(_config(enabled=True), _metrics([0]))
    summary = _summarize_metrics_for_feedback(
        {"screening_evidence": result.screening_evidence, "profit_factor": 99.0, "win_rate": 88.0}
    )
    assert summary["activity_gate"]["rule"] == "min_trades"
    assert (summary["activity_gate"]["observed"], summary["activity_gate"]["required"]) == (1, 5)
    assert "profit_factor" not in summary and "win_rate" not in summary


def test_fractional_integer_threshold_fails_closed_instead_of_truncating():
    # 5.9 must never be silently read as 5 (five signals would then survive).
    for gates in ({"min_trades_floor": 5.9}, {"min_trades": 5.9}, {"min_trades_floor": True}):
        result = _judge(_config(enabled=True, **gates), _metrics([0, 1, 4, 4, 8]))
        assert result.passes_filters is False
        assert result.screening_evidence["activity_gate"]["rule"] == "gate_unavailable"


def test_integral_float_threshold_from_json_is_accepted():
    result = _judge(_config(enabled=True, min_trades_floor=5.0), _metrics([0, 1, 4, 4, 8]))
    assert result.passes_filters is True


# ── Financial pre-filter (opt-in, approximate, never an approval) ────────────

SPREAD = [0, 1, 4, 4, 8]


def _judge_financial(config, metrics, *, evaluator_passed, evaluator_failures):
    worker = sys.modules[WORKER]
    result = SimpleNamespace(
        passes_filters=evaluator_passed, fitness_score=7.0,
        filter_failures=list(evaluator_failures),
    )
    prefilter = worker._build_financial_prefilter(config, result)
    worker._apply_screening_authority(
        result, metrics, _build_activity_gate(config, metrics), prefilter
    )
    return result


def test_prefilter_rejects_what_the_operator_filters_reject():
    result = _judge_financial(
        _config(enabled=True, financial_prefilter=True), _metrics(SPREAD),
        evaluator_passed=False, evaluator_failures=["DD -30.0% > -15.0%"],
    )
    assert result.passes_filters is False
    assert result.screening_evidence["eligible"] is False
    assert result.screening_evidence["financial_prefilter"] == {
        "verdict": "rejected", "approximate": True, "failures": ["DD -30.0% > -15.0%"],
    }
    assert result.filter_failures == [
        "DD -30.0% > -15.0%", "screening_financial_prefilter(approximate)",
    ]


def test_prefilter_keeps_what_the_operator_filters_accept():
    result = _judge_financial(
        _config(enabled=True, financial_prefilter=True), _metrics(SPREAD),
        evaluator_passed=True, evaluator_failures=[],
    )
    assert result.passes_filters is True
    assert result.screening_evidence["financial_prefilter"] == {
        "verdict": "candidate", "approximate": True, "failures": [],
    }
    assert result.filter_failures == []


def test_without_prefilter_financial_failures_stay_diagnostic():
    for gates in ({"enabled": True}, {"enabled": True, "financial_prefilter": False}):
        result = _judge_financial(
            _config(**gates), _metrics(SPREAD),
            evaluator_passed=False, evaluator_failures=["PF 0.50 < 1.0"],
        )
        assert result.passes_filters is True
        assert result.filter_failures == ["PF 0.50 < 1.0"]
        assert "financial_prefilter" not in result.screening_evidence


def test_prefilter_needs_the_gates_to_be_enabled():
    config = _config(enabled=False, financial_prefilter=True)
    result = SimpleNamespace(passes_filters=False, fitness_score=0.0, filter_failures=["x"])
    assert sys.modules[WORKER]._build_financial_prefilter(config, result) is None


def test_prefilter_cannot_rescue_an_activity_rejection():
    result = _judge_financial(
        _config(enabled=True, financial_prefilter=True), _metrics([0]),
        evaluator_passed=True, evaluator_failures=[],
    )
    assert result.passes_filters is False
    assert result.filter_failures == [
        "screening_activity_min_trades(observed=1,required=5,window_days=10)"
    ]


@pytest.mark.asyncio
async def test_llm_operator_payout_reaches_the_worker_filters(worker):
    # Every filter the operator sets in the web must reach the pre-filter.
    import json

    from backend.generator.llm_designer.iterator import StrategyIterator
    from backend.generator.models import LLMRunConfig

    iterator = object.__new__(StrategyIterator)
    iterator._run = LLMRunConfig(
        run_id="probe", date_from="2026-01-01", date_to="2026-01-10",
        fitness_targets={"min_payout": 1.5},
    )
    captured = {}

    async def stage(**kwargs):
        captured.update(json.loads(kwargs["config_json"]))
        raise RuntimeError("stop before subprocess")

    iterator._storage = SimpleNamespace(save_manual_run_config=stage)
    await iterator._eval_via_nautilus_subprocess({}, "probe", 1, "unused")
    assert worker._build_fitness_filters(captured).min_payout_ratio == 1.5


def test_worker_filters_default_to_no_payout_filter(worker):
    assert worker._build_fitness_filters({}).min_payout_ratio == 0.0


@pytest.mark.parametrize("field", ["profit_factor", "max_drawdown_pct", "win_rate", "avg_trade_pnl"])
def test_prefilter_rejects_non_finite_financial_metrics(worker, field):
    # Comparisons against NaN are all False, so the evaluator reports "no failure".
    values = {"profit_factor": 1.5, "max_drawdown_pct": -5.0, "win_rate": 55.0, "avg_trade_pnl": 1.0}
    values[field] = float("nan")
    result = SimpleNamespace(passes_filters=True, fitness_score=1.0, filter_failures=[], **values)
    prefilter = worker._build_financial_prefilter(_config(enabled=True, financial_prefilter=True), result)
    assert prefilter["verdict"] == "rejected"
    assert prefilter["failures"] == [f"non_finite_metric:{field}"]


def test_prefilter_accepts_an_infinite_profit_factor(worker):
    result = SimpleNamespace(passes_filters=True, fitness_score=1.0, filter_failures=[],
                             profit_factor=float("inf"), max_drawdown_pct=-5.0, win_rate=100.0,
                             avg_trade_pnl=2.0)
    prefilter = worker._build_financial_prefilter(_config(enabled=True, financial_prefilter=True), result)
    assert prefilter["verdict"] == "candidate"


def test_average_pnl_switch_reaches_screening_filters(worker):
    assert worker._build_fitness_filters({}).min_avg_trade_pnl_enabled is True
    assert worker._build_fitness_filters({'min_avg_trade_pnl_enabled': False}).min_avg_trade_pnl_enabled is False
