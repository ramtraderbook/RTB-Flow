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


# -- S1 -- full-sequence canonical-order enforcement -------------------------
# Closes judgment-day WARNING F1: engine_order_hash is derived from
# FULL_ACTOR_ORDER, so it only changes if FULL_ACTOR_ORDER changes. The C1 bug
# was a BUILDER diverging from FULL_ACTOR_ORDER without changing it. This test
# makes the canonical builder (build_raw_actors_and_strategy.actor_factories,
# the one used by cache build + planner parity) match FULL_ACTOR_ORDER EXACTLY,
# so any future builder drift fails red and the FULL_ACTOR_ORDER-derived hash
# stays semantically equal to the real registration order.

def test_actor_factories_subsequence_matches_full_actor_order() -> None:
    """actor_factories class-name order must be a subsequence of FULL_ACTOR_ORDER."""
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER

    source = ENGINE_RUNNER.read_text(encoding="utf-8")
    body = _extract_list_body(source, "actor_factories")
    # Ordered class-name string literals as they appear in the factory list.
    found = re.findall(r'"(\w+Actor)"', body)
    canon_set = set(FULL_ACTOR_ORDER)
    found_in_canon = [a for a in found if a in canon_set]
    expected = [a for a in FULL_ACTOR_ORDER if a in set(found)]
    assert found_in_canon == expected, (
        "actor_factories order diverges from FULL_ACTOR_ORDER "
        "(engine_order_hash would not detect this).\n"
        f"factories (canonical subset): {found_in_canon}\n"
        f"FULL_ACTOR_ORDER (present subset): {expected}"
    )


# -- S2 -- full-sequence canonical-order enforcement for live actors_list -----
# Closes the coverage gap: S1 gates actor_factories (Site 2, backtest+cache);
# S2 gates actors_list (Site 3, live/paper). Live path always builds all 19
# actors (no dep-plan pruning), so we assert EXACT equality with FULL_ACTOR_ORDER
# rather than the S1-style subsequence check.
#
# FALSE-GREEN TRAP: actors_list holds instance-variable names (e.g. vwap_actor),
# NOT class-name string literals. re.findall('"(\w+Actor)"', body) returns [] on
# this body -- a vacuously-passing test that never catches drift. S2 resolves
# var->class via instantiation lines before comparing to FULL_ACTOR_ORDER.

def test_actors_list_subsequence_matches_full_actor_order() -> None:
    """actors_list (Site 3 live) class-name order must exactly match FULL_ACTOR_ORDER.

    Uses exact equality (not subsequence) because the live path always builds
    all 19 actors -- a subsequence check would silently pass on omissions.
    """
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER

    source = RUN_LIVE.read_text(encoding="utf-8")

    # Step 1: extract ordered instance-variable names from the actors_list literal.
    body = _extract_list_body(source, "actors_list")
    ordered_vars = [
        v.strip()
        for v in body.split(",")
        if v.strip() and re.match(r"^\w+$", v.strip())
    ]

    # Step 2: build var->class map from instantiation lines in the same source.
    # Matches lines like:  vwap_actor = VWAPActor(
    pairs = re.findall(r"(?m)^\s*(\w+)\s*=\s*(\w+Actor)\s*\(", source)
    var_to_class: dict[str, str] = {var: cls for var, cls in pairs}

    # Every var in actors_list must resolve to a known Actor class.
    unresolved = [v for v in ordered_vars if v not in var_to_class]
    assert not unresolved, (
        f"actors_list contains vars with no matching instantiation line: {unresolved}\n"
        f"Known var->class map: {var_to_class}"
    )

    # Step 3: resolve to class names and assert exact equality with FULL_ACTOR_ORDER.
    live_class_order = [var_to_class[v] for v in ordered_vars]
    expected = list(FULL_ACTOR_ORDER)

    if live_class_order != expected:
        if len(live_class_order) != len(expected):
            diag = f"length mismatch: live={len(live_class_order)} vs expected={len(expected)}"
        else:
            first_diff = next(
                (i for i, (a, b) in enumerate(zip(live_class_order, expected)) if a != b),
                None,
            )
            diag = f"first divergence at index {first_diff}" if first_diff is not None else "count differs"
        raise AssertionError(
            "actors_list (Site 3 live) diverges from FULL_ACTOR_ORDER -- "
            "live/backtest drift detected.\n"
            f"live:     {live_class_order}\n"
            f"expected: {expected}\n"
            f"diagnostic: {diag}"
        )
