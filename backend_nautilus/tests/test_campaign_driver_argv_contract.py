"""Argv-contract test (judgment-day round 1, GRUPO A -- BLOCKER, both
judges): validates that the argv `CampaignDriver` actually constructs for
its real spawn path is accepted by the REAL argparse parser of the target
CLI -- without ever running a backtest/WFO subprocess.

Why this test exists (the gap it closes): all 51 pre-existing driver tests
(`test_campaign_driver.py`) substitute `_FakeJobManager`, which fabricates
the output artifact directly and never validates that the `cmd_args` the
driver built are accepted by the target CLI's real argument parser. Before
this fix, `JobManager.spawn()` (`backend_nautilus/api/_subprocess_job.py`)
unconditionally appended `--output <path> --yes` to EVERY spawned command,
but `scripts/run_backtest_nautilus.py` defined NO `--yes`/`-y` flag --
`_parse_args` aborted with `SystemExit(2)` ("unrecognized arguments: --yes")
before doing anything. Every driver-spawned CRIBADO/REPLAY/OOS run was
therefore DEAD ON ARRIVAL via the real spawn path; only caller-supplied
`StageInputs` artifacts ever worked. `run_wfo_nautilus.py` already defined
`--yes` and was unaffected.

Fix applied: `scripts/run_backtest_nautilus.py::_parse_args` now defines a
no-op `--yes`/`-y` flag (argv-contract parity with
`run_wfo_nautilus.py`/`run_scenarios_nautilus.py`, both of which use it to
skip an interactive confirmation prompt this CLI never had).

This test does NOT re-implement `JobManager.spawn()`'s argv-construction
logic (that would drift silently) -- it drives `CampaignDriver._spawn_
backtest`/`_spawn_wfo` for real (with a fake `JobManager` that only
CAPTURES `cmd_args`, mirroring `test_campaign_driver.py`'s `_FakeJobManager`
pattern), then appends the `--output <path> --yes` suffix via the SAME
shared helper `spawn()` itself uses --
`_subprocess_job.output_suffix_argv()` (judgment-day round 2, GRUPO B
SUGGESTION -- judge A: hand-coding a copy of the suffix here would let this
test silently drift from `spawn()`'s real construction, the exact failure
mode it exists to prevent) -- and feeds that full argv into the REAL
`_parse_args` of the target CLI. No subprocess, no Nautilus import, no
backtest execution.

EXTENSION (Phase 8, `campaign-governance-layer`): `SENSITIVITY_PASSED`
(`scripts/run_robustness.py`) was the ONLY post-MINTED stage without a real
spawn path -- `CampaignDriver._spawn_robustness` closes that gap, and this
CLI had the EXACT same `--yes` blind spot `run_backtest_nautilus.py` had
before its own fix above: `run_robustness.py` never defined `--yes`/`-y`,
so feeding it the `--output <path> --yes` suffix `JobManager.spawn()`
unconditionally appends would have aborted with `SystemExit(2)` before this
test class was added. Fixed the same way: a no-op `--yes`/`-y` flag on
`scripts/run_robustness.py::_parse_args`. `TestRobustnessCliAcceptsDriverArgv`
below drives `_spawn_robustness` for real (same `_ArgvCapturingJobManager`
pattern) and feeds the captured argv into `run_robustness.py`'s REAL
`_parse_args`."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_SCRIPTS_DIR = os.path.join(_PROJECT_ROOT, "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from backend_nautilus.api._subprocess_job import output_suffix_argv
from backend_nautilus.campaign.driver import CampaignDriver
from backend_nautilus.campaign.store import CampaignStore

_STRATEGY = "momentum_long"
_IS_FROM, _IS_TO = "2026-01-01", "2026-04-30"


def _make_store(tmp_path, name: str = "campaign.db") -> tuple[str, CampaignStore]:
    db_path = str(tmp_path / name)
    store = CampaignStore(db_path)
    store.ensure_schema()
    return db_path, store


def _seed_campaign(db_path: str, campaign_id: str) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, "
        "is_from, is_to, oos_from, oos_to) VALUES (?, 0, 'BTCUSDT', '{}', ?, ?, ?, ?)",
        (campaign_id, _IS_FROM, _IS_TO, "2026-05-01", "2026-05-31"),
    )
    con.execute("INSERT INTO campaign_candidates (candidate_id, campaign_id, state, yaml_sha256, created_at_ms, updated_at_ms) VALUES ('cand1', ?, 'MINTED', 'fixture-hash', 0, 0)", (campaign_id,))
    con.commit()
    con.close()


class _FakeJob:
    def __init__(self, output_path, *, status: str = "done", error: str | None = None):
        self.output_path = output_path
        self.status = status
        self.error = error


class _ArgvCapturingJobManager:
    """Captures the EXACT `cmd_args` the driver builds, and simulates
    `JobManager.spawn()`'s documented `--output <path> --yes` suffix -- the
    ONLY part of `_subprocess_job.py::JobManager.spawn()` this fake
    reproduces (deliberately not re-implementing the rest, e.g. the 409
    single-flight guard or the real `Popen` call -- this test is scoped to
    the argv contract alone)."""

    def __init__(self, output_path: Path):
        self._output_path = output_path
        self.captured_full_argv: list[str] | None = None

    async def spawn(self, *, cli_script, cmd_args, output_filename_prefix, log_label,
                     metadata=None, allow_cache_flag: bool = False):
        # Suffix JobManager.spawn() appends, built from the SAME shared
        # helper `spawn()` itself calls (`output_suffix_argv`) -- cannot
        # silently drift from the real construction (judgment-day round 2,
        # GRUPO B).
        self.captured_full_argv = [*cmd_args, *output_suffix_argv(self._output_path)]
        self._output_path.mkdir(parents=True, exist_ok=True)
        return _FakeJob(self._output_path, status="done")


def _run(coro):
    return asyncio.run(coro)


def _make_driver(store, tmp_path, *, job_manager) -> CampaignDriver:
    return CampaignDriver(
        store,
        campaign_id="camp1",
        candidate_id="cand1",
        strategy_name=_STRATEGY,
        strategies_dir=str(tmp_path / "strategies"),
        results_root=str(tmp_path / "results"),
        logs_dir=str(tmp_path / "logs"),
        job_manager=job_manager,
    )


class TestBacktestCliAcceptsDriverArgvForEveryBacktestFamilyStage:
    """CRIBADO/REPLAY/OOS all spawn `run_backtest_nautilus.py` via
    `CampaignDriver._spawn_backtest` -- one parametrized argv per gate_id,
    each with the EXACT `--output ... --yes` suffix JobManager.spawn()
    appends in production."""

    @pytest.mark.parametrize("gate_id", ["cribado", "replay", "oos"])
    def test_real_parser_accepts_the_exact_argv_the_driver_builds(self, tmp_path, gate_id):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        jobs = _ArgvCapturingJobManager(tmp_path / "out" / f"backtest_{gate_id}.json")
        driver = _make_driver(store, tmp_path, job_manager=jobs)

        _run(
            driver._spawn_backtest(
                gate_id=gate_id, date_from=_IS_FROM, date_to=_IS_TO, poll_interval_s=0
            )
        )
        assert jobs.captured_full_argv is not None

        from run_backtest_nautilus import _parse_args  # real target parser

        # Must NOT raise SystemExit (argparse error) -- the exact regression
        # this test exists to catch (GRUPO A: --yes was unrecognized before
        # the fix, `SystemExit(2)` "unrecognized arguments: --yes").
        args = _parse_args(jobs.captured_full_argv)
        assert args.strategy == _STRATEGY
        assert args.date_from == _IS_FROM
        assert args.date_to == _IS_TO
        assert args.yes is True
        if gate_id == "cribado":
            assert args.use_nautilus_cache is True
            # El screening por cache EXIGE `compat_fixed_slippage`: el CLI
            # aborta en RUNTIME con "Nautilus-native cache screening supports
            # only --execution-mode compat_fixed_slippage" si recibe el cache
            # con su default `nautilus_trade_fill`. argparse acepta la
            # combinacion invalida sin chistar, asi que el resto de este
            # archivo (que solo verifica que el argv PARSEE) no la detectaba:
            # se descubrio corriendo una campana real, donde TODO spawn de
            # Cribado moria. CLAUDE.md ya declara el par en "Terminologia
            # canonica de backtesting": Cribado = cache (+compat).
            assert args.execution_mode == "compat_fixed_slippage"
        else:
            assert args.use_nautilus_cache is False
            # Replay/OOS validan PnL: jamas en modo compat (baseline/debug),
            # siempre con los fills nativos del SimulatedExchange.
            assert args.execution_mode != "compat_fixed_slippage"


class TestWfoCliAcceptsDriverArgv:
    def test_real_parser_accepts_the_exact_argv_the_driver_builds(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        jobs = _ArgvCapturingJobManager(tmp_path / "out" / "wfo.json")
        driver = _make_driver(store, tmp_path, job_manager=jobs)

        _run(driver._spawn_wfo(date_from=_IS_FROM, date_to=_IS_TO, poll_interval_s=0))
        assert jobs.captured_full_argv is not None

        from run_wfo_nautilus import _parse_args  # real target parser

        args = _parse_args(jobs.captured_full_argv)
        assert args.strategy == _STRATEGY
        assert args.date_from == _IS_FROM
        assert args.date_to == _IS_TO
        assert args.yes is True


class TestRobustnessCliAcceptsDriverArgv:
    """`SENSITIVITY_PASSED` spawns `run_robustness.py` via `CampaignDriver.
    _spawn_robustness` (Phase 8, `campaign-governance-layer`) -- unlike the
    backtest-family/WFO stages, this CLI takes `--input <results dir>` +
    `--n-trials <n>`, not `--strategy`/`--strategies-dir`/`--from`/`--to`."""

    def test_real_parser_accepts_the_exact_argv_the_driver_builds(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        jobs = _ArgvCapturingJobManager(tmp_path / "out" / "robustness.json")
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        replay_dir = str(tmp_path / "replay_run")

        _run(
            driver._spawn_robustness(
                results_dir=replay_dir, n_trials=25, poll_interval_s=0
            )
        )
        assert jobs.captured_full_argv is not None

        from run_robustness import _parse_args  # real target parser

        # Must NOT raise SystemExit (argparse error) -- the exact regression
        # this test exists to catch: `run_robustness.py` never defined
        # `--yes`/`-y` before this fix, so `JobManager.spawn()`'s
        # unconditional `--output <path> --yes` suffix would have aborted
        # with `SystemExit(2)` ("unrecognized arguments: --yes") before this
        # spawn path could ever produce a real `robustness.json`.
        args = _parse_args(jobs.captured_full_argv)
        assert args.input == replay_dir
        assert args.n_trials == 25
        assert args.yes is True
