//! NetPositionsActor's passive cursor and streaming calculator.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyString};
use crate::pynum::{py_round, py_fsum_builtin};

pub(crate) type Row = (i128, f64, f64, f64, f64);
type Sample = (f64, f64, f64, i128);
type ResultState = (f64, f64, f64, String, String, Option<f64>, String, String, f64, f64, i128);
pub(crate) type NetPositionsState = (Vec<Sample>, Vec<f64>, Vec<f64>, f64, f64, Option<ResultState>, bool, i128, f64, Option<Py<PyList>>, usize);
pub(crate) struct NetPositions { state: NetPositionsState, cached_obj: Option<Py<PyDict>> }
impl Default for NetPositions {
    fn default() -> Self { Self { state: (vec![], vec![], vec![], 0.0, 0.0, None, false, -500, 0.0, None, 0), cached_obj: None } }
}
fn validate_timestamp(timestamp: i128) -> PyResult<()> {
    if timestamp.unsigned_abs() > (1_u128 << 53) { return Err(PyValueError::new_err("net_positions timestamp exceeds float precision")); }
    Ok(())
}
pub(crate) fn validate_pending_precision(events: &Bound<'_, PyList>) -> PyResult<()> {
    for event in events.iter() {
        if let Ok(row) = event.cast::<PyDict>() {
            if let Some(value) = row.get_item("timestamp")? {
                let timestamp = if value.is_exact_instance_of::<PyInt>() {
                    Some(value.extract::<i128>().map_err(|_| PyValueError::new_err("net_positions timestamp exceeds float precision"))?)
                } else if value.is_exact_instance_of::<PyFloat>() {
                    let ts: f64 = value.extract()?;
                    if ts.is_finite() && ts.abs() > (1_u64 << 53) as f64 { return Err(PyValueError::new_err("net_positions timestamp exceeds float precision")); }
                    None
                } else if value.is_exact_instance_of::<PyString>() {
                    let text: String = value.extract()?;
                    match text.parse::<i128>() {
                        Ok(ts) => Some(ts),
                        Err(error) if matches!(error.kind(), std::num::IntErrorKind::PosOverflow | std::num::IntErrorKind::NegOverflow) => return Err(PyValueError::new_err("net_positions timestamp exceeds float precision")),
                        Err(_) => None,
                    }
                } else { None };
                if let Some(ts) = timestamp { validate_timestamp(ts)?; }
            }
        }
    }
    Ok(())
}
fn trend(values: &[f64]) -> &'static str {
    let n = values.len(); if n < 3 { return "flat"; }
    let x = (n - 1) as f64 / 2.0;
    let y = py_fsum_builtin(values, 0.0) / n as f64;
    let nums: Vec<f64> = values.iter().enumerate().map(|(i,v)| (i as f64 - x) * (v - y)).collect();
    let dens: Vec<f64> = (0..n).map(|i| (i as f64 - x).powi(2)).collect();
    let den = py_fsum_builtin(&dens, 0.0);
    if den == 0.0 { return "flat"; }
    let slope = py_fsum_builtin(&nums, 0.0) / den;
    let pct = if y > 0.0 { slope / y * 100.0 } else { 0.0 };
    if pct > 0.1 { "rising" } else if pct < -0.1 { "falling" } else { "flat" }
}
impl NetPositions {
    pub(crate) fn state(&self, py: Python<'_>) -> NetPositionsState {
        let s = &self.state;
        (s.0.clone(), s.1.clone(), s.2.clone(), s.3, s.4, s.5.clone(), s.6, s.7, s.8, s.9.as_ref().map(|v| v.clone_ref(py)), s.10)
    }
    pub(crate) fn cached(&self, py: Python<'_>) -> Option<Py<PyDict>> { self.cached_obj.as_ref().map(|value| value.clone_ref(py)) }
    pub(crate) fn restore(&mut self, py: Python<'_>, state: NetPositionsState, cached: Option<Py<PyDict>>) -> PyResult<()> {
        if state.0.len() > 100 || state.1.len() > 168 || state.2.len() > 100 || state.10 > state.9.as_ref().map_or(0, |v| v.bind(py).len()) || (state.6 && (state.5.is_none() || cached.is_none())) { return Err(PyValueError::new_err("invalid net_positions state")); }
        for sample in &state.0 { validate_timestamp(sample.3)?; }
        if let Some(events) = &state.9 { validate_pending_precision(events.bind(py))?; }
        self.state = state;
        self.cached_obj = cached;
        Ok(())
    }
    pub(crate) fn parse_row(row: &Bound<'_, PyAny>) -> PyResult<Row> {
        let d = row.cast::<PyDict>()?;
        let builtins = row.py().import("builtins")?;
        let get = |key: &str| -> PyResult<f64> { match d.get_item(key)? { Some(v) => builtins.getattr("float")?.call1((v,))?.extract(), None => Ok(0.0) } };
        let long = get("longAccount")?; let short = get("shortAccount")?; let ratio = get("longShortRatio")?; let price = get("price")?;
        let value = d.get_item("timestamp")?.ok_or_else(|| pyo3::exceptions::PyKeyError::new_err("timestamp"))?;
        let timestamp: i128 = builtins.getattr("int")?.call1((value,))?.extract()?;
        validate_timestamp(timestamp)?;
        Ok((timestamp, long, short, ratio, price))
    }
    pub(crate) fn seed(&mut self, events: Py<PyList>) -> Vec<(String, Py<PyAny>)> {
        self.state.9 = Some(events); self.state.10 = 0; vec![]
    }
    pub(crate) fn pending(&self, py: Python<'_>) -> Option<(Py<PyList>, usize, f64)> {
        self.state.9.as_ref().map(|events| (events.clone_ref(py), self.state.10, self.state.8))
    }
    pub(crate) fn set_price(&mut self, price: f64) { self.state.8 = price; }
    pub(crate) fn feed_recorded(&mut self, py: Python<'_>, row: Row) -> PyResult<()> {
        self.feed(row)?; self.state.6 = true; self.cached_obj = Some(self.build_snapshot(py)?.unbind()); self.state.10 += 1; Ok(())
    }
    fn feed(&mut self, row: Row) -> PyResult<()> {
        let (ts, long, short, ratio, price) = row;
        let long = long * 100.0; let short = short * 100.0;
        self.state.4 = price;
        if self.state.2.len() == 100 { self.state.2.remove(0); } self.state.2.push(price);
        if self.state.0.len() == 100 { self.state.0.remove(0); } self.state.0.push((ratio, long, short, ts));
        if ts as f64 - self.state.3 >= 3_600_000.0 { if self.state.1.len() == 168 { self.state.1.remove(0); } self.state.1.push(ratio); self.state.3 = ts as f64; }
        let vals: Vec<f64> = self.state.0.iter().map(|s| s.0).collect();
        let t1 = if vals.len() >= 6 { trend(&vals[vals.len().saturating_sub(12)..]) } else { "flat" };
        let t4 = if vals.len() >= 12 { trend(&vals[vals.len().saturating_sub(48)..]) } else { "flat" };
        let pct = if self.state.1.len() >= 24 {
            let mut min = self.state.1[0]; let mut max = min;
            for v in &self.state.1[1..] { if *v < min { min = *v; } if *v > max { max = *v; } }
            let range = max - min; Some(if range > 0.0 { py_round((ratio - min) / range * 100.0, 1)? } else { 50.0 })
        } else { None };
        let (typ, signal, rc, pc) = if vals.len() < 10 || self.state.2.len() < 10 { ("NEUTRAL", "NEUTRAL", 0.0, 0.0) } else {
            let ri = vals.len().saturating_sub(48); let pi = self.state.2.len().saturating_sub(48);
            let rc = ratio - vals[ri]; let ref_price = self.state.2[pi];
            let pc = if ref_price > 0.0 { (price - ref_price) / ref_price * 100.0 } else { 0.0 };
            let (typ, signal) = if rc > 0.05 && pc < -0.5 { ("BULLISH_DIVERGENCE", "WHALES_BUYING_DIP") } else if rc < -0.05 && pc > 0.5 { ("BEARISH_DIVERGENCE", "WHALES_SELLING_PUMP") } else if rc > 0.05 && pc > 0.5 { ("BULLISH_CONFIRMATION", "TREND_CONFIRM") } else if rc < -0.05 && pc < -0.5 { ("BEARISH_CONFIRMATION", "TREND_CONFIRM") } else { ("NEUTRAL", "NEUTRAL") };
            (typ, signal, py_round(rc, 4)?, py_round(pc, 2)?)
        };
        self.state.5 = Some((py_round(ratio, 4)?, py_round(long, 2)?, py_round(short, 2)?, t1.into(), t4.into(), pct, typ.into(), signal.into(), rc, pc, ts)); Ok(())
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        if self.state.6 { return Ok(self.cached_obj.as_ref().expect("net positions result").bind(py).clone()); }
        self.build_snapshot(py)
    }
    fn build_snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        let keys = ["net_ls_ratio", "net_long_pct", "net_short_pct", "net_trend_1h", "net_trend_4h", "net_percentile_7d", "net_divergence", "timestamp"];
        if !self.state.6 { for key in keys { d.set_item(key, py.None())?; } return Ok(d); }
        let r = self.state.5.as_ref().expect("net positions result");
        d.set_item(keys[0], r.0)?; d.set_item(keys[1], r.1)?; d.set_item(keys[2], r.2)?; d.set_item(keys[3], &r.3)?; d.set_item(keys[4], &r.4)?; d.set_item(keys[5], r.5)?;
        let div = PyDict::new(py); div.set_item("type", &r.6)?; div.set_item("signal", &r.7)?; div.set_item("ratio_change", r.8)?; div.set_item("price_change_pct", r.9)?;
        d.set_item(keys[6], div)?; d.set_item(keys[7], r.10)?; Ok(d)
    }
    fn writes(&self, py: Python<'_>) -> PyResult<Vec<(String, Py<PyAny>)>> { Ok(self.snapshot(py)?.iter().map(|(k,v)| (k.extract().unwrap(), v.unbind())).collect()) }
    pub(crate) fn trade(&mut self, py: Python<'_>, ns: i128, price: f64) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let ms = ns.div_euclid(1_000_000); self.state.8 = price;
        if !self.state.6 || ms - self.state.7 < 500 { return Ok(vec![]); }
        self.state.7 = ms; self.writes(py)
    }
    pub(crate) fn bar(&mut self, py: Python<'_>, tf: &str, ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        if tf != "1h" { return Ok(vec![]); } let ms = ns.div_euclid(1_000_000);
        if !self.state.6 { return Ok(vec![]); } let writes = self.writes(py)?; self.state.7 = ms; Ok(writes)
    }
    pub(crate) fn data(&mut self, py: Python<'_>, row: Row) -> PyResult<Vec<(String, Py<PyAny>)>> {
        self.feed(row)?; self.state.6 = true; self.cached_obj = Some(self.build_snapshot(py)?.unbind()); self.writes(py)
    }
}
