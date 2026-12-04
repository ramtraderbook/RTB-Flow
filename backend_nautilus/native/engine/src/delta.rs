//! Checkpointable Delta calculator and actor state.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use super::pynum::{py_fsum_builtin, py_pow};

const WINDOWS: [usize; 5] = [96, 64, 24, 42, 30];
const LABELS: [&str; 5] = ["8h", "16h", "1d", "7d", "1m"];
type Entry = (f64, f64, f64, f64, f64);
pub(crate) type DeltaState = (Vec<(f64, f64)>, Vec<Vec<Entry>>, f64, Option<i64>);

#[derive(Default)]
pub(crate) struct Delta {
    current: [(f64, f64); 5],
    history: [Vec<Entry>; 5],
    session: f64,
    last_date: Option<i64>,
}
impl Delta {
    fn push(&mut self, i: usize, entry: Entry) {
        if self.history[i].len() == WINDOWS[i] + 10 { self.history[i].remove(0); }
        self.history[i].push(entry);
    }
    pub(crate) fn seed(&mut self, i: usize, rows: &Bound<'_, PyAny>) -> PyResult<()> {
        for row in rows.try_iter()? {
            let row = row?;
            let get = |key: &str| -> PyResult<f64> {
                row.py().import("builtins")?.getattr("float")?.call1((row.call_method1("get", (key, 0.0))?,))?.extract()
            };
            let (total, buy, timestamp) = match (get("volume"), get("taker_buy_base_vol"), get("timestamp")) {
                (Ok(t), Ok(b), Ok(ts)) => (t, b, ts), _ => continue,
            };
            let difference = total - buy;
            let sell = if difference > 0.0 { difference } else { 0.0 };
            self.push(i, (timestamp, buy - sell, buy, sell, total));
        }
        Ok(())
    }
    pub(crate) fn on_trade(&mut self, py: Python<'_>, ts_ms: i64, size: f64, maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let day = ts_ms.div_euclid(86_400_000);
        if self.last_date.is_some_and(|last| day > last) { self.session = 0.0; }
        self.last_date = Some(day);
        let mut writes = Vec::new();
        for (i, (tf, _)) in super::TF.iter().enumerate() {
            if maker { self.current[i].1 += size; } else { self.current[i].0 += size; }
            writes.push((format!("delta_current_{tf}"), (self.current[i].0 - self.current[i].1).into_pyobject(py)?.into_any().unbind()));
        }
        Ok(writes)
    }
    pub(crate) fn reset_timer(&mut self, day: i64) {
        if self.last_date.is_none_or(|last| last < day) { self.session = 0.0; self.last_date = Some(day); }
    }
    pub(crate) fn indicators<'py>(&self, py: Python<'py>, i: usize) -> PyResult<Bound<'py, PyDict>> {
        let tf = super::TF[i].0;
        let hist = &self.history[i];
        let bars = &hist[hist.len().saturating_sub(WINDOWS[i])..];
        let sums: Vec<f64> = bars.iter().map(|b| b.1).collect();
        let volumes: Vec<f64> = bars.iter().map(|b| b.4).collect();
        let accum = py_fsum_builtin(&sums, 0.0);
        let total_n = py_fsum_builtin(&volumes, 0.0);
        let (_, delta, buy, sell, total) = hist.last().copied().unwrap_or((0.0,0.0,0.0,0.0,0.0));
        let ratio = if total > 0.0 { buy / total } else { 0.0 };
        let strength = if total > 0.0 { delta.abs() / total * 100.0 } else { 0.0 };
        let dominance = if total == 0.0 || delta.abs() < total * 0.05 { "NEUTRAL" } else if delta > 0.0 { "BUYERS" } else { "SELLERS" };
        let mut zscore = None;
        if hist.len() >= WINDOWS[i] {
            let mut prefix = vec![0.0];
            for b in hist { prefix.push(prefix.last().unwrap() + b.1); }
            let series: Vec<f64> = (WINDOWS[i]..=hist.len()).map(|j| prefix[j] - prefix[j-WINDOWS[i]]).collect();
            if series.len() >= 2 {
                let mean = py_fsum_builtin(&series, 0.0) / series.len() as f64;
                let squares = series.iter().map(|x| py_pow(x - mean, 2.0)).collect::<PyResult<Vec<_>>>()?;
                let variance = py_fsum_builtin(&squares, 0.0) / series.len() as f64;
                let std = py_pow(variance, 0.5)?;
                if std != 0.0 { zscore = Some((series[series.len()-1] - mean) / std); }
            }
        }
        let history = PyList::empty(py);
        for (timestamp, delta, buy, sell, total) in hist {
            let d = PyDict::new(py);
            d.set_item("timestamp", timestamp)?; d.set_item("delta", delta)?; d.set_item("buy_volume", buy)?; d.set_item("sell_volume", sell)?; d.set_item("total_volume", total)?;
            history.append(d)?;
        }
        let d = PyDict::new(py);
        d.set_item(format!("delta_{tf}"), delta)?;
        d.set_item(format!("delta_current_{tf}"), self.current[i].0 - self.current[i].1)?;
        d.set_item(format!("delta_buy_volume_{tf}"), buy)?;
        d.set_item(format!("delta_sell_volume_{tf}"), sell)?;
        d.set_item(format!("delta_ratio_{tf}"), ratio)?;
        d.set_item(format!("delta_dominance_{tf}"), dominance)?;
        d.set_item(format!("delta_strength_{tf}"), strength)?;
        d.set_item(format!("delta_history_{tf}"), history)?;
        d.set_item(format!("delta_accum_24bars_{tf}"), accum)?;
        d.set_item(format!("delta_accum_24bars_{tf}_n"), bars.len())?;
        d.set_item(format!("delta_ratio_24bars_{tf}"), if total_n > 0.0 { accum / total_n } else { 0.0 })?;
        d.set_item(format!("delta_accum_window_{tf}"), WINDOWS[i])?;
        d.set_item(format!("delta_accum_horizon_{tf}"), LABELS[i])?;
        d.set_item(format!("delta_accum_zscore_{tf}"), zscore)?;
        Ok(d)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, i: usize, event: i128, init: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let (tf, seconds) = super::TF[i];
        let start = super::calendar_ms_i64(py, event.div_euclid(1_000_000) - i128::from(seconds) * 1000)?;
        let day = start.div_euclid(86_400_000);
        if self.last_date.is_some_and(|last| day > last) { self.session = 0.0; self.last_date = Some(day); }
        let (buy, sell) = self.current[i];
        let delta = buy - sell;
        self.push(i, (start as f64, delta, buy, sell, buy + sell));
        self.session += delta;
        self.current[i] = (0.0, 0.0);
        let d = self.indicators(py, i)?;
        d.set_item(format!("delta_current_{tf}"), delta)?;
        let mut writes: Vec<(String, Py<PyAny>)> = d.iter().map(|(k, v)| Ok((k.extract()?, v.unbind()))).collect::<PyResult<_>>()?;
        let snapshot = PyDict::new(py);
        snapshot.set_item("instrument_id", "BTCUSDT-PERP.BINANCE")?; snapshot.set_item("timeframe", tf)?;
        snapshot.set_item("ts_event", event)?; snapshot.set_item("ts_init", init)?; snapshot.set_item("indicators", d)?;
        writes.push(("__data__".to_owned(), snapshot.into_any().unbind()));
        Ok(writes)
    }
    pub(crate) fn state(&self) -> DeltaState { (self.current.to_vec(), self.history.to_vec(), self.session, self.last_date) }
    pub(crate) fn restore(&mut self, state: DeltaState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.1.iter().zip(WINDOWS).any(|(h, n)| h.len() > n + 10) { return Err(PyValueError::new_err("invalid delta state")); }
        self.current = state.0.try_into().unwrap(); self.history = state.1.try_into().unwrap(); self.session = state.2; self.last_date = state.3; Ok(())
    }
}
