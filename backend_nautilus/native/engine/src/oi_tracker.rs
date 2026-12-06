//! Checkpointable skeleton for the OI tracker actor.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use crate::pynum::{py_round, py_fsum_builtin, py_pow};
type PyValue = Py<PyAny>;
type Writes = Vec<(String, PyValue)>;

fn window(history: &[(f64, f64)], start: f64, end: f64) -> Vec<f64> {
    history.iter().filter(|x| start <= x.1 && x.1 <= end).map(|x| x.0).collect()
}
fn find(history: &[(f64, f64)], target: f64, tolerance: f64) -> Option<f64> {
    let mut best: Option<(f64, f64)> = None;
    for &(value, ts) in history {
        let distance = (ts - target).abs();
        if best.is_none() || distance < best.unwrap().1 { best = Some((value, distance)); }
    }
    best.filter(|x| x.1 <= tolerance).map(|x| x.0)
}
fn trend(values: &[f64]) -> PyResult<&'static str> {
    let n = values.len();
    if n < 3 { return Ok("flat"); }
    let xm = (n - 1) as f64 / 2.0;
    let ym = py_fsum_builtin(values, 0.0) / n as f64;
    let numerator: Vec<f64> = values.iter().enumerate().map(|(i, v)| (i as f64 - xm) * (v - ym)).collect();
    let denominator: Vec<f64> = (0..n).map(|i| py_pow(i as f64 - xm, 2.0)).collect::<PyResult<_>>()?;
    let denom = py_fsum_builtin(&denominator, 0.0);
    if denom == 0.0 { return Ok("flat"); }
    let slope = py_fsum_builtin(&numerator, 0.0) / denom;
    let pct = if ym > 0.0 { slope / ym * 100.0 } else { 0.0 };
    Ok(if pct > 0.05 { "rising" } else if pct < -0.05 { "falling" } else { "flat" })
}
fn calc_divergence(py: Python<'_>, history: &[(f64, f64, Option<f64>)], current_price: f64, change: Option<f64>, ts: f64) -> PyResult<PyValue> {
    let prices: Vec<(f64, f64)> = history.iter().filter_map(|x| x.2.map(|price| (price, x.1))).collect();
    let reference = find(&prices, ts - 3_600_000.0, 600_000.0);
    let price_change = match reference {
        Some(price) if price > 0.0 && current_price > 0.0 => Some(py_round((current_price - price) / price * 100.0, 4)?),
        _ => None,
    };
    let oi_up = change.is_some_and(|x| x > 0.3);
    let oi_down = change.is_some_and(|x| x < -0.3);
    let price_up = price_change.is_some_and(|x| x > 0.15);
    let price_down = price_change.is_some_and(|x| x < -0.15);
    let (kind, signal) = if oi_up && price_down { ("OI_UP_PRICE_DOWN", "SHORT_SQUEEZE_RISK") }
        else if oi_up && price_up { ("OI_UP_PRICE_UP", "TREND_CONFIRM") }
        else if oi_down && price_up { ("OI_DOWN_PRICE_UP", "SHORT_COVERING") }
        else if oi_down && price_down { ("OI_DOWN_PRICE_DOWN", "CAPITULATION") }
        else { ("NEUTRAL", "NEUTRAL") };
    let d = PyDict::new(py);
    d.set_item("type", kind)?; d.set_item("signal", signal)?;
    d.set_item("oi_change_pct", change.unwrap_or(0.0))?; d.set_item("price_change_pct", price_change.unwrap_or(0.0))?;
    Ok(d.into_any().unbind())
}
fn calc_flush(py: Python<'_>, history: &[(f64, f64, Option<f64>)], current_price: f64, oi: f64, ts: f64) -> PyResult<PyValue> {
    let mut detected = false;
    let mut magnitude = 0.0;
    let mut direction: Option<&str> = None;
    let mut minutes = 0i64;
    if history.len() >= 2 {
        let recent: Vec<_> = history.iter().filter(|x| ts - 300_000.0 <= x.1 && x.1 <= ts).collect();
        let mut maximum = if recent.is_empty() { history.last().unwrap() } else { recent[0] };
        for entry in recent.iter().skip(1) { if entry.0 > maximum.0 { maximum = entry; } }
        let drop = if maximum.0 > 0.0 { (maximum.0 - oi) / maximum.0 * 100.0 } else { 0.0 };
        if drop > 1.5 {
            let window = py_round((ts - maximum.1) / 60_000.0, 0)?;
            if window <= 5.0 {
                if let Some(price) = maximum.2.filter(|p| *p != 0.0) {
                    if current_price > 0.0 {
                        if current_price < price { direction = Some("LONG_LIQUIDATION"); }
                        else if current_price > price { direction = Some("SHORT_LIQUIDATION"); }
                    }
                }
                detected = true; magnitude = py_round(drop, 4)?; minutes = window as i64;
            }
        }
    }
    let d = PyDict::new(py);
    d.set_item("detected", detected)?; d.set_item("magnitude_pct", magnitude)?;
    d.set_item("direction", direction)?; d.set_item("window_minutes", minutes)?;
    Ok(d.into_any().unbind())
}
fn extrema(values: &[f64], fallback: f64) -> (f64, f64) {
    let Some((&first, rest)) = values.split_first() else { return (fallback, fallback); };
    let (mut low, mut high) = (first, first);
    for &v in rest { if v < low { low = v; } if v > high { high = v; } }
    (low, high)
}

// short history (OI, timestamp, optional price), long history, weekly OI,
// price history, sampling timestamps, current price, period and actor flags.
pub(crate) type OiState = (Vec<(f64, f64, Option<f64>)>, Vec<(f64, f64)>, Vec<f64>, Vec<(f64, f64)>, f64, f64, f64, i128, bool, bool);
#[derive(Clone, Default)]
pub(crate) struct OiTracker { state: OiState }
impl OiTracker {
    pub(crate) fn seed(&mut self, date_from_ms: u64, lookup: std::collections::HashMap<u64, f64>) -> PyResult<()> {
        if self.state.8 { return Ok(()); }
        self.state.8 = true;
        let end = if date_from_ms > 0 { date_from_ms } else { lookup.keys().copied().max().unwrap_or(0) };
        let start = if date_from_ms > 0 { end.saturating_sub(7 * 86_400_000) } else { 0 };
        let mut entries: Vec<(u64, f64)> = lookup.into_iter().filter(|(ts, _)| *ts >= start && *ts < end).collect();
        entries.sort_by_key(|x| x.0);
        let mut last = 0u64;
        for &(ts, oi) in &entries {
            if ts - last >= 1_800_000 {
                self.state.2.push(oi);
                if self.state.2.len() > 336 { self.state.2.remove(0); }
                self.state.1.push((crate::pynum::py_round(oi, 4)?, ts as f64));
                if self.state.1.len() > 48 { self.state.1.remove(0); }
                last = ts;
            }
        }
        for &(ts, oi) in &entries[entries.len().saturating_sub(60)..] {
            self.state.0.push((crate::pynum::py_round(oi, 4)?, ts as f64, None));
        }
        if let Some((_, ts)) = self.state.1.last() { self.state.4 = *ts; self.state.5 = *ts; }
        Ok(())
    }
    pub(crate) fn on_trade(&mut self, py: Python<'_>, ts: u64, price: f64, oi: Option<f64>) -> PyResult<Writes> {
        if !self.begin_trade(ts, price) { return Ok(Vec::new()); }
        self.finish_trade(py, ts, oi)
    }
    pub(crate) fn begin_trade(&mut self, ts: u64, price: f64) -> bool {
        self.state.6 = price;
        let period = (ts / 300_000 * 300_000) as i128;
        if period <= self.state.7 { return false; }
        self.state.7 = period;
        true
    }
    pub(crate) fn finish_trade(&mut self, py: Python<'_>, ts: u64, oi: Option<f64>) -> PyResult<Writes> {
        match oi {
            None => { self.state.9 = true; Ok(Vec::new()) }
            Some(oi) => { self.state.9 = false; self.sample(oi, ts as f64)?; self.compute_indicators(py, oi, ts as f64) }
        }
    }
    pub(crate) fn claim_live(&mut self, period: i128) -> bool {
        if period <= self.state.7 { return false; }
        self.state.7 = period;
        true
    }
    pub(crate) fn push_short(&mut self, oi: f64, ts: f64) {
        let price = self.state.6;
        self.state.0.push((oi, ts, if price > 0.0 { Some(price) } else { None }));
        if self.state.0.len() > 60 { self.state.0.remove(0); }
    }
    pub(crate) fn push_price(&mut self, ts: f64) {
        self.state.3.push((self.state.6, ts));
        if self.state.3.len() > 60 { self.state.3.remove(0); }
    }
    pub(crate) fn push_long(&mut self, oi: f64, ts: f64) {
        self.state.1.push((oi, ts));
        if self.state.1.len() > 48 { self.state.1.remove(0); }
    }
    pub(crate) fn set_long_ts(&mut self, ts: f64) { self.state.4 = ts; }
    pub(crate) fn push_week(&mut self, oi: f64, ts: f64) { self.feed_history_week(oi, ts); }
    pub(crate) fn sample(&mut self, oi: f64, t: f64) -> PyResult<()> {
        let price = self.state.6;
        self.state.0.push((crate::pynum::py_round(oi, 4)?, t, if price > 0.0 { Some(price) } else { None }));
        if self.state.0.len() > 60 { self.state.0.remove(0); }
        self.state.3.push((price, t));
        if self.state.3.len() > 60 { self.state.3.remove(0); }
        if t - self.state.4 >= 1_800_000.0 {
            self.state.1.push((crate::pynum::py_round(oi, 4)?, t));
            if self.state.1.len() > 48 { self.state.1.remove(0); }
            self.state.4 = t;
            self.feed_history_week(oi, t);
        }
        Ok(())
    }
    fn feed_history_week(&mut self, oi: f64, ts: f64) {
        if ts - self.state.5 >= 1_800_000.0 {
            self.state.2.push(oi);
            if self.state.2.len() > 336 { self.state.2.remove(0); }
            self.state.5 = ts;
        }
    }
    pub(crate) fn compute_indicators(&self, py: Python<'_>, oi: f64, ts: f64) -> PyResult<Writes> {
        let short: Vec<(f64, f64)> = self.state.0.iter().map(|x| (x.0, x.1)).collect();
        let long = &self.state.1;
        let t1 = trend(&window(&short, ts - 3_600_000.0, ts))?;
        let t4 = trend(&window(long, ts - 14_400_000.0, ts))?;
        let change = |target, tolerance| -> PyResult<Option<f64>> {
            match find(long, target, tolerance) {
                Some(v) if v != 0.0 => Ok(Some(py_round((oi - v) / v * 100.0, 4)?)),
                _ => Ok(None),
            }
        };
        let c1 = change(ts - 3_600_000.0, 2_700_000.0)?;
        let c4 = change(ts - 14_400_000.0, 5_400_000.0)?;
        let cd = change(ts - 86_400_000.0, 3_600_000.0)?;
        let vals: Vec<f64> = long.iter().map(|x| x.0).collect();
        let (low, high) = extrema(&vals, oi);
        let day_min = if oi < low { oi } else { low };
        let day_max = if oi > high { oi } else { high };
        let range = day_max - day_min;
        let pct = if range > 0.0 { py_round((oi - day_min) / range * 100.0, 1)? } else { 50.0 };
        let week = if self.state.2.len() >= 10 {
            let (low, high) = extrema(&self.state.2, oi);
            let low = if oi < low { oi } else { low };
            let high = if oi > high { oi } else { high };
            let range = high - low;
            Some(if range > 0.0 { py_round((oi - low) / range * 100.0, 1)? } else { 50.0 })
        } else { None };
        let d = PyDict::new(py);
        d.set_item("oi_current", py_round(oi, 4)?)?;
        d.set_item("oi_trend_1h", t1)?; d.set_item("oi_trend_4h", t4)?;
        d.set_item("oi_change_1h_pct", c1)?; d.set_item("oi_change_4h_pct", c4)?; d.set_item("oi_change_day_pct", cd)?;
        d.set_item("oi_high_24h", py_round(high, 4)?)?; d.set_item("oi_low_24h", py_round(low, 4)?)?;
        d.set_item("oi_percentile_24h", pct)?; d.set_item("oi_percentile_week", week)?;
        d.set_item("oi_divergence", calc_divergence(py, &self.state.0, self.state.6, c1, ts)?)?;
        d.set_item("oi_flush", calc_flush(py, &self.state.0, self.state.6, oi, ts)?)?;
        d.iter().map(|(k, v)| Ok((k.extract::<String>()?, v.unbind()))).collect()
    }
    pub(crate) fn period_warning(&self) -> (i128, bool) { (self.state.7, self.state.9) }
    pub(crate) fn state(&self) -> OiState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: OiState) -> PyResult<()> {
        if state.0.len() > 60 || state.1.len() > 48 || state.2.len() > 336 || state.3.len() > 60 {
            return Err(PyValueError::new_err("invalid oi_tracker state"));
        }
        self.state = state;
        Ok(())
    }
}
