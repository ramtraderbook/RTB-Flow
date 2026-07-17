"""G2 — signal-level parity guard for evaluator-lane bugs (like G1).

``spot_check_day_against_fresh`` (snapshot-vs-snapshot) is structurally
BLIND to bugs that live in the per-strategy evaluator lane
(``nautilus_cache_evaluator._feed_snapshot``) — see the G4 note in
``cache_verify.py``'s module docstring. This test exercises G1's EXACT
failure mode (stale None carryover across snapshots in the per-strategy
registry) end-to-end through the REAL production code path
(``_build_strategy_context`` + ``_feed_snapshot`` + ``TriggerEvaluator`` +
``YAMLSignalStrategy._evaluate``), driving a strategy whose required
conditions are specifically crafted to fire a FALSE-POSITIVE entry if (and
only if) a stale non-None value survives a value->None transition.

No fixture parquet is required for this test — it feeds two synthetic
registry snapshots directly, deterministically reproducing the exact
sequence a real cache-eval replay would drive `_feed_snapshot` with. This
is the "deterministic integration test" fallback path per spec (no
fixture-parquet dependency), and it must pass ONLY after the G1 fix in
``nautilus_cache_evaluator.py`` lands.

If real aggTrades fixture data is available (checked at collection time),
this module ALSO runs a best-effort real-cache-vs-fresh-replay comparison
via ``cache_verify.compare_entry_times`` as an additional (non-exclusive)
signal-parity check on real data.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend_nautilus.backtest.nautilus_cache_evaluator import (
    _build_strategy_context,
    _feed_snapshot,
)

_STRATEGY_YAML = """\
name: "g1_synthetic_stale_none_probe"
version: "2.0"
description: >
  G2/G1 synthetic canary — crafted so a stale (non-cleared) cvd_divergence_5m
  value would fire a false-positive LONG entry on the second snapshot. Not a
  real trading strategy — test fixture only.
direction: "LONG"
enabled: true

allowed_market_modes:
  - RANGE
  - TRANSITION
  - TRENDING_BULLISH
  - TRENDING_BEARISH

cooldown_seconds: 0
max_daily_trades: 100

required_conditions:
  - module: "orderflow"
    indicator: "cvd_divergence"
    timeframe: "5m"
    operator: "=="
    value: "BULLISH"
    description: "cvd_divergence_5m_bullish"

  - module: "orderflow"
    indicator: "delta_ratio"
    timeframe: "5m"
    operator: ">"
    value: 0.55
    description: "delta_ratio_5m_buyer_dominant"

stop_loss:
  type: "fixed_pct"
  value: 0.8

take_profit:
  type: "rr_ratio"
  value: 2.0

position_size:
  sizing_mode: fixed
  base_pct: 20.0
  max_pct: 20.0

exit_config:
  context_invalidation: true
  max_hold_seconds: 3600
"""


@pytest.fixture
def synthetic_strategies_dir(tmp_path: Path) -> Path:
    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir()
    (strategies_dir / "g1_synthetic_stale_none_probe.yaml").write_text(
        _STRATEGY_YAML, encoding="utf-8"
    )
    return strategies_dir


def test_g1_stale_none_would_diverge_cache_signal_from_fresh_replay(synthetic_strategies_dir):
    """The canonical G1 failure mode, driven end-to-end through the real
    cache-eval code path (_build_strategy_context + _feed_snapshot +
    TriggerEvaluator + YAMLSignalStrategy._evaluate).

    S1 (ts1): cvd_divergence_5m="BULLISH" but delta_ratio_5m=0.30 (required
              condition #2 FALSE) -> must NOT fire (HOLD). This is the step
              that poisons the registry with a non-None value pre-fix.
    S2 (ts2): cvd_divergence_5m=None (the true replay state at ts2 — no
              divergence anymore) and delta_ratio_5m=0.90 (condition #2 now
              TRUE). The FRESH REPLAY ground truth at ts2 is HOLD, because
              cond #1 is false (None != "BULLISH"). Before the G1 fix, the
              cache lane's registry stayed frozen at "BULLISH" from S1 and
              would fire a false-positive LONG here — a cache-only signal
              the fresh replay never produces (the exact parity violation
              G2 exists to catch).
    """
    ctx = _build_strategy_context(
        strategy_name="g1_synthetic_stale_none_probe",
        strategies_dir=str(synthetic_strategies_dir),
        date_from="2026-03-10",
        date_to="2026-03-10",
        # Large enough capital/leverage that the entry notional clears the
        # instrument's min_notional guard — otherwise a refused entry never
        # reaches `self.signals.append(sig)` and the assertion below would
        # trivially pass regardless of whether the G1 bug is present.
        initial_capital=5_000.0,
        leverage=10,
    )

    snapshot_1 = {
        "ohlcv_close": 50_000.0,
        "cvd_divergence_5m": "BULLISH",
        "delta_ratio_5m": 0.30,
    }
    _feed_snapshot(ctx, snapshot_1, ts_event_ms=1_710_028_800_000)
    assert len(ctx.strategy.signals) == 0, (
        "S1 must not fire: required condition #2 (delta_ratio_5m > 0.55) is "
        "false at S1 (0.30)"
    )

    snapshot_2 = {
        "ohlcv_close": 50_010.0,
        "cvd_divergence_5m": None,
        "delta_ratio_5m": 0.90,
    }
    _feed_snapshot(ctx, snapshot_2, ts_event_ms=1_710_029_100_000)

    assert len(ctx.strategy.signals) == 0, (
        "SIGNAL PARITY VIOLATION (G1 regression): the cache-eval lane fired "
        "a LONG entry at S2 driven by a STALE cvd_divergence_5m='BULLISH' "
        "carried over from S1. A fresh replay at ts2 would see "
        "cvd_divergence_5m=None (required condition #1 false) and correctly "
        "stay HOLD. This is the exact cache-vs-replay divergence the G2 "
        "signal-parity guard exists to catch."
    )


class TestRealDataSignalParity:
    """Best-effort real-data companion check via compare_entry_times.

    Uses the committed CI fixture data (backend_nautilus/tests/fixtures/data)
    when local data/ is unavailable, via resolve_data_dir(). Skips (with a
    clear reason) only if NEITHER local nor fixture data covers the
    requested day/strategy — the synthetic test above still runs
    unconditionally and is the primary G2 guard.
    """

    def test_cache_vs_fresh_replay_entry_times_match_for_a_real_canary_strategy(self, tmp_path):
        from backend_nautilus.backtest.cache_verify import compare_entry_times
        from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
        from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

        try:
            data_dir = resolve_data_dir(["btcusdt/aggTrades/2026-03-10.parquet"])
        except FileNotFoundError as ex:
            pytest.skip(f"No real or fixture aggTrades data for 2026-03-10: {ex}")

        strategy_name = "05152026_diagnostic_vwap_tap_fidelity"
        strategies_dir = Path(str(Path(__file__).resolve().parents[2] / "backend" / "signals" / "strategies"))
        if not (strategies_dir / f"{strategy_name}.yaml").exists():
            pytest.skip(f"Canary strategy file not found: {strategy_name}.yaml")

        cache_dir = tmp_path / "nautilus_cache"
        cached_days, _, _ = build_nautilus_cache(
            date_from="2026-03-10",
            date_to="2026-03-10",
            symbol="btcusdt",
            data_dir=data_dir,
            cache_dir=cache_dir,
            strategy_name=strategy_name,
            strategies_dir=str(strategies_dir),
            chunk_days=1,
            warmup_days=0,
            force=True,
            verbose=False,
        )
        if cached_days == 0:
            pytest.skip("Cache build produced 0 cached days (data gap) — cannot run comparison")

        result = compare_entry_times(
            strategy_name,
            date_from="2026-03-10",
            date_to="2026-03-10",
            cache_dir=cache_dir,
            data_dir=data_dir,
            strategies_dir=str(strategies_dir),
        )

        # JD-A-005: this real-data companion check would pass VACUOUSLY if both
        # lanes produce zero entries (result.matches is trivially True for two
        # empty lists) — that tells us nothing about parity. Surface the entry
        # count so a silent zero-entry canary is visible in test output; the
        # synthetic test above remains the real (non-vacuous) G2 guard.
        print(
            f"\n[G2 real-data canary] {strategy_name}: "
            f"cache_entry_times={len(result.cache_entry_times_ms)} "
            f"fresh_entry_times={len(result.fresh_entry_times_ms)}"
        )

        assert result.matches, (
            f"Signal parity violation for {strategy_name}: "
            f"only_in_cache={result.only_in_cache} only_in_fresh={result.only_in_fresh}"
        )
