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


# -- T1.12 -- run_live_nautilus.py: delegation to canonical builder -----------
# After PR2, actors_list literal is removed. _build_actors_and_strategy is a
# thin wrapper delegating to build_raw_actors_and_strategy(live_mode=True,
# actor_plan=None). FootprintActor→LevelRejectionActor ordering is transitively
# enforced by T1.11 (actor_factories in the canonical builder).

def _extract_live_builder_body(source: str) -> str:
    """Extract _build_actors_and_strategy function body from run_live_nautilus.py."""
    func_match = re.search(r"(?m)^def _build_actors_and_strategy\b", source)
    assert func_match is not None, "_build_actors_and_strategy not found in run_live_nautilus.py"
    func_start = func_match.start()
    next_toplevel = re.search(r"(?m)^(?:def |if )\w", source[func_start + 1:])
    if next_toplevel is None:
        return source[func_start:]
    return source[func_start : func_start + 1 + next_toplevel.start()]


def test_footprint_before_level_rej_live_actors_list() -> None:
    """Live _build_actors_and_strategy delegates to canonical builder (PR2+).

    After PR2, the actors_list literal is removed; _build_actors_and_strategy is a
    thin wrapper calling build_raw_actors_and_strategy(live_mode=True, actor_plan=None).
    The FootprintActor→LevelRejectionActor constraint is transitively enforced by T1.11
    (actor_factories in the canonical builder, which is itself gated by that test).
    """
    source = RUN_LIVE.read_text(encoding="utf-8")
    body = _extract_live_builder_body(source)
    assert "build_raw_actors_and_strategy" in body, (
        "T1.12: _build_actors_and_strategy must delegate to build_raw_actors_and_strategy"
    )
    assert "live_mode=True" in body, (
        "T1.12: delegation must pass live_mode=True "
        "(transitively enforces FootprintActor→LevelRejectionActor ordering)"
    )
    assert "actor_plan=None" in body, (
        "T1.12: delegation must pass actor_plan=None (live builds all 19 actors)"
    )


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


# -- S2 -- full-sequence canonical-order enforcement for live builder ----------
# After PR2, actors_list literal is removed (ADR-7). S2 now verifies that
# _build_actors_and_strategy is a thin wrapper calling build_raw_actors_and_strategy
# with live_mode=True and actor_plan=None. The FULL_ACTOR_ORDER constraint is
# transitively maintained: S1 gates actor_factories in the canonical builder;
# S2 gates that the live path delegates to that same canonical builder.

def test_actors_list_subsequence_matches_full_actor_order() -> None:
    """Live builder delegates to canonical builder — FULL_ACTOR_ORDER transitively enforced.

    After PR2, _build_actors_and_strategy delegates to build_raw_actors_and_strategy
    with live_mode=True, actor_plan=None. The canonical builder's full 19-actor order
    is already enforced by S1 (actor_factories). This test verifies the delegation
    contract: correct function, correct live_mode flag, correct actor_plan sentinel.

    If either S1 or S2 is red, the live path cannot guarantee FULL_ACTOR_ORDER parity.
    """
    source = RUN_LIVE.read_text(encoding="utf-8")
    body = _extract_live_builder_body(source)

    assert "build_raw_actors_and_strategy" in body, (
        "S2: live _build_actors_and_strategy must delegate to build_raw_actors_and_strategy. "
        "If the actors_list literal was restored, revert to the PR1-era S2 implementation."
    )
    assert "live_mode=True" in body, (
        "S2: delegation must pass live_mode=True "
        "(OITrackerActor warmup + strategy live context; required for FULL_ACTOR_ORDER parity)"
    )
    assert "actor_plan=None" in body, (
        "S2: delegation must pass actor_plan=None "
        "(live always builds all 19 actors; dep-plan pruning would cause live/backtest drift)"
    )


# -- S3 -- execution_mode default in live builder is nautilus_trade_fill ------
# Closes the silent-regression risk (ADR-4): live sim_config (BacktestConfig)
# does NOT carry the CLI --execution-mode override; only live_config.execution_mode
# does. The explicit default in _build_actors_and_strategy's signature is the
# declared safe fallback for the live/paper fill path.

def test_live_builder_default_execution_mode_is_nautilus_trade_fill() -> None:
    """_build_actors_and_strategy must default execution_mode to 'nautilus_trade_fill'.

    This is the single declared safe default for the live/paper fill path.
    live_config.execution_mode defaults to the same value, but this test ensures
    the wrapper's own signature is also correct so callers without an explicit
    execution_mode cannot silently fall back to the compat/legacy fill path.
    """
    source = RUN_LIVE.read_text(encoding="utf-8")
    func_match = re.search(r"(?m)^def _build_actors_and_strategy\b", source)
    assert func_match is not None, "_build_actors_and_strategy not found in run_live_nautilus.py"
    # Extract the function signature up to the closing ') -> tuple:'.
    sig_end = source.index(") -> tuple:", func_match.start())
    signature = source[func_match.start() : sig_end + len(") -> tuple:")]
    assert 'execution_mode: str = "nautilus_trade_fill"' in signature, (
        "S3: live builder signature must default execution_mode to 'nautilus_trade_fill'.\n"
        f"Actual signature:\n{signature}"
    )
