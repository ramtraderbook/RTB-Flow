//! Checkpointable state skeleton for trade velocity.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

pub(crate) type VelocityState = (Option<i64>, u64, Vec<f64>, u64, Option<f64>, Option<f64>);

#[derive(Default)]
pub(crate) struct Velocity { state: VelocityState }
impl Velocity {
    pub(crate) fn state(&self) -> VelocityState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: VelocityState) -> PyResult<()> {
        if state.2.len() > 180 { return Err(PyValueError::new_err("invalid velocity state")); }
        self.state = state; Ok(())
    }
    pub(crate) fn seed(&mut self) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    pub(crate) fn on_trade(&mut self, _ts: i64) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    pub(crate) fn on_bar(&mut self, _tf: &str, _event: i64, _init: i64) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("trade_velocity_rate", self.state.4)?;
        d.set_item("trade_velocity_z", self.state.5)?;
        d.set_item("trade_velocity_bucket_count", self.state.3)?;
        Ok(d)
    }
}
