"""Operator exit bands gate generated strategies before screening."""
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from backend.generator.llm_designer.exit_bounds import validate_generated_exit_bounds
from backend.generator.llm_designer.hypothesis_planner import PlannerResult
from backend.generator.llm_designer.models import IterationOutcome
from backend.generator.models import default_llm_exit_constraints
from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator


def strategy():
    return {"name": "bounds", "direction": "LONG", "primary_timeframe": "5m",
            "required_conditions": [{"module": "general", "indicator": "volume_5m",
                                     "operator": ">", "value": 1, "description": "volume"}],
            "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.4},
                            "tp1_rr": 2.5, "tp2_rr": 3.5, "tp1_close_pct": 100,
                            "max_hold_seconds": 14400, "trailing": {"enabled": False}}}


def test_default_example_and_inclusive_boundaries_are_pure():
    data = strategy()
    original = copy.deepcopy(data)
    constraints = default_llm_exit_constraints()
    assert validate_generated_exit_bounds(data, constraints) == []
    for i in (0, 1):
        d = copy.deepcopy(data)
        for field, band in (("tp1_rr", "tp1_range"), ("tp2_rr", "tp2_range"),
                            ("tp1_close_pct", "tp1_close_range"), ("max_hold_seconds", "max_hold_range")):
            d["exit_config"][field] = constraints[band][i]
        d["exit_config"]["stop_loss"]["value"] = constraints["sl_range"][i]
        d["exit_config"]["trailing_type"] = "breakeven"
        assert validate_generated_exit_bounds(d, constraints) == []
    assert data == original


@pytest.mark.parametrize("field,value,code", [
    ("stop_loss", {"type": "pct", "value": 2.0}, "EXIT_RANGE_SL"),
    ("stop_loss", {"type": "atr_multiple", "value": 1}, "EXIT_RANGE_SL_UNIT"),
    ("stop_loss", {"type": "below_indicator", "value": 1}, "EXIT_RANGE_SL_UNIT"),
    ("stop_loss", {"type": "none", "value": 1}, "EXIT_RANGE_SL_MISSING"),
    ("stop_loss", None, "EXIT_RANGE_SL_MISSING"),
    ("tp1_rr", 9, "EXIT_RANGE_TP1"), ("tp2_rr", 9, "EXIT_RANGE_TP2"),
    ("tp1_close_pct", 50, "EXIT_RANGE_TP1_CLOSE"),
    ("max_hold_seconds", 300, "EXIT_RANGE_MAX_HOLD"),
    ("trailing_type", "structure", "EXIT_RANGE_TRAILING"),
    ("tp1_rr", "bad", "EXIT_RANGE_TP1"),
    ("stop_loss", {"type": "pct", "value": "bad"}, "EXIT_RANGE_SL"),
])
def test_failures_identify_value_and_band(field, value, code):
    data = strategy()
    data["exit_config"].pop("trailing", None)
    data["exit_config"][field] = value
    failures = validate_generated_exit_bounds(data, default_llm_exit_constraints())
    failure = next(x for x in failures if x.startswith(code + ":"))
    assert field in failure and str(value if field != "stop_loss" else value.get("value") if value and "MISSING" not in code and "UNIT" not in code else value) in failure
    assert "permit" in failure or "rango" in failure


@pytest.mark.parametrize('value', [None, 'omitted'])
def test_loader_defaults_are_checked_without_mutation(value):
    data = strategy()
    for key in ('tp1_close_pct', 'max_hold_seconds'):
        if value == 'omitted':
            data['exit_config'].pop(key)
        else:
            data['exit_config'][key] = value
    original = copy.deepcopy(data)
    errors = validate_generated_exit_bounds(data, default_llm_exit_constraints())
    assert {e.split(':')[0] for e in errors} == {'EXIT_RANGE_TP1_CLOSE', 'EXIT_RANGE_MAX_HOLD'}
    assert data == original


def test_loader_integer_cast_is_checked():
    data = strategy()
    data['exit_config']['max_hold_seconds'] = 7200.9
    assert validate_generated_exit_bounds(data, {'max_hold_range': [7200.5, 8000]})[0].startswith('EXIT_RANGE_MAX_HOLD:')


@pytest.mark.parametrize('field,value,code', [('sl', '0.4', 'EXIT_RANGE_SL'), ('sl', True, 'EXIT_RANGE_SL'), ('tp1', '2.5', 'EXIT_RANGE_TP1'), ('tp1', None, 'EXIT_RANGE_TP1'), ('tp2', False, 'EXIT_RANGE_TP2')])
def test_non_numeric_exit_values_rejected(field, value, code):
    data = strategy()
    if field == 'sl':
        data['exit_config']['stop_loss']['value'] = value
    else:
        data['take_profit' if field == 'tp1' else 'take_profit_2'] = {'type': 'rr_ratio', 'value': value}
    assert any(e.startswith(code + ':') and 'tipo no numérico' in e for e in validate_generated_exit_bounds(data, default_llm_exit_constraints()))


@pytest.mark.parametrize('trailing', [{'enabled': True}, {'enabled': True, 'type': None}])
def test_enabled_trailing_requires_type(trailing):
    data = strategy()
    data['exit_config']['trailing'] = trailing
    assert any(e.startswith('EXIT_RANGE_TRAILING:') for e in validate_generated_exit_bounds(data, {'trailing_types': ['breakeven']}))


@pytest.mark.asyncio
async def test_exit_rejection_persists_both_columns(tmp_path):
    import json
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database
    db = Database(str(tmp_path / 'bounds.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator, provider, _, _ = setup_iterator(False, 'off', PlannerResult())
        iterator._storage = storage
        await storage.save_llm_run(iterator._run)
        data = strategy()
        data['exit_config']['tp1_rr'] = 9
        provider.generate.return_value = SimpleNamespace(content=yaml.safe_dump(data), reasoning='', latency_ms=1, finish_reason='', usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, estimated_cost_usd=0))
        iterator._validate_strategy = MagicMock(return_value=[])
        iterator._run_semantic_validation_with_retry = AsyncMock(side_effect=lambda **kw: (kw['yaml_dict'], kw['result'], False))
        with patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])):
            result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
        for table in ('llm_iterations', 'generator_strategies'):
            async with db._conn.execute(f'SELECT filter_failures FROM {table} WHERE run_id = ?', (iterator._run.run_id,)) as cursor:
                row = await cursor.fetchone()
            assert row and json.loads(row[0]) == result.filter_failures
        assert any(e.startswith('EXIT_RANGE_TP1:') for e in result.filter_failures)
        async with db._conn.execute('SELECT rejection_layer, accepted FROM llm_iterations WHERE run_id = ?', (iterator._run.run_id,)) as cursor:
            layer_row = await cursor.fetchone()
        assert layer_row == ('exit_bounds', 0)
    finally:
        await db.close()


def test_missing_band_keys_skip_and_disabled_trailing_passes():
    data = strategy()
    data["exit_config"]["stop_loss"] = {"type": "atr_multiple", "value": 2}
    data["exit_config"]["tp1_rr"] = 900
    assert validate_generated_exit_bounds(data, {}) == []
    data["exit_config"]["trailing"] = {"enabled": False, "type": "structure"}
    assert validate_generated_exit_bounds(data, {"trailing_types": ["breakeven"]}) == []


@pytest.mark.parametrize("top_sl,top_tp,expected_sl,expected_tp", [
    (None, None, 0.4, 2.5), ({}, {}, 0.4, 2.5),
    ({"type": "pct", "value": 1.2}, {"type": "rr_ratio", "value": 3.0}, 1.2, 3.0),
])
def test_loader_truthy_precedence(top_sl, top_tp, expected_sl, expected_tp):
    loader = pytest.importorskip("backend_nautilus.signals.strategy_loader")
    data = strategy()
    data["stop_loss"], data["take_profit"] = top_sl, top_tp
    loaded = loader.parse_strategy_dict(copy.deepcopy(data))
    assert (loaded.stop_loss.value, loaded.take_profit.value) == (expected_sl, expected_tp)
    assert validate_generated_exit_bounds(data, {"sl_range": [expected_sl, expected_sl],
                                                 "tp1_range": [expected_tp, expected_tp]}) == []


def test_top_level_tp_non_rr_rejected_and_second_tp_precedence():
    data = strategy()
    data["take_profit"] = {"type": "indicator_level", "value": 2.5}
    data["take_profit_2"] = {"type": "rr_ratio", "value": 8}
    errors = validate_generated_exit_bounds(data, default_llm_exit_constraints())
    assert any(e.startswith("EXIT_RANGE_TP1:") and "indicator_level" in e for e in errors)
    assert any(e.startswith("EXIT_RANGE_TP2:") and "8" in e for e in errors)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [True, False])
async def test_iteration_gates_final_yaml_before_screening(bad, tmp_path):
    iterator, provider, _, storage = setup_iterator(False, 'off', PlannerResult())
    data = strategy()
    if bad:
        data['exit_config'].update(tp1_rr=9, max_hold_seconds=100)
        data['exit_config']['stop_loss']['value'] = 2.0
    provider.generate.return_value = SimpleNamespace(content=yaml.safe_dump(data), reasoning='', latency_ms=1,
        finish_reason='', usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, estimated_cost_usd=0))
    iterator._validate_strategy = MagicMock(return_value=[])
    async def semantic(**kwargs):
        return kwargs['yaml_dict'], kwargs['result'], False
    iterator._run_semantic_validation_with_retry = semantic
    iterator._detect_fire_rate_antipatterns = MagicMock(return_value=[])
    iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], 'synthetic screening', None))
    storage.find_cross_run_match = AsyncMock(return_value=None)
    storage.upsert_llm_iteration_early = AsyncMock()
    with patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), \
         patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    if bad:
        assert result.outcome == IterationOutcome.FAIL_VALIDATE
        assert {e.split(':')[0] for e in result.filter_failures} >= {'EXIT_RANGE_SL', 'EXIT_RANGE_TP1', 'EXIT_RANGE_MAX_HOLD'}
        iterator._eval_via_nautilus_subprocess.assert_not_awaited()
        assert storage.save_rejected_strategy.await_args.kwargs['rejection_layer'] == 'exit_bounds'
    else:
        iterator._eval_via_nautilus_subprocess.assert_awaited_once()
        assert result.outcome == IterationOutcome.FAIL_BACKTEST


@pytest.mark.asyncio
async def test_structured_draft_out_of_band_rejected_before_screening(tmp_path):
    import json
    from dataclasses import replace

    iterator, provider, _, storage = setup_iterator(False, 'off', PlannerResult())
    iterator._cfg.features = replace(iterator._cfg.features, structured_strategy_draft_v1=True)
    from backend.generator.llm_designer.structured_adapter import GeneratorStructuredAdapter
    iterator._structured_adapter_instance = GeneratorStructuredAdapter({'general': ['volume_5m']})
    draft = strategy()
    draft['optional_min_required'] = 0
    draft['optional_conditions'] = []
    draft['exit_config']['stop_loss']['value'] = 2.0
    provider.generate.return_value = SimpleNamespace(content=json.dumps(draft), reasoning='', latency_ms=1,
        finish_reason='', usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, estimated_cost_usd=0))
    iterator._validate_strategy = MagicMock(return_value=[])
    iterator._run_semantic_validation_with_retry = AsyncMock(side_effect=lambda **kw: (kw['yaml_dict'], kw['result'], False))
    iterator._eval_via_nautilus_subprocess = AsyncMock()
    with patch('backend.generator.llm_designer.structured_adapter.validate_round_trip'), \
         patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])):
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert any(error.startswith('EXIT_RANGE_SL:') for error in result.filter_failures)
    assert storage.save_rejected_strategy.await_args.kwargs['rejection_layer'] == 'exit_bounds'
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()


@pytest.mark.asyncio
async def test_independent_run_bands_do_not_change_other_run_or_data_cache(tmp_path):
    first, provider_a, _, _ = setup_iterator(False, 'off', PlannerResult())
    second, provider_b, _, _ = setup_iterator(False, 'off', PlannerResult())
    first._run.exit_constraints = {'sl_range': [0.3, 0.5]}
    second._run.exit_constraints = {'sl_range': [0.6, 1.5]}
    data = strategy()
    text = yaml.safe_dump(data)
    cache = {'sentinel': object()}
    first._data_cache = cache
    first._data_cache_key = ('a', 'b', 'c')
    for iterator, provider in ((first, provider_a), (second, provider_b)):
        provider.generate.return_value = SimpleNamespace(content=text, reasoning='', latency_ms=1, finish_reason='',
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, estimated_cost_usd=0))
        iterator._validate_strategy = MagicMock(return_value=[])
        iterator._run_semantic_validation_with_retry = AsyncMock(side_effect=lambda **kw: (kw['yaml_dict'], kw['result'], False))
        iterator._detect_fire_rate_antipatterns = MagicMock(return_value=[])
        iterator._storage.find_cross_run_match = AsyncMock(return_value=None)
        iterator._storage.upsert_llm_iteration_early = AsyncMock()
        iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], 'synthetic screening', None))
    with patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), \
         patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
        accepted = await first._run_iteration(1, None, str(tmp_path), str(tmp_path))
        rejected = await second._run_iteration(1, None, str(tmp_path), str(tmp_path))
        accepted_again = await first._run_iteration(2, accepted, str(tmp_path), str(tmp_path))
    assert accepted.outcome == accepted_again.outcome == IterationOutcome.FAIL_BACKTEST
    assert rejected.outcome == IterationOutcome.FAIL_VALIDATE
    assert any(error.startswith('EXIT_RANGE_SL:') for error in rejected.filter_failures)
    assert first._eval_via_nautilus_subprocess.await_count == 2
    second._eval_via_nautilus_subprocess.assert_not_awaited()
    assert first._data_cache is cache and first._data_cache_key == ('a', 'b', 'c')


@pytest.mark.parametrize("field,value,band_key,band,code", [
    ("tp1_close_pct", "100", "tp1_close_range", [100, 100], "TP1_CLOSE"),
    ("tp1_close_pct", 101, "tp1_close_range", [100, 100], "TP1_CLOSE"),
    ("tp1_close_pct", True, "tp1_close_range", [1, 1], "TP1_CLOSE"),
    ("max_hold_seconds", "7200", "max_hold_range", [7200, 7200], "MAX_HOLD"),
])
def test_close_and_hold_reject_invalid_raw_values(field, value, band_key, band, code):
    data = strategy()
    data["exit_config"][field] = value
    failures = validate_generated_exit_bounds(data, {band_key: band})
    assert any(error.startswith(f"EXIT_RANGE_{code}:") for error in failures)


def test_implicit_structure_trailing_respects_operator_types():
    data = strategy()
    data["exit_config"]["trailing"] = {"enabled": True}
    assert not validate_generated_exit_bounds(data, {"trailing_types": ["structure"]})
    assert any(e.startswith("EXIT_RANGE_TRAILING:") for e in validate_generated_exit_bounds(data, {"trailing_types": ["breakeven"]}))


@pytest.mark.parametrize("close_pct, band", [(0, [0, 100]), (101, [100, 110])])
def test_operator_band_cannot_admit_invalid_tp1_close(close_pct, band):
    data = strategy()
    data["exit_config"]["tp1_close_pct"] = close_pct
    errors = validate_generated_exit_bounds(data, {"tp1_close_range": band})
    assert any(e.startswith("EXIT_RANGE_TP1_CLOSE:") for e in errors)
