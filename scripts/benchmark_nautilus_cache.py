#!/usr/bin/env python3
"""Reproducible benchmark harness for Nautilus-native cache batch evaluator.

Matrix cells (SCREENING — cache-backed only):
  - 1x1d   : 1 strategy  x 1 day
  - 1xNd   : 1 strategy  x N contiguous days (up to available range)
  - 10xNd  : 10 strategies x N contiguous days
  - MxNd   : all available strategies x N contiguous days

Plus speedup-vs-fresh-replay (1 strategy x 1 day, subprocess call).

IMPORTANT
---------
All cache-backed results are SCREENING only.
Finalists MUST be re-validated with a fresh Nautilus replay (no cache flags).

Usage (requires .venv-nautilus):
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        scripts/benchmark_nautilus_cache.py \\
        [--json-out results/benchmark.json] \\
        [--skip-fresh-replay] \\
        [--max-ticks 10000]
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Path setup — must happen before any backend_nautilus imports
# ---------------------------------------------------------------------------
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"

for _p in [NAUTILUS_ROOT, PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
_CACHE_DIR_DEFAULT = (
    Path(PROJECT_ROOT) / "data" / "nautilus_indicator_cache" / "btcusdt_precise"
)
_STRATEGIES_DIR_DEFAULT = Path(PROJECT_ROOT) / "backend" / "signals" / "strategies"
_VENV_PYTHON = sys.executable  # harness must run from .venv-nautilus

# ---------------------------------------------------------------------------
# Lazy public import (patched in tests via _batch_eval_fn parameter)
# ---------------------------------------------------------------------------
def _default_batch_eval(strategy_names, date_from, date_to, **kwargs):
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        batch_evaluate_from_nautilus_cache,
    )
    return batch_evaluate_from_nautilus_cache(strategy_names, date_from, date_to, **kwargs)


# Re-exported at module level so tests can monkeypatch via bm.batch_evaluate_from_nautilus_cache
try:
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        batch_evaluate_from_nautilus_cache,
    )
except Exception:
    batch_evaluate_from_nautilus_cache = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _discover_cache_dates(cache_dir: Path) -> list[str]:
    """Return sorted list of YYYY-MM-DD dates whose cache is valid for current code.

    Uses CacheStorage.check_integrity() to filter to only dates whose canonical
    hash-keyed artifact (YYYY-MM-DD__SYMBOL__code__plan__mode.pkl.gz) matches
    the current code_hash.  Legacy files (YYYY-MM-DD.pkl.gz) are ignored since
    they cannot be validated without a code_hash match.
    """
    # JD-R3 FIX 2 (cribado-r3-residual-seams): the check_integrity() call is
    # the ONLY thing wrapped in the broad except below (preserves the
    # pre-existing "test stubs or legacy-only cache" fallback for import/
    # integrity-check failures). The per-date B2 dead-day filter loop lives
    # OUTSIDE that broad except — it runs on `valid`, which is already the
    # safe/parsed date list from check_integrity(). A load()/is_dead_day()
    # error on one date is caught locally (narrow) and just drops that date;
    # it must NEVER fall through to the plain filename-glob fallback below,
    # which would silently RE-INCLUDE the dead/stale/corrupt dates this gate
    # exists to exclude.
    valid: list[str] | None = None
    ctx = storage = CacheKey = is_dead_day = None
    try:
        from backend_nautilus.backtest.cache import (
            CacheKey,
            CacheStorage,
            is_dead_day,
            resolve_nautilus_cache_context,
        )
        ctx = resolve_nautilus_cache_context(
            symbol="btcusdt", execution_mode="compat_fixed_slippage"
        )
        storage = CacheStorage(cache_dir)
        valid, _stale, _corrupt = storage.check_integrity(ctx.code_hash)
    except Exception:
        valid = None

    if valid:
        # B2 (cribado-r3-residual-seams): a date can be hash-VALID (its
        # filename's code/plan/engine-order hashes match) yet DEAD (bars
        # closed but every published value is empty/None) — cheap to
        # filter here since it only loads dates ALREADY confirmed valid
        # by check_integrity, not the whole directory. A benchmark that
        # reports throughput/parity numbers over a dead-but-readable day
        # would be reporting on empty data.
        healthy: list[str] = []
        for date in valid:
            try:
                key = CacheKey.from_context(ctx, date=date)
                day = storage.load(key)
            except Exception as exc:
                print(
                    f"[benchmark] WARNING: could not verify cache date "
                    f"{date!r} for dead-day filter, dropping it "
                    f"(un-verifiable, never re-included via fallback): {exc}",
                    file=sys.stderr,
                )
                continue
            if day is None or is_dead_day(day.snapshots):
                continue
            healthy.append(date)
        return sorted(healthy)

    # No hash-keyed files with current code found (valid empty), OR the
    # check_integrity()/import step itself raised (test stubs or
    # legacy-only cache). Fall back to plain filename discovery.
    dates = []
    for f in cache_dir.glob("*.pkl.gz"):
        date_str = f.name.split("__", 1)[0].replace(".pkl.gz", "")
        if len(date_str) == 10 and date_str[4] == "-" and date_str[7] == "-":
            dates.append(date_str)
    return sorted(set(dates))


def _discover_strategies(strategies_dir: Path) -> list[str]:
    """Return sorted list of strategy names available in strategies_dir."""
    return sorted(f.stem for f in strategies_dir.glob("*.yaml"))


def _find_contiguous_range(dates: list[str]) -> tuple[str, str, int]:
    """Return (start, end, length) of the longest contiguous block in dates."""
    if not dates:
        return "", "", 0
    best_start = dates[0]
    best_len = 1
    cur_start = dates[0]
    cur_len = 1
    for i in range(1, len(dates)):
        prev_dt = datetime.strptime(dates[i - 1], "%Y-%m-%d")
        cur_dt = datetime.strptime(dates[i], "%Y-%m-%d")
        if (cur_dt - prev_dt).days == 1:
            cur_len += 1
            if cur_len > best_len:
                best_len = cur_len
                best_start = cur_start
        else:
            cur_start = dates[i]
            cur_len = 1
    best_end_dt = datetime.strptime(best_start, "%Y-%m-%d") + timedelta(days=best_len - 1)
    return best_start, best_end_dt.strftime("%Y-%m-%d"), best_len


def _get_machine_metadata() -> dict:
    """Collect reproducible machine metadata."""
    nautilus_version = "unknown"
    try:
        import nautilus_trader
        nautilus_version = getattr(nautilus_trader, "__version__", "unknown")
    except Exception:
        pass

    code_hash = "unknown"
    actor_plan_hash = "unknown"
    try:
        from backend_nautilus.backtest.cache import resolve_nautilus_cache_context
        ctx = resolve_nautilus_cache_context(
            symbol="btcusdt", execution_mode="compat_fixed_slippage"
        )
        code_hash = ctx.code_hash
        actor_plan_hash = ctx.actor_plan_hash
    except Exception:
        pass

    return {
        "python_version": sys.version,
        "cpu_count": os.cpu_count(),
        "platform": platform.platform(),
        "nautilus_trader_version": nautilus_version,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "code_hash": code_hash,
        "actor_plan_hash": actor_plan_hash,
    }


def _hash_metrics(result: dict) -> str:
    """Stable hash of a batch result dict (strategy -> metrics)."""
    metrics_only = {k: v[1] for k, v in result.items()}
    serialized = json.dumps(metrics_only, sort_keys=True, default=str).encode()
    return hashlib.sha256(serialized).hexdigest()


# ---------------------------------------------------------------------------
# Core matrix runner
# ---------------------------------------------------------------------------

def run_matrix(
    *,
    cache_dir: Path | str | None = None,
    strategies_dir: Path | str | None = None,
    strategies: list[str] | None = None,
    json_out: Path | str | None = None,
    skip_fresh_replay: bool = False,
    max_ticks_fresh_replay: int = 10000,
    verbose: bool = False,
    _batch_eval_fn=None,  # for unit tests; None = use module-level import
) -> dict:
    """Run the benchmark matrix and return the full report dict.

    Parameters
    ----------
    cache_dir:
        Directory containing YYYY-MM-DD.pkl.gz cache files.
    strategies_dir:
        Directory containing *.yaml strategy files.
    strategies:
        Explicit strategy list; auto-discovered from strategies_dir if None.
    json_out:
        Optional path to write the JSON report.
    skip_fresh_replay:
        When True, skip the subprocess-based fresh-replay speedup cell.
    max_ticks_fresh_replay:
        Tick budget passed to run_backtest_nautilus.py for the fresh replay cell.
    _batch_eval_fn:
        Injection point for tests.  Replaces batch_evaluate_from_nautilus_cache.
    """
    _eval = _batch_eval_fn or batch_evaluate_from_nautilus_cache
    if _eval is None:
        raise RuntimeError(
            "batch_evaluate_from_nautilus_cache not importable; "
            "run with .venv-nautilus python."
        )

    cache_path = Path(cache_dir) if cache_dir else _CACHE_DIR_DEFAULT
    strats_path = Path(strategies_dir) if strategies_dir else _STRATEGIES_DIR_DEFAULT

    # -- Discover available data -----------------------------------------------
    all_dates = _discover_cache_dates(cache_path)
    if not all_dates:
        report: dict = {
            "error": f"No .pkl.gz files found in {cache_path}",
            "cells": [],
            "machine_metadata": _get_machine_metadata(),
            "cache_info": {
                "cache_dir": str(cache_path),
                "n_cache_days": 0,
            },
            "determinism": None,
            "speedup": None,
        }
        _maybe_write_json(report, json_out)
        return report

    all_strategies = strategies if strategies is not None else _discover_strategies(strats_path)
    range_start, range_end, range_n = _find_contiguous_range(all_dates)
    day1 = all_dates[0]

    common_kwargs = dict(
        strategies_dir=str(strats_path),
        cache_dir=str(cache_path),
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="compat_fixed_slippage",
        verbose=verbose,
    )

    # -- Build matrix cells ----------------------------------------------------
    cells: list[dict] = []

    def _run_cell(name: str, strats: list[str], d_from: str, d_to: str) -> dict:
        n_strats = len(strats)
        n_days = (
            datetime.strptime(d_to, "%Y-%m-%d")
            - datetime.strptime(d_from, "%Y-%m-%d")
        ).days + 1
        t0 = time.perf_counter()
        error = None
        try:
            _eval(strats, d_from, d_to, **common_kwargs)
        except Exception as exc:
            error = str(exc)
        wall = time.perf_counter() - t0
        wall_rounded = round(wall, 6)
        amortized = wall_rounded / (n_strats * n_days) if n_strats * n_days > 0 else 0.0
        cell: dict = {
            "cell_name": name,
            "n_strategies": n_strats,
            "n_days": n_days,
            "date_from": d_from,
            "date_to": d_to,
            "wall_time_s": wall_rounded,
            "amortized_s_per_strat_day": amortized,
        }
        if error:
            cell["error"] = error
        if verbose:
            tag = "[SKIP]" if error else "[OK]"
            print(
                f"  {tag} {name}: {n_strats}s x {n_days}d "
                f"wall={wall:.4f}s amortized={amortized:.6f}s/s/d"
            )
        return cell

    strat1 = all_strategies[:1]
    strat10 = all_strategies[:10]

    # 1x1d — single strategy, single day anchor
    if strat1 and day1:
        cells.append(_run_cell("1x1d", strat1, day1, day1))

    # 1xNd — single strategy, full contiguous range (target 30d, actual = range_n)
    if strat1 and range_n > 1:
        label = f"1x{range_n}d"
        cells.append(_run_cell(label, strat1, range_start, range_end))

    # 10xNd — ten strategies, full contiguous range
    actual_10 = min(len(all_strategies), 10)
    if len(strat10) >= 1 and range_n >= 1:
        label = f"{actual_10}x{range_n}d"
        cells.append(_run_cell(label, strat10[:actual_10], range_start, range_end))

    # MxNd — all available strategies, full contiguous range (design: 100x)
    if len(all_strategies) > actual_10 and range_n >= 1:
        label = f"{len(all_strategies)}x{range_n}d"
        cells.append(_run_cell(label, all_strategies, range_start, range_end))

    # -- Determinism re-run check -----------------------------------------------
    determinism: dict | None = None
    if strat1 and day1:
        try:
            r1 = _eval(strat1, day1, day1, **common_kwargs)
            r2 = _eval(strat1, day1, day1, **common_kwargs)
            h1 = _hash_metrics(r1)
            h2 = _hash_metrics(r2)
            determinism = {
                "cell": "1x1d",
                "run1_hash": h1[:16],
                "run2_hash": h2[:16],
                "passed": h1 == h2,
            }
        except Exception as exc:
            determinism = {"error": str(exc), "passed": False}

    # -- Speedup vs fresh replay ------------------------------------------------
    speedup: dict | None = None
    if not skip_fresh_replay and strat1 and day1:
        cache_wall = cells[0]["wall_time_s"] if cells else None
        try:
            cmd = [
                _VENV_PYTHON,
                str(Path(PROJECT_ROOT) / "scripts" / "run_backtest_nautilus.py"),
                "--strategy", strat1[0],
                "--from", day1,
                "--to", day1,
                "--max-ticks", str(max_ticks_fresh_replay),
                "--execution-mode", "compat_fixed_slippage",
            ]
            t0 = time.perf_counter()
            proc = subprocess.run(cmd, capture_output=True, timeout=180)
            fresh_wall = time.perf_counter() - t0
            ratio = (fresh_wall / cache_wall) if cache_wall and cache_wall > 0 else None
            speedup = {
                "cell": "1x1d",
                "strategy": strat1[0],
                "date": day1,
                "cache_wall_time_s": round(cache_wall, 6) if cache_wall else None,
                "fresh_replay_wall_time_s": round(fresh_wall, 4),
                "speedup_ratio": round(ratio, 1) if ratio is not None else None,
                "fresh_replay_returncode": proc.returncode,
                "note": (
                    f"Fresh replay bounded by --max-ticks={max_ticks_fresh_replay}; "
                    "includes subprocess startup overhead."
                ),
            }
        except subprocess.TimeoutExpired:
            speedup = {"error": "fresh replay timed out (>180s)", "passed": False}
        except Exception as exc:
            speedup = {"error": str(exc)}

    # -- Assemble report -------------------------------------------------------
    report = {
        "machine_metadata": _get_machine_metadata(),
        "cache_info": {
            "cache_dir": str(cache_path),
            "n_cache_days": len(all_dates),
            "first_date": all_dates[0],
            "last_date": all_dates[-1],
            "contiguous_range_start": range_start,
            "contiguous_range_end": range_end,
            "contiguous_n_days": range_n,
        },
        "strategy_info": {
            "n_strategies_available": len(all_strategies),
            "strategies_used": all_strategies,
        },
        "cells": cells,
        "determinism": determinism,
        "speedup": speedup,
    }

    _maybe_write_json(report, json_out)
    return report


def _maybe_write_json(report: dict, json_out) -> None:
    if json_out:
        out = Path(json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, default=str)


# ---------------------------------------------------------------------------
# Markdown report printer
# ---------------------------------------------------------------------------

def print_markdown_report(report: dict) -> None:
    """Print a human-readable markdown report to stdout."""
    meta = report.get("machine_metadata", {})
    cache = report.get("cache_info", {})
    cells = report.get("cells", [])
    det = report.get("determinism")
    spd = report.get("speedup")

    print("\n## Nautilus-native cache batch evaluator — benchmark")
    print(f"- **Date (UTC)**: {meta.get('timestamp_utc', 'N/A')}")
    py_short = (meta.get("python_version") or "N/A").split()[0]
    print(f"- **Python**: {py_short}")
    print(f"- **nautilus_trader**: {meta.get('nautilus_trader_version', 'N/A')}")
    print(f"- **CPU count**: {meta.get('cpu_count', 'N/A')}")
    print(f"- **code_hash**: `{meta.get('code_hash', 'N/A')}`")
    print(f"- **actor_plan_hash**: `{meta.get('actor_plan_hash', 'N/A')}`")

    print(f"\n### Cache")
    print(f"- **Dir**: `{cache.get('cache_dir', 'N/A')}`")
    print(
        f"- **Available days**: {cache.get('n_cache_days', 0)} "
        f"(contiguous: {cache.get('contiguous_range_start')} to "
        f"{cache.get('contiguous_range_end')}, "
        f"{cache.get('contiguous_n_days')} days)"
    )

    si = report.get("strategy_info", {})
    print(f"\n### Strategies")
    print(f"- **Available**: {si.get('n_strategies_available', 0)}")

    if cells:
        print(f"\n### Benchmark matrix\n")
        print(
            "| Cell | N strategies | N days | Wall time (s) | Amortized (s/strat/day) | Notes |"
        )
        print(
            "|------|-------------|--------|--------------|------------------------|-------|"
        )
        for c in cells:
            note = c.get("error", "OK")[:60] if "error" in c else "OK"
            print(
                f"| {c['cell_name']} | {c['n_strategies']} | {c['n_days']} "
                f"| {c['wall_time_s']:.4f} | {c['amortized_s_per_strat_day']:.6f} "
                f"| {note} |"
            )

    if det:
        status = "PASS" if det.get("passed") else "FAIL"
        print(f"\n### Determinism: **{status}**")
        if not det.get("error"):
            print(f"- Run1 hash: `{det.get('run1_hash')}...`")
            print(f"- Run2 hash: `{det.get('run2_hash')}...`")
        else:
            print(f"- Error: {det.get('error')}")

    if spd:
        if "error" not in spd:
            print(f"\n### Speedup vs fresh replay (cell: {spd.get('cell', 'N/A')})")
            print(f"| | Wall time (s) |")
            print(f"|---|---|")
            c_wall = spd.get("cache_wall_time_s")
            f_wall = spd.get("fresh_replay_wall_time_s")
            ratio = spd.get("speedup_ratio")
            print(f"| Cache batch (SCREENING) | {c_wall:.4f} |" if c_wall else "| Cache | N/A |")
            print(f"| Fresh replay (limited ticks) | {f_wall:.2f} |" if f_wall else "| Fresh | N/A |")
            print(f"| **Speedup ratio** | **{ratio}x** |" if ratio else "| Speedup | N/A |")
            print(f"\n_{spd.get('note', '')}_")
        else:
            print(f"\n### Speedup: SKIPPED — {spd.get('error')}")

    print(
        "\n> **IMPORTANT**: All cache results are `SCREENING` only.  "
        "Finalists MUST be re-validated with a fresh Nautilus replay (no cache flags).\n"
    )


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main() -> None:
    import argparse

    # Venv guard for CLI use
    try:
        import nautilus_trader  # noqa: F401
    except ImportError:
        print(
            "ERROR: nautilus_trader not importable.\n"
            "Run with the .venv-nautilus interpreter:\n"
            f"  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe "
            f"scripts/benchmark_nautilus_cache.py ...",
            file=sys.stderr,
        )
        sys.exit(1)

    p = argparse.ArgumentParser(
        description="Benchmark Nautilus-native cache batch evaluator."
    )
    p.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Write JSON report to this path.",
    )
    p.add_argument(
        "--skip-fresh-replay",
        action="store_true",
        help="Skip the subprocess fresh-replay speedup cell.",
    )
    p.add_argument(
        "--max-ticks",
        type=int,
        default=10000,
        help="Tick budget for the fresh replay cell (default: 10000).",
    )
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args()

    report = run_matrix(
        json_out=args.json_out,
        skip_fresh_replay=args.skip_fresh_replay,
        max_ticks_fresh_replay=args.max_ticks,
        verbose=args.verbose,
    )

    print_markdown_report(report)

    if args.json_out and Path(args.json_out).exists():
        print(f"JSON report written to: {args.json_out}")


if __name__ == "__main__":
    main()
