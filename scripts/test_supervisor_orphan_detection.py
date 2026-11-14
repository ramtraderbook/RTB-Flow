"""Unit tests for orphan detection boundary-safe matching logic.

Tests the matching patterns used by ``_find_rtb_backend_pids()`` in
``scripts/supervisor.py`` WITHOUT touching real processes or calling
PowerShell.  All tests are pure string/regex matching.

Run with:
    python -m pytest scripts/test_supervisor_orphan_detection.py -v
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import tempfile

import pytest

# H4 — este archivo está FUERA de pytest.ini (testpaths=backend/tests), así
# que NO hereda el conftest de aislamiento. Redirigimos los paths del
# supervisor ANTES de que cualquier test lo importe, para que un logger/estado
# tocado por accidente nunca escriba en logs/ de producción.
# W1: si el tmpdir lo creamos nosotros, limpiarlo al salir (best-effort — un
# lock de Windows no debe fallar la run).
if not os.environ.get("RTB_SUPERVISOR_LOGS_DIR"):
    _TEST_LOGS_DIR = tempfile.mkdtemp(prefix="rtb-test-logs-")
    os.environ["RTB_SUPERVISOR_LOGS_DIR"] = _TEST_LOGS_DIR
    atexit.register(shutil.rmtree, _TEST_LOGS_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _deny_live_system_access(monkeypatch):
    """Tests must explicitly replace every external supervisor operation they use."""
    from scripts import supervisor

    def denied(*args, **kwargs):
        raise AssertionError("live system touched")

    for name in (
        "_probe_port", "_netstat_pid_for_port", "_get", "_post",
        "_pid_liveness", "_get_process_info", "_kill_pid", "_kill_port",
        "_backend_identity_probe", "_request_cooperative_backend_stop",
        "_start_uvicorn", "_start_frontend",
    ):
        monkeypatch.setattr(supervisor, name, denied)
    monkeypatch.setattr(supervisor.requests, "get", denied)
    monkeypatch.setattr(supervisor.requests, "post", denied)
    monkeypatch.setattr(supervisor.socket, "create_connection", denied)
    monkeypatch.setattr(supervisor.subprocess, "run", denied)
    monkeypatch.setattr(supervisor.subprocess, "Popen", denied)


# ── Constants simulating the supervisor's ROOT_DIR ─────────────────────────
ROOT_DIR = r"C:\repo\RTB-Flow-v1.0"
ROOT_NAME = "RTB-Flow-v1.0"
CLONE_DIR = r"C:\repo\RTB-Flow-v1.0-clone"


# ── Helpers matching the PowerShell logic ──────────────────────────────────

def _build_appdir_regex(root_dir: str) -> re.Pattern:
    """Build the boundary-safe regex for the --app-dir marker.

    Matches:
        --app-dir <whitespace> [optional-quote] <root_dir> [optional-quote] (whitespace|end)

    This is the Python equivalent of the PowerShell:
        $pattern = "--app-dir\\s+`"?` + [regex]::Escape($root) + "`"?(?:\\s|`$)"
    """
    escaped = re.escape(root_dir)
    # Pattern: --app-dir, 1+ whitespace, optional quote, exact ROOT_DIR,
    #          optional closing quote, then whitespace or end-of-string.
    return re.compile(rf"--app-dir\s+\"?{escaped}\"?(?:\s|$)")


def _matches_exec_prefix(executable_path: str, root_dir: str) -> bool:
    """PowerShell -like '{root_dir}\\*' equivalent — boundary-safe prefix.

    True only if executable_path starts with root_dir followed by backslash,
    preventing clone paths like root_dir + '-clone\\...' from matching.
    """
    normalized_exe = executable_path.replace("/", "\\")
    prefix = root_dir.rstrip("\\") + "\\"
    return normalized_exe.startswith(prefix)


# ── Tests: boundary-safe ExecutablePath prefix ────────────────────────────


class TestBoundarySafeExecPrefix:
    """Boundary-safe prefix match prevents clone-path false positives."""

    def test_venv_python_inside_root_matches(self):
        r"""ExecutablePath under ROOT_DIR\.venv\ matches."""
        exe = ROOT_DIR + r"\.venv\Scripts\python.exe"
        assert _matches_exec_prefix(exe, ROOT_DIR)

    def test_clone_venv_python_does_not_match(self):
        """Clone path RTB-Flow-v1.0-clone does NOT match RTB-Flow-v1.0."""
        exe = CLONE_DIR + r"\.venv\Scripts\python.exe"
        assert not _matches_exec_prefix(exe, ROOT_DIR)

    def test_root_dir_as_directory_component(self):
        """Deeply nested clone still fails: ...\\RTB-Flow-v1.0-clone\\..."""
        exe = r"C:\work\repos\RTB-Flow-v1.0-clone\.venv\Scripts\python.exe"
        assert not _matches_exec_prefix(exe, ROOT_DIR)

    def test_root_only_matches_exactly(self):
        """Exact root dir (no subfolder) does NOT match prefix (no trailing \\)."""
        assert not _matches_exec_prefix(ROOT_DIR, ROOT_DIR)

    def test_forward_slash_normalized(self):
        """Forward slashes are normalized to backslashes before check."""
        exe = ROOT_DIR.replace("\\", "/") + "/.venv/Scripts/python.exe"
        assert _matches_exec_prefix(exe, ROOT_DIR)

    def test_partial_name_match_rejected(self):
        """'RTB-Flow-v1' (partial substring) is NOT a match."""
        exe = r"C:\workspace\RTB-Flow-v1\.venv\Scripts\python.exe"
        assert not _matches_exec_prefix(exe, ROOT_DIR)

    def test_system_python_outside_root(self):
        """System Python (C:\\Python311\\python.exe) does NOT match."""
        exe = r"C:\Python311\python.exe"
        assert not _matches_exec_prefix(exe, ROOT_DIR)

    def test_empty_path(self):
        """Empty path does not crash."""
        assert not _matches_exec_prefix("", ROOT_DIR)


# ── Tests: --app-dir regex boundary safety ────────────────────────────────


class TestAppDirRegexBoundarySafety:
    """The --app-dir regex must match EXACTLY the ROOT_DIR, not a substring."""

    def test_exact_root_dir_matches(self):
        """--app-dir with exact ROOT_DIR matches."""
        pattern = _build_appdir_regex(ROOT_DIR)
        cmd = f'"C:\\Python311\\python.exe" -m uvicorn backend.main:app --app-dir {ROOT_DIR} --host 0.0.0.0 --port 8000'
        assert pattern.search(cmd) is not None

    def test_clone_root_does_not_match(self):
        """--app-dir with clone ROOT_DIR does NOT match."""
        pattern = _build_appdir_regex(ROOT_DIR)
        cmd = f'"C:\\Python311\\python.exe" -m uvicorn backend.main:app --app-dir {CLONE_DIR} --host 0.0.0.0 --port 8000'
        assert pattern.search(cmd) is None

    def test_app_dir_at_end_of_command(self):
        """--app-dir at end of command line (no trailing space) still matches."""
        pattern = _build_appdir_regex(ROOT_DIR)
        cmd = f'"C:\\Python311\\python.exe" -m uvicorn backend.main:app --app-dir {ROOT_DIR}'
        assert pattern.search(cmd) is not None

    def test_app_dir_quoted(self):
        """--app-dir with quoted value matches."""
        pattern = _build_appdir_regex(ROOT_DIR)
        cmd = f'python -m uvicorn backend.main:app --app-dir "{ROOT_DIR}" --host 0.0.0.0'
        assert pattern.search(cmd) is not None

    def test_app_dir_with_single_tab_separator(self):
        """Tab as whitespace separator still matches."""
        pattern = _build_appdir_regex(ROOT_DIR)
        cmd = f'python -m uvicorn backend.main:app --app-dir\t{ROOT_DIR}'
        assert pattern.search(cmd) is not None

    def test_no_app_dir_flag(self):
        """CommandLine without --app-dir does NOT match."""
        pattern = _build_appdir_regex(ROOT_DIR)
        cmd = r'"C:\Python311\python.exe" -m uvicorn backend.main:app --host 0.0.0.0 --port 8000'
        assert pattern.search(cmd) is None

    def test_different_app_dir(self):
        """--app-dir pointing to a completely different path does NOT match."""
        pattern = _build_appdir_regex(ROOT_DIR)
        cmd = r'python -m uvicorn backend.main:app --app-dir C:\other\project'
        assert pattern.search(cmd) is None

    def test_partial_substring_after_root_rejected(self):
        """--app-dir value that starts with ROOT_DIR but continues is rejected."""
        pattern = _build_appdir_regex(ROOT_DIR)
        # Simulate: --app-dir C:\...\RTB-Flow-v1.0-extra
        suffix_root = ROOT_DIR + "-extra"
        cmd = f'python -m uvicorn backend.main:app --app-dir {suffix_root}'
        assert pattern.search(cmd) is None

    def test_uvicorn_in_venv_with_app_dir(self):
        """venv-based uvicorn with --app-dir matches."""
        pattern = _build_appdir_regex(ROOT_DIR)
        cmd = f'"{ROOT_DIR}\\.venv\\Scripts\\python.exe" -m uvicorn backend.main:app --app-dir {ROOT_DIR} --host 0.0.0.0 --port 8000'
        assert pattern.search(cmd) is not None


# ── Tests: full matching logic (both criteria) ───────────────────────────


class TestFullMatchingLogic:
    """Combined matching: --app-dir OR boundary-safe ExecPrefix."""

    def _matches_project(self, command_line: str, executable_path: str, root_dir: str) -> bool:
        """Simulate the full _find_rtb_backend_pids matching logic."""
        # Must contain uvicorn and backend.main:app
        if "uvicorn" not in command_line.lower():
            return False
        if "backend.main:app" not in command_line:
            return False
        # Primary: --app-dir exact match
        appdir_re = _build_appdir_regex(root_dir)
        if appdir_re.search(command_line):
            return True
        # Secondary: ExecutablePath under ROOT_DIR (boundary-safe prefix)
        if executable_path and _matches_exec_prefix(executable_path, root_dir):
            return True
        return False

    def test_venv_backend_without_app_dir(self):
        """venv python inside ROOT_DIR matches via ExecPrefix (backward compat)."""
        exe = ROOT_DIR + r"\.venv\Scripts\python.exe"
        cmd = f'"{exe}" -m uvicorn backend.main:app --host 0.0.0.0 --port 8000'
        assert self._matches_project(cmd, exe, ROOT_DIR)

    def test_system_python_with_app_dir(self):
        """System python with --app-dir marker matches (primary criterion)."""
        exe = r"C:\Python311\python.exe"
        cmd = f'"{exe}" -m uvicorn backend.main:app --app-dir {ROOT_DIR} --host 0.0.0.0 --port 8000'
        assert self._matches_project(cmd, exe, ROOT_DIR)

    def test_system_python_without_app_dir(self):
        """System python without --app-dir and outside ROOT_DIR does NOT match."""
        exe = r"C:\Python311\python.exe"
        cmd = f'"{exe}" -m uvicorn backend.main:app --host 0.0.0.0 --port 8000'
        assert not self._matches_project(cmd, exe, ROOT_DIR)

    def test_clone_venv_with_clone_app_dir(self):
        """Clone venv with --app-dir pointing to clone does NOT match."""
        exe = CLONE_DIR + r"\.venv\Scripts\python.exe"
        cmd = f'"{exe}" -m uvicorn backend.main:app --app-dir {CLONE_DIR} --host 0.0.0.0 --port 8000'
        assert not self._matches_project(cmd, exe, ROOT_DIR)

    def test_venv_backend_with_app_dir(self):
        """venv python inside ROOT_DIR with --app-dir (redundant, still matches)."""
        exe = ROOT_DIR + r"\.venv\Scripts\python.exe"
        cmd = f'"{exe}" -m uvicorn backend.main:app --app-dir {ROOT_DIR} --host 0.0.0.0 --port 8000'
        assert self._matches_project(cmd, exe, ROOT_DIR)

    def test_no_uvicorn_in_command_line(self):
        """Process without 'uvicorn' in CommandLine is rejected."""
        exe = ROOT_DIR + r"\.venv\Scripts\python.exe"
        cmd = f'"{exe}" -m http.server 8000'
        assert not self._matches_project(cmd, exe, ROOT_DIR)

    def test_no_backend_main_app_in_command_line(self):
        """Process without 'backend.main:app' in CommandLine is rejected."""
        exe = ROOT_DIR + r"\.venv\Scripts\python.exe"
        cmd = f'"{exe}" -m uvicorn other.module:app --app-dir {ROOT_DIR}'
        assert not self._matches_project(cmd, exe, ROOT_DIR)

    def test_null_executable(self):
        """null ExecutablePath with valid --app-dir still matches."""
        cmd = f'python -m uvicorn backend.main:app --app-dir {ROOT_DIR}'
        assert self._matches_project(cmd, "", ROOT_DIR)


class TestPowerShellInvocationSafety:
    """The process finder must pass ROOT_DIR as data, never splice it into code."""

    def test_quote_in_root_dir_is_passed_via_env_not_source(self, monkeypatch):
        from scripts import supervisor

        quoted_root = r"C:\repo\RTB-Flow-v1.0 O'Brien"
        captured: dict = {}

        def fake_run(args, **kwargs):
            captured["args"] = args
            captured["env"] = kwargs.get("env") or {}

            class _Result:
                returncode = 0
                stdout = '[{"ProcessId": 1234, "CommandLine": "python -m uvicorn backend.main:app"}]'

            return _Result()

        monkeypatch.setattr(supervisor, "ROOT_DIR", quoted_root)
        monkeypatch.setattr(supervisor.subprocess, "run", fake_run)

        pids = supervisor._find_rtb_backend_pids()

        assert pids == [1234]
        assert captured["env"]["RTB_ROOT_DIR"] == quoted_root
        assert quoted_root not in captured["args"][3], "PowerShell source no debe interpolar ROOT_DIR"


# ── Tests: _safe_kill_port_8000 trust decision logic ─────────────────────
# These tests exercise the port-kill safety logic WITHOUT touching real
# processes.  All process-detection functions are mocked.


class TestSafeKillPort8000Trust:
    """Unit tests for _safe_kill_port_8000 trust decision.

    Verifies that only processes belonging to this project are killed,
    and unrelated occupants trigger a log error + no-kill.
    """

    def _build_state(self, backend_pid=None):
        """Minimal state dict for testing."""
        state = {"backend_pid": backend_pid}
        return state

    def test_returns_none_when_port_free(self, monkeypatch):
        """If nothing is listening on port 8000, returns None."""
        from scripts.supervisor import _safe_kill_port_8000

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port", lambda port: None
        )
        state = self._build_state()
        result = _safe_kill_port_8000(state)
        assert result is None

    def test_kills_tracked_backend_pid(self, monkeypatch):
        """If port PID matches state['backend_pid'] AND is trusted, kills and returns it.

        Since micro-iteration 7, trust is ALWAYS revalidated via _is_pid_trusted_backend
        even when port_pid == tracked_pid (stale PID reuse protection).
        """
        from scripts.supervisor import _safe_kill_port_8000

        tracked_pid = 99999
        killed_pids = []
        trusted_checks = []

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port", lambda port: tracked_pid
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid)
        )
        # _is_pid_trusted_backend MUST be called (revalidation)
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: trusted_checks.append(pid) or True,
        )

        state = self._build_state(backend_pid=tracked_pid)
        result = _safe_kill_port_8000(state)
        assert result == tracked_pid
        assert killed_pids == [tracked_pid]
        assert trusted_checks == [tracked_pid], (
            "_is_pid_trusted_backend must be called even when tracked_pid matches"
        )

    def test_kills_pid_in_trusted_list(self, monkeypatch):
        """If port PID is in _find_rtb_backend_pids(), kills and returns it."""
        from scripts.supervisor import _safe_kill_port_8000

        port_pid = 88888
        killed_pids = []

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port", lambda port: port_pid
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid)
        )
        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid: [port_pid, 77777],
        )

        state = self._build_state(backend_pid=None)
        result = _safe_kill_port_8000(state)
        assert result == port_pid
        assert killed_pids == [port_pid]

    def test_does_not_kill_untrusted_pid(self, monkeypatch):
        """Untrusted PID on port 8000 triggers log error and returns None."""
        from scripts.supervisor import _safe_kill_port_8000

        untrusted_pid = 55555
        log_errors = []

        class FakeLogger:
            def error(self, msg, *args):
                log_errors.append(msg % args if args else msg)

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port", lambda port: untrusted_pid
        )
        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid: [],  # empty = not our project
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid",
            lambda pid: (_ for _ in ()).throw(
                AssertionError("_kill_pid should not be called for untrusted PID")
            ),
        )
        monkeypatch.setattr("scripts.supervisor.logger", FakeLogger())

        state = self._build_state(backend_pid=None)
        result = _safe_kill_port_8000(state)
        assert result is None
        assert len(log_errors) >= 1
        assert str(untrusted_pid) in log_errors[0]
        assert "NO pertenece" in log_errors[0]

    def test_does_not_kill_when_trusted_list_empty(self, monkeypatch):
        """Empty trusted list and no tracked PID → no kill, error logged."""
        from scripts.supervisor import _safe_kill_port_8000

        port_pid = 44444
        log_errors = []

        class FakeLogger:
            def error(self, msg, *args):
                log_errors.append(msg % args if args else msg)

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port", lambda port: port_pid
        )
        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid: [],
        )
        monkeypatch.setattr("scripts.supervisor.logger", FakeLogger())

        state = self._build_state(backend_pid=None)
        result = _safe_kill_port_8000(state)
        assert result is None
        assert len(log_errors) >= 1

    def test_revalidates_trust_even_when_tracked_pid_matches(self, monkeypatch):
        """Since micro-iteration 7: trust is revalidated even when port_pid == tracked_pid.

        A stale tracked_pid reused by the OS for an unrelated process must NOT be killed.
        """
        from scripts.supervisor import _safe_kill_port_8000

        tracked_pid = 33333
        is_trusted_calls = []
        killed_pids = []

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port", lambda port: tracked_pid
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid", lambda pid, tree=False: killed_pids.append(pid)
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: is_trusted_calls.append(pid) or True,
        )

        state = self._build_state(backend_pid=tracked_pid)
        _safe_kill_port_8000(state)
        assert len(is_trusted_calls) == 1, (
            "_is_pid_trusted_backend must be called for revalidation"
        )
        assert is_trusted_calls[0] == tracked_pid
        assert killed_pids == [tracked_pid]

    def test_clears_stale_tracked_pid_when_untrusted(self, monkeypatch):
        """When port_pid == tracked_pid but NOT trusted, clears state and does NOT kill."""
        from scripts.supervisor import _safe_kill_port_8000

        stale_pid = 44444
        warnings_logged = []

        class FakeLogger:
            def warning(self, msg, *args):
                warnings_logged.append(msg % args if args else msg)
            def error(self, msg, *args):
                pass  # also logs error, but we check warning for stale clear
            def debug(self, msg, *args):
                pass
            def info(self, msg, *args):
                pass

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port", lambda port: stale_pid
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: False,  # NOT trusted
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid",
            lambda pid: (_ for _ in ()).throw(
                AssertionError("_kill_pid must NOT be called for untrusted PID")
            ),
        )
        monkeypatch.setattr("scripts.supervisor.logger", FakeLogger())

        state = self._build_state(backend_pid=stale_pid)
        result = _safe_kill_port_8000(state)
        assert result is None, "Untrusted occupant must not be killed"
        assert state["backend_pid"] is None, (
            "Stale tracked_pid must be cleared from state"
        )
        assert any("YA NO pertenece" in w for w in warnings_logged), (
            "Warning about stale PID reuse must be logged"
        )


# ── Tests: _is_pid_trusted_backend + adoption/kill revalidation ──────────
# These tests verify the PID trust gate that was added for micro-iteration 6:
#   - Startup adoption only accepts trusted PIDs.
#   - Direct _kill_pid(backend_pid) paths revalidate trust first.
# All process-detection functions are mocked — no real process interaction.


class TestIsPidTrustedBackend:
    """Unit tests for _is_pid_trusted_backend()."""

    def test_returns_true_for_trusted_pid(self, monkeypatch):
        """PID in _find_rtb_backend_pids result → trusted."""
        from scripts.supervisor import _is_pid_trusted_backend

        trusted = [12345, 67890]
        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid: trusted,
        )
        assert _is_pid_trusted_backend(12345) is True

    def test_returns_false_for_untrusted_pid(self, monkeypatch):
        """PID NOT in _find_rtb_backend_pids result → not trusted."""
        from scripts.supervisor import _is_pid_trusted_backend

        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid: [99999],
        )
        assert _is_pid_trusted_backend(55555) is False

    def test_returns_false_when_no_backends_found(self, monkeypatch):
        """Empty trusted list → any PID is not trusted."""
        from scripts.supervisor import _is_pid_trusted_backend

        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid: [],
        )
        assert _is_pid_trusted_backend(11111) is False

    def test_excludes_supervisor_pid(self, monkeypatch):
        """_is_pid_trusted_backend passes exclude_pid=os.getpid()."""
        from scripts.supervisor import _is_pid_trusted_backend

        captured_exclude = []

        def fake_find(exclude_pid):
            captured_exclude.append(exclude_pid)
            return []

        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids", fake_find
        )
        monkeypatch.setattr("scripts.supervisor.os.getpid", lambda: 4242)
        _is_pid_trusted_backend(11111)
        assert captured_exclude == [4242], (
            "Supervisor's own PID must be excluded from trusted list"
        )


class TestRestartBackendTrackedPidRevalidation:
    """Ensure _restart_backend revalidates trust before stopping a tracked PID."""

    def _build_state(self, backend_pid=None):
        return {"backend_pid": backend_pid}

    def test_stops_tracked_pid_cooperatively(self, monkeypatch):
        """Tracked PID alive AND trusted → stopped via the cooperative protocol.

        Trust/identity revalidation still gates the stop, but the ONLY allowed
        stop path is ``_request_cooperative_backend_stop``: NO ``_kill_pid``
        and NO ``_safe_kill_port_8000`` fallback. A non-clean cooperative
        response aborts fail-closed and launches NO second writer.
        """
        from scripts.supervisor import BackendTrust, _restart_backend

        tracked_pid = 44444
        new_pid = 99999
        coop_requests = []
        identity_probes = []
        kill_calls = []
        port_kill_calls = []
        started = []
        outcome = {"value": "clean"}

        # Every port/process probe is mocked — no real PID/port/service touched.
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        monkeypatch.setattr(
            "scripts.supervisor._get_backend_trust",
            lambda: BackendTrust("trusted", tracked_pid, "test"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._backend_identity_probe",
            lambda pid: identity_probes.append(pid) or pid == tracked_pid,
        )
        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid=None: [tracked_pid],
        )
        monkeypatch.setattr(
            "scripts.supervisor._pid_liveness",
            lambda pid: pid == tracked_pid,
        )
        monkeypatch.setattr(
            "scripts.supervisor.confirm_stop",
            lambda state, max_wait_s=15.0: True,
        )
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr(
            "scripts.supervisor._request_cooperative_backend_stop",
            lambda state, pid, **k: coop_requests.append(pid) or outcome["value"],
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid",
            lambda pid, tree=False: kill_calls.append(pid),
        )
        monkeypatch.setattr(
            "scripts.supervisor._safe_kill_port_8000",
            lambda state: port_kill_calls.append(state) or None,
        )
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr(
            "scripts.supervisor._start_uvicorn",
            lambda *a, **k: started.append(1) or type("FakeProc", (), {"pid": new_pid})(),
        )
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_backend",
            lambda max_wait_s, backend_pid: True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._record_restart_attempt",
            lambda state, reason=None: None,
        )

        # Clean cooperative stop: the restart proceeds without any forced kill.
        state = self._build_state(backend_pid=tracked_pid)
        assert _restart_backend(state, reason="degraded") is True
        assert identity_probes == [tracked_pid], (
            "tracked PID identity must be revalidated before the stop request"
        )
        assert coop_requests == [tracked_pid], (
            "trusted tracked PID must be stopped via the cooperative request"
        )
        assert kill_calls == [], "_kill_pid must NEVER be used for a backend"
        assert port_kill_calls == [], (
            "_safe_kill_port_8000 fallback must not participate"
        )
        assert state["backend_pid"] == new_pid

        # Non-clean cooperative response: fail-closed, NO second writer.
        coop_requests.clear()
        started.clear()
        outcome["value"] = "timeout"
        state2 = self._build_state(backend_pid=tracked_pid)
        assert _restart_backend(state2, reason="degraded") is False
        assert coop_requests == [tracked_pid]
        assert kill_calls == [], "no forced kill on a non-clean cooperative stop"
        assert started == [], (
            "no second writer is launched when the cooperative stop is not clean"
        )

    def test_skips_kill_and_clears_stale_state_when_untrusted(self, monkeypatch):
        """Tracked PID alive but NOT trusted → skipped, state cleared."""
        from scripts.supervisor import _restart_backend

        stale_pid = 55555
        killed_pids = []
        warnings_logged = []
        from scripts.supervisor import PortProbe
        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe("free", None, "test"))
        monkeypatch.setattr("scripts.supervisor._backend_identity_probe", lambda pid: False)
        monkeypatch.setattr("scripts.supervisor._find_rtb_backend_pids", lambda exclude_pid=None: [])
        monkeypatch.setattr("scripts.supervisor._save_state", lambda state: None)
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)

        class FakeLogger:
            def warning(self, msg, *args):
                warnings_logged.append(msg % args if args else msg)
            def info(self, msg, *args):
                pass
            def error(self, msg, *args):
                pass
            def debug(self, msg, *args):
                pass

        monkeypatch.setattr(
            "scripts.supervisor.confirm_stop",
            lambda state, max_wait_s: True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._safe_kill_port_8000",
            lambda state: None,
        )
        monkeypatch.setattr(
            "scripts.supervisor._pid_alive",
            lambda pid: pid == stale_pid,
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid",
            lambda pid: killed_pids.append(pid),
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: False,  # NOT trusted
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_all_rtb_backends",
            lambda exclude_pid: 0,
        )
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr(
            "scripts.supervisor._start_uvicorn",
            lambda *a, **k: type("FakeProc", (), {"pid": 99999})(),
        )
        monkeypatch.setattr(
            "scripts.supervisor._wait_for_backend",
            lambda max_wait_s, backend_pid: True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._record_restart_attempt", lambda state: None,
        )
        monkeypatch.setattr("scripts.supervisor.logger", FakeLogger())

        state = self._build_state(backend_pid=stale_pid)
        _restart_backend(state)
        # Must NOT kill untrusted PID
        assert stale_pid not in killed_pids, (
            "Untrusted tracked PID must NOT be killed"
        )
        # After restart, state must point to the NEW process, not the stale untrusted PID
        assert state["backend_pid"] != stale_pid, (
            "Stale untrusted backend_pid must not persist in state"
        )
        assert state["backend_pid"] == 99999, (
            "State must track the newly launched (trusted) uvicorn process"
        )
        # Must log warning
        assert len(warnings_logged) >= 1
        assert any("NO es un backend" in w for w in warnings_logged), (
            "Warning about untrusted PID must be logged"
        )


class TestGracefulShutdownPidRevalidation:
    """Ensure _graceful_shutdown revalidates trust before stopping a backend PID
    AND gates recorder stop behind _is_port_8000_trusted()."""

    def _build_state(self, backend_pid=None, frontend_pid=None):
        return {"backend_pid": backend_pid, "frontend_pid": frontend_pid}

    def test_stops_backend_pid_cooperatively(self, monkeypatch):
        """Trusted backend PID → recorder flushed + cooperative stop requested.

        The legacy ``_kill_pid`` backend path and the
        ``_safe_kill_port_8000`` fallback are gone: the ONLY allowed stop is
        ``_request_cooperative_backend_stop``. A non-clean response aborts the
        teardown before the frontend is killed and before the state is cleared.
        """
        from scripts.supervisor import PortProbe, _graceful_shutdown

        trusted_pid = 33333
        coop_requests = []
        identity_probes = []
        kill_calls = []
        saved_states = []
        outcome = {"value": "clean"}

        # Every port/process probe is mocked — no real PID/port/service touched.
        monkeypatch.setattr("scripts.supervisor._beat", lambda state=None: None)
        monkeypatch.setattr(
            "scripts.supervisor.confirm_stop",
            lambda state, max_wait_s=30.0: True,
        )
        monkeypatch.setattr(
            "scripts.supervisor._pid_liveness",
            lambda pid: pid == trusted_pid,
        )
        monkeypatch.setattr(
            "scripts.supervisor._backend_identity_probe",
            lambda pid: identity_probes.append(pid) or pid == trusted_pid,
        )
        monkeypatch.setattr(
            "scripts.supervisor._request_cooperative_backend_stop",
            lambda state, pid, **k: coop_requests.append(pid) or outcome["value"],
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid",
            lambda pid, tree=False: kill_calls.append(pid),
        )
        monkeypatch.setattr(
            "scripts.supervisor._safe_kill_port_8000",
            lambda state: (_ for _ in ()).throw(
                AssertionError("_safe_kill_port_8000 must not be called")
            ),
        )
        monkeypatch.setattr(
            "scripts.supervisor._find_rtb_backend_pids",
            lambda exclude_pid=None: [],
        )
        monkeypatch.setattr(
            "scripts.supervisor._probe_port",
            lambda port: PortProbe(state="free", pid=None, reason="test"),
        )
        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port", lambda port: None,
        )
        monkeypatch.setattr(
            "scripts.supervisor._save_state",
            lambda state: saved_states.append(dict(state)),
        )
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr("scripts.supervisor._backend_log_handle", None)
        monkeypatch.setattr("scripts.supervisor._frontend_log_handle", None)

        # Clean cooperative stop: teardown completes without a backend kill.
        state = self._build_state(backend_pid=trusted_pid)
        _graceful_shutdown(state)
        assert identity_probes == [trusted_pid], (
            "tracked PID identity must be revalidated before the stop request"
        )
        assert coop_requests == [trusted_pid]
        assert kill_calls == [], "backend stop is cooperative; no _kill_pid"
        assert state["backend_pid"] is None

        # Non-clean cooperative response: fail-closed, nothing else torn down.
        coop_requests.clear()
        identity_probes.clear()
        kill_calls.clear()
        saved_states.clear()
        outcome["value"] = "timeout"
        state2 = self._build_state(backend_pid=trusted_pid, frontend_pid=11111)
        _graceful_shutdown(state2)
        assert coop_requests == [trusted_pid]
        assert kill_calls == [], "no forced kill on a non-clean cooperative stop"
        assert state2["frontend_pid"] == 11111, (
            "frontend must not be killed when the backend stop is not clean"
        )
        assert state2["backend_pid"] == trusted_pid, (
            "tracked backend reference must be preserved on abort"
        )
        assert saved_states == [], (
            "supervisor state must not be cleared when the teardown aborts"
        )

    def test_skips_untrusted_backend_pid_when_confirm_stop_is_unsafe(self, monkeypatch):
        """Unsafe confirm_stop aborts shutdown before any untrusted backend kill path."""
        from scripts.supervisor import _graceful_shutdown

        untrusted_pid = 77777
        killed_pids = []
        warnings_logged = []
        recorder_post_called = []

        class FakeLogger:
            def warning(self, msg, *args):
                warnings_logged.append(msg % args if args else msg)
            def info(self, msg, *args):
                pass
            def error(self, msg, *args):
                pass
            def debug(self, msg, *args):
                pass

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port",
            lambda port: untrusted_pid if port == 8000 else None,
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: False,  # NOT trusted
        )
        monkeypatch.setattr(
            "scripts.supervisor.confirm_stop",
            lambda state, max_wait_s=30.0: recorder_post_called.append("confirm_stop") or False,
        )
        monkeypatch.setattr(
            "scripts.supervisor._pid_alive",
            lambda pid: pid == untrusted_pid,
        )
        monkeypatch.setattr(
            "scripts.supervisor._kill_pid",
            lambda pid: killed_pids.append(pid),
        )
        monkeypatch.setattr(
            "scripts.supervisor._safe_kill_port_8000",
            lambda state: None,
        )
        monkeypatch.setattr(
            "scripts.supervisor._save_state", lambda state: None,
        )
        monkeypatch.setattr("scripts.supervisor.logger", FakeLogger())

        state = self._build_state(backend_pid=untrusted_pid)
        _graceful_shutdown(state)
        # Must NOT kill untrusted PID
        assert untrusted_pid not in killed_pids, (
            "Untrusted tracked PID must NOT be killed"
        )
        assert recorder_post_called == ["confirm_stop"]
        assert state["backend_pid"] == untrusted_pid


# ── Tests: _is_port_8000_trusted helper ──────────────────────────────────
# These tests verify the gate used by all recorder control-plane calls.


class TestIsPort8000Trusted:
    """Unit tests for _is_port_8000_trusted()."""

    def test_returns_true_none_when_port_free(self, monkeypatch):
        """Port 8000 has no LISTENING process → (True, None)."""
        from scripts.supervisor import PortProbe, _is_port_8000_trusted

        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe("free", None, "test"))
        trusted, pid = _is_port_8000_trusted()
        assert trusted is True
        assert pid is None

    def test_returns_true_pid_when_trusted(self, monkeypatch):
        """Port 8000 occupied by trusted backend → (True, pid)."""
        from scripts.supervisor import PortProbe, _is_port_8000_trusted

        trusted_pid = 12345
        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe("occupied", trusted_pid, "test"))
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: pid == trusted_pid,
        )
        trusted, pid = _is_port_8000_trusted()
        assert trusted is True
        assert pid == trusted_pid

    def test_returns_false_pid_when_untrusted(self, monkeypatch):
        """Port 8000 occupied by untrusted process → (False, pid)."""
        from scripts.supervisor import PortProbe, _is_port_8000_trusted

        untrusted_pid = 99999
        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe("occupied", untrusted_pid, "test"))
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: False,
        )
        trusted, pid = _is_port_8000_trusted()
        assert trusted is False
        assert pid == untrusted_pid


# ── Tests: _ensure_recorder trust gate ───────────────────────────────────


class TestEnsureRecorderTrustGate:
    """_ensure_recorder must skip recorder control when port 8000 is untrusted."""

    def test_skips_when_port_untrusted(self, monkeypatch):
        """Untrusted port occupant → return False without calling GET/POST."""
        from scripts.supervisor import PortProbe, _ensure_recorder

        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe("occupied", 66666, "test"))
        warnings_logged = []

        class FakeLogger:
            def warning(self, msg, *args):
                warnings_logged.append(msg % args if args else msg)
            def info(self, msg, *args):
                pass
            def error(self, msg, *args):
                pass
            def debug(self, msg, *args):
                pass

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port",
            lambda port: 66666 if port == 8000 else None,
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: False,
        )
        monkeypatch.setattr("scripts.supervisor.logger", FakeLogger())
        # _get and _post must NOT be called
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout: (_ for _ in ()).throw(
                AssertionError("_get must not be called against untrusted listener")
            ),
        )
        monkeypatch.setattr(
            "scripts.supervisor._post",
            lambda path, timeout: (_ for _ in ()).throw(
                AssertionError("_post must not be called against untrusted listener")
            ),
        )

        result = _ensure_recorder({})
        assert result is False
        assert any("NO pertenece" in w for w in warnings_logged)

    def test_proceeds_when_port_free(self, monkeypatch):
        """Port free → returns False without any HTTP recorder control attempt."""
        from scripts.supervisor import PortProbe, _ensure_recorder

        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe("free", None, "test"))
        get_calls = []

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port", lambda port: None
        )
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout=5: get_calls.append(path) or None,
        )
        monkeypatch.setattr(
            "scripts.supervisor._post",
            lambda path, timeout: (0, None),
        )
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)

        result = _ensure_recorder({})
        assert result is False
        assert get_calls == [], "Recorder GET must be skipped when port 8000 is free"


# ── Tests: confirm_stop trust gate ───────────────────────────────────────


class TestConfirmStopTrustGate:
    """confirm_stop must be the single recorder flush/control helper."""

    def test_skips_when_port_untrusted(self, monkeypatch):
        """Untrusted port → return False without calling POST/GET."""
        from scripts.supervisor import PortProbe, confirm_stop

        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe("occupied", 55555, "test"))
        warnings_logged = []

        class FakeLogger:
            def warning(self, msg, *args):
                warnings_logged.append(msg % args if args else msg)
            def info(self, msg, *args):
                pass
            def error(self, msg, *args):
                pass
            def debug(self, msg, *args):
                pass

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port",
            lambda port: 55555 if port == 8000 else None,
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: False,
        )
        monkeypatch.setattr("scripts.supervisor.logger", FakeLogger())
        monkeypatch.setattr(
            "scripts.supervisor._post",
            lambda path, timeout: (_ for _ in ()).throw(
                AssertionError("_post must not be called against untrusted listener")
            ),
        )
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout: (_ for _ in ()).throw(
                AssertionError("_get must not be called against untrusted listener")
            ),
        )

        assert confirm_stop({}, max_wait_s=5.0) is False
        assert any("NO pertenece" in w for w in warnings_logged)

    def test_proceeds_when_port_trusted(self, monkeypatch):
        """Trusted port → proceeds with flush (POST stop is called)."""
        from scripts.supervisor import PortProbe, confirm_stop

        trusted_pid = 44444
        monkeypatch.setattr("scripts.supervisor._probe_port", lambda port: PortProbe("occupied", trusted_pid, "test"))
        post_calls = []

        monkeypatch.setattr(
            "scripts.supervisor._get_pid_from_port",
            lambda port: trusted_pid if port == 8000 else None,
        )
        monkeypatch.setattr(
            "scripts.supervisor._is_pid_trusted_backend",
            lambda pid: pid == trusted_pid,
        )
        monkeypatch.setattr(
            "scripts.supervisor._post",
            lambda path, timeout: post_calls.append(path) or (404, {}),
        )
        monkeypatch.setattr(
            "scripts.supervisor._get",
            lambda path, timeout: None,
        )
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)

        assert confirm_stop({}, max_wait_s=5.0) is False
        assert len(post_calls) == 1, "POST stop must be called for trusted backend"
        assert "/recorder/depth-hf/stop" in post_calls[0]


# ── Tests: main-loop recorder trust gate ──────────────────────────────────
# Verifies that the main supervisor loop skips ALL recorder status polling
# and management when port 8000 is occupied by an untrusted process — even
# when that untrusted backend reports healthy via /health/hot-path.


class TestMainLoopRecorderTrustGate:
    """Main loop healthy path must skip recorder status when port untrusted.

    The _run_supervisor_loop main loop polls /health/hot-path and, if healthy,
    proceeds to check recorder status.  Since micro-iteration 8, the recorder
    status poll is gated behind _is_port_8000_trusted().  An untrusted healthy
    clone on port 8000 must never have its recorder polled or managed.
    """

    # ── Minimal state fixture reused across tests ──────────────────────
    MINIMAL_STATE = {
        "restart_timestamps": [],
        "hot_path_degraded_count": 0,
        "recorder_not_running_count": 0,
        "supervisor_pid": None,
        "started_at": None,
        "backend_pid": None,
        "frontend_pid": None,
        "restart_count": 0,
        "last_restart": None,
        "cooldown_count": 0,
        "in_cooldown": False,
        "cooldown_until": None,
    }

    # ── Shared mock helpers ────────────────────────────────────────────

    @staticmethod
    def _apply_common_mocks(monkeypatch, sup, fake_get, trusted):
        """Apply all mocks needed for _run_supervisor_loop to run safely.

        sup = the ``scripts.supervisor`` module object (kept for _stop_flag).
        """
        sup._stop_flag = False
        monkeypatch.setattr(sup, "_get_process_info", lambda pid: None)
        monkeypatch.setattr(sup, "_sweep_stale_depthhf_marker", lambda state: 0)
        monkeypatch.setattr(sup, "_probe_port", lambda port: sup.PortProbe("occupied" if trusted[1] else "free", trusted[1], "test"))

        def fake_backend_trust():
            is_trusted, pid = trusted
            if pid is None:
                return sup.BackendTrust("free", None, "port 8000 is free")
            if is_trusted:
                return sup.BackendTrust("trusted", pid, "project-owned uvicorn backend")
            return sup.BackendTrust("untrusted", pid, "port 8000 occupied by a process that is not project-owned")

        # Module-level functions defined in supervisor.py
        monkeypatch.setattr(sup, "_get", fake_get)
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: trusted)
        monkeypatch.setattr(sup, "_get_backend_trust", fake_backend_trust)
        monkeypatch.setattr(
            sup, "_load_state", lambda: dict(TestMainLoopRecorderTrustGate.MINIMAL_STATE)
        )
        monkeypatch.setattr(sup, "_save_state", lambda state: None)
        monkeypatch.setattr(sup, "_check_and_update_cooldown", lambda state: (False, 0.0))
        monkeypatch.setattr(sup, "_ensure_recorder", lambda state: False)
        monkeypatch.setattr(sup, "_ensure_frontend", lambda state: None)
        monkeypatch.setattr(sup, "_log_periodic_status", lambda state: None)
        monkeypatch.setattr(sup, "_graceful_shutdown", lambda state: None)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: trusted[1] if port == 8000 else None)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid: [])
        monkeypatch.setattr(sup, "_kill_all_rtb_backends", lambda exclude_pid: 0)
        monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: trusted[0] if pid == trusted[1] else False)
        # Standard library imports — must use string-path format
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: 0.0)
        monkeypatch.setattr("scripts.supervisor.signal.signal", lambda sig, handler: None)
        monkeypatch.setattr("scripts.supervisor.os.getpid", lambda: 12345)

    # ── Tests ──────────────────────────────────────────────────────────

    def test_untrusted_port_skips_recorder_status_in_loop(self, monkeypatch):
        """Untrusted port → main loop skips all hot-path and recorder GET calls."""
        import scripts.supervisor as sup

        get_calls: list[str] = []

        def fake_get(path, timeout=5):
            get_calls.append(path)
            if path == "/health/hot-path":
                return {"healthy": True}
            if "recorder" in path:
                raise AssertionError(
                    f"Recorder GET ({path}) must NOT be called against untrusted port"
                )
            return None

        class FakeLogger:
            def debug(self, msg, *args):
                pass
            def info(self, msg, *args): pass
            def warning(self, msg, *args): pass
            def error(self, msg, *args): pass

        monkeypatch.setattr(sup, "logger", FakeLogger())
        self._apply_common_mocks(monkeypatch, sup, fake_get, trusted=(False, 55555))
        monkeypatch.setattr(sup, "_graceful_shutdown", lambda state: True)
        sleeps = []
        def bounded_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) > sup.HEALTH_INTERVAL_S:
                sup._stop_flag = True
        monkeypatch.setattr(sup.time, "sleep", bounded_sleep)

        sup._run_supervisor_loop()

        # ── Assertions ──
        hot_path_gets = [c for c in get_calls if c == "/health/hot-path"]
        recorder_gets = [c for c in get_calls if "recorder" in c]
        assert len(hot_path_gets) == 0, "Hot-path GET must not be called for untrusted port"
        assert len(recorder_gets) == 0, (
            f"Recorder GET must not be called for untrusted port. "
            f"Unexpected: {recorder_gets}"
        )

    def test_trusted_port_proceeds_to_recorder_status(self, monkeypatch):
        """Trusted port → main loop proceeds with normal recorder status poll.

        When _is_port_8000_trusted returns (True, pid), the recorder status
        GET IS expected — this is the normal healthy-path flow.
        """
        import scripts.supervisor as sup

        get_calls: list[str] = []
        health_count = [0]

        def fake_get(path, timeout=5):
            get_calls.append(path)
            if path == "/health/hot-path":
                health_count[0] += 1
                if health_count[0] >= 2:
                    sup._stop_flag = True
                return {"healthy": True}
            # Recorder status — expected, not an error
            if path == "/recorder/depth-hf/status":
                return {"running": True}
            return None

        class FakeLogger:
            def debug(self, msg, *args): pass
            def info(self, msg, *args): pass
            def warning(self, msg, *args): pass
            def error(self, msg, *args): pass

        monkeypatch.setattr(sup, "logger", FakeLogger())
        self._apply_common_mocks(monkeypatch, sup, fake_get, trusted=(True, 44444))
        monkeypatch.setattr(sup, "_graceful_shutdown", lambda state: True)

        sup._run_supervisor_loop()

        recorder_gets = [c for c in get_calls if "recorder" in c]
        assert len(recorder_gets) >= 1, (
            "Recorder status GET expected for trusted port"
        )
        assert "/recorder/depth-hf/status" in recorder_gets


# ── Tests: main-loop degraded path + untrusted port ──────────────────────
# Verifies that the top-level trust gate (micro-iteration 9) prevents the
# degraded-health branch from processing an untrusted port-8000 listener.
# Without this gate, the supervisor would increment degradation counters
# and eventually trigger restart/cooldown for a sibling clone or manually
# launched backend that it does NOT own.


class TestMainLoopDegradedUntrustedPort:
    """Main loop must skip degradation logic when port 8000 is untrusted.

    An untrusted listener returning ``healthy: false`` must NOT increment
    ``hot_path_degraded_count`` and must NOT trigger a restart.  The
    top-level trust gate added in micro-iteration 9 catches this before
    the healthy/degraded split.
    """

    MINIMAL_STATE = {
        "restart_timestamps": [],
        "hot_path_degraded_count": 0,
        "recorder_not_running_count": 0,
        "supervisor_pid": None,
        "started_at": None,
        "backend_pid": None,
        "frontend_pid": None,
        "restart_count": 0,
        "last_restart": None,
        "cooldown_count": 0,
        "in_cooldown": False,
        "cooldown_until": None,
    }

    @staticmethod
    def _apply_common_mocks(monkeypatch, sup, fake_get, trusted):
        """Apply all mocks needed for _run_supervisor_loop to run safely."""
        sup._stop_flag = False
        monkeypatch.setattr(sup, "_get_process_info", lambda pid: None)
        monkeypatch.setattr(sup, "_sweep_stale_depthhf_marker", lambda state: 0)
        monkeypatch.setattr(sup, "_probe_port", lambda port: sup.PortProbe("occupied" if trusted[1] else "free", trusted[1], "test"))

        def fake_backend_trust():
            is_trusted, pid = trusted
            if pid is None:
                return sup.BackendTrust("free", None, "port 8000 is free")
            if is_trusted:
                return sup.BackendTrust("trusted", pid, "project-owned uvicorn backend")
            return sup.BackendTrust("untrusted", pid, "port 8000 occupied by a process that is not project-owned")

        monkeypatch.setattr(sup, "_get", fake_get)
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: trusted)
        monkeypatch.setattr(sup, "_get_backend_trust", fake_backend_trust)
        monkeypatch.setattr(
            sup, "_load_state",
            lambda: dict(TestMainLoopDegradedUntrustedPort.MINIMAL_STATE),
        )
        monkeypatch.setattr(sup, "_save_state", lambda state: None)
        monkeypatch.setattr(
            sup, "_check_and_update_cooldown", lambda state: (False, 0.0)
        )
        monkeypatch.setattr(sup, "_ensure_recorder", lambda state: False)
        monkeypatch.setattr(sup, "_ensure_frontend", lambda state: None)
        monkeypatch.setattr(sup, "_log_periodic_status", lambda state: None)
        monkeypatch.setattr(sup, "_graceful_shutdown", lambda state: None)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: trusted[1] if port == 8000 else None)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid: [])
        monkeypatch.setattr(sup, "_kill_all_rtb_backends", lambda exclude_pid: 0)
        monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: trusted[0] if pid == trusted[1] else False)
        # restart_backend must NOT be called
        monkeypatch.setattr(
            sup, "_restart_backend",
            lambda state, initial_startup=False: (
                (_ for _ in ()).throw(
                    AssertionError(
                        "_restart_backend must NOT be called for untrusted port"
                    )
                )
            ),
        )
        # stdlib mocks
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: 0.0)
        monkeypatch.setattr(
            "scripts.supervisor.signal.signal", lambda sig, handler: None
        )
        monkeypatch.setattr("scripts.supervisor.os.getpid", lambda: 12345)

    def test_untrusted_port_skips_degradation_counters(self, monkeypatch):
        """Untrusted port must skip degraded handling before any hot-path HTTP call."""
        import scripts.supervisor as sup

        get_calls: list[str] = []
        untrusted_pid = 55555

        def fake_get(path, timeout=5):
            get_calls.append(path)
            if path == "/health/hot-path":
                return {"healthy": False, "issues": ["ws disconected"]}
            if "recorder" in path:
                raise AssertionError(
                    f"Recorder GET ({path}) must NOT be called against untrusted port"
                )
            return None

        info_logs: list[str] = []

        class FakeLogger:
            def debug(self, msg, *args):
                pass
            def info(self, msg, *args):
                info_logs.append(msg % args if args else msg)
            def warning(self, msg, *args): pass
            def error(self, msg, *args): pass

        monkeypatch.setattr(sup, "logger", FakeLogger())
        self._apply_common_mocks(
            monkeypatch, sup, fake_get, trusted=(False, untrusted_pid)
        )
        monkeypatch.setattr(sup, "_graceful_shutdown", lambda state: True)
        sleeps = []
        def bounded_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) > sup.HEALTH_INTERVAL_S:
                sup._stop_flag = True
        monkeypatch.setattr(sup.time, "sleep", bounded_sleep)

        sup._run_supervisor_loop()

        # ── Assertions ──
        hot_path_gets = [c for c in get_calls if c == "/health/hot-path"]
        assert len(hot_path_gets) == 0, "Hot-path GET must not be called for untrusted port"
        # No recorder calls
        recorder_gets = [c for c in get_calls if "recorder" in c]
        assert len(recorder_gets) == 0, (
            "Recorder GET must not be called for untrusted port"
        )

        # _restart_backend must not have been called (would have raised
        # AssertionError from the mock)


# ── Tests: startup degraded path + untrusted port ────────────────────────
# The startup block in _run_supervisor_loop (before the main loop) must
# also skip restart when the port-8000 occupant is untrusted, even if it
# reports degraded health.


class TestStartupDegradedUntrustedPort:
    """Startup block must skip restart for untrusted degraded backend.

    When the supervisor starts and finds an untrusted process on port 8000
    responding with ``healthy: false``, it must NOT attempt to restart it.
    """

    MINIMAL_STATE = {
        "restart_timestamps": [],
        "hot_path_degraded_count": 0,
        "recorder_not_running_count": 0,
        "supervisor_pid": None,
        "started_at": None,
        "backend_pid": None,
        "frontend_pid": None,
        "restart_count": 0,
        "last_restart": None,
        "cooldown_count": 0,
        "in_cooldown": False,
        "cooldown_until": None,
    }

    def test_startup_skips_restart_for_untrusted_degraded(self, monkeypatch):
        """Untrusted degraded backend at startup → log warning, skip restart."""
        import scripts.supervisor as sup

        sup._stop_flag = False
        monkeypatch.setattr(sup, "_get_process_info", lambda pid: None)
        monkeypatch.setattr(sup, "_sweep_stale_depthhf_marker", lambda state: 0)
        monkeypatch.setattr(sup, "_probe_port", lambda port: sup.PortProbe("occupied", 77777, "test"))
        untrusted_pid = 77777
        get_calls: list[str] = []

        def fake_get(path, timeout=5):
            get_calls.append(path)
            if path == "/health/hot-path":
                # First call = startup block.  Set stop flag so main loop
                # does not iterate after startup completes.
                sup._stop_flag = True
                return {"healthy": False, "issues": ["stale data"]}
            return None

        errors_logged: list[str] = []

        class FakeLogger:
            def debug(self, msg, *args): pass
            def info(self, msg, *args): pass
            def warning(self, msg, *args):
                pass
            def error(self, msg, *args):
                errors_logged.append(msg % args if args else msg)

        monkeypatch.setattr(sup, "logger", FakeLogger())
        monkeypatch.setattr(sup, "_get", fake_get)
        monkeypatch.setattr(
            sup,
            "_get_backend_trust",
            lambda: sup.BackendTrust(
                "untrusted",
                untrusted_pid,
                "port 8000 occupied by a process that is not project-owned",
            ),
        )
        # Port 8000 is occupied by untrusted PID
        monkeypatch.setattr(
            sup, "_get_pid_from_port",
            lambda port: untrusted_pid if port == 8000 else None,
        )
        # _find_rtb_backend_pids returns empty → no trusted backends
        monkeypatch.setattr(
            sup, "_find_rtb_backend_pids", lambda exclude_pid: []
        )
        monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: False)
        monkeypatch.setattr(sup, "_kill_pid", lambda pid, tree=False: None)
        monkeypatch.setattr(sup, "_kill_port", lambda port: None)
        monkeypatch.setattr(sup, "_kill_all_rtb_backends", lambda exclude_pid: 0)
        monkeypatch.setattr(
            sup, "_load_state",
            lambda: dict(TestStartupDegradedUntrustedPort.MINIMAL_STATE),
        )
        monkeypatch.setattr(sup, "_save_state", lambda state: None)
        monkeypatch.setattr(
            sup, "_ensure_recorder", lambda state: False
        )
        monkeypatch.setattr(sup, "_ensure_frontend", lambda state: setattr(sup, "_stop_flag", True))
        monkeypatch.setattr(
            sup, "_restart_backend",
            lambda state, initial_startup=False: (
                (_ for _ in ()).throw(
                    AssertionError(
                        "_restart_backend must NOT be called for untrusted port"
                    )
                )
            ),
        )
        monkeypatch.setattr(sup, "_graceful_shutdown", lambda state: True)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
        # stdlib
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: 0.0)
        monkeypatch.setattr(
            "scripts.supervisor.signal.signal", lambda sig, handler: None
        )
        monkeypatch.setattr("scripts.supervisor.os.getpid", lambda: 12345)

        sup._run_supervisor_loop()

        # ── Assertions ──
        # _restart_backend must NOT have been called (mock would raise)
        # Error escalation about untrusted port must be logged
        assert any(
            "untrusted_occupant" in w for w in errors_logged
        ), (
            "Startup must log an untrusted-occupant escalation. "
            f"Logged: {errors_logged}"
        )
        # No /health/hot-path or recorder calls should hit the untrusted occupant
        health_paths = [c for c in get_calls if c == "/health/hot-path"]
        assert len(health_paths) == 0, "Startup must not call /health/hot-path for untrusted port"
        recorder_paths = [c for c in get_calls if "recorder" in c]
        assert len(recorder_paths) == 0, (
            "No recorder calls against untrusted listener"
        )


# ── Tests: main-loop top-level trust gate with trusted port ──────────────
# Verify that the top-level trust gate still allows normal degraded-path
# processing when the port-8000 occupant IS trusted (non-regression).


class TestMainLoopDegradedTrustedPort:
    """Main loop must proceed with degradation counting for trusted ports."""

    MINIMAL_STATE = {
        "restart_timestamps": [],
        "hot_path_degraded_count": 0,
        "recorder_not_running_count": 0,
        "supervisor_pid": None,
        "started_at": None,
        "backend_pid": None,
        "frontend_pid": None,
        "restart_count": 0,
        "last_restart": None,
        "cooldown_count": 0,
        "in_cooldown": False,
        "cooldown_until": None,
    }

    @staticmethod
    def _apply_common_mocks(monkeypatch, sup, fake_get):
        sup._stop_flag = False
        monkeypatch.setattr(sup, "_get_process_info", lambda pid: None)
        monkeypatch.setattr(sup, "_sweep_stale_depthhf_marker", lambda state: 0)
        monkeypatch.setattr(sup, "_probe_port", lambda port: sup.PortProbe("occupied", 44444, "test"))

        monkeypatch.setattr(sup, "_get", fake_get)
        monkeypatch.setattr(sup, "_is_port_8000_trusted", lambda: (True, 44444))
        monkeypatch.setattr(
            sup,
            "_get_backend_trust",
            lambda: sup.BackendTrust("trusted", 44444, "project-owned uvicorn backend"),
        )
        monkeypatch.setattr(
            sup, "_load_state",
            lambda: dict(TestMainLoopDegradedTrustedPort.MINIMAL_STATE),
        )
        monkeypatch.setattr(sup, "_save_state", lambda state: None)
        monkeypatch.setattr(
            sup, "_check_and_update_cooldown", lambda state: (False, 0.0)
        )
        monkeypatch.setattr(sup, "_ensure_recorder", lambda state: False)
        monkeypatch.setattr(sup, "_ensure_frontend", lambda state: None)
        monkeypatch.setattr(sup, "_log_periodic_status", lambda state: None)
        monkeypatch.setattr(sup, "_graceful_shutdown", lambda state: None)
        monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
        monkeypatch.setattr(sup, "_get_pid_from_port", lambda port: 44444 if port == 8000 else None)
        monkeypatch.setattr(sup, "_find_rtb_backend_pids", lambda exclude_pid: [])
        monkeypatch.setattr(sup, "_kill_all_rtb_backends", lambda exclude_pid: 0)
        monkeypatch.setattr(sup, "_is_pid_trusted_backend", lambda pid: True)
        monkeypatch.setattr(
            sup, "_restart_backend",
            lambda state, initial_startup=False: True,
        )
        monkeypatch.setattr("scripts.supervisor.time.sleep", lambda s: None)
        monkeypatch.setattr("scripts.supervisor.time.time", lambda: 0.0)
        monkeypatch.setattr(
            "scripts.supervisor.signal.signal", lambda sig, handler: None
        )
        monkeypatch.setattr("scripts.supervisor.os.getpid", lambda: 12345)

    def test_trusted_port_degraded_proceeds_normally(self, monkeypatch):
        """Trusted port with healthy=false should increment degradation counter.

        This is a non-regression test: the top-level trust gate must NOT
        interfere with normal degraded-path logic when the port occupant
        IS trusted.
        """
        import scripts.supervisor as sup

        get_calls: list[str] = []
        health_count = [0]
        saved_states: list[dict] = []
        trusted_pid = 44444

        def fake_get(path, timeout=5):
            get_calls.append(path)
            if path == "/health/hot-path":
                health_count[0] += 1
                if health_count[0] == 1:
                    # Startup block: return healthy so it passes through
                    return {"healthy": True}
                elif health_count[0] >= 2:
                    # Main loop: return degraded
                    sup._stop_flag = True
                    return {"healthy": False, "issues": ["ws disconected"]}
            return None

        def fake_save_state(state):
            saved_states.append(dict(state))

        warnings_logged: list[str] = []

        class FakeLogger:
            def debug(self, msg, *args): pass
            def info(self, msg, *args): pass
            def warning(self, msg, *args):
                warnings_logged.append(msg % args if args else msg)
            def error(self, msg, *args): pass

        # Override port PID so trust checks pass throughout
        monkeypatch.setattr(sup, "logger", FakeLogger())
        self._apply_common_mocks(monkeypatch, sup, fake_get)
        monkeypatch.setattr(sup, "_graceful_shutdown", lambda state: True)
        # Override AFTER _apply_common_mocks (which sets these to no-op stubs)
        monkeypatch.setattr(sup, "_save_state", fake_save_state)
        monkeypatch.setattr(
            sup, "_get_pid_from_port",
            lambda port: trusted_pid if port == 8000 else None,
        )

        sup._run_supervisor_loop()

        # ── Assertions ──
        # Degradation counter should have been incremented
        assert any(
            "Hot path degradado" in w for w in warnings_logged
        ), "Trusted port degradation must be logged"
        # At least one state save should show incremented counter
        degraded_states = [
            s for s in saved_states
            if s.get("hot_path_degraded_count", 0) > 0
        ]
        assert len(degraded_states) > 0, (
            "hot_path_degraded_count must be incremented for trusted degraded port"
        )
