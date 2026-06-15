"""Structural tests for C1: FootprintActor must precede LevelRejectionActor.

These tests are FAST (no replay, no data files, no network) -- they inspect
source code ordering only.

Rationale: Nautilus dispatches on_bar in actor registration order. LevelRej-
ectionActor.on_bar cross-reads footprint_vpoc/vah/val_{1h,4h} from the reg-
istry. FootprintActor publishes those keys in its own on_bar. Therefore,
FootprintActor MUST be registered (and dispatched) BEFORE LevelRejectionActor
in every builder, or level_rejection_* will read the PREVIOUS period's footprint
values (1h/4h lag). All three builders must match.
"""
from __future__ import annotations

import re
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENGINE_RUNNER = PROJECT_ROOT / "backend_nautilus" / "backtest" / "engine_runner.py"
RUN_LIVE = PROJECT_ROOT / "scripts" / "run_live_nautilus.py"


def _extract_list_body(source: str, list_var: str) -> str:
    """Return the content of the first list literal assigned to *list_var*.

    Handles both plain assignments (``var = [``) and type-annotated assignments
    (``var: list[...] = [``).  Uses a regex anchored to line-start so that
    mentions in docstrings or keyword-argument positions are not matched.
    """
    # Regex: line starts with optional indentation, then the variable name,
    # then an optional ": <type>" annotation (greedy up to first '='), then '= ['.
    pattern = rf'(?m)^\s*{re.escape(list_var)}\b(?:\s*:[^=\n]*)?\s*=\s*\['
    m = re.search(pattern, source)
    assert m is not None, (
        f"Could not find assignment statement for '{list_var}' in source"
    )
    # m.end() - 1 is the position of the '[' that opens the list literal.
    bracket_open = m.end() - 1

    depth = 0
    for i, ch in enumerate(source[bracket_open:], start=bracket_open):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return source[bracket_open + 1 : i]

    raise AssertionError(f"Unmatched bracket in list '{list_var}'")


def _assert_order(list_body: str, first: str, second: str, ctx: str) -> None:
    """Assert *first* appears at a lower character index than *second*."""
    idx_first = list_body.find(first)
    idx_second = list_body.find(second)
    assert idx_first != -1, f"'{first}' not found in {ctx}"
    assert idx_second != -1, f"'{second}' not found in {ctx}"
    assert idx_first < idx_second, (
        f"ORDER VIOLATION in {ctx}: '{first}' (pos {idx_first}) must come "
        f"BEFORE '{second}' (pos {idx_second}) but it does not.\n"
        f"Snippet:\n{list_body.strip()[:400]}"
    )


# -- T1.9 -- build_registry_and_actors: actors_with_bar ----------------------

def test_footprint_before_level_rej_actors_with_bar() -> None:
    """actors_with_bar: footprint_actor must precede level_rej_actor."""
    source = ENGINE_RUNNER.read_text(encoding="utf-8")
    body = _extract_list_body(source, "actors_with_bar")
    _assert_order(body, "footprint_actor", "level_rej_actor",
                  "actors_with_bar (build_registry_and_actors)")


# -- T1.10 -- build_registry_and_actors: actors_tick -------------------------

def test_footprint_before_level_rej_actors_tick() -> None:
    """actors_tick: footprint_actor must precede level_rej_actor."""
    source = ENGINE_RUNNER.read_text(encoding="utf-8")
    body = _extract_list_body(source, "actors_tick")
    _assert_order(body, "footprint_actor", "level_rej_actor",
                  "actors_tick (build_registry_and_actors)")


# -- T1.11 -- build_raw_actors_and_strategy: actor_factories ------------------

def test_footprint_before_level_rej_actor_factories() -> None:
    """actor_factories: FootprintActor tuple must precede LevelRejectionActor tuple."""
    source = ENGINE_RUNNER.read_text(encoding="utf-8")
    body = _extract_list_body(source, "actor_factories")
    # The tuples use the class name strings as the first element.
    _assert_order(body, '"FootprintActor"', '"LevelRejectionActor"',
                  "actor_factories (build_raw_actors_and_strategy)")


# -- T1.12 -- run_live_nautilus.py: actors_list -------------------------------

def test_footprint_before_level_rej_live_actors_list() -> None:
    """actors_list in run_live_nautilus.py: footprint_actor must precede level_rej_actor."""
    source = RUN_LIVE.read_text(encoding="utf-8")
    body = _extract_list_body(source, "actors_list")
    _assert_order(body, "footprint_actor", "level_rej_actor",
                  "actors_list (run_live_nautilus.py)")
