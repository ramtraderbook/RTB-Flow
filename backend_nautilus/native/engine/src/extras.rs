//! State skeleton for the aggTrade order-flow extras calculator.
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Zone = (f64, f64, f64, f64);
type Snapshot = (Vec<Zone>, Vec<Zone>, Option<f64>, Option<f64>, bool, bool, Option<f64>, Option<f64>);

// Bucket, UTC day, completed imbalances, history, count, last imbalance,
// VPIN value, percentile, toxicity, footprints, closed snapshots, last price.
pub(crate) type ExtrasState = ((f64, f64), Option<i64>, Vec<f64>, Vec<f64>, u64, Option<f64>, Option<f64>, Option<f64>, Option<bool>, Option<String>, (Vec<Vec<(f64, f64, f64)>>, Vec<Option<Snapshot>>, Option<f64>));

pub(crate) struct Extras { state: ExtrasState }
impl Default for Extras {
    fn default() -> Self {
        Self { state: ((0.0, 0.0), None, Vec::new(), Vec::new(), 0, None, None, None, None, None, (vec![Vec::new(); 5], vec![None; 5], None)) }
    }
}
impl Extras {
    pub(crate) fn state(&self) -> ExtrasState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: ExtrasState) -> PyResult<()> {
        if state.2.len() > 50 || state.3.len() > 500 || state.10.0.len() != 5 || state.10.1.len() != 5 {
            return Err(PyValueError::new_err("invalid extras state"));
        }
        self.state = state; Ok(())
    }
    pub(crate) fn seed(&mut self) { *self = Self::default(); }
    pub(crate) fn on_trade(&mut self, py: Python<'_>, event: i128, init: i128, price: f64, size: f64, maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> {
        if size == f64::INFINITY { return Err(PyValueError::new_err("positive infinite trade size cannot fill VPIN buckets")); }
        let before = self.state.4;
        if size <= 0.0 { return Ok(Vec::new()); }
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        let day = (event.div_euclid(1_000_000).div_euclid(86_400_000) as i64);
        if self.state.1.is_some_and(|old| old != day) { self.state.0 = (0.0, 0.0); }
        self.state.1 = Some(day);
        self.state.10.2 = Some(price);
        if price.is_nan() { return Err(PyValueError::new_err("cannot convert float NaN to integer")); }
        if price.is_infinite() { return Err(PyOverflowError::new_err("cannot convert float infinity to integer")); }
        let floor = (price / 10.0).floor();
        let level = if floor == 0.0 { 0.0 } else { floor * 10.0 };
        for fp in &mut self.state.10.0 {
            let index = fp.iter().position(|v| v.0 == level).unwrap_or_else(|| { fp.push((level, 0.0, 0.0)); fp.len() - 1 });
            if maker { fp[index].2 += size; } else { fp[index].1 += size; }
        }
        let mut remaining = size;
        while remaining > 0.0 {
            let capacity = 50.0 - (self.state.0.0 + self.state.0.1);
            let take = if remaining < capacity { remaining } else { capacity };
            if maker { self.state.0.1 += take; } else { self.state.0.0 += take; }
            remaining -= take;
            if self.state.0.0 + self.state.0.1 >= 50.0 - 1e-12 {
                let imbalance = (self.state.0.0 - self.state.0.1).abs() / 50.0;
                self.state.5 = Some(imbalance); self.state.4 += 1;
                if self.state.2.len() == 50 { self.state.2.remove(0); }
                self.state.2.push(imbalance);
                self.state.6 = if self.state.4 >= 50 { Some(super::pynum::pynum_sum(self.state.2.clone(), 0.0) / 50.0) } else { None };
                if self.state.4 >= 100 {
                    let value = self.state.6.unwrap();
                    let rank = if self.state.3.is_empty() { 0.0 } else { self.state.3.iter().filter(|x| **x < value).count() as f64 / self.state.3.len() as f64 * 100.0 };
                    let level = if rank >= 99.0 { "EXTREME" } else if rank >= 90.0 { "HIGH" } else if rank >= 50.0 { "NORMAL" } else { "LOW" };
                    self.state.7 = Some(rank); self.state.8 = Some(level == "HIGH" || level == "EXTREME"); self.state.9 = Some(level.to_owned());
                } else { self.state.7 = None; self.state.8 = None; self.state.9 = None; }
                if let Some(value) = self.state.6 { if self.state.3.len() == 500 { self.state.3.remove(0); } self.state.3.push(value); }
                self.state.0 = (0.0, 0.0);
            }
        }
        if self.state.4 <= before { return Ok(Vec::new()); }
        let all = self.indicators(py)?; let d = PyDict::new(py);
        for key in ["vpin_value", "vpin_bucket_count", "vpin_current_bucket_fill", "vpin_imbalance", "vpin_percentile", "vpin_toxicity_active", "vpin_toxicity_level"] { d.set_item(key, all.get_item(key)?.unwrap())?; }
        let mut writes: Vec<(String, Py<PyAny>)> = d.iter().map(|(k, v)| Ok((k.extract()?, v.unbind()))).collect::<PyResult<_>>()?;
        let snapshot = PyDict::new(py); snapshot.set_item("instrument_id", "BTCUSDT-PERP.BINANCE")?; snapshot.set_item("ts_event", event)?; snapshot.set_item("ts_init", init)?; snapshot.set_item("indicators", d)?; snapshot.set_item("source", "vpin")?;
        writes.push(("__data__".into(), snapshot.into_any().unbind())); Ok(writes)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, tf: &str, event: i128, init: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let Some(i) = super::TF.iter().position(|(name, _)| *name == tf) else { return Ok(Vec::new()); };
        let active: Vec<_> = self.state.10.0[i].iter().copied().filter(|v| v.1 + v.2 >= 0.001).collect();
        let result = if active.is_empty() { None } else {
            let mut dominant: Vec<f64> = active.iter().map(|v| if v.1 > v.2 { v.1 } else { v.2 }).collect();
            dominant.sort_by(|a, b| a.total_cmp(b)); let n = dominant.len();
            let median = if n % 2 == 1 { dominant[n / 2] } else { (dominant[n / 2 - 1] + dominant[n / 2]) / 2.0 };
            let threshold = 2.0 * median; let mut buy = Vec::new(); let mut sell = Vec::new();
            for &(price, bv, sv) in &active {
                if (bv > sv && bv > threshold) || (sv > bv && sv > threshold) {
                    let (dom, passive) = if bv > sv { (bv, sv) } else { (sv, bv) };
                    let ratio = if passive == 0.0 { 999.0 } else { dom / passive };
                    let zone = (price, super::pynum::py_round(bv, 8)?, super::pynum::py_round(sv, 8)?, super::pynum::py_round(ratio, 8)?);
                    if bv > sv { buy.push(zone); } else { sell.push(zone); }
                }
            }
            buy.sort_by(|a: &Zone,b: &Zone| b.1.total_cmp(&a.1).then(a.0.total_cmp(&b.0)));
            sell.sort_by(|a: &Zone,b: &Zone| b.2.total_cmp(&a.2).then(a.0.total_cmp(&b.0)));
            buy.truncate(20); sell.truncate(20);
            let nearest = |zones: &[Zone]| -> Option<f64> {
                let last = self.state.10.2?;
                let mut best = zones.first()?.0;
                for zone in &zones[1..] {
                    let distance = (zone.0 - last).abs();
                    let best_distance = (best - last).abs();
                    if distance < best_distance || (distance == best_distance && zone.0 < best) {
                        best = zone.0;
                    }
                }
                Some(best)
            };
            let nb = nearest(&buy); let ns = nearest(&sell);
            let high = active.iter().max_by(|a,b| a.0.total_cmp(&b.0)).unwrap(); let low = active.iter().min_by(|a,b| a.0.total_cmp(&b.0)).unwrap();
            let hi = high.1 > 0.0 && high.2 > 0.0; let lo = low.1 > 0.0 && low.2 > 0.0;
            Some((buy, sell, nb, ns, hi, lo, if hi { Some(high.0) } else { None }, if lo { Some(low.0) } else { None }))
        };
        self.state.10.1[i] = result; self.state.10.0[i].clear();
        let all = self.indicators(py)?; let d = PyDict::new(py);
        for (k,v) in all.iter() { let key: String = k.extract()?; if key.ends_with(&format!("_{tf}")) { d.set_item(k,v)?; } }
        let mut writes: Vec<(String, Py<PyAny>)> = d.iter().map(|(k,v)| Ok((k.extract()?,v.unbind()))).collect::<PyResult<_>>()?;
        let snapshot = PyDict::new(py); snapshot.set_item("instrument_id", "BTCUSDT-PERP.BINANCE")?; snapshot.set_item("ts_event",event)?; snapshot.set_item("ts_init",init)?; snapshot.set_item("indicators",d)?; snapshot.set_item("source",tf)?;
        writes.push(("__data__".into(), snapshot.into_any().unbind())); Ok(writes)
    }
    pub(crate) fn indicators<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("vpin_value", self.state.6)?;
        d.set_item("vpin_bucket_count", self.state.4)?;
        d.set_item("vpin_current_bucket_fill", super::pynum::py_round((self.state.0.0 + self.state.0.1) / 50.0, 12)?)?;
        d.set_item("vpin_imbalance", self.state.5)?;
        d.set_item("vpin_percentile", self.state.7)?;
        d.set_item("vpin_toxicity_active", self.state.8)?;
        d.set_item("vpin_toxicity_level", &self.state.9)?;
        for (i, (tf, _)) in super::TF.iter().enumerate() {
            let keys = ["poi_buy_count", "poi_sell_count", "poi_buy_zones", "poi_sell_zones", "poi_nearest_buy", "poi_nearest_sell", "unfinished_auction_high", "unfinished_auction_low", "unfinished_auction_high_price", "unfinished_auction_low_price"];
            if let Some(s) = &self.state.10.1[i] {
                let zones = |items: &[Zone]| -> PyResult<Bound<'py, PyList>> { let out = PyList::empty(py); for &(price,buy,sell,ratio) in items { let z = PyDict::new(py); z.set_item("price",price)?; z.set_item("buy_vol",buy)?; z.set_item("sell_vol",sell)?; z.set_item("ratio",ratio)?; out.append(z)?; } Ok(out) };
                d.set_item(format!("{}_{tf}", keys[0]), s.0.len())?; d.set_item(format!("{}_{tf}", keys[1]), s.1.len())?;
                d.set_item(format!("{}_{tf}", keys[2]), zones(&s.0)?)?; d.set_item(format!("{}_{tf}", keys[3]), zones(&s.1)?)?;
                d.set_item(format!("{}_{tf}", keys[4]), s.2)?; d.set_item(format!("{}_{tf}", keys[5]), s.3)?;
                d.set_item(format!("{}_{tf}", keys[6]), s.4)?; d.set_item(format!("{}_{tf}", keys[7]), s.5)?;
                d.set_item(format!("{}_{tf}", keys[8]), s.6)?; d.set_item(format!("{}_{tf}", keys[9]), s.7)?;
            } else { for key in keys { d.set_item(format!("{key}_{tf}"), py.None())?; } }
        }
        Ok(d)
    }
}
