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
    pub(crate) fn on_trade(&mut self, ts: u64, price: f64, oi: Option<f64>) -> PyResult<()> {
        self.state.6 = price;
        let period = ts / 300_000 * 300_000;
        if period <= self.state.7 { return Ok(()); }
        self.state.7 = period;
        match oi {
            None => { self.state.9 = true; Ok(()) }
            Some(oi) => { self.state.9 = false; self.sample(oi, ts) }
        }
    }
    pub(crate) fn inject_live(&mut self, oi: f64, ts: u64) -> PyResult<()> {
        let period = ts / 300_000 * 300_000;
        if period <= self.state.7 { return Ok(()); }
        self.state.7 = period;
        self.sample(oi, ts)
    }
    fn sample(&mut self, oi: f64, ts: u64) -> PyResult<()> {
        let t = ts as f64;
        let price = self.state.6;
        self.state.0.push((crate::pynum::py_round(oi, 4)?, t, if price > 0.0 { Some(price) } else { None }));
        if self.state.0.len() > 60 { self.state.0.remove(0); }
        self.state.3.push((price, t));
        if self.state.3.len() > 60 { self.state.3.remove(0); }
        if t - self.state.4 >= 1_800_000.0 {
            self.state.1.push((crate::pynum::py_round(oi, 4)?, t));
            if self.state.1.len() > 48 { self.state.1.remove(0); }
            self.state.4 = t;
            if t - self.state.5 >= 1_800_000.0 {
                self.state.2.push(oi);
                if self.state.2.len() > 336 { self.state.2.remove(0); }
                self.state.5 = t;
            }
        }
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
