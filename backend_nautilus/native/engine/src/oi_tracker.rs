//! Checkpointable skeleton for the OI tracker actor.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

// short history (OI, timestamp, optional price), long history, weekly OI,
// price history, sampling timestamps, current price, period and actor flags.
pub(crate) type OiState = (Vec<(f64, f64, Option<f64>)>, Vec<(f64, f64)>, Vec<f64>, Vec<(f64, f64)>, f64, f64, f64, u64, bool, bool);
#[derive(Default)]
pub(crate) struct OiTracker { state: OiState }
impl OiTracker {
    pub(crate) fn state(&self) -> OiState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: OiState) -> PyResult<()> {
        if state.0.len() > 60 || state.1.len() > 48 || state.2.len() > 336 || state.3.len() > 60 {
            return Err(PyValueError::new_err("invalid oi_tracker state"));
        }
        self.state = state;
        Ok(())
    }
}
