//! Checkpointable CVD actor state; computation is not implemented yet.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

type HistoryEntry = (f64, f64, f64);
pub(crate) type CvdState = (Vec<f64>, Vec<Vec<HistoryEntry>>, f64, Vec<u64>, Option<i64>, Option<i64>, Option<i64>);

pub(crate) struct Cvd {
    values: [f64; 5],
    history: [Vec<HistoryEntry>; 5],
    current_price: f64,
    bars_since_reset: [u64; 5],
    last_date: Option<i64>,
    last_weekly_reset: Option<i64>,
    last_quarterly_reset: Option<i64>,
}
impl Default for Cvd {
    fn default() -> Self { Self { values: [0.0; 5], history: Default::default(), current_price: 0.0, bars_since_reset: [0; 5], last_date: None, last_weekly_reset: None, last_quarterly_reset: None } }
}
impl Cvd {
    pub(crate) fn state(&self) -> CvdState { (self.values.to_vec(), self.history.to_vec(), self.current_price, self.bars_since_reset.to_vec(), self.last_date, self.last_weekly_reset, self.last_quarterly_reset) }
    pub(crate) fn restore(&mut self, s: CvdState) -> PyResult<()> {
        if s.0.len() != 5 || s.1.len() != 5 || s.3.len() != 5 || s.1.iter().zip([96,64,24,42,30]).any(|(h, n)| h.len() > n) { return Err(PyValueError::new_err("invalid cvd state")); }
        self.values = s.0.try_into().unwrap(); self.history = s.1.try_into().unwrap(); self.current_price = s.2; self.bars_since_reset = s.3.try_into().unwrap(); self.last_date = s.4; self.last_weekly_reset = s.5; self.last_quarterly_reset = s.6; Ok(())
    }
}
