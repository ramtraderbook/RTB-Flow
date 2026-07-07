"""FIX 5 — producer test: the wipeout `liquidated` flag flows from the metrics dict
through FitnessEvaluator.evaluate into FitnessResult and its serialized fitness_json.

Guards the producer->fitness_json wiring the UI LIQUIDATED badge depends on. Runs the
real FitnessEvaluator.evaluate path (no DB / no HTTP).
"""

from __future__ import annotations

from backend.generator.fitness import FitnessEvaluator


def _metrics(**overrides) -> dict:
    base = {
        "total_pnl": -100.0,
        "profit_factor": 0.5,
        "max_drawdown_pct": 40.0,
        "total_trades": 30,
        "win_rate": 30.0,
        "avg_trade": -3.0,
        "sharpe_ratio": -0.5,
        "sortino_ratio": -0.4,
    }
    base.update(overrides)
    return base


def _equity_curve() -> list[dict]:
    return [
        {"timestamp": 0, "equity": 1000.0, "peak": 1000.0, "drawdown_pct": 0.0, "pnl_net": 0.0},
        {"timestamp": 1, "equity": 900.0, "peak": 1000.0, "drawdown_pct": -10.0, "pnl_net": -100.0},
    ]


def test_liquidated_true_reaches_result_and_dict():
    ev = FitnessEvaluator()
    result = ev.evaluate(
        strategy_name="wiped",
        metrics=_metrics(liquidated=True),
        equity_curve=_equity_curve(),
        trades=[],
    )
    assert result.liquidated is True
    assert result.to_dict()["liquidated"] is True


def test_liquidated_false_when_flag_false():
    ev = FitnessEvaluator()
    result = ev.evaluate(
        strategy_name="survived",
        metrics=_metrics(liquidated=False),
        equity_curve=_equity_curve(),
        trades=[],
    )
    assert result.liquidated is False
    assert result.to_dict()["liquidated"] is False


def test_liquidated_defaults_false_when_absent():
    ev = FitnessEvaluator()
    result = ev.evaluate(
        strategy_name="no_flag",
        metrics=_metrics(),  # no 'liquidated' key at all
        equity_curve=_equity_curve(),
        trades=[],
    )
    assert result.liquidated is False
    assert result.to_dict()["liquidated"] is False
