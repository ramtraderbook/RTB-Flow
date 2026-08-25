from datetime import date

import pytest
from pydantic import ValidationError

from backend.generator.strategy_intent import (
    DateWindow, Direction, ExecutionConstraints, IndicatorModule,
    StrategyEconomics, StrategyRequest, Timeframe,
)
from backend_nautilus.approval.bundle import AuthoredCandidate, CodexStrategyBundle


def _request() -> StrategyRequest:
    return StrategyRequest(
        original_instruction="Generate bounded BTC strategy", strategy_brief="BTC strategy",
        direction=Direction.BOTH, allowed_modules=(IndicatorModule.TECHNICAL,),
        trigger_timeframes=(Timeframe.H1,), context_timeframes=(Timeframe.H4,),
        date_window=DateWindow(date_from=date(2024, 1, 1), date_to=date(2024, 2, 1)),
        economics=StrategyEconomics(initial_capital=1000.0, leverage=1, slippage_pct=0.01, taker_fee=0.001, maker_fee=0.0005),
        execution_constraints=ExecutionConstraints(backtest_mode="fast", max_iterations=2),
        mode="staged", idempotency_key="bundle-idempotency",
    )


def _brief() -> dict[str, object]:
    return {"symbol": "BTCUSDT", "timeframe": "1h", "directions": "both", "reference_capital": 1000.0, "sizing": {}, "execution": {}, "is_from": "2024-01-01", "is_to": "2024-02-01", "oos_from": "2024-03-01", "oos_to": "2024-04-01", "parameters": {}, "logic": "bounded"}


def test_bundle_is_content_bound_and_has_stable_run_id() -> None:
    bundle = CodexStrategyBundle(strategy_request=_request(), campaign_brief=_brief(), candidates=(
        AuthoredCandidate(name="first", yaml="name: first", acceptance_examples=({},)),
        AuthoredCandidate(name="second", yaml="name: second", acceptance_examples=({},)),
    ))

    assert len(bundle.manifest_sha256) == 64
    assert bundle.run_id == f"codex_bundle-idempotency_{bundle.manifest_sha256[:12]}"


def test_bundle_rejects_duplicate_candidate_content() -> None:
    with pytest.raises(ValidationError, match="content-distinct"):
        CodexStrategyBundle(strategy_request=_request(), campaign_brief=_brief(), candidates=(
            AuthoredCandidate(name="first", yaml="name: same", acceptance_examples=({},)),
            AuthoredCandidate(name="second", yaml="name: same", acceptance_examples=({},)),
        ))
