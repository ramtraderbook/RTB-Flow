"""JD-A-R5 FIX M5 — coverage guard for ``bar_snapshot_actor._is_htf_key`` /
``_HTF_EXTRA_KEYS``.

``_is_htf_key`` hand-enumerates which registry keys are "HTF-influenced" (a
value only republished inside a higher-TF actor's own ``on_bar(4h)``/
``on_bar(1D)`` handler) — a regex over the key name plus an explicit set for
keys carrying no ``4h``/``1D`` token at all (``_HTF_EXTRA_KEYS``). A future
actor publishing a new untokened 4h-only key would silently miss the
``values_post_htf`` overlay: the cache evaluator's position-open deferred
context refresh (``ContextEvaluator.evaluate`` / ``MarketModeClassifier``,
invoked from ``_update_context`` — see ``nautilus_cache_evaluator.py``) would
then read a STALE PRE-boundary value at the exact instant a fresh replay
reads POST-boundary — a real (if latent) divergence.

Methodology (empirical, against the REAL full-canonical actor plan and the
REAL context-evaluation consumers, not a hand-maintained mirror of either):

  1. Replay synthetic-but-realistically-shaped tick data spanning past the
     first 4h boundary through EVERY real canonical actor
     (``full_actor_plan()``), capturing the registry's FULL (unfiltered)
     state right before ("PRE", captured inside ``on_bar(5m)``, which always
     fires first) and right after ("POST", captured inside the real
     ``on_bar(4h)`` dispatch) the coincident 4h close. Set A = every key
     whose value genuinely differs between PRE and POST.

     Set A is intentionally broad/noisy: at a 4h boundary, 15m/1h boundaries
     ALSO close coincidentally (4h is a common multiple of both), so Set A
     includes plenty of ordinary 15m/1h-refreshed keys that pose no risk
     here — nothing downstream re-reads them through the deferred-refresh
     path this guard protects.

  2. Build a REAL ``ContextEvaluator``/``MarketModeClassifier`` pair wired to
     the SAME post-replay registry state and run ONE real
     ``ContextEvaluator.evaluate()`` call (mirroring
     ``_build_strategy_context``'s own seeding call and the deferred
     ``_update_context`` refresh), while instrumenting
     ``RegistryAdapter.get`` to record every key actually READ. Set B =
     every key the real context-evaluation consumers actually read.

  3. The true risk set is A ∩ B: keys that BOTH genuinely changed at the 4h
     close AND are actually consumed by the deferred context refresh this
     whole ``values_post_htf`` mechanism exists to protect. Every key in
     that intersection MUST be covered by ``_is_htf_key(key, "4h")`` — if
     not, this test fails loudly and names the missing key(s).

Synthetic (not real fixture) data is used deliberately for step 1: the only
real committed fixture (``2026-03-10``, ~34 minutes of ticks) does not span a
4h boundary, and this environment has no full-day aggTrades parquet
available. ``bars_from_df`` groups strictly by wall-clock period boundaries
regardless of how much real data backs each period, so ~4h20m of evenly-
spaced synthetic ticks still exercises every actor's REAL ``on_bar(4h)``
dispatch and REAL ``.set()`` call sites — only the numeric VALUES are
synthetic, not which keys get written or read.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
# JD-A-006: no hardcoded absolute checkout path — `_REPO_ROOT`, derived from
# this file's own location, is portable across machines/worktrees and
# cannot shadow a DIFFERENT checkout's modules the way a hardcoded
# `C:/Users/ramir/...` path could.
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_DAY_START_MS = 1_780_000_000_000 - (1_780_000_000_000 % 86_400_000)  # UTC midnight
_SPAN_MS = int(4.35 * 3600 * 1000)  # 4h21m — past the first 4h boundary
_TICK_STEP_MS = 1_000  # 1 tick/second


def _build_synthetic_ticks_df():
    """Evenly-spaced synthetic trade-tick DataFrame spanning past a 4h
    boundary, with the exact columns ``trade_ticks_from_df``/``bars_from_df``
    expect. Price oscillates deterministically so OHLC high/low/close differ
    bar to bar (some actors would be no-ops on a perfectly flat price)."""
    import math

    import pandas as pd

    n = _SPAN_MS // _TICK_STEP_MS
    rows = []
    base_price = 68_000.0
    for i in range(n):
        ts = _DAY_START_MS + i * _TICK_STEP_MS
        price = base_price + 50.0 * math.sin(i / 37.0) + (i % 5) * 0.5
        rows.append(
            {
                "agg_trade_id": i,
                "price": round(price, 1),
                "quantity": 0.01 + (i % 7) * 0.001,
                "first_trade_id": i,
                "last_trade_id": i,
                "timestamp": ts,
                "is_buyer_maker": bool(i % 2),
            }
        )
    return pd.DataFrame(rows)


def _run_full_plan_synthetic():
    from decimal import Decimal as _Decimal

    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor, _is_htf_key
    from backend_nautilus.backtest.cache import snapshot_copy
    from backend_nautilus.backtest.cache_build_core import replay_one_day
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument, trade_ticks_from_df
    from backend_nautilus.registry.adapter import RegistryAdapter

    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strategies_dir = str(_REPO_ROOT / "backend" / "signals" / "strategies")
    data_dir = _REPO_ROOT / "data"

    registry = RegistryAdapter()
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)

    day_str = "2026-01-01"  # arbitrary label; only replay_start_ms/data matter
    config = BacktestConfig(
        strategy_file=strategies_dir,
        strategy_name="",
        date_from=day_str,
        date_to=day_str,
        mode="precise",
        execution_mode="compat_fixed_slippage",
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        data_dir=str(data_dir),
    )

    plan = full_actor_plan()
    actors, strat = build_raw_actors_and_strategy(
        registry=registry, data_dir=data_dir, instrument_id=instrument_id,
        replay_start_ms=_DAY_START_MS, strategies_dir=strategies_dir,
        backtest_config=config, live_mode=False, verbose=False,
        actor_plan=plan, cache_build=True,
    )

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("R5-M5-COVERAGE-001"),
        logging=LoggingConfig(log_level="ERROR"),
    ))
    engine.add_venue(
        venue=Venue("BINANCE"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
        base_currency=USDT, starting_balances=[Money(500.0, USDT)],
        default_leverage=_Decimal("5"),
    )
    engine.add_instrument(instrument)

    snapper = BarSnapshotActor(registry, instrument_id)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_actor(snapper)
    engine.add_strategy(strat)

    # Instrument the actor's own boundary handler to ALSO record the FULL
    # unfiltered snapshot alongside the normal filtered overlay it already
    # writes into snapshot["values_post_htf"] — Set A (step 1 of the module
    # docstring's methodology).
    full_captures: dict[int, dict] = {}  # ts_event -> {tf_token, pre, post_full}
    _orig_capture = snapper._capture_post_htf_keys

    def _capture_and_record(bar, tf_token):
        if snapper.snapshots and hasattr(snapper._registry, "_store"):
            last = snapper.snapshots[-1]
            if last["ts_event_ns"] == bar.ts_event:
                full_captures[bar.ts_event] = {
                    "tf_token": tf_token,
                    "pre": dict(last["values"]),
                    "post_full": snapshot_copy(snapper._registry._store),
                }
        _orig_capture(bar, tf_token)

    snapper._capture_post_htf_keys = _capture_and_record

    df = _build_synthetic_ticks_df()

    outcome = replay_one_day(
        engine=engine, snapper=snapper, instrument=instrument, df=df,
        trade_ticks_from_df=trade_ticks_from_df, bars_from_df=bars_from_df,
    )
    engine.dispose()

    return outcome, full_captures, registry, _is_htf_key


def _keys_read_by_real_context_evaluation(registry) -> set[str]:
    """Set B (step 2 of the module docstring's methodology): every registry
    key actually READ by a real ``ContextEvaluator``/``MarketModeClassifier``
    pair, wired to the SAME post-replay registry, mirroring
    ``_build_strategy_context``'s own seeding call
    (``strategy._context = context_evaluator.evaluate(0.0, 0.0)``)."""
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.registry.bridge import RegistryBridge
    from backend_nautilus.signals.context_evaluator import ContextEvaluator
    from backend_nautilus.signals.market_mode import MarketModeClassifier

    read_keys: set[str] = set()
    _orig_get = RegistryAdapter.get

    def _tracking_get(self, key):
        read_keys.add(key)
        return _orig_get(self, key)

    bridge = RegistryBridge(registry, mode="precise")
    market_mode = MarketModeClassifier(bridge)
    market_mode._backtest_mode = True
    context_evaluator = ContextEvaluator(bridge, market_mode)
    context_evaluator._backtest_mode = True

    RegistryAdapter.get = _tracking_get
    try:
        context_evaluator.evaluate(0.0, 0.0)
    finally:
        RegistryAdapter.get = _orig_get

    return read_keys


@pytest.fixture(scope="module")
def _replay_result():
    return _run_full_plan_synthetic()


class TestHtfKeyCoverageAgainstRealActorPlan:
    def test_context_evaluation_keys_changed_at_4h_boundary_are_covered(self, _replay_result):
        outcome, full_captures, registry, _is_htf_key = _replay_result
        assert outcome.ok, f"replay failed: {outcome.error}"

        four_h_captures = [c for c in full_captures.values() if c["tf_token"] == "4h"]
        assert four_h_captures, (
            "no 4h boundary was captured over the synthetic tick span — the "
            "coverage check has nothing to verify (test setup problem, not a "
            "pass). Increase _SPAN_MS if this ever regresses."
        )

        # Set A: keys that genuinely changed value at the 4h close.
        _missing = object()
        changed_at_4h: set[str] = set()
        for capture in four_h_captures:
            pre, post = capture["pre"], capture["post_full"]
            for key, post_val in post.items():
                pre_val = pre.get(key, _missing)
                if pre_val is _missing or pre_val != post_val:
                    changed_at_4h.add(key)

        # Set B: keys actually read by real context evaluation.
        read_by_context = _keys_read_by_real_context_evaluation(registry)
        assert read_by_context, (
            "context evaluation read ZERO registry keys — the coverage check "
            "has nothing to cross-reference (test setup problem: verify "
            "ContextEvaluator.evaluate wiring), not a pass."
        )

        # True risk set: A ∩ B.
        at_risk = changed_at_4h & read_by_context
        uncovered = {k for k in at_risk if not _is_htf_key(k, "4h")}

        assert not uncovered, (
            f"Key(s) genuinely changed at a 4h boundary AND are read by real "
            f"context evaluation, but are NOT covered by "
            f"_is_htf_key(key, '4h') — extend _HTF_EXTRA_KEYS/the regex in "
            f"bar_snapshot_actor.py: {sorted(uncovered)}"
        )

    def test_1d_leg_stays_unconditionally_excluded(self, _replay_result):
        """Scope note: the synthetic span (~4h21m) never reaches a REAL 1D
        close driven by a full day's accumulated state — ``bars_from_df``
        still emits a structural 1D bar (grouped by period_start=0) whose
        on_bar(1D) dispatch fires with whatever partial-day state exists,
        exercising every REAL actor's on_bar(1D) `.set()` call sites, just
        not with production-realistic VALUES. If NO 1D-boundary-coincident
        capture fires at all (a plausible outcome — the 1D bar's ts_event
        lands 24h after day start, past the synthetic tick span, so no
        coincident 5m snapshot exists to attach the overlay to), this
        sub-test is a vacuous pass; a full day of real data would be needed
        to fully close this scope gap."""
        outcome, full_captures, _registry, _is_htf_key = _replay_result
        assert outcome.ok, f"replay failed: {outcome.error}"

        one_d_captures = [c for c in full_captures.values() if c["tf_token"] == "1D"]
        for capture in one_d_captures:
            for key in capture["post_full"]:
                assert _is_htf_key(key, "1D") is False, (
                    f"_is_htf_key({key!r}, '1D') returned True — the 1D leg "
                    f"must stay unconditionally excluded (JD-A-R5-011)."
                )
