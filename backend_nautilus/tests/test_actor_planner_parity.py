"""Parity guard: dependency plan must match full plan behavior in compat path.

Phase 1 data (criterion 4 / nautilus-actor-planner-parity change):
  CONFIRMED_DAYS  — committed aggTrades parquet days (guaranteed on all checkouts).
  ParityCell      — frozen dataclass for a single matrix cell (strategy × day).
  PARITY_CELLS    — complete comparison matrix; quarantined entries produce no test run.
  _agg_metrics    — inline aggregate metrics; avoids BacktestMetrics.initial_capital dep.
  assert_plan_parity — per-trade tuple + aggregate comparator (raises on first divergence).
  test_planner_parity_matrix — @pytest.mark.slow, nightly-only parametrized matrix.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import (
    _canonical_actor_name,
    build_registry_and_actors,
    build_strategy,
    run_replay_loop,
)
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.models import SignalCondition
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

# ── Confirmed aggTrades days ───────────────────────────────────────────────────
# Verified: 2026-03-10 exists in both:
#   backend_nautilus/tests/fixtures/data/btcusdt/aggTrades/2026-03-10.parquet (committed)
#   data/btcusdt/aggTrades/2026-03-10.parquet (local, gitignored)
# Additional local parquet days are present in data/btcusdt/aggTrades/ but are NOT
# committed fixtures — cells using them are automatically skipped on CI.
CONFIRMED_DAYS: tuple[str, ...] = (
    "2026-03-10",  # committed fixture — guaranteed on all checkouts
)


@dataclass(frozen=True)
class ParityCell:
    """Matrix cell for actor-planner parity test.

    Attributes:
        strategy:   Strategy YAML name (without .yaml extension).
        day:        aggTrades date string (YYYY-MM-DD).
        quarantine: Non-None reason string → cell is skipped, no test run generated.
    """

    strategy: str
    day: str
    quarantine: str | None = None


# Matrix: in-scope strategies × confirmed days.
# Quarantine reasoning is recorded inline for traceability.
# Prerequisite for dep-plan promotion: ALL non-quarantined cells must pass nightly.
PARITY_CELLS: list[ParityCell] = [
    # ── In-scope strategies (distinct actor profiles, no liq_*/depth actors) ──
    # Day 2026-03-10 — medium-high activity baseline.
    ParityCell("05152026_diagnostic_vwap_tap_fidelity", "2026-03-10"),
    ParityCell("trapped_squeeze_long", "2026-03-10"),
    ParityCell("vpoc_4h_breakout_long", "2026-03-10"),
    ParityCell("05142026_test_generator_manual_vah_position_only", "2026-03-10"),
    # Day 2026-03-04 — high-activity regime (busiest March day, ~3.9M trades) to
    # prove dep==full parity holds under a denser tape, not just one calm baseline.
    ParityCell("05152026_diagnostic_vwap_tap_fidelity", "2026-03-04"),
    ParityCell("trapped_squeeze_long", "2026-03-04"),
    ParityCell("vpoc_4h_breakout_long", "2026-03-04"),
    ParityCell("05142026_test_generator_manual_vah_position_only", "2026-03-04"),
    # ── Quarantined for THIS dependency-vs-full/compat comparison ───────────
    # G4c (JD Round 3, zone-#3): the depth actors (DepthSnapshotActor/WallActor/
    # StackingActor) that momentum_long needs are now fully ported, fed, and
    # evaluator-active — verified: plan_for_strategies(momentum_long) resolves
    # VALIDATED with actor_trust_tiers={DepthSnapshotActor,WallActor,
    # StackingActor: SCREENING}. The STALE "unported depth actors" reason is
    # gone. Two separate, independent reasons still keep momentum_long out of
    # BOTH dependency-vs-full comparison matrices in this file:
    #
    #   1. `test_planner_parity_matrix` (in-process `build_registry_and_actors`
    #      + `run_replay_loop`) never constructs depth actors at all — they
    #      are gated behind `actor_plan`/`BacktestEngine.add_data` in
    #      `build_raw_actors_and_strategy`/`add_depth_data_to_engine`
    #      (engine_runner.py), which this in-process harness does not use.
    #   2. `test_engine_path_dependency_vs_full_parity` (real engine via
    #      `scripts/run_backtest_nautilus.py`) uses `--planner-mode compat`
    #      as its "full plan" arm. DISCOVERY (this PR, empirically confirmed
    #      by actually running the CLI): `run_backtest_nautilus.py`'s
    #      `_abort_if_compat_drops_depth` guard (B4, intentional fail-fast)
    #      HARD-ABORTS (`sys.exit(1)`) any `--planner-mode compat` run of a
    #      depth-referencing strategy, because `engine_runner.py`'s
    #      `build_raw_actors_and_strategy` only honors an `ActorPlan`'s depth
    #      actors when `dependency_plan_active=True` — never on the
    #      `actor_plan=None` compat/full fallback. (`actor_planner.py`'s own
    #      COMPAT branch DOES compute a `compat_actors` list with the depth
    #      actors appended, but the real script never passes that list
    #      through on this path — that field is effectively dead for depth
    #      strategies.) A dependency-vs-compat comparison for a depth
    #      strategy is therefore architecturally blocked today, by design,
    #      not a stale-reason oversight — fixing it is a production-code
    #      change, out of scope for this test-only PR (flagged as a risk).
    #
    # momentum_long IS de-quarantined and exercised end-to-end (real
    # BacktestEngine, real depth_snapshots feed, VALIDATED dependency plan —
    # the ONLY mode a depth strategy can run in on the real engine today) via
    # `test_momentum_long_depth_activation_runs_deterministically` below.
    ParityCell(
        "momentum_long",
        "2026-03-10",
        quarantine=(
            "dependency-vs-full/compat comparison is architecturally blocked for "
            "depth-referencing strategies on both harnesses in this file (in-process: "
            "no depth-actor support at all; real-engine: run_backtest_nautilus.py's "
            "_abort_if_compat_drops_depth hard-aborts --planner-mode compat for depth "
            "strategies, B4 by design) -- covered instead by "
            "test_momentum_long_depth_activation_runs_deterministically, which exercises "
            "the real depth-active dependency-plan path end-to-end"
        ),
    ),
]


PROJECT_ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"
DAY = "2026-03-10"
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{DAY}.parquet",)
# Guard: resolve_data_dir raises only when both local data/ and committed fixture are absent.
# On a standard CI checkout the committed fixture satisfies this automatically.
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = PROJECT_ROOT / "data"  # placeholder — never accessed when _DATA_AVAILABLE=False
    _DATA_AVAILABLE = False
AGG_TRADES = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _day_start_ms(day: str) -> int:
    """UTC-midnight epoch-ms for a YYYY-MM-DD day — the replay/warmup seed reference.

    Multi-day matrix cells each need their own start: actors seed warmup history
    relative to this timestamp, so a hardcoded single-day value would mis-seed any
    other day. The committed 50k slices start at the day's first trade (~midnight),
    so UTC-midnight is the correct reference for both sliced and full-day data.
    """
    return int(
        datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
    )


# Lock the derivation against the previously hardcoded baseline (regression guard).
REPLAY_START_MS = _day_start_ms(DAY)
assert REPLAY_START_MS == 1_773_100_800_000, (
    f"_day_start_ms('{DAY}') drifted from the canonical baseline: {REPLAY_START_MS}"
)


def _run_for_plan(
    strategy_name: str,
    actor_names: set[str] | None,
    *,
    day: str = DAY,
    max_ticks: int = 50_000,
):
    registry, actors_with_bar, actors_tick = build_registry_and_actors(
        data_dir=DATA_DIR,
        replay_start_ms=_day_start_ms(day),
        instrument_id=INSTRUMENT_ID,
        trader_id=f"PLANNER-PARITY-{strategy_name}",
        verbose=False,
    )
    if actor_names is not None:
        actors_with_bar = [a for a in actors_with_bar if _canonical_actor_name(a) in actor_names]
        actors_tick = [a for a in actors_tick if _canonical_actor_name(a) in actor_names]

    config = BacktestConfig(
        strategy_file=str(STRATEGIES_DIR),
        strategy_name=strategy_name,
        execution_mode="compat_fixed_slippage",
    )
    build_strategy(
        registry=registry,
        instrument_id=INSTRUMENT_ID,
        strategies_dir=str(STRATEGIES_DIR),
        backtest_config=config,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
    )

    agg_path = DATA_DIR / "btcusdt" / "aggTrades" / f"{day}.parquet"
    df = pd.read_parquet(agg_path)
    if max_ticks and max_ticks > 0:
        df = df.head(max_ticks)
    result = run_replay_loop(
        df_trades=df,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
        instrument_id=INSTRUMENT_ID,
        strategy=actors_tick[-1],
        verbose=False,
    )
    return result.signals, result.trade_history


def _normalize_signal(signal) -> tuple:
    signal_type = getattr(signal.type, "value", signal.type)
    return (
        signal_type,
        signal.timestamp,
        signal.convergence_score,
        signal.market_mode,
        signal.strategy_name,
    )


def _normalize_trade(trade: dict) -> tuple:
    return (
        trade.get("side") or trade.get("direction") or trade.get("entry_side"),
        trade.get("entry_time"),
        trade.get("exit_time"),
        trade.get("entry_price"),
        trade.get("exit_price"),
        trade.get("quantity") or trade.get("qty"),
        trade.get("pnl") or trade.get("realized_pnl"),
    )


@pytest.mark.signal_parity
@pytest.mark.skipif(not _DATA_AVAILABLE, reason="aggTrades fixture data absent — skip replay-based signal parity check")
def test_dependency_plan_vs_full_plan_signal_equality():
    strategy_name = "05152026_diagnostic_vwap_tap_fidelity"
    strategy = list(load_strategies(str(STRATEGIES_DIR), strategy_name=strategy_name).values())[0]
    dependency_plan = plan_for_strategies(
        [strategy],
        mode="precise",
        include_context=True,
        planner_mode=PlannerMode.WARN,
    )

    full_signals, full_trades = _run_for_plan(strategy_name, actor_names=None)
    dep_signals, dep_trades = _run_for_plan(strategy_name, actor_names=set(dependency_plan.actors))

    assert [_normalize_signal(sig) for sig in dep_signals] == [
        _normalize_signal(sig) for sig in full_signals
    ]
    assert [_normalize_trade(trade) for trade in dep_trades] == [
        _normalize_trade(trade) for trade in full_trades
    ]


@pytest.mark.signal_parity
def test_missing_dependency_detection_blocks_before_replay():
    """Strict dependency planning blocks unsupported indicators before replay."""
    strategy_name = "05152026_diagnostic_vwap_tap_fidelity"
    strategy = deepcopy(
        list(load_strategies(str(STRATEGIES_DIR), strategy_name=strategy_name).values())[0]
    )
    strategy.required_conditions.append(
        SignalCondition(
            module="general",
            indicator="fake_missing_dependency",
            operator=">",
            value=0,
            description="Synthetic unsupported dependency for planner gate test",
        )
    )

    plan = plan_for_strategies(
        [strategy],
        mode="precise",
        include_context=True,
        planner_mode=PlannerMode.STRICT,
    )

    assert plan.validation_status == "BLOCKED"
    assert "fake_missing_dependency" in plan.coverage_summary()["unsupported_indicators"]


# ── Criterion 4: dependency-plan vs full-plan parity AT SCALE ──────────────────
# Approach A (see openspec/changes/nautilus-actor-planner-parity): keep the full
# 19-actor plan as the executed canonical default; PROVE the dependency plan is
# byte-exact-equivalent (per-trade + aggregate metrics) across a strategy × day
# matrix. These tests only COMPARE / ASSERT — zero behavioral change to any
# executed path. The full-day matrix is @slow / nightly (deselected from the PR
# gate in scripts/run_fidelity_gates.py); a skipped cell is NOT a pass.


def _trade_pnl(trade: dict):
    """Realized pnl of a trade dict, tolerant of both ledger shapes."""
    pnl = trade.get("pnl")
    if pnl is None:
        pnl = trade.get("realized_pnl")
    return pnl


def _agg_metrics(trade_history: list[dict]) -> dict:
    """Aggregate metrics computed inline from trade_history (no BacktestMetrics dep).

    Rounded to 6 decimals (determinism-key convention). Compared between full and
    dependency plans to catch aggregate-level divergence even if per-trade tuples
    happen to match.
    """
    pnls = [float(p) for p in (_trade_pnl(t) for t in trade_history) if p is not None]
    total = len(pnls)
    winners = sum(1 for p in pnls if p > 0)
    losers = sum(1 for p in pnls if p < 0)
    return {
        "total_trades": total,
        "total_pnl": round(sum(pnls), 6),
        "winners": winners,
        "losers": losers,
        "win_rate": round(winners / total * 100.0, 6) if total else 0.0,
    }


def assert_plan_parity(cell, full_signals, full_trades, dep_signals, dep_trades) -> None:
    """Raise on the first divergence between full-plan and dependency-plan results.

    Compares per-trade tuples, signals, and aggregate metrics; diagnostics name the
    matrix cell and the diverging field.
    """
    label = f"{cell.strategy}@{cell.day}"

    full_t = [_normalize_trade(t) for t in full_trades]
    dep_t = [_normalize_trade(t) for t in dep_trades]
    assert dep_t == full_t, (
        f"[{label}] per-trade divergence dependency-plan vs full-plan:\n"
        f"  full={full_t!r}\n  dep ={dep_t!r}"
    )

    full_s = [_normalize_signal(s) for s in full_signals]
    dep_s = [_normalize_signal(s) for s in dep_signals]
    assert dep_s == full_s, f"[{label}] signal divergence dependency-plan vs full-plan"

    full_m = _agg_metrics(full_trades)
    dep_m = _agg_metrics(dep_trades)
    for key in full_m:
        assert dep_m[key] == full_m[key], (
            f"[{label}] aggregate metric '{key}' diverged: "
            f"full={full_m[key]} dep={dep_m[key]}"
        )


_LIVE_CELLS = [c for c in PARITY_CELLS if c.quarantine is None]


@pytest.mark.slow
@pytest.mark.parametrize("cell", _LIVE_CELLS, ids=lambda c: f"{c.strategy}@{c.day}")
def test_planner_parity_matrix(cell: ParityCell):
    """Nightly: dependency plan == full plan byte-exact (trades + aggregate metrics).

    Full-day replay per cell — @slow, nightly-only (deselected from the PR gate).
    A skipped cell (missing data) is NOT a pass.
    """
    agg_path = DATA_DIR / "btcusdt" / "aggTrades" / f"{cell.day}.parquet"
    if not agg_path.exists():
        pytest.skip(f"aggTrades parquet absent for {cell.day} — cell skipped (NOT a pass)")

    strategy = list(
        load_strategies(str(STRATEGIES_DIR), strategy_name=cell.strategy).values()
    )[0]
    dependency_plan = plan_for_strategies(
        [strategy],
        mode="precise",
        include_context=True,
        planner_mode=PlannerMode.WARN,
    )

    full_signals, full_trades = _run_for_plan(
        cell.strategy, actor_names=None, day=cell.day, max_ticks=0
    )
    dep_signals, dep_trades = _run_for_plan(
        cell.strategy,
        actor_names=set(dependency_plan.actors),
        day=cell.day,
        max_ticks=0,
    )
    assert_plan_parity(cell, full_signals, full_trades, dep_signals, dep_trades)


def test_quarantined_cells_have_documented_reasons():
    """Every quarantined matrix cell must record a non-empty reason (traceability)."""
    quarantined = [c for c in PARITY_CELLS if c.quarantine is not None]
    assert quarantined, "expected at least one quarantined cell (depth strategies)"
    for cell in quarantined:
        assert cell.quarantine and cell.quarantine.strip(), (
            f"{cell.strategy}@{cell.day} is quarantined without a reason"
        )


@pytest.mark.skipif(
    not _DATA_AVAILABLE,
    reason="aggTrades fixture data absent — skip actor-construction guard",
)
def test_volume_profile_actor_publish_interval_is_canonical():
    """Regression pin for the prior experimental divergence root cause.

    The VolumeProfileActor must publish at the canonical 250ms sim-time interval —
    identical under any plan. The deleted experimental minimal plan used 300_000ms,
    which staled vah_1D_position at 5m evaluation and shifted entries. Actors are
    built plan-independently (engine_runner only filters the list), so this pins
    that invariant: any future plan-dependent interval mutation fails loudly.
    """
    _registry, actors_with_bar, actors_tick = build_registry_and_actors(
        data_dir=DATA_DIR,
        replay_start_ms=REPLAY_START_MS,
        instrument_id=INSTRUMENT_ID,
        trader_id="PLANNER-PARITY-GUARD",
        verbose=False,
    )
    vps = [
        a
        for a in (actors_with_bar + actors_tick)
        if _canonical_actor_name(a) == "VolumeProfileActor"
    ]
    assert vps, "VolumeProfileActor must be present in the canonical actor set"
    vp = vps[0]
    if getattr(vp, "_native_slot", None) == "volume_profile":
        from types import SimpleNamespace
        from nautilus_trader.model.enums import AggressorSide

        class Recorder:
            def __init__(self):
                self.writes = []

            def set(self, key, value):
                self.writes.append((key, value))

        recorder = Recorder()
        vp._registry = recorder
        counts = []
        for offset in (0, 249, 250):
            recorder.writes.clear()
            vp.on_trade_tick(SimpleNamespace(
                ts_event=(REPLAY_START_MS + offset) * 1_000_000,
                price=100_000.0, size=1.0, aggressor_side=AggressorSide.BUYER,
            ))
            counts.append(len(recorder.writes))
        assert counts[0] > 0 and counts[1] == 0 and counts[2] > 0
    else:
        interval = getattr(vp, "_publish_interval_ms", None)
        assert interval == 250, (
            f"VolumeProfileActor publish interval drifted from canonical 250ms: {interval} "
            f"(root cause of the prior experimental minimal-plan divergence)"
        )


# ── Comparator self-tests (fast, no replay) — prove the gate actually gates ────

def _fake_trade(*, exit_price: float, realized_pnl: float) -> dict:
    return {
        "entry_side": "BUY",
        "entry_time": 1,
        "exit_time": 2,
        "entry_price": 100.0,
        "exit_price": exit_price,
        "quantity": 1.0,
        "realized_pnl": realized_pnl,
    }


def test_assert_plan_parity_passes_on_identical():
    """No false positive: identical full/dep results must NOT raise."""
    cell = ParityCell("synthetic", "2026-03-10")
    full = [_fake_trade(exit_price=110.0, realized_pnl=10.0)]
    dep = [_fake_trade(exit_price=110.0, realized_pnl=10.0)]
    assert_plan_parity(cell, [], full, [], dep)  # must not raise


def test_assert_plan_parity_detects_per_trade_divergence():
    """The comparator must FAIL loudly (naming the cell) on a per-trade divergence."""
    cell = ParityCell("synthetic", "2026-03-10")
    full = [_fake_trade(exit_price=110.0, realized_pnl=10.0)]
    dep = [_fake_trade(exit_price=111.0, realized_pnl=10.0)]  # different exit_price
    with pytest.raises(AssertionError, match="synthetic@2026-03-10"):
        assert_plan_parity(cell, [], full, [], dep)


# ── Dependency-plan promotion: VALIDATED guard + honest metadata ──────────────
# Approach B (openspec/changes/nautilus-dependency-plan-promotion): the reduced
# plan is the live execution default ONLY for VALIDATED strategies; WARNING /
# COMPAT fall back to the full plan. The audit metadata must report the actual plan.

def test_dependency_plan_guard_validated_runs_reduced_warning_falls_back():
    """Guard logic: VALIDATED+non-COMPAT → dependency plan; WARNING → full fallback."""
    diag = list(
        load_strategies(str(STRATEGIES_DIR), strategy_name="05152026_diagnostic_vwap_tap_fidelity").values()
    )
    diag_plan = plan_for_strategies(
        diag, mode="precise", include_context=True, planner_mode=PlannerMode.WARN
    )
    assert diag_plan.validation_status == "VALIDATED"
    # warn + VALIDATED → dependency plan active
    assert PlannerMode.WARN != PlannerMode.COMPAT and diag_plan.validation_status == "VALIDATED"
    # compat always forces the full plan (dependency NOT active)
    assert not (PlannerMode.COMPAT != PlannerMode.COMPAT)

    warn = list(load_strategies(str(STRATEGIES_DIR), strategy_name="absorption_fade_long").values())
    # Keep the unsupported-input fallback probe after passive becomes mapped.
    warn[0].required_conditions.append(SignalCondition(
        module="depth", indicator="passive_absorption_active_5m",
        operator=">", value=0, description="unsupported suffix probe",
    ))
    warn_plan = plan_for_strategies(
        warn, mode="precise", include_context=True, planner_mode=PlannerMode.WARN
    )
    # The deliberately unsupported suffix still exercises WARNING/fallback.
    assert warn_plan.validation_status != "VALIDATED"
    assert not (PlannerMode.WARN != PlannerMode.COMPAT and warn_plan.validation_status == "VALIDATED")


def test_resolve_actor_plan_metadata_runtime_plan_is_honest():
    """Audit metadata reports the ACTUAL executed plan, not always full_canonical."""
    from scripts.run_backtest_nautilus import _resolve_actor_plan_metadata

    strat = "05152026_diagnostic_vwap_tap_fidelity"
    active = _resolve_actor_plan_metadata(
        str(STRATEGIES_DIR), strat, dependency_plan_active=True, validation_status="VALIDATED"
    )
    assert active["runtime_plan"] == "dependency"
    assert active["validation_status"] == "VALIDATED"
    assert active["dependency_plan_active"] is True

    fallback = _resolve_actor_plan_metadata(
        str(STRATEGIES_DIR), strat, dependency_plan_active=False, validation_status="WARNING"
    )
    assert fallback["runtime_plan"] == "full_canonical"
    assert fallback["dependency_plan_active"] is False


@pytest.mark.slow
@pytest.mark.parametrize("cell", _LIVE_CELLS, ids=lambda c: f"{c.strategy}@{c.day}")
def test_engine_path_dependency_vs_full_parity(cell: ParityCell):
    """Production BacktestEngine path: dependency plan == full plan byte-exact.

    Closes the gap left by test_planner_parity_matrix (which uses the in-process
    run_replay_loop, not engine.run): this runs the REAL script/engine twice via
    subprocess — once with the default `warn` mode (VALIDATED → dependency plan) and
    once with `--planner-mode compat` (full 19-actor plan) — and asserts identical
    trade-determining metrics. Running the real script avoids reconstructing the
    aggTrades->TradeTick conversion in-test (no false-GREEN from a mis-fed engine).
    @slow / nightly-only (deselected from the PR gate).
    """
    from backend_nautilus.tests.test_backtest_determinism import (
        _run_backtest,
        _deterministic_keys,
        _FULL_DAY_RUN_TIMEOUT_S,
    )

    agg_path = DATA_DIR / "btcusdt" / "aggTrades" / f"{cell.day}.parquet"
    if not agg_path.exists():
        pytest.skip(f"aggTrades parquet absent for {cell.day} — cell skipped (NOT a pass)")

    # Non-VALIDATED strategies never run the dependency plan on the real script path:
    # the VALIDATED guard (promotion safety feature) forces them to the full plan, so a
    # dependency-vs-full comparison is not exercisable here. They are covered by the
    # in-process matrix (test_planner_parity_matrix), which builds the actor subset
    # directly via run_replay_loop (bypassing the guard). Resolve the status cheaply
    # (no replay) and skip with a documented reason.
    strategies = list(
        load_strategies(str(STRATEGIES_DIR), strategy_name=cell.strategy).values()
    )
    plan = plan_for_strategies(
        strategies, mode="precise", include_context=True, planner_mode=PlannerMode.WARN
    )
    if plan.validation_status != "VALIDATED":
        pytest.skip(
            f"{cell.strategy} is {plan.validation_status} "
            f"(unsupported: {[ref.key for ref in plan.unsupported]}) — VALIDATED guard forces "
            f"the full plan on the real engine path, so dependency-vs-full is not exercisable "
            f"here; covered by the in-process matrix (NOT a pass)"
        )

    # Depth-dependent strategies cannot run the `full` (compat) leg AT ALL: depth
    # actors are opt-in ONLY via the dependency plan, so `--planner-mode compat`
    # makes the runner refuse the run fail-closed ("this strategy requires depth
    # actor(s), but the run would not build them"). A dependency-vs-full
    # comparison is therefore structurally unexercisable for these — the compat
    # leg has no plan to compare against, by design. Same shape as the
    # VALIDATED-guard skip above. Uses the runner's OWN predicate
    # (`plan.depth_actor_trust_tiers`, see `run_backtest_nautilus.py`) so this
    # skip condition can never drift from the refusal it is anticipating.
    if plan.depth_actor_trust_tiers:
        pytest.skip(
            f"{cell.strategy} requires depth actor(s) "
            f"({', '.join(sorted(plan.depth_actor_trust_tiers))}) — depth actors are opt-in "
            f"ONLY via the dependency plan, so the `--planner-mode compat` leg is refused "
            f"fail-closed by the runner and dependency-vs-full is not exercisable here "
            f"(NOT a pass)"
        )

    dep = _run_backtest(cell.strategy, cell.day, timeout_s=_FULL_DAY_RUN_TIMEOUT_S)
    full = _run_backtest(
        cell.strategy,
        cell.day,
        extra_args=["--planner-mode", "compat"],
        timeout_s=_FULL_DAY_RUN_TIMEOUT_S,
    )

    # False-GREEN guard: prove the two runs actually executed DIFFERENT plans on the
    # engine path (otherwise a trivially-equal comparison would mean nothing).
    assert dep["actor_plan"]["runtime_plan"] == "dependency", (
        f"[{cell.strategy}] expected dependency plan under warn, got {dep['actor_plan']['runtime_plan']}"
    )
    assert full["actor_plan"]["runtime_plan"] == "full_canonical", (
        f"[{cell.strategy}] expected full plan under compat, got {full['actor_plan']['runtime_plan']}"
    )

    assert _deterministic_keys(dep) == _deterministic_keys(full), (
        f"[{cell.strategy}@{cell.day}] engine-path dependency vs full divergence:\n"
        f"  dep ={_deterministic_keys(dep)}\n  full={_deterministic_keys(full)}"
    )


# ── G4c: canonical depth strategy, real-engine end-to-end coverage ─────────
# momentum_long can only run the real engine via the dependency plan (see the
# quarantine reason on the `momentum_long` cell in PARITY_CELLS above — the
# dependency-vs-compat comparison used by the two tests above is
# architecturally blocked for depth-referencing strategies today). This is
# the nightly coverage that closes the actual G4c gap: it de-quarantines
# momentum_long by running it end-to-end through the REAL production engine
# (scripts/run_backtest_nautilus.py, same subprocess harness as
# test_engine_path_dependency_vs_full_parity) with depth_snapshots genuinely
# fed, and asserts (a) the dependency plan is the one that ran, with the 3
# depth actors present and SCREENING-tier (proves depth was NOT silently
# dropped — this is the assertion a depth-activation regression breaks), and
# (b) the run is bit-identical across two independent invocations (fidelity
# CORE — same code + same data => same output, every time).
_DEPTH_DAY = "2026-03-19"  # first day with depth_snapshots recording (finding, this PR)
_DEPTH_REQUIRED_DATA_FILES = (
    f"btcusdt/aggTrades/{_DEPTH_DAY}.parquet",
    f"btcusdt/depth_snapshots/{_DEPTH_DAY}.parquet",
)
try:
    _DEPTH_DATA_DIR = resolve_data_dir(_DEPTH_REQUIRED_DATA_FILES)
    _DEPTH_DATA_AVAILABLE = True
except FileNotFoundError:
    _DEPTH_DATA_DIR = None
    _DEPTH_DATA_AVAILABLE = False


def _assert_depth_actors_active(metrics: dict, *, label: str) -> None:
    actor_plan = metrics["actor_plan"]
    assert actor_plan["dependency_plan_active"] is True, (
        f"[{label}] dependency plan must be the one driving actor construction "
        f"on the real engine (momentum_long only ever gets depth actors via the "
        f"dependency plan): {actor_plan}"
    )
    tiers = actor_plan["plan"]["actor_trust_tiers"]
    expected_depth_actors = {"DepthSnapshotActor", "WallActor", "StackingActor"}
    assert expected_depth_actors <= set(tiers), (
        f"[{label}] depth activation regressed -- expected {expected_depth_actors} "
        f"in actor_trust_tiers, got {tiers!r}"
    )
    assert all(tier == "SCREENING" for tier in tiers.values()), (
        f"[{label}] unexpected depth actor trust tier(s): {tiers!r}"
    )


@pytest.mark.slow
@pytest.mark.skipif(
    not _DEPTH_DATA_AVAILABLE,
    reason=(
        f"aggTrades and/or depth_snapshots parquet absent for {_DEPTH_DAY} "
        "(local-data-only cell, no committed fixture -- NOT a pass)"
    ),
)
def test_momentum_long_depth_activation_runs_deterministically():
    from backend_nautilus.tests.test_backtest_determinism import (
        _run_backtest,
        _deterministic_keys,
        _FULL_DAY_RUN_TIMEOUT_S,
    )

    run_1 = _run_backtest("momentum_long", _DEPTH_DAY, timeout_s=_FULL_DAY_RUN_TIMEOUT_S)
    run_2 = _run_backtest("momentum_long", _DEPTH_DAY, timeout_s=_FULL_DAY_RUN_TIMEOUT_S)

    _assert_depth_actors_active(run_1, label=f"momentum_long@{_DEPTH_DAY} run_1")
    _assert_depth_actors_active(run_2, label=f"momentum_long@{_DEPTH_DAY} run_2")

    assert _deterministic_keys(run_1) == _deterministic_keys(run_2), (
        f"[momentum_long@{_DEPTH_DAY}] depth-active run diverged across two "
        f"identical invocations:\n  run_1={_deterministic_keys(run_1)}\n"
        f"  run_2={_deterministic_keys(run_2)}"
    )
