"""Unit tests — `_layering_actor_needed()` (Phase 6, raw-L2 depth feed pilot).

Pure detection-helper tests: no Nautilus TradingNode, no network, no
subprocess. Mirrors the pattern in test_run_live_cli_lower_bounds.py
(`import scripts.run_live_nautilus as runner`).
"""
from __future__ import annotations

import scripts.run_live_nautilus as runner

_LAYERING_STRATEGY_YAML = """\
name: "Layering_Wiring_Probe"
version: "2.0"
description: "Test-only strategy — proves _layering_actor_needed() detection."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 300
max_daily_trades: 10

required_conditions:
  - module: "depth"
    indicator: "layering_signal"
    operator: "!="
    value: "NONE"
    description: "Layering wiring probe — requires LayeringActor in the plan"
stop_loss:
  type: "fixed_pct"
  value: 0.5
take_profit:
  type: "fixed_pct"
  value: 1.0
"""

_NON_LAYERING_STRATEGY_YAML = """\
name: "Non_Layering_Wiring_Probe"
version: "2.0"
description: "Test-only strategy — control, no layering_* condition."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 300
max_daily_trades: 10

required_conditions:
  - module: "orderflow"
    indicator: "delta"
    timeframe: "5m"
    operator: ">"
    value: 0
    description: "Control probe — no depth/layering condition"
stop_loss:
  type: "fixed_pct"
  value: 0.5
take_profit:
  type: "fixed_pct"
  value: 1.0
"""


def test_layering_strategy_detected_as_needed(tmp_path):
    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir()
    (strategies_dir / "layering_wiring_probe.yaml").write_text(_LAYERING_STRATEGY_YAML, encoding="utf-8")

    assert runner._layering_actor_needed("layering_wiring_probe", str(strategies_dir)) is True


def test_non_layering_strategy_detected_as_not_needed(tmp_path):
    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir()
    (strategies_dir / "non_layering_wiring_probe.yaml").write_text(_NON_LAYERING_STRATEGY_YAML, encoding="utf-8")

    assert runner._layering_actor_needed("non_layering_wiring_probe", str(strategies_dir)) is False


def test_missing_strategy_fails_closed_to_false(tmp_path):
    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir()

    assert runner._layering_actor_needed("does_not_exist", str(strategies_dir)) is False


def test_malformed_strategies_dir_fails_closed_never_raises(tmp_path):
    nonexistent_dir = tmp_path / "does_not_exist_dir"

    assert runner._layering_actor_needed("anything", str(nonexistent_dir)) is False
