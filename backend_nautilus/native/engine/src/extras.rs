//! State skeleton for the aggTrade order-flow extras calculator.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

// Bucket, UTC day, completed imbalances, history, count, last imbalance,
// VPIN value, percentile, toxicity, footprints, closed snapshots, last price.
pub(crate) type ExtrasState = ((f64, f64), Option<i64>, Vec<f64>, Vec<f64>, u64, Option<f64>, Option<f64>, Option<f64>, Option<bool>, Option<String>, (Vec<Vec<(f64, f64, f64)>>, Vec<bool>, Option<f64>));

pub(crate) struct Extras { state: ExtrasState }
impl Default for Extras {
    fn default() -> Self {
        Self { state: ((0.0, 0.0), None, Vec::new(), Vec::new(), 0, None, None, None, None, None, (vec![Vec::new(); 5], vec![false; 5], None)) }
    }
}
impl Extras {
    pub(crate) fn state(&self) -> ExtrasState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: ExtrasState) -> PyResult<()> {
        if state.2.len() > 50 || state.3.len() > 500 || state.10.0.len() != 5 || state.10.1.len() != 5 {
            return Err(PyValueError::new_err("invalid extras state"));
        }
        self.state = state; Ok(())
    }
    pub(crate) fn seed(&mut self) { *self = Self::default(); }
    pub(crate) fn on_trade(&mut self, _py: Python<'_>, _event: i64, _init: i64, _price: f64, _size: f64, _maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> { Ok(Vec::new()) }
    pub(crate) fn on_bar(&mut self, _py: Python<'_>, _tf: &str, _event: i64, _init: i64) -> PyResult<Vec<(String, Py<PyAny>)>> { Ok(Vec::new()) }
    pub(crate) fn indicators<'py>(&self, py: Python<'py>) -> Bound<'py, PyDict> { PyDict::new(py) }
}
