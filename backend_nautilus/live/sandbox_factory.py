"""SandboxLiveExecClientFactory — TradingNode factory for SandboxExecutionClient.

WHY THE EXACT NAME MATTERS
---------------------------
TradingNodeBuilder.build_exec_clients() has a hardcoded portfolio injection hook:

    if factory.__name__ == 'SandboxLiveExecClientFactory':
        factory_kws['portfolio'] = self._portfolio

Without the exact class name 'SandboxLiveExecClientFactory', the portfolio argument
is not forwarded to the factory.create() call, and SandboxExecutionClient cannot
initialise its inner SimulatedExchange or emit account-state events correctly.

The library (nautilus_trader 1.227) does NOT ship SandboxLiveExecClientFactory, so
we create our own with the required name here.

Spike-validated: backend_nautilus/tests/spike_sandbox_exec.py — Phase 0 GO
Design reference: sdd/nautilus-paper-live-same-path/design — ADR-001, G1/G2
"""
from __future__ import annotations

from nautilus_trader.adapters.sandbox.execution import SandboxExecutionClient
from nautilus_trader.live.factories import LiveExecClientFactory
from nautilus_trader.model.data import TradeTick


class SandboxLiveExecutionClient(SandboxExecutionClient):
    """Sandbox client whose L1 book can be fed by the real quote stream only.

    Nautilus 1.231's ``SimulatedExchange.process_trade_tick`` updates the L1
    book and its stale-guard clock even when ``trade_execution=False``. In
    live paper the quote and trade streams carry independent exchange
    timestamps; a trade that is a few milliseconds newer therefore makes the
    venue drop subsequent real quotes as stale, leaving paper fills on an old
    book. With ``trade_execution=False`` (intrabar paper: real quote book,
    trades still drive the strategy) this client does not forward TradeTicks to
    the simulated venue at all; QuoteTicks keep feeding the book and matching.
    Bar-close paper keeps ``trade_execution=True`` and forwards both streams as
    before.
    """

    def on_data(self, data):
        if isinstance(data, TradeTick) and not self.exchange.trade_execution:
            return
        super().on_data(data)


class SandboxLiveExecClientFactory(LiveExecClientFactory):
    """Factory that wires SandboxExecutionClient into a live TradingNode.

    The class __name__ == 'SandboxLiveExecClientFactory' is required by
    TradingNodeBuilder to inject the portfolio. Do NOT rename this class
    without also patching TradingNodeBuilder upstream.

    Invariant (ADR-005): _disconnect() on SandboxExecutionClient MUST NOT
    close open positions. This factory does not add any disconnect logic;
    position lifecycle is governed solely by strategy-level exit conditions.
    """

    @staticmethod
    def create(
        loop,
        name: str,
        config,
        msgbus,
        cache,
        clock,
        portfolio=None,
    ) -> SandboxExecutionClient:
        """Create a SandboxExecutionClient for paper trading via the Sandbox exchange.

        The portfolio kwarg is injected by TradingNodeBuilder only because this
        factory's __name__ matches the hardcoded string check. Without portfolio,
        SandboxExecutionClient cannot register account state or route fills.
        """
        return SandboxLiveExecutionClient(
            loop=loop,
            portfolio=portfolio,
            msgbus=msgbus,
            cache=cache,
            clock=clock,
            config=config,
        )
