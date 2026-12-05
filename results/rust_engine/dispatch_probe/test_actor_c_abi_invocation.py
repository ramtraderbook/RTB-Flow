"""Static source contracts only: no compiled bridge or pointer is exercised."""
from pathlib import Path

SOURCE = Path(__file__).with_name('src') / 'actor_c_abi_invocation.rs'


def test_private_boundary_and_abi():
    s = SOURCE.read_text(encoding='utf-8')
    for token in ('unsafe fn invoke_one', 'preverified', 'live recipient', 'PyCapsule_GetPointer',
                  'int (PyObject *, PyObject *, TradeSlotCallback, void *, int)\\0',
                  'extern "C" fn', 'c_int', 'c_void', 'PyObject'):
        assert token in s
    assert '#[pyfunction]' not in s and '#[pymethods]' not in s
    assert 'PyModule::import' not in s
    assert 'transmute(pointer)' in s
    assert s.index('resolve(module)') < s.index('PyCapsule_GetPointer') < s.index('function(actor.as_ptr()')
    assert s.count('function(actor.as_ptr()') == 1
    assert 'capsule.as_ptr()' in s and 'tick.as_ptr()' in s


def test_frame_error_and_non_retry_contract():
    s = SOURCE.read_text(encoding='utf-8')
    for token in ('resolve(module).map_err(Failure::Python)?', 'Unavailable', 'slot.take()', 'expected_tick',
                  'catch_unwind', 'PyErr_Occurred', 'PyErr::fetch', '.restore(py)',
                  'NoCallback', 'Malformed', 'single synchronous', 'no fallback'):
        assert token in s
    assert '(0, None) if !frame.callback_failed' in s
    assert '(-1, Some(error)) => Err(Failure::Python(error))' in s
    assert '(status, error) => Err(Failure::Malformed' in s
    assert s.index('catch_unwind(AssertUnwindSafe') < s.index('frame.slot.take()')
    assert 'tick == frame.expected_tick && !frame.called' in s


def test_panic_and_null_boundary_are_structurally_contained():
    s = SOURCE.read_text(encoding='utf-8')
    trampoline = s[s.index('unsafe extern "C" fn trampoline'):s.index('/// The unsafe caller')]
    catch = trampoline.index('catch_unwind(AssertUnwindSafe(|| {')
    null = trampoline.index('ctx.is_null()', catch)
    deref = trampoline.index('&mut *ctx.cast', catch)
    take = trampoline.index('frame.slot.take()', deref)
    call = trampoline.index('Some(slot) => slot()', take)
    restore = trampoline.index('error.restore(py)', call)
    tail = trampoline.index('Err(payload) =>', restore)
    assert catch < null < deref < take < call < restore < tail
    failure_tail = trampoline[tail:]
    assert 'if !ctx.is_null()' in failure_tail
    assert 'callback_failed = true' in failure_tail
    assert 'std::mem::forget(payload)' in failure_tail
    assert 'ffi::PyErr_SetString(ffi::PyExc_RuntimeError' in failure_tail
    assert 'PyRuntimeError::new_err' not in failure_tail
    assert 'b"Rust trade slot panicked\\0"' in s
    assert 'panic=abort' in s and 'OOM' in s
