//! Trapped detector checkpoint skeleton; calculation follows in a later step.
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Zone = (f64, f64, f64, i64, f64);

// Ordered price bins and zones preserve Python dict insertion order.
pub(crate) type TrappedState = (Vec<Vec<(f64, f64, f64)>>, Vec<Vec<(f64, f64, f64, i64)>>, Vec<i64>, Vec<Vec<f64>>, Vec<Vec<(f64, i64, i64, i64, f64, f64)>>, Vec<f64>, f64);

pub(crate) struct Trapped { state: TrappedState }
impl Default for Trapped {
    fn default() -> Self {
        Self { state: (vec![Vec::new(); 5], vec![Vec::new(); 5], vec![0; 5], vec![Vec::new(); 5], vec![Vec::new(); 3], vec![0.0; 3], 0.0) }
    }
}
impl Trapped {
    pub(crate) fn seed(&mut self) { *self = Self::default(); }
    pub(crate) fn on_trade(&mut self, price: f64, size: f64, is_buyer_maker: bool) -> PyResult<()> {
        self.state.6 = price;
        let scaled = price / 50.0;
        if scaled.is_nan() {
            return Err(PyValueError::new_err("cannot convert float NaN to integer"));
        }
        if scaled.is_infinite() {
            return Err(PyOverflowError::new_err("cannot convert float infinity to integer"));
        }
        let level = scaled.floor() * 50.0;
        for buf in &mut self.state.0 {
            let index = match buf.iter().position(|entry| entry.0 == level) {
                Some(index) => index,
                None => { buf.push((level, 0.0, 0.0)); buf.len() - 1 }
            };
            if is_buyer_maker {
                buf[index].2 += size;
            } else {
                buf[index].1 += size;
            }
        }
        Ok(())
    }
    pub(crate) fn close_period(&mut self, py: Python<'_>, tf: usize) -> PyResult<()> {
        let buf = &self.state.0[tf];
        if buf.is_empty() {
            self.state.2[tf] += 1;
            return Ok(());
        }
        let mut volumes: Vec<f64> = buf.iter().map(|(_, buy, sell)| buy + sell).collect();
        if volumes.iter().any(|v| v.is_nan()) {
            // Only Python's stable list.sort reproduces its non-total NaN ordering.
            let values = PyList::new(py, &volumes)?;
            values.call_method0("sort")?;
            volumes = values.extract()?;
        } else {
            // Stable sorting retains Python's input order for equal values, including signed zero.
            volumes.sort_by(|a, b| a.partial_cmp(b).expect("NaN excluded"));
        }
        let p75 = volumes[(volumes.len() * 3 / 4).min(volumes.len() - 1)];
        self.state.3[tf].push(p75);
        let max_age = [96, 64, 24, 42, 30][tf];
        if self.state.3[tf].len() > max_age as usize { self.state.3[tf].remove(0); }
        let current = self.state.2[tf];
        for &(level, buy, sell) in buf {
            let total = buy + sell;
            if total >= p75 && total > 0.0 {
                let entry = (level, buy, sell, current);
                match self.state.1[tf].iter().position(|v| v.0 == level) {
                    Some(index) => self.state.1[tf][index] = entry,
                    None => self.state.1[tf].push(entry),
                }
            }
        }
        self.state.1[tf].retain(|v| current - v.3 <= max_age);
        self.state.0[tf].clear();
        self.state.2[tf] += 1;
        Ok(())
    }
    fn zones(&self, tf: usize) -> PyResult<(Vec<Zone>, Vec<Zone>)> {
        let price = self.state.6;
        let mut longs = Vec::new();
        let mut shorts = Vec::new();
        if price <= 0.0 { return Ok((longs, shorts)); }
        let threshold = price * [0.15, 0.20, 0.35, 0.60, 1.00][tf] / 100.0;
        for &(level, buy, sell, bar) in &self.state.1[tf] {
            let side = if buy > 0.0 && level > 0.0 && price < level - threshold { Some(true) }
                else if sell > 0.0 && level > 0.0 && price > level + threshold { Some(false) }
                else { None };
            if let Some(long) = side {
                let loss = if long { (level - price) / level * 100.0 } else { (price - level) / level * 100.0 };
                let zone = (level, super::pynum::py_round(buy, 4)?, super::pynum::py_round(sell, 4)?, self.state.2[tf] - bar, super::pynum::py_round(loss, 2)?);
                if long { longs.push(zone); } else { shorts.push(zone); }
            }
        }
        let sort = |zones: &mut Vec<Zone>| { zones.sort_by(|a, b| b.4.partial_cmp(&a.4).unwrap_or(std::cmp::Ordering::Equal)); zones.truncate(20); };
        sort(&mut longs); sort(&mut shorts);
        Ok((longs, shorts))
    }
    fn snapshot(&mut self, tf: usize, now: f64, longs: &[Zone], shorts: &[Zone]) -> PyResult<()> {
        if tf >= 3 || now - self.state.5[tf] < 10.0 { return Ok(()); }
        let all: Vec<Zone> = longs.iter().chain(shorts).copied().collect();
        let values: Vec<f64> = all.iter().map(|z| z.1 + z.2).collect();
        let volume = super::pynum::py_fsum_builtin(&values, 0.0);
        let loss = all.iter().fold(0.0_f64, |m, z| if z.4 > m { z.4 } else { m });
        let hist = &mut self.state.4[tf];
        if hist.len() == [96, 64, 24][tf] { hist.remove(0); }
        hist.push((now, longs.len() as i64, shorts.len() as i64, all.len() as i64, super::pynum::py_round(volume, 4)?, super::pynum::py_round(loss, 2)?));
        self.state.5[tf] = now;
        Ok(())
    }
    fn zone_dict<'py>(py: Python<'py>, z: &Zone) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("level", z.0)?; d.set_item("buy_vol", z.1)?; d.set_item("sell_vol", z.2)?;
        d.set_item("bars_ago", z.3)?; d.set_item("loss_pct", z.4)?;
        Ok(d)
    }
    pub(crate) fn indicators<'py>(&self, py: Python<'py>, tf: usize) -> PyResult<Bound<'py, PyDict>> {
        let (longs, shorts) = self.zones(tf)?;
        let name = super::TF[tf].0;
        let d = PyDict::new(py);
        for (side, zones, buy) in [("longs", &longs, true), ("shorts", &shorts, false)] {
            d.set_item(format!("trapped_{side}_active_{name}"), !zones.is_empty())?;
            d.set_item(format!("trapped_{side}_count_{name}"), zones.len())?;
            let values: Vec<f64> = zones.iter().map(|z| if buy { z.1 } else { z.2 }).collect();
            if values.is_empty() { d.set_item(format!("trapped_{side}_volume_{name}"), 0)?; }
            else { d.set_item(format!("trapped_{side}_volume_{name}"), super::pynum::py_round(super::pynum::py_fsum_builtin(&values, 0.0), 4)?)?; }
            let list = PyList::empty(py);
            for z in zones.iter().take(10) { list.append(Self::zone_dict(py, z)?)?; }
            let nearest = if list.is_empty() { py.None().into_bound(py) } else { list.get_item(0)? };
            d.set_item(format!("trapped_{side}_zones_{name}"), list)?;
            d.set_item(format!("trapped_{side}_nearest_{name}"), nearest)?;
        }
        let hist = if tf < 3 { &self.state.4[tf][..] } else { &[][..] };
        let mut pcts = [None; 3];
        let mut severity = None;
        if hist.len() >= 5 {
            let values: Vec<f64> = longs.iter().chain(&shorts).map(|z| z.1 + z.2).collect();
            let volume = super::pynum::py_fsum_builtin(&values, 0.0);
            let counts = [hist.iter().filter(|h| h.1 < longs.len() as i64).count(), hist.iter().filter(|h| h.2 < shorts.len() as i64).count(), hist.iter().filter(|h| h.4 < volume).count()];
            let ranks = counts.map(|n| n as f64 / hist.len() as f64 * 100.0);
            for i in 0..3 { pcts[i] = Some(super::pynum::py_round(ranks[i], 1)?); }
            let max = ranks.into_iter().fold(0.0_f64, f64::max);
            severity = Some(if max >= 90.0 { "EXTREME" } else if max >= 75.0 { "STRONG" } else if max >= 50.0 { "NORMAL" } else { "WEAK" });
        }
        d.set_item(format!("trapped_longs_count_pct_{name}"), pcts[0])?;
        d.set_item(format!("trapped_shorts_count_pct_{name}"), pcts[1])?;
        d.set_item(format!("trapped_volume_pct_{name}"), pcts[2])?;
        d.set_item(format!("trapped_severity_{name}"), severity)?;
        let dominant = if longs.len() as f64 > shorts.len() as f64 * 1.3 { "LONGS" } else if shorts.len() as f64 > longs.len() as f64 * 1.3 { "SHORTS" } else { "BALANCED" };
        d.set_item(format!("trapped_dominant_{name}"), dominant)?;
        let loss = longs.iter().chain(&shorts).fold(0.0_f64, |m, z| if z.4 > m { z.4 } else { m });
        d.set_item(format!("trapped_max_loss_pct_{name}"), super::pynum::py_round(loss, 2)?)?;
        Ok(d)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, tf: &str, event: i128, init: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let Some(i) = super::TF.iter().position(|(name, _)| *name == tf) else { return Ok(Vec::new()); };
        self.close_period(py, i)?;
        let (longs, shorts) = self.zones(i)?;
        self.snapshot(i, event as f64 / 1e9, &longs, &shorts)?;
        let indicators = self.indicators(py, i)?;
        let mut writes: Vec<(String, Py<PyAny>)> = indicators.iter().map(|(k, v)| Ok((k.extract()?, v.unbind()))).collect::<PyResult<_>>()?;
        let data = PyDict::new(py);
        data.set_item("instrument_id", "BTCUSDT-PERP.BINANCE")?;
        data.set_item("ts_event", event)?; data.set_item("ts_init", init)?;
        data.set_item("indicators", indicators)?; data.set_item("tf", tf)?;
        writes.push(("__data__".into(), data.into_any().unbind()));
        Ok(writes)
    }
    pub(crate) fn state(&self) -> TrappedState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: TrappedState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.2.len() != 5 || state.3.len() != 5 || state.4.len() != 3 || state.5.len() != 3 || state.3.iter().zip([96, 64, 24, 42, 30]).any(|(h, n)| h.len() > n) || state.4.iter().zip([96, 64, 24]).any(|(h, n)| h.len() > n) {
            return Err(PyValueError::new_err("invalid trapped state"));
        }
        // Both collections model Python price-keyed dictionaries.
        for prices in state.0.iter().map(|entries| entries.iter().map(|e| e.0).collect::<Vec<_>>())
            .chain(state.1.iter().map(|entries| entries.iter().map(|e| e.0).collect::<Vec<_>>())) {
            if prices.iter().enumerate().any(|(i, price)| prices[..i].contains(price)) {
                return Err(PyValueError::new_err("invalid trapped state"));
            }
        }
        self.state = state;
        Ok(())
    }
}
