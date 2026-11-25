"""S1: milestone accepts the v2 system prompt flag (the A/B winner) and nothing else."""
import pytest
from pydantic import ValidationError

from backend.api.generator_routes import MilestoneRunBody


def _body(**extra):
    return {"strategy_brief": "Busco continuacion alcista", **extra}


def test_milestone_accepts_only_the_v2_prompt_feature():
    body = MilestoneRunBody.model_validate(_body(generator_features={"system_prompt_v2_v1": True}))
    assert body.generator_features == {"system_prompt_v2_v1": True}


@pytest.mark.parametrize("feature", ["hypothesis_planner_v1", "hypothesis_critic_v1", "exploration_progress_v1"])
def test_milestone_rejects_classic_only_features(feature):
    with pytest.raises(ValidationError, match="classic"):
        MilestoneRunBody.model_validate(_body(generator_features={feature: True}))


def test_milestone_rejects_unknown_or_non_bool_features():
    with pytest.raises(ValidationError):
        MilestoneRunBody.model_validate(_body(generator_features={"system_prompt_v2_v1": "yes"}))
    with pytest.raises(ValidationError):
        MilestoneRunBody.model_validate(_body(generator_features={"nope": True}))


def test_milestone_without_features_keeps_the_legacy_body():
    body = MilestoneRunBody.model_validate(_body())
    assert body.generator_features is None


def test_v2_flag_reaches_the_milestone_designer_config():
    from backend.api import generator_routes as routes
    from backend.generator.llm_designer.models import DesignerConfig  # noqa: F401
    body = MilestoneRunBody.model_validate(_body(generator_features={"system_prompt_v2_v1": True}))
    config = routes._build_designer_config(body)
    assert config.features.system_prompt_v2_v1 is True
