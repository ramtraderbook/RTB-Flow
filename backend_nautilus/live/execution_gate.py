"""ExecutionGate — defense-in-depth safety guard for testnet execution (SDD-4 / WU 4.5).

Defaults (enabled=False, dry_run=True) submit ZERO orders.
Only instantiated in the --testnet-exec path; backtest/paper paths never see this.

Hard rules:
  - NEVER log API key values — log reason strings only.
  - allow_entry check order matches design ADR-1 exactly.
  - allow_exit returns True after kill-switch trip (flatten losing position).
  - assert_testnet_safe is a pure module-level function (importable by CI with no Nautilus).
"""
from __future__ import annotations

import logging
import sys
from dataclasses import dataclass, field
from typing import FrozenSet

_log = logging.getLogger("live.execution_gate")

_DEFAULT_ALLOWED_SYMBOLS: FrozenSet[str] = frozenset({"BTCUSDT-PERP.BINANCE"})


@dataclass
class ExecutionGate:
    """Business-rules guard placed before every order submission site.

    Fields:
        enabled:              Master on/off switch. False by default — no orders submitted.
        dry_run:              Log intent only; return False. True by default.
        max_position_usdt:    Maximum notional per order in USDT.
        max_daily_loss_usdt:  Session cumulative loss cap; breaching latches kill switch.
        allowed_symbols:      Frozenset of instrument IDs allowed for execution.
        max_leverage:         Maximum leverage allowed per order.
        session_start_equity: Equity at session start (for daily-loss calculation).
        _tripped:             Internal kill-switch latch (set to True on daily-loss breach).
    """

    enabled: bool = False
    dry_run: bool = True
    max_position_usdt: float = 500.0
    max_daily_loss_usdt: float = 50.0
    allowed_symbols: FrozenSet[str] = field(default_factory=lambda: _DEFAULT_ALLOWED_SYMBOLS)
    max_leverage: int = 5
    session_start_equity: float = 0.0
    _tripped: bool = field(default=False, repr=False)

    def allow_entry(
        self,
        *,
        symbol: str,
        notional_usdt: float,
        leverage: int,
        current_equity: float,
    ) -> bool:
        """Evaluate whether an entry order may be submitted.

        Check order per ADR-1:
          1. not enabled           → block "disabled"
          2. _tripped              → block "kill_switch_triggered"
          3. kill-switch check     → latch + block "kill_switch_triggered"
          4. symbol not in whitelist → block "symbol_not_allowed"
          5. leverage > max        → block "leverage_exceeded"
          6. notional > max        → block "over_position_cap"
          7. dry_run               → log intent + return False
          8. else                  → True (allow)
        """
        # 1. Not enabled
        if not self.enabled:
            _log.warning(
                "[gate] Entry blocked — reason=disabled symbol=%s notional=%.2f",
                symbol, notional_usdt,
            )
            return False

        # 2. Already tripped (from a previous call)
        if self._tripped:
            _log.warning(
                "[gate] Entry blocked — reason=kill_switch_triggered symbol=%s",
                symbol,
            )
            return False

        # 3. Kill-switch: daily loss check
        session_loss = self.session_start_equity - current_equity
        if session_loss >= self.max_daily_loss_usdt:
            self.enabled = False
            self._tripped = True
            _log.warning(
                "[gate] Kill switch TRIPPED — reason=kill_switch_triggered "
                "session_loss=%.2f max_daily_loss_usdt=%.2f symbol=%s",
                session_loss, self.max_daily_loss_usdt, symbol,
            )
            return False

        # 4. Symbol whitelist
        if symbol not in self.allowed_symbols:
            _log.warning(
                "[gate] Entry blocked — reason=symbol_not_allowed symbol=%s "
                "allowed=%s",
                symbol, sorted(self.allowed_symbols),
            )
            return False

        # 5. Leverage guard
        if leverage > self.max_leverage:
            _log.warning(
                "[gate] Entry blocked — reason=leverage_exceeded "
                "requested=%d max=%d symbol=%s",
                leverage, self.max_leverage, symbol,
            )
            return False

        # 6. Position cap
        if notional_usdt > self.max_position_usdt:
            _log.warning(
                "[gate] Entry blocked — reason=over_position_cap "
                "notional=%.2f max=%.2f symbol=%s",
                notional_usdt, self.max_position_usdt, symbol,
            )
            return False

        # 7. Dry run — log intent, still block actual submission
        if self.dry_run:
            _log.warning(
                "[gate] Entry DRY-RUN — reason=dry_run symbol=%s notional=%.2f "
                "leverage=%d current_equity=%.2f",
                symbol, notional_usdt, leverage, current_equity,
            )
            return False

        # 8. All checks passed — allow
        return True

    def allow_exit(self, *, symbol: str) -> bool:
        """Evaluate whether an exit order may be submitted.

        Returns True when enabled and not dry_run, EVEN after a kill-switch trip
        (allows flattening a losing position).  dry_run=True blocks exit too
        (logs intent, returns False).

        Note: enabled is checked directly here (not _tripped) — after trip,
        enabled was set to False, but we override for exit to allow flatten.

        Reachability note: in dry_run mode allow_entry always returns False,
        so _submit_native_entry clears _current_position before returning.
        That means _check_exit_at_price finds pos=None and never calls
        _submit_native_exit.  A blocked exit therefore cannot strand a real
        open position in dry_run.  In live mode (dry_run=False) allow_exit
        returns True after a kill-switch trip, so a real position can always
        be flattened.
        """
        # After kill-switch trip, enabled=False but we still allow exit.
        # We detect trip via _tripped flag.
        if self._tripped:
            if self.dry_run:
                _log.warning(
                    "[gate] Exit DRY-RUN (post-trip) — reason=dry_run symbol=%s",
                    symbol,
                )
                return False
            _log.info(
                "[gate] Exit ALLOWED after kill-switch trip — symbol=%s "
                "(flatten position)",
                symbol,
            )
            return True

        if not self.enabled:
            _log.warning(
                "[gate] Exit blocked — reason=disabled symbol=%s", symbol,
            )
            return False

        if self.dry_run:
            _log.warning(
                "[gate] Exit DRY-RUN — reason=dry_run symbol=%s", symbol,
            )
            return False

        return True


def assert_testnet_safe(environment: object) -> None:
    """Assert that environment is TESTNET before building a TradingNode.

    Calls sys.exit(2) + logs an error (no key values) if environment is mainnet.
    Pure function — importable and testable in CI without a full Nautilus install.

    Args:
        environment: A BinanceEnvironment enum value (or any object whose name/value
                     indicates TESTNET vs LIVE).
    """
    # None guard: if environment is None, a nautilus_trader import failure upstream
    # likely left the env unresolved.  Fail closed with a clear diagnostic.
    if environment is None:
        _log.error(
            "[gate] REAL-CAPITAL BLOCK: Binance environment is None — likely a "
            "nautilus_trader import failure; refusing to start for safety."
        )
        sys.exit(2)
        return  # unreachable in production; prevents fall-through when sys.exit is mocked in tests

    # Resolve the environment to a canonical string for comparison.
    # Works with real BinanceEnvironment and stub enums alike.
    env_str = ""
    if hasattr(environment, "value"):
        env_str = str(environment.value).upper()
    elif hasattr(environment, "name"):
        env_str = str(environment.name).upper()
    else:
        env_str = str(environment).upper()

    if "TESTNET" in env_str:
        _log.debug("[gate] assert_testnet_safe: environment is TESTNET — OK")
        return

    # Mainnet / LIVE / anything else → hard exit
    _log.error(
        "[gate] REAL-CAPITAL BLOCK: environment resolved to '%s' (expected TESTNET). "
        "Refusing to build TradingNode. Check --testnet-exec path and config. "
        "No API keys are logged.",
        env_str,
    )
    sys.exit(2)
