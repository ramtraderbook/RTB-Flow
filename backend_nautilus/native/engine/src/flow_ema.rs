//! Continuous EMA of DeltaSnapshot values.
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyList};

#[derive(Default)]
pub(crate) struct FlowEma { values: [Option<Py<PyAny>>; 5] }
impl FlowEma {
    pub(crate) fn state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let values = PyList::empty(py);
        for value in &self.values {
            match value { Some(value) => values.append(value.bind(py))?, None => values.append(py.None())? }
        }
        Ok(values)
    }
    pub(crate) fn restore(&mut self, values: &Bound<'_, PyList>) -> PyResult<()> {
        if values.len() != 5 { return Err(PyValueError::new_err("invalid flow_ema state")); }
        for (i, value) in values.iter().enumerate() {
            self.values[i] = if value.is_none() { None } else { Some(value.unbind()) };
        }
        Ok(())
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, (tf, _)) in super::TF.iter().enumerate() {
            match &self.values[i] { Some(value) => result.set_item(tf, value.bind(py))?, None => result.set_item(tf, py.None())? }
        }
        Ok(result)
    }
    pub(crate) fn on_data(&mut self, py: Python<'_>, tf: &Bound<'_, PyAny>, indicators: &Bound<'_, PyAny>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let formatted: String = py.import("builtins")?.getattr("format")?.call1((tf,))?.extract()?;
        let value = indicators.call_method1("get", (format!("delta_{formatted}"),))?;
        if value.is_none() { return Ok(Vec::new()); }
        let indices = PyDict::new(py);
        for (i, (name, _)) in super::TF.iter().enumerate() { indices.set_item(name, i)?; }
        let i: usize = indices.get_item(tf)?.ok_or_else(|| PyKeyError::new_err((tf.clone().unbind(),)))?.extract()?;
        let alpha = 2.0 / ([96.0, 64.0, 24.0, 42.0, 30.0][i] + 1.0);
        let next = match &self.values[i] {
            None => value,
            Some(prev) if value.is_exact_instance_of::<PyFloat>() && prev.bind(py).is_exact_instance_of::<PyFloat>() => {
                let result = alpha * value.extract::<f64>()? + (1.0 - alpha) * prev.extract::<f64>(py)?;
                result.into_pyobject(py)?.into_any()
            }
            Some(prev) => {
                let a = alpha.into_pyobject(py)?;
                let b = (1.0 - alpha).into_pyobject(py)?;
                a.mul(&value)?.add(b.mul(prev.bind(py))?)?
            }
        };
        self.values[i] = Some(next.clone().unbind());
        let formatted: String = py.import("builtins")?.getattr("format")?.call1((tf,))?.extract()?;
        Ok(vec![(format!("flow_ema_{formatted}"), next.unbind())])
    }
}
