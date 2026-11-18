"""Characterize the runtime catalog and strict-validation inputs separately."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig
from backend.signals.strategy_validator import validate_strategy_dict_strict


class _Module:
    def __init__(self):
        self.indicators = {
            'volume_5m': SimpleNamespace(value=1.0),
            'funding_rate': SimpleNamespace(value=0.01),
            'volume_15m': SimpleNamespace(value=2.0),
        }

    def get_all_indicators(self):
        return self.indicators

    def get_indicator(self, name):
        return self.indicators.get(name)

    def get_metadata(self):
        return {
            'volume_5m': {'description': 'first volume'},
            'volume_15m': {'description': 'second volume'},
        }


class _Registry:
    def __init__(self):
        self.module = _Module()

    def get_module(self, name):
        return self.module if name == 'general' else None


def _strategy(indicator):
    return {
        'name': 'catalog_probe',
        'direction': 'LONG',
        'required_conditions': [
            {'module': 'general', 'indicator': indicator, 'operator': '>', 'value': 0},
        ],
        'exit_config': {'stop_loss': {'type': 'pct_from_entry', 'value': 0.4}},
    }


def test_prompt_snapshot_is_filtered_but_strict_validation_reads_full_registry():
    registry = _Registry()
    run = LLMRunConfig(
        run_id='catalog_probe', strategy_brief='probe',
        indicator_filters={'modules': ['general']}, backtest_mode='precise',
    )
    PromptBuilder(run, DesignerConfig(), indicator_registry=registry, use_nautilus=True)
    entries = run.catalog_snapshot['allowed_catalog']['general']
    volumes = [entry for entry in entries if entry['name'] in {'volume_5m', 'volume_15m'}]
    assert volumes == [
        {'name': 'volume_5m', 'module': 'general', 'type': 'float', 'description': 'first volume'},
        {'name': 'volume_15m', 'module': 'general', 'type': 'float', 'description': 'second volume'},
    ]
    assert 'funding_rate' not in [entry['name'] for entry in entries]
    assert validate_strategy_dict_strict(_strategy('funding_rate'), ['general'], registry) == []
    assert validate_strategy_dict_strict(_strategy('volume_5m'), ['general'], registry) == []
    assert validate_strategy_dict_strict(_strategy('not_in_registry_probe'), ['general'], registry) == [
        "required_conditions[0].indicator='not_in_registry_probe' no existe en el módulo 'general' del registry"
    ]


@pytest.mark.asyncio
async def test_initial_and_retry_share_validation_and_retry_rolls_back(tmp_path, monkeypatch):
    from backend.generator.llm_designer.hypothesis_planner import PlannerResult
    from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator
    import backend.generator.llm_designer.iterator as module
    import backend.signals.strategy_validator as validator

    iterator, provider, _, storage = setup_iterator(False, 'off', PlannerResult())
    iterator._indicator_registry = _Registry()
    original = _strategy('volume_5m')
    retry = _strategy('not_in_registry_probe')
    retry['name'] = 'retry'
    parses = [SimpleNamespace(success=True, yaml_dict=original, yaml_content='original content',
                              yaml_raw='original raw', reasoning='', audit_blob=''),
              SimpleNamespace(success=True, yaml_dict=retry, yaml_content='retry content',
                              yaml_raw='retry raw', reasoning='', audit_blob='')]
    iterator._parser.parse = MagicMock(side_effect=parses)
    iterator._get_semantic_catalog = MagicMock(return_value={'volume_5m': {}})
    monkeypatch.setattr(validator, 'autocorrect_modules_from_catalog', lambda data: ([], []))
    issue = SimpleNamespace(rule_id='R02', message='bad', offending_indicators=[], details={})
    monkeypatch.setattr(module, 'validate_strategy_for_archetype',
                        lambda **kwargs: SimpleNamespace(is_valid=False, errors=[issue]))
    seam = MagicMock(wraps=iterator._validate_strategy)
    iterator._validate_strategy = seam
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert seam.call_count == 2
    assert result.outcome.value == 'fail_validate'
    assert result.strategy_name == 'catalog_probe'
    assert result.yaml_content == 'original content'
    assert result.yaml_raw == 'original raw'
    assert provider.generate.await_count == 2
    assert storage.save_rejected_strategy.await_count == 1


def test_validation_seam_preserves_registry_catalog_and_missing_catalog(monkeypatch):
    from backend.generator.llm_designer.hypothesis_planner import PlannerResult
    from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator
    import backend.generator.llm_designer.iterator as module
    import backend.signals.strategy_validator as validator

    iterator, _, _, _ = setup_iterator(False, 'off', PlannerResult())
    registry = _Registry()
    iterator._indicator_registry = registry
    iterator._use_nautilus = False
    strict = MagicMock(return_value=['registry error'])
    monkeypatch.setattr(module, 'validate_strategy_dict_strict', strict)
    monkeypatch.setattr(validator, 'validate_strategy_dict_strict', strict)
    for retry in (False, True):
        assert iterator._validate_strategy(_strategy('volume_5m'), retry=retry) == ['registry error']
    assert strict.call_count == 2
    assert strict.call_args.kwargs == {'allowed_modules': ['general'], 'indicator_registry': registry,
                                        'use_nautilus': iterator._use_nautilus}
    iterator._indicator_registry = None
    catalog = {'volume_5m': {}}
    iterator._get_semantic_catalog = MagicMock(return_value=catalog)
    catalog_validator = MagicMock(return_value=['catalog error'])
    monkeypatch.setattr(module, 'validate_strategy_dict_with_catalog', catalog_validator)
    for retry in (False, True):
        assert iterator._validate_strategy(_strategy('volume_5m'), retry=retry) == ['catalog error']
    assert catalog_validator.call_args.kwargs == {'allowed_names': {'volume_5m'}, 'catalog': catalog}
    iterator._get_semantic_catalog.return_value = {}
    structural = MagicMock(return_value=['structural error'])
    monkeypatch.setattr(module, 'validate_strategy_dict', structural)
    assert iterator._validate_strategy({}, retry=False) == ['structural error']
    assert iterator._validate_strategy({}, retry=True) == []
    structural.assert_called_once_with({})
