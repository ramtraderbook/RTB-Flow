"""WU14 (cribado-r2-sibling-paths, G1) — no hardcoded dev-machine paths in
hash-covered actor defaults.

Cache-key-integrity spec: "No Hardcoded Machine-Specific Paths in Hash-
Covered Actors" — the ``data_dir`` default of these 11 accumulator/actor
files must be derived from the repo root (``Path(__file__).resolve()``),
not a literal absolute path pointing at a single developer's clone.
Callers always override this default explicitly; it only matters for
standalone construction (tests, ad-hoc scripts).

Pure sys-py source-scan — no Nautilus engine import needed.
"""
from __future__ import annotations

from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]

# The exact G1 touch-list (design.md Decision 7 / tasks.md WU14) — the 11
# files whose `data_dir` default previously hardcoded a single developer's
# clone path.
_G1_TOUCH_LIST = (
    "backend_nautilus/indicators/base_accumulator_actor.py",
    "backend_nautilus/indicators/general/bar_stats_actor.py",
    "backend_nautilus/indicators/general/funding_actor.py",
    "backend_nautilus/indicators/general/general_accumulators_actor.py",
    "backend_nautilus/indicators/general/net_positions_actor.py",
    "backend_nautilus/indicators/general/ohlcv_actor.py",
    "backend_nautilus/indicators/general/oi_tracker_actor.py",
    "backend_nautilus/indicators/general/price_levels_actor.py",
    "backend_nautilus/indicators/general/volume_profile_actor.py",
    "backend_nautilus/indicators/general/vwap_actor.py",
    "backend_nautilus/indicators/general/vwap_multiperiod_actor.py",
)

_DEV_PATH_LITERAL = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/data"


def test_g1_touch_list_has_no_dev_path_literal():
    """None of the 11 G1 files must contain the hardcoded dev-machine
    data_dir default literal."""
    offenders = []
    for rel_path in _G1_TOUCH_LIST:
        source = (_PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
        if _DEV_PATH_LITERAL in source:
            offenders.append(rel_path)
    assert offenders == [], f"Hardcoded dev-path literal still present in: {offenders}"


def test_g1_touch_list_files_exist():
    """Sanity: the touch-list itself must resolve to real files (catches a
    typo'd path silently passing the scan above via a missing file)."""
    for rel_path in _G1_TOUCH_LIST:
        assert (_PROJECT_ROOT / rel_path).is_file(), f"Missing file: {rel_path}"


def test_g1_files_derive_data_dir_from_file_location():
    """Each file's data_dir default must be derived from Path(__file__) —
    not just ABSENT the literal, but actually repo-root-relative."""
    for rel_path in _G1_TOUCH_LIST:
        source = (_PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
        assert "Path(__file__).resolve().parents[" in source, (
            f"{rel_path}: data_dir default must derive from "
            f"Path(__file__).resolve().parents[N] / 'data'"
        )
