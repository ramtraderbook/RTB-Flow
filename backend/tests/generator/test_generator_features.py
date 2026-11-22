from dataclasses import FrozenInstanceError, fields

import pytest

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.models import DesignerConfig


def test_defaults_and_config_are_independent():
    names = {f.name for f in fields(GeneratorFeatures)}
    assert names == {'exploration_progress_v1', 'memory_evidence_tiers_v1',
                     'hypothesis_planner_v1', 'structured_strategy_draft_v1',
                     'hypothesis_critic_v1', 'research_record_v1',
                     'quality_dashboard_v1', 'unified_cli_v1', 'system_prompt_v2_v1'}
    assert not any(vars(GeneratorFeatures()).values())
    assert DesignerConfig().features == GeneratorFeatures()
    assert DesignerConfig().features is not DesignerConfig().features
    with pytest.raises(FrozenInstanceError):
        GeneratorFeatures().exploration_progress_v1 = True


def test_from_mapping_validates_keys_and_exact_bools():
    assert GeneratorFeatures.from_mapping({'exploration_progress_v1': True}).exploration_progress_v1
    for mapping, key in [({'not_a_flag': False}, 'not_a_flag'),
                         ({'quality_dashboard_v1': 1}, 'quality_dashboard_v1'),
                         ({'unified_cli_v1': None}, 'unified_cli_v1')]:
        with pytest.raises(ValueError, match=key):
            GeneratorFeatures.from_mapping(mapping)
