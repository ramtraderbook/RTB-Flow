from __future__ import annotations

import json

from backend.generator.strategy_intent import StrategyRequest


def request_payload(**overrides):
    payload = {
        "schema_version": "1.0",
        "original_instruction": "  Trade Δ continuation\nonly  ",
        "strategy_brief": "Scalp order-flow continuation.",
        "assumptions": ["BTCUSDT perpetual"],
        "ambiguities": [],
        "direction": "LONG",
        "allowed_modules": ["general", "orderflow"],
        "trigger_timeframes": ["5m", "15m"],
        "context_timeframes": ["1h", "4h"],
        "date_window": {"date_from": "2026-01-01", "date_to": "2026-01-10"},
        "economics": {
            "initial_capital": 1000.0,
            "leverage": 2,
            "slippage_pct": 0.01,
            "taker_fee": 0.00055,
            "maker_fee": 0.0002,
        },
        "execution_constraints": {
            "backtest_mode": "precise",
            "max_iterations": 3,
            "use_nautilus": True,
        },
        "mode": "automatic",
        "idempotency_key": "request-001",
    }
    payload.update(overrides)
    return payload


def make_request(**overrides) -> StrategyRequest:
    return StrategyRequest.model_validate_json(json.dumps(request_payload(**overrides)))
