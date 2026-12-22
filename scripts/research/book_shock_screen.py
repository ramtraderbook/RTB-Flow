#!/usr/bin/env python
"""Research-only bounded count-only BTC book-shock pilot CLI."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.analysis.book_shock import cli_main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(cli_main())
