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
    pub(crate) fn seed(&mut self, rows: Vec<std::collections::HashMap<String, f64>>) -> PyResult<()> {
        let mut incoming = Vec::with_capacity(rows.len());
        for row in rows {
            let get = |key: &str| row.get(key).copied().ok_or_else(|| PyValueError::new_err(format!("missing kline field: {key}")));
            incoming.push((row.get("open").copied().unwrap_or(0.0), get("high")?, get("low")?, get("close")?, get("volume")?));
        }
        for row in incoming {
            self.state.2[2].push(row);
            if self.state.2[2].len() > 365 { self.state.2[2].remove(0); }
        }
        for (index, length) in [(1, 180), (0, 30)] {
            let start = self.state.2[2].len().saturating_sub(length);
            let recent = self.state.2[2][start..].to_vec();
            self.state.2[index].extend(recent);
            let excess = self.state.2[index].len().saturating_sub(length);
            self.state.2[index].drain(..excess);
        }
        for (index, history) in self.state.2.iter().enumerate() {
            let mut pv = 0.0;
            let mut volume = 0.0;
            for &(_, high, low, close, qty) in history {
                pv += ((high + low + close) / 3.0) * qty;
                volume += qty;
            }
            self.state.3[index] = if volume > 0.0 { pv / volume } else { 0.0 };
        }
        Ok(())
    }
    pub(crate) fn state(&self) -> VwapState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: VwapState) -> PyResult<()> {
        if state.0.len() != 7 || state.2.len() != 3 || state.2.iter().zip([30, 180, 365]).any(|(v, n)| v.len() > n) || state.3.len() != 3 || state.4.len() != 5 || state.6.len() > 4 {
            return Err(PyValueError::new_err("invalid vwap state"));
        }
        self.state = state;
        Ok(())
    }
}
