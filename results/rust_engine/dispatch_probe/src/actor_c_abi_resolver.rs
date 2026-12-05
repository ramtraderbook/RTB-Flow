//! Research-only validation; the caller must already have verified module provenance.
//! No function pointer is obtained or invoked by this probe.

use pyo3::exceptions::PyTypeError;
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyCapsule, PyDict, PyDictMethods, PyModule, PyModuleMethods};

const MAPPING: &str = "__pyx_capi__";
const SYMBOL: &str = "experimental_trade_c_abi";
const SIGNATURE: &[u8] = b"int (PyObject *, PyObject *, TradeSlotCallback, void *, int)\0";

/// Returns an owned, GIL-bound capsule only after exact type and name validation.
/// Missing entries are unavailable; malformed entries are errors, never fallback.
pub fn resolve<'py>(module: &Bound<'py, PyModule>) -> PyResult<Option<Bound<'py, PyAny>>> {
    let Some(mapping) = module.dict().get_item(MAPPING)? else {
        return Ok(None);
    };
    let mapping = mapping.cast_exact::<PyDict>()
        .map_err(|_| PyTypeError::new_err("__pyx_capi__ must be an exact dict"))?;
    let Some(capsule) = mapping.get_item(SYMBOL)? else {
        return Ok(None);
    };
    capsule.cast_exact::<PyCapsule>()
        .map_err(|_| PyTypeError::new_err("experimental_trade_c_abi must be an exact capsule"))?;
    // The bound object keeps the capsule alive and the GIL attached; SIGNATURE is
    // static and NUL-terminated. IsValid checks both the name and non-null pointer.
    let valid = unsafe {
        ffi::PyCapsule_IsValid(capsule.as_ptr(), SIGNATURE.as_ptr().cast())
    };
    if valid == 0 {
        return Err(PyTypeError::new_err("experimental_trade_c_abi capsule signature mismatch or invalid capsule"));
    }
    Ok(Some(capsule))
}
