//! Absorption calculator state; behavior is implemented in subsequent steps.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

// Current buffers, per-timeframe history, last live publication and seeded flags.
pub(crate) type AbsorptionState = (Vec<(f64, f64, f64, f64, bool)>, Vec<Vec<(f64, f64, f64, f64, f64, Option<f64>, Option<f64>, bool, bool)>>, i64, Vec<bool>);

pub(crate) struct Absorption { state: AbsorptionState }
impl Default for Absorption {
    fn default() -> Self {
        Self { state: (vec![(0.0, 0.0, 0.0, 0.0, false); 5], vec![Vec::new(); 5], -1000, vec![false; 5]) }
    }
}
impl Absorption {
    pub(crate) fn on_trade(&mut self, py: Python<'_>, ts: i64, price: f64, size: f64, maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> {
        for current in &mut self.state.0 {
            if !current.4 { current.2 = price; current.4 = true; }
            current.3 = price;
            if maker { current.1 += size; } else { current.0 += size; }
        }
        if ts - self.state.2 < 1000 { return Ok(Vec::new()); }
        self.state.2 = ts;
        let mut writes = Vec::new();
        for (i, (tf, _)) in super::TF.iter().enumerate() {
            let history = &self.state.1[i];
            let current = self.state.0[i];
            if history.len() < 5 || !current.4 || current.0 + current.1 == 0.0 { continue; }
            let delta = current.0 - current.1;
            let pct = if current.2 > 0.0 { (current.3 - current.2) / current.2 * 100.0 } else { 0.0 };
            let recent = &history[history.len().saturating_sub(20)..];
            let rank = recent.iter().filter(|bar| bar.0.abs() < delta.abs()).count() as f64 / recent.len() as f64 * 100.0;
            let limit = [0.08, 0.12, 0.20, 0.40, 0.80][i];
            let valid = rank >= 75.0 && pct.abs() <= limit && current.0 + current.1 > 0.0;
            let d = PyDict::new(py);
            d.set_item(format!("absorption_buy_live_{tf}"), valid && delta < 0.0)?;
            d.set_item(format!("absorption_sell_live_{tf}"), valid && delta > 0.0)?;
            for (key, value) in d.iter() { writes.push((key.extract()?, value.unbind())); }
        }
        Ok(writes)
    }
    pub(crate) fn state(&self) -> AbsorptionState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: AbsorptionState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.3.len() != 5 || state.1.iter().zip([96, 64, 24, 42, 30]).any(|(h, n)| h.len() > n) {
            return Err(PyValueError::new_err("invalid absorption state"));
        }
        self.state = state;
        Ok(())
    }
}
