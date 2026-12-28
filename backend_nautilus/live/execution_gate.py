"""ExecutionGate — defense-in-depth safety guard for testnet/mainnet execution
(SDD-4 / WU 4.5, extended by paso8-real-execution-cockpit WU1).

Defaults (enabled=False, dry_run=True) submit ZERO orders.
Testnet: only instantiated in the --testnet-exec path.
Mainnet: only instantiated in the --real/--mainnet-exec path, gated by
`assert_mainnet_safe` (5-gate fail-closed chain) BEFORE any TradingNode build.

Hard rules:
  - NEVER log API key values — log reason strings only.
  - allow_entry check order matches design ADR-1 exactly.
  - allow_exit returns True after kill-switch trip (flatten losing position).
  - assert_testnet_safe / assert_mainnet_safe are pure module-level functions
    (importable by CI with no Nautilus).
  - assert_mainnet_safe NEVER reads TESTNET_* vars, and vice versa (strict
    env-var separation, enforced at the runner call site — see
    scripts/run_live_nautilus.py mainnet branch).
"""
from __future__ import annotations

import hmac
import json
import logging
import math
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
from typing import Any, FrozenSet, Optional

_log = logging.getLogger("live.execution_gate")

_DEFAULT_ALLOWED_SYMBOLS: FrozenSet[str] = frozenset({"BTCUSDT-PERP.BINANCE"})
# Venue account resolution (1e-8 USDT). A loss resolves UP and the cap DOWN
# to this grid, always towards tripping (S20/S24).
_DAILY_LOSS_RESOLUTION = Decimal("0.00000001")


def daily_loss_reached(
    session_start_equity: float,
    current_equity: float,
    max_daily_loss_usdt: float,
) -> bool:
    """Single daily-loss threshold rule used by every reader of the limit."""
    start = Decimal(str(session_start_equity))
    current = Decimal(str(current_equity))
    limit = Decimal(str(max_daily_loss_usdt))
    loss = (start - current).quantize(
        _DAILY_LOSS_RESOLUTION, rounding=ROUND_CEILING,
    )
    cap = limit.quantize(_DAILY_LOSS_RESOLUTION, rounding=ROUND_FLOOR)
    return loss >= cap


def resolve_kill_switch_baseline(
    fallback_baseline: float,
    venue_equity: Optional[float],
) -> float:
    """Fail-safe daily-loss kill-switch baseline resolution (G6-b).

    Returns `venue_equity` when it is a genuinely finite number; otherwise
    returns `fallback_baseline` UNCHANGED. This is the single pure seam used
    both to seed the baseline (operator-capital as fallback) and to
    re-anchor it later against a real venue equity reading (the existing
    baseline as fallback) — in both roles, an unavailable, non-finite, or
    unreadable venue reading NEVER weakens the kill-switch by producing an
    unpredictable baseline; it simply preserves whatever baseline was
    already in effect.

    Handles `venue_equity` being `None`, NaN, +/-inf, or a non-numeric type
    (defensive — a caller could pass an unexpected type from an external
    read) identically: fall back. Never raises.
    """
    if venue_equity is None:
        return fallback_baseline
    try:
        candidate = float(venue_equity)
    except (TypeError, ValueError):
        return fallback_baseline
    if not math.isfinite(candidate):
        return fallback_baseline
    return candidate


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

    G17 (documentation-only, do NOT collapse this to a single flag): `enabled`
    and `_tripped` are BOTH intentionally maintained, even though a trip
    always sets `enabled=False` alongside `_tripped=True`. This is
    defense-in-depth, not redundancy:
      - `allow_entry` blocks on EITHER flag (step 1 checks `enabled`, step 2
        checks `_tripped`) — so a gate that starts disabled (`enabled=False`,
        `_tripped=False`, e.g. before manual arming) is blocked for the SAME
        reason path as a post-trip gate, without needing a trip to have
        occurred.
      - `allow_exit` needs to tell the two apart: after a trip, `enabled` is
        deliberately forced False (to hard-block new entries), but exits must
        still be allowed so a losing position can be flattened — so
        `allow_exit` checks `_tripped` FIRST and treats it as an override that
        re-allows exit despite `enabled=False`, while `enabled=False` with
        `_tripped` still False (a plain disabled/not-yet-armed gate) blocks
        exit too. Deleting `_tripped` and inferring "was this a trip" purely
        from `enabled` would make that exit-vs-disabled distinction
        unrecoverable.
    """

    enabled: bool = False
    dry_run: bool = True
    max_position_usdt: float = 500.0
    max_daily_loss_usdt: float = 50.0
    allowed_symbols: FrozenSet[str] = field(default_factory=lambda: _DEFAULT_ALLOWED_SYMBOLS)
    max_leverage: int = 5
    session_start_equity: float = 0.0
    # S4: optional persistent UTC-day lane/account loss ledger. None keeps
    # the legacy per-session behaviour (paper/backtest and unit tests).
    daily_loss_ledger: Optional[Any] = field(default=None, repr=False, compare=False)
    _tripped: bool = field(default=False, repr=False)
    _tripped_utc_day: Optional[str] = field(default=None, repr=False, compare=False)
    _ledger_persistence_failed: bool = field(default=False, repr=False, compare=False)
    last_block_reason: Optional[str] = field(default=None, repr=False, compare=False)

    def allow_entry(
        self,
        *,
        symbol: str,
        notional_usdt: float,
        leverage: int,
        current_equity: float,
        existing_exposure_usdt: float = 0.0,
        open_loss_usdt: float = 0.0,
        exchange_ts_ns: Optional[int] = None,
        reduce_only: bool = False,
    ) -> bool:
        """Evaluate whether an entry order may be submitted.

        Check order per ADR-1:
          1. not enabled           → block "disabled"
          2. _tripped              → block "kill_switch_triggered"
          3. non-finite money input → block "non_finite_input" (fail-closed)
          3b. non-positive notional/leverage → block "non_positive_input" (fail-closed)
          4. kill-switch check     → latch + block "kill_switch_triggered"
             (legacy per-session loss AND, when configured, the persisted
             UTC-day lane/account realized result + open loss)
          5. symbol not in whitelist → block "symbol_not_allowed"
          6. leverage > max        → block "leverage_exceeded"
          7. open exposure + working entries + new order > max
             → block "over_position_cap"
          8. dry_run               → log intent + return False
          9. else                  → True (allow)

        ``reduce_only=True`` orders are exits/protection, not new entries: they
        are never blocked by the daily-loss limit or the position cap (they are
        routed through the same exit policy as ``allow_exit``).
        """
        self.last_block_reason = None
        if reduce_only:
            return self.allow_exit(symbol=symbol)
        # 1. Already tripped (from a previous call) — sticky for the session;
        # reported before the generic disabled reason so the operator sees the
        # real cause of the latch.
        if self._tripped:
            self.last_block_reason = "kill_switch_triggered"
            _log.warning(
                "[gate] Entry blocked — reason=kill_switch_triggered symbol=%s",
                symbol,
            )
            return False
        # 2. Not enabled
        if not self.enabled:
            self.last_block_reason = "disabled"
            _log.warning(
                "[gate] Entry blocked — reason=disabled symbol=%s notional=%.2f",
                symbol, notional_usdt,
            )
            return False

        # 2b. S4 persistence fault latch: a ledger that could not persist a
        # realized result stops new entries for the session (exits stay open).
        if self._ledger_persistence_failed or getattr(
            self.daily_loss_ledger, "write_failed", False,
        ):
            self.last_block_reason = "daily_loss_ledger_write_failed"
            _log.warning(
                "[gate] Entry blocked — reason=daily_loss_ledger_write_failed symbol=%s",
                symbol,
            )
            return False

        # 3. Finiteness guard — NaN/inf money inputs must never silently
        # bypass the kill-switch (`nan >= x` and `nan > x` are both False in
        # IEEE 754) or the position cap. Fail closed: any non-finite input
        # blocks the entry outright. Never log the actual values (they are
        # not secrets, but a NaN/inf value tells us nothing useful and this
        # mirrors validate_mainnet_evidence's math.isfinite guard).
        if not (
            math.isfinite(notional_usdt)
            and math.isfinite(leverage)
            and math.isfinite(current_equity)
            and math.isfinite(self.session_start_equity)
            and math.isfinite(self.max_daily_loss_usdt)
            and math.isfinite(self.max_position_usdt)
            and math.isfinite(self.max_leverage)
            and math.isfinite(existing_exposure_usdt)
            and math.isfinite(open_loss_usdt)
        ):
            self.last_block_reason = "non_finite_input"
            _log.warning(
                "[gate] Entry blocked — reason=non_finite_input symbol=%s",
                symbol,
            )
            return False

        # 3b. Sign guard — the upper-bound cap checks below (steps 6-7) only
        # compare with `>`, so a NEGATIVE (or zero) notional_usdt/leverage
        # would sail past both caps (e.g. notional_usdt=-1e9 is never
        # "> max_position_usdt") and reach order submission. A zero/negative
        # order size or a non-positive leverage is never a legitimate risk
        # input — reject it outright, fail-closed, mirroring the finiteness
        # guard's style. Never log the actual values here either.
        if (
            notional_usdt <= 0 or leverage <= 0
            or existing_exposure_usdt < 0 or open_loss_usdt < 0
        ):
            self.last_block_reason = "non_positive_input"
            _log.warning(
                "[gate] Entry blocked — reason=non_positive_input symbol=%s",
                symbol,
            )
            return False

        # 4. Kill-switch: daily loss check. With a persisted ledger the daily
        # limit uses ONLY the ledger's UTC day (never the session cumulative
        # loss, which would leak yesterday's result into today after midnight).
        session_loss = self.session_start_equity - current_equity
        if self.daily_loss_ledger is None and daily_loss_reached(
            self.session_start_equity, current_equity, self.max_daily_loss_usdt,
        ):
            self.enabled = False
            self._tripped = True
            self._mark_kill_switch_trip(exchange_ts_ns)
            self.last_block_reason = "kill_switch_triggered"
            _log.warning(
                "[gate] Kill switch TRIPPED — reason=kill_switch_triggered "
                "session_loss=%.2f max_daily_loss_usdt=%.2f symbol=%s",
                session_loss, self.max_daily_loss_usdt, symbol,
            )
            return False
        if self.daily_loss_ledger is not None:
            ledger_loss = self._ledger_daily_loss(open_loss_usdt, exchange_ts_ns)
            if self._ledger_limit_reached(ledger_loss):
                self.enabled = False
                self._tripped = True
                self._mark_kill_switch_trip(exchange_ts_ns)
                self.last_block_reason = "kill_switch_triggered"
                _log.warning(
                    "[gate] Kill switch TRIPPED — reason=kill_switch_triggered "
                    "daily_loss=%.2f max_daily_loss_usdt=%.2f symbol=%s (persisted UTC-day ledger)",
                    ledger_loss, self.max_daily_loss_usdt, symbol,
                )
                return False

        # 5. Symbol whitelist
        if symbol not in self.allowed_symbols:
            self.last_block_reason = "symbol_not_allowed"
            _log.warning(
                "[gate] Entry blocked — reason=symbol_not_allowed symbol=%s "
                "allowed=%s",
                symbol, sorted(self.allowed_symbols),
            )
            return False

        # 6. Leverage guard
        if leverage > self.max_leverage:
            self.last_block_reason = "leverage_exceeded"
            _log.warning(
                "[gate] Entry blocked — reason=leverage_exceeded "
                "requested=%d max=%d symbol=%s",
                leverage, self.max_leverage, symbol,
            )
            return False

        # 7. Position cap: open exposure + working entries + new order
        total_exposure = existing_exposure_usdt + notional_usdt
        if total_exposure > self.max_position_usdt:
            self.last_block_reason = "over_position_cap"
            _log.warning(
                "[gate] Entry blocked — reason=over_position_cap "
                "existing_exposure=%.2f notional=%.2f total=%.2f max=%.2f symbol=%s",
                existing_exposure_usdt, notional_usdt, total_exposure,
                self.max_position_usdt, symbol,
            )
            return False

        # 8. Dry run — log intent, still block actual submission
        if self.dry_run:
            self.last_block_reason = "dry_run"
            _log.warning(
                "[gate] Entry DRY-RUN — reason=dry_run symbol=%s notional=%.2f "
                "leverage=%d current_equity=%.2f",
                symbol, notional_usdt, leverage, current_equity,
            )
            return False

        # 9. All checks passed — allow
        return True

    def _ledger_limit_reached(self, ledger_loss: float) -> bool:
        if not math.isfinite(ledger_loss):
            return True  # an unreadable ledger is a breach
        return daily_loss_reached(ledger_loss, 0.0, self.max_daily_loss_usdt)

    def _ledger_daily_loss(
        self, open_loss_usdt: float, exchange_ts_ns: Optional[int],
    ) -> float:
        ledger = self.daily_loss_ledger
        if ledger is None:
            return 0.0
        try:
            day = ledger.utc_day_for_ts(exchange_ts_ns)
            used = float(ledger.used_loss(day, open_loss_usdt))
            if not math.isfinite(used):
                return float("inf")
            return used
        except Exception:
            # Any ledger problem at decision time is fail-closed.
            return float("inf")

    def check_daily_loss_and_maybe_trip(
        self,
        current_equity: float,
        *,
        open_loss_usdt: float = 0.0,
        exchange_ts_ns: Optional[int] = None,
    ) -> bool:
        """Evaluate the daily-loss kill-switch OUTSIDE the entry path (G6-a).

        `allow_entry`'s step-4 check only fires when a NEW entry is
        attempted — a position that bleeds past `max_daily_loss_usdt` while
        it stays OPEN would otherwise not trip the switch until the NEXT
        entry attempt (which may be much later, or never, if no further
        entry signal fires). Call this immediately after `current_equity`
        is updated on a position CLOSE so a losing close latches the trip
        PROMPTLY instead of waiting for the next entry attempt.

        Mirrors `allow_entry`'s step-3 (finiteness guard) and step-4
        (kill-switch) checks EXACTLY — same fail-closed non-finite guard,
        same `>=` threshold comparison, same latch (`enabled=False`,
        `_tripped=True`). This is an ADDITIONAL, earlier trip trigger — it
        does NOT replace or weaken `allow_entry`'s own check, which keeps
        running independently at the next entry attempt regardless of
        whether this method has already run.

        Returns True iff the kill switch was tripped BY THIS CALL. Returns
        False when: not enabled, already tripped, any non-finite money
        input, or the loss has not (yet) breached the cap.

        NEVER raises and NEVER un-trips — callers on the strategy's event
        thread (e.g. `on_position_closed`) must be able to call this
        unconditionally without risking a crash.

        "DAILY" SEMANTICS (JD RONDA 2 re-audit, deliberate): this switch is a
        PER-SESSION-RUN LATCHING cap, NOT a per-UTC-day auto-refreshing budget.
        Once tripped it stays tripped for the life of the process; there is no
        UTC-midnight reset that re-anchors `session_start_equity` or clears
        `_tripped`. The `MAINNET/TESTNET_MAX_DAILY_LOSS_USDT` env names describe
        the intended SIZING (a per-day loss budget), but enforcement latches by
        design: after hitting the loss limit, trading must NOT auto-resume just
        because the clock rolled to a new UTC day — resuming requires an operator
        to review and start a fresh session (a fresh session re-seeds the
        baseline from `--capital`). Auto-un-tripping a safety switch on a day
        boundary would silently re-enable a strategy that already blew its risk
        budget, which is more dangerous than the current mild name/behaviour
        mismatch. True per-UTC-day auto-refresh is therefore a deliberate
        NON-feature; if ever wanted it must be an explicit, operator-opt-in
        change, not the default.
        """
        if not self.enabled:
            return False
        if self._tripped:
            # Already tripped — latch is one-way, and we never re-log a
            # duplicate trip event for an already-tripped gate.
            return False
        if not (
            math.isfinite(current_equity)
            and math.isfinite(self.session_start_equity)
            and math.isfinite(self.max_daily_loss_usdt)
        ):
            _log.warning(
                "[gate] Daily-loss check (post-close) skipped — "
                "reason=non_finite_input",
            )
            return False

        session_loss = self.session_start_equity - current_equity
        if self.daily_loss_ledger is None and daily_loss_reached(
            self.session_start_equity, current_equity, self.max_daily_loss_usdt,
        ):
            self.enabled = False
            self._tripped = True
            self._mark_kill_switch_trip(exchange_ts_ns)
            _log.warning(
                "[gate] Kill switch TRIPPED (post-close) — "
                "reason=kill_switch_triggered session_loss=%.2f "
                "max_daily_loss_usdt=%.2f",
                session_loss, self.max_daily_loss_usdt,
            )
            return True
        if self.daily_loss_ledger is not None:
            ledger_loss = self._ledger_daily_loss(open_loss_usdt, exchange_ts_ns)
            if self._ledger_limit_reached(ledger_loss):
                self.enabled = False
                self._tripped = True
                self._mark_kill_switch_trip(exchange_ts_ns)
                _log.warning(
                    "[gate] Kill switch TRIPPED (post-close) — "
                    "reason=kill_switch_triggered daily_loss=%.2f "
                    "max_daily_loss_usdt=%.2f (persisted UTC-day ledger)",
                    ledger_loss, self.max_daily_loss_usdt,
                )
                return True
        return False

    def _mark_kill_switch_trip(self, exchange_ts_ns: Optional[int]) -> None:
        """Record the UTC day of the trip and persist it in the ledger."""
        from backend_nautilus.live.daily_loss_ledger import utc_day_for_ts_ns

        ledger = self.daily_loss_ledger
        if ledger is not None:
            try:
                self._tripped_utc_day = ledger.utc_day_for_ts(exchange_ts_ns)
            except Exception:
                self._tripped_utc_day = utc_day_for_ts_ns(exchange_ts_ns)
            try:
                ledger.mark_tripped(exchange_ts_ns)
            except Exception:
                self._ledger_persistence_failed = True
                _log.critical(
                    "[gate] could not persist kill-switch tripped day into the "
                    "daily-loss ledger — entries latched closed",
                    exc_info=True,
                )
        else:
            self._tripped_utc_day = utc_day_for_ts_ns(exchange_ts_ns)

    @property
    def kill_switch_tripped_day(self) -> Optional[str]:
        return self._tripped_utc_day

    def record_realized_result(
        self, pnl_usdt: float, exchange_ts_ns: Optional[int],
    ) -> None:
        """Persist one realized result (net of fees/funding) into the ledger.

        A persist failure latches new entries closed for the session; the
        in-memory value is retained so the next successful write includes it.
        """
        ledger = self.daily_loss_ledger
        if ledger is None:
            return
        try:
            ledger.record_realized(pnl_usdt, exchange_ts_ns)
        except Exception:
            self._ledger_persistence_failed = True
            _log.critical(
                "[gate] could not persist realized result into the daily-loss "
                "ledger — entries latched closed for this session (exits/stops "
                "continue); the result stays in memory for the next write",
                exc_info=True,
            )

    def daily_loss_status(
        self,
        *,
        open_loss_usdt: float = 0.0,
        exchange_ts_ns: Optional[int] = None,
        current_equity: Optional[float] = None,
    ) -> dict:
        """Read-only status for the snapshot: UTC day, used/remaining loss."""
        from backend_nautilus.live.daily_loss_ledger import utc_day_for_ts_ns

        ledger = self.daily_loss_ledger
        if ledger is not None:
            try:
                day = ledger.utc_day_for_ts(exchange_ts_ns)
                used = float(ledger.used_loss(day, open_loss_usdt))
                if not math.isfinite(used):
                    used = None
                    remaining = 0.0
                else:
                    remaining = float(ledger.remaining(day, self.max_daily_loss_usdt, open_loss_usdt))
            except Exception:
                day = utc_day_for_ts_ns(exchange_ts_ns)
                used = None
                remaining = 0.0
        else:
            day = utc_day_for_ts_ns(exchange_ts_ns)
            eq = current_equity if current_equity is not None else self.session_start_equity
            try:
                if (
                    math.isfinite(float(eq))
                    and math.isfinite(float(self.session_start_equity))
                    and math.isfinite(float(self.max_daily_loss_usdt))
                ):
                    used = max(0.0, float(self.session_start_equity) - float(eq))
                    remaining = max(0.0, float(self.max_daily_loss_usdt) - used)
                else:
                    used = None
                    remaining = 0.0
            except (TypeError, ValueError):
                used = None
                remaining = 0.0
        declared = 0.0
        if ledger is not None:
            try:
                declared = float(ledger.declared_for_day(day))
            except Exception:
                declared = 0.0
        return {
            "utc_day": day,
            "daily_loss_used_usdt": used,
            "daily_loss_remaining_usdt": remaining,
            "daily_loss_declared_usdt": declared,
            "daily_loss_ledger_write_failed": bool(
                self._ledger_persistence_failed
                or getattr(self.daily_loss_ledger, "write_failed", False)
            ),
            "kill_switch_tripped_day": self._tripped_utc_day,
        }

    def reanchor_session_start_equity(self, venue_equity: Optional[float]) -> None:
        """Fail-safe re-anchor of the kill-switch baseline to a REAL venue
        equity reading, once available post-connect (mainnet/testnet
        hardening, G6-b).

        WIRED DEFENSIVELY; empirical validation pending a real testnet
        session (owner Default-B category) — this re-anchor path has not
        yet been validated against real fills.

        Fail-safe contract: a `None`/NaN/inf/unreadable `venue_equity` is a
        no-op — the existing baseline (the operator-capital seed, or a
        prior successful re-anchor) is preserved UNCHANGED. This can never
        make the kill-switch less protective by producing an unpredictable
        baseline from a bad reading.

        NEVER raises. NEVER un-trips the kill switch and never touches
        `enabled`/`_tripped` — this only affects the reference point used
        by FUTURE daily-loss comparisons (both `allow_entry`'s step-4 check
        and `check_daily_loss_and_maybe_trip`).
        """
        new_baseline = resolve_kill_switch_baseline(self.session_start_equity, venue_equity)
        if new_baseline == self.session_start_equity:
            return
        _log.info(
            "[gate] kill-switch baseline re-anchored to REAL venue equity: "
            "session_start_equity %.4f -> %.4f",
            self.session_start_equity, new_baseline,
        )
        self.session_start_equity = new_baseline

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


_MAINNET_EVIDENCE_MAX_AGE_DAYS_ENV = "MAINNET_EVIDENCE_MAX_AGE_DAYS"
_MAINNET_EVIDENCE_MAX_AGE_DAYS_DEFAULT = 30.0


def _parse_ended_at(raw: object) -> Optional[datetime]:
    """Parse a session's ``ended_at`` field into a tz-aware ``datetime``.

    Fail-closed: returns ``None`` for anything that is not a well-formed
    ISO8601 string (missing, wrong type, malformed) — callers must never
    count a session whose ``ended_at`` could not be parsed. A naive
    (tz-less) timestamp is assumed UTC.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def validate_mainnet_evidence(
    evidence_path: "str | Path",
    min_sessions: int,
    strategy: Optional[str] = None,
    strategy_yaml_sha256: Optional[str] = None,
    *,
    max_age_days: Optional[float] = None,
    now: Optional[datetime] = None,
) -> bool:
    """Validate a sustained-testnet-evidence JSON artifact before arming mainnet.

    Expected shape: ``{"sessions": [{"net_pnl_usdt": float, "ended_at": str,
    "mode": "testnet"}, ...]}``.

    Returns True only when ALL of the following hold (fail-closed — every
    error path, including a malformed/absent artifact, returns False):
      - ``min_sessions`` is a positive integer (``<= 0`` is treated as an
        invalid/mis-configured threshold and NEVER auto-passes).
      - the file exists, parses as JSON, and has a ``sessions`` list.
      - each counted session is a dict with ``mode == "testnet"`` (a
        "mainnet"/"backtest"/missing mode is rejected — this evidence gate
        only accepts sustained TESTNET track record, never mainnet or
        backtest results).
      - each counted session must also prove that its orders really went to
        the testnet venue (S2): ``execution_venue == "binance_testnet"`` AND
        a non-empty ``venue_order_ids`` list of non-empty strings (derived
        from at least one CLOSED trade carrying venue order ids). An old or
        hand-written evidence entry without this proof never counts.
      - each counted session's ``ended_at`` parses as a well-formed ISO8601
        timestamp, is not in the future, and is no older than
        ``max_age_days`` relative to ``now`` — a stale evidence file (e.g.
        from a testnet run months ago) can never satisfy the gate forever.
        A missing/malformed/future ``ended_at`` NEVER counts (fail-closed).
      - each counted session has a non-empty string ``session_id`` — a
        session with a missing/empty/non-str ``session_id`` NEVER counts
        (fail-closed: an evidence entry with no identity cannot be a
        distinct real session). Sessions are DEDUPED by ``session_id`` — a
        ``session_id`` seen more than once is only counted the first time,
        so N duplicate copies of ONE session can never satisfy
        ``min_sessions``.
      - ``net_pnl_usdt`` is only counted when it is strictly numeric:
        ``isinstance(x, (int, float)) and not isinstance(x, bool) and
        math.isfinite(x) and x > 0``. A JSON boolean (``true``/``false``)
        or a non-finite value (``Infinity``/``NaN``) is rejected even
        though ``bool`` is a Python ``int`` subclass and ``float("inf") > 0``
        is technically true.
      - the count of qualifying DISTINCT sessions is ``>= max(min_sessions, 1)``
        (an empty list can never pass).

    Never raises — every error path returns False.

    Args:
        evidence_path: Path to the evidence JSON file.
        min_sessions:  Minimum number of net-positive testnet sessions required.
        max_age_days:  Recency window in days. A session with ``ended_at``
                       older than this many days (relative to ``now``) is
                       ignored. ``None`` (default) reads the
                       ``MAINNET_EVIDENCE_MAX_AGE_DAYS`` env var (default
                       30.0 when unset/malformed). ``<= 0`` is treated as an
                       invalid/mis-configured window and NEVER auto-passes —
                       mirrors the ``min_sessions <= 0`` fail-closed rule.
        now:           Injectable "current time" for deterministic testing.
                       ``None`` (default) reads the wall clock once at the
                       call boundary — this function is otherwise pure and
                       does not read the clock anywhere else.
    """
    # Gate: a zero/negative threshold is a mis-configuration, not "no
    # requirement" — it must never allow evidence to auto-pass.
    if min_sessions <= 0:
        _log.error(
            "[gate] mainnet evidence: min_sessions=%d is invalid (must be > 0) — "
            "failing closed rather than auto-passing.",
            min_sessions,
        )
        return False

    if max_age_days is None:
        raw_age = os.getenv(_MAINNET_EVIDENCE_MAX_AGE_DAYS_ENV)
        if raw_age is None or not raw_age.strip():
            max_age_days = _MAINNET_EVIDENCE_MAX_AGE_DAYS_DEFAULT
        else:
            try:
                max_age_days = float(raw_age)
            except (TypeError, ValueError):
                _log.warning(
                    "[gate] mainnet evidence: %s=%r is not a valid number — "
                    "falling back to default of %.1f days.",
                    _MAINNET_EVIDENCE_MAX_AGE_DAYS_ENV, raw_age, _MAINNET_EVIDENCE_MAX_AGE_DAYS_DEFAULT,
                )
                max_age_days = _MAINNET_EVIDENCE_MAX_AGE_DAYS_DEFAULT

    # W1 (judgment-day WARNING-real): a non-finite max_age_days (nan/inf/-inf,
    # or a string like "1e400" that float() silently parses to inf) must be
    # treated as INVALID exactly like max_age_days<=0 — never let it reach
    # `timedelta(days=...)` below, which raises OverflowError/ValueError on
    # non-finite input. This function's contract is "never raises" (a future
    # status-endpoint caller must get fail-closed False, not a 500).
    if not math.isfinite(max_age_days) or max_age_days <= 0:
        _log.error(
            "[gate] mainnet evidence: max_age_days=%s is invalid (must be a "
            "finite number > 0) — failing closed rather than auto-passing.",
            max_age_days,
        )
        return False

    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    try:
        path = Path(evidence_path)
        if not path.exists():
            _log.error("[gate] mainnet evidence: file not found at %s", path)
            return False
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        _log.error("[gate] mainnet evidence: could not read/parse %s: %s", evidence_path, exc)
        return False
    except Exception as exc:  # defense-in-depth: never raise from a safety gate
        _log.error("[gate] mainnet evidence: unexpected error reading %s: %s", evidence_path, exc)
        return False

    sessions = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(sessions, list):
        _log.error("[gate] mainnet evidence: missing/invalid 'sessions' key")
        return False

    max_age = timedelta(days=max_age_days)
    net_positive = 0
    seen_session_ids: set = set()
    for s in sessions:
        if not isinstance(s, dict):
            # Non-dict entries are skipped, never counted, never raise.
            continue
        if s.get("mode") != "testnet":
            # Only a sustained TESTNET track record counts — "mainnet",
            # "backtest", or a missing/other mode is rejected outright.
            continue
        if s.get("execution_venue") != "binance_testnet":
            # S2: a plain --testnet/paper-fill session (or an old snapshot
            # without the field) cannot prove real testnet venue execution.
            continue
        entry_strategy = s.get("strategy")
        entry_sha = s.get("strategy_yaml_sha256")
        if (
            not isinstance(entry_strategy, str) or not entry_strategy.strip()
            or not isinstance(entry_sha, str) or not entry_sha.strip()
        ):
            # JD-A-012: an entry without its strategy identity never counts.
            continue
        if strategy is not None and entry_strategy != strategy:
            continue
        if strategy_yaml_sha256 is not None and entry_sha != strategy_yaml_sha256:
            continue
        venue_ids = s.get("venue_order_ids")
        if not isinstance(venue_ids, list) or not any(
            isinstance(v, str) and v.strip() for v in venue_ids
        ):
            # S2: no closed trade with venue ids -> no proof of real fills.
            continue
        ended_at = _parse_ended_at(s.get("ended_at"))
        if ended_at is None:
            # Missing/malformed ended_at — never count (fail-closed).
            continue
        if ended_at > now:
            # A future timestamp is never trustworthy — never count.
            continue
        if now - ended_at > max_age:
            # Stale session — outside the recency window, never count.
            continue

        # Identity check — a session with no usable session_id cannot be
        # distinguished from any other and must never count (fail-closed).
        session_id = s.get("session_id")
        if not isinstance(session_id, str) or not session_id.strip():
            continue
        if session_id in seen_session_ids:
            # Duplicate entry for a session already counted — dedupe so
            # N copies of ONE session can never satisfy min_sessions.
            continue

        net_pnl = s.get("net_pnl_usdt", 0)
        # Strict numeric check: bool is an int subclass in Python (True==1)
        # so it must be excluded explicitly; NaN/Infinity must be rejected
        # too (float("inf") > 0 is technically True but not a real PnL).
        if (
            isinstance(net_pnl, (int, float))
            and not isinstance(net_pnl, bool)
            and math.isfinite(net_pnl)
            and net_pnl > 0
        ):
            seen_session_ids.add(session_id)
            net_positive += 1

    required = max(min_sessions, 1)
    if net_positive < required:
        _log.error(
            "[gate] mainnet evidence: insufficient sessions — net_positive=%d required=%d "
            "(max_age_days=%s)",
            net_positive, required, max_age_days,
        )
        return False

    _log.debug(
        "[gate] mainnet evidence: OK — net_positive=%d required=%d max_age_days=%s",
        net_positive, required, max_age_days,
    )
    return True


def check_mainnet_confirm_token(provided: Optional[str], expected: Optional[str]) -> bool:
    """Constant-time check for the mainnet gate-4 operator confirm token.

    Fail-closed: returns False (never True) when either value is missing/empty,
    which covers the "expected unset" (MAINNET_CONFIRM_TOKEN not configured)
    and "provided unset" (--confirm-mainnet omitted) cases identically — an
    unconfigured token must never be treated as "no confirmation required".

    Uses `hmac.compare_digest` for the actual comparison so token matching does
    not leak timing information about how many leading characters matched.

    NEVER logs either value — callers must only log whether the check passed.

    Args:
        provided: The value passed via --confirm-mainnet (or None if omitted).
        expected: The value of the MAINNET_CONFIRM_TOKEN env var (or None/empty
                   if unset).
    """
    if not provided or not expected:
        return False
    try:
        return hmac.compare_digest(provided, expected)
    except TypeError:
        # Defense-in-depth: compare_digest requires str/bytes of matching type;
        # any unexpected type mismatch fails closed rather than raising.
        return False


def assert_mainnet_safe(
    environment: object,
    evidence_path: "str | Path",
    min_sessions: int,
    strategy: Optional[str] = None,
    strategy_yaml_sha256: Optional[str] = None,
) -> None:
    """Assert the 3 environment/config gates before building a mainnet TradingNode.

    Mirrors (inverts) `assert_testnet_safe`. Callers additionally enforce gate 4
    (confirm token) and gate 5 (dry_run handling) at the runner call site —
    those two are not pure-config checks and stay in scripts/run_live_nautilus.py.

    Gate 1: environment resolves to LIVE/mainnet (None or TESTNET → exit 2).
    Gate 2: os.environ["MAINNET_EXEC_ENABLED"] == "true" (else log + exit 2).
            Read directly from the environment (not from a passed-in config)
            so this function is a single, pure, exhaustive source of truth for
            "is mainnet armed" — it never trusts a caller-supplied bool.
    Gate 3: validate_mainnet_evidence(evidence_path, min_sessions) is True.

    NEVER logs key values — reason strings only.

    Args:
        environment:   A BinanceEnvironment enum value (or any object whose
                        name/value indicates TESTNET vs LIVE).
        evidence_path: Path to the sustained-testnet-evidence JSON artifact.
        min_sessions:  Minimum number of net-positive testnet sessions required.
    """
    # Gate 1 — environment must resolve to LIVE/mainnet.
    if environment is None:
        _log.error(
            "[gate] MAINNET BLOCK: Binance environment is None — likely a "
            "nautilus_trader import failure; refusing to start for safety."
        )
        sys.exit(2)
        return  # unreachable in production; guards mocked sys.exit in tests

    env_str = ""
    if hasattr(environment, "value"):
        env_str = str(environment.value).upper()
    elif hasattr(environment, "name"):
        env_str = str(environment.name).upper()
    else:
        env_str = str(environment).upper()

    if "TESTNET" in env_str:
        _log.error(
            "[gate] MAINNET BLOCK: environment resolved to '%s' (expected LIVE/mainnet). "
            "Refusing to build TradingNode for the mainnet lane.",
            env_str,
        )
        sys.exit(2)
        return

    if "LIVE" not in env_str and "MAINNET" not in env_str:
        _log.error(
            "[gate] MAINNET BLOCK: environment resolved to '%s' (expected LIVE/mainnet). "
            "Refusing to build TradingNode for the mainnet lane.",
            env_str,
        )
        sys.exit(2)
        return

    # Gate 2 — MAINNET_EXEC_ENABLED must be explicitly "true".
    if os.getenv("MAINNET_EXEC_ENABLED", "false").lower() != "true":
        _log.error(
            "[gate] MAINNET BLOCK: MAINNET_EXEC_ENABLED is not 'true'. "
            "Refusing to build TradingNode for the mainnet lane."
        )
        sys.exit(2)
        return

    # Gate 3 — sustained-testnet evidence.
    if not validate_mainnet_evidence(
        evidence_path, min_sessions, strategy, strategy_yaml_sha256,
    ):
        _log.error(
            "[gate] MAINNET BLOCK: evidence gate failed (missing/invalid/insufficient "
            "sustained-testnet evidence). Refusing to build TradingNode."
        )
        sys.exit(2)
        return

    _log.debug("[gate] assert_mainnet_safe: all gates passed — environment=%s", env_str)
