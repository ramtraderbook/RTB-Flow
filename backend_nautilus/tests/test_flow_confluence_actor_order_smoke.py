"""End-to-end smoke test for FlowConfluenceActor wiring/ordering (T6.5).

Builds actors via BOTH `build_registry_and_actors` and
`build_raw_actors_and_strategy`, feeds a real (but short, head-truncated)
synthetic bar/tick sequence through `run_replay_loop`, and confirms
`flow_confluence_long`/`_short`/`_signal` are published and never `None`
after the first bar close of each subscribed TF.

This is the ONE test in this slice that would actually catch a wrong-order
regression: if `FlowConfluenceActor` were positioned before its producer
actors in `actors_with_bar`/`actor_factories`, it would still not raise (the
registry cross-read gracefully falls back to 0/None per-component), but a
naive assertion on non-None publication after warmup would still pass —
so this test's real value is the STRUCTURAL check
(`test_flow_confluence_actor_is_last_in_build_registry_and_actors` below)
combined with the behavioral publication check, per the design's
`actors_with_bar` LAST-placement rationale.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import (
    build_raw_actors_and_strategy,
    build_registry_and_actors,
    build_strategy,
    run_replay_loop,
)
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"
DAY = "2026-03-10"
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{DAY}.parquet",)

try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = PROJECT_ROOT / "data"
    _DATA_AVAILABLE = False

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _day_start_ms(day: str) -> int:
    from datetime import datetime, timezone

    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


# ---------------------------------------------------------------------------
# Structural check — the actual position guard (fast, no data)
# ---------------------------------------------------------------------------

def test_flow_confluence_actor_is_last_in_build_registry_and_actors_with_bar():
    """`flow_confluence_actor` must be the LAST entry of `actors_with_bar` in
    `build_registry_and_actors` — after `technical_actor`, NOT near
    `level_rej_actor`'s FULL_ACTOR_ORDER name-slot. See design's
    "Decision: runtime placement in actors_with_bar = LAST" rationale."""
    import re

    engine_runner_path = PROJECT_ROOT / "backend_nautilus" / "backtest" / "engine_runner.py"
    source = engine_runner_path.read_text(encoding="utf-8")

    pattern = r"(?m)^\s*actors_with_bar\s*=\s*\["
    m = re.search(pattern, source)
    assert m is not None, "Could not find actors_with_bar assignment"
    bracket_open = m.end() - 1
    depth = 0
    end = None
    for i, ch in enumerate(source[bracket_open:], start=bracket_open):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                end = i
                break
    assert end is not None, "Unmatched bracket in actors_with_bar"
    body = source[bracket_open + 1 : end]

    # Extract identifier-like entries (ignore comments/blank lines).
    entries = [
        line.split(",")[0].split("#")[0].strip()
        for line in body.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    entries = [e for e in entries if e]
    assert entries, "actors_with_bar body appears empty"
    assert entries[-1] == "flow_confluence_actor", (
        f"flow_confluence_actor must be the LAST entry in actors_with_bar, "
        f"got last entry = {entries[-1]!r}. Full order: {entries}"
    )
    assert "technical_actor" in entries and entries.index("technical_actor") < entries.index(
        "flow_confluence_actor"
    ), "flow_confluence_actor must come AFTER technical_actor"


# ---------------------------------------------------------------------------
# Behavioral smoke — real actors, short replay, non-None publication
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not _DATA_AVAILABLE, reason="aggTrades fixture data absent — skip replay-based smoke test")
def test_flow_confluence_published_after_replay_build_registry_and_actors():
    """Short replay via build_registry_and_actors: flow_confluence_* keys
    must be published (non-None) after the replay window closes at least
    one bar of each subscribed TF."""
    registry, actors_with_bar, actors_tick = build_registry_and_actors(
        data_dir=DATA_DIR,
        replay_start_ms=_day_start_ms(DAY),
        instrument_id=INSTRUMENT_ID,
        trader_id="FLOW-CONFLUENCE-SMOKE",
        verbose=False,
    )

    config = BacktestConfig(
        strategy_file=str(STRATEGIES_DIR),
        strategy_name="p3_flow_confluence_reference",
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

    agg_path = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"
    df = pd.read_parquet(agg_path)
    # Enough ticks to guarantee at least a few 5m/15m bar closes.
    df = df.head(200_000)

    run_replay_loop(
        df_trades=df,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
        instrument_id=INSTRUMENT_ID,
        strategy=actors_tick[-1],
        verbose=False,
    )

    long = registry.get("flow_confluence_long")
    short = registry.get("flow_confluence_short")
    signal = registry.get("flow_confluence_signal")

    assert long is not None and isinstance(long, int), f"flow_confluence_long={long!r}"
    assert short is not None and isinstance(short, int), f"flow_confluence_short={short!r}"
    assert signal in ("LONG", "SHORT", "NEUTRAL"), f"flow_confluence_signal={signal!r}"


@pytest.mark.skipif(not _DATA_AVAILABLE, reason="aggTrades fixture data absent — skip build_raw_actors_and_strategy smoke test")
def test_flow_confluence_actor_present_in_raw_actor_build():
    """`build_raw_actors_and_strategy` (real Nautilus-driven build path) must
    include FlowConfluenceActor in its constructed actor set — guards T2.4
    factory registration independently of build_registry_and_actors."""
    from backend_nautilus.registry.adapter import RegistryAdapter

    actors, strategy = build_raw_actors_and_strategy(
        registry=RegistryAdapter(),
        data_dir=DATA_DIR,
        replay_start_ms=_day_start_ms(DAY),
        instrument_id=INSTRUMENT_ID,
        strategies_dir=str(STRATEGIES_DIR),
        backtest_config=BacktestConfig(
            strategy_file=str(STRATEGIES_DIR),
            strategy_name="p3_flow_confluence_reference",
            execution_mode="compat_fixed_slippage",
        ),
        actor_plan=None,
    )
    from backend_nautilus.backtest.engine_runner import _canonical_actor_name
    class_names = {_canonical_actor_name(a) for a in actors}
    assert "FlowConfluenceActor" in class_names, (
        f"FlowConfluenceActor missing from build_raw_actors_and_strategy actor set: {class_names}"
    )
