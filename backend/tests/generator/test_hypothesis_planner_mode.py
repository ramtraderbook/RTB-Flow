import pytest
from pydantic import ValidationError

from backend.generator.llm_designer.models import DesignerConfig
from backend.api.generator_routes import LLMRunBody, _build_designer_config


def test_designer_planner_mode_defaults_and_validation():
    assert DesignerConfig().planner_mode == 'off'
    assert DesignerConfig(planner_mode='separate').planner_mode == 'separate'
    assert DesignerConfig(planner_mode='embedded').planner_mode == 'embedded'
    with pytest.raises(ValueError, match='planner_mode'):
        DesignerConfig(planner_mode='unknown')


def test_api_planner_mode_validation_and_mapping():
    body = LLMRunBody(strategy_brief='scalp', designer={'planner_mode': 'separate'}, generator_features={'hypothesis_planner_v1': True})
    assert _build_designer_config(body).planner_mode == 'separate'
    # embedded without both flags and unknown values are rejected.
    for value in ('embedded', 'unknown'):
        with pytest.raises(ValidationError):
            LLMRunBody(strategy_brief='scalp', designer={'planner_mode': value})
