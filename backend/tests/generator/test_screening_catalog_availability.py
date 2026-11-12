from types import SimpleNamespace

import pytest

from backend.generator.nautilus_indicator_gate import is_cribado_supported, find_unsupported_nautilus_indicators
from backend.generator.llm_designer.indicator_catalog import build_allowed_catalog_from_registry, serialize_catalog_for_prompt


@pytest.fixture(autouse=True)
def isolate_warmup(monkeypatch):
    monkeypatch.setattr('backend.generator.llm_designer.indicator_catalog._warm_up_orderflow_module', lambda module: None)


class Module:
    def __init__(self, keys):
        self.keys = keys

    def get_metadata(self):
        return {}

    def get_all_indicators(self):
        return {key: SimpleNamespace(value=1.0) for key in self.keys}

    def on_period_close_sync(self, *args):
        pass


class Registry:
    def __init__(self, modules):
        self.modules = modules

    def get_module(self, name):
        return self.modules.get(name)


def names(catalog):
    return {entry['name'] for entries in catalog.values() for entry in entries}


@pytest.mark.parametrize('key', ['dom_imbalance_pct', 'sat_on_bid', 'nearest_bid_wall', 'stacking_active', 'exhaustion_detected', 'layering_detected'])
def test_depth_rejected_even_when_mislabeled(key):
    assert not is_cribado_supported('depth', key)
    assert not is_cribado_supported('general', key)


def test_timeframe_masked_yaml_rejected():
    text = 'required_conditions:\n  - module: orderflow\n    indicator: changepoint_prob\n    timeframe: 1D\n'
    assert find_unsupported_nautilus_indicators(text) == ['orderflow.changepoint_prob_1D']


def test_catalog_respects_key_gate_for_runtime_and_bridge():
    registry = Registry({'general': Module(['dom_imbalance_pct', 'funding_rate', 'oi_change_1h_pct', 'volume_5m']), 'orderflow': Module(['changepoint_prob_1D', 'changepoint_prob_4h', 'liq_total_5m'])})
    catalog = build_allowed_catalog_from_registry(registry, ['general', 'orderflow', 'technical'])
    offered = names(catalog)
    assert not {'dom_imbalance_pct', 'funding_rate', 'changepoint_prob_1D', 'ema_4h_200'} & offered
    assert {'oi_change_1h_pct', 'volume_5m', 'changepoint_prob_4h', 'rsi_5m'} <= offered
    # Unknown liquidation availability is not offered (JD-B-102): liq_* publish None without forceOrder.
    assert 'liq_total_5m' not in offered


def test_liquidation_keys_need_explicit_availability():
    registry = Registry({'orderflow': Module(['liq_total_5m', 'delta_5m'])})
    unknown = build_allowed_catalog_from_registry(registry, ['orderflow'])
    assert 'liq_total_5m' not in names(unknown)
    assert 'delta_5m' in names(unknown)
    absent = build_allowed_catalog_from_registry(registry, ['orderflow'], has_liquidation_data=False)
    assert 'liq_total_5m' not in names(absent)
    present = build_allowed_catalog_from_registry(registry, ['orderflow'], has_liquidation_data=True)
    assert 'liq_total_5m' in names(present)
    # Verified availability: no "unverified" warning for that family.
    assert 'disponibilidad no verificada' not in serialize_catalog_for_prompt(
        present, verified_data_prefixes=('liq_',)).lower()


def test_unverified_warning_covers_every_offered_data_dependent_family_only():
    from backend.api import generator_routes as routes
    from backend.generator.llm_designer.indicator_catalog import DATA_DEPENDENT_PREFIXES
    assert set(DATA_DEPENDENT_PREFIXES) == set(routes._DATA_DEPENDENT_FAMILIES)
    net = {'general': [{'name': 'net_long_short_ratio_1h', 'type': 'float', 'description': ''}]}
    assert 'disponibilidad no verificada' in serialize_catalog_for_prompt(net).lower()
    plain = {'orderflow': [{'name': 'delta_5m', 'type': 'float', 'description': ''}]}
    assert 'disponibilidad no verificada' not in serialize_catalog_for_prompt(plain).lower()


def test_oi_warning_is_visible_without_liquidations():
    catalog = {'general': [{'name': 'oi_change_1h_pct', 'type': 'float', 'description': ''}]}
    assert 'disponibilidad no verificada' in serialize_catalog_for_prompt(catalog).lower()


def test_existing_auto_and_non_depth_catalog_behavior_preserved():
    from backend.generator.combinator import _is_required_available
    from backend.generator.models import CombinatorConfig
    entry = {'name': 'delta_current', 'module': 'orderflow', 'direction': 'BOTH', 'timeframes': [None], 'available_in': ['precise']}
    assert _is_required_available(entry, CombinatorConfig(), 'LONG')
    catalog = build_allowed_catalog_from_registry(Registry({'general': Module(['volume_5m'])}), ['general'], use_nautilus=False)
    assert 'volume_5m' in names(catalog)


@pytest.mark.parametrize('use_nautilus', [True, False])
def test_resumed_catalog_view_refilters_without_rewriting_audit_snapshot(use_nautilus):
    from copy import deepcopy
    from backend.generator.llm_designer.prompt_builder import PromptBuilder

    original = {'allowed_catalog': {'general': [
        {'name': 'volume_5m', 'module': 'general'},
        {'name': 'dom_imbalance_pct', 'module': 'general'},
        {'name': 'changepoint_prob_1D', 'module': 'orderflow'},
    ]}}
    builder = object.__new__(PromptBuilder)
    builder._run = SimpleNamespace(catalog_snapshot=deepcopy(original))
    builder._use_nautilus = use_nautilus
    offered = names(builder._get_allowed_catalog())
    assert offered == ({'volume_5m'} if use_nautilus else {
        'volume_5m', 'dom_imbalance_pct', 'changepoint_prob_1D'})
    assert builder._run.catalog_snapshot == original
