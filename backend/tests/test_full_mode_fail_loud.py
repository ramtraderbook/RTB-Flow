"""Fail-loud contract for the retired legacy ``full`` mode — LB-05 re-pointing.

History: the ``full`` mode used to abort at the single choke point
``BacktestReplay._setup_modules_full()`` (invoked from replay.run(),
generator/worker.py and execution/backtest_executor.py). That choke point
disappears when the legacy engine is deleted (LB-05+), so the fail-loud
CONTRACT must survive independently of ``backend.backtest.replay``:

  1. ``backend.generator.worker`` raises ``RuntimeError`` mentioning
     ``scripts/run_backtest_nautilus.py`` for ``backtest_mode == "full"`` —
     WITHOUT importing ``backend.backtest.replay`` (driven through the real
     ``_run`` path with a fake DB row, same pattern as
     ``backend/tests/generator/test_worker_guard_order.py``).
  2. ``scripts/run_backtest.py`` refuses execution (exit 2 + retirement
     code) — subprocess pattern reused from
     ``backend/tests/test_legacy_backtest_refusal.py``.
  3. ``backend/backtest/retirement.py`` pins the machine-readable retirement
     contract: stdlib-only import, payload keys, and ``emit_cli_refusal``
     printing one JSON line and returning exit code 2.

NO test in this file imports ``backend.backtest.replay``.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import unittest.mock as mock
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CLI_SCRIPT = PROJECT_ROOT / "scripts" / "run_backtest.py"

RETIREMENT_CODE = "legacy_backtest_retired"
REPLACEMENT = "scripts/run_backtest_nautilus.py"

FORBIDDEN_ENGINE_MODULES = (
    "backend.backtest.replay",
    "backend.backtest.config",
)

# Fake generator_runs row with the full mode requested. Mirrors the shape
# used by backend/tests/generator/test_worker_guard_order.py (read via
# LLMRunConfig.from_db_row, which tolerates sparse rows).
FULL_MODE_ROW = {
    "run_id": "gen_full_mode",
    "run_type": "combinator",
    "backtest_mode": "full",
    "config_json": '{"use_nautilus": true}',
}


def _scrubbed_env() -> dict[str, str]:
    """Minimal environment for offline subprocesses (Windows-safe)."""
    return {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "WINDIR": os.environ.get("WINDIR", ""),
        "COMSPEC": os.environ.get("COMSPEC", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "BINANCE_API_KEY": "test",
        "BINANCE_API_SECRET": "test",
    }


# ────────────────────────────────────────────────────────────────────────
# (1) worker.py: full mode fails loud WITHOUT importing the replay engine
# ────────────────────────────────────────────────────────────────────────


class TestWorkerFullModeFailLoud:
    def _run_worker_full_mode(self):
        """Drives worker_mod._run through the real path with a fake DB row.

        The worker's outer try/except converts the full-mode RuntimeError
        into the fail-loud record ``_mark_run_failed(conn, run_id, msg)``
        (status='error'), so the observable contract is: the failure record
        carries the actionable message AND no registry/engine construction
        ever happens. Returns (mark_failed_mock, build_registry_mock,
        engine_cls_mock).
        """
        import backend.generator.worker as worker_mod

        fake_conn = mock.MagicMock()

        async def _execute(sql, params=None):
            cursor = mock.MagicMock()
            cursor.fetchone = mock.AsyncMock(return_value=None)
            return cursor

        fake_conn.execute = mock.AsyncMock(side_effect=_execute)
        fake_conn.commit = mock.AsyncMock()

        mock_storage = mock.MagicMock()
        mark_failed = mock.AsyncMock(return_value=None)

        with mock.patch.object(worker_mod, "_open_db", mock.AsyncMock(return_value=fake_conn)), \
             mock.patch.object(worker_mod, "_fetch_run_row",
                               mock.AsyncMock(return_value=dict(FULL_MODE_ROW))), \
             mock.patch.object(worker_mod, "_mark_run_failed", mark_failed), \
             mock.patch("backend.generator.storage.GeneratorStorage",
                        return_value=mock_storage), \
             mock.patch("backend.storage.database.Database"), \
             mock.patch("backend.registry_bootstrap.build_backtest_registry") as build_registry, \
             mock.patch("backend.generator.engine.GeneratorEngine") as engine_cls:
            asyncio.run(worker_mod._run("gen_full_mode", "fake.db", "data"))

        return mark_failed, build_registry, engine_cls

    def test_full_mode_fails_loud_before_registry_construction(self) -> None:
        """The mode == 'full' path must abort loudly BEFORE registry/engine
        construction. The branch raises RuntimeError (same exception type the
        old replay._setup_modules_full() choke point raised); the worker's
        outer handler turns it into _mark_run_failed with an actionable
        message pointing at scripts/run_backtest_nautilus.py."""
        mark_failed, build_registry, engine_cls = self._run_worker_full_mode()

        # Fail-loud: exactly one failure record, carrying the message.
        assert mark_failed.await_count == 1
        conn_arg, run_id_arg, error_msg = mark_failed.await_args.args
        assert run_id_arg == "gen_full_mode"
        assert "full" in error_msg
        assert "run_backtest_nautilus.py" in error_msg

        # Fail-loud position: BEFORE registry construction / engine build.
        assert build_registry.call_count == 0
        assert engine_cls.call_count == 0

    def test_full_mode_path_does_not_import_replay_engine(self) -> None:
        """After the engine deletion commit, backend.backtest.replay will not
        exist — the full-mode refusal must not depend on importing it.

        Runs in a fresh subprocess so the pytest process's own sys.modules
        cannot contaminate the assertion.
        """
        code = (
            "import asyncio, sys\n"
            "from unittest.mock import AsyncMock, MagicMock, patch\n"
            "import backend.generator.worker as worker_mod\n"
            "fake_conn = MagicMock()\n"
            "async def _execute(sql, params=None):\n"
            "    cursor = MagicMock()\n"
            "    cursor.fetchone = AsyncMock(return_value=None)\n"
            "    return cursor\n"
            "fake_conn.execute = AsyncMock(side_effect=_execute)\n"
            "fake_conn.commit = AsyncMock()\n"
            "ROW = {\n"
            "    'run_id': 'gen_full_mode',\n"
            "    'run_type': 'combinator',\n"
            "    'backtest_mode': 'full',\n"
            "    'config_json': '{\"use_nautilus\": true}',\n"
            "}\n"
            "storage = MagicMock()\n"
            "with patch.object(worker_mod, '_open_db', AsyncMock(return_value=fake_conn)), "
            "     patch.object(worker_mod, '_fetch_run_row', AsyncMock(return_value=ROW)), "
            "     patch('backend.generator.storage.GeneratorStorage', return_value=storage), "
            "     patch('backend.storage.database.Database'):\n"
            "    try:\n"
            "        asyncio.run(worker_mod._run('gen_full_mode', 'fake.db', 'data'))\n"
            "    except RuntimeError:\n"
            "        pass\n"
            "mods = ['backend.backtest.replay', 'backend.backtest.config']\n"
            "import json\n"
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
        assert flags == {m: False for m in FORBIDDEN_ENGINE_MODULES}, (
            f"worker full-mode path pulled legacy execution modules: {flags}"
        )


# ────────────────────────────────────────────────────────────────────────
# (2) scripts/run_backtest.py: CLI refuses execution (contract kept)
# ────────────────────────────────────────────────────────────────────────


class TestRunBacktestCliStillRefuses:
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


# ────────────────────────────────────────────────────────────────────────
# (3) backend/backtest/retirement.py: the single source of the contract
# ────────────────────────────────────────────────────────────────────────


class TestRetirementModule:
    def test_module_is_stdlib_only_import(self) -> None:
        """Importing backend.backtest.retirement must NOT pull any legacy
        execution module — the module must survive the engine deletion."""
        code = (
            "import sys, json\n"
            "import backend.backtest.retirement\n"
            "mods = ['backend.backtest.replay', 'backend.backtest.config',\n"
            "        'backend.backtest.simulator', 'backend.backtest.engine']\n"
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
        assert flags == {
            "backend.backtest.replay": False,
            "backend.backtest.config": False,
            "backend.backtest.simulator": False,
            "backend.backtest.engine": False,
        }, f"retirement.py pulled legacy execution modules: {flags}"

    def test_payload_shape_matches_http_contract(self) -> None:
        from backend.backtest.retirement import legacy_backtest_retired_payload

        payload = legacy_backtest_retired_payload()
        assert payload["success"] is False
        assert payload["status"] == "retired"
        assert payload["code"] == RETIREMENT_CODE
        assert isinstance(payload["message"], str) and payload["message"]
        assert payload["replacement"] == REPLACEMENT
        assert set(payload) == {
            "success", "status", "code", "message", "replacement",
        }

    def test_extra_is_appended_to_message(self) -> None:
        from backend.backtest.retirement import legacy_backtest_retired_payload

        payload = legacy_backtest_retired_payload(extra="context: generator CLI")
        assert payload["message"].endswith("context: generator CLI")
        base = legacy_backtest_retired_payload()
        assert payload["message"].startswith(base["message"])

    def test_emit_cli_refusal_prints_one_json_line_and_returns_2(self) -> None:
        from backend.backtest.retirement import (
            RETIRED_CODE,
            REPLACEMENT,
            emit_cli_refusal,
        )

        buf = io.StringIO()
        ret = emit_cli_refusal(stream=buf)
        assert ret == 2
        lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
        assert len(lines) == 1
        payload = json.loads(lines[0])
        assert payload["code"] == RETIRED_CODE
        assert payload["replacement"] == REPLACEMENT
        assert payload["success"] is False
        assert payload["status"] == "retired"

    def test_emit_cli_refusal_defaults_to_stderr(self, capsys) -> None:
        from backend.backtest.retirement import emit_cli_refusal

        ret = emit_cli_refusal()
        captured = capsys.readouterr()
        assert ret == 2
        assert RETIREMENT_CODE in captured.err
        assert captured.out == ""
