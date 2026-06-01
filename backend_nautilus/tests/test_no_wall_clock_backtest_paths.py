from __future__ import annotations

import ast
from pathlib import Path


PROJECT_ROOT = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0")
BACKTEST_PATHS = (
    PROJECT_ROOT / "backend_nautilus" / "signals",
    PROJECT_ROOT / "backend_nautilus" / "indicators",
    PROJECT_ROOT / "backend_nautilus" / "backtest",
)

# Known exceptions that are not in backtest decision paths (or are dead-code
# fallbacks covered by actor tests injecting sim-time). Keep this list explicit
# so new wall-clock calls are blocked unless justified.
ALLOWLIST: dict[str, str] = {
    "backend_nautilus/signals/market_mode.py": "fallback when now_ms is None",
    "backend_nautilus/indicators/general/vwap_multiperiod.py": "legacy/live init helpers and fallback branches",
    "backend_nautilus/indicators/general/volume_profile.py": "nearest-profile fallback branch",
    "backend_nautilus/indicators/orderflow/aggressive.py": "fallback now_ts when caller omits sim-time",
    "backend_nautilus/indicators/orderflow/trapped.py": "fallback now_ts when caller omits sim-time",
    "backend_nautilus/indicators/orderflow/sweep.py": "fallback now_ts in helper methods",
    "backend_nautilus/indicators/orderflow/footprint.py": "fallback timestamp path outside actor-driven replay",
    "backend_nautilus/backtest/nautilus_cache.py": "perf telemetry and cache capture timestamp",
    "backend_nautilus/indicators/general/vwap.py": "legacy fallback branches; actor path injects sim-time",
    "backend_nautilus/indicators/general/price_levels.py": "session bootstrap fallback when no sim timestamp provided",
    "backend_nautilus/backtest/report.py": "filesystem/report naming timestamp only, not decision path",
}


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    return None


def test_no_wall_clock_calls_in_backtest_decision_paths_with_allowlist():
    banned = {"time.time", "time.monotonic", "datetime.now", "_time.time", "_time.monotonic"}
    violations: list[str] = []

    for base in BACKTEST_PATHS:
        for file in base.rglob("*.py"):
            rel = file.relative_to(PROJECT_ROOT).as_posix()
            tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                call = _call_name(node)
                if call not in banned:
                    continue
                if rel in ALLOWLIST:
                    continue
                violations.append(f"{rel}:{getattr(node, 'lineno', '?')} -> {call}()")

    assert not violations, (
        "Wall-clock calls found in non-allowlisted backtest paths:\n"
        + "\n".join(sorted(violations))
    )
