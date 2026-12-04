//! Continuous EMA of DeltaSnapshot values.
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[derive(Default)]
pub(crate) struct FlowEma { values: [Option<f64>; 5] }
impl FlowEma {
    pub(crate) fn state(&self) -> Vec<Option<f64>> { self.values.to_vec() }
    pub(crate) fn restore(&mut self, values: Vec<Option<f64>>) -> PyResult<()> {
        self.values = values.try_into().map_err(|_| PyValueError::new_err("invalid flow_ema state"))?;
        Ok(())
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, (tf, _)) in super::TF.iter().enumerate() { result.set_item(tf, self.values[i])?; }
        Ok(result)
    }
    pub(crate) fn on_data(&mut self, py: Python<'_>, tf: &str, indicators: &Bound<'_, PyAny>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let value = indicators.call_method1("get", (format!("delta_{tf}"),))?;
        if value.is_none() { return Ok(Vec::new()); }
        let i = super::TF.iter().position(|(name, _)| *name == tf).ok_or_else(|| PyKeyError::new_err(tf.to_owned()))?;
        let alpha = 2.0 / ([96.0, 64.0, 24.0, 42.0, 30.0][i] + 1.0);
        let next = match self.values[i] { None => value.extract::<f64>()?, Some(prev) => alpha * value.extract::<f64>()? + (1.0 - alpha) * prev };
        self.values[i] = Some(next);
        Ok(vec![(format!("flow_ema_{tf}"), next.into_pyobject(py)?.into_any().unbind())])
    }
}
