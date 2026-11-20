"""backtest_audit_baseline.py -- Phase 0 frozen baseline for the backtest audit.

Runs the canonical Replay Nautilus CLI on the committed aggTrades fixture for
each execution variant (native bracket default, ``--legacy-bar-exits``), twice
per variant, and records normalized SHA-256 hashes of ``metrics.json``,
``trades.json`` and ``equity.json``.  Volatile metric keys (wall-clock timing,
output paths) are excluded by an explicit list; any OTHER key that differs
between the two runs of a variant is reported as ``nondeterministic`` and the
variant is marked ``FAIL`` -- never silently dropped.

Read-only with respect to production code and the Cribado cache: it only
invokes ``scripts/run_backtest_nautilus.py`` into temporary directories.

Usage::

    .venv-nautilus/Scripts/python.exe scripts/backtest_audit_baseline.py \
        --output docs/backtest_audit/baseline_hashes.json
    .venv-nautilus/Scripts/python.exe scripts/backtest_audit_baseline.py \
        --compare docs/backtest_audit/baseline_hashes.json

``--compare`` re-runs the variants and exits 1 when any economic hash differs
from the stored baseline (exit 0 = identical).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DATA_DIR = PROJECT_ROOT / "backend_nautilus" / "tests" / "fixtures" / "data"
STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
DAY = "2026-03-10"
MAX_TICKS = 10000

VARIANTS: dict[str, tuple[str, ...]] = {
    "native_bracket_default": (),
    "legacy_bar_exits": ("--legacy-bar-exits",),
}

# Keys whose value legitimately changes between identical runs (wall clock,
# temp paths). Matched against the dotted path of nested metric keys.
# NOTE: trade ``*_duration_seconds`` are sim-time and deterministic, so they
# are deliberately NOT excluded.
VOLATILE_KEY_FRAGMENTS: tuple[str, ...] = (
    "elapsed",
    "wall_clock",
    # Environmental: copied from the last run_fidelity_gates.py report of the
    # checkout (status, command, interpreter), not produced by the replay.
    "gate_metadata",
    "gate_status",
    "generated_at",
    "run_id",
    "output_dir",
    "output_path",
    "timestamp_utc",
    "started_at",
    "finished_at",
)


def _flatten(value, prefix: str = "") -> dict:
    out: dict = {}
    if isinstance(value, dict):
        for key in sorted(value):
            out.update(_flatten(value[key], f"{prefix}{key}."))
    else:
        out[prefix[:-1]] = value
    return out


def _is_volatile(key: str) -> bool:
    lowered = key.lower()
    return any(fragment in lowered for fragment in VOLATILE_KEY_FRAGMENTS)


def _canonical_hash(obj) -> str:
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _run_variant(extra_args: tuple[str, ...]) -> dict:
    with tempfile.TemporaryDirectory() as tmpdir:
        cmd = [
            sys.executable,
            "scripts/run_backtest_nautilus.py",
            "--strategy", STRATEGY,
            "--from", DAY,
            "--to", DAY,
            "--planner-mode", "warn",
            "--max-ticks", str(MAX_TICKS),
            "--execution-mode", "nautilus_trade_fill",
            "--fees-pct", "0.055",
            "--data-dir", str(FIXTURE_DATA_DIR),
            "--output", tmpdir,
            *extra_args,
        ]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(PROJECT_ROOT), env.get("PYTHONPATH", "")])
        result = subprocess.run(
            cmd, cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=600, env=env
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"backtest failed ({result.returncode}): {result.stderr[-2000:]}"
            )
        out = Path(tmpdir)
        metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
        trades = json.loads((out / "trades.json").read_text(encoding="utf-8"))
        equity = json.loads((out / "equity.json").read_text(encoding="utf-8"))
        sidecars = sorted(p.name for p in out.iterdir() if p.is_file())
    flat = _flatten(metrics)
    stable = {k: v for k, v in flat.items() if not _is_volatile(k)}
    return {
        "metrics_stable": stable,
        "volatile_keys": sorted(k for k in flat if _is_volatile(k)),
        "hashes": {
            "metrics_stable": _canonical_hash(stable),
            "trades": _canonical_hash(trades),
            "equity": _canonical_hash(equity),
        },
        "summary": {
            "total_trades": flat.get("total_trades"),
            "total_pnl": flat.get("total_pnl"),
            "final_capital": flat.get("final_capital"),
            "exit_model": flat.get("exit_model"),
            "execution_mode": flat.get("execution_mode"),
        },
        "output_files": sidecars,
    }


def build_baseline() -> dict:
    variants: dict = {}
    for name, extra in VARIANTS.items():
        first = _run_variant(extra)
        second = _run_variant(extra)
        nondeterministic = sorted(
            k
            for k in set(first["metrics_stable"]) | set(second["metrics_stable"])
            if first["metrics_stable"].get(k) != second["metrics_stable"].get(k)
        )
        same = first["hashes"] == second["hashes"]
        variants[name] = {
            "args": list(extra),
            "status": "PASS" if same and not nondeterministic else "FAIL",
            "hashes": first["hashes"],
            "hashes_second_run": second["hashes"],
            "nondeterministic_metric_keys": nondeterministic,
            "excluded_volatile_keys": first["volatile_keys"],
            "summary": first["summary"],
            "output_files": first["output_files"],
        }
    return {
        "schema_version": "1.0",
        "fixture": {
            "strategy": STRATEGY,
            "day": DAY,
            "max_ticks": MAX_TICKS,
            "data_dir": FIXTURE_DATA_DIR.relative_to(PROJECT_ROOT).as_posix(),
        },
        "variants": variants,
    }


def compare(baseline_path: Path) -> int:
    stored = json.loads(baseline_path.read_text(encoding="utf-8"))
    current = build_baseline()
    failures: list[str] = []
    variants = stored.get("variants")
    if not isinstance(variants, dict) or set(variants) != set(VARIANTS):
        failures.append("stored variant set differs from expected")
        variants = variants if isinstance(variants, dict) else {}
    for name in VARIANTS:
        entry = variants.get(name)
        now = current.get("variants", {}).get(name)
        if not isinstance(entry, dict) or not isinstance(now, dict):
            failures.append(f"{name}: variant missing")
            continue
        if entry.get("status") != "PASS":
            failures.append(f"{name}: stored status is not PASS")
        hashes = entry.get("hashes")
        if not isinstance(hashes, dict):
            hashes = {}
        for key in ("metrics_stable", "trades", "equity"):
            if key not in hashes or key not in now.get("hashes", {}) or now["hashes"][key] != hashes[key]:
                failures.append(f"{name}.{key}: missing or changed")
        if now.get("status") != "PASS":
            failures.append(f"{name}: nondeterministic {now.get('nondeterministic_metric_keys')}")
        print(f"{name}: output_files={now.get('output_files')}")
    for line in failures:
        print(f"DIFF {line}")
    print("IDENTICAL" if not failures else f"CHANGED ({len(failures)})")
    return 0 if not failures else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path, help="write baseline hashes JSON here")
    group.add_argument("--compare", type=Path, help="re-run and compare against this baseline")
    args = parser.parse_args(argv)
    if args.compare:
        return compare(args.compare)
    baseline = build_baseline()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(baseline, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    statuses = {k: v["status"] for k, v in baseline["variants"].items()}
    print(json.dumps(statuses))
    return 0 if all(s == "PASS" for s in statuses.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
