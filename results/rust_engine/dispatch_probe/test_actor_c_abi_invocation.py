"""Static source contracts only: no compiled bridge or pointer is exercised."""
from pathlib import Path

SOURCE = Path(__file__).with_name('src') / 'actor_c_abi_invocation.rs'


def test_private_boundary_and_abi():
    s = SOURCE.read_text(encoding='utf-8')
    for token in ('unsafe fn invoke_one', 'preverified', 'live recipient', 'PyCapsule_GetPointer',
                  'int (PyObject *, PyObject *, TradeSlotCallback, void *, int)\\0',
                  'extern "C" fn', 'c_int', 'c_void', 'PyObject'):
        assert token in s
    assert '#[pyfunction]' not in s
    assert '#[pymethods]' not in s[:s.index('struct OrderedOriginalDispatcher')]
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


def test_ordered_walk_identity_and_failure_prefix_are_structural_only():
    s = SOURCE.read_text(encoding='utf-8')
    walk = s[s.index('unsafe fn invoke_ordered'):]
    for token in ('capabilities: &[Capability', 'resolved: &Bound',
                  'as_ptr() ==', 'duplicate capability', 'invoke_prepared(',
                  'Outcome::Unavailable', 'Outcome::Called', 'Outcome::NoCallback',
                  'Failure::Python', 'Failure::Malformed', 'call1((tick,))'):
        assert token in walk
    assert walk.index('duplicate capability') < walk.index('subscription.getattr("handler")')
    assert walk.index('invoke_prepared(') < walk.index('Outcome::Unavailable')
    assert 'original.call1((tick,))' in walk
    assert 'original.as_ptr() == capability.original.as_ptr()' in walk
    assert 'unregistered' in s.lower() and 'unsafe caller' in s


def test_subscription_binding_is_derived_before_dispatch_structurally():
    s = SOURCE.read_text(encoding='utf-8')
    walk = s[s.index('unsafe fn invoke_ordered'):]
    signature = walk[:walk.index('-> Result<(), Failure>')]
    assert 'originals:' not in signature
    assert 'subscription_type: &Bound' in signature and 'PyType' in signature
    iterate = walk.index('resolved.iter()')
    exact = walk.index('subscription.get_type().as_ptr() != subscription_type.as_ptr()', iterate)
    reject = walk.index('return Err(Failure::Malformed', exact)
    binding_iter = walk.index('resolved.iter()', reject)
    handler = walk.index('subscription.getattr("handler")', binding_iter)
    admit = walk.index('let admitted', handler)
    dispatch = walk.index('invoke_prepared(', admit)
    assert iterate < exact < reject < binding_iter < handler < admit < dispatch
    assert 'CPython' in s and 'descriptor' in s and 'provenance' in s


def test_each_handler_is_bound_at_its_dispatch_turn():
    s = SOURCE.read_text(encoding='utf-8')
    walk = s[s.index('unsafe fn invoke_ordered'):]
    loop = walk.index('for subscription in resolved.iter()', walk.index('return Err(Failure::Malformed'))
    handler = walk.index('subscription.getattr("handler")', loop)
    admit = walk.index('let admitted', handler)
    call = walk.index('original.call1((tick,))', admit)
    assert loop < handler < admit < call
    assert 'originals.push(' not in walk and 'for original in originals' not in walk


def test_ordered_uses_prepared_binding_and_checks_error_first():
    s = SOURCE.read_text(encoding='utf-8')
    walk = s[s.index('unsafe fn invoke_ordered'):]
    assert 'prepared: &Option<Prepared' in walk
    assert walk.index('PyErr_Occurred') < walk.index('capabilities.iter()')
    assert 'return Err(Failure::Python(PyErr::fetch(py)))' in walk
    assert 'invoke_prepared(' in walk
    assert 'resolve(' not in walk and 'PyCapsule_GetPointer' not in walk
    assert 'struct Prepared' in s and 'capsule:' in s and 'module:' in s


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


def test_private_callable_has_no_constructor_or_slot_inputs():
    s = SOURCE.read_text(encoding='utf-8')
    join = s[s.index('struct OrderedOriginalDispatcher'):]
    assert '#[pyclass(unsendable, frozen)]' in s
    assert '#[new]' not in join and '#[pyfunction]' not in join
    assert 'Py<PyType>' in join and 'Py<PyAny>' in join
    assert 'std::thread::ThreadId' in join
    assert 'unsafe fn materialize_original_dispatcher' in join
    assert 'PyInterpreterState_Get' in join
    assert 'get_type().as_ptr()' in join
    assert 'let capabilities: &[Capability' in join
    assert 'invoke_ordered(' in join and '&None' in join
    assert 'Err(Failure::Python(error)) => Err(error)' in join
    assert 'Failure::Malformed' in join and 'PyRuntimeError' in join
    assert 'slot activation' in join


def test_callable_rebinds_owned_types_and_requires_trusted_provenance():
    s = SOURCE.read_text(encoding='utf-8')
    join = s[s.index('struct OrderedOriginalDispatcher'):]
    assert '.bind(py)' in join
    assert 'exact stock' in s and 'GIL' in s
    assert 'no Python constructor or export' in s
    assert 'downcast' in join or 'cast::<PyTuple>' in join


def test_private_install_owns_bus_without_callback_cycle():
    s = SOURCE.read_text(encoding='utf-8')
    callback = s[s.index('struct OrderedOriginalDispatcher'):s.index('/// Trusted Rust-private materialization')]
    materialize = s[s.index('unsafe fn materialize_original_dispatcher'):s.index('#[pymethods]')]
    assert 'bus:' not in callback and 'bus:' not in materialize
    token = s[s.index('struct DispatcherInstallation'):s.index('unsafe fn install_original_dispatcher')]
    assert 'bus: Py<PyAny>' in token and 'callable: Py<OrderedOriginalDispatcher>' in token
    assert 'impl Drop' not in s
    install = s[s.index('unsafe fn install_original_dispatcher'):s.index('unsafe fn remove_original_dispatcher')]
    assert install.index('PyErr_Occurred') < install.index('bus.bind(py)')
    assert install.index('get_type().as_ptr()') < install.index('materialize_original_dispatcher') < install.index('call_method1')
    assert '_experimental_swap_trade_dispatcher' in install
    assert 'py.None()' in install and 'callable.bind(py)' in install
    assert 'exact_swap_result' in install and 'Ok(None)' in install


def test_private_removal_is_owner_checked_identity_compare_and_exact_boolean():
    s = SOURCE.read_text(encoding='utf-8')
    remove = s[s.index('unsafe fn remove_original_dispatcher'):]
    assert remove.index('PyErr_Occurred') < remove.index('token.bus.bind(py)')
    assert remove.index('token.owner') < remove.index('token.bus.bind(py)')
    assert remove.index('PyInterpreterState_Get') < remove.index('token.bus.bind(py)')
    assert '_experimental_swap_trade_dispatcher' in remove
    assert 'token.callable.bind(py)' in remove and 'py.None()' in remove
    assert 'exact_swap_result' in remove
    helper = s[s.index('fn exact_swap_result'):s.index('unsafe fn install_original_dispatcher')]
    assert 'PyBool' in helper and 'get_type().as_ptr()' in helper
    assert 'PyRuntimeError' in helper
    assert helper.index('get_type().as_ptr()') < helper.index('result.extract::<bool>()')