//! Net positions state skeleton; calculation and event handling are not yet ported.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

// Short samples: ratio, long percentage, short percentage, timestamp.
// Recorded rows: timestamp, long account, short account, ratio, price.
pub(crate) type NetPositionsState = (
    Vec<(f64, f64, f64, i128)>, Vec<f64>, Vec<f64>, f64, f64,
    Option<Vec<u8>>, bool, i128, f64, Vec<(i128, f64, f64, f64, f64)>, usize,
);

pub(crate) struct NetPositions { state: NetPositionsState }
impl Default for NetPositions {
    fn default() -> Self {
        Self { state: (Vec::new(), Vec::new(), Vec::new(), 0.0, 0.0, None, false, -500, 0.0, Vec::new(), 0) }
    }
}
impl NetPositions {
    pub(crate) fn state(&self) -> NetPositionsState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: NetPositionsState) -> PyResult<()> {
        if state.0.len() > 100 || state.1.len() > 168 || state.2.len() > 100 || state.10 > state.9.len() || (state.6 && state.5.is_none()) {
            return Err(PyValueError::new_err("invalid net_positions state"));
        }
        self.state = state;
        Ok(())
    }
}
