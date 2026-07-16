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

import re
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


# ── JD-R2 FIX 2 (WU-R2-FIX2) — full hash-covered-dir scan, not just the ─────
# G1 touch-list. WU14 only closed general/ (11 files); Judge A caught 12
# more hardcoded defaults left in orderflow/ (the OTHER hash-covered dir,
# per `_HASHED_INDICATOR_DIRS = ("general", "orderflow", "technical")` in
# backend_nautilus/backtest/cache.py). This scan is directory-walk based
# (not a fixed touch-list) so a FUTURE actor added to any hash-covered dir
# with the same hardcoded default regresses this test immediately instead
# of silently reintroducing the bug the touch-list approach missed.

_HASHED_INDICATOR_SUBDIRS = ("general", "orderflow", "technical")


def _iter_hashed_actor_py_files():
    for subdir in _HASHED_INDICATOR_SUBDIRS:
        base = _PROJECT_ROOT / "backend_nautilus" / "indicators" / subdir
        if not base.is_dir():
            continue
        yield from sorted(base.rglob("*.py"))


def test_no_hardcoded_dev_path_in_any_hash_covered_actor_dir():
    """Zero-tolerance scan: NO file under backend_nautilus/indicators/
    {general,orderflow,technical} (the hash-covered actor dirs) may contain
    the literal dev-machine path — covers ALL actors, not just the fixed
    touch-lists (G1's 11 general/ files + FIX2's 12 orderflow/ files),
    so this class of regression cannot silently reappear."""
    offenders = []
    for path in _iter_hashed_actor_py_files():
        source = path.read_text(encoding="utf-8")
        if _DEV_PATH_LITERAL in source:
            offenders.append(str(path.relative_to(_PROJECT_ROOT)))
    assert offenders == [], (
        f"Hardcoded dev-path literal still present in hash-covered actor "
        f"file(s): {offenders}"
    )


def test_hashed_indicator_subdirs_scan_is_non_empty():
    """Sanity: the directory walk itself must find files (catches a typo'd
    subdir name silently passing the scan above with zero files checked)."""
    files = list(_iter_hashed_actor_py_files())
    assert len(files) > 10, (
        f"Expected the general/orderflow/technical scan to find more than "
        f"10 .py files, found {len(files)} — the walk may be misconfigured."
    )


# ── D1 (cribado-r3-residual-seams) — username-agnostic dev-path pattern ────
# The literal-based scans above (_DEV_PATH_LITERAL) only catch the exact
# 'ramir' clone path. A fresh clone under a DIFFERENT Windows username (e.g.
# CI, another dev machine, this very sandbox at
# C:/Users/Administrator/orca/workspaces/...) would still hardcode ITS OWN
# machine-specific Users/<name>/Desktop path and slip past a literal-only
# check. This regex scan generalizes to ANY Windows user-home/Desktop dev
# path, added ALONGSIDE the existing literal tests (ADR-4 negative-test
# precedent — never weakened, never replaced).

_DEV_PATH_PATTERN = re.compile(r"[A-Za-z]:[\\/]Users[\\/][^\\/\s\"']+[\\/]Desktop")


def test_no_hardcoded_dev_path_pattern_in_any_hash_covered_actor_dir():
    """Username-agnostic scan: catches ANY Windows user-home/Desktop dev
    path (not just the literal 'ramir' one) in a hash-covered actor file."""
    offenders = []
    for path in _iter_hashed_actor_py_files():
        source = path.read_text(encoding="utf-8")
        if _DEV_PATH_PATTERN.search(source):
            offenders.append(str(path.relative_to(_PROJECT_ROOT)))
    assert offenders == [], (
        f"Machine-specific dev-path pattern still present in hash-covered "
        f"actor file(s): {offenders}"
    )


def test_dev_path_pattern_matches_a_different_username_fixture():
    """Positive-match proof (self-verifying, does NOT depend on repo state):
    the compiled regex must actually match a synthetic path under a
    DIFFERENT username than the literal 'ramir' one — proving the pattern
    generalizes, not just re-detects the same literal."""
    assert _DEV_PATH_PATTERN.search(
        "C:/Users/someoneelse/Desktop/RTB-Flow-v1.0/data"
    ), "Pattern must match a different-username Windows dev path."
    assert _DEV_PATH_PATTERN.search(
        r"C:\Users\ci-runner\Desktop\RTB-Flow-v1.0\data"
    ), "Pattern must match backslash-separated paths too."
    assert not _DEV_PATH_PATTERN.search(
        "data/nautilus_indicator_cache/btcusdt_precise"
    ), "Pattern must NOT match an ordinary repo-relative path (false positive)."
