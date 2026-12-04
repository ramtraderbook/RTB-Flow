//! Checkpointable skeleton for the OI tracker actor.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

// short history (OI, timestamp, optional price), long history, weekly OI,
// price history, sampling timestamps, current price, period and actor flags.
pub(crate) type OiState = (Vec<(f64, f64, Option<f64>)>, Vec<(f64, f64)>, Vec<f64>, Vec<(f64, f64)>, f64, f64, f64, u64, bool, bool);
#[derive(Default)]
pub(crate) struct OiTracker { state: OiState }
impl OiTracker {
    pub(crate) fn seed(&mut self, date_from_ms: u64, lookup: std::collections::HashMap<u64, f64>) -> PyResult<()> {
        if self.state.8 { return Ok(()); }
        self.state.8 = true;
        let end = if date_from_ms > 0 { date_from_ms } else { lookup.keys().copied().max().unwrap_or(0) };
        let start = if date_from_ms > 0 { end.saturating_sub(7 * 86_400_000) } else { 0 };
        let mut entries: Vec<(u64, f64)> = lookup.into_iter().filter(|(ts, _)| *ts >= start && *ts < end).collect();
        entries.sort_by_key(|x| x.0);
        let mut last = 0u64;
        for &(ts, oi) in &entries {
            if ts - last >= 1_800_000 {
                self.state.2.push(oi);
                if self.state.2.len() > 336 { self.state.2.remove(0); }
                self.state.1.push((crate::pynum::py_round(oi, 4)?, ts as f64));
                if self.state.1.len() > 48 { self.state.1.remove(0); }
                last = ts;
            }
        }
        for &(ts, oi) in &entries[entries.len().saturating_sub(60)..] {
            self.state.0.push((crate::pynum::py_round(oi, 4)?, ts as f64, None));
        }
        if let Some((_, ts)) = self.state.1.last() { self.state.4 = *ts; self.state.5 = *ts; }
        Ok(())
    }
    pub(crate) fn state(&self) -> OiState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: OiState) -> PyResult<()> {
        if state.0.len() > 60 || state.1.len() > 48 || state.2.len() > 336 || state.3.len() > 60 {
            return Err(PyValueError::new_err("invalid oi_tracker state"));
        }
        self.state = state;
        Ok(())
    }
}
