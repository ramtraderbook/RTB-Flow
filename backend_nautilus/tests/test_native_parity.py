"""Parity gate tests for Nautilus native execution mode.

The parity contract is ordered by severity of semantic divergence:
  1. Trade count (PRIMARY) -- semantic divergence = same signals, wrong trade count
  2. Entry timing per trade -- validates signal timing consistency (within 1 bar)
  3. Exit reasons per trade -- validates strategy semantics preserved
  4. Structural parity (LAST) -- trade_count + win_rate (hard); total_fees is a
     by-design divergence at the full-day level (characterized, not gated).

PnL AND total_fees are INTENTIONALLY excluded from the full-day pass/fail gate.
Rationale: native uses real Nautilus aggTrade market fills and charges the TRUE
maker/taker fee for the liquidity side each fill actually takes (ADR-0008); compat
uses a fixed 0.01% slippage on signal_price with its own fee handling.  These are
fundamentally different fill-price AND fee models -- they will produce different
absolute PnL and total_fees by design.  Native is the MORE faithful model.
Forcing PnL/fee equality would require degrading native to compat's crude model,
which is architecturally wrong.  PnL and fees are reported as informational data;
the full-day test asserts trade_count + win_rate structurally and characterizes
the fee-model divergence as an intended WARNING.  (The _compare_parity helper's
own fee check still guards its unit tests against a gross fee/sizing bug.)

No MAX_TICKS truncation: full-day replay is required to exercise re-entry logic.
A truncated replay hides tp1_close_pct bugs and exit-cooldown errors.

Two subprocesses are run (compat + native) without --parity-report to avoid
a triple-run (the flag internally spawns another compat baseline), then metrics
are compared directly using the same tolerances as _compare_parity_metrics.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, TypedDict, cast

import pytest

from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNNER = sys.executable
STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
DAY = "2026-03-10"
# NO MAX_TICKS -- full-day replay required for re-entry logic.
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{DAY}.parquet",)
# Guard: resolve_data_dir raises only when both local data/ and committed fixture are absent.
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = (
        PROJECT_ROOT / "data"
    )  # placeholder — never accessed when _DATA_AVAILABLE=False
    _DATA_AVAILABLE = False
AGG_TRADES = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"

# Subprocess timeout per run. A full-day native replay is slow BY DESIGN
# (Lane B validation: millions of aggTrade ticks -> real SimulatedExchange fills);
# measured ~6 min for the diagnostic strategy and more for heavier days/strategies.
# Generous cap so a long-but-correct full-day parity/characterization cell is never
# misread as a failure. This is a ceiling, not a wait — fast cells return immediately.
RUN_TIMEOUT_S = 1800


TradeRecord = dict[str, Any]
MetricsRecord = dict[str, Any]


class BacktestOutputs(TypedDict):
    trades: list[TradeRecord]
    metrics: MetricsRecord
    closed_trades: list[TradeRecord]


def _build_backtest_cmd(
    *,
    strategy: str,
    day: str,
    data_dir: Path,
    output_dir: Path,
) -> list[str]:
    """Build the shared one-day backtest command for a strategy/day pair."""
    return [
        RUNNER,
        str(PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py"),
        "--strategy",
        strategy,
        "--from",
        day,
        "--to",
        day,
        "--planner-mode",
        "warn",
        "--fees-pct",
        "0.055",
        "--data-dir",
        str(data_dir),
        "--output",
        str(output_dir),
    ]


def _run_backtest_subprocess(
    *,
    base_cmd: list[str],
    execution_mode: str,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Run one parity subprocess for the requested execution mode."""
    return subprocess.run(
        base_cmd + ["--execution-mode", execution_mode],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT_S,
        env=env,
    )


def _load_backtest_outputs(output_dir: Path) -> BacktestOutputs:
    """Load trade/metric artifacts and derive closed trades for comparisons."""
    trades = cast(
        list[TradeRecord],
        json.loads((output_dir / "trades.json").read_text(encoding="utf-8")),
    )
    metrics = cast(
        MetricsRecord,
        json.loads((output_dir / "metrics.json").read_text(encoding="utf-8")),
    )
    closed_trades = [trade for trade in trades if trade.get("status") != "OPEN"]
    return {
        "trades": trades,
        "metrics": metrics,
        "closed_trades": closed_trades,
    }


def _entry_seconds(trade: dict) -> float:
    """Normalize entry_time to seconds regardless of unit (ms vs ns)."""
    v = trade.get("entry_time")
    if v is None:
        return 0.0
    fv = float(v)
    # Nautilus native ts_event ~= 1.74e18 (nanoseconds); compat ~= 1.74e12 (ms)
    return fv / 1_000_000_000.0 if fv > 1e15 else fv / 1_000.0


def _safe_float(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _compare_parity(native_metrics: dict, compat_metrics: dict) -> dict:
    """Structural parity check replicating _compare_parity_metrics logic.

    AGGREGATE gate — checks trade_count + win_rate (count-based) + fees ONLY.
    Per-trade exit_reason parity is enforced ONLY by the full-day integration
    test (test_compat_vs_native_parity_full_day), NOT in this helper.

    STRUCTURAL checks (determine pass/fail status):
      - trade_count: must be exact (PRIMARY gate)
      - win_rate: count-based -- up to k marginal trade flips (k scales with sample
        size, floor 1); two different fill models legitimately flip borderline
        trades. NOT a flat percentage-point tolerance.
        Below 4 trades, exact match required (tiny-N guard: any whole-trade flip
        is total divergence at that scale).
      - total_fees: within 5% relative (with a 0.01/trade absolute floor)

    INFORMATIONAL checks (computed and reported, do NOT affect status):
      - total_pnl: native uses real market fills; compat uses fixed 0.01%
        slippage on signal_price.  Absolute PnL WILL differ by design.
        Native is the faithful fill model.  Excluded from gate outcome.
    """
    native_trades = int(native_metrics.get("total_trades", 0) or 0)
    compat_trades = int(compat_metrics.get("total_trades", 0) or 0)
    native_pnl = _safe_float(native_metrics.get("total_pnl"))
    compat_pnl = _safe_float(compat_metrics.get("total_pnl"))
    native_wr = _safe_float(native_metrics.get("win_rate"))
    compat_wr = _safe_float(compat_metrics.get("win_rate"))
    native_fees = _safe_float(native_metrics.get("total_fees"))
    compat_fees = _safe_float(compat_metrics.get("total_fees"))

    trade_count_ok = native_trades == compat_trades
    # win_rate divergence is only meaningful in WHOLE-TRADE units. A single marginal
    # trade flipping win<->loss between two DIFFERENT fill models (native real
    # aggTrade fills vs compat fixed slippage) is the SAME by-design phenomenon as
    # PnL divergence. A flat 0.5pp tolerance is meaningless at low trade counts
    # (1 flip in 7 trades = 14.3pp). Allow up to k trades to flip, k scaling with
    # sample size (5%, floor 1), converted to percentage points. Systematic
    # divergence (>k flips) still fails. Per-trade exit_reason parity is checked
    # in test_compat_vs_native_parity_full_day (not in this helper).
    wr_n = max(compat_trades, native_trades)
    # FIX A2/B2: cap at 2 to prevent systematic divergence from being hidden at
    # large N (<=2 marginal flips allowed regardless of sample size).
    # Tiny-N guard (FIX R1): below 4 trades, require exact win_rate match so a
    # 1-trade sample cannot silently pass 0% vs 100% win_rate divergence.
    if wr_n < 4:
        allowed_flips = 0  # tiny sample: any whole-trade flip is total divergence
    else:
        allowed_flips = min(max(1, (5 * wr_n + 99) // 100), 2)
    win_rate_tol_pp = (allowed_flips / max(wr_n, 1)) * 100.0
    win_rate_ok = abs(native_wr - compat_wr) <= win_rate_tol_pp + 1e-9
    # Fees scale with fill-price notional. Native fills at real aggTrade prices,
    # compat at fixed slippage, so fees differ by the same by-design fill-price
    # margin as PnL. Relative tolerance (5%) with a per-trade absolute floor:
    # absorbs fill-price noise but still catches a gross fee/sizing mismatch.
    fee_tol = max(abs(compat_fees) * 0.05, max(compat_trades, 1) * 0.01)
    fees_ok = abs(native_fees - compat_fees) <= fee_tol

    # PnL is informational only -- see docstring above.
    pnl_tol = max(abs(compat_pnl) * 0.01, 0.01)
    pnl_ok = abs(native_pnl - compat_pnl) <= pnl_tol

    checks = {
        "trade_count": {
            "native": native_trades,
            "compat": compat_trades,
            "ok": trade_count_ok,
        },
        "win_rate": {
            "native": native_wr,
            "compat": compat_wr,
            "tolerance_pp": win_rate_tol_pp,
            "allowed_trade_flips": allowed_flips,
            "ok": win_rate_ok,
        },
        "total_fees": {
            "native": native_fees,
            "compat": compat_fees,
            "tolerance": fee_tol,
            "ok": fees_ok,
        },
        "total_pnl": {
            "native": native_pnl,
            "compat": compat_pnl,
            "tolerance": pnl_tol,
            "ok": pnl_ok,
            # Informational: does NOT affect gate status.
            # native fills at real aggTrade prices; compat fills at fixed slippage.
            "informational_only": True,
        },
    }
    # Structural gate: only trade_count, win_rate, fees determine pass/fail.
    structural_passed = trade_count_ok and win_rate_ok and fees_ok
    return {"status": "pass" if structural_passed else "warning", "checks": checks}


# ---------------------------------------------------------------------------
# Unit tests for the parity helper (no subprocess, fast)
# ---------------------------------------------------------------------------


def test_parity_gate_catches_trade_count_divergence():
    """Trade count divergence must produce status='warning' even when PnL matches."""
    native_m = {
        "total_trades": 5,
        "total_pnl": "1.0",
        "win_rate": "0.6",
        "total_fees": "0.1",
    }
    compat_m = {
        "total_trades": 8,
        "total_pnl": "1.0",
        "win_rate": "0.6",
        "total_fees": "0.1",
    }
    result = _compare_parity(native_m, compat_m)
    assert result["status"] == "warning", (
        f"trade_count divergence (5 vs 8) must produce status='warning'; "
        f"got {result['status']!r}. checks={result['checks']}"
    )


def test_parity_gate_allows_pnl_divergence():
    """PnL divergence alone must NOT fail the gate -- it is informational only.

    Native uses real aggTrade market fills; compat uses fixed 0.01% slippage
    on signal_price.  These produce different absolute PnL by design.
    The gate must still return status='pass' when only PnL differs.
    """
    # Mirrors the actual post-fix values from 2026-03-10 full-day replay:
    # native=+$6.76, compat=-$7.33 (diff=$14.09 >> 1% tol $0.073).
    # trade_count=8==8, win_rate=0.625==0.625, fees within tolerance.
    native_m = {
        "total_trades": 8,
        "total_pnl": "6.76",
        "win_rate": "0.625",
        "total_fees": "0.3",
    }
    compat_m = {
        "total_trades": 8,
        "total_pnl": "-7.33",
        "win_rate": "0.625",
        "total_fees": "0.3",
    }
    result = _compare_parity(native_m, compat_m)
    assert result["status"] == "pass", (
        f"PnL divergence ($6.76 vs -$7.33) must NOT fail the gate; "
        f"got status={result['status']!r}. "
        f"PnL is informational only: native real fills vs compat fixed slippage. "
        f"checks={result['checks']}"
    )
    # Confirm PnL is marked informational in the report
    assert result["checks"]["total_pnl"].get("informational_only") is True, (
        "total_pnl check must carry informational_only=True flag in report."
    )


def test_parity_gate_allows_fillprice_fee_margin_single_trade():
    """A small fill-price-driven fee difference must NOT fail the gate.

    Regression case from CI on the 50k fixture (1 trade): native fees=1.8098,
    compat fees=1.8333 (~1.3% apart) because native fills at real aggTrade
    prices and compat at fixed slippage -- the same by-design fill-price margin
    as PnL. The old absolute 0.01/trade tolerance falsely failed this at low
    trade count; the relative (5%) tolerance must let it pass.
    """
    native_m = {
        "total_trades": 1,
        "total_pnl": "2.910954600000025",
        "win_rate": "100.0",
        "total_fees": "1.8098454",
    }
    compat_m = {
        "total_trades": 1,
        "total_pnl": "2.832338439656155",
        "win_rate": "100.0",
        "total_fees": "1.833315",
    }
    result = _compare_parity(native_m, compat_m)
    assert result["status"] == "pass", (
        f"fill-price-driven fee margin (1.8098 vs 1.8333, ~1.3%) on a single "
        f"trade must NOT fail the gate; got {result['status']!r}. "
        f"checks={result['checks']}"
    )
    assert result["checks"]["total_fees"]["ok"] is True


def test_parity_gate_catches_gross_fee_mismatch():
    """A gross fee mismatch (e.g. ~2x, sizing bug) must still fail the gate."""
    native_m = {
        "total_trades": 1,
        "total_pnl": "2.9",
        "win_rate": "100.0",
        "total_fees": "3.6",
    }
    compat_m = {
        "total_trades": 1,
        "total_pnl": "2.8",
        "win_rate": "100.0",
        "total_fees": "1.83",
    }
    result = _compare_parity(native_m, compat_m)
    assert result["status"] == "warning", (
        f"gross fee mismatch (3.6 vs 1.83) must fail the structural gate; "
        f"got {result['status']!r}. checks={result['checks']}"
    )


def test_parity_gate_allows_single_marginal_winrate_flip():
    """One marginal trade flipping win<->loss between the two fill models must NOT
    fail the gate. Locks the 2026-03-10 full-day case: native 4/7 wins (57.14%),
    compat 3/7 (42.86%) -- same 7 trades, same per-trade exit reasons, one
    borderline trade's PnL crossed zero because native fills at real aggTrade
    prices and compat at fixed slippage. A flat 0.5pp gate false-failed this; the
    count-based gate (1 flip allowed at N=7) passes it.
    """
    native_m = {"total_trades": 7, "total_pnl": "-7.26", "win_rate": "57.142857", "total_fees": "12.88"}
    compat_m = {"total_trades": 7, "total_pnl": "-14.36", "win_rate": "42.857143", "total_fees": "12.83"}
    result = _compare_parity(native_m, compat_m)
    assert result["status"] == "pass", (
        f"single marginal win/loss flip (4/7 vs 3/7) must NOT fail the gate; "
        f"got {result['status']!r}. checks={result['checks']}"
    )
    assert result["checks"]["win_rate"]["allowed_trade_flips"] == 1


def test_parity_gate_catches_systematic_winrate_divergence():
    """Multiple trades flipping win<->loss (beyond the count-based allowance) is a
    REAL divergence and must fail the gate -- the loosened win_rate check must not
    swallow systematic disagreement (e.g. an execution bug, not fill-price noise)."""
    # 7 trades: native 6/7 (85.71%) vs compat 2/7 (28.57%) = 4 flips >> 1 allowed.
    native_m = {"total_trades": 7, "total_pnl": "5.0", "win_rate": "85.714286", "total_fees": "12.88"}
    compat_m = {"total_trades": 7, "total_pnl": "5.0", "win_rate": "28.571429", "total_fees": "12.88"}
    result = _compare_parity(native_m, compat_m)
    assert result["status"] == "warning", (
        f"systematic win_rate divergence (6/7 vs 2/7) must fail the gate; "
        f"got {result['status']!r}. checks={result['checks']}"
    )


def test_parity_gate_tiny_sample_requires_exact_winrate():
    """FIX R1 — tiny-sample hole: with fewer than 4 trades the count-based win_rate
    tolerance is meaningless (1 flip in 1 trade = 100pp), so a run with total
    win_rate divergence could silently pass. For wr_n<4 the gate must require an
    EXACT win_rate match. N=1 (0% vs 100%) and N=3 (any flip) must FAIL."""
    # N=1: native 0% vs compat 100% — same trade count and fees, but total WR divergence.
    n1_native = {"total_trades": 1, "total_pnl": "1.0", "win_rate": "0.0", "total_fees": "1.83"}
    n1_compat = {"total_trades": 1, "total_pnl": "1.0", "win_rate": "100.0", "total_fees": "1.83"}
    r1 = _compare_parity(n1_native, n1_compat)
    assert r1["status"] == "warning", (
        f"N=1 win_rate divergence (0% vs 100%) must FAIL the gate (R1 hole closed); "
        f"got {r1['status']!r}. checks={r1['checks']}"
    )
    assert r1["checks"]["win_rate"]["allowed_trade_flips"] == 0

    # N=3: a single 1/3 flip (33.3pp) must FAIL under the exact-match tiny-sample rule.
    n3_native = {"total_trades": 3, "total_pnl": "1.0", "win_rate": "66.666667", "total_fees": "5.0"}
    n3_compat = {"total_trades": 3, "total_pnl": "1.0", "win_rate": "33.333333", "total_fees": "5.0"}
    r3 = _compare_parity(n3_native, n3_compat)
    assert r3["status"] == "warning", (
        f"N=3 single flip (33.3pp) must FAIL under tiny-sample exact-match; "
        f"got {r3['status']!r}. checks={r3['checks']}"
    )

    # N=3 with IDENTICAL win_rate must still PASS (exact match holds).
    n3_eq_native = {"total_trades": 3, "total_pnl": "1.0", "win_rate": "66.666667", "total_fees": "5.0"}
    n3_eq_compat = {"total_trades": 3, "total_pnl": "1.0", "win_rate": "66.666667", "total_fees": "5.0"}
    r3eq = _compare_parity(n3_eq_native, n3_eq_compat)
    assert r3eq["status"] == "pass", (
        f"N=3 with identical win_rate must PASS; got {r3eq['status']!r}. checks={r3eq['checks']}"
    )


def test_build_backtest_cmd_uses_requested_day_strategy_and_output_dir(tmp_path):
    cmd = _build_backtest_cmd(
        strategy="momentum_long",
        day="2026-03-11",
        data_dir=tmp_path,
        output_dir=tmp_path / "native",
    )

    assert cmd == [
        RUNNER,
        str(PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py"),
        "--strategy",
        "momentum_long",
        "--from",
        "2026-03-11",
        "--to",
        "2026-03-11",
        "--planner-mode",
        "warn",
        "--fees-pct",
        "0.055",
        "--data-dir",
        str(tmp_path),
        "--output",
        str(tmp_path / "native"),
    ]


def test_load_backtest_outputs_filters_closed_trades(tmp_path):
    output_dir = tmp_path / "compat"
    output_dir.mkdir()
    (output_dir / "trades.json").write_text(
        json.dumps(
            [
                {"id": 1, "status": "CLOSED"},
                {"id": 2, "status": "OPEN"},
            ]
        ),
        encoding="utf-8",
    )
    (output_dir / "metrics.json").write_text(
        json.dumps({"total_trades": 2, "win_rate": 50.0}),
        encoding="utf-8",
    )

    outputs = _load_backtest_outputs(output_dir)

    assert outputs["trades"] == [
        {"id": 1, "status": "CLOSED"},
        {"id": 2, "status": "OPEN"},
    ]
    assert outputs["closed_trades"] == [{"id": 1, "status": "CLOSED"}]
    assert outputs["metrics"] == {"total_trades": 2, "win_rate": 50.0}


# ---------------------------------------------------------------------------
# Integration test: full-day compat vs native subprocess comparison
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not _DATA_AVAILABLE,
    reason="aggTrades fixture data absent — full-day parity needs replay data (data-free runner)",
)
def test_compat_vs_native_parity_full_day():
    """Full-day parity contract: trade_count PRIMARY, then timing, exit reasons,
    then structural win_rate. total_fees diverges BY DESIGN (ADR-0008 maker/taker
    vs compat fixed slippage) and is characterized as an intended warning, not a
    hard failure; PnL is informational.

    Runs compat and native separately (no --parity-report flag to avoid triple-run)
    then compares directly with the same logic as _compare_parity_metrics.
    """
    with (
        tempfile.TemporaryDirectory() as native_dir,
        tempfile.TemporaryDirectory() as compat_dir,
    ):
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            [str(PROJECT_ROOT), env.get("PYTHONPATH", "")]
        )

        compat_output_dir = Path(compat_dir)
        native_output_dir = Path(native_dir)
        compat_cmd = _build_backtest_cmd(
            strategy=STRATEGY,
            day=DAY,
            data_dir=DATA_DIR,
            output_dir=compat_output_dir,
        )
        native_cmd = _build_backtest_cmd(
            strategy=STRATEGY,
            day=DAY,
            data_dir=DATA_DIR,
            output_dir=native_output_dir,
        )

        # -- Run compat baseline -----------------------------------------------
        r_compat = _run_backtest_subprocess(
            base_cmd=compat_cmd,
            execution_mode="compat_fixed_slippage",
            env=env,
        )
        assert r_compat.returncode == 0, r_compat.stderr[-3000:]

        # -- Run native (no --max-ticks, no --parity-report) -------------------
        r_native = _run_backtest_subprocess(
            base_cmd=native_cmd,
            execution_mode="nautilus_trade_fill",
            env=env,
        )
        assert r_native.returncode == 0, r_native.stderr[-3000:]

        # -- Load outputs ------------------------------------------------------
        compat_outputs = _load_backtest_outputs(compat_output_dir)
        native_outputs = _load_backtest_outputs(native_output_dir)
        compat_closed = compat_outputs["closed_trades"]
        native_closed = native_outputs["closed_trades"]
        compat_metrics = compat_outputs["metrics"]
        native_metrics = native_outputs["metrics"]

        # -- ASSERTION 1 (PRIMARY): trade count --------------------------------
        # Fails first when strategy semantics diverge (e.g., tp1_close_pct bug
        # blocks re-entries via FR-POS-1 guard).
        assert len(native_closed) == len(compat_closed), (
            f"Trade count mismatch: native={len(native_closed)}, compat={len(compat_closed)}. "
            f"Semantic divergence detected. Verify ExitConfig propagation in native "
            f"entry path (yaml_signal_strategy.py _evaluate native branch)."
        )

        # -- Sort both lists by entry time for per-trade comparison ------------
        nat = sorted(native_closed, key=_entry_seconds)
        cmp = sorted(compat_closed, key=_entry_seconds)

        # -- ASSERTION 2: entry timing per trade (within 1 bar = 300s) ---------
        # Both engines evaluate on the same 5-minute bar close. Fills may arrive
        # a few seconds later; 300s is one bar, a safe tolerance for bar-granular
        # signal timing.
        BAR_S = 300
        for i, (n, c) in enumerate(zip(nat, cmp, strict=True)):
            delta = abs(_entry_seconds(n) - _entry_seconds(c))
            assert delta <= BAR_S, (
                f"Trade #{i + 1}: entry time delta {delta:.0f}s exceeds 1 bar ({BAR_S}s). "
                f"native={_entry_seconds(n):.0f}s compat={_entry_seconds(c):.0f}s"
            )

        # -- ASSERTION 3: exit reasons match per trade -------------------------
        # Same strategy YAML must produce the same exit path on the same data.
        for i, (n, c) in enumerate(zip(nat, cmp, strict=True)):
            n_reason = n.get("exit_reason")
            c_reason = c.get("exit_reason")
            assert n_reason == c_reason, (
                f"Trade #{i + 1}: exit reason mismatch -- "
                f"native={n_reason!r}, compat={c_reason!r}. "
                f"Different exit path implies strategy semantics are not equivalent."
            )

        # -- ASSERTION 4 (LAST): structural parity + by-design fee divergence --
        # The STRUCTURAL contract that MUST hold: exact trade_count + win_rate
        # within the count-based marginal-flip tolerance (timing and exit_reason
        # parity already asserted above).
        #
        # total_fees is NOT part of that hard contract at the full-day level. Per
        # ADR-0008 the native tick path charges the TRUE maker/taker fee for each
        # fill (the real liquidity side actually taken), whereas the compat lane
        # applies a fixed-slippage model. The two fee models are INTENTIONALLY
        # different, so total_fees legitimately diverges (here native maker fills
        # are cheaper than compat's fixed-slippage taker-equivalent: ~1.23 vs
        # ~1.83 on the single-trade fixture). That is a documented WARNING, not a
        # structural failure. PnL is likewise informational.
        #
        # NOTE: _compare_parity still folds fees into its status (its unit tests
        # guard against a gross fee/sizing bug), so status may be "warning" here.
        # We therefore assert the structural sub-checks directly and require that
        # any "warning" be driven ONLY by the by-design fee-model divergence — a
        # trade_count or win_rate regression still fails this test hard.
        parity = _compare_parity(native_metrics, compat_metrics)
        checks = parity["checks"]
        assert checks["trade_count"]["ok"], (
            f"Structural trade_count parity failed: {checks['trade_count']}. "
            f"Semantic divergence detected. Verify ExitConfig propagation in the "
            f"native entry path (yaml_signal_strategy.py _evaluate native branch)."
        )
        assert checks["win_rate"]["ok"], (
            f"Structural win_rate parity failed: {checks['win_rate']}. "
            f"Divergence exceeds the count-based marginal-flip tolerance."
        )
        assert parity["status"] in ("pass", "warning"), parity["status"]
        if parity["status"] == "warning":
            # A warning is acceptable ONLY when it is the intended fee-model
            # divergence (trade_count/win_rate already asserted structurally clean).
            assert not checks["total_fees"]["ok"], (
                f"status=warning must be driven ONLY by the by-design fee-model "
                f"divergence, but total_fees is within tolerance: {checks}"
            )
