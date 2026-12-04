//! Changepoint checkpoint skeleton; posterior recursion follows in a later step.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

// A missing posterior corresponds to a timeframe not yet observed by the detector.
pub(crate) type Posterior = (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>, u64);
pub(crate) type ChangepointState = (Vec<bool>, Vec<i128>, Vec<Option<Posterior>>);

pub(crate) struct ChangepointSlot { state: ChangepointState }
impl Default for ChangepointSlot {
    fn default() -> Self {
        Self { state: (vec![false; 5], vec![-1; 5], vec![None; 5]) }
    }
}
impl ChangepointSlot {
    pub(crate) fn seed(&mut self) { self.state.0.fill(true); }
    pub(crate) fn state(&self) -> ChangepointState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: ChangepointState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.2.len() != 5 || state.2.iter().flatten().any(|p| {
            let n = p.0.len();
            n == 0 || n > 501 || p.1.len() != n || p.2.len() != n || p.3.len() != n || p.4.len() != n
        }) {
            return Err(PyValueError::new_err("invalid changepoint state"));
        }
        self.state = state;
        Ok(())
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        result.set_item("warmed", &self.state.0)?;
        result.set_item("last_publish_ts_ms", &self.state.1)?;
        result.set_item("posterior", &self.state.2)?;
        Ok(result)
    }
}
