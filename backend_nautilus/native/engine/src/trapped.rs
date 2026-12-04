//! Trapped detector checkpoint skeleton; calculation follows in a later step.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

// Ordered price bins and zones preserve Python dict insertion order.
pub(crate) type TrappedState = (Vec<Vec<(f64, f64, f64)>>, Vec<Vec<(f64, f64, f64, i64)>>, Vec<i64>, Vec<Vec<f64>>, Vec<Vec<(f64, i64, i64, i64, f64, f64)>>, Vec<f64>, f64);

pub(crate) struct Trapped { state: TrappedState }
impl Default for Trapped {
    fn default() -> Self {
        Self { state: (vec![Vec::new(); 5], vec![Vec::new(); 5], vec![0; 5], vec![Vec::new(); 5], vec![Vec::new(); 3], vec![0.0; 3], 0.0) }
    }
}
impl Trapped {
    pub(crate) fn seed(&mut self) { *self = Self::default(); }
    pub(crate) fn state(&self) -> TrappedState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: TrappedState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.2.len() != 5 || state.3.len() != 5 || state.4.len() != 3 || state.5.len() != 3 || state.3.iter().zip([96, 64, 24, 42, 30]).any(|(h, n)| h.len() > n) || state.4.iter().zip([96, 64, 24]).any(|(h, n)| h.len() > n) {
            return Err(PyValueError::new_err("invalid trapped state"));
        }
        self.state = state;
        Ok(())
    }
}
