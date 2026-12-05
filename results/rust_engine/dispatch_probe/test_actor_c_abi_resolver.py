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
