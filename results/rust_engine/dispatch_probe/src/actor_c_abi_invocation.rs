//! Unregistered source-only experiment. Not compiled or runtime validated.
use std::ffi::{c_int, c_void};
use std::panic::{catch_unwind, AssertUnwindSafe};
use pyo3::{ffi, prelude::*};
use pyo3::exceptions::PyRuntimeError;
use pyo3::types::{PyBool, PyModule, PyTuple, PyType};
use super::actor_c_abi_resolver::resolve;

const SIGNATURE: &[u8] = b"int (PyObject *, PyObject *, TradeSlotCallback, void *, int)\0";
type Callback = unsafe extern "C" fn(*mut c_void, *mut ffi::PyObject) -> c_int;
type ActorCall = unsafe extern "C" fn(*mut ffi::PyObject, *mut ffi::PyObject, Callback, *mut c_void, c_int) -> c_int;

struct Frame<'py, F> {
    py: Python<'py>,
    expected_tick: *mut ffi::PyObject,
    slot: Option<F>,
    called: bool,
    callback_failed: bool,
}

enum Outcome { Unavailable, Called, NoCallback }
enum Failure { Python(PyErr), Malformed { status: c_int, error: Option<PyErr> } }

unsafe extern "C" fn trampoline<F>(ctx: *mut c_void, tick: *mut ffi::PyObject) -> c_int
where F: FnOnce() -> PyResult<()> {
    let result = catch_unwind(AssertUnwindSafe(|| {
        if ctx.is_null() {
            unsafe { ffi::PyErr_SetString(ffi::PyExc_RuntimeError, b"null callback context\0".as_ptr().cast()); }
            return -1;
        }
        // The frame borrow ends before slot execution or any Python/reentry.
        let (py, slot, valid) = {
            let frame = unsafe { &mut *ctx.cast::<Frame<'_, F>>() };
            let valid = tick == frame.expected_tick && !frame.called;
            frame.called = true;
            (frame.py, frame.slot.take(), valid)
        };
        let result = if !valid {
            Err(PyRuntimeError::new_err("invalid callback identity or repetition"))
        } else {
            match slot {
                Some(slot) => slot(),
                None => Err(PyRuntimeError::new_err("callback already consumed")),
            }
        };
        match result {
            Ok(()) => 0,
            Err(error) => {
                unsafe { (*ctx.cast::<Frame<'_, F>>()).callback_failed = true; }
                error.restore(py);
                -1
            }
        }
    }));
    match result {
        Ok(status) => status,
        Err(payload) => {
            // Deliberately retain this exceptional payload: its Drop may panic.
            // This cannot protect panic=abort or OOM; ctx is trusted if non-null.
            std::mem::forget(payload);
            if !ctx.is_null() {
                unsafe { (*ctx.cast::<Frame<'_, F>>()).callback_failed = true; }
            }
            unsafe { ffi::PyErr_SetString(ffi::PyExc_RuntimeError, b"Rust trade slot panicked\0".as_ptr().cast()); }
            -1
        }
    }
}

/// The unsafe caller has preverified the exact compiled module and per-recipient
/// live recipient identity and capability, not merely a capsule name. Preparation
/// requires the genuine module and actual capsule provenance, and a simultaneously
/// owning interpreter/thread with the GIL held on normal CPython 3.14 throughout
/// preparation and use. The trusted function is synchronous, does not retain ctx,
/// and obeys the ABI. Each recursive invocation has a separate frame. No public
/// attestation API; no engine/frame borrow across Python, callback or reentry.
struct Prepared<'py> {
    module: Bound<'py, PyModule>,
    capsule: Bound<'py, PyAny>,
    function: ActorCall,
}

/// Resolve once before any recipients. Only genuine absence is None; retain the
/// module and exact owned capsule to keep the attested binding alive.
unsafe fn prepare<'py>(py: Python<'py>, module: &Bound<'py, PyModule>) -> Result<Option<Prepared<'py>>, Failure> {
    if unsafe { !ffi::PyErr_Occurred().is_null() } {
        return Err(Failure::Python(PyErr::fetch(py)));
    }
    let capsule = match resolve(module).map_err(Failure::Python)? {
        None => return Ok(None),
        Some(capsule) => capsule,
    };
    let pointer = unsafe { ffi::PyCapsule_GetPointer(capsule.as_ptr(), SIGNATURE.as_ptr().cast()) };
    if pointer.is_null() {
        return if unsafe { !ffi::PyErr_Occurred().is_null() } {
            Err(Failure::Python(PyErr::fetch(py)))
        } else { Err(Failure::Malformed { status: -1, error: None }) };
    }
    let function: ActorCall = unsafe { std::mem::transmute(pointer) };
    Ok(Some(Prepared { module: module.clone(), capsule, function }))
}

unsafe fn invoke_one<'py, F>(
    py: Python<'py>, module: &Bound<'py, PyModule>, actor: &Bound<'py, PyAny>,
    tick: &Bound<'py, PyAny>, slot: F,
) -> Result<Outcome, Failure>
where F: FnOnce() -> PyResult<()> {
    let prepared = unsafe { prepare(py, module)? };
    unsafe { invoke_prepared(py, &prepared, actor, tick, slot) }
}

unsafe fn invoke_prepared<'py, F>(
    py: Python<'py>, prepared: &Option<Prepared<'py>>, actor: &Bound<'py, PyAny>,
    tick: &Bound<'py, PyAny>, slot: F,
) -> Result<Outcome, Failure>
where F: FnOnce() -> PyResult<()> {
    if unsafe { !ffi::PyErr_Occurred().is_null() } {
        return Err(Failure::Python(PyErr::fetch(py)));
    }
    let binding = match prepared { Some(binding) => binding, None => return Ok(Outcome::Unavailable) };
    let function = binding.function;
    let mut frame = Frame { py, expected_tick: tick.as_ptr(), slot: Some(slot), called: false, callback_failed: false };
    // One single synchronous call; capsule, actor, tick and frame remain alive.
    // Once started there is no fallback, including errors and malformed pairs.
    let status = unsafe { function(actor.as_ptr(), tick.as_ptr(), trampoline::<F>, (&mut frame as *mut Frame<'_, F>).cast(), 1) };
    let error = if unsafe { !ffi::PyErr_Occurred().is_null() } { Some(PyErr::fetch(py)) } else { None };
    match (status, error) {
        (0, None) if !frame.callback_failed => Ok(if frame.called { Outcome::Called } else { Outcome::NoCallback }),
        (-1, Some(error)) => Err(Failure::Python(error)),
        (status, error) => Err(Failure::Malformed { status, error }),
    }
}

// These are attached strong references, not persisted raw pointers. The slot is
// supplied by the unsafe integrator; this experiment provides no slot provider.
struct Capability<'py, S> {
    original: Bound<'py, PyAny>,
    actor: Bound<'py, PyAny>,
    slot: S,
}

/// Unregistered, unsafe source-only join. The unsafe caller must attest the
/// simultaneously owning interpreter/thread and GIL held for normal CPython 3.14,
/// the prepared binding's provenance as above, the actual stock resolved exact
/// tuple, and the genuine upstream Subscription exact type and stock handler
/// descriptor provenance. Generic introspection is not side-effect-free; only
/// that verified member is read, with no mutable engine/table borrow. Capability
/// binds original identity to trusted actor/slot; a capsule is not provenance.
/// Each recursive publication needs independently attested inputs. Preparation
/// must happen before any recipient callbacks and remain pinned throughout.
unsafe fn invoke_ordered<'py, S, F>(
    py: Python<'py>, prepared: &Option<Prepared<'py>>,
    resolved: &Bound<'py, PyTuple>, subscription_type: &Bound<'py, PyType>,
    capabilities: &[Capability<'py, S>], tick: &Bound<'py, PyAny>, slot: F,
) -> Result<(), Failure>
where F: Fn(&Bound<'py, PyAny>, &S, &Bound<'py, PyAny>) -> PyResult<()> {
    if unsafe { !ffi::PyErr_Occurred().is_null() } {
        return Err(Failure::Python(PyErr::fetch(py)));
    }
    // Validate the immutable table and every exact type before any recipient.
    // Pointer identity only; no Python effects or mutable engine/table borrow.
    for (index, capability) in capabilities.iter().enumerate() {
        if capabilities[..index].iter().any(|previous| previous.original.as_ptr() == capability.original.as_ptr()) {
            // duplicate capability bindings fail before the first recipient
            return Err(Failure::Malformed { status: -1, error: None });
        }
    }
    for subscription in resolved.iter() {
        if subscription.get_type().as_ptr() != subscription_type.as_ptr() {
            return Err(Failure::Malformed { status: -1, error: None });
        }
    }
    // Bind at each turn: an earlier listener can change a later record's handler.
    for subscription in resolved.iter() {
        let original = subscription.getattr("handler").map_err(Failure::Python)?;
        let admitted = capabilities.iter().find(|capability| original.as_ptr() == capability.original.as_ptr());
        if let Some(capability) = admitted {
            let outcome = unsafe { invoke_prepared(py, prepared, &capability.actor, tick, || {
                slot(&capability.actor, &capability.slot, tick)
            }) };
            match outcome {
                Ok(Outcome::Unavailable) => { original.call1((tick,)).map_err(Failure::Python)?; }
                Ok(Outcome::Called) | Ok(Outcome::NoCallback) => {}
                Err(Failure::Python(error)) => return Err(Failure::Python(error)),
                Err(Failure::Malformed { status, error }) => return Err(Failure::Malformed { status, error }),
            }
        } else {
            original.call1((tick,)).map_err(Failure::Python)?;
        }
    }
    Ok(())
}

/// Private all-original callable; installation is Rust-private only.
/// The trusted binder must attest exact stock MessageBus, TradeTick and Subscription
/// types and descriptor provenance, on the owning interpreter/thread with the GIL
/// held and no pending Python error. This source-only experiment is not an
/// attestation or proof of cross-interpreter safety or publisher integration.
#[pyclass(unsendable, frozen)]
struct OrderedOriginalDispatcher {
    owner: std::thread::ThreadId,
    interpreter: usize,
    tick_type: Py<PyType>,
    subscription_type: Py<PyType>,
}

/// Trusted Rust-private materialization only; no Python constructor or export.
/// Caller establishes the type and interpreter preconditions above.
unsafe fn materialize_original_dispatcher(
    py: Python<'_>, tick_type: Py<PyType>, subscription_type: Py<PyType>,
) -> PyResult<Py<OrderedOriginalDispatcher>> {
    if unsafe { !ffi::PyErr_Occurred().is_null() } {
        return Err(PyErr::fetch(py));
    }
    let interpreter = unsafe { ffi::PyInterpreterState_Get() };
    if interpreter.is_null() {
        return Err(PyRuntimeError::new_err("missing owning interpreter"));
    }
    Py::new(py, OrderedOriginalDispatcher {
        owner: std::thread::current().id(), interpreter: interpreter as usize,
        tick_type, subscription_type,
    })
}

#[pymethods]
impl OrderedOriginalDispatcher {
    fn __call__(&self, py: Python<'_>, resolved: &Bound<'_, PyAny>, tick: &Bound<'_, PyAny>) -> PyResult<()> {
        if unsafe { !ffi::PyErr_Occurred().is_null() } {
            return Err(PyErr::fetch(py));
        }
        if self.owner != std::thread::current().id()
            || unsafe { ffi::PyInterpreterState_Get() } as usize != self.interpreter {
            return Err(PyRuntimeError::new_err("dispatcher owner mismatch"));
        }
        let tick_type = self.tick_type.bind(py);
        let subscription_type = self.subscription_type.bind(py);
        if resolved.get_type().as_ptr() != py.get_type::<PyTuple>().as_ptr()
            || tick.get_type().as_ptr() != tick_type.as_ptr() {
            return Err(PyRuntimeError::new_err("malformed trade dispatch arguments"));
        }
        let resolved = resolved.cast::<PyTuple>()
            .map_err(|_| PyRuntimeError::new_err("malformed resolved tuple"))?;
        // No slot activation: invoke the existing ordered walk with an immutable
        // empty capability table, binding each original handler only at its turn.
        let capabilities: &[Capability<'_, ()>] = &[];
        match unsafe { invoke_ordered(py, &None, resolved, subscription_type, capabilities, tick, |_, _, _| Ok(())) } {
            Ok(()) => Ok(()),
            Err(Failure::Python(error)) => Err(error),
            Err(Failure::Malformed { .. }) => Err(PyRuntimeError::new_err("malformed trade dispatch")),
        }
    }
}

/// Strong Rust-owned identity token; no Drop unregisters the bus. The callback
/// has no bus reference, so installation cannot make a bus/callback cycle.
struct DispatcherInstallation {
    owner: std::thread::ThreadId,
    interpreter: usize,
    bus: Py<PyAny>,
    callable: Py<OrderedOriginalDispatcher>,
}

fn exact_swap_result(py: Python<'_>, result: &Bound<'_, PyAny>) -> PyResult<bool> {
    if result.get_type().as_ptr() != py.get_type::<PyBool>().as_ptr() {
        return Err(PyRuntimeError::new_err("malformed dispatcher swap result"));
    }
    result.extract::<bool>()
}

/// Unsafe trusted source-only edge: caller attests the exact patched stock bus
/// type and swap descriptor, exact stock tick/subscription types and descriptors,
/// and that all objects belong to this owning interpreter/thread with the full
/// GIL held. No generic dynamic type or Python-supplied capability is accepted.
/// The trusted compare-and-swap is synchronous, identity-based and has the
/// specified exact-bool ABI; this code does not prove that upstream contract.
unsafe fn install_original_dispatcher(
    py: Python<'_>, bus: Py<PyAny>, bus_type: &Bound<'_, PyType>,
    tick_type: Py<PyType>, subscription_type: Py<PyType>,
) -> PyResult<Option<DispatcherInstallation>> {
    if unsafe { !ffi::PyErr_Occurred().is_null() } {
        return Err(PyErr::fetch(py));
    }
    let interpreter = unsafe { ffi::PyInterpreterState_Get() };
    if interpreter.is_null() {
        return Err(PyRuntimeError::new_err("missing owning interpreter"));
    }
    let owner = std::thread::current().id();
    if bus.bind(py).get_type().as_ptr() != bus_type.as_ptr() {
        return Err(PyRuntimeError::new_err("unexpected message bus type"));
    }
    let callable = unsafe { materialize_original_dispatcher(py, tick_type, subscription_type)? };
    let result = bus.bind(py).call_method1(
        "_experimental_swap_trade_dispatcher", (py.None(), callable.bind(py)),
    )?;
    if !exact_swap_result(py, &result)? {
        return Ok(None);
    }
    Ok(Some(DispatcherInstallation { owner, interpreter: interpreter as usize, bus, callable }))
}

/// Explicit removal never overwrites a successor; false means no ownership was
/// removed. The token remains available to the Rust owner even after failure.
/// Same GIL and patched descriptor provenance preconditions as installation.
unsafe fn remove_original_dispatcher(py: Python<'_>, token: &DispatcherInstallation) -> PyResult<bool> {
    if unsafe { !ffi::PyErr_Occurred().is_null() } {
        return Err(PyErr::fetch(py));
    }
    if token.owner != std::thread::current().id()
        || unsafe { ffi::PyInterpreterState_Get() } as usize != token.interpreter {
        return Err(PyRuntimeError::new_err("dispatcher owner mismatch"));
    }
    let result = token.bus.bind(py).call_method1(
        "_experimental_swap_trade_dispatcher", (token.callable.bind(py), py.None()),
    )?;
    exact_swap_result(py, &result)
}
