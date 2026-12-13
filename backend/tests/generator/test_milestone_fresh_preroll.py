"""Bounded Fresh dispatch includes a non-trading indicator warmup."""

from unittest.mock import AsyncMock

import pytest

from backend.generator import milestone_runtime


@pytest.mark.asyncio
async def test_bounded_fresh_dispatch_prerolls_without_changing_sealed_window(monkeypatch):
    launch = AsyncMock(return_value={"run_id": "naut_1", "fresh_artifact_dir": "artifacts"})
    monkeypatch.setattr(milestone_runtime, "run_backtest", launch)
    binding = {
        "date_from": "2026-09-22", "date_to": "2026-09-29",
        "window_semantics": "exclusive_end", "purpose": "BOUNDED_EXECUTABILITY_FIDELITY",
        "economics": {"capital_e8": 50_000_000_000, "leverage": 5,
                      "slippage_rate_ppb": 0, "taker_fee_rate_ppb": 0,
                      "maker_fee_rate_ppb": 0},
        "execution_mode": "nautilus_trade_fill", "planner_mode": "strict",
    }
    result = await milestone_runtime.launch_fresh(binding, "name: probe")
    body = launch.await_args.args[0]
    assert body.date_from == "2026-09-08"
    assert body.signal_start == "2026-09-22"
    assert body.date_to == "2026-09-28"
    assert body.expected_binding == binding
    assert result == {"nautilus_run_id": "naut_1", "artifact_dir": "artifacts"}
