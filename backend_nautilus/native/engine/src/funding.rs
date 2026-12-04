//! FundingActor state and calculator hosted by the shared indicator engine.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

const KEYS: [&str; 10] = ["funding_rate_current", "funding_rate_annualized", "next_funding_time", "next_funding_countdown_s", "funding_direction", "funding_trend", "funding_hours_in_zone", "funding_prev_settlement", "funding_avg_recent", "funding_history"];

// History, sampling clock, last rate, next time, last timestamp, data flag,
// and actor publication clock. Cached result will be added with the port.
pub(crate) type FundingState = (Vec<(f64, f64)>, f64, f64, i128, f64, bool, i128);

pub(crate) struct Funding { state: FundingState }
impl Default for Funding {
    fn default() -> Self { Self { state: (Vec::new(), 0.0, 0.0, 0, 0.0, false, -500) } }
}
impl Funding {
    pub(crate) fn none_snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for key in KEYS { result.set_item(key, py.None())?; }
        Ok(result)
    }
    pub(crate) fn empty_seed(&mut self, py: Python<'_>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        self.state.5 = false;
        Ok(self.none_snapshot(py)?.iter().map(|(key, value)| (key.extract::<String>().unwrap(), value.unbind())).collect())
    }
    pub(crate) fn state(&self) -> FundingState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: FundingState) -> PyResult<()> {
        if state.0.len() > 48 { return Err(PyValueError::new_err("invalid funding state")); }
        self.state = state;
        Ok(())
    }
}
