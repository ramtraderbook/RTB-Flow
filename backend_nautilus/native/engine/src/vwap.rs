//! VWAP checkpoint skeleton; calculation is implemented in a later step.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyType;
use std::sync::OnceLock;

static MISSING_SIM_TIME: OnceLock<Py<PyType>> = OnceLock::new();
pub(crate) fn init_exception(py: Python<'_>) -> PyResult<()> {
    let class = py.import("backend_nautilus.indicators.errors")?.getattr("MissingSimTimeError")?.cast_into::<PyType>()?.unbind();
    let _ = MISSING_SIM_TIME.set(class);
    Ok(())
}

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
    pub(crate) fn on_trade(&mut self, py: Python<'_>, ts_ms: i64, price: f64, qty: f64, _seller: bool) -> PyResult<Vec<(String, Py<PyAny>)>> {
        if ts_ms == 0 {
            return Err(PyErr::from_type(MISSING_SIM_TIME.get().expect("exception initialized").bind(py).clone(), ("VWAPMultiPeriod.update_trade() requiere trade['timestamp'] (sim-time). El Actor siempre lo inyecta — recibir 0/None indica un wiring bug, no una condición de runtime válida.",)));
        }
        let day = ts_ms.div_euclid(86_400_000);
        self.state.0[5] = price;
        if self.state.1 != Some(day) {
            for i in 0..5 { self.state.0[i] = 0.0; }
            self.state.1 = Some(day);
            self.state.5 = (None, None, f64::NEG_INFINITY);
            self.state.6.clear();
            self.state.7 = None;
        }
        let w = self.state.0[1] + qty;
        if w > 0.0 {
            let delta = price - self.state.0[3];
            self.state.0[3] += (qty / w) * delta;
            self.state.0[4] += qty * delta * (price - self.state.0[3]);
        }
        self.state.0[0] += price * qty;
        self.state.0[1] += qty;
        self.state.0[2] += price * price * qty;
        let session = if self.state.0[1] > 0.0 { self.state.0[0] / self.state.0[1] } else { 0.0 };
        let now = ts_ms as f64 / 1000.0;
        if now > 0.0 { self.state.0[6] = now; }
        let sd = if self.state.0[1] <= 0.0 || session <= 0.0 { 0.0 } else {
            let variance = self.state.0[4] / self.state.0[1];
            if variance > 0.0 { crate::pynum::py_pow(variance, 0.5)? } else { 0.0 }
        };
        if session > 0.0 {
            let levels = [session, session + sd, session - sd, session + 2.0 * sd, session - 2.0 * sd];
            for i in 0..5 {
                if (i == 0 || sd > 0.0) && !((price - levels[i]).abs() > 5.0) && now - self.state.4[i] >= 180.0 {
                    self.state.4[i] = now;
                }
            }
            if now > 0.0 {
                let side = if price > session { "ABOVE" } else { "BELOW" };
                if let Some(ref previous) = self.state.5.0 {
                    if previous != side {
                        if now - self.state.5.2 >= 180.0 {
                            self.state.5.1 = Some(if side == "ABOVE" { "LONG_RECLAIM" } else { "SHORT_RECLAIM" }.to_owned());
                            self.state.5.2 = now;
                        } else { self.state.5.1 = None; }
                    }
                }
                self.state.5.0 = Some(side.to_owned());
                let bucket = (now / 300.0).floor() as i64;
                if self.state.7 != Some(bucket) {
                    self.state.6.push((bucket, session));
                    if self.state.6.len() > 4 { self.state.6.remove(0); }
                    self.state.7 = Some(bucket);
                }
            }
        }
        if ts_ms - self.state.8 < 250 { return Ok(Vec::new()); }
        self.state.8 = ts_ms;
        self.indicators(py)
    }
    pub(crate) fn indicators(&self, py: Python<'_>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        if self.state.0[6] <= 0.0 {
            return Err(PyErr::from_type(MISSING_SIM_TIME.get().expect("exception initialized").bind(py).clone(), ("VWAPMultiPeriod.get_indicators() requiere que update_trade() haya sido llamado al menos una vez con sim-time válido. El Actor siempre llama update_trade() antes — _last_ts_s<=0 indica un wiring bug, no una condición de runtime válida.",)));
        }
        let price = self.state.0[5];
        let session = if self.state.0[1] > 0.0 { self.state.0[0] / self.state.0[1] } else { 0.0 };
        let sd = if self.state.0[1] <= 0.0 || session <= 0.0 { 0.0 } else {
            let variance = self.state.0[4] / self.state.0[1];
            if variance > 0.0 { crate::pynum::py_pow(variance, 0.5)? } else { 0.0 }
        };
        let mut writes: Vec<(String, Py<PyAny>)> = Vec::new();
        macro_rules! put { ($key:expr, $value:expr) => { writes.push(($key.to_owned(), $value.into_pyobject(py)?.into_any().unbind())); }; }
        let values = [session, self.state.3[0], self.state.3[1], self.state.3[2]];
        for (key, value) in ["vwap_session", "vwap_1m", "vwap_6m", "vwap_1y"].iter().zip(values) { put!(*key, crate::pynum::py_round(value, 2)?); }
        for (key, value) in ["price_vs_vwap_session_pct", "price_vs_vwap_1m_pct", "price_vs_vwap_6m_pct", "price_vs_vwap_1y_pct"].iter().zip(values) {
            put!(*key, if value == 0.0 || price == 0.0 { 0.0 } else { crate::pynum::py_round((price - value) / value * 100.0, 4)? });
        }
        for (key, value) in ["price_above_vwap_session", "price_above_vwap_1m", "price_above_vwap_6m", "price_above_vwap_1y"].iter().zip(values) {
            let obj = if value > 0.0 { (price > value).into_pyobject(py)?.to_owned().into_any().unbind() } else { py.None() };
            writes.push(((*key).to_owned(), obj));
        }
        let position = if session > 0.0 { Some(if price > session { "ABOVE" } else { "BELOW" }) } else { None };
        put!("vwap_session_position", position);
        for (key, value) in ["vwap_session_1sd_upper", "vwap_session_1sd_lower", "vwap_session_2sd_upper", "vwap_session_2sd_lower"].iter().zip([session + sd, session - sd, session + 2.0 * sd, session - 2.0 * sd]) { put!(*key, if session > 0.0 { crate::pynum::py_round(value, 2)? } else { 0.0 }); }
        for (key, last) in ["vwap_session_tap", "vwap_session_1sd_upper_tap", "vwap_session_1sd_lower_tap", "vwap_session_2sd_upper_tap", "vwap_session_2sd_lower_tap"].iter().zip(self.state.4.iter()) {
            writes.push(((*key).to_owned(), (self.state.0[6] - last < 180.0 && *last > 0.0).into_pyobject(py)?.to_owned().into_any().unbind()));
        }
        let reclaim = if self.state.0[6] - self.state.5.2 < 180.0 { self.state.5.1.as_deref() } else { None };
        put!("vwap_session_reclaim", reclaim);
        let stretch = if session == 0.0 || sd <= 0.0 { None } else if price > session + 2.0 * sd { Some("STRETCHED_ABOVE_2SD") } else if price > session + sd { Some("STRETCHED_ABOVE_1SD") } else if price < session - 2.0 * sd { Some("STRETCHED_BELOW_2SD") } else if price < session - sd { Some("STRETCHED_BELOW_1SD") } else { Some("NORMAL") };
        put!("vwap_session_stretch", stretch);
        let slope = if self.state.6.len() == 4 && self.state.6[3].0 - self.state.6[0].0 == 3 && self.state.6[0].1 != 0.0 {
            let bps = (self.state.6[3].1 - self.state.6[0].1) / self.state.6[0].1 * 1e4;
            Some(if bps > 2.0 { "RISING" } else if bps < -2.0 { "FALLING" } else { "FLAT" })
        } else { None };
        put!("vwap_session_slope", slope);
        Ok(writes)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, tf: &str, ts_event_ns: i128, ts_init_ns: i128, open: f64, high: f64, low: f64, close: f64, volume: f64) -> PyResult<Vec<(String, Py<PyAny>)>> {
        if tf != "1D" { return Ok(Vec::new()); }
        self.state.2[2].push((open, high, low, close, volume));
        if self.state.2[2].len() > 365 { self.state.2[2].remove(0); }
        for (i, length) in [(0, 30), (1, 180)] {
            let start = self.state.2[2].len().saturating_sub(length);
            self.state.2[i] = self.state.2[2][start..].to_vec();
        }
        for (i, rows) in self.state.2.iter().enumerate() {
            let mut pv = 0.0;
            let mut qty = 0.0;
            for &(_, h, l, c, v) in rows { pv += ((h + l + c) / 3.0) * v; qty += v; }
            self.state.3[i] = if qty > 0.0 { pv / qty } else { 0.0 };
        }
        if self.state.0[6] <= 0.0 && volume == 0.0 { return Ok(Vec::new()); }
        if self.state.0[6] <= 0.0 {
            return Err(PyErr::from_type(MISSING_SIM_TIME.get().expect("exception initialized").bind(py).clone(), ("VWAPMultiPeriod.get_indicators() requiere que update_trade() haya sido llamado al menos una vez con sim-time válido. El Actor siempre llama update_trade() antes — _last_ts_s<=0 indica un wiring bug, no una condición de runtime válida.",)));
        }
        let mut writes = self.indicators(py)?;
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        self.state.8 = ts_event_ns.div_euclid(1_000_000) as i64;
        let indicators = pyo3::types::PyDict::new(py);
        for (key, value) in &writes { indicators.set_item(key, value)?; }
        let snapshot = pyo3::types::PyDict::new(py);
        snapshot.set_item("instrument_id", "BTCUSDT-PERP.BINANCE")?;
        snapshot.set_item("ts_event", ts_event_ns)?;
        snapshot.set_item("ts_init", ts_init_ns)?;
        snapshot.set_item("indicators", indicators)?;
        writes.push(("__data__".to_owned(), snapshot.into_any().unbind()));
        Ok(writes)
    }
    pub(crate) fn state(&self) -> VwapState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: VwapState) -> PyResult<()> {
        if state.0.len() != 7 || state.2.len() != 3 || state.2.iter().zip([30, 180, 365]).any(|(v, n)| v.len() > n) || state.3.len() != 3 || state.4.len() != 5 || state.6.len() > 4
            || !matches!(state.5.0.as_deref(), None | Some("ABOVE" | "BELOW"))
            || !matches!(state.5.1.as_deref(), None | Some("LONG_RECLAIM" | "SHORT_RECLAIM")) {
            return Err(PyValueError::new_err("invalid vwap state"));
        }
        self.state = state;
        Ok(())
    }
}
