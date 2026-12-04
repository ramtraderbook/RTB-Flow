//! Checkpoint and interface skeleton for the bar-only flow confluence actor.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[derive(Default)]
pub(crate) struct FlowConfluence { warmed: [bool; 5] }

impl FlowConfluence {
    pub(crate) fn seed(&mut self) { self.warmed = [true; 5]; }
    pub(crate) fn state(&self) -> Vec<bool> { self.warmed.to_vec() }
    pub(crate) fn restore(&mut self, state: Vec<bool>) -> PyResult<()> {
        self.warmed = state.try_into().map_err(|_| PyValueError::new_err("invalid flow_confluence state"))?;
        Ok(())
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, (tf, _)) in super::TF.iter().enumerate() { result.set_item(tf, self.warmed[i])?; }
        Ok(result)
    }
}
