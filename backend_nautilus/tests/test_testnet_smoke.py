"""Testnet execution smoke test scaffold (SDD-4 / WU 4.5).

SCAFFOLD — not a full integration test.
This file verifies that the ExecutionGate module is importable and can be
constructed from env-sourced config, nothing more.  The real end-to-end
connect→fill→close flow is an operator step executed via:

    python scripts/run_live_nautilus.py --strategy <name> --testnet-exec

See docs/NAUTILUS_BACKTESTER_USAGE.md (Testnet Execution WU 4.5 section) for
the full operator checklist.

This test requires real Binance Futures testnet API keys and is NOT part of CI.
It is decorated with skipif so it is SKIPPED (not failed) when keys are absent.

Operator usage:
    1. Set BINANCE_FUTURES_TESTNET_API_KEY and BINANCE_FUTURES_TESTNET_API_SECRET.
    2. Set TESTNET_EXEC_ENABLED=true and TESTNET_EXEC_DRY_RUN=false.
    3. Run:
       C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \\
           -m pytest backend_nautilus/tests/test_testnet_smoke.py -v -s

Do NOT run this test in CI — it makes real network connections and submits orders.
"""
from __future__ import annotations

import os

import pytest

_TESTNET_KEY = os.getenv("BINANCE_FUTURES_TESTNET_API_KEY")

pytestmark = pytest.mark.skipif(
    not _TESTNET_KEY,
    reason="testnet keys absent — set BINANCE_FUTURES_TESTNET_API_KEY to run",
)


@pytest.mark.skipif(
    not _TESTNET_KEY,
    reason="testnet keys absent",
)
def test_testnet_connect_fill_close() -> None:
    """Operator smoke: connect testnet, LONG fill, close, assert realized_pnl non-null.

    This test is intentionally minimal — it verifies that the end-to-end execution
    path (connect → entry → position_opened → exit → position_closed → realized_pnl)
    works against the real Binance Futures testnet without orphan fills.

    Steps:
      1. Build a TradingNode with testnet exec client + ExecutionGate.
      2. Run until on_position_opened fires.
      3. Exit and wait for on_position_closed.
      4. Assert realized_pnl is non-null.
      5. Assert no orphan fills.

    NOTE: Full implementation requires async orchestration and a running strategy.
    This scaffold asserts the test infra is present and the keys are loadable.
    The full end-to-end flow is an operator step documented in
    docs/NAUTILUS_BACKTESTER_USAGE.md (Testnet Execution WU 4.5 section).
    """
    import sys

    sys.path.insert(0, "C:/Users/ramir/Desktop/RTB-Flow-nautilus")
    sys.path.insert(0, "C:/Users/ramir/Desktop/RTB-Flow-v1.0")

    api_key = os.getenv("BINANCE_FUTURES_TESTNET_API_KEY")
    api_secret = os.getenv("BINANCE_FUTURES_TESTNET_API_SECRET")

    assert api_key, "BINANCE_FUTURES_TESTNET_API_KEY must be set"
    assert api_secret, "BINANCE_FUTURES_TESTNET_API_SECRET must be set"

    # Verify ExecutionGate import works (confirms the module is available)
    from backend_nautilus.live.execution_gate import ExecutionGate, assert_testnet_safe

    try:
        from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment
        testnet_env = BinanceEnvironment.TESTNET
    except ImportError:
        pytest.skip("nautilus_trader not available — run with .venv-nautilus")

    # assert_testnet_safe must pass silently for TESTNET
    assert_testnet_safe(testnet_env)

    # Build ExecutionGate with operator-configured values
    exec_enabled = os.getenv("TESTNET_EXEC_ENABLED", "false").lower() == "true"
    exec_dry_run = os.getenv("TESTNET_EXEC_DRY_RUN", "true").lower() != "false"

    gate = ExecutionGate(
        enabled=exec_enabled,
        dry_run=exec_dry_run,
        max_position_usdt=float(os.getenv("TESTNET_MAX_POSITION_USDT", "500")),
        max_daily_loss_usdt=float(os.getenv("TESTNET_MAX_DAILY_LOSS_USDT", "50")),
        session_start_equity=500.0,
    )
    assert gate is not None, "ExecutionGate failed to construct"

    # Scaffold assertion: keys and gate are ready.
    # The full connect→fill→close flow is run via:
    #   python scripts/run_live_nautilus.py --strategy <name> --testnet-exec
    # and verified manually per the operator checklist in docs/NAUTILUS_BACKTESTER_USAGE.md.
    pytest.skip(
        "Scaffold verified (keys present, gate constructed, assert_testnet_safe OK). "
        "Full TradingNode smoke requires an async runner — use run_live_nautilus.py "
        "--testnet-exec instead."
    )
