from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]
LOCAL_DATA_DIR = PROJECT_ROOT / "data"
FIXTURE_DATA_DIR = Path(__file__).resolve().parent / "data"
FORCE_FIXTURE_ENV = "RTB_FLOW_FORCE_CI_FIXTURE_DATA"


def fixture_path() -> Path:
    """Return the committed CI fixture data directory."""
    return FIXTURE_DATA_DIR


def resolve_data_dir(required_files: Iterable[str] = ()) -> Path:
    """Prefer local data; fallback to committed fixtures; fail if required files are absent."""
    required = tuple(required_files)
    candidates = [FIXTURE_DATA_DIR] if os.getenv(FORCE_FIXTURE_ENV) else [LOCAL_DATA_DIR, FIXTURE_DATA_DIR]

    missing_by_candidate: list[str] = []
    for candidate in candidates:
        missing = [rel for rel in required if not (candidate / rel).exists()]
        if not missing:
            return candidate
        missing_by_candidate.append(f"{candidate}: {', '.join(missing)}")

    details = "; ".join(missing_by_candidate) or "no candidate data directories configured"
    raise FileNotFoundError(f"Required test data not found ({details})")
