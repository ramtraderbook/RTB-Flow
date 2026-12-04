//! Checkpointable CVD actor state and calculator.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use super::pynum::py_round;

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
// Civil date conversion from days since the Unix epoch.
fn quarter_start(day: i64) -> i64 {
    let z = day + 719468;
    let era = z.div_euclid(146097);
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let mut year = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let month = mp + if mp < 10 { 3 } else { -9 };
    year += i64::from(month <= 2);
    let quarter_month = (month - 1) / 3 * 3 + 1;
    let y = year - i64::from(quarter_month <= 2);
    let e = y.div_euclid(400);
    let yoe = y - e * 400;
    let m = quarter_month + if quarter_month > 2 { -3 } else { 9 };
    e * 146097 + yoe * 365 + yoe / 4 - yoe / 100 + (153 * m + 2) / 5 - 719468
}
impl Default for Cvd {
    fn default() -> Self { Self { values: [0.0; 5], history: Default::default(), current_price: 0.0, bars_since_reset: [0; 5], last_date: None, last_weekly_reset: None, last_quarterly_reset: None } }
}
impl Cvd {
    pub(crate) fn reset_timer(&mut self, group: &str, day: i64) -> PyResult<()> {
        match group {
            "daily" => {
                if self.last_date.is_none_or(|last| last < day) {
                    for i in [0, 1] { self.values[i] = 0.0; self.bars_since_reset[i] = 0; }
                    self.last_date = Some(day);
                }
            }
            "weekly" => {
                if self.last_weekly_reset.is_none_or(|last| last < day) {
                    self.values[2] = 0.0; self.bars_since_reset[2] = 0; self.last_weekly_reset = Some(day);
                }
            }
            "quarterly" => {
                if self.last_quarterly_reset.is_none_or(|last| last < day) {
                    for i in [3, 4] { self.values[i] = 0.0; self.bars_since_reset[i] = 0; }
                    self.last_quarterly_reset = Some(day);
                }
            }
            _ => return Err(PyValueError::new_err("invalid cvd reset group")),
        }
        Ok(())
    }
    pub(crate) fn advance_calendar(&mut self, day: i64) {
        if let Some(previous) = self.last_date {
            if day > previous {
                for i in [0, 1] { self.values[i] = 0.0; self.bars_since_reset[i] = 0; }
                let week = day - (day + 3).rem_euclid(7);
                let previous_week = previous - (previous + 3).rem_euclid(7);
                if week > previous_week && self.last_weekly_reset.is_none_or(|last| last < week) {
                    self.values[2] = 0.0; self.bars_since_reset[2] = 0;
                    self.last_weekly_reset = Some(week);
                }
                let quarter = quarter_start(day);
                if quarter > previous && self.last_quarterly_reset.is_none_or(|last| last < quarter) {
                    for i in [3, 4] { self.values[i] = 0.0; self.bars_since_reset[i] = 0; }
                    self.last_quarterly_reset = Some(quarter);
                }
            }
        }
        if self.last_date.is_none_or(|previous| day > previous) { self.last_date = Some(day); }
    }
    pub(crate) fn on_trade(&mut self, ts_ms: i64, price: f64, size: f64, maker: bool) {
        self.advance_calendar(ts_ms.div_euclid(86_400_000));
        let delta = if maker { -size } else { size };
        self.current_price = price;
        for value in &mut self.values { *value += delta; }
    }
    pub(crate) fn close_period(&mut self, tf_index: usize, period_start_ms: f64) {
        let history = &mut self.history[tf_index];
        let limit = [96, 64, 24, 42, 30][tf_index];
        if history.len() == limit { history.remove(0); }
        history.push((period_start_ms, self.values[tf_index], self.current_price));
        self.bars_since_reset[tf_index] += 1;
    }
    pub(crate) fn seed(&mut self, tf_index: usize, klines: &Bound<'_, pyo3::types::PyAny>) -> PyResult<()> {
        for item in klines.try_iter()? {
            let item = item?;
            let get_float = |key: &str| -> PyResult<f64> {
                item.call_method1("get", (key, 0.0))?.extract::<f64>()
            };
            let (total, buy) = match (get_float("volume"), get_float("taker_buy_base_vol")) {
                (Ok(total), Ok(buy)) => (total, buy),
                _ => continue,
            };
            let sell = if total - buy > 0.0 { total - buy } else { 0.0 };
            self.values[tf_index] += buy - sell;
            let (timestamp, price) = match (get_float("timestamp"), get_float("close")) {
                (Ok(timestamp), Ok(price)) => (timestamp, price),
                _ => continue,
            };
            let history = &mut self.history[tf_index];
            let limit = [96, 64, 24, 42, 30][tf_index];
            if history.len() == limit { history.remove(0); }
            history.push((timestamp, self.values[tf_index], price));
            self.bars_since_reset[tf_index] += 1;
        }
        Ok(())
    }
    fn divergence(&self, i: usize, hidden: bool) -> (Option<&'static str>, usize, Option<&'static str>) {
        let history = &self.history[i];
        if history.len() < 10 || self.bars_since_reset[i] < 10 { return (None, 0, None); }
        let h = &history[history.len()-10..];
        let mins: Vec<_> = (1..9).filter(|&j| h[j].2 < h[j-1].2 && h[j].2 < h[j+1].2).collect();
        let maxs: Vec<_> = (1..9).filter(|&j| h[j].2 > h[j-1].2 && h[j].2 > h[j+1].2).collect();
        let mut result = None;
        let mut ago = 0;
        if mins.len() >= 2 {
            let a = mins[mins.len()-2]; let b = mins[mins.len()-1];
            if if hidden { h[b].2 > h[a].2 && h[b].1 < h[a].1 } else { h[b].2 < h[a].2 && h[b].1 > h[a].1 } {
                result = Some("BULLISH"); ago = 9-b;
            }
        }
        if result.is_none() && maxs.len() >= 2 {
            let a = maxs[maxs.len()-2]; let b = maxs[maxs.len()-1];
            if if hidden { h[b].2 < h[a].2 && h[b].1 > h[a].1 } else { h[b].2 > h[a].2 && h[b].1 < h[a].1 } {
                result = Some("BEARISH"); ago = 9-b;
            }
        }
        (result, ago, result.map(|_| if ago <= 2 { "STRONG" } else { "WEAK" }))
    }
    pub(crate) fn indicators<'py>(&self, py: Python<'py>, i: usize) -> PyResult<Bound<'py, PyDict>> {
        let tf = super::TF[i].0; let h = &self.history[i]; let d = PyDict::new(py);
        let prior = (self.bars_since_reset[i] as usize).saturating_sub(1).min(h.len().saturating_sub(1));
        let percentile = if prior >= 5 {
            let last = h[h.len()-1].1;
            Some(py_round(h[h.len()-1-prior..h.len()-1].iter().filter(|v| v.1 < last).count() as f64 / prior as f64 * 100.0, 1)?)
        } else { None };
        let change = if h.len() >= 2 { h[h.len()-1].1 - h[h.len()-2].1 } else { 0.0 };
        let direction = if h.len() < 2 { "FLAT" } else {
            let reference = h[h.len().saturating_sub(3)].1; let current = h[h.len()-1].1; let band = 0.001 * reference.abs();
            if current > reference + band { "RISING" } else if current < reference - band { "FALLING" } else { "FLAT" }
        };
        let regular = self.divergence(i, false); let hidden = self.divergence(i, true);
        let history = PyList::empty(py);
        for (timestamp, cvd, price) in &h[h.len().saturating_sub(50)..] {
            let entry = PyDict::new(py); entry.set_item("timestamp", timestamp)?; entry.set_item("cvd_value", cvd)?; entry.set_item("price", price)?; history.append(entry)?;
        }
        d.set_item(format!("cvd_{tf}"), self.values[i])?;
        d.set_item(format!("cvd_percentile_{tf}"), percentile)?;
        d.set_item(format!("cvd_change_{tf}"), change)?;
        d.set_item(format!("cvd_direction_{tf}"), direction)?;
        d.set_item(format!("cvd_divergence_{tf}"), regular.0)?;
        d.set_item(format!("cvd_divergence_{tf}_bars_ago"), regular.1)?;
        d.set_item(format!("cvd_divergence_{tf}_strength"), regular.2)?;
        d.set_item(format!("cvd_divergence_hidden_{tf}"), hidden.0)?;
        d.set_item(format!("cvd_divergence_hidden_{tf}_bars_ago"), hidden.1)?;
        d.set_item(format!("cvd_divergence_hidden_{tf}_strength"), hidden.2)?;
        d.set_item(format!("cvd_history_{tf}"), history)?;
        Ok(d)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, i: usize, event: i128, init: i128, regular: Option<Vec<Option<String>>>, hidden: Option<Vec<Option<String>>>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let (tf, seconds) = super::TF[i];
        let start = super::calendar_ms_i64(py, event.div_euclid(1_000_000) - i128::from(seconds) * 1000)?;
        self.advance_calendar(start.div_euclid(86_400_000));
        self.close_period(i, start as f64);
        let d = self.indicators(py, i)?;
        let mut writes: Vec<(String, Py<PyAny>)> = d.iter().map(|(k, v)| Ok((k.extract()?, v.unbind()))).collect::<PyResult<_>>()?;
        let own_regular: Option<String> = d.get_item(format!("cvd_divergence_{tf}"))?.unwrap().extract()?;
        let own_hidden: Option<String> = d.get_item(format!("cvd_divergence_hidden_{tf}"))?.unwrap().extract()?;
        let mut r = regular.unwrap_or_else(|| vec![None; 3]); let mut h = hidden.unwrap_or_else(|| vec![None; 3]);
        r.resize(3, None); h.resize(3, None);
        if let Some(pos) = ["15m", "1h", "4h"].iter().position(|t| *t == tf) { r[pos] = own_regular; h[pos] = own_hidden; }
        for (direction, key) in [("BULLISH", "cvd_divergence_bullish_confluence"), ("BEARISH", "cvd_divergence_bearish_confluence")] {
            let count = (0..3).filter(|&j| r[j].as_deref() == Some(direction) || h[j].as_deref() == Some(direction)).count();
            writes.push((key.to_owned(), (count >= 2).into_pyobject(py)?.to_owned().into_any().unbind()));
        }
        let snapshot = PyDict::new(py);
        snapshot.set_item("instrument_id", "BTCUSDT-PERP.BINANCE")?; snapshot.set_item("timeframe", tf)?; snapshot.set_item("ts_event", event)?; snapshot.set_item("ts_init", init)?;
        for (field, key) in [("cvd", format!("cvd_{tf}")), ("cvd_percentile", format!("cvd_percentile_{tf}")), ("cvd_change", format!("cvd_change_{tf}")), ("cvd_direction", format!("cvd_direction_{tf}")), ("cvd_divergence", format!("cvd_divergence_{tf}")), ("cvd_divergence_bars_ago", format!("cvd_divergence_{tf}_bars_ago")), ("cvd_divergence_strength", format!("cvd_divergence_{tf}_strength")), ("cvd_divergence_hidden", format!("cvd_divergence_hidden_{tf}")), ("cvd_divergence_hidden_bars_ago", format!("cvd_divergence_hidden_{tf}_bars_ago")), ("cvd_divergence_hidden_strength", format!("cvd_divergence_hidden_{tf}_strength")), ("cvd_history", format!("cvd_history_{tf}"))] {
            snapshot.set_item(field, d.get_item(key)?.unwrap())?;
        }
        writes.push(("__data__".to_owned(), snapshot.into_any().unbind()));
        Ok(writes)
    }
    pub(crate) fn state(&self) -> CvdState { (self.values.to_vec(), self.history.to_vec(), self.current_price, self.bars_since_reset.to_vec(), self.last_date, self.last_weekly_reset, self.last_quarterly_reset) }
    pub(crate) fn restore(&mut self, s: CvdState) -> PyResult<()> {
        if s.0.len() != 5 || s.1.len() != 5 || s.3.len() != 5 || s.1.iter().zip([96,64,24,42,30]).any(|(h, n)| h.len() > n) { return Err(PyValueError::new_err("invalid cvd state")); }
        self.values = s.0.try_into().unwrap(); self.history = s.1.try_into().unwrap(); self.current_price = s.2; self.bars_since_reset = s.3.try_into().unwrap(); self.last_date = s.4; self.last_weekly_reset = s.5; self.last_quarterly_reset = s.6; Ok(())
    }
}
