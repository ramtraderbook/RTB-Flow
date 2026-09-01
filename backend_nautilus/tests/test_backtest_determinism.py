"""Determinism tests for the Nautilus backtester.

Same config + same data → bit-exact same trades and metrics.
This is the iron law of RTB-Flow fidelity (ported from backend/tests/test_backtest_determinism.py).
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir


PROJECT_ROOT = Path(__file__).resolve().parents[2]
NAUTILUS_ROOT = Path(
    os.environ.get("RTB_NAUTILUS_ROOT", str(PROJECT_ROOT.parent / "RTB-Flow-nautilus"))
)
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"

# Both committed fixture days are required so the cross-day determinism test
# (which spans 2026-03-04 .. 2026-03-10) can run on a data-free checkout, not
# just the single-day tests. resolve_data_dir() prefers local data/ and falls
# back to the committed fixture under tests/fixtures/data/ (see sibling file
# test_no_wall_clock_backtest_paths.py for the same pattern). It raises
# FileNotFoundError only when NEITHER candidate has all required files —
# guard that into a clean skip instead of a collection/run error.
REQUIRED_DATA_FILES = (
    "btcusdt/aggTrades/2026-03-10.parquet",
    "btcusdt/aggTrades/2026-03-04.parquet",
)
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = PROJECT_ROOT / "data"  # placeholder — never accessed when _DATA_AVAILABLE=False
    _DATA_AVAILABLE = False
_SKIP_REASON = "aggTrades fixture data absent — no local data/ and no committed fixture found"

DIAGNOSTIC_STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"

# A bounded run is fast; a full-day native replay is slow BY DESIGN — it is the
# Lane B validation path (millions of aggTrade ticks → real SimulatedExchange
# fills), not the cached screening lane. Give the full-day determinism gate a
# generous per-run subprocess budget so it asserts bit-exact reproducibility
# without spurious TimeoutExpired failures that masquerade as determinism breaks.
_BOUNDED_RUN_TIMEOUT_S = 300
_FULL_DAY_RUN_TIMEOUT_S = 1800


def _run_backtest_with_stdout(
    strategy: str,
    date: str,
    date_to: str | None = None,
    *,
    max_ticks: int = 0,
    execution_mode: str = "compat_fixed_slippage",
    extra_args: list[str] | None = None,
    timeout_s: int = _BOUNDED_RUN_TIMEOUT_S,
) -> tuple[dict, str]:
    """Run a single backtest and return (metrics.json, stdout)."""
    args = [
        "--strategy", strategy,
        "--from", date,
        "--to", date_to or date,
        "--planner-mode", "warn",
        "--data-dir", str(DATA_DIR),
    ]
    if max_ticks > 0:
        args.extend(["--max-ticks", str(max_ticks)])
    if execution_mode != "compat_fixed_slippage":
        args.extend(["--execution-mode", execution_mode])
    if extra_args:
        args.extend(extra_args)

    with tempfile.TemporaryDirectory() as tmpdir:
        args.extend(["--output", tmpdir])
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(NAUTILUS_ROOT), str(PROJECT_ROOT)])
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py")] + args,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            cwd=str(PROJECT_ROOT),
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"Backtest failed with exit code {result.returncode}\n"
                f"STDERR: {result.stderr[:2000]}"
            )

        metrics_path = Path(tmpdir) / "metrics.json"
        if not metrics_path.exists():
            raise RuntimeError(f"metrics.json not found in {tmpdir}. STDOUT: {result.stdout[:2000]}")
        return json.loads(metrics_path.read_text()), result.stdout


def _run_backtest(
    strategy: str,
    date: str,
    date_to: str | None = None,
    *,
    max_ticks: int = 0,
    execution_mode: str = "compat_fixed_slippage",
    extra_args: list[str] | None = None,
    timeout_s: int = _BOUNDED_RUN_TIMEOUT_S,
) -> dict:
    """Run a single backtest and return parsed metrics.json."""
    args = [
        "--strategy", strategy,
        "--from", date,
        "--to", date_to or date,
        "--planner-mode", "warn",
        "--data-dir", str(DATA_DIR),
    ]
    if max_ticks > 0:
        args.extend(["--max-ticks", str(max_ticks)])
    if execution_mode != "compat_fixed_slippage":
        args.extend(["--execution-mode", execution_mode])
    if extra_args:
        args.extend(extra_args)

    with tempfile.TemporaryDirectory() as tmpdir:
        args.extend(["--output", tmpdir])
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(NAUTILUS_ROOT), str(PROJECT_ROOT)])
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py")] + args,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            cwd=str(PROJECT_ROOT),
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"Backtest failed with exit code {result.returncode}\n"
                f"STDERR: {result.stderr[:2000]}"
            )

        metrics_path = Path(tmpdir) / "metrics.json"
        if not metrics_path.exists():
            raise RuntimeError(f"metrics.json not found in {tmpdir}. STDOUT: {result.stdout[:2000]}")
        return json.loads(metrics_path.read_text())


def _run_backtest_full(
    strategy: str,
    date: str,
    date_to: str | None = None,
    *,
    max_ticks: int = 0,
    execution_mode: str = "compat_fixed_slippage",
    extra_args: list[str] | None = None,
    timeout_s: int = _BOUNDED_RUN_TIMEOUT_S,
) -> dict:
    """Run a single backtest and return the FULL artifact bundle.

    Unlike `_run_backtest` (metrics.json only, used by the non-determinism
    tests in this file), this reads every artifact `_save_outputs()` writes
    (scripts/run_backtest_nautilus.py) that can carry trade-determining
    detail: metrics.json, trades.json (per-trade sequence) and equity.json
    (equity curve). The determinism gates need the full bundle to catch a
    per-trade reordering/price-shift that nets to the same aggregate metrics
    — see `_assert_bit_exact`.
    """
    args = [
        "--strategy", strategy,
        "--from", date,
        "--to", date_to or date,
        "--planner-mode", "warn",
        "--data-dir", str(DATA_DIR),
    ]
    if max_ticks > 0:
        args.extend(["--max-ticks", str(max_ticks)])
    if execution_mode != "compat_fixed_slippage":
        args.extend(["--execution-mode", execution_mode])
    if extra_args:
        args.extend(extra_args)

    with tempfile.TemporaryDirectory() as tmpdir:
        args.extend(["--output", tmpdir])
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(NAUTILUS_ROOT), str(PROJECT_ROOT)])
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py")] + args,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            cwd=str(PROJECT_ROOT),
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"Backtest failed with exit code {result.returncode}\n"
                f"STDERR: {result.stderr[:2000]}"
            )

        out_dir = Path(tmpdir)
        metrics_path = out_dir / "metrics.json"
        if not metrics_path.exists():
            raise RuntimeError(f"metrics.json not found in {tmpdir}. STDOUT: {result.stdout[:2000]}")
        trades_path = out_dir / "trades.json"
        equity_path = out_dir / "equity.json"
        return {
            "metrics": json.loads(metrics_path.read_text()),
            "trades": json.loads(trades_path.read_text()) if trades_path.exists() else None,
            "equity": json.loads(equity_path.read_text()) if equity_path.exists() else None,
        }


# Fields that are genuinely wall-clock-of-THIS-PROCESS-RUN metadata, not part
# of the trade-determining pipeline — excluded from the bit-exact comparison
# on purpose (never rounded, never dropped silently: each has a named,
# investigated reason). Stripped recursively wherever they appear (nested
# dicts too), since some are echoed into nested metadata blocks.
_NONDETERMINISTIC_KEYS = {
    # scripts/run_backtest_nautilus.py: metrics["funding_table_retrieved_at"] =
    # _funding_table_meta.get("retrieved_at_utc") — the wall-clock instant the
    # funding-rate table was read off disk during THIS process invocation, not
    # a value derived from sim-time or trade data.
    "funding_table_retrieved_at",
    # A wall-clock stamp on an external promotion-gate receipt artifact
    # (metrics["gate_metadata"], when a receipt is present) — metadata ABOUT
    # when that receipt file was generated, not a value the backtest pipeline
    # itself computed from the replay.
    "generated_at_utc",
    # Deferred-safe fix #3: scripts/run_backtest_nautilus.py::get_gate_status
    # echoes the SHARED on-disk fidelity_gates_summary.json's `command` field
    # into metrics["gate_metadata"]["command"] — the invocation used to run
    # scripts/run_fidelity_gates.py, NOT this backtest run. A concurrent
    # run_fidelity_gates.py rewriting that shared file between two subprocess
    # runs of the SAME backtest changes `command` with zero change to any
    # indicator/signal/fill value, which made this gate flaky. Provenance
    # metadata about the gate check, not the trade-determining pipeline —
    # excluded the same way generated_at_utc already is.
    "command",
}


def _strip_nondeterministic(obj):
    """Recursively drop `_NONDETERMINISTIC_KEYS` from a JSON-decoded object."""
    if isinstance(obj, dict):
        return {
            key: _strip_nondeterministic(value)
            for key, value in obj.items()
            if key not in _NONDETERMINISTIC_KEYS
        }
    if isinstance(obj, list):
        return [_strip_nondeterministic(item) for item in obj]
    return obj


def _canonical_json(obj) -> str:
    """Serialize a JSON-decoded object to its canonical bit-exact text form.

    Comparing DECODED Python objects with `==`/`!=` is NOT bit-exact: Python
    equality collapses `0.0 == -0.0` (True), `1 == 1.0` (True), etc. — so a
    signed-zero or int/float-type divergence would silently pass. Comparing
    the CANONICAL serialized form instead distinguishes them: `json.dumps`
    round-trips floats via `repr()`, so `json.dumps(0.0)` == "0.0" while
    `json.dumps(-0.0)` == "-0.0", and `json.dumps(1)` == "1" while
    `json.dumps(1.0)` == "1.0". `sort_keys=True` makes dict key order
    irrelevant to the comparison (two dicts with the same content but
    different insertion order must still compare equal).
    """
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)


def _assert_bit_exact(run_a: dict, run_b: dict, label: str) -> None:
    """Bit-exact equality across metrics.json + trades.json + equity.json.

    NOT rounded, and NOT decoded-object `==` (see `_canonical_json`). The
    project's fidelity law is bit-exact determinism (same code + same data +
    same config -> bit-exact metrics) — round(x, 6) would silently pass a
    sub-1e-6 float divergence, decoded-object `==` would silently pass a
    0.0-vs-(-0.0) or 1-vs-1.0 divergence, and comparing only aggregate
    metrics would silently pass a per-trade reordering/price-shift that nets
    to the same aggregate. Two genuinely identical runs of the SAME code+
    data+config produce bit-identical canonical JSON text; if they don't,
    that IS the determinism bug this gate exists to catch — do not weaken
    this assertion to make a real divergence pass.
    """
    metrics_a = _strip_nondeterministic(run_a["metrics"])
    metrics_b = _strip_nondeterministic(run_b["metrics"])
    metrics_a_json = _canonical_json(metrics_a)
    metrics_b_json = _canonical_json(metrics_b)
    if metrics_a_json != metrics_b_json:
        diverging = sorted(
            k for k in metrics_a.keys() & metrics_b.keys()
            if _canonical_json(metrics_a[k]) != _canonical_json(metrics_b[k])
        )
        raise AssertionError(
            f"Determinism violation ({label}): metrics.json differs\n"
            f"Diverging keys: {diverging}\n"
            f"Only in A: {sorted(metrics_a.keys() - metrics_b.keys())}\n"
            f"Only in B: {sorted(metrics_b.keys() - metrics_a.keys())}\n"
            + "\n".join(f"  {k}: A={metrics_a[k]!r} B={metrics_b[k]!r}" for k in diverging)
        )

    trades_a, trades_b = run_a["trades"], run_b["trades"]
    # JD PROMPT B F3: refuse a vacuous pass. If trades.json is absent from a
    # run, `run_a["trades"]` is None and `_canonical_json(None)` == "null" on
    # both sides — the gate would silently degrade to a metrics-only
    # comparison, losing the per-trade determinism evidence this assertion
    # exists to catch. Fail loudly instead.
    assert trades_a is not None and trades_b is not None, (
        f"Determinism gate ({label}): trades.json missing from a run "
        f"(A_present={trades_a is not None}, B_present={trades_b is not None}) "
        f"— refusing a vacuous metrics-only pass; the runner must emit trades.json."
    )
    assert _canonical_json(trades_a) == _canonical_json(trades_b), (
        f"Determinism violation ({label}): trades.json (per-trade sequence) differs — "
        f"a reordering or price/time shift that nets to the same aggregate metrics "
        f"was caught by the full per-trade bit-exact comparison.\n"
        f"Run A trades: {trades_a}\nRun B trades: {trades_b}"
    )

    equity_a, equity_b = run_a["equity"], run_b["equity"]
    # JD PROMPT B F3: same non-vacuity guard for the equity curve.
    assert equity_a is not None and equity_b is not None, (
        f"Determinism gate ({label}): equity.json missing from a run "
        f"(A_present={equity_a is not None}, B_present={equity_b is not None}) "
        f"— refusing a vacuous metrics-only pass; the runner must emit equity.json."
    )
    assert _canonical_json(equity_a) == _canonical_json(equity_b), (
        f"Determinism violation ({label}): equity.json (equity curve) differs bit-exact."
    )


def _deterministic_keys(metrics: dict) -> dict:
    """Extract the trade-determining SUBSET from a flat metrics.json dict.

    NOT the bit-exact determinism gate (see `_assert_bit_exact` above, which
    compares the FULL metrics+trades+equity bundle with no rounding). This
    helper exists for the dependency-plan-vs-full-plan PARITY tests in
    test_actor_planner_parity.py, where two DIFFERENT actor plans (dependency
    subset vs full canonical) must agree on the trades they'd produce — a
    rounded subset of the trade-determining keys is the correct comparison
    there, since the two plans may compute intermediate indicator values via
    different code paths with negligible float noise while still being
    considered equivalent for promotion purposes. Do not use this to check
    same-code/same-data/same-config determinism — use `_assert_bit_exact`.
    """
    return {
        "total_trades": metrics["total_trades"],
        "total_pnl": round(metrics["total_pnl"], 6),
        "total_pnl_pct": round(metrics["total_pnl_pct"], 6),
        "winners": metrics["winners"],
        "losers": metrics["losers"],
        "win_rate": round(metrics["win_rate"], 6),
        "final_capital": round(metrics["final_capital"], 6),
        "total_fees": round(metrics.get("total_fees", 0), 6),
    }


class TestGateMetadataCommandExcludedFromDeterminism:
    """Deferred-safe fix #3: `scripts/run_backtest_nautilus.py::get_gate_status`
    echoes the SHARED on-disk `fidelity_gates_summary.json`'s `command` field
    into `metrics["gate_metadata"]["command"]`. A concurrent
    `scripts/run_fidelity_gates.py` run can rewrite that shared file BETWEEN
    two subprocess runs of THIS backtest (e.g. inside `test_full_day_
    determinism_x3`'s 3 sequential invocations) — changing `command` with
    ZERO change to any indicator/signal/fill value. `command` is provenance
    metadata about the GATE CHECK that produced the summary, not the
    backtest's own trade-determining pipeline, so it must be excluded from
    the bit-exact comparison the same way `generated_at_utc` already is.

    Fast, no subprocess/data required — exercises `_strip_nondeterministic`/
    `_assert_bit_exact` directly against synthetic metrics dicts.
    """

    @staticmethod
    def _metrics(*, command: str, trades_marker: str = "same") -> dict:
        return {
            "total_trades": 3,
            "trades_marker": trades_marker,
            "gate_metadata": {
                "gate_status": "passed",
                "command": command,
                "python_version": "3.11.9",
            },
        }

    def test_differing_gate_metadata_command_alone_does_not_break_determinism(self):
        run_a = {
            "metrics": self._metrics(command="python scripts/run_fidelity_gates.py --a"),
            "trades": [],
            "equity": [],
        }
        run_b = {
            "metrics": self._metrics(
                command="python scripts/run_fidelity_gates.py --b (concurrent rerun)"
            ),
            "trades": [],
            "equity": [],
        }
        # Must NOT raise — a shared-file command-string rewrite between
        # subprocess runs of the SAME backtest is not a real determinism
        # violation (no indicator/signal/fill value differs).
        _assert_bit_exact(run_a, run_b, "gate_metadata.command isolation")

    def test_command_is_excluded_via_strip_nondeterministic(self):
        metrics = self._metrics(command="python scripts/run_fidelity_gates.py")
        stripped = _strip_nondeterministic(metrics)
        assert "command" not in stripped["gate_metadata"]

    def test_genuinely_different_trade_data_still_fails(self):
        """Sanity: the exclusion is scoped to `command` alone — a REAL
        divergence elsewhere (e.g. a diverging trade sequence) must still
        fail loudly, never masked by this fix."""
        run_a = {
            "metrics": self._metrics(command="same"),
            "trades": [{"pnl": 1.0}],
            "equity": [],
        }
        run_b = {
            "metrics": self._metrics(command="same"),
            "trades": [{"pnl": 2.0}],
            "equity": [],
        }
        with pytest.raises(AssertionError):
            _assert_bit_exact(run_a, run_b, "real divergence")


class TestBacktestDeterminism:
    """End-to-end determinism gates for the Nautilus backtester."""

    # Runnability fix (gap 2): skip cleanly on a data-free checkout instead of
    # ERRORing — resolve_data_dir() already prefers local data/ and falls back
    # to the committed fixture, so this only fires when BOTH are absent.
    pytestmark = pytest.mark.skipif(not _DATA_AVAILABLE, reason=_SKIP_REASON)

    @pytest.mark.slow
    def test_smoke_determinism_x3(self):
        """3 identical runs on bounded data produce bit-exact identical results.

        Compares the FULL metrics.json + trades.json + equity.json bundle
        exactly (no rounding) — see `_assert_bit_exact`.
        """
        run1 = _run_backtest_full(DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000)
        run2 = _run_backtest_full(DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000)
        run3 = _run_backtest_full(DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000)

        _assert_bit_exact(run1, run2, "run1 vs run2")
        _assert_bit_exact(run2, run3, "run2 vs run3")
        assert run1["metrics"]["validation_status"] == "VALIDATED"
        # Non-vacuity guard: a 0-trade run would make the bit-exact comparison
        # above trivially pass (three empty trade lists are "identical" but
        # prove nothing about determinism of the actual trading logic). The
        # diagnostic strategy on 2026-03-10 is known to trade (see
        # test_native_event_lifecycle, which asserts the same >= 1 on the
        # same strategy/day/max_ticks).
        assert run1["metrics"]["total_trades"] >= 1, (
            "Determinism smoke test ran 0 trades — comparison is vacuous, "
            "not a real determinism proof"
        )

    @pytest.mark.slow
    def test_full_day_determinism_x3(self):
        """3 identical full-day runs produce bit-exact identical trade metrics.

        This is the Lane B (validation) determinism gate over a FULL trading day
        of aggTrade ticks — slow by design (real native SimulatedExchange fills,
        millions of ticks). It is `slow`-marked (out of the PR/fast suite) and
        each run gets a generous subprocess budget so a long-but-correct replay
        is never misread as a determinism failure. Determinism itself is also
        covered fast by test_smoke_determinism_x3 (bounded) + the wall-clock-leak
        gate; this adds full-day coverage. Bit-exact (no rounding) — see
        `_assert_bit_exact`.
        """
        run1 = _run_backtest_full(DIAGNOSTIC_STRATEGY, "2026-03-10", timeout_s=_FULL_DAY_RUN_TIMEOUT_S)
        run2 = _run_backtest_full(DIAGNOSTIC_STRATEGY, "2026-03-10", timeout_s=_FULL_DAY_RUN_TIMEOUT_S)
        run3 = _run_backtest_full(DIAGNOSTIC_STRATEGY, "2026-03-10", timeout_s=_FULL_DAY_RUN_TIMEOUT_S)

        _assert_bit_exact(run1, run2, "full-day run1 vs run2")
        _assert_bit_exact(run2, run3, "full-day run2 vs run3")
        # Non-vacuity guard (same rationale as test_smoke_determinism_x3): a
        # 0-trade run makes the bit-exact comparison trivially pass without
        # proving anything about the trading logic's determinism.
        assert run1["metrics"]["total_trades"] >= 1, (
            "Full-day determinism ran 0 trades — comparison is vacuous"
        )

    @pytest.mark.slow
    def test_multi_day_cross_day_determinism_x3(self):
        """3 identical cross-day runs over BOTH fixture days are bit-exact.

        test_smoke_determinism_x3/test_full_day_determinism_x3 only replay a
        SINGLE day, so they cannot excite cross-day accumulators (weekly
        VWAP, delta_accum, OI history, ...) that carry state across a day
        boundary. This window (2026-03-04 .. 2026-03-10) forces a continuous
        multi-day engine run using BOTH committed fixture aggTrades files —
        the days in between are absent from the fixture and are skipped by
        the runner's own "missing day" handling (scripts/run_backtest_nautilus.py
        `_check_data_available` filters to `available_days`, it does not
        abort), so this still exercises a real two-day continuous replay.
        Bounded with max_ticks per-day (applied inside the runner's per-day
        loop, not globally) to stay fast. Bit-exact (no rounding) — see
        `_assert_bit_exact`.
        """
        run1 = _run_backtest_full(DIAGNOSTIC_STRATEGY, "2026-03-04", "2026-03-10", max_ticks=50000)
        run2 = _run_backtest_full(DIAGNOSTIC_STRATEGY, "2026-03-04", "2026-03-10", max_ticks=50000)
        run3 = _run_backtest_full(DIAGNOSTIC_STRATEGY, "2026-03-04", "2026-03-10", max_ticks=50000)

        _assert_bit_exact(run1, run2, "multi-day run1 vs run2")
        _assert_bit_exact(run2, run3, "multi-day run2 vs run3")
        # Non-vacuity guard (this test runs in the nightly CI job): a 0-trade
        # cross-day window makes the bit-exact comparison trivially pass. The
        # 2026-03-04..2026-03-10 window is known to book >= 1 trade.
        assert run1["metrics"]["total_trades"] >= 1, (
            "Cross-day determinism ran 0 trades — comparison is vacuous"
        )

    @pytest.mark.slow
    def test_coverage_is_validated_for_clean_strategy(self):
        """Diagnostic strategy has all indicators covered → VALIDATED."""
        metrics = _run_backtest(DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000)
        assert metrics["validation_status"] == "VALIDATED"
        coverage = metrics["indicator_coverage"]
        assert coverage["coverage_pct"] == 100.0

    @pytest.mark.slow
    def test_vah_strategy_coverage_is_validated(self):
        """VAH strategy has all indicators covered → VALIDATED."""
        metrics = _run_backtest(
            "05142026_test_generator_manual_vah_position_only",
            "2026-03-10",
            max_ticks=50000,
        )
        assert metrics["validation_status"] == "VALIDATED"
        coverage = metrics["indicator_coverage"]
        assert coverage["coverage_pct"] == 100.0

    @pytest.mark.slow
    def test_native_smoke_determinism_x3(self):
        """3 identical bounded native runs produce bit-exact identical results."""
        extra = ["--fees-pct", "0.055"]

        run1 = _run_backtest_full(
            DIAGNOSTIC_STRATEGY, "2026-03-10",
            max_ticks=50000,
            execution_mode="nautilus_trade_fill",
            extra_args=extra,
        )
        run2 = _run_backtest_full(
            DIAGNOSTIC_STRATEGY, "2026-03-10",
            max_ticks=50000,
            execution_mode="nautilus_trade_fill",
            extra_args=extra,
        )
        run3 = _run_backtest_full(
            DIAGNOSTIC_STRATEGY, "2026-03-10",
            max_ticks=50000,
            execution_mode="nautilus_trade_fill",
            extra_args=extra,
        )

        _assert_bit_exact(run1, run2, "native run1 vs run2")
        _assert_bit_exact(run2, run3, "native run2 vs run3")
        # JD PROMPT B F7: non-vacuity guard (mirrors test_full_day_determinism_x3
        # and test_multi_day_cross_day_determinism_x3, which already have it). A
        # 0-trade native run makes the bit-exact comparison trivially pass
        # without proving the trading logic is deterministic. Same params as
        # test_native_event_lifecycle, which asserts >= 1 trade on this fixture.
        assert run1["metrics"]["total_trades"] >= 1, (
            "Native smoke determinism ran 0 trades — comparison is vacuous"
        )

    @pytest.mark.slow
    def test_native_event_lifecycle(self):
        """Native mode records at least 1 trade with entry_fill_delta field."""
        metrics = _run_backtest(
            DIAGNOSTIC_STRATEGY, "2026-03-10",
            max_ticks=50000,
            execution_mode="nautilus_trade_fill",
            extra_args=["--fees-pct", "0.055"],
        )
        assert metrics["total_trades"] >= 1
        assert metrics["execution_mode"] == "nautilus_trade_fill"

    @pytest.mark.slow
    def test_metrics_exports_actor_plan_and_coverage(self):
        """Every run exports actor_plan and indicator_coverage."""
        metrics = _run_backtest(DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000)
        assert "actor_plan" in metrics
        assert "indicator_coverage" in metrics
        assert "validation_status" in metrics

    @pytest.mark.slow
    def test_no_verbose_produces_no_per_tick_output(self):
        """Smoke run without --verbose produces no per-tick log output."""
        metrics, stdout = _run_backtest_with_stdout(
            DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000,
        )
        assert metrics is not None
        assert "[RUNNER]" not in stdout, (
            "Without --verbose, stdout must not contain per-tick [RUNNER] progress"
        )
        assert "Loaded" not in stdout, (
            "Without --verbose, stdout must not contain 'Loaded ... trades'"
        )


class TestAssertBitExactCanonicalSerialization:
    """Unit tests proving `_assert_bit_exact` is truly bit-exact (FIX-4).

    Fast, no subprocess/backtest run — exercises the comparator directly on
    synthetic run bundles (the {"metrics", "trades", "equity"} shape produced
    by `_run_backtest_full`). Decoded-object `==` collapses `0.0 == -0.0` and
    `1 == 1.0`; canonical-JSON comparison must NOT.
    """

    @staticmethod
    def _bundle(metrics: dict) -> dict:
        return {"metrics": metrics, "trades": [], "equity": []}

    def test_signed_zero_divergence_fails(self):
        """metrics differing only by 0.0 vs -0.0 must FAIL (decoded `==` would pass)."""
        run_a = self._bundle({"total_pnl": 0.0})
        run_b = self._bundle({"total_pnl": -0.0})
        assert 0.0 == -0.0  # sanity: decoded Python equality collapses this
        with pytest.raises(AssertionError):
            _assert_bit_exact(run_a, run_b, "signed-zero")

    def test_int_vs_float_divergence_fails(self):
        """metrics differing only by 1 (int) vs 1.0 (float) must FAIL (decoded `==` would pass)."""
        run_a = self._bundle({"winners": 1})
        run_b = self._bundle({"winners": 1.0})
        assert 1 == 1.0  # sanity: decoded Python equality collapses this
        with pytest.raises(AssertionError):
            _assert_bit_exact(run_a, run_b, "int-vs-float")

    def test_identical_bundles_pass(self):
        """Two genuinely identical bundles must PASS."""
        metrics = {
            "total_trades": 3,
            "total_pnl": 12.345678,
            "winners": 2,
            "losers": 1,
        }
        run_a = self._bundle(dict(metrics))
        run_b = self._bundle(dict(metrics))
        _assert_bit_exact(run_a, run_b, "identical")  # must not raise
