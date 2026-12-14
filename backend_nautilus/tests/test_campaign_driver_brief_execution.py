"""The Campaign driver must run Cribado/Replay/OOS/WFO with the brief's
declared execution economics, not silently with CLI defaults.

Uses the real target parsers (`run_backtest_nautilus._parse_args`,
`run_wfo_nautilus._parse_args`) to read back exactly what each spawned
process would run with. Invalid or unforwardable declarations fail closed
before any process is spawned.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from backend_nautilus.api._subprocess_job import output_suffix_argv  # noqa: E402
from backend_nautilus.campaign import driver as driver_module  # noqa: E402
from backend_nautilus.campaign.driver import CampaignDriver  # noqa: E402
from backend_nautilus.campaign.store import CampaignStore  # noqa: E402

_STRATEGY = "brief_exec_strategy"
_IS_FROM, _IS_TO = "2026-04-01", "2026-04-26"


class _Job:
    def __init__(self, output_path):
        self.output_path = output_path
        self.status = "done"
        self.error = None


class _Capture:
    def __init__(self, output_path: Path):
        self._output_path = output_path
        self.argv: list[str] | None = None
        self.calls = 0

    async def spawn(self, *, cli_script, cmd_args, output_filename_prefix, log_label,
                    metadata=None, allow_cache_flag: bool = False):
        self.calls += 1
        self.argv = [*cmd_args, *output_suffix_argv(self._output_path)]
        self._output_path.mkdir(parents=True, exist_ok=True)
        return _Job(self._output_path)


def _driver(tmp_path, brief: dict) -> tuple[CampaignDriver, _Capture]:
    db = str(tmp_path / "campaign.db")
    store = CampaignStore(db)
    store.ensure_schema()
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, "
        "is_from, is_to, oos_from, oos_to) VALUES ('camp1', 0, 'BTCUSDT', ?, ?, ?, ?, ?)",
        (json.dumps(brief), _IS_FROM, _IS_TO, "2026-05-01", "2026-05-31"),
    )
    con.execute("INSERT INTO campaign_candidates (candidate_id, campaign_id, state, yaml_sha256, created_at_ms, updated_at_ms) VALUES ('cand1', 'camp1', 'MINTED', 'fixture-hash', 0, 0)")
    con.commit()
    con.close()
    jobs = _Capture(tmp_path / "out" / "job.json")
    drv = CampaignDriver(
        store, campaign_id="camp1", candidate_id="cand1", strategy_name=_STRATEGY,
        strategies_dir=str(tmp_path / "strategies"), results_root=str(tmp_path / "results"),
        logs_dir=str(tmp_path / "logs"), job_manager=jobs,
    )
    return drv, jobs


def _backtest(drv, gate_id):
    return asyncio.run(drv._spawn_backtest(gate_id=gate_id, date_from=_IS_FROM,
                                           date_to=_IS_TO, poll_interval_s=0))


def _wfo(drv):
    return asyncio.run(drv._spawn_wfo(date_from=_IS_FROM, date_to=_IS_TO, poll_interval_s=0))


_FULL = {"reference_capital": 5000, "execution": {
    "leverage": 1, "fees_pct": 0.04, "maker_fees_pct": 0.015, "slippage_pct": 0.02,
    "execution_mode": "nautilus_trade_fill"}}


@pytest.mark.parametrize("gate_id", ["cribado", "replay", "oos"])
def test_backtest_stages_run_with_the_brief_economics(tmp_path, gate_id):
    from run_backtest_nautilus import _parse_args

    drv, jobs = _driver(tmp_path, _FULL)
    path, error = _backtest(drv, gate_id)
    assert error is None and path is not None
    args = _parse_args(jobs.argv)
    assert (args.capital, args.leverage) == (5000.0, 1)
    assert (args.fees_pct, args.slippage_pct) == (0.04, 0.02)
    expected_mode = "compat_fixed_slippage" if gate_id == "cribado" else "nautilus_trade_fill"
    assert args.execution_mode == expected_mode
    if gate_id == "cribado":
        # The cache evaluator ignores a maker flag (default 0.02%); none is sent
        assert "--maker-fees-pct" not in jobs.argv
    else:
        assert args.maker_fees_pct == 0.015


def test_wfo_runs_with_the_brief_economics(tmp_path):
    from run_wfo_nautilus import _parse_args

    brief = {"reference_capital": 5000, "execution": {
        "leverage": 1, "fees_pct": 0.04, "slippage_pct": 0.02,
        "maker_fees_pct": driver_module._WFO_FOLD_MAKER_FEES_PCT}}
    drv, jobs = _driver(tmp_path, brief)
    path, error = _wfo(drv)
    assert error is None and path is not None
    args = _parse_args(jobs.argv)
    assert (args.capital, args.leverage, args.fees_pct, args.slippage_pct) == (5000.0, 1, 0.04, 0.02)


def test_wfo_fold_maker_constant_matches_the_backtest_default():
    from run_backtest_nautilus import _parse_args

    default = _parse_args(["--strategy", "x", "--from", _IS_FROM, "--to", _IS_TO]).maker_fees_pct
    assert driver_module._WFO_FOLD_MAKER_FEES_PCT == default


def test_wfo_refuses_a_maker_fee_it_cannot_forward(tmp_path):
    drv, jobs = _driver(tmp_path, {"execution": {"maker_fees_pct": 0.015}})
    path, error = _wfo(drv)
    assert path is None and "maker_fees_pct" in error
    assert jobs.calls == 0


def test_legacy_execution_capital_is_forwarded(tmp_path):
    from run_backtest_nautilus import _parse_args

    drv, jobs = _driver(tmp_path, {"reference_capital": 1000, "execution": {
        "capital": 1000, "leverage": 5, "mode": "nautilus_trade_fill"}})
    path, error = _backtest(drv, "replay")
    assert error is None
    args = _parse_args(jobs.argv)
    assert (args.capital, args.leverage) == (1000.0, 5)


@pytest.mark.parametrize("brief, fragment", [
    ({"reference_capital": 1000, "execution": {"capital": 500}}, "capital"),
    ({"execution": {"leverage": True}}, "leverage"),
    ({"execution": {"leverage": 0}}, "leverage"),
    ({"execution": {"fees_pct": "0.05"}}, "fees_pct"),
    ({"execution": {"slippage_pct": -0.01}}, "slippage_pct"),
    ({"reference_capital": 0}, "capital"),
    ({"execution": {"execution_mode": "compat_fixed_slippage"}}, "execution_mode"),
    ({"execution": "not a mapping"}, "execution"),
    ({"execution": {"mode": []}}, "mode"),
    ({"execution": {"leverage": None}}, "null"),
    ({"reference_capital": None}, "null"),
    ({"execution": None}, "null"),
])
def test_invalid_declarations_fail_closed_without_spawning(tmp_path, brief, fragment):
    drv, jobs = _driver(tmp_path, brief)
    path, error = _backtest(drv, "replay")
    assert path is None and fragment in error
    assert jobs.calls == 0


def test_brief_without_execution_keeps_cli_defaults(tmp_path):
    from run_backtest_nautilus import _parse_args

    drv, jobs = _driver(tmp_path, {})
    path, error = _backtest(drv, "replay")
    assert error is None
    args = _parse_args(jobs.argv)
    assert (args.capital, args.leverage, args.fees_pct, args.maker_fees_pct, args.slippage_pct) == (
        500.0, 5, 0.055, 0.02, 0.01)
    assert "--capital" not in jobs.argv
