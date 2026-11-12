"""S7/S15: valid Cribado rejections don't stop the run; budget must be finite and positive."""
import pytest
from pydantic import ValidationError

from backend.api.generator_routes import LLMDesignerConfigBody
from backend.generator.llm_designer.iterator import counts_toward_consecutive_failures
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult


@pytest.mark.parametrize('outcome,transient,expected', [
    (IterationOutcome.FAIL_PARSE, False, True),
    (IterationOutcome.FAIL_VALIDATE, False, True),
    (IterationOutcome.FAIL_BACKTEST, False, True),
    # Backtest ran fine; the screening gates or fitness filters rejected it.
    (IterationOutcome.FAIL_FITNESS, False, False),
    (IterationOutcome.PASS, False, False),
    (IterationOutcome.SKIPPED, False, False),
    (IterationOutcome.FAIL_PROVIDER, True, False),
])
def test_only_broken_output_counts_toward_consecutive_failures(outcome, transient, expected):
    result = IterationResult(iteration=1, outcome=outcome, passed=outcome == IterationOutcome.PASS,
                             transient_provider_error=transient)
    assert counts_toward_consecutive_failures(result) is expected


def test_backend_default_consecutive_failures_matches_the_web_default():
    assert LLMDesignerConfigBody().max_consecutive_failures == 12
    assert DesignerConfig().max_failures == 12


@pytest.mark.parametrize('budget', [0, -1.0, float('nan'), float('inf')])
def test_budget_must_be_finite_and_positive(budget):
    with pytest.raises(ValidationError):
        LLMDesignerConfigBody(max_budget_usd=budget)


def test_any_positive_budget_is_accepted_without_a_global_cap():
    assert LLMDesignerConfigBody(max_budget_usd=500.0).max_budget_usd == 500.0
    assert LLMDesignerConfigBody().max_budget_usd == 1.0
