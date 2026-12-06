//! Sweep detector and actor state, driven exclusively by exchange time.
use pyo3::prelude::*;
use pyo3::types::PyDict;
use super::pynum::{py_round, py_fsum_builtin};

type Event = (i64, String, f64, f64, usize, f64);
type WindowEntry = (i64, String, f64);
type Snap = (f64, usize, usize, usize, f64, f64);
type Pending = (String, f64, i64);
pub(crate) type SweepState = (i64, Vec<(i64, f64, f64, bool)>, Vec<Event>, Option<Event>, f64, Vec<Vec<WindowEntry>>, Vec<Vec<Snap>>, Vec<f64>, Vec<Option<(String, f64)>>, Vec<Vec<Pending>>, Vec<Option<f64>>, i64);

pub(crate) struct Sweep {
    seed_ms: i64,
    window100: Vec<(i64, f64, f64, bool)>,
    recent_sweeps: Vec<Event>,
    last_sweep: Option<Event>,
    last_sweep_ts: f64,
    windows: [Vec<WindowEntry>; 3],
    snap_history: [Vec<Snap>; 3],
    last_snap_ts: [f64; 3],
    ft_candidate: [Option<(String, f64)>; 3],
    ft_pending: [Vec<Pending>; 3],
    ft_last: [Option<f64>; 3],
    last_publish_ts_ms: i64,
}
impl Default for Sweep {
    fn default() -> Self { Self { seed_ms: 0, window100: Vec::new(), recent_sweeps: Vec::new(), last_sweep: None, last_sweep_ts: 0.0, windows: Default::default(), snap_history: Default::default(), last_snap_ts: [0.0; 3], ft_candidate: Default::default(), ft_pending: Default::default(), ft_last: [None; 3], last_publish_ts_ms: -250 } }
}
fn classify(p: f64) -> &'static str { if p >= 90.0 { "EXTREME" } else if p >= 75.0 { "STRONG" } else if p >= 50.0 { "NORMAL" } else { "WEAK" } }
fn rank(v: f64, values: &[f64]) -> f64 { values.iter().filter(|x| **x < v).count() as f64 / values.len() as f64 * 100.0 }
fn event_dict<'py>(py: Python<'py>, e: &Event) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py); d.set_item("timestamp", e.0)?; d.set_item("direction", &e.1)?; d.set_item("volume", e.2)?; d.set_item("price_range", e.3)?; d.set_item("levels", e.4)?; d.set_item("score", e.5)?; d.set_item("intensity", py.None())?; Ok(d)
}
impl Sweep {
    pub(crate) fn seed(&mut self, start_ms: i64) { self.seed_ms = start_ms; }
    pub(crate) fn on_trade(&mut self, py: Python<'_>, ts_ns: i128, price: f64, qty: f64, maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> {
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        let ts = (ts_ns.div_euclid(1_000_000) as i64);
        self.window100.push((ts, price, qty, maker));
        let cut = ts - 100; let n = self.window100.iter().take_while(|x| x.0 < cut).count(); self.window100.drain(..n);
        for (i, duration) in [300_000, 900_000, 3_600_000].iter().enumerate() { let n = self.windows[i].iter().take_while(|x| x.0 < ts - duration).count(); self.windows[i].drain(..n); }
        for sell in [false, true] {
            let trades: Vec<_> = self.window100.iter().filter(|t| t.3 == sell).collect();
            if trades.is_empty() { continue; }
            let total = py_fsum_builtin(&trades.iter().map(|t| t.2).collect::<Vec<_>>(), 0.0);
            if total < 0.05 { continue; }
            let mut prices: Vec<f64> = Vec::new();
            for t in trades { if !prices.iter().any(|p| *p == t.1) { prices.push(t.1); } }
            if prices.len() < 3 || !prices.windows(2).all(|p| if sell { p[0] >= p[1] } else { p[0] <= p[1] }) { continue; }
            let mut lo = prices[0]; let mut hi = prices[0]; for &p in &prices[1..] { if p < lo { lo = p; } if p > hi { hi = p; } }
            let range = hi - lo; let score = total * prices.len() as f64 * (range / 10.0);
            let event = (ts, if sell { "SELL" } else { "BUY" }.to_owned(), py_round(total, 4)?, py_round(range, 2)?, prices.len(), py_round(score, 4)?);
            if ts as f64 - self.last_sweep_ts >= 1000.0 {
                self.recent_sweeps.push(event.clone()); if self.recent_sweeps.len() > 20 { self.recent_sweeps.remove(0); }
                for (i, limit) in [1000, 3000, 12000].iter().enumerate() {
                    self.windows[i].push((ts, event.1.clone(), event.5)); if self.windows[i].len() > *limit { self.windows[i].remove(0); }
                    if self.ft_candidate[i].as_ref().is_none_or(|c| event.5 > c.1) { self.ft_candidate[i] = Some((event.1.clone(), event.5)); }
                }
                self.last_sweep = Some(event); self.last_sweep_ts = ts as f64;
            }
            break;
        }
        if ts - self.last_publish_ts_ms < 250 { return Ok(Vec::new()); }
        self.last_publish_ts_ms = ts; self.writes(py, ts as f64)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, tf: &str, ts_ns: i128, close: f64) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let Some(i) = ["5m", "15m", "1h"].iter().position(|x| *x == tf) else { return Ok(Vec::new()); };
        let now_s = ts_ns as f64 / 1e9;
        if now_s - self.last_snap_ts[i] >= 10.0 {
            let win = &self.windows[i]; let buy = win.iter().filter(|e| e.1 == "BUY").count(); let sell = win.iter().filter(|e| e.1 == "SELL").count();
            let scores: Vec<f64> = win.iter().map(|e| e.2).collect();
            let max = scores.iter().copied().reduce(|a, b| if b > a { b } else { a }).unwrap_or(0.0);
            let avg = if scores.is_empty() { 0.0 } else { py_fsum_builtin(&scores, 0.0) / scores.len() as f64 };
            self.snap_history[i].push((now_s, win.len(), buy, sell, max, avg)); if self.snap_history[i].len() > [96, 64, 24][i] { self.snap_history[i].remove(0); }
            self.last_snap_ts[i] = now_s;
        }
        let mut pending = Vec::new();
        for (direction, reference, remaining) in self.ft_pending[i].drain(..) {
            if remaining <= 1 { if !(reference <= 0.0) { let sign = if direction == "BUY" { 1.0 } else { -1.0 }; self.ft_last[i] = Some(sign * (close - reference) / reference * 100.0); } }
            else { pending.push((direction, reference, remaining - 1)); }
        }
        if let Some((direction, _)) = self.ft_candidate[i].take() { if pending.len() >= 3 { pending.remove(0); } pending.push((direction, close, 3)); }
        self.ft_pending[i] = pending;
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        let ts = (ts_ns.div_euclid(1_000_000) as i64); self.last_publish_ts_ms = ts; self.writes(py, ts as f64)
    }
    fn indicators<'py>(&self, py: Python<'py>, now: f64) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py); let active = self.last_sweep.is_some() && now - self.last_sweep_ts < 30_000.0;
        let e = if active { self.last_sweep.as_ref() } else { None };
        d.set_item("sweep_detected", active)?; d.set_item("sweep_direction", e.map(|x| x.1.as_str()))?; d.set_item("sweep_volume", e.map_or(0.0, |x| x.2))?; d.set_item("sweep_price_range", e.map_or(0.0, |x| x.3))?; d.set_item("sweep_levels", e.map_or(0, |x| x.4))?; d.set_item("sweep_score", e.map_or(0.0, |x| x.5))?;
        let hist = &self.snap_history[0]; let intensity = e.and_then(|x| if hist.len() >= 5 { Some(classify(rank(x.5, &hist.iter().map(|h| h.4).collect::<Vec<_>>()))) } else { None });
        d.set_item("sweep_intensity", intensity)?;
        let recent = pyo3::types::PyList::empty(py); for item in &self.recent_sweeps { recent.append(event_dict(py, item)?)?; } d.set_item("sweep_recent_list", recent)?;
        for (i, tf) in ["5m", "15m", "1h"].iter().enumerate() {
            let win = &self.windows[i]; let buy = win.iter().filter(|e| e.1 == "BUY").count(); let sell = win.iter().filter(|e| e.1 == "SELL").count();
            let dominant = if buy as f64 > sell as f64 * 1.5 { "BUY" } else if sell as f64 > buy as f64 * 1.5 { "SELL" } else { "BALANCED" };
            d.set_item(format!("sweep_count_{tf}"), win.len())?; d.set_item(format!("sweep_buy_{tf}"), buy)?; d.set_item(format!("sweep_sell_{tf}"), sell)?; d.set_item(format!("sweep_dominant_{tf}"), dominant)?;
        }
        for (i, tf) in ["5m", "15m", "1h"].iter().enumerate() {
            let h = &self.snap_history[i]; let pct = PyDict::new(py);
            if h.len() < 5 { pct.set_item("count_pct", py.None())?; pct.set_item("score_pct", py.None())?; pct.set_item("intensity", py.None())?; }
            else {
                let score = self.windows[i].iter().map(|e| e.2).reduce(|a,b| if b > a { b } else { a }).unwrap_or(0.0);
                let count_pct = rank(self.windows[i].len() as f64, &h.iter().map(|e| e.1 as f64).collect::<Vec<_>>()); let score_pct = rank(score, &h.iter().map(|e| e.4).collect::<Vec<_>>());
                pct.set_item("count_pct", py_round(count_pct, 1)?)?; pct.set_item("score_pct", py_round(score_pct, 1)?)?; pct.set_item("intensity", classify(score_pct))?;
            }
            pct.set_item("bars_history", h.len())?; d.set_item(format!("sweep_percentile_{tf}"), pct)?;
        }
        for (i, tf) in ["5m", "15m", "1h"].iter().enumerate() { d.set_item(format!("sweep_follow_through_{tf}"), self.ft_last[i])?; }
        Ok(d)
    }
    fn writes(&self, py: Python<'_>, now: f64) -> PyResult<Vec<(String, Py<PyAny>)>> { Ok(self.indicators(py, now)?.iter().map(|(k, v)| Ok((k.extract::<String>()?, v.unbind()))).collect::<PyResult<_>>()?) }
    pub(crate) fn state(&self) -> SweepState { (self.seed_ms, self.window100.clone(), self.recent_sweeps.clone(), self.last_sweep.clone(), self.last_sweep_ts, self.windows.to_vec(), self.snap_history.to_vec(), self.last_snap_ts.to_vec(), self.ft_candidate.to_vec(), self.ft_pending.to_vec(), self.ft_last.to_vec(), self.last_publish_ts_ms) }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.indicators(py, self.last_publish_ts_ms as f64) }
    pub(crate) fn restore(&mut self, s: SweepState) -> PyResult<()> {
        if [s.5.len(), s.6.len(), s.7.len(), s.8.len(), s.9.len(), s.10.len()] != [3; 6] {
            return Err(pyo3::exceptions::PyValueError::new_err("invalid sweep state"));
        }
        self.seed_ms = s.0; self.window100 = s.1; self.recent_sweeps = s.2; self.last_sweep = s.3; self.last_sweep_ts = s.4;
        self.windows = s.5.try_into().unwrap(); self.snap_history = s.6.try_into().unwrap(); self.last_snap_ts = s.7.try_into().unwrap(); self.ft_candidate = s.8.try_into().unwrap(); self.ft_pending = s.9.try_into().unwrap(); self.ft_last = s.10.try_into().unwrap(); self.last_publish_ts_ms = s.11;
        Ok(())
    }
}
