"""Tests A1 — loader + returns convention del modulo de robustez.

Corre con: .venv-nautilus/Scripts/python.exe -m pytest
backend_nautilus/tests/test_robustness_loader.py -v
"""

from __future__ import annotations

import json
import math
import os
import statistics

import numpy as np
import pytest

from backend_nautilus.analysis.contracts import RobustnessInputError
from backend_nautilus.analysis.loader import load_run
from backend_nautilus.analysis.returns import sharpe, trade_returns

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures", "robustness_min_run")

_TRADE_FIELDS = (
    "id",
    "strategy_name",
    "direction",
    "entry_time",
    "entry_price",
    "exit_time",
    "exit_price",
    "exit_reason",
    "pnl_gross",
    "pnl_net",
    "pnl_pct",
    "duration_seconds",
    "max_favorable",
    "max_adverse",
    "convergence_score",
    "market_mode",
    "position_size_usdt",
    "leverage",
    "entry_fee",
    "exit_fee",
    "is_partial",
)


def test_valid_load_populates_all_trade_fields_and_capital():
    inputs = load_run(FIXTURE_DIR)

    assert inputs.initial_capital == 1000.0
    assert inputs.strategy == "robustness_fixture_min"
    assert len(inputs.trades) == 6

    for trade in inputs.trades:
        for field in _TRADE_FIELDS:
            assert getattr(trade, field) is not None or field == "duration_seconds"

    # Cross-check contra el fixture crudo (los 21 campos del spec) para el
    # trade id=1, sin depender del orden del JSON en disco.
    fixture_path = os.path.join(FIXTURE_DIR, "trades.json")
    with open(fixture_path, "r", encoding="utf-8") as fh:
        raw_trades = json.load(fh)
    raw_trade_1 = next(t for t in raw_trades if t["id"] == 1)

    trade_1 = next(t for t in inputs.trades if t.id == 1)
    for field in _TRADE_FIELDS:
        assert getattr(trade_1, field) == raw_trade_1[field]

    assert len(inputs.equity) == 6
    first_point = inputs.equity[0]
    assert first_point.trade_id == 1
    assert first_point.equity == 1010.0


def test_missing_equity_file_raises_robustness_input_error(tmp_path):
    # Copiar solo trades.json + metrics.json, omitir equity.json a proposito.
    for filename in ("trades.json", "metrics.json"):
        src = os.path.join(FIXTURE_DIR, filename)
        with open(src, "r", encoding="utf-8") as fh:
            content = fh.read()
        with open(tmp_path / filename, "w", encoding="utf-8") as fh:
            fh.write(content)

    with pytest.raises(RobustnessInputError) as excinfo:
        load_run(str(tmp_path))

    assert "equity.json" in str(excinfo.value)


def test_missing_metrics_file_raises_robustness_input_error(tmp_path):
    # trades.json + equity.json presentes pero metrics.json ausente.
    for filename in ("trades.json", "equity.json"):
        src = os.path.join(FIXTURE_DIR, filename)
        with open(src, "r", encoding="utf-8") as fh:
            content = fh.read()
        with open(tmp_path / filename, "w", encoding="utf-8") as fh:
            fh.write(content)

    with pytest.raises(RobustnessInputError) as excinfo:
        load_run(str(tmp_path))

    assert "metrics.json" in str(excinfo.value)


def test_capital_override_used_when_metrics_lacks_capital(tmp_path):
    trades_path = tmp_path / "trades.json"
    metrics_path = tmp_path / "metrics.json"
    equity_path = tmp_path / "equity.json"

    trades_path.write_text("[]", encoding="utf-8")
    metrics_path.write_text(
        json.dumps(
            {
                "strategy": "no_capital_run",
                "execution_mode": "nautilus_trade_fill",
                "validation_status": "VALIDATED",
            }
        ),
        encoding="utf-8",
    )
    equity_path.write_text("[]", encoding="utf-8")

    inputs = load_run(str(tmp_path), capital_override=777.0)
    assert inputs.initial_capital == 777.0


def test_no_capital_and_no_override_raises(tmp_path):
    trades_path = tmp_path / "trades.json"
    metrics_path = tmp_path / "metrics.json"
    equity_path = tmp_path / "equity.json"

    trades_path.write_text("[]", encoding="utf-8")
    metrics_path.write_text(json.dumps({"strategy": "no_capital_run"}), encoding="utf-8")
    equity_path.write_text("[]", encoding="utf-8")

    with pytest.raises(RobustnessInputError):
        load_run(str(tmp_path))


def test_canonical_ordering_by_entry_time_and_id():
    inputs = load_run(FIXTURE_DIR)
    ids_in_order = [t.id for t in inputs.trades]
    assert ids_in_order == [1, 2, 3, 4, 5, 6]

    entry_times = [t.entry_time for t in inputs.trades]
    assert entry_times == sorted(entry_times)


def test_trade_returns_equals_pnl_net_over_initial_capital():
    inputs = load_run(FIXTURE_DIR)
    returns = trade_returns(inputs.trades, inputs.initial_capital)

    expected = np.array(
        [t.pnl_net / inputs.initial_capital for t in inputs.trades], dtype=float
    )
    np.testing.assert_array_equal(returns, expected)

    # Cross-check contra los valores conocidos del fixture (id 1..6 en orden).
    known_pnls = [10.0, -5.0, 20.0, 15.0, -8.0, 3.0]
    known_expected = np.array([p / 1000.0 for p in known_pnls], dtype=float)
    np.testing.assert_array_equal(returns, known_expected)


# ── G8 (LOW, judgment-day) — initial_capital must be guarded > 0 ───────────


def _write_fixture_with_capital(tmp_path, capital) -> str:
    trades_path = tmp_path / "trades.json"
    metrics_path = tmp_path / "metrics.json"
    equity_path = tmp_path / "equity.json"

    trades_path.write_text("[]", encoding="utf-8")
    metrics_path.write_text(
        json.dumps(
            {
                "strategy": "bad_capital_run",
                "capital": capital,
                "execution_mode": "nautilus_trade_fill",
                "validation_status": "VALIDATED",
            }
        ),
        encoding="utf-8",
    )
    equity_path.write_text("[]", encoding="utf-8")
    return str(tmp_path)


def test_loader_rejects_zero_capital(tmp_path):
    source_dir = _write_fixture_with_capital(tmp_path, 0.0)
    with pytest.raises(RobustnessInputError):
        load_run(source_dir)


def test_loader_rejects_negative_capital(tmp_path):
    source_dir = _write_fixture_with_capital(tmp_path, -100.0)
    with pytest.raises(RobustnessInputError):
        load_run(source_dir)


def test_trade_returns_rejects_non_positive_capital():
    """G8 defensive guard: trade_returns must fail loud (RobustnessInputError),
    never silently sign-flip or raise a raw ZeroDivisionError."""
    inputs = load_run(FIXTURE_DIR)
    with pytest.raises(RobustnessInputError):
        trade_returns(inputs.trades, 0.0)
    with pytest.raises(RobustnessInputError):
        trade_returns(inputs.trades, -50.0)


def test_trade_returns_nets_out_haircut_cost_usdt(tmp_path):
    """WU3 (H-c): trade_returns must be (pnl_net - haircut_cost_usdt) / capital,
    strictly LESS than the raw pnl_net/capital basis when haircut > 0."""
    _write_run_with_trade(tmp_path, {"pnl_net": 10.0, "haircut_cost_usdt": 2.0})

    inputs = load_run(str(tmp_path))
    returns = trade_returns(inputs.trades, inputs.initial_capital)

    raw_return = 10.0 / inputs.initial_capital
    expected_adjusted_return = (10.0 - 2.0) / inputs.initial_capital

    assert returns[0] == pytest.approx(expected_adjusted_return)
    assert returns[0] < raw_return


def test_sharpe_uses_ddof1_and_sqrt365_scaling():
    inputs = load_run(FIXTURE_DIR)
    returns = trade_returns(inputs.trades, inputs.initial_capital)

    computed = sharpe(returns)

    # Cross-check independiente via el modulo stdlib `statistics` (ddof=1 es
    # la definicion de `statistics.stdev`), sin reusar la formula de sharpe().
    # Mirror of BacktestMetrics.calculate() → fixed sqrt(365) 24/7 crypto calendar.
    mean_r = statistics.mean(returns.tolist())
    std_r = statistics.stdev(returns.tolist())
    expected = (mean_r / std_r) * math.sqrt(365)

    assert computed == pytest.approx(expected, rel=1e-9)


def test_sharpe_degenerate_guards_return_zero():
    assert sharpe(np.array([], dtype=float)) == 0.0
    assert sharpe(np.array([0.01], dtype=float)) == 0.0
    assert sharpe(np.array([0.01, 0.01, 0.01], dtype=float)) == 0.0  # std=0


def test_empty_trades_does_not_raise(tmp_path):
    trades_path = tmp_path / "trades.json"
    metrics_path = tmp_path / "metrics.json"
    equity_path = tmp_path / "equity.json"

    trades_path.write_text("[]", encoding="utf-8")
    metrics_path.write_text(
        json.dumps(
            {
                "capital": 500.0,
                "strategy": "empty_run",
                "date_from": "2026-01-01",
                "date_to": "2026-01-02",
                "execution_mode": "nautilus_trade_fill",
                "validation_status": "VALIDATED",
            }
        ),
        encoding="utf-8",
    )
    equity_path.write_text("[]", encoding="utf-8")

    inputs = load_run(str(tmp_path))
    assert inputs.trades == []
    assert inputs.initial_capital == 500.0


# ── G2 — fidelity guard (judgment-day round 1) ───────────────────────────────


def _write_run(tmp_path, *, execution_mode="nautilus_trade_fill", validation_status="VALIDATED"):
    trades_path = tmp_path / "trades.json"
    metrics_path = tmp_path / "metrics.json"
    equity_path = tmp_path / "equity.json"

    trades_path.write_text("[]", encoding="utf-8")
    metrics = {
        "capital": 500.0,
        "strategy": "fidelity_probe",
        "date_from": "2026-01-01",
        "date_to": "2026-01-02",
    }
    if execution_mode is not None:
        metrics["execution_mode"] = execution_mode
    if validation_status is not None:
        metrics["validation_status"] = validation_status
    metrics_path.write_text(json.dumps(metrics), encoding="utf-8")
    equity_path.write_text("[]", encoding="utf-8")


def test_load_run_rejects_non_nautilus_trade_fill_execution_mode(tmp_path):
    _write_run(tmp_path, execution_mode="compat_fixed_slippage")

    with pytest.raises(RobustnessInputError, match="execution_mode"):
        load_run(str(tmp_path))


def test_load_run_rejects_non_validated_status(tmp_path):
    _write_run(tmp_path, validation_status="WARNING")

    with pytest.raises(RobustnessInputError, match="validation_status"):
        load_run(str(tmp_path))


def test_load_run_rejects_missing_fidelity_fields(tmp_path):
    _write_run(tmp_path, execution_mode=None, validation_status=None)

    with pytest.raises(RobustnessInputError, match="execution_mode"):
        load_run(str(tmp_path))


def test_load_run_accepts_valid_fidelity_fields(tmp_path):
    _write_run(tmp_path)

    inputs = load_run(str(tmp_path))
    assert inputs.metrics["execution_mode"] == "nautilus_trade_fill"
    assert inputs.metrics["validation_status"] == "VALIDATED"


def test_load_run_require_fidelity_false_bypasses_guard(tmp_path):
    _write_run(tmp_path, execution_mode="compat_fixed_slippage", validation_status="WARNING")

    # Explicit opt-out — used only by internal call sites (e.g. WFO fold_runner)
    # that perform their own, more specific fidelity guard right after.
    inputs = load_run(str(tmp_path), require_fidelity=False)
    assert inputs.metrics["execution_mode"] == "compat_fixed_slippage"


# ── GROUP E1 (judgment-day round 3) — input validation, fail-loud ───────────


def _write_run_with_trade(tmp_path, trade_overrides: dict):
    trades_path = tmp_path / "trades.json"
    metrics_path = tmp_path / "metrics.json"
    equity_path = tmp_path / "equity.json"

    base_trade = {
        "id": 1,
        "strategy_name": "fidelity_probe",
        "direction": "LONG",
        "entry_time": 1700000000000,
        "exit_time": 1700000300000,
        "entry_price": 50000.0,
        "exit_price": 50010.0,
        "exit_reason": "tp",
        "pnl_gross": 10.0,
        "pnl_net": 10.0,
        "pnl_pct": 0.01,
        "duration_seconds": 300.0,
        "max_favorable": 10.0,
        "max_adverse": 0.0,
        "convergence_score": 1,
        "market_mode": "RANGE",
        "position_size_usdt": 1000.0,
        "leverage": 5,
        "entry_fee": 0.5,
        "exit_fee": 0.5,
        "is_partial": False,
    }
    base_trade.update(trade_overrides)
    trades_path.write_text(json.dumps([base_trade]), encoding="utf-8")
    metrics_path.write_text(
        json.dumps(
            {
                "capital": 500.0,
                "strategy": "fidelity_probe",
                "date_from": "2026-01-01",
                "date_to": "2026-01-02",
                "execution_mode": "nautilus_trade_fill",
                "validation_status": "VALIDATED",
            }
        ),
        encoding="utf-8",
    )
    equity_path.write_text("[]", encoding="utf-8")


def test_null_pnl_net_raises_robustness_input_error_not_type_error(tmp_path):
    """A trade with `pnl_net=None` used to reach `returns.trade_returns` /
    trade sort as a raw `TypeError`, not a clear `RobustnessInputError`."""
    _write_run_with_trade(tmp_path, {"pnl_net": None})

    with pytest.raises(RobustnessInputError, match="pnl_net"):
        load_run(str(tmp_path))


def test_non_numeric_pnl_net_raises_robustness_input_error(tmp_path):
    _write_run_with_trade(tmp_path, {"pnl_net": "not-a-number"})

    with pytest.raises(RobustnessInputError, match="pnl_net"):
        load_run(str(tmp_path))


def test_nan_pnl_net_raises_robustness_input_error(tmp_path):
    """judgment-day round 3 re-judge (FIX 2): `float('nan')` IS a `float`
    instance, so the isinstance-only check let a NaN pnl_net slip through
    and silently NaN-poison the bootstrap/permutation CIs downstream."""
    _write_run_with_trade(tmp_path, {"pnl_net": float("nan")})

    with pytest.raises(RobustnessInputError, match="pnl_net"):
        load_run(str(tmp_path))


def test_infinite_pnl_net_raises_robustness_input_error(tmp_path):
    _write_run_with_trade(tmp_path, {"pnl_net": float("inf")})

    with pytest.raises(RobustnessInputError, match="pnl_net"):
        load_run(str(tmp_path))


def test_huge_int_pnl_net_raises_robustness_input_error(tmp_path):
    """A JSON integer literal too large for a double (json.loads yields a
    Python int) makes float(pnl_net) raise OverflowError; it must be
    classified as malformed input, not escape as an unclassified crash."""
    _write_run_with_trade(tmp_path, {"pnl_net": 10**400})

    with pytest.raises(RobustnessInputError, match="pnl_net"):
        load_run(str(tmp_path))


def test_zero_pnl_net_is_accepted(tmp_path):
    """A finite pnl_net of exactly 0 must still pass the guard."""
    _write_run_with_trade(tmp_path, {"pnl_net": 0.0})

    inputs = load_run(str(tmp_path))

    assert inputs.trades[0].pnl_net == 0.0


def test_missing_entry_time_raises_robustness_input_error(tmp_path):
    _write_run_with_trade(tmp_path, {"entry_time": None})

    with pytest.raises(RobustnessInputError, match="entry_time"):
        load_run(str(tmp_path))


# ── FIX A1(b): loader must SKIP the end-of-data synthetic close, not raise ─────

def _write_run_with_trades(tmp_path, trades: list[dict]):
    """Write a run whose trades.json is exactly `trades` (VALIDATED metrics)."""
    (tmp_path / "trades.json").write_text(json.dumps(trades), encoding="utf-8")
    (tmp_path / "metrics.json").write_text(
        json.dumps(
            {
                "capital": 500.0,
                "strategy": "eod_probe",
                "date_from": "2026-01-01",
                "date_to": "2026-01-02",
                "execution_mode": "nautilus_trade_fill",
                "validation_status": "VALIDATED",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "equity.json").write_text("[]", encoding="utf-8")


def _normal_trade(**overrides) -> dict:
    base = {
        "id": 1,
        "strategy_name": "eod_probe",
        "direction": "LONG",
        "entry_time": 1700000000000,
        "exit_time": 1700000300000,
        "entry_price": 50000.0,
        "exit_price": 50010.0,
        "exit_reason": "tp",
        "pnl_gross": 10.0,
        "pnl_net": 10.0,
        "pnl_pct": 0.01,
        "duration_seconds": 300.0,
        "max_favorable": 10.0,
        "max_adverse": 0.0,
        "convergence_score": 1,
        "market_mode": "RANGE",
        "position_size_usdt": 1000.0,
        "leverage": 5,
        "entry_fee": 0.5,
        "exit_fee": 0.5,
        "is_partial": False,
    }
    base.update(overrides)
    return base


def _eod_synthetic_row(**overrides) -> dict:
    """The end-of-data synthetic close row: marker + pnl_net=None."""
    row = _normal_trade(
        id=2,
        entry_time=1700000600000,
        exit_time=1700000900000,
        exit_reason="END_OF_DATA",
        pnl_net=None,
        pnl_gross=None,
    )
    row["exit_source"] = "native_end_of_data_synthetic"
    row.update(overrides)
    return row


def test_load_run_skips_eod_synthetic_row_without_raising(tmp_path):
    """(ii) An older trades.json carrying the EOD-synthetic row (pnl_net null)
    must be ingestible: the row is SKIPPED, the normal trade survives."""
    _write_run_with_trades(tmp_path, [_normal_trade(), _eod_synthetic_row()])

    inputs = load_run(str(tmp_path))

    assert len(inputs.trades) == 1
    assert inputs.trades[0].id == 1
    assert inputs.trades[0].pnl_net == 10.0


def test_load_run_still_raises_on_null_pnl_without_eod_marker(tmp_path):
    """(iii) A genuinely malformed row — pnl_net None but NO EOD marker — must
    STILL raise; the skip must not weaken the real guard."""
    bad = _normal_trade(id=3, pnl_net=None)  # no exit_source marker
    _write_run_with_trades(tmp_path, [_normal_trade(), bad])

    with pytest.raises(RobustnessInputError, match="pnl_net"):
        load_run(str(tmp_path))


# ── FIX 2a/2d: writer excludes ONLY the EOD-synthetic row (marker AND None) ─────

def test_writer_excludes_only_eod_synthetic_row():
    """FIX 2a: the EOD-synthetic close (marker AND pnl_net None) is the ONLY row the
    writer drops. A normal closed trade is always kept."""
    from scripts.run_backtest_nautilus import _persistable_trades

    persisted = _persistable_trades([_normal_trade(id=1), _eod_synthetic_row(id=2)])
    assert [t["id"] for t in persisted] == [1]


# ── WU3 (H-c) — haircut_cost_usdt: back-compat default, fail-loud validation ─


def test_missing_haircut_cost_usdt_defaults_to_zero(tmp_path):
    """Compat/legacy fixtures that predate WU1/WU3 don't carry the field at
    all — the loader must default it to 0.0, not raise."""
    _write_run_with_trade(tmp_path, {})  # base trade has no haircut_cost_usdt key

    inputs = load_run(str(tmp_path))

    assert inputs.trades[0].haircut_cost_usdt == 0.0


def test_haircut_cost_usdt_parsed_when_present(tmp_path):
    _write_run_with_trade(tmp_path, {"haircut_cost_usdt": 1.25})

    inputs = load_run(str(tmp_path))

    assert inputs.trades[0].haircut_cost_usdt == 1.25


def test_negative_haircut_cost_usdt_raises(tmp_path):
    _write_run_with_trade(tmp_path, {"haircut_cost_usdt": -0.5})

    with pytest.raises(RobustnessInputError, match="haircut_cost_usdt"):
        load_run(str(tmp_path))


def test_nan_haircut_cost_usdt_raises(tmp_path):
    _write_run_with_trade(tmp_path, {"haircut_cost_usdt": float("nan")})

    with pytest.raises(RobustnessInputError, match="haircut_cost_usdt"):
        load_run(str(tmp_path))


def test_infinite_haircut_cost_usdt_raises(tmp_path):
    _write_run_with_trade(tmp_path, {"haircut_cost_usdt": float("inf")})

    with pytest.raises(RobustnessInputError, match="haircut_cost_usdt"):
        load_run(str(tmp_path))


def test_non_numeric_haircut_cost_usdt_raises(tmp_path):
    _write_run_with_trade(tmp_path, {"haircut_cost_usdt": "not-a-number"})

    with pytest.raises(RobustnessInputError, match="haircut_cost_usdt"):
        load_run(str(tmp_path))


def test_zero_haircut_cost_usdt_is_accepted(tmp_path):
    _write_run_with_trade(tmp_path, {"haircut_cost_usdt": 0.0})

    inputs = load_run(str(tmp_path))

    assert inputs.trades[0].haircut_cost_usdt == 0.0


def test_writer_persists_non_eod_null_pnl_row_and_loader_raises(tmp_path):
    """FIX 2d: a NON-EOD pnl_net=None row is NOT silently dropped by the writer —
    it SURVIVES into trades.json, and load_run then raises RobustnessInputError on
    it (fail-loud restored). The genuine EOD-synthetic row IS still excluded."""
    from scripts.run_backtest_nautilus import _persistable_trades

    good = _normal_trade(id=1)
    eod = _eod_synthetic_row(id=2)
    malformed = _normal_trade(id=3, pnl_net=None)  # non-EOD null pnl → must survive

    persisted = _persistable_trades([good, eod, malformed])
    assert {t["id"] for t in persisted} == {1, 3}  # EOD dropped, malformed kept

    _write_run_with_trades(tmp_path, persisted)
    with pytest.raises(RobustnessInputError, match="pnl_net"):
        load_run(str(tmp_path))
