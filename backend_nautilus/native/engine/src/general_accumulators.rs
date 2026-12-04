//! Checkpoint skeleton for volume and trade activity accumulators.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

// Per timeframe: volume history/current/seeded, trade history/current/seeded,
// actor trade counter and volume bar timestamps.
pub(crate) type GeneralState = (Vec<Vec<f64>>, Vec<f64>, Vec<bool>, Vec<Vec<u64>>, Vec<u64>, Vec<bool>, Vec<u64>, Vec<Vec<f64>>);
pub(crate) struct GeneralAccumulators { state: GeneralState }
impl Default for GeneralAccumulators {
    fn default() -> Self {
        Self { state: (vec![Vec::new(); 5], vec![0.0; 5], vec![false; 5], vec![Vec::new(); 5], vec![0; 5], vec![false; 5], vec![0; 5], vec![Vec::new(); 5]) }
    }
}
impl GeneralAccumulators {
    // The Python actor increments each timeframe on every trade, independently
    // of timestamp, price, quantity and aggressor, without publishing writes.
    pub(crate) fn on_trade(&mut self) {
        for count in &mut self.state.6 { *count += 1; }
    }
    pub(crate) fn state(&self) -> GeneralState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: GeneralState) -> PyResult<()> {
        let limits = [912, 1488, 408, 228, 138];
        if state.0.len() != 5 || state.1.len() != 5 || state.2.len() != 5 || state.3.len() != 5 || state.4.len() != 5 || state.5.len() != 5 || state.6.len() != 5 || state.7.len() != 5 || state.0.iter().zip(limits).any(|(v, n)| v.len() > n) || state.3.iter().zip(limits).any(|(v, n)| v.len() > n) || state.7.iter().zip(limits).any(|(v, n)| v.len() > n) { return Err(PyValueError::new_err("invalid general_accumulators state")); }
        self.state = state;
        Ok(())
    }
}
