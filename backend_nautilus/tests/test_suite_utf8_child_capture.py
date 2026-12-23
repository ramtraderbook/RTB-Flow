"""Regression: child-process non-UTF-8 output must not poison fd capture.

On Windows (UTF-8 mode off, cp1252 locale), a spawned Python child inherits
pytest's fd capture target.  Its stdio defaults to cp1252, so ``—`` (U+2014)
is emitted as byte 0x97, which is invalid UTF-8.  In isolation pytest's
capture stream decodes with ``errors="replace"`` and hides this, but when an
in-process CLI helper reconfigures the capture stream with
``reconfigure(encoding="utf-8")`` (which resets errors to strict), the next
item_capture read raises UnicodeDecodeError and the unread byte 0x97 poisons
all following tests.

``backend_nautilus/tests/conftest.py`` forces UTF-8 for child Python
processes (via env defaults, preserving explicit caller values).  This test
reproduces the cascade inside a tiny isolated pytest run: one test reconfigures
its capture streams like the CLI scripts do, then spawns a child that writes
an em-dash to stdout/stderr; a following test must still run and pass.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def test_child_process_em_dash_survives_reconfigured_capture(tmp_path: Path) -> None:
    (tmp_path / "conftest.py").write_text("", encoding="utf-8")
    (tmp_path / "emit_em_dash.py").write_text(
        "import sys\n"
        "sys.stdout.write('YAMLSignalStrategy stopped — 0 signals emitted, 0 trades\\n')\n"
        "sys.stderr.write('YAMLSignalStrategy stopped — 0 signals emitted, 0 trades\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stderr.flush()\n",
        encoding="utf-8",
    )
    (tmp_path / "test_cascade.py").write_text(
        "import subprocess\n"
        "import sys\n"
        "from pathlib import Path\n"
        "\n"
        "HERE = Path(__file__).resolve().parent\n"
        "\n"
        "def test_01_reconfigured_capture_receives_child_em_dash():\n"
        "    sys.stdout.reconfigure(encoding='utf-8')\n"
        "    sys.stderr.reconfigure(encoding='utf-8')\n"
        "    subprocess.run([sys.executable, str(HERE / 'emit_em_dash.py')], check=True)\n"
        "\n"
        "def test_02_following_test_still_captured():\n"
        "    print('still here')\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest",
            "-p", "no:cacheprovider", "-q", str(tmp_path / "test_cascade.py"),
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert result.returncode == 0, (
        f"nested pytest failed (rc={result.returncode}); child stdio was not UTF-8.\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert "2 passed" in result.stdout, result.stdout + result.stderr
