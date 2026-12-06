//! Absorption calculator state; behavior is implemented in subsequent steps.
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

// Current buffers, per-timeframe history, last live publication and seeded flags.
pub(crate) type AbsorptionState = (Vec<(f64, f64, f64, f64, bool)>, Vec<Vec<(f64, f64, f64, f64, f64, Option<f64>, Option<f64>, bool, bool)>>, i128, Vec<bool>, Vec<String>);

pub(crate) struct Absorption { state: AbsorptionState }
impl Default for Absorption {
    fn default() -> Self {
        Self { state: (vec![(0.0, 0.0, 0.0, 0.0, false); 5], vec![Vec::new(); 5], -1000, vec![false; 5], Vec::new()) }
    }
}
impl Absorption {
    pub(crate) fn seed(&mut self, tf: &str, klines: &Bound<'_, PyAny>, start: &Bound<'_, PyAny>) -> PyResult<()> {
        let index = super::TF.iter().position(|(name, _)| *name == tf);
        if index.is_some_and(|i| self.state.3[i]) || self.state.4.iter().any(|name| name == tf) { return Ok(()); }
        let duration = index.map_or(300_000, |i| super::TF[i].1 * 1000);
        let py = klines.py();
        let builtins = py.import("builtins")?;
        // Actor filtering converts every accepted row before mutating history.
        let mut rows = Vec::new();
        for row in klines.try_iter()? {
            let row = row?;
            let time = builtins.getattr("int")?.call1((row.call_method1("get", ("open_time_ms", 0))?,))?;
            if time.add(duration)?.gt(start)? { break; }
            let number = |name: &str| -> PyResult<f64> { builtins.getattr("float")?.call1((row.call_method1("get", (name, 0.0))?,))?.extract() };
            rows.push((number("volume")?, number("taker_buy_base_vol")?, number("open")?, number("close")?));
        }
        let Some(i) = index else {
            if !rows.is_empty() { return Err(PyKeyError::new_err(tf.to_owned())); }
            self.state.4.push(tf.to_owned());
            return Ok(());
        };
        for (total, buy, open, close) in rows {
            let diff = total - buy;
            let sell = if diff > 0.0 { diff } else { 0.0 };
            let delta = buy - sell;
            let change = if open > 0.0 { (close - open) / open * 100.0 } else { 0.0 };
            let history = &mut self.state.1[i];
            let (mut percentile, mut average, mut abuy, mut asell) = (None, None, false, false);
            if history.len() >= 5 {
                let recent = &history[history.len().saturating_sub(20)..];
                let values: Vec<f64> = recent.iter().map(|b| b.0.abs()).collect();
                let avg = super::pynum::py_fsum_builtin(&values, 0.0) / values.len() as f64;
                let rank = values.iter().filter(|v| **v < delta.abs()).count() as f64 / values.len() as f64 * 100.0;
                let valid = rank >= 75.0 && change.abs() <= [0.08, 0.12, 0.20, 0.40, 0.80][i] && total > 0.0;
                abuy = valid && delta < 0.0; asell = valid && delta > 0.0;
                percentile = Some(super::pynum::py_round(rank, 1)?); average = Some(super::pynum::py_round(avg, 2)?);
            }
            if history.len() == [96, 64, 24, 42, 30][i] { history.remove(0); }
            history.push((delta, buy, sell, total, change, percentile, average, abuy, asell));
        }
        self.state.3[i] = true;
        Ok(())
    }
    pub(crate) fn on_trade(&mut self, py: Python<'_>, ts: i128, price: f64, size: f64, maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> {
        for current in &mut self.state.0 {
            if !current.4 { current.2 = price; current.4 = true; }
            current.3 = price;
            if maker { current.1 += size; } else { current.0 += size; }
        }
        if ts - self.state.2 < 1000 { return Ok(Vec::new()); }
        self.state.2 = ts;
        let mut writes = Vec::new();
        for (i, (tf, _)) in super::TF.iter().enumerate() {
            let history = &self.state.1[i];
            let current = self.state.0[i];
            if history.len() < 5 || !current.4 || current.0 + current.1 == 0.0 { continue; }
            let delta = current.0 - current.1;
            let pct = if current.2 > 0.0 { (current.3 - current.2) / current.2 * 100.0 } else { 0.0 };
            let recent = &history[history.len().saturating_sub(20)..];
            let rank = recent.iter().filter(|bar| bar.0.abs() < delta.abs()).count() as f64 / recent.len() as f64 * 100.0;
            let limit = [0.08, 0.12, 0.20, 0.40, 0.80][i];
            let valid = rank >= 75.0 && pct.abs() <= limit && current.0 + current.1 > 0.0;
            let d = PyDict::new(py);
            d.set_item(format!("absorption_buy_live_{tf}"), valid && delta < 0.0)?;
            d.set_item(format!("absorption_sell_live_{tf}"), valid && delta > 0.0)?;
            for (key, value) in d.iter() { writes.push((key.extract()?, value.unbind())); }
        }
        Ok(writes)
    }
    pub(crate) fn indicators<'py>(&self, py: Python<'py>, i: usize) -> PyResult<Bound<'py, PyDict>> {
        let tf = super::TF[i].0;
        let history = &self.state.1[i];
        let recent = &history[history.len().saturating_sub([5, 5, 3, 3, 3][i])..];
        let buy_streak = recent.iter().rev().take_while(|b| b.7).count();
        let sell_streak = recent.iter().rev().take_while(|b| b.8).count();
        let strength = |n: usize| -> PyResult<f64> {
            let pcts: Vec<f64> = recent.iter().rev().take(n).filter_map(|b| b.5).collect();
            super::pynum::py_round(if pcts.is_empty() { 0.0 } else { super::pynum::py_fsum_builtin(&pcts, 0.0) / pcts.len() as f64 }, 1)
        };
        let last = history.last();
        let d = PyDict::new(py);
        d.set_item(format!("absorption_buy_{tf}"), last.is_some_and(|b| b.7))?;
        d.set_item(format!("absorption_sell_{tf}"), last.is_some_and(|b| b.8))?;
        d.set_item(format!("absorption_percentile_{tf}"), last.and_then(|b| b.5))?;
        d.set_item(format!("absorption_avg_delta_{tf}"), last.and_then(|b| b.6))?;
        d.set_item(format!("absorption_buy_cluster_{tf}"), buy_streak >= 2)?;
        d.set_item(format!("absorption_sell_cluster_{tf}"), sell_streak >= 2)?;
        d.set_item(format!("absorption_buy_streak_{tf}"), buy_streak)?;
        d.set_item(format!("absorption_sell_streak_{tf}"), sell_streak)?;
        d.set_item(format!("absorption_buy_count_{tf}"), recent.iter().filter(|b| b.7).count())?;
        d.set_item(format!("absorption_sell_count_{tf}"), recent.iter().filter(|b| b.8).count())?;
        d.set_item(format!("absorption_buy_strength_{tf}"), strength(buy_streak)?)?;
        d.set_item(format!("absorption_sell_strength_{tf}"), strength(sell_streak)?)?;
        d.set_item(format!("absorption_active_{tf}"), buy_streak >= 2 || sell_streak >= 2)?;
        Ok(d)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, tf: &str, event: i128, init: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let Some(i) = super::TF.iter().position(|(name, _)| *name == tf) else { return Ok(Vec::new()); };
        let current = self.state.0[i];
        let (buy, sell) = (current.0, current.1);
        let total = buy + sell;
        let delta = buy - sell;
        let change = if current.2 > 0.0 { (current.3 - current.2) / current.2 * 100.0 } else { 0.0 };
        let history = &mut self.state.1[i];
        let (mut percentile, mut average, mut abuy, mut asell) = (None, None, false, false);
        if history.len() >= 5 {
            let recent = &history[history.len().saturating_sub(20)..];
            let values: Vec<f64> = recent.iter().map(|b| b.0.abs()).collect();
            let avg = super::pynum::py_fsum_builtin(&values, 0.0) / values.len() as f64;
            let rank = values.iter().filter(|v| **v < delta.abs()).count() as f64 / values.len() as f64 * 100.0;
            let valid = rank >= 75.0 && change.abs() <= [0.08, 0.12, 0.20, 0.40, 0.80][i] && total > 0.0;
            abuy = valid && delta < 0.0; asell = valid && delta > 0.0;
            percentile = Some(super::pynum::py_round(rank, 1)?); average = Some(super::pynum::py_round(avg, 2)?);
        }
        if history.len() == [96, 64, 24, 42, 30][i] { history.remove(0); }
        history.push((delta, buy, sell, total, change, percentile, average, abuy, asell));
        self.state.0[i] = (0.0, 0.0, 0.0, 0.0, false);
        let d = self.indicators(py, i)?;
        let mut writes: Vec<(String, Py<PyAny>)> = d.iter().map(|(k, v)| Ok((k.extract()?, v.unbind()))).collect::<PyResult<_>>()?;
        let snapshot = PyDict::new(py);
        snapshot.set_item("instrument_id", "BTCUSDT-PERP.BINANCE")?;
        snapshot.set_item("ts_event", event)?; snapshot.set_item("ts_init", init)?;
        snapshot.set_item("indicators", d)?; snapshot.set_item("tf", tf)?;
        writes.push(("__data__".into(), snapshot.into_any().unbind()));
        Ok(writes)
    }
    pub(crate) fn state(&self) -> AbsorptionState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: AbsorptionState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.3.len() != 5 || state.1.iter().zip([96, 64, 24, 42, 30]).any(|(h, n)| h.len() > n) || state.4.iter().any(|name| super::TF.iter().any(|(tf, _)| name == tf)) {
            return Err(PyValueError::new_err("invalid absorption state"));
        }
        self.state = state;
        Ok(())
    }
}
