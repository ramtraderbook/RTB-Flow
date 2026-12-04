//! OI signal detector state; bar processing is implemented in a later step.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

// Each history row mirrors the detector's oi, oi_change, delta, open, close and range.
type Row = (f64, f64, f64, f64, f64, f64);
pub(crate) type OISignalsState = (Vec<bool>, Vec<Vec<Row>>, Vec<u64>);

pub(crate) struct OISignalsSlot { state: OISignalsState }
impl Default for OISignalsSlot {
    fn default() -> Self { Self { state: (vec![false; 5], vec![Vec::new(); 5], vec![0; 5]) } }
}
impl OISignalsSlot {
    pub(crate) fn seed(&mut self) { self.state.0.fill(true); }
    pub(crate) fn state(&self) -> OISignalsState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: OISignalsState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.2.len() != 5 || state.1.iter().any(|rows| rows.len() > 20) {
            return Err(PyValueError::new_err("invalid oi_signals state"));
        }
        self.state = state;
        Ok(())
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (tf, _) in crate::TF { result.set_item(tf, PyDict::new(py))?; }
        Ok(result)
    }
}
