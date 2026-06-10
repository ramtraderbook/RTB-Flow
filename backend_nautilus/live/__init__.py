"""backend_nautilus.live — Live trading infrastructure for Nautilus TradingNode."""

from backend_nautilus.live.execution_gate import ExecutionGate, assert_testnet_safe

__all__ = ["ExecutionGate", "assert_testnet_safe"]
