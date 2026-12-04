//! Liquidation slot skeleton.
use pyo3::prelude::*;
use pyo3::types::PyDict;

pub(crate) struct LiquidationSlot { warmed: bool }

impl Default for LiquidationSlot {
    fn default() -> Self { Self { warmed: false } }
}

impl LiquidationSlot {
    pub(crate) fn state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        Ok(PyDict::new(py))
    }
    pub(crate) fn checkpoint(&self) -> (bool,) { (self.warmed,) }
    pub(crate) fn restore(&mut self, state: (bool,)) { self.warmed = state.0; }
}
