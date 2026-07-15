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


def _build_alias_map(tree: ast.Module) -> dict[str, str]:
    """Map every local name bound by `import`/`from ... import` (incl. `as`
    aliases) to its canonical dotted path, e.g.:
      import time as _time            -> {"_time": "time"}
      from time import monotonic as m -> {"m": "time.monotonic"}
      from datetime import datetime   -> {"datetime": "datetime.datetime"}
      import pandas as pd             -> {"pd": "pandas"}
    This lets the resolver below canonicalize ANY import style (bare, dotted,
    aliased) to the same dotted target before checking the banned set.
    """
    alias_map: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                alias_map[local] = alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                local = alias.asname or alias.name
                alias_map[local] = f"{module}.{alias.name}" if module else alias.name
    return alias_map


def _dotted_chain(func: ast.expr) -> list[str] | None:
    """Walk a (possibly nested) attribute chain down to its base Name.

    `datetime.datetime.now` -> ["datetime", "datetime", "now"]
    `pd.Timestamp.now`      -> ["pd", "Timestamp", "now"]
    `time.time`             -> ["time", "time"]
    Anything not rooted in a plain Name (e.g. a call result, subscript,
    f-string, etc.) returns None — not resolvable, not flagged.
    """
    parts: list[str] = []
    cur = func
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return parts
    return None


def _resolve_call(node: ast.Call, alias_map: dict[str, str]) -> str | None:
    """Resolve a Call node to a canonical dotted target, following import
    aliases so the banned-set comparison is style-independent. Handles:
      (a) flat attribute:      time.perf_counter(), datetime.utcnow()
      (b) nested-attribute:    datetime.datetime.now(), dt.datetime.now(),
                                pd.Timestamp.now()
      (c) bare/aliased import: `from time import monotonic; monotonic()`,
                                `from time import monotonic as m; m()`
    """
    func = node.func
    if isinstance(func, ast.Name):
        # Bare call — only resolvable if bound by a `from X import Y [as Z]`.
        return alias_map.get(func.id)

    chain = _dotted_chain(func)
    if not chain:
        return None
    base, *rest = chain
    canonical_base = alias_map.get(base, base)
    if not rest:
        return canonical_base
    return ".".join([canonical_base, *rest])


def _call_name(node: ast.Call, alias_map: dict[str, str] | None = None) -> str | None:
    """Backward-compatible thin wrapper around _resolve_call.

    `alias_map` defaults to empty so a caller that doesn't build one still
    gets flat-attribute resolution (e.g. `time.time()`), just without
    import-alias canonicalization.
    """
    return _resolve_call(node, alias_map or {})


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

    # ALL wall-clock APIs banned in decision paths: time module (incl.
    # perf_counter/monotonic_ns/time_ns/process_time variants), datetime.now/
    # utcnow/today (both the bare form reachable when a file has no import
    # statement resolving the base name, and the canonical
    # `datetime.datetime.*`/`datetime.date.*` form produced by the alias
    # resolver for real imports), and pandas Timestamp.now/utcnow. The
    # `_time.*` entries are kept for explicitness/back-compat with the
    # pre-refactor allowlist, though the alias resolver now normalizes
    # `import time as _time; _time.monotonic()` straight to `time.monotonic`.
    banned = {
        "time.time",
        "time.monotonic",
        "time.perf_counter",
        "time.perf_counter_ns",
        "time.monotonic_ns",
        "time.time_ns",
        "time.process_time",
        "time.process_time_ns",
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
        "Timestamp.now",
        "Timestamp.utcnow",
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
    alias_map = _build_alias_map(tree)
    comment_lines = _real_comment_text_by_line(source)

    banned_calls: list[tuple[str, int | None, int | None]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        call = _resolve_call(node, alias_map)
        if call not in banned:
            continue
        lineno = getattr(node, "lineno", None)
        end_lineno = getattr(node, "end_lineno", lineno)
        banned_calls.append((call, lineno, end_lineno))

    # For each banned call, the line (start or end — wrapped multi-line calls
    # are covered) that carries its marker comment, if any.
    marked_line_by_call: list[int | None] = []
    for _call, lineno, end_lineno in banned_calls:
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
    for (call, lineno, _end_lineno), marked_line in zip(banned_calls, marked_line_by_call):
        if marked_line is not None and marked_line_counts[marked_line] == 1:
            continue
        violations.append(f"{rel}:{lineno or '?'} -> {call}()")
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
# _dotted_chain/_build_alias_map are reverted to the old flat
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


class TimeLeakError(AssertionError):
    """Raised when a replay decision path touches wall-clock time."""


def _raise_time_leak(*_args, **_kwargs):
    raise TimeLeakError("wall-clock access in bounded Nautilus replay")


class _NoNowDateTime(_dt.datetime):
    @classmethod
    def now(cls, *_args, **_kwargs):
        raise TimeLeakError("datetime.now() access in bounded Nautilus replay")


def _patch_loaded_datetime_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch backend modules that imported `datetime` as the datetime class.

    Static AST scanning remains the authoritative cross-tree detector. This
    runtime patch catches loaded modules that would still route through a
    module-level `datetime.now()` during the bounded replay.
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
