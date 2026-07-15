"""SILENT-DEAD-KEY aliveness gate (Phase 3b, direct-apply fix).

THE BLIND SPOT this test closes (confirmed by 4 independent audits + one
empirical mutation, 2026-07):

  If an indicator actor regresses to publishing ``None`` deterministically
  for a registry key a strategy depends on, NO existing fidelity gate catches
  it:

  - ``validation_status``/``coverage_pct`` (``actor_planner.py``) are pure
    PLAN-MAPPING — they check that an actor exists in the plan for a key a
    strategy references, never that the actor is actually PUBLISHING a
    non-None value for it. A dead key still reports ``VALIDATED``/100%.
  - The determinism gates (``test_backtest_determinism.py`` et al.) compare
    TWO RUNS bit-exact. A deterministically-``None`` key is identical across
    both runs — it passes trivially.
  - ``spot_check_day_against_fresh`` / ``_compare_snapshots_or_raise``
    (``cache_verify.py:227-230``) explicitly ``continue``\\s when the FRESH
    and CACHED value for a key are BOTH ``None`` — both lanes share the same
    (possibly dead) actor, so a shared regression is invisible to a
    snapshot-vs-snapshot comparison by construction (see that module's G4
    docstring note).
  - Empirical proof (audit, 2026-07): forcing
    ``values["delta_ratio_5m"] = None`` inside ``bar_snapshot_actor.py``
    made ``spot_check`` PASS.

There is no aliveness/liveness check anywhere in the fidelity-gate suite —
until this file. This is a PRAGMATIC FIRST LINE, not a full redesign of
``actor_planner.py``'s validation semantics (deliberately out of scope here):
it converts "no aliveness gate at all" into "CORE keys are liveness-gated".

MECHANISM: final-snapshot check (not a %-threshold). The empirical
measurement below showed the CORE keys are non-None in 100% of the
post-warmup ("late") snapshots on the committed fixture — a stricter
final-snapshot check is therefore the more robust choice (a %-threshold
would only be needed if a CORE key were flaky near the warmup boundary;
none of the curated keys are).

EVIDENCE — how CORE_LIVENESS_KEYS was curated (NOT guessed):

A one-off measurement script ran the FULL canonical actor plan
(``actor_planner.full_actor_plan()``) through ``BarSnapshotActor`` +
``cache_verify._build_parity_engine`` (the SAME snapshot-capture machinery
``spot_check_day_against_fresh`` uses) over the committed CI fixture day
2026-03-10 (the entire committed fixture is 50,000 aggTrade rows spanning
~34 minutes — 7 5m-bar closes; there is no larger local file to bound
further on a data-free checkout). Every registry key across all 7 snapshots
was classified as:

  - ALWAYS non-None in the last 5 (post-warmup) snapshots: 561 keys
  - SOMETIMES non-None (typically 80%, i.e. 4/5 — mostly 15m-suffixed keys
    that need >= 2 bar closes and are still warming up in the earliest of
    the 5 "late" snapshots): 108 keys
  - ALWAYS None: 367 keys — this set matches exactly the documented
    warmup/feed-dependent exclusions: ``liq_*`` (no forceOrder data in this
    fixture), ``bar_stats_*_avg_oi_change``/OI-window-dependent keys (no OI
    seed data in this fixture window), ``changepoint_*``/``cvd_divergence_*``
    (need more bar history than 7 bars provides), etc.

CORE_LIVENESS_KEYS below is a hand-curated SUBSET of the 561 "ALWAYS
non-None" keys — one or a few representative keys per producing
module/actor — Module 3.0 General and Module 3.1 Order Flow ONLY. NO Module
3.2 Depth key is in the CORE set: depth is SCREENING-only and its keys are
legitimately absent/None on this bounded single-fixture-day window, so they
are NOT liveness-guarded here (documented residual). NOT the full 561.
Extending coverage to the full alive set
(or to every registry key with per-key expected-liveness metadata) is a
DOCUMENTED RESIDUAL — see the module-level note at the bottom of this file.

Every key in CORE_LIVENESS_KEYS was independently re-verified present in the
measured "ALWAYS non-None" list via a script-driven set-membership check
(not manual eyeballing) before being hard-coded here. That rigor caught a
real curation mistake mid-process: an initial manual grep pass wrongly
flagged ``net_long_pct``/``net_short_pct``/``net_ls_ratio`` (Binance Top
Trader Long/Short Ratio, Module 3.0 General) as alive — the script-driven
re-check showed they are in fact ALWAYS ``None`` on this fixture (no
top-trader-ratio REST poll history is available to a pure aggTrades replay,
the same class of feed-dependency as OI). They were removed from
CORE_LIVENESS_KEYS before finalizing rather than kept and silently
weakening the gate — none were assumed a priori (e.g. the task's own
suggestion to exclude weekly/monthly
VWAP as "warmup-dependent" was empirically WRONG for this codebase:
``VwapMultiperiodActor`` republishes all of ``vwap_weekly``/``vwap_monthly``/
etc. on every throttled tick per ``bar_snapshot_actor.py``'s own docstring,
so they measured ALWAYS alive — they are simply not included in
CORE_LIVENESS_KEYS because they're redundant with ``vwap_session`` for this
gate's purpose, not because they were dead).
"""
from __future__ import annotations

import functools
from collections.abc import Iterable, Sequence
from pathlib import Path

import pytest

from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"

FIXTURE_DAY = "2026-03-10"
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{FIXTURE_DAY}.parquet",)
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = PROJECT_ROOT / "data"  # placeholder — never accessed when _DATA_AVAILABLE=False
    _DATA_AVAILABLE = False
_SKIP_REASON = "aggTrades fixture data absent — no local data/ and no committed fixture found"

# The committed fixture's own size — this IS the whole file (50,000 rows),
# not a truncation of a larger one. Kept as an explicit bound (matching
# TestBacktestDeterminism.test_smoke_determinism_x3's max_ticks) so this test
# stays bounded/fast even if a larger local data/ file is present instead of
# the committed fixture.
MAX_TICKS = 50000


# ---------------------------------------------------------------------------
# CORE_LIVENESS_KEYS — the empirically-curated CORE alive-key set.
# ---------------------------------------------------------------------------
CORE_LIVENESS_KEYS: frozenset[str] = frozenset({
    # --- OHLCV (Module 3.0 General, per-tick + per-TF bar close) ---
    "ohlcv_5m_open", "ohlcv_5m_high", "ohlcv_5m_low", "ohlcv_5m_close",
    "ohlcv_5m_volume", "ohlcv_5m_current", "ohlcv_close",
    "ohlcv_15m_close", "ohlcv_1h_close", "ohlcv_4h_close", "ohlcv_1D_close",
    # --- CVD (Module 3.1 Order Flow) ---
    "cvd_5m", "cvd_change_5m", "cvd_direction_5m", "cvd_history_5m",
    # --- Delta (Module 3.1 Order Flow) ---
    "delta_5m", "delta_current_5m", "delta_buy_volume_5m", "delta_sell_volume_5m",
    "delta_ratio_5m", "delta_strength_5m", "delta_dominance_5m",
    "delta_current_15m", "delta_current_1h", "delta_current_4h", "delta_current_1D",
    # --- Volume (Module 3.0 General) ---
    "volume_5m", "volume_5m_lookback", "volume_15m", "volume_1h", "volume_4h", "volume_1D",
    # --- VWAP session (Module 3.0 General) ---
    "vwap_session", "vwap_session_position", "vwap_session_stretch",
    # --- Trade activity (Module 3.0 General) ---
    "trades_5m", "trades_15m", "trades_1h", "trades_4h", "trades_1D",
    # --- Aggressive trades (Module 3.0/3.1) ---
    "aggressive_whale_ratio", "aggressive_whale_dominance",
    "aggressive_rolling_5m", "aggressive_percentile_5m",
    # --- Footprint VPOC/VAH/VAL (Module 3.1 Order Flow) ---
    "footprint_vpoc_5m", "footprint_vah_5m", "footprint_val_5m", "footprint_profile_5m",
    # --- Absorption (Module 3.1 Order Flow) ---
    "absorption_active_5m", "absorption_buy_5m", "absorption_sell_5m",
    # --- Imbalance (Module 3.1 Order Flow) ---
    "imbalance_dominant_5m", "imbalance_trend_5m",
    # --- Sweep (Module 3.1 Order Flow) ---
    "sweep_detected", "sweep_score", "sweep_volume",
    # --- Trapped traders (Module 3.1 Order Flow) ---
    "trapped_longs_active_5m", "trapped_shorts_active_5m",
    # --- Level rejection (Module 3.1 Order Flow, global scalars) ---
    "level_rejection_long", "level_rejection_short", "level_rejection_watching",
    # --- VPIN toxicity (Module 3.1 Order Flow) ---
    "vpin_bucket_count", "vpin_current_bucket_fill", "vpin_imbalance",
    # --- Value area 1D / Volume Profile (Module 3.0 General) ---
    "vah_1D", "val_1D", "vpoc_1D", "value_area_state_1D",
})


@functools.lru_cache(maxsize=1)
def _fixture_replay_snapshots() -> tuple[dict, ...]:
    """Run ONE bounded replay of the canonical actor plan over the committed
    fixture day, returning the captured ``BarSnapshotActor`` snapshots.

    Reuses ``cache_verify.py``'s ``_build_parity_engine`` — the SAME
    engine/venue/actor-plan wiring ``spot_check_day_against_fresh`` uses —
    plus ``BarSnapshotActor``, the SAME snapshot-capture path already
    exercised by the Cribado spot-check. Deliberately does NOT invent a new
    engine setup.

    ``strategy_name=""`` resolves to NO strategy match (per
    ``load_strategies``'s exact-filename-match contract, an empty strategies
    dict) — mirroring how ``spot_check_day_against_fresh`` itself measures
    the CANONICAL ACTOR PLAN, independent of any one strategy's YAML.

    ``lru_cache``: this replay is the expensive part of the gate (a real
    Nautilus ``BacktestEngine`` run) — cached so multiple test methods in
    this module (the liveness assertion + any future diagnostic test) share
    ONE run instead of re-running it per test.
    """
    import pandas as pd

    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
    from backend_nautilus.backtest.cache_build_core import finalize_engine, replay_one_day
    from backend_nautilus.backtest.cache_verify import _build_parity_engine, _unique_trader_id
    from backend_nautilus.data.catalog_helpers import bars_from_df, trade_ticks_from_df

    engine, registry, instrument, strat, instrument_id, extra_actors = _build_parity_engine(
        strategy_file=str(STRATEGIES_DIR),
        strategy_name="",
        date_from=FIXTURE_DAY,
        date_to=FIXTURE_DAY,
        data_dir=DATA_DIR,
        trader_id=_unique_trader_id("RTB-LIVENESS"),
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        replay_start_ms=int(pd.Timestamp(f"{FIXTURE_DAY}T00:00:00Z").timestamp() * 1000),
        extra_actor_factory=lambda reg, iid: [BarSnapshotActor(reg, iid)],
    )
    snapper = extra_actors[0]
    try:
        agg_path = Path(DATA_DIR) / "btcusdt" / "aggTrades" / f"{FIXTURE_DAY}.parquet"
        df = pd.read_parquet(str(agg_path))
        df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
        df = df.head(MAX_TICKS).copy()

        outcome = replay_one_day(
            engine=engine,
            snapper=snapper,
            instrument=instrument,
            df=df,
            trade_ticks_from_df=trade_ticks_from_df,
            bars_from_df=bars_from_df,
        )
        if not outcome.ok:
            raise RuntimeError(f"fixture replay failed for {FIXTURE_DAY}: {outcome.error}")
        return tuple(snapper.snapshots)
    finally:
        try:
            finalize_engine(engine)
        finally:
            engine.dispose()


def assert_core_keys_alive(
    snapshots: Sequence[dict],
    core_keys: Iterable[str] = CORE_LIVENESS_KEYS,
) -> None:
    """Raise ``AssertionError`` if any *core_keys* member is missing or
    ``None`` in the LAST captured snapshot's ``values`` dict.

    This is the pure assertion helper — the actual SILENT-DEAD-KEY check.
    Kept separate from the fixture-backed test so it can be exercised
    directly (fast, data-free) by the mutation self-test below, proving the
    gate is not vacuous.
    """
    if not snapshots:
        raise AssertionError(
            "SILENT-DEAD-KEY GATE: no snapshots captured — the replay produced "
            "zero 5m bar closes, so this liveness check would be vacuous. "
            "Investigate the replay/fixture before trusting this gate."
        )
    final_values = snapshots[-1].get("values") or {}
    dead = sorted(k for k in core_keys if final_values.get(k) is None)
    if dead:
        raise AssertionError(
            "SILENT-DEAD-KEY GATE FAILED: the following CORE indicator key(s) "
            f"are None in the final snapshot (ts_event_ms="
            f"{snapshots[-1].get('ts_event_ms')}): {dead}. A CORE key going "
            "None means its producing actor silently stopped publishing — no "
            "other fidelity gate (validation_status/coverage_pct, the "
            "determinism gates, or spot_check_day_against_fresh) catches this "
            "class of bug; see this module's docstring."
        )


class TestIndicatorLiveness:
    """SILENT-DEAD-KEY aliveness gate for CORE indicator keys.

    Fixture-backed (skips cleanly on a data-free checkout, mirroring
    ``TestBacktestDeterminism`` in ``test_backtest_determinism.py``). Covers
    ONLY ``CORE_LIVENESS_KEYS`` — a curated subset of the empirically-alive
    registry keys, not every key the canonical actor plan produces. See the
    module docstring for the full measurement methodology and the
    "documented residual" note below for what is intentionally NOT covered.
    """

    pytestmark = pytest.mark.skipif(not _DATA_AVAILABLE, reason=_SKIP_REASON)

    def test_core_keys_are_alive_in_final_snapshot(self):
        snapshots = _fixture_replay_snapshots()
        assert len(snapshots) >= 1, (
            "fixture replay produced 0 snapshots — this gate would be vacuous"
        )
        assert_core_keys_alive(snapshots, CORE_LIVENESS_KEYS)


class TestAssertCoreKeysAliveNonVacuous:
    """Mutation-style self-test proving ``assert_core_keys_alive`` actually
    catches a dead key — the gate is NOT vacuous.

    Fully data-free (fabricated snapshot dicts, no actor/replay involved),
    fast. Feeds the pure helper a synthetic snapshot set where one CORE key
    has silently regressed to ``None`` (mirroring the empirical
    ``delta_ratio_5m = None`` mutation from the original audit) and asserts
    it raises — the same proof shape the constraints require: "do NOT
    actually mutate an actor" for this unit-level check.
    """

    @staticmethod
    def _fake_snapshot(values: dict) -> list[dict]:
        return [{"ts_event_ms": 0, "values": values}]

    def test_all_core_keys_alive_passes(self):
        values = {k: 1.0 for k in CORE_LIVENESS_KEYS}
        assert_core_keys_alive(self._fake_snapshot(values), CORE_LIVENESS_KEYS)  # must not raise

    def test_one_dead_core_key_raises(self):
        """The empirical mutation this gate exists to catch: a single CORE
        key silently regresses to None while every other key stays alive."""
        keys = sorted(CORE_LIVENESS_KEYS)
        dead_key = keys[0]
        values = {k: 1.0 for k in keys}
        values[dead_key] = None
        with pytest.raises(AssertionError, match="SILENT-DEAD-KEY"):
            assert_core_keys_alive(self._fake_snapshot(values), CORE_LIVENESS_KEYS)

    def test_key_entirely_absent_from_snapshot_also_raises(self):
        """A key missing from the dict altogether (not just None) must also
        be caught — ``dict.get(k)`` returns None for both cases."""
        keys = sorted(CORE_LIVENESS_KEYS)
        values = {k: 1.0 for k in keys[1:]}  # first key never even written
        with pytest.raises(AssertionError, match="SILENT-DEAD-KEY"):
            assert_core_keys_alive(self._fake_snapshot(values), CORE_LIVENESS_KEYS)

    def test_empty_snapshots_raises(self):
        with pytest.raises(AssertionError, match="SILENT-DEAD-KEY"):
            assert_core_keys_alive([], CORE_LIVENESS_KEYS)


# ---------------------------------------------------------------------------
# DOCUMENTED RESIDUAL
# ---------------------------------------------------------------------------
# This gate covers ONLY CORE_LIVENESS_KEYS (~60 hand-curated keys from
# Module 3.0 General + Module 3.1 Order Flow ONLY; NO Module 3.2 Depth keys
# — depth is SCREENING-only and legitimately None on this bounded window, so
# it is NOT liveness-guarded here) — NOT every registry key the canonical plan
# publishes (~1036 measured on the fixture). Extending coverage to the full
# alive set requires per-key expected-liveness metadata (which keys are
# legitimately warmup/feed-dependent — OI-window, funding, liq_* without
# forceOrder data, long-lookback percentiles/MAs — vs. which should always
# be alive on any bounded window) that does not exist yet anywhere in this
# codebase; ``actor_planner.py``'s validation_status/coverage_pct semantics
# are plan-mapping only and were explicitly OUT OF SCOPE for this phase (see
# module docstring). A CORE-key-only gate is a deliberate, disclosed
# first-line defense, not a claim of exhaustive liveness coverage.
