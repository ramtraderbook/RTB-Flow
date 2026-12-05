"""Source-contract checks only; these do not compile or exercise Rust."""
from pathlib import Path

import nautilus_trader
import nautilus_trader.common.actor as actor

SOURCE = Path(__file__).with_name('src') / 'actor_c_abi_resolver.rs'


def test_stock_wheel_has_no_actor_c_api_mapping():
    assert nautilus_trader.__version__ == '1.231.0'
    assert '__pyx_capi__' not in vars(actor)


def test_resolver_source_contract():
    source = SOURCE.read_text(encoding='utf-8')
    assert 'experimental_trade_c_abi' in source
    assert 'int (PyObject *, PyObject *, TradeSlotCallback, void *, int)\\0' in source
    assert 'PyCapsule_IsValid' in source
    assert 'module.dict()' in source
    assert '.get_item(' in source
    assert 'cast_exact::<PyDict>()' in source
    assert 'cast_exact::<PyCapsule>()' in source
    assert 'PyResult<Option<Bound<' in source
    assert 'PyCapsule_GetPointer' not in source
    assert 'transmute' not in source
    assert '.getattr(' not in source
    assert 'PyModule::import' not in source


def test_exact_string_keys_checked_before_each_lookup():
    source = SOURCE.read_text(encoding='utf-8')
    assert 'PyString' in source
    assert 'fn require_exact_string_keys' in source
    helper = source.split('fn require_exact_string_keys', 1)[1].split('pub fn resolve', 1)[0]
    assert '.iter()' in helper
    assert 'cast_exact::<PyString>()' in helper
    assert 'PyTypeError' in helper
    resolver = source.split('pub fn resolve', 1)[1]
    assert resolver.index('require_exact_string_keys(&module_dict)?') < resolver.index('module_dict.get_item(MAPPING)?')
    assert resolver.index('require_exact_string_keys(mapping)?') < resolver.index('mapping.get_item(SYMBOL)?')
    assert 'cast_exact::<PyDict>()' in resolver
    assert '.getattr(' not in helper
