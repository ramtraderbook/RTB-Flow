import pytest

from backend.generator.indicator_warmup import MAX_BOUNDED_FRESH_WARMUP_DAYS, required_warmup_days
from backend.generator.nautilus_indicator_gate import find_unsupported_nautilus_indicators, build_unsupported_error_message
from backend.generator.llm_designer.indicator_catalog import filter_catalog_by_warmup


def test_technical_warmup_and_unknown():
    assert MAX_BOUNDED_FRESH_WARMUP_DAYS == 21
    assert required_warmup_days('macd_4h') == 13
    assert required_warmup_days('macd_1D') == 78
    assert required_warmup_days('adx_1D') == 84
    assert required_warmup_days('ema_1D_50') == 150
    assert required_warmup_days('atr_5m') < 21
    assert required_warmup_days('unknown_1D') is None
    assert required_warmup_days('changepoint_prob_4h') == pytest.approx(250 / 6)


@pytest.mark.parametrize('tf', ['5m', '15m', '1h', '4h', '1D'])
def test_all_technical_keys_have_known_windows(tf):
    names = [f'{p}_{tf}' for p in ('atr', 'rsi', 'roc', 'macd', 'macd_signal', 'macd_hist', 'macd_cross', 'stoch_cross', 'ema_20_50_cross', 'dmi_plus', 'dmi_minus', 'adx')]
    names += [f'{p}_{tf}_{s}' for p, suffixes in {'bb': ('upper', 'middle', 'lower', 'width', 'pctb'), 'donchian': ('upper', 'middle', 'lower'), 'keltner': ('upper', 'middle', 'lower'), 'stoch': ('k', 'd'), 'ema': ('20', '50', '200'), 'sma': ('50',), 'wma': ('20',)}.items() for s in suffixes]
    assert len(names) == 30
    assert all(required_warmup_days(name) is not None for name in names)


def test_opt_in_gate_and_catalog():
    yaml = 'required_conditions:\n  - module: technical\n    indicator: ema_1D_20\n'
    assert find_unsupported_nautilus_indicators(yaml) == []
    issues = find_unsupported_nautilus_indicators(yaml, max_warmup_days=21)
    assert issues
    message = build_unsupported_error_message(issues, max_warmup_days=21)
    assert 'ema_1D_20' in message and '60' in message and '21' in message
    catalog = {'technical': [{'name': 'ema_1D_20'}, {'name': 'macd_4h'}, {'name': 'unknown_1D'}]}
    assert filter_catalog_by_warmup(catalog) == catalog
    assert [x['name'] for x in filter_catalog_by_warmup(catalog, max_warmup_days=21)['technical']] == ['macd_4h', 'unknown_1D']


@pytest.mark.parametrize('key', ['take_profit', 'take_profit_2'])
def test_nested_take_profit_is_subject_to_warmup_guard(key):
    yaml = f'exit_config:\n  {key}:\n    indicator: ema_4h_50\n'
    assert find_unsupported_nautilus_indicators(yaml, max_warmup_days=21) == ['.ema_4h_50']


def test_nested_stop_loss_is_subject_to_warmup_guard():
    yaml = '''exit_config:
  stop_loss:
    type: below_indicator
    indicator: ema_4h_50
'''
    assert find_unsupported_nautilus_indicators(yaml, max_warmup_days=21) == ['.ema_4h_50']
