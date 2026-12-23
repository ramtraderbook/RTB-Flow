"""T3 tests: indicator-vs-indicator operands must reach the actor planner.

Covers the planning-view adapter, every unhashed production planner caller,
the bound-L2 fail-loud guard, the strategy-stop warning for a value_indicator
operand that was never available, and an end-to-end synthetic multi-day replay
through the real BacktestEngine construction path.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = ROOT / "backend/signals/strategies"
RESEARCH_DIR = ROOT / "backend/signals/research_strategies"
RESEARCH_NAME = "research_long_daily_donchian20_h12"

FIVE_MIN_MS = 300_000.0
ONE_DAY_MS = 86_400_000


# ── Helpers ──────────────────────────────────────────────────────────────────


def _condition(**overrides) -> dict:
    cond = {
        "module": "general",
        "indicator": "ohlcv_close",
        "operator": ">",
        "description": "compare",
    }
    cond.update(overrides)
    return cond


def _strategy_doc(conditions: list[dict], *, name: str = "rhs_probe", optional=None) -> dict:
    doc = {
        "name": name,
        "version": "2.0",
        "description": "T3 planning probe",
        "direction": "LONG",
        "enabled": True,
        "primary_timeframe": "5m",
        "cooldown_seconds": 0,
        "max_daily_trades": 10,
        "allowed_market_modes": ["TRENDING_BULLISH", "TRENDING_BEARISH", "RANGE", "TRANSITION"],
        "required_conditions": conditions,
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
    }
    if optional is not None:
        doc["optional_conditions"] = optional
    return doc


def _write_strategy(tmp_path: Path, name: str, doc: dict) -> Path:
    (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return tmp_path


def _plan_via_adapter(strategies, **kwargs):
    from backend_nautilus.signals.planning import plan_with_indicator_operands
    return plan_with_indicator_operands(strategies, **kwargs)


# ── Planning adapter and repo plan parity ────────────────────────────────────


def test_research_yaml_plan_includes_technical_and_ohlcv_actors():
    """The research YAML's gate-off plan is exactly the two needed actors."""
    from scripts.run_backtest_nautilus import _resolve_actor_plan_metadata

    meta = _resolve_actor_plan_metadata(str(RESEARCH_DIR), RESEARCH_NAME)
    actors = meta["advisory_plan"]["actors"]
    assert actors == ["OHLCVActor", "TechnicalIndicatorsActor"]
    assert meta["advisory_unsupported_indicators"] == []


def test_research_yaml_plan_with_gate_enabled_adds_implicit_context_actors():
    from dataclasses import replace
    from backend_nautilus.backtest.actor_planner import (
        FULL_ACTOR_ORDER, IMPLICIT_CONTEXT_ACTORS,
    )
    from backend_nautilus.signals.strategy_loader import load_strategies

    loaded = load_strategies(str(RESEARCH_DIR), strategy_name=RESEARCH_NAME, strict=True)
    strategy = loaded[RESEARCH_NAME]
    enabled = replace(strategy, macro_entry_gate_enabled=True)
    plan = _plan_via_adapter([enabled], mode="precise", include_context=True)
    required = set(IMPLICIT_CONTEXT_ACTORS) | {"TechnicalIndicatorsActor"}
    expected = [actor for actor in FULL_ACTOR_ORDER if actor in required]
    assert plan.actors == expected
    assert set(expected) > {"OHLCVActor", "TechnicalIndicatorsActor"}


def test_planning_adapter_adds_right_operand_refs_without_mutating_strategy():
    from backend_nautilus.signals.strategy_loader import load_strategies

    loaded = load_strategies(str(RESEARCH_DIR), strategy_name=RESEARCH_NAME, strict=True)
    strategy = loaded[RESEARCH_NAME]
    before = asdict(strategy)

    plan = _plan_via_adapter([strategy], mode="precise", include_context=True)

    keys = {ref.key for ref in plan.indicator_refs}
    assert {"ohlcv_close", "donchian_1D_upper"} <= keys
    assert plan.actors == ["OHLCVActor", "TechnicalIndicatorsActor"]
    assert plan.validation_status == "VALIDATED"
    assert asdict(strategy) == before


def test_planning_adapter_covers_optional_conditions_and_unsupported_rhs(tmp_path: Path):
    from backend_nautilus.signals.strategy_loader import load_strategies

    name = "rhs_unsupported_probe"
    doc = _strategy_doc(
        [_condition(value_indicator="mystery_rhs")],
        optional={
            "min_required": 1,
            "conditions": [
                _condition(
                    description="optional compare",
                    value_indicator="optional_mystery_rhs",
                )
            ],
        },
        name=name,
    )
    _write_strategy(tmp_path, name, doc)
    strategy = load_strategies(str(tmp_path), strategy_name=name, strict=True)[name]
    before = asdict(strategy)

    plan = _plan_via_adapter([strategy], mode="precise", include_context=False)

    unsupported = {ref.key for ref in plan.unsupported}
    assert unsupported == {"mystery_rhs", "optional_mystery_rhs"}
    assert plan.validation_status == "WARNING"
    assert asdict(strategy) == before


def test_every_existing_repo_yaml_plan_is_identical_with_and_without_adapter():
    from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
    from backend_nautilus.signals.strategy_loader import load_strategies

    loaded = load_strategies(str(STRATEGIES_DIR))
    assert loaded
    for name, strategy in loaded.items():
        base = plan_for_strategies(
            [strategy], mode="precise", planner_mode=PlannerMode.WARN, include_context=True,
        )
        via_adapter = _plan_via_adapter(
            [strategy], mode="precise", planner_mode=PlannerMode.WARN, include_context=True,
        )
        assert via_adapter.to_metadata() == base.to_metadata(), name


# ── Production planner callers ───────────────────────────────────────────────


def test_cache_evaluator_depth_guard_sees_right_operand_depth_key(tmp_path: Path):
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        NautilusCacheDepthUnsupportedError,
        _raise_if_depth_actors_required,
    )

    name = "cache_rhs_depth_probe"
    _write_strategy(
        tmp_path,
        name,
        _strategy_doc([_condition(value_indicator="dom_mid_price")], name=name),
    )
    with pytest.raises(NautilusCacheDepthUnsupportedError, match="DepthSnapshotActor"):
        _raise_if_depth_actors_required([name], str(tmp_path))


def test_campaign_preflight_sees_right_operand_depth_oi_and_unsupported():
    from backend_nautilus.campaign import preflight

    depth = _strategy_doc([_condition(value_indicator="dom_mid_price")], name="depth_rhs")
    assert preflight._depth(yaml.safe_dump(depth).encode("utf-8")) is True

    oi = _strategy_doc([_condition(value_indicator="oi_change_1h")], name="oi_rhs")
    assert preflight._oi(yaml.safe_dump(oi).encode("utf-8")) is True

    unknown = _strategy_doc([_condition(value_indicator="totally_unknown_rhs")], name="unknown_rhs")
    plan = preflight._plan(yaml.safe_dump(unknown).encode("utf-8"))
    assert "totally_unknown_rhs" in {ref.key for ref in plan.unsupported}


def test_generator_routes_replay_preflight_reports_unknown_right_operand():
    from backend.api.generator_routes import _replay_unvalidatable_indicators

    doc = _strategy_doc([_condition(value_indicator="totally_unknown_rhs")], name="api_rhs")
    unsupported = _replay_unvalidatable_indicators(yaml.safe_dump(doc))
    assert unsupported == ["totally_unknown_rhs"]


def test_live_depth_guards_see_right_operand_depth_keys(tmp_path: Path, capsys):
    from backend_nautilus.signals.strategy_loader import load_strategies
    from scripts import run_live_nautilus as live

    pull_name = "live_rhs_pull_probe"
    _write_strategy(
        tmp_path,
        pull_name,
        _strategy_doc([_condition(value_indicator="pulling_bid_volume_5m")], name=pull_name),
    )
    pull_loaded = load_strategies(str(tmp_path), strategy_name=pull_name, strict=True)
    with pytest.raises(SystemExit) as exc:
        live._reject_replay_only_depth_live(SimpleNamespace(strategies=pull_loaded))
    assert exc.value.code == 2
    assert "PullingActor" in capsys.readouterr().err

    layering_name = "live_rhs_layering_probe"
    _write_strategy(
        tmp_path,
        layering_name,
        _strategy_doc([_condition(value_indicator="layering_signal")], name=layering_name),
    )
    assert live._layering_actor_needed(layering_name, str(tmp_path)) is True


def test_run_backtest_depth_guards_see_right_operand_depth_key(tmp_path: Path, capsys):
    from backend_nautilus.signals.strategy_loader import load_strategies
    from scripts.run_backtest_nautilus import (
        _abort_if_cache_depth_conflict,
        _abort_if_compat_drops_depth,
    )

    name = "backtest_rhs_depth_probe"
    _write_strategy(
        tmp_path,
        name,
        _strategy_doc([_condition(value_indicator="dom_mid_price")], name=name),
    )
    loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    plan = _plan_via_adapter(loaded.values(), mode="precise", include_context=True)
    assert "DepthSnapshotActor" in plan.depth_actor_trust_tiers

    with pytest.raises(SystemExit) as exc:
        _abort_if_cache_depth_conflict(plan, use_nautilus_cache=True)
    assert exc.value.code == 1
    assert "DepthSnapshotActor" in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc:
        _abort_if_compat_drops_depth(plan, dependency_plan_active=False)
    assert exc.value.code == 1
    assert "DepthSnapshotActor" in capsys.readouterr().out


def test_run_backtest_advisory_plan_reports_unknown_right_operand(tmp_path: Path):
    from scripts.run_backtest_nautilus import _resolve_actor_plan_metadata

    name = "backtest_rhs_unknown_probe"
    _write_strategy(
        tmp_path,
        name,
        _strategy_doc([_condition(value_indicator="totally_unknown_rhs")], name=name),
    )
    meta = _resolve_actor_plan_metadata(str(tmp_path), name)
    assert meta["advisory_unsupported_indicators"] == ["totally_unknown_rhs"]
    assert meta["advisory_unsupported_count"] == 1


def test_bound_l2_cli_rejects_value_indicator_before_planner(tmp_path: Path, monkeypatch):
    from backend_nautilus.backtest import l2_manifest
    from backend_nautilus.signals.strategy_loader import load_strategies
    from scripts import run_backtest_nautilus as runner

    name = "bound_l2_rhs_probe"
    _write_strategy(
        tmp_path,
        name,
        _strategy_doc([_condition(value_indicator="donchian_1D_upper")], name=name),
    )
    loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    context = SimpleNamespace(
        loaded_strategy=SimpleNamespace(strategies=loaded),
        execution_identity={},
    )
    monkeypatch.setattr(l2_manifest, "validate_replay_bundle", lambda *a, **k: context)
    monkeypatch.setattr(
        runner, "run_l2_manifest_backtest",
        lambda *a, **k: pytest.fail("bound L2 engine construction must not be reached"),
    )
    args = SimpleNamespace(
        l2_manifest_path="manifest.json",
        l2_authority_path="authority.json",
        l2_project_id="rtb",
    )
    with pytest.raises(ValueError, match="value_indicator"):
        runner._run_l2_cli(args, gate_evidence={})


# ── Strategy-stop warning for a never-available value_indicator ──────────────


class _FakeBridge:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.modules = {"general", "orderflow", "technical"}

    def set(self, module, name, value):
        self.values[(module, name)] = value

    def get(self, module, name):
        return self.values.get((module, name))

    def get_module(self, module):
        return object() if module in self.modules else None


def _valid_ctx(now_ms: float):
    from backend_nautilus.signals.context_state import ContextState

    return ContextState(
        evaluated_at=now_ms,
        valid_until=now_ms + 14_400_000,
        market_mode="RANGE",
        long_context_allowed=True,
        short_context_allowed=True,
    )


def _stop_warning_harness(condition):
    from backend_nautilus.signals import yaml_signal_strategy as yss
    from backend_nautilus.signals.models import StopLossConfig, Strategy
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

    bridge = _FakeBridge()
    strategy = Strategy(
        name="warn_probe",
        version="2.0",
        description="warning probe",
        direction="LONG",
        required_conditions=[condition],
        stop_loss=StopLossConfig(type="fixed_pct", value=0.5),
        cooldown_seconds=0,
        max_daily_trades=100,
    )
    evaluator = TriggerEvaluator(bridge, freshness_tracker=None)
    evaluator._backtest_mode = True
    evaluator._backtest_mode_str = "precise"
    strat = yss.YAMLSignalStrategy.__new__(yss.YAMLSignalStrategy)
    strat.signals = []
    strat._strategies = {strategy.name: strategy}
    strat._trigger_evaluator = evaluator
    strat._config = SimpleNamespace(live_mode=False)
    strat._sim = None
    strat._native_open_trade = None
    strat._native_ledger_trade_pending_close = None
    strat._pending_native_entry = None
    strat._current_position = None
    strat._pending_native_exit = None
    strat._maker_drain = None
    strat._limit_entry = None
    strat._suppress_native_eod_close = True
    strat.native_trade_history = []
    return bridge, strategy, evaluator, strat, yss


@pytest.mark.parametrize("configured_key, expected_key", [
    ("missing_rhs", "missing_rhs"),
    ("donchian_upper", "donchian_upper_1D"),
])
def test_never_available_value_indicator_warns_once_at_strategy_stop(
    monkeypatch, configured_key, expected_key,
):
    from backend_nautilus.signals.models import SignalCondition

    cond = SignalCondition(
        module="general",
        indicator="trigger_value",
        operator=">",
        value=None,
        description="daily compare",
        value_indicator=configured_key,
        value_timeframe="1D" if configured_key == "donchian_upper" else None,
    )
    bridge, strategy, evaluator, strat, yss = _stop_warning_harness(cond)
    warnings: list[str] = []
    monkeypatch.setattr(
        yss.logger, "warning",
        lambda msg, *args, **kw: warnings.append(msg % args if args else str(msg)),
    )
    t0 = 1_000_000_000.0
    for i in range(3):
        ts = t0 + i * FIVE_MIN_MS
        bridge.set("general", "trigger_value", 105.0)
        bridge.set("general", "ohlcv_close", 50_000.0)
        evaluator.evaluate_strategy(strategy, _valid_ctx(ts), ts)
    assert warnings == []  # no per-bar warning during evaluation

    strat.on_stop()
    assert len(warnings) == 1
    message = warnings[0]
    assert "warn_probe" in message
    assert "daily compare" in message
    assert expected_key in message

    strat.on_stop()
    assert len(warnings) == 1  # one warning, never duplicated


def test_available_value_indicator_does_not_warn_at_strategy_stop(monkeypatch):
    from backend_nautilus.signals.models import SignalCondition

    cond = SignalCondition(
        module="general",
        indicator="trigger_value",
        operator=">",
        value=None,
        description="available compare",
        value_indicator="available_rhs",
    )
    bridge, strategy, evaluator, strat, yss = _stop_warning_harness(cond)
    warnings: list[str] = []
    monkeypatch.setattr(
        yss.logger, "warning",
        lambda msg, *args, **kw: warnings.append(msg % args if args else str(msg)),
    )
    ts = 1_000_000_000.0
    bridge.set("general", "trigger_value", 105.0)
    bridge.set("general", "ohlcv_close", 50_000.0)
    bridge.set("general", "available_rhs", 100.0)
    evaluator.evaluate_strategy(strategy, _valid_ctx(ts), ts)
    strat.on_stop()
    assert warnings == []


def test_constant_condition_without_value_indicator_does_not_warn(monkeypatch):
    from backend_nautilus.signals.models import SignalCondition

    cond = SignalCondition(
        module="general",
        indicator="trigger_value",
        operator=">",
        value=100.0,
        description="constant compare",
    )
    bridge, strategy, evaluator, strat, yss = _stop_warning_harness(cond)
    warnings: list[str] = []
    monkeypatch.setattr(
        yss.logger, "warning",
        lambda msg, *args, **kw: warnings.append(msg % args if args else str(msg)),
    )
    ts = 1_000_000_000.0
    bridge.set("general", "trigger_value", 105.0)
    bridge.set("general", "ohlcv_close", 50_000.0)
    evaluator.evaluate_strategy(strategy, _valid_ctx(ts), ts)
    strat.on_stop()
    assert warnings == []


# ── End-to-end synthetic multi-day replay ────────────────────────────────────


def _ms(day_index: int, hour: int = 0, minute: int = 0) -> int:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    dt = start + timedelta(days=day_index, hours=hour, minutes=minute)
    return int(dt.timestamp() * 1000)


def _write_synthetic_days(data_root: Path, days: int = 23) -> None:
    """Write a small deterministic aggTrades tape.

    Days 0..19: flat 100 (seeds Donchian(20) upper = 100 after 20 closes).
    Day 20: high 110, close 105 -> next UTC midnight (start of day 21) triggers.
    Day 21: entry fill at 00:00, exit at 12:00, close 104.
    Day 22: close 104 below the prior 20-day high (110) -> no new entry.
    """
    target = data_root / "btcusdt" / "aggTrades"
    target.mkdir(parents=True, exist_ok=True)
    for day in range(days):
        if day < 20:
            prices = [(0, 0, 100.0), (12, 0, 100.0), (23, 55, 100.0)]
        elif day == 20:
            prices = [(0, 0, 100.0), (12, 0, 110.0), (23, 55, 105.0)]
        elif day == 21:
            prices = [(0, 0, 105.0), (12, 0, 105.0), (23, 55, 104.0)]
        else:
            prices = [(0, 0, 104.0), (12, 0, 104.0), (23, 55, 104.0)]
        rows = [
            {
                "agg_trade_id": idx + 1,
                "price": price,
                "quantity": 100.0,
                "first_trade_id": idx + 1,
                "last_trade_id": idx + 1,
                "timestamp": _ms(day, hour, minute),
                "is_buyer_maker": False,
            }
            for idx, (hour, minute, price) in enumerate(prices)
        ]
        day_str = (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=day)).strftime("%Y-%m-%d")
        pd.DataFrame(rows).to_parquet(target / f"{day_str}.parquet", index=False)


def _run_cli(monkeypatch, tmp_path: Path, out_name: str) -> list[dict]:
    data_root = tmp_path / "data"
    if not data_root.exists():
        _write_synthetic_days(data_root)
    out_dir = tmp_path / out_name
    monkeypatch.setenv("RTB_FIDELITY_GATES_SUMMARY", str(tmp_path / "missing_fidelity.json"))
    monkeypatch.setattr(sys, "argv", [
        "run_backtest_nautilus.py",
        "--strategy", RESEARCH_NAME,
        "--strategies-dir", str(RESEARCH_DIR),
        "--from", "2026-01-01",
        "--to", "2026-01-23",
        "--data-dir", str(data_root),
        "--output", str(out_dir),
        "--capital", "1000",
        "--leverage", "1",
        "--planner-mode", "warn",
    ])
    from scripts import run_backtest_nautilus as cli

    try:
        cli.main()
    except SystemExit as exc:
        assert exc.code in (0, None), f"CLI exited {exc.code}"
    return json.loads((out_dir / "trades.json").read_text(encoding="utf-8"))


def _assert_research_daily_breakout_trades(trades: list[dict]) -> None:
    assert len(trades) == 1, f"expected exactly one entry; got {len(trades)}: {trades}"
    trade = trades[0]
    assert trade["direction"] == "LONG"
    entry_ms = float(trade["entry_time"]) / 1_000_000
    exit_ms = float(trade["exit_time"]) / 1_000_000
    assert entry_ms == _ms(21)  # 2026-01-22 00:00 UTC, close of day 20
    duration_s = (exit_ms - entry_ms) / 1000.0
    assert abs(duration_s - 43_200.0) <= 300.0  # about 12h
    assert trade["entry_price"] == pytest.approx(105.0)


@pytest.mark.parametrize("native", [False, True], ids=["python", "rust27"])
def test_end_to_end_research_daily_breakout_real_engine(monkeypatch, tmp_path: Path, native):
    if native:
        from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS
        from backend_nautilus.indicators.native_engine_actor import NATIVE_ENGINE_SHA256, load_native

        try:
            load_native(NATIVE_ENGINE_SHA256)
        except Exception as exc:  # pragma: no cover - environment dependent
            pytest.skip(f"native artifact unavailable: {exc}")
        monkeypatch.setenv("RTB_NATIVE_ENGINE", ",".join(sorted(SUPPORTED_NATIVE_SLOTS)))
    else:
        monkeypatch.delenv("RTB_NATIVE_ENGINE", raising=False)

    trades = _run_cli(monkeypatch, tmp_path, f"out_{native}")
    _assert_research_daily_breakout_trades(trades)


# ── T3 verifier regressions (B1/B2) ──────────────────────────────────────────


@pytest.mark.parametrize("key", ["dom_mid_price", "nearest_bid_wall", "funding_rate"])
def test_live_feed_coverage_sees_right_operand(monkeypatch, tmp_path, capsys, key):  # T3 / S2
    from scripts import run_live_nautilus as live
    monkeypatch.setenv("RTB_STRICT_LIVE_FEED_COVERAGE", "1")
    _write_strategy(tmp_path, "cov", _strategy_doc([_condition(value_indicator=key)], name="cov"))
    with pytest.raises(SystemExit) as exc:
        live._check_live_feed_coverage("cov", str(tmp_path))
    assert exc.value.code == 2
    assert key in capsys.readouterr().err


def test_live_feed_coverage_optional_count_counts_condition_once(monkeypatch, tmp_path, capsys):
    from scripts import run_live_nautilus as live

    monkeypatch.setenv("RTB_STRICT_LIVE_FEED_COVERAGE", "1")
    doc = _strategy_doc(
        [_condition(value=1.0)],
        name="cov_opt",
        optional={
            "min_required": 2,
            "conditions": [
                _condition(value_indicator="dom_mid_price", description="right unfed"),
                _condition(
                    indicator="delta_positive", operator="==", value=True,
                    description="fed optional",
                ),
                _condition(
                    indicator="wall_bid_strength", operator=">", value=0.5,
                    description="left unfed",
                ),
            ],
        },
    )
    _write_strategy(tmp_path, "cov_opt", doc)
    with pytest.raises(SystemExit) as exc:
        live._check_live_feed_coverage("cov_opt", str(tmp_path))
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "can NEVER reach" in err
    assert "dom_mid_price" in err


def _raise_diagnostic():
    raise RuntimeError("diagnostic")


@pytest.mark.parametrize("evaluator", [
    SimpleNamespace(),
    SimpleNamespace(unavailable_value_indicators=_raise_diagnostic),
])
def test_stop_diagnostic_never_blocks_live_shutdown(evaluator):  # T3
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    strat, calls = YAMLSignalStrategy.__new__(YAMLSignalStrategy), []
    strat._trigger_evaluator = evaluator
    strat._config = SimpleNamespace(live_mode=True)
    strat._sim = strat._maker_drain = strat._current_position = None
    strat._limit_entry = object()
    strat._cancel_limit_entry = lambda: calls.append("cancel")
    strat.on_stop()
    assert calls == ["cancel"]


def test_stop_diagnostic_logs_real_failure(monkeypatch):
    from backend_nautilus.signals import yaml_signal_strategy as yss

    strat, calls = yss.YAMLSignalStrategy.__new__(yss.YAMLSignalStrategy), []
    strat._trigger_evaluator = SimpleNamespace(unavailable_value_indicators=_raise_diagnostic)
    strat._config = SimpleNamespace(live_mode=True)
    strat._sim = strat._maker_drain = strat._current_position = None
    strat._limit_entry = object()
    strat._cancel_limit_entry = lambda: calls.append("cancel")
    warnings = []
    monkeypatch.setattr(yss.logger, "warning", lambda msg, *a, **k: warnings.append((msg, a, k)))
    strat.on_stop()
    assert calls == ["cancel"]
    assert any("diagnostic" in str(msg).lower() for msg, _a, _k in warnings)
