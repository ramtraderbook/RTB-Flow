//! Native Imbalance calculator and actor state.
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use super::pynum::py_round;

const WINDOWS: [usize; 5] = [96, 64, 24, 42, 30];
type Level = (f64, f64, f64);
type Zone = (f64, f64, f64, f64);
// Full analysis result in the same order as the Python calculator.
type Analysis = (Vec<Zone>, Vec<Zone>, usize, usize, bool, bool, usize, usize, Option<(f64, f64)>, Option<(f64, f64)>, String, (usize, usize));
pub(crate) type ImbalanceState = (Vec<Vec<Level>>, Vec<Vec<Analysis>>, i128);

pub(crate) struct Imbalance { footprint: [Vec<Level>; 5], history: [Vec<Analysis>; 5], last_publish_ts_ms: i128 }
impl Default for Imbalance {
    fn default() -> Self { Self { footprint: Default::default(), history: Default::default(), last_publish_ts_ms: -1000 } }
}
fn stacked(zones: &[Zone]) -> (bool, usize, Option<(f64, f64)>) {
    if zones.len() < 3 { return (false, 0, None); }
    let (mut max, mut count, mut start, mut end, mut best) = (0, 1, zones[0].0, zones[0].0, None);
    for i in 1..zones.len() {
        if (zones[i].0 - zones[i-1].0 - 10.0).abs() < 0.01 { count += 1; end = zones[i].0; }
        else { if count > max { max = count; best = Some((start, end)); } count = 1; start = zones[i].0; end = start; }
    }
    if count > max { max = count; best = Some((start, end)); }
    (max >= 3, max, if max >= 3 { best } else { None })
}
fn analyze(fp: &[Level]) -> PyResult<Analysis> {
    let (mut buy, mut sell) = (Vec::new(), Vec::new());
    for &(level, bv, sv) in fp {
        if bv + sv < 0.001 { continue; }
        if sv == 0.0 && bv > 0.0 { buy.push((level, 300.0, py_round(bv, 4)?, 0.0)); }
        else if bv == 0.0 && sv > 0.0 { sell.push((level, 300.0, 0.0, py_round(sv, 4)?)); }
        else if sv > 0.0 && bv / sv >= 3.0 { buy.push((level, py_round(bv / sv, 2)?, py_round(bv, 4)?, py_round(sv, 4)?)); }
        else if bv > 0.0 && sv / bv >= 3.0 { sell.push((level, py_round(sv / bv, 2)?, py_round(bv, 4)?, py_round(sv, 4)?)); }
    }
    buy.sort_by(|a,b| a.0.total_cmp(&b.0)); sell.sort_by(|a,b| a.0.total_cmp(&b.0));
    let (sb, sbc, sbz) = stacked(&buy); let (ss, ssc, ssz) = stacked(&sell);
    let mut sorted = fp.to_vec(); sorted.sort_by(|a,b| a.0.total_cmp(&b.0));
    let (mut db, mut ds) = (0, 0);
    for pair in sorted.windows(2) {
        if (pair[1].0 - pair[0].0 - 10.0).abs() < 0.01 {
            let (bv, sv) = (pair[0].1, pair[1].2);
            if bv + sv < 0.001 { continue; }
            if (bv > 0.0 && sv == 0.0) || (sv > 0.0 && bv / sv >= 3.0) { db += 1; }
            if (sv > 0.0 && bv == 0.0) || (bv > 0.0 && sv / bv >= 3.0) { ds += 1; }
        }
    }
    let (nb, ns) = (buy.len(), sell.len());
    let dominant = if nb as f64 > ns as f64 * 1.5 { "BUY" } else if ns as f64 > nb as f64 * 1.5 { "SELL" } else { "NEUTRAL" };
    buy.truncate(20); sell.truncate(20);
    Ok((buy, sell, nb, ns, sb, ss, sbc, ssc, sbz, ssz, dominant.into(), (db, ds)))
}
impl Imbalance {
    pub(crate) fn state(&self) -> ImbalanceState { (self.footprint.to_vec(), self.history.to_vec(), self.last_publish_ts_ms) }
    pub(crate) fn restore(&mut self, state: ImbalanceState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.1.iter().zip(WINDOWS).any(|(h,n)| h.len() > n) { return Err(PyValueError::new_err("invalid imbalance state")); }
        self.footprint = state.0.try_into().unwrap(); self.history = state.1.try_into().unwrap(); self.last_publish_ts_ms = state.2; Ok(())
    }
    fn add_trade(&mut self, price: f64, size: f64, maker: bool) -> PyResult<()> {
        if price.is_nan() { return Err(PyValueError::new_err("cannot convert float NaN to integer")); }
        if price.is_infinite() { return Err(PyOverflowError::new_err("cannot convert float infinity to integer")); }
        let floor = (price / 10.0).floor();
        let level = if floor == 0.0 { 0.0 } else { floor * 10.0 };
        for fp in &mut self.footprint {
            let i = fp.iter().position(|v| v.0 == level).unwrap_or_else(|| { fp.push((level, 0.0, 0.0)); fp.len()-1 });
            if maker { fp[i].2 += size; } else { fp[i].1 += size; }
        }
        Ok(())
    }
    fn close(&mut self, i: usize) -> PyResult<()> {
        let result = analyze(&self.footprint[i])?;
        if self.history[i].len() == WINDOWS[i] { self.history[i].remove(0); }
        self.history[i].push(result); self.footprint[i].clear(); Ok(())
    }
    pub(crate) fn seed(&mut self, trades: &Bound<'_, PyAny>, start: &Bound<'_, PyAny>, tfs: Vec<String>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let mut selected = Vec::new();
        for tf in tfs { selected.push(super::TF.iter().position(|(name,_)| *name == tf).ok_or_else(|| PyValueError::new_err(format!("Unsupported timeframe: {tf}")))?); }
        let py = trades.py(); let builtins = py.import("builtins")?;
        let rows = PyList::empty(py);
        for (index, row) in trades.try_iter()?.enumerate() {
            let row = row?;
            let ts = builtins.getattr("int")?.call1((row.get_item("timestamp")?,))?;
            if ts.lt(start)? { rows.append((ts, index, row))?; }
        }
        rows.call_method0("sort")?;
        let mut calc = Self::default(); let mut periods: Vec<Option<Py<PyAny>>> = (0..5).map(|_| None).collect();
        for entry in rows.iter() {
            let ts = entry.get_item(0)?;
            for &i in &selected {
                let duration = super::TF[i].1 * 1000;
                let period = ts.call_method1("__floordiv__", (duration,))?.call_method1("__mul__", (duration,))?;
                let mut current = periods[i].take().map(|value| value.into_bound(py)).unwrap_or_else(|| period.clone());
                while period.gt(&current)? { calc.close(i)?; current = current.call_method1("__add__", (duration,))?; }
                periods[i] = Some(current.unbind());
            }
            let row = entry.get_item(2)?;
            let price = builtins.getattr("float")?.call1((row.get_item("price")?,))?.extract()?;
            let size = builtins.getattr("float")?.call1((row.get_item("quantity")?,))?.extract()?;
            let maker = row.get_item("is_buyer_maker")?.is_truthy()?;
            calc.add_trade(price, size, maker)?;
        }
        if !rows.is_empty() { for &i in &selected { if periods[i].is_some() { calc.close(i)?; } } }
        self.footprint = calc.footprint; self.history = calc.history; Ok(Vec::new())
    }
    pub(crate) fn on_trade(&mut self, py: Python<'_>, ts: i128, price: f64, size: f64, maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> {
        self.add_trade(price, size, maker)?;
        if ts - self.last_publish_ts_ms < 1000 { return Ok(Vec::new()); }
        self.last_publish_ts_ms = ts;
        let mut writes = Vec::new();
        for (i, _) in super::TF.iter().enumerate() {
            let d = self.current_indicators(py, i)?;
            for (k,v) in d.iter() { writes.push((k.extract()?, v.unbind())); }
        }
        Ok(writes)
    }
    pub(crate) fn current_indicators<'py>(&self, py: Python<'py>, i: usize) -> PyResult<Bound<'py, PyDict>> {
            let (tf, _) = super::TF[i];
            let d = PyDict::new(py);
            if self.footprint[i].len() < 5 { return Ok(d); }
            let a = analyze(&self.footprint[i])?;
            d.set_item(format!("imbalance_stacked_buy_live_{tf}"), a.4)?;
            d.set_item(format!("imbalance_stacked_sell_live_{tf}"), a.5)?;
            d.set_item(format!("imbalance_stacked_buy_zone_live_{tf}"), a.8.map(|(x,y)| vec![x,y]))?;
            d.set_item(format!("imbalance_stacked_sell_zone_live_{tf}"), a.9.map(|(x,y)| vec![x,y]))?;
            d.set_item(format!("imbalance_dominant_live_{tf}"), a.10)?;
            d.set_item(format!("imbalance_diagonal_buy_live_{tf}"), a.11.0)?;
            d.set_item(format!("imbalance_diagonal_sell_live_{tf}"), a.11.1)?;
            Ok(d)
    }
    pub(crate) fn indicators<'py>(&self, py: Python<'py>, i: usize) -> PyResult<Bound<'py, PyDict>> {
        let (tf, _) = super::TF[i]; let h = &self.history[i];
        let empty = analyze(&[])?; let last = h.last().unwrap_or(&empty);
        let percentile = |buy: bool| -> PyResult<Option<f64>> {
            if h.len() < 2 { return Ok(None); }
            let value = if buy { last.2 } else { last.3 };
            let count = h[..h.len()-1].iter().filter(|a| if buy { a.2 < value } else { a.3 < value }).count();
            Ok(Some(py_round(count as f64 / (h.len()-1) as f64 * 100.0, 1)?))
        };
        let recent = &h[h.len().saturating_sub(3)..];
        let trend = if recent.len() < 2 { "NEUTRAL" } else if recent.iter().all(|a| a.10 == "BUY") { "BUY_PERSISTING" } else if recent.iter().all(|a| a.10 == "SELL") { "SELL_PERSISTING" } else if recent[recent.len()-2].10 != "BUY" && last.10 == "BUY" { "SHIFTING_BULL" } else if recent[recent.len()-2].10 != "SELL" && last.10 == "SELL" { "SHIFTING_BEAR" } else { "NEUTRAL" };
        let zones = |items: &[Zone]| -> PyResult<Bound<'py, PyList>> {
            let list = PyList::empty(py); for &(price,ratio,buy,sell) in items { let d = PyDict::new(py); d.set_item("price",price)?; d.set_item("ratio",ratio)?; d.set_item("buy_vol",buy)?; d.set_item("sell_vol",sell)?; list.append(d)?; } Ok(list)
        };
        let d = PyDict::new(py);
        d.set_item(format!("imbalance_buy_count_{tf}"),last.2)?; d.set_item(format!("imbalance_sell_count_{tf}"),last.3)?;
        d.set_item(format!("imbalance_buy_percentile_{tf}"),percentile(true)?)?; d.set_item(format!("imbalance_sell_percentile_{tf}"),percentile(false)?)?;
        d.set_item(format!("imbalance_buy_zones_{tf}"),zones(&last.0)?)?; d.set_item(format!("imbalance_sell_zones_{tf}"),zones(&last.1)?)?;
        d.set_item(format!("imbalance_stacked_buy_{tf}"),last.4)?; d.set_item(format!("imbalance_stacked_sell_{tf}"),last.5)?;
        d.set_item(format!("imbalance_stacked_buy_count_{tf}"),last.6)?; d.set_item(format!("imbalance_stacked_sell_count_{tf}"),last.7)?;
        d.set_item(format!("imbalance_stacked_buy_zone_{tf}"),last.8.map(|(x,y)| vec![x,y]))?; d.set_item(format!("imbalance_stacked_sell_zone_{tf}"),last.9.map(|(x,y)| vec![x,y]))?;
        d.set_item(format!("imbalance_dominant_{tf}"),&last.10)?; d.set_item(format!("imbalance_diagonal_buy_{tf}"),last.11.0)?; d.set_item(format!("imbalance_diagonal_sell_{tf}"),last.11.1)?;
        d.set_item(format!("imbalance_trend_{tf}"),trend)?; Ok(d)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, tf: &str, event: i128, init: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let Some(i) = super::TF.iter().position(|(name,_)| *name == tf) else { return Ok(Vec::new()); };
        self.close(i)?; let d = self.indicators(py,i)?;
        let mut writes: Vec<(String, Py<PyAny>)> = d.iter().map(|(k,v)| Ok((k.extract()?,v.unbind()))).collect::<PyResult<_>>()?;
        let snapshot = PyDict::new(py); snapshot.set_item("instrument_id", "BTCUSDT-PERP.BINANCE")?; snapshot.set_item("ts_event",event)?; snapshot.set_item("ts_init",init)?; snapshot.set_item("indicators",d)?; snapshot.set_item("tf",tf)?;
        writes.push(("__data__".into(), snapshot.into_any().unbind())); Ok(writes)
    }
}
