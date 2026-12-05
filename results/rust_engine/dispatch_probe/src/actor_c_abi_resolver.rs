//! Research-only validation; no function pointer is obtained or invoked here.
//! The caller must verify provenance of the trusted extension module, its descriptor,
//! and the actual export; an exact capsule and signature do not establish provenance.
//! The owning interpreter and GIL must remain held throughout validation and use.

use pyo3::exceptions::PyTypeError;
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyCapsule, PyDict, PyDictMethods, PyModule, PyModuleMethods, PyString};

const MAPPING: &str = "__pyx_capi__";
const SYMBOL: &str = "experimental_trade_c_abi";
const SIGNATURE: &[u8] = b"int (PyObject *, PyObject *, TradeSlotCallback, void *, int)\0";

// PyDictMethods::iter traverses the exact dict without Python iteration hooks.
// Validate every key before lookup: even one non-string key could run equality code.
fn require_exact_string_keys(dict: &Bound<'_, PyDict>) -> PyResult<()> {
    for (key, _) in dict.iter() {
        key.cast_exact::<PyString>()
            .map_err(|_| PyTypeError::new_err("dictionary keys must be exact strings"))?;
    }
    Ok(())
}

/// Returns an owned, GIL-bound capsule only after exact type and name validation.
/// Missing entries are unavailable; malformed entries and lookup errors propagate.
pub fn resolve<'py>(module: &Bound<'py, PyModule>) -> PyResult<Option<Bound<'py, PyAny>>> {
    let module_dict = module.dict();
    // Require exact dict provenance before using its non-overridable C-level iterator.
    module_dict.as_any().cast_exact::<PyDict>()
        .map_err(|_| PyTypeError::new_err("module dictionary must be an exact dict"))?;
    require_exact_string_keys(&module_dict)?;
    let Some(mapping) = module_dict.get_item(MAPPING)? else {
        return Ok(None);
    };
    let mapping = mapping.cast_exact::<PyDict>()
        .map_err(|_| PyTypeError::new_err("__pyx_capi__ must be an exact dict"))?;
    require_exact_string_keys(mapping)?;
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
