#!/usr/bin/env python
"""Research-only Donchian robustness study CLI."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.analysis.swing_robustness.cli import cli_main  # noqa: E402


if __name__ == '__main__':
    raise SystemExit(cli_main())
