//! Unregistered source-only experiment. Not compiled or runtime validated.
use std::ffi::{c_int, c_void};
use std::panic::{catch_unwind, AssertUnwindSafe};
use pyo3::{ffi, prelude::*};
use pyo3::exceptions::PyRuntimeError;
use pyo3::types::PyModule;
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
/// live recipient identity and capability, not merely a capsule name. Actor and
/// tick are borrowed owners held attached on this thread throughout; no mutable
/// engine/frame borrow is held here or across Python, callback or reentry.
/// The trusted C function must synchronously call at most with this ctx, never
/// retain it, and obey the ABI. Each recursive invocation gets its own frame.
/// The Python error indicator must be clear on entry. No public attestation API.
unsafe fn invoke_one<'py, F>(
    py: Python<'py>, module: &Bound<'py, PyModule>, actor: &Bound<'py, PyAny>,
    tick: &Bound<'py, PyAny>, slot: F,
) -> Result<Outcome, Failure>
where F: FnOnce() -> PyResult<()> {
    if unsafe { !ffi::PyErr_Occurred().is_null() } {
        return Err(Failure::Python(PyErr::fetch(py)));
    }
    let capsule = match resolve(module).map_err(Failure::Python)? {
        None => return Ok(Outcome::Unavailable),
        Some(capsule) => capsule,
    };
    let pointer = unsafe { ffi::PyCapsule_GetPointer(capsule.as_ptr(), SIGNATURE.as_ptr().cast()) };
    if pointer.is_null() {
        return if unsafe { !ffi::PyErr_Occurred().is_null() } {
            Err(Failure::Python(PyErr::fetch(py)))
        } else { Err(Failure::Malformed { status: -1, error: None }) };
    }
    let function: ActorCall = unsafe { std::mem::transmute(pointer) };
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
