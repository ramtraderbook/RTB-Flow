import hashlib
import json
import re
from dataclasses import asdict

import pytest

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.llm_designer.prompt_builder import PromptBuilder, _load_template
from backend.generator.models import LLMRunConfig
from backend.tests.generator.test_generator_features_api import client_storage, reconstructed


def builder(enabled=False, **kwargs):
    obj = object.__new__(PromptBuilder)
    obj._run = LLMRunConfig(run_id='test', **kwargs)
    obj._cfg = DesignerConfig(features=GeneratorFeatures.from_mapping({'system_prompt_v2_v1': enabled}))
    obj._system_tpl = _load_template('system_prompt.txt')
    return obj


def test_off_golden():
    text = builder()._build_system_prompt()
    assert hashlib.sha256(text.encode()).hexdigest() == 'e61edc3b273ebc22325de7eb914d63faf8b4d7d28a886b7afe420f0fdd34f6a5'


def test_on_is_neutral_and_run_bound():
    text = builder(True, taker_fee=0.0004, maker_fee=0.0001, slippage_pct=0.02,
                   exit_constraints={'sl_range': [1.2, 1.7], 'tp1_close_range': [30, 60]})._build_system_prompt()
    for forbidden in ('edge real', 'PF 1.20', 'Replicá EXACTAMENTE', 'NUNCA usar 50', '+$'):
        assert forbidden not in text
    assert not re.search(r'PF\s*[<>=]?\s*\d|WR\s*\d', text)
    assert '1.2% – 1.7%' in text and '30' in text and '60' in text
    assert '0.04%' in text and '0.01%' in text and '0.12%' in text


def test_preserves_headings_except_intentionally_renamed():
    old = re.findall(r'^#{2,3} .+$', _load_template('system_prompt.txt'), re.M)
    new = re.findall(r'^#{2,3} .+$', builder(True)._build_system_prompt(), re.M)
    renamed = {
        '## Esquema exit_config (VALIDADO — replicar EXACTAMENTE)': '## Esquema exit_config (sintaxis)',
        '### 🚫 Anti-patrones observados (required → PF < 0.80)': '### 🚫 Anti-patrones de frecuencia',
        '## Dimensionado de SL / TP / max_hold (CRÍTICO — la mayoría de las estrategias mueren por mal sizing)': '## Dimensionado de SL / TP / max_hold',
    }
    for heading in old:
        assert renamed.get(heading, heading) in new


def test_default_round_trip_is_derived():
    default = builder(True)._build_system_prompt()
    changed = builder(True, taker_fee=0.0004, slippage_pct=0.02)._build_system_prompt()
    assert '0.13%' in default
    assert '0.12%' in changed
    assert '0.13%' not in changed


def test_only_dynamic_blocks_change():
    base = builder(True, exit_constraints={'sl_range': [1, 2]})._build_system_prompt()
    costs = builder(True, exit_constraints={'sl_range': [1, 2]}, taker_fee=0.0004, slippage_pct=0.02)._build_system_prompt()
    ranges = builder(True, exit_constraints={'sl_range': [3, 4]})._build_system_prompt()
    def strip_block(text, name):
        return re.sub(rf'<!-- {name} BEGIN -->.*?<!-- {name} END -->', '', text, flags=re.S)
    assert strip_block(base, 'COSTS') == strip_block(costs, 'COSTS')
    assert strip_block(base, 'RANGES') == strip_block(ranges, 'RANGES')
    assert base != costs and base != ranges


@pytest.mark.asyncio
async def test_classic_persists_and_worker_reconstructs_flag(client_storage, monkeypatch):
    client, storage = client_storage
    response = await client.post('/api/generator/llm/runs', json={
        'strategy_brief': 'Order-flow scalping',
        'generator_features': {'system_prompt_v2_v1': True},
        'run_config': {'indicator_filters': {'modules': ['general']}},
    })
    assert response.status_code == 200, response.text
    detail = await storage.get_run_detail(response.json()['run_id'])
    assert detail['config']['designer']['features']['system_prompt_v2_v1'] is True
    assert (await reconstructed(json.dumps(detail['config']), monkeypatch)).features.system_prompt_v2_v1


def test_milestone_refuses_classic_feature():
    from backend.api.generator_routes import MilestoneRunBody
    from pydantic import ValidationError
    with pytest.raises(ValidationError, match='generator_features'):
        MilestoneRunBody.model_validate({'strategy_brief': 'Order-flow scalping',
                                         'generator_features': {'structured_strategy_draft_v1': True}})


def test_feedback_v2_uses_operator_tp_range_and_off_preserves_old_text():
    metrics = {'total_trades': 20, 'by_exit_reason': {'stop_loss': {'count': 8}, 'take_profit_1': {'count': 1, 'win_rate': 100}}}
    on = builder(True, exit_constraints={'tp1_range': [1, 1.5]})._format_metrics(metrics)
    assert 'por debajo de 2.0' not in on and 'El edge existe' not in on
    assert '1.5' in on
    off = builder(False)._format_metrics(metrics)
    assert 'NO bajes `tp1_rr` por debajo de 2.0: acercar TP1 suele destruir el edge neto después de fees.' in off
    assert 'El edge existe — los triggers son selectivos pero el SL los mata antes. NO bajes `tp1_rr` por debajo de 2.0;' in off


def test_feature_mapping_and_serialization():
    f = GeneratorFeatures.from_mapping({'system_prompt_v2_v1': True})
    assert asdict(f)['system_prompt_v2_v1'] is True
    with pytest.raises(ValueError):
        GeneratorFeatures.from_mapping({'system_prompt_v2_v1': 1})


def test_v2_sl_and_timeout_feedback_follow_operator_bands():
    prompt = builder(True, exit_constraints={"sl_range": [0.3, 0.5], "max_hold_range": [7200, 9000]})
    feedback = prompt._format_metrics({
        "total_trades": 10,
        "by_exit_reason": {"stop_loss": {"count": 8, "win_rate": 0}, "take_profit_1": {"count": 1, "win_rate": 100},
                           "max_hold_time": {"count": 0}},
    })
    assert "0.4→0.7%" not in feedback and "[0.3, 0.5]" in feedback
    timeouts = prompt._format_metrics({"total_trades": 10, "by_exit_reason": {"max_hold_time": {"count": 8}}})
    assert "probar 2×" not in timeouts and "[7200, 9000]" in timeouts


def test_off_sl_and_timeout_feedback_unchanged():
    prompt = builder(False)
    feedback = prompt._format_metrics({
        "total_trades": 10,
        "by_exit_reason": {"stop_loss": {"count": 8, "win_rate": 0}, "take_profit_1": {"count": 1, "win_rate": 100}},
    })
    assert "(ej: 0.4→0.7%)" in feedback
    timeouts = prompt._format_metrics({"total_trades": 10, "by_exit_reason": {"max_hold_time": {"count": 8}}})
    assert "probar 2×: 7200→14400" in timeouts


def test_v2_first_request_does_not_invent_an_sl_band():
    on = builder(True, exit_constraints={"max_hold_range": [7200, 9000]})
    assert "0.3% y 0.8%" not in on._format_sl_range()
    off = builder(False, exit_constraints={"max_hold_range": [7200, 9000]})
    assert off._format_sl_range() == "0.3% y 0.8%"
