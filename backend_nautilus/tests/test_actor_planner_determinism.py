"""Determinism tests for `ActorPlan.actor_trust_tiers` / `depth_actor_trust_tiers`.

`DEPTH_ACTORS` (and other actor-name collections in actor_planner.py) are
`frozenset`s. Python's set/frozenset iteration order for `str` elements
depends on `PYTHONHASHSEED`, which is randomized per-process by default.
`actor_trust_tiers` used to build its dict via `for actor in DEPTH_ACTORS`,
so the resulting dict's key insertion order (and therefore its JSON
serialization in `to_metadata()` -> `metrics.json`) varied between two
otherwise-identical backtest runs — violating the "same code+data+config
-> bit-exact metrics" determinism rule (trades.json/equity.json were NOT
affected; only metrics.json key order drifted).

These tests spawn a fresh subprocess per PYTHONHASHSEED value (in-process
comparisons are useless here — the hash seed is fixed for the lifetime of
one interpreter) and assert the JSON output is byte-identical across
different hash seeds, in addition to a fast in-process check that the key
order is simply `sorted()`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

WORKTREE_ROOT = Path(__file__).resolve().parents[2]

_PRINT_TIERS_SCRIPT = """
import json
from backend_nautilus.backtest.actor_planner import plan_for_strategies
from backend_nautilus.signals.models import SignalCondition, Strategy

def _cond(indicator):
    return SignalCondition(
        module="depth", indicator=indicator, operator=">", value=0, description="d",
    )

strategy = Strategy(
    name="test",
    version="1.0",
    description="",
    direction="LONG",
    required_conditions=[
        _cond("dom_levels"),
        _cond("nearest_bid_wall"),
        _cond("sat_on_bid"),
        _cond("exhaustion_above"),
    ],
)
plan = plan_for_strategies([strategy], mode="precise")
print(json.dumps(plan.actor_trust_tiers))
print(json.dumps(plan.depth_actor_trust_tiers))
"""


def _actor_trust_tiers_plan():
    from backend_nautilus.backtest.actor_planner import plan_for_strategies
    from backend_nautilus.signals.models import SignalCondition, Strategy

    def _cond(indicator: str) -> SignalCondition:
        return SignalCondition(
            module="depth", indicator=indicator, operator=">", value=0, description="d",
        )

    strategy = Strategy(
        name="test",
        version="1.0",
        description="",
        direction="LONG",
        required_conditions=[
            _cond("dom_levels"),
            _cond("nearest_bid_wall"),
            _cond("sat_on_bid"),
            _cond("exhaustion_above"),
        ],
    )
    return plan_for_strategies([strategy], mode="precise")


def test_actor_trust_tiers_key_order_is_sorted():
    """Fast in-process check: key insertion order must be alphabetically
    sorted (not "whatever order the frozenset happened to iterate in")."""
    plan = _actor_trust_tiers_plan()
    keys = list(plan.actor_trust_tiers.keys())
    assert len(keys) == 4, f"expected all 4 depth actors present, got {keys}"
    assert keys == sorted(keys), (
        f"actor_trust_tiers key order must be deterministic (sorted); got {keys}"
    )


def test_depth_actor_trust_tiers_key_order_is_sorted():
    plan = _actor_trust_tiers_plan()
    keys = list(plan.depth_actor_trust_tiers.keys())
    assert keys == sorted(keys), (
        f"depth_actor_trust_tiers key order must be deterministic (sorted); got {keys}"
    )


def _run_with_hashseed(seed: str) -> str:
    env = {**os.environ, "PYTHONHASHSEED": seed}
    result = subprocess.run(
        [sys.executable, "-c", _PRINT_TIERS_SCRIPT],
        cwd=str(WORKTREE_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (
        f"subprocess with PYTHONHASHSEED={seed} failed:\n{result.stderr}"
    )
    return result.stdout.strip()


def test_metrics_json_serialization_bit_identical_across_hash_seeds():
    """The real-world symptom: two fresh processes (different PYTHONHASHSEED,
    simulating two independent runs) must serialize an identical plan to the
    exact same JSON string — this is what metrics.json relies on for
    bit-exact determinism."""
    out_seed_0 = _run_with_hashseed("0")
    out_seed_1 = _run_with_hashseed("1")
    out_seed_42 = _run_with_hashseed("42")

    assert out_seed_0 == out_seed_1 == out_seed_42, (
        "actor_trust_tiers/depth_actor_trust_tiers JSON serialization must be "
        "bit-identical across processes regardless of PYTHONHASHSEED:\n"
        f"seed=0:  {out_seed_0!r}\n"
        f"seed=1:  {out_seed_1!r}\n"
        f"seed=42: {out_seed_42!r}"
    )
