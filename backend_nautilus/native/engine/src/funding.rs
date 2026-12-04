//! Checkpointable FundingActor skeleton; calculation is not yet implemented.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

// History, sampling clock, last rate, next time, last timestamp, data flag,
// and actor publication clock. Cached result will be added with the port.
pub(crate) type FundingState = (Vec<(f64, f64)>, f64, f64, i128, f64, bool, i128);

pub(crate) struct Funding { state: FundingState }
impl Default for Funding {
    fn default() -> Self { Self { state: (Vec::new(), 0.0, 0.0, 0, 0.0, false, -500) } }
}
impl Funding {
    pub(crate) fn state(&self) -> FundingState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: FundingState) -> PyResult<()> {
        if state.0.len() > 48 { return Err(PyValueError::new_err("invalid funding state")); }
        self.state = state;
        Ok(())
    }
}
