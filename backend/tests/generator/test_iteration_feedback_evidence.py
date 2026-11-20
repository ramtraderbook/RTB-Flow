from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig


def builder():
    return PromptBuilder(LLMRunConfig(run_id='test', direction='LONG', catalog_snapshot={'allowed_catalog': {'general': []}}), DesignerConfig())


def test_pass_feedback_is_screening_not_approval():
    result = IterationResult(iteration=1, outcome=IterationOutcome.PASS, passed=True, strategy_name='x')
    text = builder()._build_iterate_user_prompt(2, result)
    assert 'APROBADA' not in text and 'pasó todos los filtros' not in text
    assert all(word in text for word in ('Cribado', 'aproximad', 'Replay', '5m', 'NUEVA'))


def test_financial_rejection_keeps_failures():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS, filter_failures=['PF low', 'WR low'])
    text = builder()._build_iterate_user_prompt(2, result)
    assert all(word in text for word in ('prefiltro', 'Cribado', 'PF low', 'WR low'))


def test_validation_feedback_preserved():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE, error_msg='bad yaml')
    assert '❌ YAML inválido' in builder()._build_iterate_user_prompt(2, result)


def test_nonfinancial_screening_failure_is_not_called_financial():
    for failure in (
        "screening_activity_min_trades(observed=1,required=10,window_days=10)",
        "screening_coverage_ppm",
    ):
        result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS, filter_failures=[failure])
        text = builder()._build_iterate_user_prompt(2, result)
        assert failure in text
        assert "Descartada por el prefiltro financiero" not in text
        assert "gate no financiero" in text


def test_financial_marker_keeps_financial_header():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS,
                             filter_failures=["screening_activity_min_trades(observed=1,required=10,window_days=10)",
                                              "screening_financial_prefilter(approximate)"])
    assert "Descartada por el prefiltro financiero aproximado" in builder()._build_iterate_user_prompt(2, result)


def test_integrity_only_rejection_does_not_blame_financial_prefilter():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS,
                             filter_failures=["eval_not_clean(eval_errors=1,dropped_values=0)",
                                              "result_class_unreliable", "screening_eval_clean"])
    text = builder()._build_iterate_user_prompt(2, result)
    assert "eval_not_clean" in text
    assert "Descartada por el prefiltro financiero" not in text
    assert "gate no financiero" in text


def test_plain_fitness_failures_keep_financial_header():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS, filter_failures=["PF 0.80 < 1.0"])
    assert "Descartada por el prefiltro financiero aproximado" in builder()._build_iterate_user_prompt(2, result)


def test_config_rejection_does_not_blame_financial_prefilter():
    for failure in ("INVALID_CONFIG: allowed_market_modes must not be empty", "NAUTILUS_UNSUPPORTED: lthttf_x"):
        result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS, filter_failures=[failure])
        text = builder()._build_iterate_user_prompt(2, result)
        assert failure in text
        assert "Descartada por el prefiltro financiero" not in text


def _dated_builder():
    return PromptBuilder(LLMRunConfig(run_id='test', direction='LONG', date_from='2026-07-25', date_to='2026-08-05',
                                      catalog_snapshot={'allowed_catalog': {'general': []}}), DesignerConfig())


def test_score_line_only_when_cribado_evaluated():
    invalid = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE, error_msg='bad yaml')
    assert 'Score aproximado de Cribado' not in builder()._build_iterate_user_prompt(2, invalid)
    rejected = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS,
                               filter_failures=['PF 0.34 < 1.0', 'screening_financial_prefilter(approximate)'])
    assert 'Score aproximado de Cribado' in builder()._build_iterate_user_prompt(2, rejected)


def test_frequency_guidance_uses_screening_entry_signals_not_zero():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS,
                             filter_failures=['PF 0.34 < 1.0', 'screening_financial_prefilter(approximate)'],
                             backtest_metrics={'eligible': True, 'eval_clean': True, 'entry_signal_count': 41})
    text = _dated_builder()._build_iterate_user_prompt(2, result)
    assert 'POCOS TRADES (0' not in text
    assert '41 en 12d' in text


def test_frequency_guidance_skipped_without_any_count():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS,
                             filter_failures=['PF 0.34 < 1.0', 'screening_financial_prefilter(approximate)'],
                             backtest_metrics={'eligible': True})
    text = _dated_builder()._build_iterate_user_prompt(2, result)
    assert 'POCOS TRADES' not in text and 'DEMASIADOS TRADES' not in text and 'Frecuencia razonable' not in text


def test_screening_frequency_uses_inclusive_window():
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS,
                             filter_failures=["PF 0.34 < 1.0", "screening_financial_prefilter(approximate)"],
                             backtest_metrics={"entry_signal_count": 89})
    text = _dated_builder()._build_iterate_user_prompt(2, result)
    assert "89 en 12d" in text
    assert "DEMASIADOS TRADES" not in text


def test_activity_rejection_does_not_blame_setup_quality():
    failure = "screening_activity_min_trades(observed=11,required=12,window_days=12)"
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_FITNESS, filter_failures=[failure],
                             backtest_metrics={"entry_signal_count": 11})
    text = _dated_builder()._build_iterate_user_prompt(2, result)
    assert failure in text
    assert "El problema es la calidad del setup" not in text
