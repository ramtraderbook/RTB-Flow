"""LB-04 refusal contract — legacy backtest execution retired (HTTP + CLI).

Covers the ``LB-04``/``LB-05`` work units of
docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md: the legacy execution endpoints
(``POST /api/backtest/run``, ``POST /api/backtest/cancel``) and the legacy
CLI (``scripts/run_backtest.py`` execution path) must refuse with an
explicit retirement contract BEFORE any side effect, while
``GET /api/backtest/status`` keeps its no-job ``{"status": "idle"}``
contract (planned-entrypoint table: no synthetic successful run, no
retirement code in the body) and the retained readers
(``GET /api/backtest/data-availability``, ``GET /api/backtest/runs*``)
keep their current behavior.

All tests are offline: no network, no services, no real data. The CLI tests
run in subprocesses with a scrubbed environment (no repo-local side effects
beyond gitignored ``data/`` state, disclosed in the unit evidence).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import routes as routes_module
from backend.api.routes import router

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CLI_SCRIPT = PROJECT_ROOT / "scripts" / "run_backtest.py"
GEN_CLI_SCRIPT = PROJECT_ROOT / "scripts" / "llm_generator.py"

RETIREMENT_CODE = "legacy_backtest_retired"
REPLACEMENT = "scripts/run_backtest_nautilus.py"

# Module names that must stay out of sys.modules when backend.api.routes is
# imported (the replay module is the legacy execution core; config/report are
# its eager companions from the pre-LB-03 import graph).
ROUTES_FORBIDDEN_MODULES = (
    "backend.backtest.replay",
    "backend.backtest.config",
    "backend.backtest.report",
)


def _scrubbed_env() -> dict[str, str]:
    """Minimal environment for offline subprocesses (Windows-safe)."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "WINDIR": os.environ.get("WINDIR", ""),
        "COMSPEC": os.environ.get("COMSPEC", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "BINANCE_API_KEY": "test",
        "BINANCE_API_SECRET": "test",
    }
    return env


@pytest.fixture()
def client(monkeypatch):
    """TestClient with NO app state: retained /backtest/runs* readers 503."""
    monkeypatch.setattr(routes_module, "_app_state", None)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


def _assert_retired_payload(payload: dict) -> None:
    """The machine-readable retirement contract shared by all three endpoints."""
    assert payload["success"] is False
    assert payload["status"] == "retired"
    assert payload["code"] == RETIREMENT_CODE
    assert isinstance(payload["message"], str) and payload["message"]
    assert payload["replacement"] == REPLACEMENT


# ────────────────────────────────────────────────────────────────────────
# (a) run/cancel refuse with 410; status keeps the no-job contract
# ────────────────────────────────────────────────────────────────────────


class TestExecutionEndpointsRefusal:
    def test_post_run_returns_410_with_payload(self, client) -> None:
        resp = client.post("/api/backtest/run")
        assert resp.status_code == 410
        _assert_retired_payload(resp.json()["detail"])

    def test_get_status_returns_200_idle_no_job_shape(self, client) -> None:
        """LB-05 restoration: the plan's planned-entrypoint contract keeps the
        no-job ``{"status":"idle"}`` shape — no synthetic successful run and
        no retirement code in the body (a04a1c2 wrongly made this 410)."""
        resp = client.get("/api/backtest/status")
        assert resp.status_code == 200
        assert resp.json() == {"status": "idle"}
        assert RETIREMENT_CODE not in json.dumps(resp.json())

    def test_post_cancel_returns_410_with_payload(self, client) -> None:
        resp = client.post("/api/backtest/cancel")
        assert resp.status_code == 410
        _assert_retired_payload(resp.json()["detail"])


# ────────────────────────────────────────────────────────────────────────
# (b) Zero side effects: no job globals exist anymore, none resurrected
# ────────────────────────────────────────────────────────────────────────


class TestZeroSideEffects:
    def test_job_globals_absent_and_untouched_after_all_three_endpoints(
        self, client
    ) -> None:
        """LB-05: ``_run_backtest_job`` and the ``_current_backtest_*`` globals
        were deleted. Calling the endpoints must not resurrect them."""
        responses = [
            client.post("/api/backtest/run"),
            client.get("/api/backtest/status"),
            client.post("/api/backtest/cancel"),
        ]
        assert [r.status_code for r in responses] == [410, 200, 410]
        assert not hasattr(routes_module, "_current_backtest_task")
        assert not hasattr(routes_module, "_current_backtest_job")


# ────────────────────────────────────────────────────────────────────────
# (c) Refusal precedes validation
# ────────────────────────────────────────────────────────────────────────


class TestRefusalPrecedesValidation:
    def test_mode_full_returns_410_not_422(self, client) -> None:
        resp = client.post("/api/backtest/run", params={"mode": "full"})
        assert resp.status_code == 410
        _assert_retired_payload(resp.json()["detail"])

    @pytest.mark.parametrize(
        "params",
        [
            {"mode": "bogus"},
            {"sizing_mode": "bogus"},
        ],
    )
    def test_invalid_mode_or_sizing_returns_410(self, client, params: dict) -> None:
        resp = client.post("/api/backtest/run", params=params)
        assert resp.status_code == 410
        _assert_retired_payload(resp.json()["detail"])


# ────────────────────────────────────────────────────────────────────────
# (d) Retained readers keep their behavior (not the retired payload)
# ────────────────────────────────────────────────────────────────────────


class TestRetainedReadersKeepBehavior:
    def test_data_availability_still_works(self, client, tmp_path: Path) -> None:
        resp = client.get(
            "/api/backtest/data-availability",
            params={"data_dir": str(tmp_path)},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "availability" in body
        assert "available_ranges" in body

    def test_runs_reader_returns_503_without_db_not_retired_payload(
        self, client
    ) -> None:
        resp = client.get("/api/backtest/runs")
        assert resp.status_code == 503
        assert RETIREMENT_CODE not in json.dumps(resp.json())

    def test_run_detail_reader_returns_503_without_db(self, client) -> None:
        resp = client.get("/api/backtest/runs/1")
        assert resp.status_code == 503
        assert RETIREMENT_CODE not in json.dumps(resp.json())

    def test_run_trades_reader_returns_503_without_db(self, client) -> None:
        resp = client.get("/api/backtest/runs/1/trades")
        assert resp.status_code == 503
        assert RETIREMENT_CODE not in json.dumps(resp.json())


# ────────────────────────────────────────────────────────────────────────
# (g) Generator CLI (scripts/llm_generator.py) refuses the legacy submit path
# ────────────────────────────────────────────────────────────────────────


class TestGeneratorCLIRefusal:
    """LB-05: ``llm_generator.py submit`` was the last legacy execution door
    in the Generator CLI. It must refuse with the retirement contract as its
    FIRST action (before YAML parsing, gate checks, DB access or engine
    imports), while staying registered so ``--help`` keeps working."""

    def test_submit_refused_with_exit_2_no_db_side_effect(self, tmp_path: Path) -> None:
        db_path = tmp_path / "gen.db"
        proc = subprocess.run(
            [
                sys.executable, "-B", str(GEN_CLI_SCRIPT),
                "submit",
                "--run-id", "refusal_probe_run",
                "--db", str(db_path),
            ],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            env=_scrubbed_env(),
            timeout=180,
            input="",
        )
        assert proc.returncode == 2, (
            f"stdout={proc.stdout}\nstderr={proc.stderr}"
        )
        combined = proc.stdout + proc.stderr
        assert RETIREMENT_CODE in combined
        # The refusal must name the canonical paths.
        assert "/api/generator/run-manual" in combined
        assert REPLACEMENT in combined
        # No DB side effect: the refusal precedes any DB connect/migration.
        assert not db_path.exists(), (
            "refusal must happen BEFORE touching the generator DB"
        )

    def test_generator_cli_help_exits_zero(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-B", str(GEN_CLI_SCRIPT), "--help"],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            env=_scrubbed_env(),
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        assert "usage:" in proc.stdout.lower()

    def test_submit_subcommand_still_registered_in_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-B", str(GEN_CLI_SCRIPT), "submit", "--help"],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            env=_scrubbed_env(),
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        assert "--run-id" in proc.stdout

    def test_importing_generator_script_leaves_replay_out_of_sys_modules(self) -> None:
        """scripts/llm_generator.py is a script (no package), so the import
        probe loads it by file location via importlib in a fresh subprocess.
        After LB-05 the script must no longer pull the legacy execution
        modules at import time."""
        code = (
            "import importlib.util, json, sys\n"
            "spec = importlib.util.spec_from_file_location(\n"
            "    'llm_generator_probe', r'%s')\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            "mods = ['backend.backtest.replay', 'backend.backtest.config']\n"
            "print(json.dumps({m: (m in sys.modules) for m in mods}))\n"
        ) % str(GEN_CLI_SCRIPT)
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            env=_scrubbed_env(),
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        flags = json.loads(proc.stdout.strip().splitlines()[-1])
        assert flags == {
            "backend.backtest.replay": False,
            "backend.backtest.config": False,
        }, f"llm_generator import pulled legacy execution modules: {flags}"


# ────────────────────────────────────────────────────────────────────────
# (e) Importing backend.api.routes keeps the legacy execution modules out
# ────────────────────────────────────────────────────────────────────────


class TestRoutesImportDecoupling:
    def test_importing_routes_leaves_replay_out_of_sys_modules(self) -> None:
        code = (
            "import json, sys\n"
            "import backend.api.routes\n"
            "mods = [\n"
            + "".join(f"    {m!r},\n" for m in ROUTES_FORBIDDEN_MODULES)
            + "]\n"
            "print(json.dumps({m: (m in sys.modules) for m in mods}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            env=_scrubbed_env(),
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        flags = json.loads(proc.stdout.strip().splitlines()[-1])
        assert flags == {m: False for m in ROUTES_FORBIDDEN_MODULES}, (
            f"routes import pulled legacy execution modules: {flags}"
        )


# ────────────────────────────────────────────────────────────────────────
# (f) CLI refuses execution with exit 2; --help stays functional
# ────────────────────────────────────────────────────────────────────────


class TestCLIRetirement:
    def test_cli_execution_refused_with_exit_2_and_retirement_code(self) -> None:
        proc = subprocess.run(
            [
                sys.executable, "-B", str(CLI_SCRIPT),
                "--strategy", "momentum_long",
                "--from", "2025-01-01",
                "--to", "2025-01-02",
            ],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            env=_scrubbed_env(),
            timeout=180,
        )
        assert proc.returncode == 2, (
            f"stdout={proc.stdout}\nstderr={proc.stderr}"
        )
        combined = proc.stdout + proc.stderr
        assert RETIREMENT_CODE in combined
        assert REPLACEMENT in combined

    def test_cli_help_exits_zero_without_refusal(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-B", str(CLI_SCRIPT), "--help"],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            env=_scrubbed_env(),
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        assert RETIREMENT_CODE not in (proc.stdout + proc.stderr)
        assert "usage:" in proc.stdout.lower()
