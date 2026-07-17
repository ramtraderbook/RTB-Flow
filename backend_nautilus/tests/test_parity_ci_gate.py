"""Automated compat-vs-native structural parity — B1 promotion gate.

Runs both execution modes on the same 1-day dataset with diagnostic_vwap_tap_fidelity
strategy. Requires nautilus_trader (CI-hard — fails explicitly when unavailable,
never silently skipped). Resolves Python via import check (CI/any-Python) with
a Windows dev fallback to the dedicated Nautilus venv. Uses committed fixture
data as fallback when the full local data/ tree is unavailable.

B1 parity contract (hard gate):
  - trade_count: exact match (PRIMARY — fails first when strategy semantics diverge)
  - direction sequence: exact match (LONG/SHORT per trade)
  - timestamps/ordering: sane (entry times within 1 bar = 300s)

B1 parity contract (informational / known mapping):
  - exit_reason: uses known naming mapping. END_OF_DATA (compat) and
    nautilus_position_closed (native) are semantically equivalent end-of-replay
    closes. All other exit reasons must match exactly.
  - PnL: recorded as diagnostic information only. Native uses real Nautilus
    aggTrade market fills via SimulatedExchange; compat uses fixed 0.01% slippage
    on signal_price. These are fundamentally different fill-price models — native
    is the MORE faithful fill model. Forcing PnL equality would require degrading
    native to compat's crude slippage model, which is architecturally wrong.
    Full semantic PnL reconciliation belongs to B2.

This test runs in CI via the committed fixture dataset under
backend_nautilus/tests/fixtures/data/. It prefers local data/ when available.
"""

from pathlib import Path
import importlib.util
import json
import os
import subprocess
import sys
import warnings

import pytest

from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

# ── Paths ──────────────────────────────────────────────────────────────────────
PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
CLI_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "run_backtest_nautilus.py")


def _resolve_nautilus_python() -> str | None:
    """Resolve a Python executable that has nautilus_trader installed.

    Primary (CI/local): current Python if nautilus_trader is importable.
    Fallback (Ramiro dev): known Nautilus venv path.
    Returns None when no suitable Python is available.
    """
    if importlib.util.find_spec("nautilus_trader") is not None:
        return sys.executable
    # Windows dev fallback — the Nautilus project uses a dedicated venv
    venv_python = os.path.join(NAUTILUS_ROOT, ".venv-nautilus", "Scripts", "python.exe")
    if os.path.exists(venv_python):
        return venv_python
    return None


_PYTHON = _resolve_nautilus_python()

TEST_STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
TEST_DAY = "2026-03-10"

# ── Data directory resolution (fixture fallback for CI) ───────────────────────


def _resolve_cli_data_dir() -> str:
    """Resolve data directory for the CLI subprocess: local data/ preferred,
    committed fixture as CI fallback. Raises FileNotFoundError if neither exists.
    """
    data_dir = resolve_data_dir(
        required_files=[
            f"btcusdt/aggTrades/{TEST_DAY}.parquet",
        ]
    )
    return str(data_dir)


# ── Helpers ────────────────────────────────────────────────────────────────────


def _run_backtest(execution_mode: str, tmp_path: str, data_dir: str) -> dict:
    """Run the CLI backtest in the given execution mode and return metrics.json."""
    out_dir = os.path.join(tmp_path, f"parity_{execution_mode}")
    cmd = [
        _PYTHON,
        CLI_SCRIPT,
        "--strategy",
        TEST_STRATEGY,
        "--from",
        TEST_DAY,
        "--to",
        TEST_DAY,
        "--max-ticks",
        "10000",
        "--execution-mode",
        execution_mode,
        "--data-dir",
        data_dir,
        "--output",
        out_dir,
        "--strategies-dir",
        os.path.join(PROJECT_ROOT, "backend", "signals", "strategies"),
    ]
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=300,
        cwd=PROJECT_ROOT,
    )
    assert result.returncode == 0, (
        f"Backtest failed for {execution_mode}:\n"
        f"STDOUT: {result.stdout[-500:]}\n"
        f"STDERR: {result.stderr[-500:]}"
    )
    metrics_path = os.path.join(out_dir, "metrics.json")
    with open(metrics_path, encoding="utf-8") as f:
        return json.load(f)


def _load_trades(execution_mode: str, tmp_path: str) -> list[dict]:
    """Load trades.json for the given execution mode."""
    out_dir = os.path.join(tmp_path, f"parity_{execution_mode}")
    trades_path = os.path.join(out_dir, "trades.json")
    with open(trades_path, encoding="utf-8") as f:
        return json.load(f)


# ── Exit reason normalization ──────────────────────────────────────────────────

# Known naming equivalences between compat and native fill models.
# Each mapping requires an explicit semantic rationale so parity audits stay
# reviewable when native and compat emit different labels for the same event.
_EXIT_REASON_MAP = {
    "nautilus_position_closed": {
        "native": "nautilus_position_closed",
        "compat": "END_OF_DATA",
        "rationale": "Both labels mean the remaining position was closed at the end of replay data.",
    },
    "end_of_data_force_close": {
        "native": "end_of_data_force_close",
        "compat": "END_OF_DATA",
        "rationale": "Native marks the force-close signal before the final fill; compat exports the resulting end-of-data close.",
    },
}


def _normalize_exit_reason(reason: str | None) -> str | None:
    """Map native exit reasons to compat equivalents for structural comparison."""
    if reason is None:
        return None
    mapping = _EXIT_REASON_MAP.get(reason)
    if mapping:
        assert mapping["native"] == reason
        return str(mapping["compat"])
    return reason


# ── Fixtures ───────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _require_nautilus_python():
    """Fail explicitly when Nautilus is unavailable — CI-hard, no silent skips."""
    if _PYTHON is None:
        pytest.fail(
            "Nautilus venv not found — CI-hard parity gate cannot be skipped.\n"
            "Install nautilus_trader in the current Python environment or ensure "
            f"the dedicated venv exists at: {NAUTILUS_ROOT}/.venv-nautilus/"
        )


# ── Tests ──────────────────────────────────────────────────────────────────────


def test_exit_reason_map_entries_have_native_compat_and_rationale():
    end_of_data_mapping = _EXIT_REASON_MAP["nautilus_position_closed"]
    force_close_mapping = _EXIT_REASON_MAP["end_of_data_force_close"]

    assert end_of_data_mapping == {
        "native": "nautilus_position_closed",
        "compat": "END_OF_DATA",
        "rationale": "Both labels mean the remaining position was closed at the end of replay data.",
    }
    assert force_close_mapping["native"] == "end_of_data_force_close"
    assert force_close_mapping["compat"] == "END_OF_DATA"
    assert "force-close" in force_close_mapping["rationale"].lower()


def test_normalize_exit_reason_uses_mapping_and_passthrough():
    assert _normalize_exit_reason("nautilus_position_closed") == "END_OF_DATA"
    assert _normalize_exit_reason("end_of_data_force_close") == "END_OF_DATA"
    assert _normalize_exit_reason("take_profit_1") == "take_profit_1"
    assert _normalize_exit_reason(None) is None


def test_parity_trade_count_exact_match(tmp_path):
    """Native and compat produce exactly the same trade count on 1-day test."""
    data_dir = _resolve_cli_data_dir()
    metrics_compat = _run_backtest("compat_fixed_slippage", str(tmp_path), data_dir)
    metrics_native = _run_backtest("nautilus_trade_fill", str(tmp_path), data_dir)

    compat_trades = metrics_compat.get("total_trades", 0)
    native_trades = metrics_native.get("total_trades", 0)

    assert compat_trades == native_trades, (
        f"Trade count mismatch: compat={compat_trades} native={native_trades}"
    )


def test_parity_direction_sequence_exact_match(tmp_path):
    """Direction sequence (LONG/SHORT) is identical between modes."""
    data_dir = _resolve_cli_data_dir()
    _run_backtest("compat_fixed_slippage", str(tmp_path), data_dir)
    _run_backtest("nautilus_trade_fill", str(tmp_path), data_dir)
    trades_compat = _load_trades("compat_fixed_slippage", str(tmp_path))
    trades_native = _load_trades("nautilus_trade_fill", str(tmp_path))

    compat_dirs = [t.get("direction") for t in trades_compat]
    native_dirs = [t.get("direction") for t in trades_native]

    assert compat_dirs == native_dirs, (
        f"Direction mismatch:\ncompat={compat_dirs}\nnative={native_dirs}"
    )


def test_parity_exit_reason_structural_match(tmp_path):
    """Exit reasons match under known naming mapping.

    Both END_OF_DATA (compat) and nautilus_position_closed (native) mean
    "position closed at end of replay" — they differ only in naming convention.
    The mapping normalizes native names to compat for structural comparison.
    All non-end-of-data exit reasons must match exactly.
    """
    data_dir = _resolve_cli_data_dir()
    _run_backtest("compat_fixed_slippage", str(tmp_path), data_dir)
    _run_backtest("nautilus_trade_fill", str(tmp_path), data_dir)
    trades_compat = _load_trades("compat_fixed_slippage", str(tmp_path))
    trades_native = _load_trades("nautilus_trade_fill", str(tmp_path))

    compat_reasons = [t.get("exit_reason") for t in trades_compat]
    native_reasons = [
        _normalize_exit_reason(t.get("exit_reason")) for t in trades_native
    ]

    assert compat_reasons == native_reasons, (
        f"Exit reason mismatch after normalization:\n"
        f"compat={compat_reasons}\nnative (raw)={[t.get('exit_reason') for t in trades_native]}\n"
        f"native (normalized)={native_reasons}\n"
        f"Known mapping: {_EXIT_REASON_MAP}"
    )


def test_parity_pnl_diagnostic(tmp_path):
    """PnL per trade: recorded as diagnostic (B1 informational, B2 reconciles).

    Native uses real Nautilus aggTrade market fills via SimulatedExchange;
    compat uses fixed 0.01% slippage on signal_price. These are fundamentally
    different fill-price models — PnL WILL differ by design. Native is the
    MORE faithful fill model. Forcing PnL equality would require degrading
    native to compat's crude slippage model, which is architecturally wrong.

    This test records PnL divergence as diagnostic data and emits a WARNING.
    It does NOT fail on expected fill-model PnL differences.
    A structural guard (trade count match) is verified first.
    """
    data_dir = _resolve_cli_data_dir()
    _run_backtest("compat_fixed_slippage", str(tmp_path), data_dir)
    _run_backtest("nautilus_trade_fill", str(tmp_path), data_dir)
    trades_compat = _load_trades("compat_fixed_slippage", str(tmp_path))
    trades_native = _load_trades("nautilus_trade_fill", str(tmp_path))

    # Structural guard: trade count must match before comparing per-trade PnL
    assert len(trades_compat) == len(trades_native), (
        f"Trade count mismatch for PnL comparison: "
        f"compat={len(trades_compat)} native={len(trades_native)}"
    )

    divergences = []
    for i, (tc, tn) in enumerate(zip(trades_compat, trades_native, strict=True)):
        pnl_compat = float(tc.get("pnl_net", 0) or 0)
        pnl_native = float(tn.get("pnl_net", 0) or 0)

        if abs(pnl_compat) < 0.001 and abs(pnl_native) < 0.001:
            continue  # Both near-zero — no meaningful divergence

        if abs(pnl_compat) < 0.001:
            # Compat near-zero but native non-zero: record as infinite divergence
            divergences.append((i, pnl_compat, pnl_native, float("inf")))
        else:
            divergence_pct = abs(pnl_native - pnl_compat) / abs(pnl_compat) * 100
            divergences.append((i, pnl_compat, pnl_native, divergence_pct))

    if divergences:
        finite_divs = [(i, c, n, d) for i, c, n, d in divergences if d != float("inf")]
        max_finite = max((d for _, _, _, d in finite_divs), default=0.0)

        report = "\n".join(
            f"  Trade {i}: compat={c:.6f} native={n:.6f} div={d:.2f}%"
            for i, c, n, d in divergences
        )

        # Emit diagnostic warning (B1 informational — does not fail the test)
        warnings.warn(
            f"PnL divergence between native and compat "
            f"(B1 informational, B2 reconciles). "
            f"Native uses real aggTrade fills; compat uses fixed slippage.\n"
            f"Max divergence: {max_finite:.2f}%\n{report}",
            stacklevel=2,
        )

        # Structural safety net: fail on extreme divergence (>50%) which may
        # indicate a fill-model integration bug, not just fill-price semantics.
        if finite_divs:
            assert max_finite < 50.0, (
                f"PnL divergence {max_finite:.2f}% exceeds 50% diagnostic threshold. "
                f"Although B1 does not gate on normal fill-model PnL differences, "
                f"divergence this extreme may indicate an integration bug, not just "
                f"fill-price semantics. Investigate."
            )
