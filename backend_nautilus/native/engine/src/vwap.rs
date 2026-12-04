//! VWAP checkpoint skeleton; calculation is implemented in a later step.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

// Session sums, daily histories, cached VWAPs, tap timestamps, reclaim and slope.
pub(crate) type VwapState = (Vec<f64>, Option<i64>, Vec<Vec<(f64, f64, f64, f64, f64)>>, Vec<f64>, Vec<f64>, (Option<String>, Option<String>, f64), Vec<(i64, f64)>, Option<i64>, i64);

pub(crate) struct Vwap { state: VwapState }
impl Default for Vwap {
    fn default() -> Self {
        Self { state: (vec![0.0; 7], None, vec![Vec::new(); 3], vec![0.0; 3], vec![0.0; 5], (None, None, f64::NEG_INFINITY), Vec::new(), None, -250) }
    }
}
impl Vwap {
    pub(crate) fn state(&self) -> VwapState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: VwapState) -> PyResult<()> {
        if state.0.len() != 7 || state.2.len() != 3 || state.2.iter().zip([30, 180, 365]).any(|(v, n)| v.len() > n) || state.3.len() != 3 || state.4.len() != 5 || state.6.len() > 4 {
            return Err(PyValueError::new_err("invalid vwap state"));
        }
        self.state = state;
        Ok(())
    }
}
