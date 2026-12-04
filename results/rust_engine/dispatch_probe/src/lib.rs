use pyo3::prelude::*;
use pyo3::types::PyTuple;

#[pyfunction]
fn dispatch(callbacks: &Bound<'_, PyTuple>, tick: &Bound<'_, PyAny>) -> PyResult<()> {
    // No engine object or shared borrow is held across host calls.
    for callback in callbacks.iter() {
        callback.call1((tick,))?;
    }
    Ok(())
}

#[pyfunction]
fn primitive(value: i64) -> i64 { value + 1 }

#[pymodule]
fn dispatch_probe(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(dispatch, module)?)?;
    module.add_function(wrap_pyfunction!(primitive, module)?)?;
    Ok(())
}
