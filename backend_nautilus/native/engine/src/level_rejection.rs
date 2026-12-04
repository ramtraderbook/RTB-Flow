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
    fn update(&mut self, price: f64, now: f64) {
        if price == 0.0 || price <= 0.0 || now <= 0.0 { return; }
        if (self.state.2.0 || self.state.2.1) && self.state.2.4 > 0.0 && now - self.state.2.4 >= 120.0 {
            self.state.2 = (false, false, None, None, 0.0);
        }
        if self.state.1.0 && now - self.state.1.1 > 45.0 { self.close_window(); }
        if !self.state.1.0 {
            if let Some((level, kind)) = self.state.0.iter().find(|(level, _)| *level > 0.0 && (price - level).abs() / level * 100.0 <= 0.15).cloned() {
                self.state.1 = (true, now, level, kind, if price >= level { "FROM_ABOVE".into() } else { "FROM_BELOW".into() }, 0.0);
            }
            return;
        }
        let long = self.state.1.4 == "FROM_ABOVE" && self.state.1.5 >= 30.0;
        let short = self.state.1.4 == "FROM_BELOW" && self.state.1.5 <= -30.0;
        if long || short {
            self.state.2 = (long, short, Some(self.state.1.2), Some(self.state.1.3.clone()), now);
            self.close_window();
        }
    }
    fn close_window(&mut self) {
        self.state.1.0 = false; self.state.1.2 = 0.0; self.state.1.3.clear(); self.state.1.4.clear(); self.state.1.5 = 0.0;
    }
    fn writes(&self, py: Python<'_>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let indicators = self.indicators(py)?;
        let mut writes = Vec::new();
        for (key, value) in indicators.iter() {
            let key: String = key.extract()?;
            writes.push((key.clone(), value.clone().unbind()));
            for (tf, _) in super::TF { writes.push((format!("{key}_{tf}"), value.clone().unbind())); }
        }
        Ok(writes)
    }
    pub(crate) fn on_trade(&mut self, py: Python<'_>, ts: i128, price: f64, size: f64, maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> {
        if self.state.1.0 { if maker { self.state.1.5 -= size; } else { self.state.1.5 += size; } }
        self.state.3.1 = price;
        let now = ts as f64 / 1e9;
        if now - self.state.3.0 >= 0.25 {
            self.state.3.0 = now; self.update(price, now); return self.writes(py);
        }
        Ok(Vec::new())
    }
    pub(crate) fn set_levels(&mut self, mut levels: Vec<(f64, String)>) {
        levels.retain(|(price, _)| *price > 0.0);
        levels.extend(self.state.0.iter().filter(|(_, kind)| kind == "VWAP").cloned());
        self.state.0 = levels;
    }
    pub(crate) fn set_vwap(&mut self, price: f64) {
        self.state.0.retain(|(_, kind)| kind != "VWAP");
        if price > 0.0 { self.state.0.push((price, "VWAP".into())); }
    }
    pub(crate) fn has_price(&self) -> bool { self.state.3.1 > 0.0 }
    pub(crate) fn finish_bar(&mut self, py: Python<'_>, ts: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let now = ts as f64 / 1e9;
        self.update(self.state.3.1, now);
        self.state.3.0 = now;
        self.writes(py)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, tf: &str, ts: i128, values: &Bound<'_, PyAny>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        if tf != "1h" && tf != "4h" { return Ok(Vec::new()); }
        let builtins = py.import("builtins")?;
        let read = |key: String| -> PyResult<Option<f64>> {
            let value = values.call_method1("get", (key,))?;
            if !value.is_truthy()? { return Ok(None); }
            let number: f64 = builtins.getattr("float")?.call1((&value,))?.extract()?;
            Ok(if number > 0.0 { Some(number) } else { None })
        };
        let mut levels = Vec::new();
        for (kind, key) in [("VPOC", format!("footprint_vpoc_{tf}")), ("VAH", format!("footprint_vah_{tf}")), ("VAL", format!("footprint_val_{tf}")), ("NAKED_VPOC", format!("naked_vpoc_nearest_above_{tf}")), ("NAKED_VPOC", format!("naked_vpoc_nearest_below_{tf}"))] {
            if let Some(price) = read(key)? { levels.push((price, kind.to_string())); }
        }
        if !levels.is_empty() {
            levels.extend(self.state.0.iter().filter(|(_, kind)| kind == "VWAP").cloned());
            self.state.0 = levels;
        }
        if let Some(vwap) = read("vwap_session".into())? {
            self.state.0.retain(|(_, kind)| kind != "VWAP");
            self.state.0.push((vwap, "VWAP".into()));
        }
        if self.state.3.1 > 0.0 {
            let now = ts as f64 / 1e9;
            self.update(self.state.3.1, now);
            self.state.3.0 = now;
            return self.writes(py);
        }
        Ok(Vec::new())
    }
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
        let confirmed = state.2.0 || state.2.1;
        let invalid_result = (state.2.0 && state.2.1)
            || (confirmed && (state.2.2.is_none() || state.2.3.is_none()))
            || (!confirmed && (state.2.2.is_some() || state.2.3.is_some() || state.2.4 != 0.0));
        let invalid_watch = if state.1.0 {
            !["FROM_ABOVE", "FROM_BELOW"].contains(&state.1.4.as_str())
                || !["VPOC", "VAH", "VAL", "NAKED_VPOC", "VWAP"].contains(&state.1.3.as_str())
        } else {
            state.1.2 != 0.0 || !state.1.3.is_empty() || !state.1.4.is_empty() || state.1.5 != 0.0
        };
        if invalid_result || invalid_watch || state.0.iter().any(|(_, kind)| !["VPOC", "VAH", "VAL", "NAKED_VPOC", "VWAP"].contains(&kind.as_str())) {
            return Err(PyValueError::new_err("invalid level_rejection state"));
        }
        self.state = state;
        Ok(())
    }
}
