"""WS-B.4 — Sequential exit-code honesty: build_cache_nautilus.py must exit 1
when a chunk fails in sequential mode (--workers 1 or single chunk).

Current behaviour: the sequential path catches exceptions and prints "ERROR: ...",
but never calls sys.exit(1) — it falls through to the success footer and exits 0.
This causes CI pipelines to miss failures silently.

After the fix: any chunk exception in the sequential path triggers sys.exit(1).

NOTE: This test spawns a subprocess because sys.exit() cannot be tested any other
way without mocking the entire script; subprocess allows us to inspect the real
exit code without affecting the test runner's own process.
"""
from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

# ── helpers ───────────────────────────────────────────────────────────────────

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_PYTHON = "C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe"
_BUILD_SCRIPT = str(_PROJECT_ROOT / "scripts" / "build_cache_nautilus.py")


def _run_build_script_with_patched_chunk(tmp_path: Path, extra_args: list[str] | None = None) -> subprocess.CompletedProcess:
    """Run build_cache_nautilus in a subprocess where _build_chunk always raises.

    We inject a conftest-style monkeypatch via a small wrapper script that:
    1. Replaces _build_chunk in the module with a function that raises RuntimeError.
    2. Calls main() so the sequential path actually hits that chunk.

    The data dir points to a non-existent directory so we don't need real data
    (the error fires before any parquet read).
    """
    wrapper = textwrap.dedent(f"""\
        import sys
        sys.path.insert(0, r"{_PROJECT_ROOT}")
        sys.path.insert(0, r"C:/Users/ramir/Desktop/RTB-Flow-nautilus")

        import scripts.build_cache_nautilus as m

        # Patch _build_chunk to always raise
        def _fail_chunk(chunk_days, save_from_day, args):
            raise RuntimeError("Injected failure — simulating chunk error for WS-B.4 test")

        m._build_chunk = _fail_chunk

        # Also patch sys.argv so main() gets sensible args
        sys.argv = [
            "build_cache_nautilus.py",
            "--from", "2026-03-10",
            "--to", "2026-03-10",
            "--workers", "1",
            "--cache-dir", r"{tmp_path}",
            "--data-dir", r"{tmp_path / 'data'}",
        ]
        {" ".join(extra_args or [])}
        m.main()
    """)

    result = subprocess.run(
        [_NAUTILUS_PYTHON, "-c", wrapper],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result


# ── T-B4.1: sequential path exits 1 on chunk failure ─────────────────────────

def test_sequential_exit_code_1_on_chunk_failure(tmp_path):
    """WS-B.4 T-B4.1 — Sequential path (--workers 1) must exit 1 when _build_chunk raises.

    This FAILS before the fix because the current sequential path catches the
    exception, prints an error, and continues — exiting 0 (success).
    """
    result = _run_build_script_with_patched_chunk(tmp_path)

    assert result.returncode == 1, (
        f"Expected exit code 1 on chunk failure, got {result.returncode}.\n"
        f"stdout: {result.stdout[-500:]}\n"
        f"stderr: {result.stderr[-500:]}"
    )


# ── T-B4.2: error is surfaced in output ───────────────────────────────────────

def test_sequential_failure_surfaced_in_output(tmp_path):
    """WS-B.4 T-B4.2 — The failure reason must appear in stdout or stderr."""
    result = _run_build_script_with_patched_chunk(tmp_path)

    combined = result.stdout + result.stderr
    assert "ERROR" in combined or "error" in combined.lower() or "Injected failure" in combined, (
        f"Expected error information in output but got:\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


# ── T-B4.3: success path still exits 0 ───────────────────────────────────────

def test_sequential_exits_0_on_success(tmp_path):
    """WS-B.4 T-B4.3 — When _build_chunk succeeds, exit code must still be 0."""
    wrapper = textwrap.dedent(f"""\
        import sys
        sys.path.insert(0, r"{_PROJECT_ROOT}")
        sys.path.insert(0, r"C:/Users/ramir/Desktop/RTB-Flow-nautilus")

        import scripts.build_cache_nautilus as m

        # Patch _build_chunk to succeed. The sequential main() loop reads named
        # attributes (result.days_cached, ...), so return a real BuildChunkResult
        # (a clean default = no skips/failures/errors → is_complete True → exit 0)
        # rather than a bare legacy 3-tuple.
        def _ok_chunk(chunk_days, save_from_day, args):
            return m.BuildChunkResult()

        m._build_chunk = _ok_chunk

        sys.argv = [
            "build_cache_nautilus.py",
            "--from", "2026-03-10",
            "--to", "2026-03-10",
            "--workers", "1",
            "--cache-dir", r"{tmp_path}",
            "--data-dir", r"{tmp_path / 'data'}",
        ]
        m.main()
    """)

    result = subprocess.run(
        [_NAUTILUS_PYTHON, "-c", wrapper],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, (
        f"Expected exit code 0 on success, got {result.returncode}.\n"
        f"stdout: {result.stdout[-500:]}\nstderr: {result.stderr[-500:]}"
    )
