//! FundingActor calculator and publication state.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use crate::pynum::{py_round, py_fsum_builtin};

const KEYS: [&str; 10] = ["funding_rate_current", "funding_rate_annualized", "next_funding_time", "next_funding_countdown_s", "funding_direction", "funding_trend", "funding_hours_in_zone", "funding_prev_settlement", "funding_avg_recent", "funding_history"];
pub(crate) type Cached = (Vec<(f64, f64)>, f64, String, f64);
pub(crate) type FundingState = (Vec<(f64, f64)>, f64, f64, String, f64, bool, i128, Option<Vec<u8>>);
pub(crate) struct Funding { state: FundingState }
impl Default for Funding {
    fn default() -> Self { Self { state: (Vec::new(), 0.0, 0.0, "0".into(), 0.0, false, -500, None) } }
}
impl Funding {
    pub(crate) fn none_snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py); for key in KEYS { d.set_item(key, py.None())?; } Ok(d)
    }
    pub(crate) fn indicators<'py>(py: Python<'py>, cached: &Cached) -> PyResult<Bound<'py, PyDict>> {
        let (hist, rate, next, ts) = cached;
        let d = PyDict::new(py);
        let direction = if *rate > 0.0 { "long_pays" } else if *rate < 0.0 { "short_pays" } else { "neutral" };
        let next_int = py.import("builtins")?.getattr("int")?.call1((next,))?;
        let countdown = if next_int.is_truthy()? { let x: f64 = py.import("operator")?.getattr("sub")?.call1((&next_int, *ts))?.extract()?; let x = x / 1000.0; if x > 0.0 { x } else { 0.0 } } else { 0.0 };
        let trend = if hist.len() >= 2 { let delta = hist[hist.len()-1].0 - hist[0].0; if delta > 0.00001 { "rising" } else if delta < -0.00001 { "falling" } else { "flat" } } else { "flat" };
        let n = hist.iter().rev().take_while(|(r, _)| (*r >= 0.0) == (*rate >= 0.0)).count();
        let avg = if hist.is_empty() { 0.0 } else { py_round(py_fsum_builtin(&hist.iter().map(|x| x.0).collect::<Vec<_>>(), 0.0) / hist.len() as f64 * 100.0, 6)? };
        d.set_item(KEYS[0], py_round(*rate * 100.0, 6)?)?;
        d.set_item(KEYS[1], py_round(*rate * 3.0 * 365.0 * 100.0, 4)?)?;
        d.set_item(KEYS[2], next_int)?; d.set_item(KEYS[3], py_round(countdown, 1)?)?;
        d.set_item(KEYS[4], direction)?; d.set_item(KEYS[5], trend)?;
        d.set_item(KEYS[6], py_round(n as f64 * 1800.0 / 3600.0, 1)?)?;
        if hist.len() >= 16 { d.set_item(KEYS[7], py_round(hist[hist.len()-16].0 * 100.0, 6)?)?; } else { d.set_item(KEYS[7], py.None())?; }
        d.set_item(KEYS[8], avg)?;
        let history = PyList::empty(py);
        for (rate, ts) in hist { let h = PyDict::new(py); h.set_item("rate", py_round(*rate * 100.0, 6)?)?; h.set_item("timestamp", *ts)?; history.append(h)?; }
        d.set_item(KEYS[9], history)?; Ok(d)
    }
    pub(crate) fn writes(d: Bound<'_, PyDict>) -> Vec<(String, Py<PyAny>)> { d.iter().map(|(k,v)| (k.extract().unwrap(), v.unbind())).collect() }
    pub(crate) fn fallback(&self) -> (f64, String) { (self.state.4, self.state.3.clone()) }
    pub(crate) fn seed_row(&mut self, rate: f64, next: String, ts: f64) -> Cached {
        self.state.2 = rate; self.state.3 = next; self.state.4 = ts;
        let sec = ts / 1000.0;
        if sec - self.state.1 >= 1800.0 { if self.state.0.len() == 48 { self.state.0.remove(0); } self.state.0.push((rate, ts)); self.state.1 = sec; }
        (self.state.0.clone(), rate, self.state.3.clone(), ts)
    }
    pub(crate) fn set_cached(&mut self, data: Vec<u8>) { self.state.7 = Some(data); }
    pub(crate) fn set_has_data(&mut self, value: bool) { self.state.5 = value; }
    pub(crate) fn seed(&mut self, py: Python<'_>, events: &Bound<'_, PyList>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        if events.is_empty() { self.state.5 = false; return Ok(Self::writes(self.none_snapshot(py)?)); }
        let builtins = py.import("builtins")?;
        for ev in events {
            let get = ev.getattr("get")?;
            let rate: f64 = builtins.getattr("float")?.call1((get.call1(("funding_rate", 0.0))?,))?.extract()?;
            let next = builtins.getattr("int")?.call1((get.call1(("next_funding_time", 0))?,))?.str()?.to_str()?.to_owned();
            let value = get.call1(("timestamp",))?;
            let ts = if value.is_truthy()? { builtins.getattr("float")?.call1((value,))?.extract()? } else if self.state.4 != 0.0 { self.state.4 } else { builtins.getattr("float")?.call1((builtins.getattr("int")?.call1((&self.state.3,))?,))?.extract()? };
            self.state.2 = rate; self.state.3 = next; self.state.4 = ts;
            let sec = ts / 1000.0;
            if sec - self.state.1 >= 1800.0 { if self.state.0.len() == 48 { self.state.0.remove(0); } self.state.0.push((rate, ts)); self.state.1 = sec; }
            let result = (self.state.0.clone(), rate, self.state.3.clone(), ts);
            let indicators = Self::indicators(py, &result)?;
            self.state.7 = Some(py.import("pickle")?.call_method1("dumps", (indicators,))?.cast::<PyBytes>()?.as_bytes().to_vec());
        }
        self.state.5 = true; Ok(Self::writes(self.snapshot(py)?))
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        if self.state.5 {
            Ok(py.import("pickle")?.call_method1("loads", (PyBytes::new(py, self.state.7.as_ref().expect("funding result")),))?.cast_into::<PyDict>()?)
        } else { self.none_snapshot(py) }
    }
    pub(crate) fn trade(&mut self, py: Python<'_>, ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let ms = ns.div_euclid(1_000_000); if !self.state.5 || ms - self.state.6 < 500 { return Ok(Vec::new()); }
        self.state.6 = ms; Ok(Self::writes(self.snapshot(py)?))
    }
    pub(crate) fn bar(&mut self, py: Python<'_>, tf: &str, ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        if tf != "1h" || !self.state.5 { return Ok(Vec::new()); }
        let result = Self::writes(self.snapshot(py)?); self.state.6 = ns.div_euclid(1_000_000); Ok(result)
    }
    pub(crate) fn state(&self) -> FundingState { self.state.clone() }
    pub(crate) fn restore(&mut self, py: Python<'_>, state: FundingState) -> PyResult<()> {
        if state.0.len() > 48 || (state.5 && state.7.is_none()) { return Err(PyValueError::new_err("invalid funding state")); }
        if let Some(bytes) = &state.7 {
            let decoded = py.import("pickle").and_then(|p| p.call_method1("loads", (PyBytes::new(py, bytes),)))
                .map_err(|_| PyValueError::new_err("invalid funding state"))?;
            decoded.cast::<PyDict>().map_err(|_| PyValueError::new_err("invalid funding state"))?;
        }
        self.state = state; Ok(())
    }
}
