"""FIX A1(a): the persisted trades.json must EXCLUDE the end-of-data synthetic row.

`_save_outputs` writes trades.json. The end-of-data synthetic close
(exit_source="native_end_of_data_synthetic", pnl_net=None) exists only to keep the
last open-at-EOD position auditable in the ledger; metrics already drop it. If it is
persisted UNFILTERED, the robustness/WFO loader (`load_run`) rejects the pnl_net=None
row and a VALIDATED native run ending open becomes un-ingestible. This test exercises
the REAL `_save_outputs` and asserts the row never reaches trades.json — while every
normal trade (including a legitimate pnl_net=0.0 one) survives.
"""

from __future__ import annotations

import json

from scripts.run_backtest_nautilus import _save_outputs


def _normal_trade(**overrides) -> dict:
    base = {
        "id": 1,
        "pnl_net": 10.0,
        "entry_fee": 0.5,
        "exit_fee": 0.5,
        "exit_source": "native_tp",
        "exit_reason": "tp",
    }
    base.update(overrides)
    return base


def _eod_synthetic_row() -> dict:
    return {
        "id": 2,
        "pnl_net": None,
        "pnl_gross": None,
        "entry_fee": 0.5,
        "exit_fee": 0.0,
        "exit_source": "native_end_of_data_synthetic",
        "exit_reason": "END_OF_DATA",
    }


def _write_and_read(tmp_path, trades: list[dict]) -> list[dict]:
    _save_outputs(
        out_dir=str(tmp_path),
        strategy_name="eod_probe",
        date_from="2026-01-01",
        date_to="2026-01-02",
        capital=500.0,
        leverage=5,
        slippage_pct=0.0,
        fees_pct=0.0004,
        execution_mode="nautilus_trade_fill",
        trades=trades,
        metrics={"total_pnl": 10.0, "total_trades": 1},
        equity_curve=[],
    )
    with open(tmp_path / "trades.json", "r", encoding="utf-8") as fh:
        return json.load(fh)


def test_trades_json_excludes_eod_synthetic_row(tmp_path):
    persisted = _write_and_read(tmp_path, [_normal_trade(), _eod_synthetic_row()])

    ids = [t["id"] for t in persisted]
    assert ids == [1]
    assert all(t.get("exit_source") != "native_end_of_data_synthetic" for t in persisted)
    assert all(t.get("pnl_net") is not None for t in persisted)


def test_trades_json_keeps_legitimate_zero_pnl_trade(tmp_path):
    # A real pnl_net=0.0 trade (no marker) must NOT be dropped — the filter keys on
    # the marker / None, not on falsy PnL.
    persisted = _write_and_read(
        tmp_path, [_normal_trade(id=7, pnl_net=0.0), _eod_synthetic_row()]
    )

    ids = sorted(t["id"] for t in persisted)
    assert ids == [7]
    assert persisted[0]["pnl_net"] == 0.0
