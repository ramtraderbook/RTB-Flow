from __future__ import annotations

import ast
import datetime as _dt
import io
import sys
import time
import tokenize
from pathlib import Path

import pandas as pd
import pytest
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import (
    build_registry_and_actors,
    build_strategy,
    run_replay_loop,
)
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir


PROJECT_ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"
DAY = "2026-03-10"
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{DAY}.parquet",)
# Guard: resolve_data_dir raises FileNotFoundError only when BOTH local data/ and the
# committed fixture lack the required file (e.g. fixture not present on clean runner).
# On a normal CI checkout the committed fixture under tests/fixtures/data/ is found
# automatically, so _DATA_AVAILABLE stays True and all tests run.
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = PROJECT_ROOT / "data"  # placeholder — never accessed when _DATA_AVAILABLE=False
    _DATA_AVAILABLE = False
AGG_TRADES = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"
REPLAY_START_MS = 1_773_100_800_000
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
BACKTEST_PATHS = (
    PROJECT_ROOT / "backend_nautilus" / "signals",
    PROJECT_ROOT / "backend_nautilus" / "indicators",
    PROJECT_ROOT / "backend_nautilus" / "backtest",
    # JD Phase 3a (2026-07-15, FIX-C): registry/ and utils/ are value-seam
    # directories every indicator crosses (registry publishes indicator
    # values; utils is shared low-level helpers) — both are CLEAN of
    # wall-clock today; adding them here is a guard against future
    # regressions, not a fix for an existing leak.
    PROJECT_ROOT / "backend_nautilus" / "registry",
    PROJECT_ROOT / "backend_nautilus" / "utils",
    # JD PROMPT B F5: data/ (catalog_helpers.py, klines*.py, oi_lookup.py,
    # depth_data.py) is loaded directly by the replay/backtest path and was
    # previously UNSCANNED — a future wall-clock read there would have
    # escaped the gate. Clean today; added as a forward guard.
    PROJECT_ROOT / "backend_nautilus" / "data",
    # generator/ DOES have wall-clock (nautilus_batch_worker.py) but every
    # call site there is DB run-status bookkeeping / outer-subprocess elapsed-
    # time telemetry (updated_at column, elapsed_seconds column) — never an
    # indicator value or a strategy decision input (the actual replay called
    # from within this worker runs on its own sim-time-bound engine). Chose to
    # SCAN generator/ with call-site-granular `# wall-clock-ok:` markers
    # (verified by reading nautilus_batch_worker.py in full) rather than
    # leaving it unscanned, so any FUTURE wall-clock call added to this
    # directory still gets caught unless explicitly justified inline.
    PROJECT_ROOT / "backend_nautilus" / "generator",
)

# Whole-file allowlist is INTENTIONALLY EMPTY. A mutation test (2026-07-14)
# proved the old whole-file skip ("if rel in self.allowlist: continue") was
# blind to any NEW wall-clock call added anywhere in an allowlisted file — it
# didn't matter if the new call sat right next to a decision-path read. The
# 3 previously-listed files (vwap_multiperiod.py, nautilus_cache.py,
# report.py) were migrated to call-site-granular inline markers instead: an
# exact `# wall-clock-ok: <reason>` trailing comment on the offending call's
# line (see _line_has_marker below). Do NOT resurrect whole-file entries here
# — add an inline marker at the exact call site instead.
ALLOWLIST: dict[str, str] = {}

# Trailing-comment marker that exempts ONLY the exact line it appears on
# (checked against both the call's start line and end line, so wrapped
# multi-line calls are covered too). This replaces the old whole-file
# ALLOWLIST dict lookup.
_INLINE_MARKER = "wall-clock-ok"


def _dotted_chain(expr: ast.expr) -> list[str] | None:
    """Walk a (possibly nested) attribute chain down to its base Name.

    `datetime.datetime.now` -> ["datetime", "datetime", "now"]
    `pd.Timestamp.now`      -> ["pd", "Timestamp", "now"]
    `time.time`             -> ["time", "time"]
    Anything not rooted in a plain Name (e.g. a call result, subscript,
    f-string, etc.) returns None — not resolvable, not flagged. Works for
    ANY expression position, not just a Call target — it's reused for
    assignment RHS values (FIX-B4) and `getattr()` arguments (FIX-B2).
    """
    parts: list[str] = []
    cur = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return parts
    return None


def _resolve_expr(expr: ast.expr, alias_map: dict[str, str]) -> str | None:
    """Resolve ANY expression (Call target, assignment RHS, getattr() arg)
    to a canonical dotted target using `alias_map`, following import aliases
    and same-scope rebinds. A bare Name is resolvable ONLY if it is bound in
    `alias_map` (no identity fallback — an unrelated local variable that
    happens to be named e.g. `time` must never resolve to the `time`
    module). An attribute chain's BASE defaults to itself when unresolved
    (so plain `time.time()` still resolves even in files that use module-
    level `import time` picked up by the caller's alias map).
    """
    if isinstance(expr, ast.Name):
        return alias_map.get(expr.id)
    chain = _dotted_chain(expr)
    if not chain:
        return None
    base, *rest = chain
    canonical_base = alias_map.get(base, base)
    if not rest:
        return canonical_base
    return ".".join([canonical_base, *rest])


def _resolve_call(node: ast.Call, alias_map: dict[str, str]) -> str | None:
    """Resolve a Call node's target to a canonical dotted target."""
    return _resolve_expr(node.func, alias_map)


def _resolve_getattr_dispatch(inner_call: ast.Call, alias_map: dict[str, str]) -> str | None:
    """FIX-B2: detect `getattr(<module-or-alias>, '<attr>')` used as a
    dynamic-dispatch call target, e.g. `getattr(time, 'time')()` or
    `getattr(datetime, 'now')()`, and resolve it to the SAME canonical
    dotted form a direct attribute access would produce (`time.time`,
    `datetime.now`) so it hits the same banned-set check.
    """
    func = inner_call.func
    if not (isinstance(func, ast.Name) and func.id == "getattr"):
        return None
    if len(inner_call.args) < 2:
        return None
    module_arg, attr_arg = inner_call.args[0], inner_call.args[1]
    if not (isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str)):
        return None
    base = _resolve_expr(module_arg, alias_map)
    if base is None:
        return None
    return f"{base}.{attr_arg.value}"


def _collect_scope_bindings(stmts: list[ast.stmt]) -> dict[str, str]:
    """Collect import- and simple-rebind bindings LEXICALLY visible at this
    exact scope level (module body, or one function's body) — this is the
    scope-aware replacement for the old flat `_build_alias_map(tree)`.

    FIX-A (regression the alias-map introduced, JD Phase 3a 2026-07-15): the
    old resolver walked the WHOLE module via `ast.walk`, so a FUNCTION-LOCAL
    `import X as time` anywhere in the file overwrote the alias used to
    resolve a genuine MODULE-LEVEL `time.time()` elsewhere in the same file.
    Here, statements are collected ONLY from `stmts` (this scope's direct
    body), recursing into simple control-flow compounds (If/Try/With/For/
    While) so a conditionally-guarded import/rebind is still seen, but NEVER
    descending into a nested FunctionDef/AsyncFunctionDef/ClassDef body —
    those introduce their OWN scope and are collected separately by the
    caller (`_walk_and_check`) when it descends into them, then LAYERED on
    top of (not merged into) the enclosing scope's map. A local shadow
    inside one function can therefore never leak sideways to a sibling
    scope or back up to its module-level caller.

    Also collects FIX-B4 (`Name = <dotted target>` rebind) bindings: a
    second pass resolves each candidate `ast.Assign`'s RHS using the import
    bindings already collected in THIS SAME scope, so `clock =
    time.perf_counter` makes `clock` resolve to `time.perf_counter` for any
    later bare `clock()` call in the same (or a nested) scope. This is
    intentionally single-hop only (`a = time.perf_counter; b = a; b()` is
    NOT chased) — good enough for the direct-rebind idiom, not a general
    alias-flow analysis.
    """
    bindings: dict[str, str] = {}
    assign_candidates: list[tuple[str, ast.expr]] = []

    def walk(block: list[ast.stmt]) -> None:
        for stmt in block:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    local = alias.asname or alias.name.split(".")[0]
                    bindings[local] = alias.name
            elif isinstance(stmt, ast.ImportFrom):
                module = stmt.module or ""
                for alias in stmt.names:
                    local = alias.asname or alias.name
                    bindings[local] = f"{module}.{alias.name}" if module else alias.name
            elif isinstance(stmt, ast.Assign):
                if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                    assign_candidates.append((stmt.targets[0].id, stmt.value))
            elif isinstance(stmt, ast.If):
                walk(stmt.body)
                walk(stmt.orelse)
            elif isinstance(stmt, ast.Try):
                walk(stmt.body)
                for handler in stmt.handlers:
                    walk(handler.body)
                walk(stmt.orelse)
                walk(stmt.finalbody)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                walk(stmt.body)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                walk(stmt.body)
                walk(stmt.orelse)
            elif isinstance(stmt, ast.While):
                walk(stmt.body)
                walk(stmt.orelse)
            # FunctionDef / AsyncFunctionDef / ClassDef: separate scope — the
            # caller (_walk_and_check) handles descending into these with its
            # own layered map. Never recurse into them here.

    walk(stmts)

    for name, value_expr in assign_candidates:
        resolved = _resolve_expr(value_expr, bindings)
        if resolved is not None:
            bindings[name] = resolved

    return bindings


def _real_comment_text_by_line(source: str) -> dict[int, str]:
    """Map 1-based line number -> concatenated REAL comment text on that
    line, using ``tokenize`` so a ``#``/marker substring living inside a
    string literal is never mistaken for an actual trailing comment (a bare
    ``_INLINE_MARKER in line_text`` substring check cannot tell the two
    apart). Falls back to an empty map on a tokenize error — callers then
    simply find no marker, which is the conservative (flag-it) direction.
    """
    comments: dict[int, str] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT:
                line_no = tok.start[0]
                comments[line_no] = comments.get(line_no, "") + tok.string
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return {}
    return comments


def _line_has_marker(comment_lines: dict[int, str], lineno: int | None) -> bool:
    if not lineno:
        return False
    return _INLINE_MARKER in comment_lines.get(lineno, "")


class ASTBannedCallsScanner:
    """Find forbidden wall-clock calls in configured backtest decision paths."""

    # ALL wall-clock APIs UNCONDITIONALLY banned in decision paths: time
    # module (incl. perf_counter/monotonic_ns/time_ns/process_time variants),
    # datetime.now/utcnow/today (both the bare form and the canonical
    # `datetime.datetime.*`/`datetime.date.*` form produced by the alias
    # resolver), pandas Timestamp.now/utcnow, and (JD Phase 3a, FIX-B3) the
    # no-arg current-time reads gmtime/localtime/ctime/asctime/strftime.
    # NOTE: the last 5 are ARG-COUNT GATED at the call site (see
    # _ARG_GATED_ZERO_ARG / _ARG_GATED_STRFTIME below + `_check_call`) —
    # `time.ctime(epoch_seconds)` / `time.strftime(fmt, struct)` are
    # legitimate offline formatting of an EXPLICITLY GIVEN time value, not a
    # wall-clock read, and must NOT be flagged.
    banned = {
        "time.time",
        "time.monotonic",
        "time.perf_counter",
        "time.perf_counter_ns",
        "time.monotonic_ns",
        "time.time_ns",
        "time.process_time",
        "time.process_time_ns",
        # JD PROMPT B F5: thread-CPU and POSIX-clock reads are wall-clock-class
        # nondeterminism just like process_time/monotonic — no legitimate
        # offline use, so they are UNCONDITIONALLY banned.
        "time.thread_time",
        "time.thread_time_ns",
        "time.clock_gettime",
        "time.clock_gettime_ns",
        "time.gmtime",
        "time.localtime",
        "time.ctime",
        "time.asctime",
        "time.strftime",
        "datetime.now",
        "datetime.utcnow",
        "datetime.today",
        "datetime.datetime.now",
        "datetime.datetime.utcnow",
        "datetime.datetime.today",
        "datetime.date.today",
        "date.today",
        "pandas.Timestamp.now",
        "pandas.Timestamp.utcnow",
        # JD PROMPT B F5: the `.today()` classmethod reads the wall clock just
        # like `.now()`/`.utcnow()` (the magic-string `Timestamp('today')`
        # idiom is already caught separately by _MAGIC_STRING_CONSTRUCTORS).
        "pandas.Timestamp.today",
        "Timestamp.now",
        "Timestamp.utcnow",
        "Timestamp.today",
        "_time.time",
        "_time.monotonic",
    }

    def __init__(self, paths: tuple[Path, ...], allowlist: dict[str, str]) -> None:
        self.paths = paths
        # Kept for constructor-signature compatibility with existing callers/
        # tests. No longer consulted for whole-file skipping — see the
        # ALLOWLIST module comment above.
        self.allowlist = allowlist

    def iter_files(self) -> list[Path]:
        files: list[Path] = []
        for base in self.paths:
            files.extend(base.rglob("*.py"))
        return files

    def scan(self) -> list[str]:
        return scan_source_for_violations(
            [(f, f.relative_to(PROJECT_ROOT).as_posix()) for f in self.iter_files()],
            self.banned,
        )


# FIX-B3 (JD Phase 3a, 2026-07-15): these banned-set members read the CURRENT
# wall-clock ONLY when called with no explicit time value — flag them only
# when the call carries no time-tuple/epoch-seconds argument.
_ARG_GATED_ZERO_ARG = {"time.gmtime", "time.localtime", "time.ctime", "time.asctime"}
_ARG_GATED_STRFTIME = {"time.strftime"}

# FIX-B1 (JD Phase 3a, 2026-07-15): these constructors are legitimate for any
# REAL timestamp value (`pd.Timestamp(sim_time_ms, unit="ms")` is used all
# over the fidelity-critical code) — only the magic-string "now"/"today" idiom
# reads the wall clock, so these are NOT in the unconditional `banned` set.
# Detected instead by inspecting the first positional argument at the call
# site (see `_check_call`).
_MAGIC_STRING_CONSTRUCTORS = {"pandas.Timestamp", "numpy.datetime64"}
_MAGIC_STRING_VALUES = {"now", "today"}


def _record(
    out: list[tuple[str, int | None, int | None]], node: ast.Call, display: str
) -> None:
    lineno = getattr(node, "lineno", None)
    end_lineno = getattr(node, "end_lineno", lineno)
    out.append((display, lineno, end_lineno))


def _check_call(
    node: ast.Call,
    alias_map: dict[str, str],
    banned: set[str],
    out: list[tuple[str, int | None, int | None]],
) -> None:
    """Resolve one Call node and record a violation if it's a wall-clock
    leak, in ANY of the forms this scanner detects: direct/aliased/nested
    attribute access, bare aliased import, assignment rebind (all via
    `alias_map`), `getattr()` dynamic dispatch (FIX-B2), a magic-string
    Timestamp/datetime64 constructor (FIX-B1), or an arg-count-gated no-arg
    current-time read (FIX-B3).
    """
    resolved = _resolve_call(node, alias_map)

    dispatch_resolved: str | None = None
    if resolved is None and isinstance(node.func, ast.Call):
        dispatch_resolved = _resolve_getattr_dispatch(node.func, alias_map)

    effective = resolved if resolved is not None else dispatch_resolved

    if effective in banned:
        if effective in _ARG_GATED_ZERO_ARG and len(node.args) != 0:
            return
        if effective in _ARG_GATED_STRFTIME and len(node.args) > 1:
            return
        _record(out, node, f"{effective}()")
        return

    if resolved in _MAGIC_STRING_CONSTRUCTORS and node.args:
        first = node.args[0]
        if (
            isinstance(first, ast.Constant)
            and isinstance(first.value, str)
            and first.value.strip().lower() in _MAGIC_STRING_VALUES
        ):
            _record(out, node, f"{resolved}({first.value!r})")


def _walk_and_check(
    node: ast.AST,
    alias_map: dict[str, str],
    banned: set[str],
    out: list[tuple[str, int | None, int | None]],
) -> None:
    """Scope-aware AST walk (FIX-A). Unlike the old flat `ast.walk`, a
    FunctionDef/AsyncFunctionDef LAYERS its own local import/rebind bindings
    on top of (never replacing) the map it inherited from its enclosing
    scope, and that layered map is used ONLY for nodes inside that
    function's body — sibling scopes and the enclosing scope keep resolving
    against their own (unshadowed) map.
    """
    if isinstance(node, ast.Call):
        _check_call(node, alias_map, banned, out)

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        # Decorators and default-value expressions are evaluated in the
        # ENCLOSING scope, not the function's own local scope.
        for deco in node.decorator_list:
            _walk_and_check(deco, alias_map, banned, out)
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                _walk_and_check(default, alias_map, banned, out)
        inner_map = {**alias_map, **_collect_scope_bindings(node.body)}
        for stmt in node.body:
            _walk_and_check(stmt, inner_map, banned, out)
        return

    # NOTE (JD PROMPT B F5, RONDA 2): a ClassDef is deliberately NOT special-
    # cased. Class-body name bindings are NOT lexically visible inside methods
    # defined in that class (CPython LEGB skips class scope for nested function
    # bodies), so layering class-body bindings into method scopes would VIOLATE
    # the FIX-A isolation invariant above and could mis-resolve a genuine
    # module-level `time.time()` in a method to a class-body shadow — a
    # false-negative the scanner exists to prevent. The generic child-walk
    # below resolves class-body statements against the enclosing map, and each
    # method's own FunctionDef branch layers only ITS locals on the module map.
    #
    # ACCEPTED RESIDUAL (G7, JD PROMPT B R2 follow-up): the flip side of the
    # above is a known, deliberately-accepted gap — a wall-clock call made
    # DIRECTLY in a class BODY (not inside a method) via a class-body-level
    # import alias is NOT detected, even though the module-level equivalent
    # IS:
    #
    #   class X:
    #       import time as t
    #       stamp = t.clock_gettime(1)   # class-body-level alias — evades the scanner
    #
    # This residual is accepted, not merely overlooked, because:
    #   (a) restoring the ClassDef branch (layering class-body bindings into
    #       descendant scopes) caused a STRICTLY WORSE false-negative: a
    #       class-body `Name = <dotted>` rebind shadowing a real module name
    #       would hide a genuine `time.time()` call inside a METHOD — the
    #       dangerous, common shape this scanner exists to catch;
    #   (b) class-scope names are not visible inside methods in CPython (LEGB
    #       skips class scope for nested function bodies), so the shape that
    #       would make this residual dangerous — a class-body alias "leaking"
    #       into a method's wall-clock call — is not valid Python in the
    #       first place; the residual is confined to code that runs once, at
    #       class-definition time, directly in the class body; and
    #   (c) no such idiom (a wall-clock call at class-body statement level)
    #       exists anywhere in the scanned tree today.
    for child in ast.iter_child_nodes(node):
        _walk_and_check(child, alias_map, banned, out)


def scan_source_for_violations(
    files: list[tuple[Path, str]],
    banned: set[str],
) -> list[str]:
    """Scan (path, display-name) pairs, honoring per-line inline markers."""
    violations: list[str] = []
    for file, rel in files:
        source = file.read_text(encoding="utf-8")
        violations.extend(scan_text_for_violations(source, rel, banned))
    return violations


def scan_text_for_violations(source: str, rel: str, banned: set[str]) -> list[str]:
    """Scan raw Python source text (used directly by fixture-based tests, so
    they exercise the real scanner logic without touching the filesystem).

    Marker-exemption rules (JD fix round 1, FIX-4):
      1. ``# wall-clock-ok`` only exempts as a REAL comment (via tokenize),
         never as a bare substring of the physical line — a string literal
         that happens to contain the marker text does not count.
      2. A marked line exempts its banned call ONLY when that call is the
         SOLE banned call attributed to the line. If 2+ banned calls share
         one marked line, none are exempted — all are flagged, forcing
         separate lines / individual justification per call.
    """
    tree = ast.parse(source, filename=rel)
    module_map = _collect_scope_bindings(tree.body)
    comment_lines = _real_comment_text_by_line(source)

    banned_calls: list[tuple[str, int | None, int | None]] = []
    _walk_and_check(tree, module_map, banned, banned_calls)

    # For each banned call, the line (start or end — wrapped multi-line calls
    # are covered) that carries its marker comment, if any.
    marked_line_by_call: list[int | None] = []
    for _display, lineno, end_lineno in banned_calls:
        if _line_has_marker(comment_lines, lineno):
            marked_line_by_call.append(lineno)
        elif _line_has_marker(comment_lines, end_lineno):
            marked_line_by_call.append(end_lineno)
        else:
            marked_line_by_call.append(None)

    marked_line_counts: dict[int, int] = {}
    for line in marked_line_by_call:
        if line is not None:
            marked_line_counts[line] = marked_line_counts.get(line, 0) + 1

    violations: list[str] = []
    for (display, lineno, _end_lineno), marked_line in zip(banned_calls, marked_line_by_call):
        if marked_line is not None and marked_line_counts[marked_line] == 1:
            continue
        violations.append(f"{rel}:{lineno or '?'} -> {display}")
    return violations


def test_no_wall_clock_calls_in_backtest_decision_paths_with_allowlist():
    violations = ASTBannedCallsScanner(BACKTEST_PATHS, ALLOWLIST).scan()

    assert not violations, (
        "Wall-clock calls found in non-allowlisted backtest paths:\n"
        + "\n".join(sorted(violations))
    )


def test_ast_scan_covers_signal_paths():
    """Unified scanner must include signal decision paths, not only indicators."""
    scanned = {
        file.relative_to(PROJECT_ROOT).as_posix()
        for file in ASTBannedCallsScanner(BACKTEST_PATHS, ALLOWLIST).iter_files()
    }

    expected = {
        "backend_nautilus/signals/yaml_signal_strategy.py",
        "backend_nautilus/signals/market_mode.py",
        "backend_nautilus/signals/context_evaluator.py",
        "backend_nautilus/signals/trigger_evaluator.py",
    }
    assert expected.issubset(scanned)
    # Tier 2a removed market_mode.py's wall-clock fallback (now fail-loud via
    # MissingSimTimeError), so it must NOT be in the allowlist anymore.
    assert "backend_nautilus/signals/market_mode.py" not in ALLOWLIST


def test_ast_scan_covers_registry_utils_and_generator():
    """FIX-C: registry/, utils/, generator/ must be part of the scanned tree."""
    scanned = {
        file.relative_to(PROJECT_ROOT).as_posix()
        for file in ASTBannedCallsScanner(BACKTEST_PATHS, ALLOWLIST).iter_files()
    }
    assert "backend_nautilus/registry/adapter.py" in scanned
    assert "backend_nautilus/registry/bridge.py" in scanned
    assert "backend_nautilus/utils/logger.py" in scanned
    assert "backend_nautilus/generator/nautilus_batch_worker.py" in scanned
    # JD PROMPT B F5: the backend_nautilus/data/ loaders are on the replay
    # data-in path and must be scanned as a whole directory (previously only
    # depth_data.py was pulled in explicitly, leaving catalog_helpers.py /
    # klines*.py / oi_lookup.py unscanned).
    assert "backend_nautilus/data/catalog_helpers.py" in scanned
    assert "backend_nautilus/data/oi_lookup.py" in scanned
    assert "backend_nautilus/data/klines.py" in scanned


# Depth screening slice (PR3 Task 6.3) — depth_actor.py is already covered by
# the indicators/ rglob in BACKTEST_PATHS above, but depth_data.py lives under
# backend_nautilus/data/, outside BACKTEST_PATHS' directory list. Scan both
# explicitly as individual files so the depth data-in layer is not silently
# excluded from the fidelity-critical no-wall-clock guard (design D5).
DEPTH_FILES: tuple[Path, ...] = (
    PROJECT_ROOT / "backend_nautilus" / "indicators" / "depth" / "depth_actor.py",
    PROJECT_ROOT / "backend_nautilus" / "data" / "depth_data.py",
)


def test_no_wall_clock_calls_in_depth_actor_and_depth_data():
    for file in DEPTH_FILES:
        assert file.exists(), f"expected depth file not found: {file}"

    violations = scan_source_for_violations(
        [(f, f.relative_to(PROJECT_ROOT).as_posix()) for f in DEPTH_FILES],
        ASTBannedCallsScanner.banned,
    )

    assert not violations, (
        "Wall-clock calls found in depth screening files:\n" + "\n".join(sorted(violations))
    )


# ─── Mutation-test regression: gate must catch ALL wall-clock call shapes ────
# 2026-07-14 empirical mutation test injected 8 wall-clock leak forms into a
# decision-path file; the OLD gate (banned set of 5 names + a 2-line
# `_call_name` that only recognized `Name.attr(...)`) caught only 3. These 5
# passed green undetected: time.perf_counter(), datetime.utcnow(),
# datetime.datetime.now() (nested attribute), a bare aliased monotonic()
# import, and pd.Timestamp.now(). The fixture below embeds all 8 forms and
# asserts the scanner now flags every one of them. If _resolve_call/
# _dotted_chain/_collect_scope_bindings are reverted to the old flat
# `Name.attr(...)`-only `_call_name`, this test fails (perf_counter/utcnow are
# still flat-attribute so they'd still pass — but datetime.datetime.now(),
# the bare aliased monotonic(), and pd.Timestamp.now() would silently drop
# out, proving the fixture genuinely exercises the new nested/alias logic).
_MUTATION_FIXTURE_SOURCE = '''
import time
import datetime
import pandas as pd
from time import monotonic as m


def decide(sim_time_ms):
    a = time.time()                    # control — flat attribute (old gate caught this)
    b = time.monotonic()               # control — flat attribute (old gate caught this)
    c = datetime.now()                 # control — flat attribute (old gate caught this)
    d = time.perf_counter()            # form 4 — flat attribute, new banned name
    e = datetime.utcnow()              # form 5 — flat attribute, new banned name
    f = datetime.datetime.now()        # form 6 — nested attribute chain
    g = m()                            # form 7 — bare aliased import
    h = pd.Timestamp.now()             # form 8 — nested attribute via pandas alias
    return a, b, c, d, e, f, g, h
'''


def test_scanner_catches_all_eight_wall_clock_leak_forms():
    violations = scan_text_for_violations(
        _MUTATION_FIXTURE_SOURCE, "fixture/mutation_test.py", ASTBannedCallsScanner.banned
    )
    flagged_calls = {v.split(" -> ")[1] for v in violations}

    expected_calls = {
        "time.time()",
        "time.monotonic()",
        "datetime.now()",
        "time.perf_counter()",
        "datetime.utcnow()",
        "datetime.datetime.now()",
        "time.monotonic()",  # bare aliased `m()` resolves to this canonical target too
        "pandas.Timestamp.now()",
    }
    assert flagged_calls == expected_calls, (
        f"Expected all 8 wall-clock leak forms to be flagged, got: {flagged_calls}\n"
        f"Missing: {expected_calls - flagged_calls}"
    )
    # 8 call sites in the fixture (bare `m()` alias is a distinct call site
    # from `time.monotonic()` even though both resolve to the same target).
    assert len(violations) == 8, violations


_INLINE_MARKER_FIXTURE_SOURCE = '''
import time


def decide_a(sim_time_ms):
    marked = time.time()  # wall-clock-ok: this is a test fixture, not a real leak
    return marked


def decide_b(sim_time_ms):
    unmarked = time.time()
    return unmarked
'''


def test_inline_marker_exempts_only_its_own_call_site():
    violations = scan_text_for_violations(
        _INLINE_MARKER_FIXTURE_SOURCE, "fixture/inline_marker.py", ASTBannedCallsScanner.banned
    )

    assert len(violations) == 1, violations
    assert "decide_b" not in violations[0]  # sanity: message doesn't name the function
    assert violations[0].endswith("time.time()")
    # The marked call (line 6, inside decide_a) must be exempted; the
    # unmarked one (line 11, inside decide_b) must not.
    assert ":6 ->" not in violations[0]
    assert ":11 ->" in violations[0]


_TWO_CALLS_ONE_MARKED_LINE_FIXTURE_SOURCE = '''
import time


def decide(sim_time_ms):
    a, b = time.time(), time.monotonic()  # wall-clock-ok: shared justification
    return a, b
'''


def test_marker_does_not_exempt_when_two_banned_calls_share_one_marked_line():
    # FIX-4 (JD fix round 1): a single marker on a line hosting 2+ banned
    # calls must NOT exempt any of them — each banned call needs its own
    # line / individual justification, not a shared blanket marker.
    violations = scan_text_for_violations(
        _TWO_CALLS_ONE_MARKED_LINE_FIXTURE_SOURCE,
        "fixture/two_calls_one_line.py",
        ASTBannedCallsScanner.banned,
    )

    assert len(violations) == 2, violations
    flagged_calls = {v.split(" -> ")[1] for v in violations}
    assert flagged_calls == {"time.time()", "time.monotonic()"}


_STRING_LITERAL_MARKER_FIXTURE_SOURCE = '''
import time


def decide(sim_time_ms):
    leaked = time.time(); reason = "wall-clock-ok"
    return leaked, reason
'''


def test_marker_inside_string_literal_is_not_a_real_comment_and_does_not_exempt():
    # FIX-4 (JD fix round 1): the marker text living inside a string literal
    # (not after a real "#" comment) must NOT exempt the banned call on that
    # line — only an actual trailing comment counts.
    violations = scan_text_for_violations(
        _STRING_LITERAL_MARKER_FIXTURE_SOURCE,
        "fixture/string_literal_marker.py",
        ASTBannedCallsScanner.banned,
    )

    assert len(violations) == 1, violations
    assert violations[0].endswith("time.time()")


# ─── JD Phase 3a (2026-07-15) — FIX-A regression test ────────────────────────
# The alias-map introduced by the 2026-07-14 fix walked the WHOLE module flat
# via ast.walk, so a FUNCTION-LOCAL `import X as time` anywhere in a file
# overwrote the alias used to resolve a genuine MODULE-LEVEL `time.time()`
# elsewhere in the SAME file. Reproduced below: a nested, textually-unrelated
# `def f(): import my_mod as time` must NOT affect the module-level
# `time.time()` call — it must still resolve via the module-level import and
# be flagged. If `_collect_scope_bindings`/`_walk_and_check` are reverted to
# a flat whole-module `ast.walk` alias map, this test fails (the nested
# import overwrites 'time' -> 'my_mod' globally and the module-level call
# silently resolves to `my_mod.time`, escaping detection).
_SCOPE_SHADOW_FIXTURE_SOURCE = '''
import time


def f():
    import my_mod as time
    return time.something()


def decide(sim_time_ms):
    return time.time()
'''


def test_module_level_call_not_shadowed_by_nested_function_local_import():
    violations = scan_text_for_violations(
        _SCOPE_SHADOW_FIXTURE_SOURCE,
        "fixture/scope_shadow.py",
        ASTBannedCallsScanner.banned,
    )
    flagged_calls = {v.split(" -> ")[1] for v in violations}

    assert flagged_calls == {"time.time()"}, (
        "module-level time.time() must be flagged even though a nested "
        "function-local `import my_mod as time` shadows the name INSIDE f() "
        "— the module-level call must resolve via the module-level scope's "
        f"own alias map, not the last-seen alias anywhere in the file. Got: {violations}"
    )
    # the shadowed `time.something()` inside f() must NOT be flagged — 'time'
    # inside f() resolves to my_mod, an unrelated (non-banned) module.
    assert len(violations) == 1, violations


# ─── JD Phase 3a (2026-07-15) — FIX-B1: magic-string Timestamp/datetime64 ────
_MAGIC_STRING_FIXTURE_SOURCE = '''
import pandas as pd
import numpy as np


def decide(sim_time_ms):
    a = pd.Timestamp("now")
    b = pd.Timestamp("today")
    c = np.datetime64("now")
    d = pd.Timestamp(sim_time_ms, unit="ms")  # legitimate — real value, NOT a wall-clock read
    return a, b, c, d
'''


def test_scanner_detects_pandas_timestamp_and_datetime64_magic_strings():
    violations = scan_text_for_violations(
        _MAGIC_STRING_FIXTURE_SOURCE,
        "fixture/magic_string_timestamp.py",
        ASTBannedCallsScanner.banned,
    )
    flagged = {v.split(" -> ")[1] for v in violations}

    assert flagged == {
        "pandas.Timestamp('now')",
        "pandas.Timestamp('today')",
        "numpy.datetime64('now')",
    }
    # pd.Timestamp(sim_time_ms, unit="ms") must NOT be flagged — proves the
    # detector inspects the argument, not just the call target.
    assert len(violations) == 3, violations


# ─── JD Phase 3a (2026-07-15) — FIX-B2: getattr() dynamic dispatch ───────────
_GETATTR_DISPATCH_FIXTURE_SOURCE = '''
import time
import datetime


def decide(sim_time_ms):
    a = getattr(time, "time")()
    b = getattr(datetime, "now")()
    return a, b
'''


def test_scanner_detects_getattr_dynamic_dispatch_wall_clock():
    violations = scan_text_for_violations(
        _GETATTR_DISPATCH_FIXTURE_SOURCE,
        "fixture/getattr_dispatch.py",
        ASTBannedCallsScanner.banned,
    )
    flagged = {v.split(" -> ")[1] for v in violations}

    assert flagged == {"time.time()", "datetime.now()"}
    assert len(violations) == 2, violations


# ─── JD Phase 3a (2026-07-15) — FIX-B3: no-arg current-time reads ────────────
_NOARG_TIME_READ_FIXTURE_SOURCE = '''
import time


def decide(sim_time_ms):
    a = time.gmtime()
    b = time.localtime()
    c = time.ctime()
    d = time.asctime()
    e = time.strftime("%Y-%m-%d")
    f = time.strftime("%Y-%m-%d", time.gmtime(sim_time_ms))  # legitimate — struct given
    g = time.ctime(sim_time_ms)  # legitimate — explicit epoch seconds given
    return a, b, c, d, e, f, g
'''


def test_scanner_detects_noarg_current_time_reads_but_not_explicit_struct_forms():
    violations = scan_text_for_violations(
        _NOARG_TIME_READ_FIXTURE_SOURCE,
        "fixture/noarg_time_reads.py",
        ASTBannedCallsScanner.banned,
    )
    flagged = {v.split(" -> ")[1] for v in violations}

    assert flagged == {
        "time.gmtime()",
        "time.localtime()",
        "time.ctime()",
        "time.asctime()",
        "time.strftime()",
    }
    # time.gmtime(sim_time_ms) (nested, 1 arg) and time.strftime(fmt, struct)
    # (2 args) and time.ctime(sim_time_ms) (1 arg) must NOT be flagged.
    assert len(violations) == 5, violations


# ─── JD Phase 3a (2026-07-15) — FIX-B4: assignment-rebind alias ─────────────
_REBIND_FIXTURE_SOURCE = '''
import time

clock = time.perf_counter


def decide(sim_time_ms):
    return clock()
'''


def test_scanner_detects_assignment_rebind_alias_to_banned_target():
    violations = scan_text_for_violations(
        _REBIND_FIXTURE_SOURCE,
        "fixture/rebind_alias.py",
        ASTBannedCallsScanner.banned,
    )
    flagged = {v.split(" -> ")[1] for v in violations}

    assert flagged == {"time.perf_counter()"}
    assert len(violations) == 1, violations


class TimeLeakError(AssertionError):
    """Raised when a replay decision path touches wall-clock time."""


def _raise_time_leak(*_args, **_kwargs):
    raise TimeLeakError("wall-clock access in bounded Nautilus replay")


class _NoNowDateTime(_dt.datetime):
    @classmethod
    def now(cls, *_args, **_kwargs):
        raise TimeLeakError("datetime.now() access in bounded Nautilus replay")

    @classmethod
    def utcnow(cls, *_args, **_kwargs):
        raise TimeLeakError("datetime.utcnow() access in bounded Nautilus replay")

    @classmethod
    def today(cls, *_args, **_kwargs):
        raise TimeLeakError("datetime.today() access in bounded Nautilus replay")


def _patch_loaded_datetime_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch backend modules that imported `datetime` as the datetime class.

    Static AST scanning remains the authoritative cross-tree detector. This
    runtime patch catches loaded modules that would still route through a
    module-level `datetime.now()`/`utcnow()`/`today()` during the bounded
    replay.
    """
    for module_name, module in list(sys.modules.items()):
        if not module_name.startswith("backend_nautilus."):
            continue
        if getattr(module, "datetime", None) is _dt.datetime:
            monkeypatch.setattr(module, "datetime", _NoNowDateTime, raising=False)


@pytest.mark.slow
@pytest.mark.skipif(not _DATA_AVAILABLE, reason="aggTrades fixture data absent — skip runtime wall-clock check")
def test_wall_clock_monkeypatch_bounded_replay(monkeypatch):
    """Bounded replay must use sim-time even when wall-clock APIs raise."""
    registry, actors_with_bar, actors_tick = build_registry_and_actors(
        data_dir=DATA_DIR,
        replay_start_ms=REPLAY_START_MS,
        instrument_id=INSTRUMENT_ID,
        trader_id="NO-WALL-CLOCK-RUNTIME",
        verbose=False,
    )
    config = BacktestConfig(
        strategy_file=str(STRATEGIES_DIR),
        strategy_name="05152026_diagnostic_vwap_tap_fidelity",
        execution_mode="compat_fixed_slippage",
    )
    build_strategy(
        registry=registry,
        instrument_id=INSTRUMENT_ID,
        strategies_dir=str(STRATEGIES_DIR),
        backtest_config=config,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
    )
    df = pd.read_parquet(AGG_TRADES).head(50_000)

    monkeypatch.setattr(time, "time", _raise_time_leak)
    monkeypatch.setattr(time, "monotonic", _raise_time_leak)
    # JD Phase 3a (FIX-D): extend the runtime guard to the newly-covered
    # wall-clock APIs (best-effort — static AST scanning above remains the
    # authoritative detector; these just add defense-in-depth for whatever
    # module is actually loaded during this real replay). NOTE: `time.time_ns`
    # is deliberately NOT patched here — Python's own stdlib `logging` module
    # calls `time.time_ns()` internally on every `LogRecord` construction
    # (logging/__init__.py), completely unrelated to the decision path this
    # guard targets, and `strategy.on_stop()` logs during this same replay.
    # Patching it turns an unrelated stdlib call into a hard failure, which is
    # not a genuine wall-clock leak in OUR code — infeasible here, consistent
    # with "best-effort ... where feasible".
    monkeypatch.setattr(time, "perf_counter", _raise_time_leak)
    monkeypatch.setattr(time, "monotonic_ns", _raise_time_leak)
    monkeypatch.setattr(time, "gmtime", _raise_time_leak)
    monkeypatch.setattr(time, "localtime", _raise_time_leak)
    _patch_loaded_datetime_now(monkeypatch)

    result = run_replay_loop(
        df_trades=df,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
        instrument_id=INSTRUMENT_ID,
        strategy=actors_tick[-1],
        verbose=False,
    )

    assert result.final_capital is not None
