//! Absorption calculator state; behavior is implemented in subsequent steps.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

// Current buffers, per-timeframe history, last live publication and seeded flags.
pub(crate) type AbsorptionState = (Vec<(f64, f64, f64, f64, bool)>, Vec<Vec<(f64, f64, f64, f64, f64, Option<f64>, Option<f64>, bool, bool)>>, i64, Vec<bool>);

pub(crate) struct Absorption { state: AbsorptionState }
impl Default for Absorption {
    fn default() -> Self {
        Self { state: (vec![(0.0, 0.0, 0.0, 0.0, false); 5], vec![Vec::new(); 5], -1000, vec![false; 5]) }
    }
}
impl Absorption {
    pub(crate) fn state(&self) -> AbsorptionState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: AbsorptionState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.3.len() != 5 || state.1.iter().zip([96, 64, 24, 42, 30]).any(|(h, n)| h.len() > n) {
            return Err(PyValueError::new_err("invalid absorption state"));
        }
        self.state = state;
        Ok(())
    }
}
