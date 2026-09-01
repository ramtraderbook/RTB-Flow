from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from backend_nautilus.signals.models import MacroEntryDecision, macro_entry_decision_allows_entry
from backend_nautilus.signals.strategy_loader import parse_strategy_dict
from backend_nautilus.signals.strategy_validator import StrategyValidationError


_FIXTURE = Path(__file__).parent / "fixtures" / "strategies" / "l2_aggtrade_rsi_long.yaml"


def _raw_strategy() -> dict:
    return yaml.safe_load(_FIXTURE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("bad", ["false", 0, 1, None, [], {}])
def test_macro_gate_yaml_requires_an_exact_bool(bad: object) -> None:
    raw = _raw_strategy()
    raw["macro_entry_gate_enabled"] = bad

    with pytest.raises(StrategyValidationError, match="macro_entry_gate_enabled"):
        parse_strategy_dict(raw)


def test_macro_gate_defaults_true_and_l2_fixture_is_explicitly_disabled() -> None:
    raw = _raw_strategy()
    assert raw["macro_entry_gate_enabled"] is False
    assert parse_strategy_dict(raw).macro_entry_gate_enabled is False
    raw.pop("macro_entry_gate_enabled")
    assert parse_strategy_dict(raw).macro_entry_gate_enabled is True


def test_loaded_strategy_and_bundle_bind_macro_gate_identity(tmp_path) -> None:
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_replay_bundle
    from backend_nautilus.signals.strategy_loader import load_loaded_strategy
    from backend_nautilus.tests.test_l2_manifest import _rebind_bundle, _write_producer_bundle

    path = tmp_path / "disabled.yaml"
    path.write_bytes(_FIXTURE.read_bytes())
    loaded = load_loaded_strategy(str(path))
    assert loaded.macro_entry_gate_enabled is False

    bundle, authority, _ = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    assert validate_replay_bundle(bundle, authority, project_id="rtb").loaded_strategy.macro_entry_gate_enabled is False
    body = json.loads(bundle.read_text())
    body["strategy"]["loaded_identity"]["macro_entry_gate_enabled"] = True
    _rebind_bundle(bundle, body)
    with pytest.raises(ManifestError, match="macro.*identity"):
        validate_replay_bundle(bundle, authority, project_id="rtb")


def test_mixed_planning_keeps_context_for_enabled_strategy() -> None:
    from backend_nautilus.backtest.actor_planner import IMPLICIT_CONTEXT_ACTORS, plan_for_strategies

    disabled = parse_strategy_dict(_raw_strategy())
    enabled = parse_strategy_dict({**_raw_strategy(), "name": "enabled", "macro_entry_gate_enabled": True})
    assert plan_for_strategies([disabled], include_context=True).actors == [
        "OHLCVActor", "TechnicalIndicatorsActor",
    ]
    assert set(plan_for_strategies([disabled, enabled], include_context=True).actors) >= IMPLICIT_CONTEXT_ACTORS


def test_loaded_strategy_rejects_macro_authority_mutation(tmp_path) -> None:
    from backend_nautilus.signals.strategy_loader import load_loaded_strategy

    pre_admission = parse_strategy_dict(_raw_strategy())
    pre_admission.macro_entry_gate_enabled = True
    assert pre_admission.macro_entry_gate_enabled is True

    path = tmp_path / "disabled.yaml"
    path.write_bytes(_FIXTURE.read_bytes())
    loaded = load_loaded_strategy(str(path))
    strategy = loaded.strategies[loaded.yaml_name]

    with pytest.raises(AttributeError, match="macro_entry_gate_enabled"):
        strategy.macro_entry_gate_enabled = True
    with pytest.raises(AttributeError, match="macro_entry_gate"):
        strategy._macro_entry_gate_frozen = False
    with pytest.raises(AttributeError, match="macro_entry_gate"):
        del strategy._macro_entry_gate_frozen
    with pytest.raises(AttributeError, match="macro_entry_gate_enabled"):
        del strategy.macro_entry_gate_enabled
    assert loaded.macro_entry_gate_enabled is strategy.macro_entry_gate_enabled is False

    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    from backend_nautilus.tests.test_l2_manifest import _write_producer_bundle
    bundle, authority, _ = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    context = validate_replay_bundle(bundle, authority, project_id="rtb")
    admitted = context.loaded_strategy.strategies[context.loaded_strategy.yaml_name]
    with pytest.raises(AttributeError, match="macro_entry_gate_enabled"):
        admitted.macro_entry_gate_enabled = True
    assert context.bundle.loaded_strategy.macro_entry_gate_enabled is admitted.macro_entry_gate_enabled is False


def test_disabled_evaluator_is_contextless_bypassed_but_still_productive() -> None:
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

    class Registry:
        def get_module(self, name): return object() if name in {"technical", "general"} else None
        def get(self, module, indicator):
            return 50_000.0 if (module, indicator) == ("general", "ohlcv_close") else 55.0

    result = TriggerEvaluator(Registry()).evaluate_strategy(parse_strategy_dict(_raw_strategy()), None, 1_000.0)
    assert (result.signal, result.macro_entry_decision, result.market_mode, result.market_mode_allows) == (
        "LONG", MacroEntryDecision.BYPASSED, "", None,
    )


def test_bypass_is_an_exact_carrier_value() -> None:
    assert macro_entry_decision_allows_entry(MacroEntryDecision.ENFORCED_ALLOWED)
    assert macro_entry_decision_allows_entry(MacroEntryDecision.BYPASSED)
    assert not macro_entry_decision_allows_entry(MacroEntryDecision.ENFORCED_BLOCKED)
    assert not macro_entry_decision_allows_entry("BYPASSED")
