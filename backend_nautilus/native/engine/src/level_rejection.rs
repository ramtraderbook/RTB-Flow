//! Level rejection state skeleton; calculation follows in a later step.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

// Reference levels; watch window; result; actor throttle and last price.
pub(crate) type LevelRejectionState = (Vec<(f64, String)>, (bool, f64, f64, String, String, f64), (bool, bool, Option<f64>, Option<String>, f64), (f64, f64));

pub(crate) struct LevelRejection { state: LevelRejectionState }
impl Default for LevelRejection {
    fn default() -> Self {
        Self { state: (Vec::new(), (false, 0.0, 0.0, String::new(), String::new(), 0.0), (false, false, None, None, 0.0), (-0.25, 0.0)) }
    }
}
impl LevelRejection {
    pub(crate) fn seed(&mut self) {}
    pub(crate) fn on_trade(&mut self, _ts: i64, _price: f64, _size: f64, _maker: bool) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    pub(crate) fn on_bar(&mut self, _tf: &str, _ts: i64, _values: &Bound<'_, PyAny>) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    pub(crate) fn indicators<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("level_rejection_long", self.state.2.0)?;
        d.set_item("level_rejection_short", self.state.2.1)?;
        d.set_item("level_rejection_level", self.state.2.2)?;
        d.set_item("level_rejection_type", &self.state.2.3)?;
        d.set_item("level_rejection_watching", self.state.1.0)?;
        d.set_item("level_rejection_watch_type", if self.state.1.0 { Some(&self.state.1.3) } else { None })?;
        Ok(d)
    }
    pub(crate) fn state(&self) -> LevelRejectionState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: LevelRejectionState) -> PyResult<()> {
        if state.0.iter().any(|(_, kind)| !["VPOC", "VAH", "VAL", "NAKED_VPOC", "VWAP"].contains(&kind.as_str())) {
            return Err(PyValueError::new_err("invalid level_rejection state"));
        }
        self.state = state;
        Ok(())
    }
}
