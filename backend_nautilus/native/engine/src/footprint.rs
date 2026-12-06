//! Native `FootprintCalculator._build_profile` and the
//! live-scalar subset, bit-identical to backend_nautilus/indicators/orderflow/footprint.py.
//! Returns None for the empty / zero-volume shapes, which stay in Python.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyList, PyTuple};

const TICK_SIZE: f64 = 10.0;

// State is kept independently for each timeframe: a late trade can be
// pending in a shorter timeframe while already ingested in a longer one.
#[derive(Clone, Default)]
struct Bucket {
    buy: f64,
    sell: f64,
    count: u64,
}

#[derive(Clone)]
struct ActiveBar {
    start_ms: i128,
    end_ms: i128,
    levels: std::collections::BTreeMap<i64, Bucket>,
    awaiting: bool,
    last_trade_ms: i64,
}

#[derive(Clone)]
struct PendingTrade {
    timestamp_ms: i128,
    price: f64,
    quantity: f64,
    buyer_maker: bool,
    sequence: u64,
}

#[derive(Default)]
pub(crate) struct Footprint {
    active: Vec<Option<ActiveBar>>,
    pending: Vec<std::collections::VecDeque<PendingTrade>>,
    pending_order: Vec<usize>,
    pending_count: usize,
    pending_sequence: u64,
    check_counter: u8,
    last_publish_ms: i128,
    seen: [bool; 5],
    naked: Vec<Vec<(f64, u64, bool)>>,
    seeded: [bool; 5],
}

type BucketState = (i64, f64, f64, u64);
type ActiveState = (i128, i128, Vec<BucketState>, bool, i64);
type PendingState = (i128, f64, f64, bool, u64);
pub(crate) type FootprintState = (Vec<Option<ActiveState>>, Vec<Vec<PendingState>>, usize, u64, u8, i128, Vec<bool>, Vec<Vec<(f64, u64, bool)>>, Vec<bool>, Vec<usize>);

pub(crate) fn roundtrip_overflows(ms: i128) -> bool {
    ms > 0 && ((ms as f64 / 1000.0) * 1000.0) >= (i128::MAX as f64)
}

impl Footprint {
    pub(crate) fn naked_len(&self, tf: &str) -> usize {
        ["5m", "15m", "1h", "4h", "1D"].iter().position(|&name| name == tf)
            .and_then(|i| self.naked.get(i)).map_or(0, Vec::len)
    }
    pub(crate) fn state(&self) -> FootprintState {
        let active = self.active.iter().map(|bar| bar.as_ref().map(|b| (b.start_ms, b.end_ms, b.levels.iter().map(|(&price, v)| (price, v.buy, v.sell, v.count)).collect(), b.awaiting, b.last_trade_ms))).collect();
        let pending = self.pending.iter().map(|q| q.iter().map(|t| (t.timestamp_ms, t.price, t.quantity, t.buyer_maker, t.sequence)).collect()).collect();
        (active, pending, self.pending_count, self.pending_sequence, self.check_counter, self.last_publish_ms, self.seen.to_vec(), self.naked.clone(), self.seeded.to_vec(), self.pending_order.clone())
    }
    pub(crate) fn restore(&mut self, state: FootprintState) -> PyResult<()> {
        let (active, pending, count, sequence, check, last_publish_ms, seen, naked, seeded, order) = state;
        if seen.len() != 5 || seeded.len() != 5 || ![0, 5].contains(&active.len()) || pending.len() != active.len() || naked.len() != active.len() {
            return Err(pyo3::exceptions::PyValueError::new_err("invalid footprint state"));
        }
        let mut unique = order.clone();
        unique.sort_unstable();
        if unique != pending.iter().enumerate().filter_map(|(i, q)| (!q.is_empty()).then_some(i)).collect::<Vec<_>>() {
            return Err(pyo3::exceptions::PyValueError::new_err("invalid footprint pending order"));
        }
        if active.iter().flatten().any(|bar| roundtrip_overflows(bar.0) || roundtrip_overflows(bar.1)) {
            return Err(pyo3::exceptions::PyValueError::new_err("footprint timestamp exceeds float precision"));
        }
        self.active = active.into_iter().map(|bar| bar.map(|(start_ms, end_ms, levels, awaiting, last_trade_ms)| ActiveBar { start_ms, end_ms, levels: levels.into_iter().map(|(price, buy, sell, count)| (price, Bucket { buy, sell, count })).collect(), awaiting, last_trade_ms })).collect();
        self.pending = pending.into_iter().map(|q| q.into_iter().map(|(timestamp_ms, price, quantity, buyer_maker, sequence)| PendingTrade { timestamp_ms, price, quantity, buyer_maker, sequence }).collect()).collect();
        self.pending_order = order;
        self.pending_count = count; self.pending_sequence = sequence; self.check_counter = check; self.last_publish_ms = last_publish_ms; self.seen = seen.try_into().unwrap(); self.naked = naked; self.seeded = seeded.try_into().unwrap();
        Ok(())
    }
    pub(crate) fn on_trade(&mut self, py: Python<'_>, ts_ns: i128, price: f64, qty: f64, maker: bool, discarded: &mut Vec<(i128, String, i128, i128)>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        let ts = ts_ns.div_euclid(1_000_000);
        if self.active.first().is_none_or(|bar| bar.is_none()) { self.seed(ts); }
        if ts > 0 && !(price <= 0.0) && !(qty <= 0.0) {
            if price.is_nan() { return Err(pyo3::exceptions::PyValueError::new_err("cannot convert float NaN to integer")); }
            if price.is_infinite() { return Err(pyo3::exceptions::PyOverflowError::new_err("cannot convert float infinity to integer")); }
            let level = (price / 10.0).floor() as i64 * 10;
            let needed = self.active.iter().filter(|b| b.as_ref().is_some_and(|b| ts > b.end_ms)).count();
            while self.pending_count + needed > 50_000 {
                let sequence = self.pending.iter().filter_map(|q| q.front().map(|t| t.sequence)).min().unwrap();
                for &i in &self.pending_order {
                    let q = &mut self.pending[i];
                    if q.front().is_some_and(|t| t.sequence == sequence) {
                        let trade = q.pop_front().unwrap();
                        self.pending_count -= 1;
                        let bar = self.active[i].as_ref().unwrap();
                        discarded.push((trade.timestamp_ms, ["5m", "15m", "1h", "4h", "1D"][i].to_string(), bar.start_ms, bar.end_ms));
                    }
                }
                self.pending_order.retain(|&i| !self.pending[i].is_empty());
            }
            if needed > 0 { self.pending_sequence += 1; }
            for i in 0..self.active.len() {
                if let Some(bar) = &mut self.active[i] {
                    if ts > bar.end_ms { if self.pending[i].is_empty() { self.pending_order.push(i); } self.pending[i].push_back(PendingTrade { timestamp_ms: ts, price, quantity: qty, buyer_maker: maker, sequence: self.pending_sequence }); self.pending_count += 1; }
                    else if ts >= bar.start_ms { let bucket = bar.levels.entry(level).or_default(); if maker { bucket.sell += qty; } else { bucket.buy += qty; } bucket.count += 1; bar.awaiting = false; bar.last_trade_ms = ts as i64; }
                }
            }
            self.check_counter = (self.check_counter + 1) % 10;
            if self.check_counter == 0 { for (i, entries) in self.naked.iter_mut().enumerate() { let tol = [0.0001, 0.0003, 0.0003, 0.0005, 0.0005][i]; for entry in entries { if !entry.2 && (entry.0-price).abs()/entry.0 <= tol { entry.2 = true; } } } }
        }
        if ts - self.last_publish_ms < 1000 { return Ok(Vec::new()); }
        self.last_publish_ms = ts;
        self.publish(py, None)
    }
    fn publish(&self, py: Python<'_>, only: Option<usize>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let mut writes = Vec::new();
        let names = ["5m", "15m", "1h", "4h", "1D"];
        for (i, tf) in names.iter().enumerate() {
            if only.is_some_and(|x| x != i) { continue; }
            let bar = self.active.get(i).and_then(|b| b.as_ref());
            let fp = PyDict::new(py);
            if let Some(bar) = bar { for (&price, bucket) in &bar.levels { let b = PyDict::new(py); b.set_item("buy_vol", bucket.buy)?; b.set_item("sell_vol", bucket.sell)?; b.set_item("trade_count", bucket.count)?; fp.set_item(price as f64, b)?; } }
            let scalars = if fp.len() >= 5 { build_scalars(py, &fp)? } else { None };
            for (j, name) in ["vpoc", "poc_delta", "vah", "val", "single_prints", "high_vol_nodes", "low_vol_nodes"].iter().enumerate() {
                let value = if let Some(ref s) = scalars { s.get_item(j)?.unbind() } else if j < 4 { 0.0_f64.into_pyobject(py)?.into_any().unbind() } else { PyList::empty(py).into_any().unbind() };
                writes.push((format!("footprint_{name}_live_{tf}"), value));
            }
        }
        for (i, tf) in names.iter().enumerate().skip(2) {
            if only.is_some_and(|x| x != i) { continue; }
            let bar = self.active.get(i).and_then(|b| b.as_ref());
            let fp = PyDict::new(py);
            if let Some(bar) = bar { for (&price, bucket) in &bar.levels { let b = PyDict::new(py); b.set_item("buy_vol", bucket.buy)?; b.set_item("sell_vol", bucket.sell)?; b.set_item("trade_count", bucket.count)?; fp.set_item(price as f64, b)?; } }
            let prof = build_profile(py, &fp)?;
            let start = bar.map_or(0.0, |b| b.start_ms as f64 / 1000.0); let end = bar.map_or(0.0, |b| b.end_ms as f64 / 1000.0);
            let last = bar.map_or(0.0, |b| if b.last_trade_ms > 0 { b.last_trade_ms as f64 / 1000.0 } else { 0.0 });
            let effective = if start > 0.0 && last >= start { last } else { start }; let elapsed = if start > 0.0 { (effective-start).max(0.0) } else { 0.0 }; let remaining = if end > 0.0 { (end-effective).max(0.0) } else { 0.0 }; let duration = (end-start).max(0.0); let progress = if duration > 0.0 { (elapsed/duration*100.0).clamp(0.0,100.0) } else { 0.0 };
            let get = |key: &str| -> PyResult<Py<PyAny>> { if let Some(ref p) = prof { Ok(p.get_item(key)?.unwrap().unbind()) } else if key == "profile" { Ok(PyList::empty(py).into_any().unbind()) } else { Ok(0.0_f64.into_pyobject(py)?.into_any().unbind()) } };
            let round = |v: f64, n: i32| -> PyResult<Py<PyAny>> { Ok(super::pynum::py_round(v,n)?.into_pyobject(py)?.into_any().unbind()) };
            let mut add = |name: &str, v: Py<PyAny>| writes.push((format!("footprint_live_{name}_{tf}"), v));
            add("profile", get("profile")?); add("vpoc", get("vpoc")?); add("poc_delta", get("poc_delta")?);
            add("state", if bar.is_none_or(|b| b.awaiting) { "AWAITING_TRADES" } else { "ACTIVE" }.into_pyobject(py)?.into_any().unbind());
            add("start_ts", if start > 0.0 { Some((start*1000.0) as i128) } else { None }.into_pyobject(py)?.into_any().unbind());
            add("end_ts", if end > 0.0 { Some((end*1000.0) as i128) } else { None }.into_pyobject(py)?.into_any().unbind());
            add("elapsed_s", round(elapsed,1)?); add("remaining_s", round(remaining,1)?); add("progress_pct", round(progress,1)?); add("duration_s", round(duration,1)?);
            add("trade_count", bar.map_or(0, |b| b.levels.values().map(|v| v.count).sum::<u64>()).into_pyobject(py)?.into_any().unbind());
            for name in ["total_buy", "total_sell", "total_vol"] { let v: f64 = get(name)?.bind(py).extract()?; add(name,round(v,6)?); }
            add("last_trade_ts", if start > 0.0 && last >= start { Some((last*1000.0) as i64) } else { None }.into_pyobject(py)?.into_any().unbind());
            add("levels", fp.len().into_pyobject(py)?.into_any().unbind()); add("seeded", self.seeded[i].into_pyobject(py)?.to_owned().into_any().unbind());
        }
        Ok(writes)
    }
    pub(crate) fn close(&mut self, py: Python<'_>, tf: &str, ts_ns: i128, close: f64) -> PyResult<(bool, Vec<(String, Py<PyAny>)>)> {
        let names = ["5m", "15m", "1h", "4h", "1D"]; let durations = [300_000,900_000,3_600_000,14_400_000,86_400_000];
        let Some(i) = names.iter().position(|&n| n == tf) else { return Ok((false, Vec::new())); };
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        let ts = ts_ns.div_euclid(1_000_000); let duration: i128 = durations[i]; let start = ((ts as f64 / duration as f64).ceil() as i128 - 1) * duration;
        if self.active.is_empty() {
            self.last_publish_ms = -1000;
            self.active = vec![None; 5];
            self.pending = (0..5).map(|_| std::collections::VecDeque::new()).collect();
            self.naked = vec![Vec::new(); 5];
        }
        if self.active[i].as_ref().is_some_and(|b| start < b.start_ms) { return Ok((false, Vec::new())); }
        let cold = self.active[i].as_ref().is_some_and(|b| start > b.start_ms && !self.seen[i] && b.awaiting && b.levels.is_empty()) && self.pending[i].iter().any(|t| start <= t.timestamp_ms && t.timestamp_ms < start+duration);
        if cold { self.active[i] = Some(ActiveBar {start_ms:start,end_ms:start+duration,levels:Default::default(),awaiting:true,last_trade_ms:0}); self.ingest(i, true, py, &mut Vec::new(), false)?; }
        self.seen[i] = true;
        let mut writes = Vec::new();
        if self.active[i].as_ref().is_some_and(|b| b.start_ms == start) {
            let fp = PyDict::new(py); for (&price, bucket) in &self.active[i].as_ref().unwrap().levels { let b = PyDict::new(py); b.set_item("buy_vol",bucket.buy)?; b.set_item("sell_vol",bucket.sell)?; b.set_item("trade_count",bucket.count)?; fp.set_item(price as f64,b)?; }
            let profile = build_profile(py, &fp)?;
            let get = |key: &str| -> PyResult<Py<PyAny>> { if let Some(ref p)=profile { Ok(p.get_item(key)?.unwrap().unbind()) } else if ["profile","single_prints","high_vol_nodes","low_vol_nodes"].contains(&key) { Ok(PyList::empty(py).into_any().unbind()) } else { Ok(0.0_f64.into_pyobject(py)?.into_any().unbind()) } };
            let vpoc: f64 = get("vpoc")?.bind(py).extract()?;
            if vpoc > 0.0 { let tol = [0.0001,0.0003,0.0003,0.0005,0.0005][i]; if !self.naked[i].iter().any(|x| !x.2 && (x.0-vpoc).abs()/vpoc < tol) { self.naked[i].push((vpoc,0,false)); let mut naked: Vec<_> = self.naked[i].iter().copied().filter(|x| !x.2).collect(); let visited: Vec<_> = self.naked[i].iter().copied().filter(|x| x.2).collect(); if naked.len() > 50 { naked.drain(..naked.len()-50); } naked.extend(visited.into_iter().rev().take(10).collect::<Vec<_>>().into_iter().rev()); self.naked[i] = naked; } for e in &mut self.naked[i] { if !e.2 { e.1 += 1; } } }
            for key in ["vpoc","vah","val","profile","single_prints","poc_delta","high_vol_nodes","low_vol_nodes"] { writes.push((format!("footprint_{key}_{tf}"),get(key)?)); }
            for (j, name) in names.iter().enumerate() {
                let mut entries: Vec<(f64, f64, u64)> = self.naked[j].iter().filter(|e| !e.2).map(|e| (e.0, if close > 0.0 {(e.0-close)/close*100.0} else {0.0}, e.1)).collect();
                if close > 0.0 {
                    let mut ordered = entries.into_iter().map(|e| Ok((super::pynum::py_round(e.1, 4)?.abs(), e))).collect::<PyResult<Vec<_>>>()?;
                    ordered.sort_by(|a,b| a.0.total_cmp(&b.0));
                    entries = ordered.into_iter().map(|(_, e)| e).collect();
                }
                let above = entries.iter().find(|e| close > 0.0 && e.1 > 0.0 && e.1.abs() <= 3.0); let below = entries.iter().find(|e| close > 0.0 && e.1 <= 0.0 && e.1.abs() <= 3.0);
                writes.push((format!("naked_vpoc_count_{name}"), entries.iter().filter(|e| !(close > 0.0) || e.1.abs() <= 5.0).count().into_pyobject(py)?.into_any().unbind()));
                for (suffix, entry, field) in [("nearest_above",above,0),("nearest_below",below,0),("nearest_above_dist",above,1),("nearest_below_dist",below,1),("nearest_above_bars",above,2),("nearest_below_bars",below,2)] {
                    let val = match entry { None => py.None(), Some(e) if field == 0 => e.0.into_pyobject(py)?.into_any().unbind(), Some(e) if field == 1 => super::pynum::py_round(e.1,4)?.into_pyobject(py)?.into_any().unbind(), Some(e) => e.2.into_pyobject(py)?.into_any().unbind() }; writes.push((format!("naked_vpoc_{suffix}_{name}"),val));
                }
            }
        }
        if !writes.is_empty() { self.active[i] = None; }
        Ok((true, writes))
    }
    pub(crate) fn open_next(&mut self, py: Python<'_>, tf: &str, ts_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let names = ["5m", "15m", "1h", "4h", "1D"];
        let durations: [i128; 5] = [300_000,900_000,3_600_000,14_400_000,86_400_000];
        let Some(i) = names.iter().position(|&n| n == tf) else { return Ok(Vec::new()); };
        let ts = ts_ns.div_euclid(1_000_000);
        let duration = durations[i];
        let start = ((ts as f64 / duration as f64).ceil() as i128 - 1) * duration;
        let mut writes = Vec::new();
        self.active[i] = Some(ActiveBar {start_ms:start+duration,end_ms:start+2*duration,levels:Default::default(),awaiting:true,last_trade_ms:0});
        self.ingest(i, false, py, &mut writes, true)?;
        if i == 0 { for q in &mut self.pending { let before=q.len(); q.retain(|t| t.timestamp_ms > start+duration); self.pending_count -= before-q.len(); } self.pending_order.retain(|&i| !self.pending[i].is_empty()); }
        Ok(writes)
    }
    fn ingest(&mut self, i: usize, include_start: bool, py: Python<'_>, writes: &mut Vec<(String, Py<PyAny>)>, publish: bool) -> PyResult<()> {
        let mut remaining = std::collections::VecDeque::new(); let mut at_published = false;
        while let Some(t) = self.pending[i].pop_front() {
            let bar = self.active[i].as_mut().unwrap();
            if t.timestamp_ms > bar.end_ms { remaining.push_back(t); continue; }
            self.pending_count -= 1;
            if t.timestamp_ms < bar.start_ms || (t.timestamp_ms == bar.start_ms && !include_start) { continue; }
            let level = (t.price/10.0).floor() as i64 * 10; let bucket=bar.levels.entry(level).or_default(); if t.buyer_maker {bucket.sell+=t.quantity;} else {bucket.buy+=t.quantity;} bucket.count+=1; bar.awaiting=false; bar.last_trade_ms=t.timestamp_ms as i64;
            if publish && t.timestamp_ms <= self.last_publish_ms && !at_published { writes.extend(self.publish(py,Some(i))?); at_published=t.timestamp_ms == self.last_publish_ms; }
        }
        self.pending[i] = remaining;
        if self.pending[i].is_empty() { self.pending_order.retain(|&index| index != i); }
        Ok(())
    }
    pub(crate) fn seed(&mut self, start_ms: i128) {
        const DURATIONS: [i128; 5] = [300_000, 900_000, 3_600_000, 14_400_000, 86_400_000];
        if self.active.is_empty() {
            self.last_publish_ms = -1000;
            self.active = vec![None; 5];
            self.pending = (0..5).map(|_| std::collections::VecDeque::new()).collect();
            self.naked = vec![Vec::new(); 5];
        }
        for (index, duration) in DURATIONS.iter().enumerate() {
            let start = start_ms.div_euclid(*duration) * duration;
            if self.active[index].as_ref().is_some_and(|bar| bar.start_ms == start) {
                continue;
            }
            self.active[index] = Some(ActiveBar {
                start_ms: start,
                end_ms: start + duration,
                levels: std::collections::BTreeMap::new(),
                awaiting: true,
                last_trade_ms: 0,
            });
        }
    }
}


struct Level {
    key: Py<PyAny>,
    price: f64,
    buy: f64,
    sell: f64,
    total: f64,
    count: Py<PyAny>,
}

struct Core {
    levels: Vec<Level>,
    total_buy: f64,
    total_sell: f64,
    total_vol: f64,
    vpoc: usize,
    lo: usize,
    hi: usize,
}

fn get<'py>(d: &Bound<'py, PyDict>, k: &str) -> PyResult<Bound<'py, PyAny>> {
    d.get_item(k)?.ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(k.to_string()))
}

fn core(py: Python<'_>, fp: &Bound<'_, PyDict>) -> PyResult<Option<Core>> {
    if fp.is_empty() {
        return Ok(None);
    }
    // Only exact, finite Python floats take the native path. Anything else
    // (NaN/inf volumes, NaN or integer keys, integer volumes) returns None so
    // the Python oracle computes it: identical bits and types by construction.
    let finite_float = |v: &Bound<'_, PyAny>| -> Option<f64> {
        if !v.is_exact_instance_of::<PyFloat>() {
            return None;
        }
        v.extract().ok()
    };
    let mut levels = Vec::with_capacity(fp.len());
    for (key, data) in fp.iter() {
        let Ok(data) = data.cast::<PyDict>() else { return Ok(None) };
        let (Some(price), Some(buy), Some(sell)) = (
            finite_float(&key),
            finite_float(&get(data, "buy_vol")?),
            finite_float(&get(data, "sell_vol")?),
        ) else {
            return Ok(None);
        };
        levels.push(Level {
            price,
            key: key.unbind(),
            buy,
            sell,
            total: buy + sell,
            count: get(data, "trade_count")?.unbind(),
        });
    }
    // list.sort is stable; prices are distinct dict keys.
    levels.sort_by(|a, b| a.price.total_cmp(&b.price));
    let total = |f: fn(&Level) -> f64| -> PyResult<f64> {
        let values: Vec<f64> = levels.iter().map(f).collect();
        Ok(super::pynum::py_fsum_builtin(&values, 0.0))
    };
    let total_buy = total(|l| l.buy)?;
    let total_sell = total(|l| l.sell)?;
    let total_vol = total(|l| l.total)?;
    // Zero volume keeps the Python shape; an overflowed total stays in Python
    // so no native arithmetic ever produces a NaN.
    if total_vol == 0.0 {
        return Ok(None);
    }
    // max() keeps the first maximum in price order.
    let mut vpoc = 0;
    for (i, l) in levels.iter().enumerate() {
        if l.total > levels[vpoc].total {
            vpoc = i;
        }
    }
    let target = total_vol * 0.70;
    let mut va_vol = levels[vpoc].total;
    let last = levels.len() - 1;
    let (mut lo, mut hi) = (vpoc, vpoc);
    while va_vol < target && (lo > 0 || hi < last) {
        let down = if lo > 0 { levels[lo - 1].total } else { 0.0 };
        let up = if hi < last { levels[hi + 1].total } else { 0.0 };
        if down >= up && lo > 0 {
            lo -= 1;
            va_vol += down;
        } else if hi < last {
            hi += 1;
            va_vol += up;
        } else {
            lo -= 1;
            va_vol += down;
        }
    }
    Ok(Some(Core { levels, total_buy, total_sell, total_vol, vpoc, lo, hi }))
}

fn nodes<'py>(py: Python<'py>, c: &Core) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyList>, Bound<'py, PyList>)> {
    let singles = PyList::empty(py);
    for w in c.levels.windows(2) {
        if w[1].price - w[0].price > TICK_SIZE * 1.5 {
            let gap = PyDict::new(py);
            gap.set_item(pyo3::intern!(py, "from"), w[0].key.bind(py))?;
            gap.set_item(pyo3::intern!(py, "to"), w[1].key.bind(py))?;
            singles.append(gap)?;
        }
    }
    let avg = c.total_vol / c.levels.len() as f64;
    let high: Vec<_> = c.levels.iter().filter(|l| l.total > avg * 2.0).take(10).map(|l| l.key.bind(py)).collect();
    let low: Vec<_> = c.levels.iter().filter(|l| 0.0 < l.total && l.total < avg * 0.5).take(10).map(|l| l.key.bind(py)).collect();
    let (high, low) = (PyList::new(py, high)?, PyList::new(py, low)?);
    Ok((singles, high, low))
}

#[pyfunction]
pub(crate) fn build_profile<'py>(py: Python<'py>, fp: &Bound<'py, PyDict>) -> PyResult<Option<Bound<'py, PyDict>>> {
    let Some(c) = core(py, fp)? else {
        let mut rows = Vec::new();
        for (price, data) in fp.iter() {
            let data = data.cast::<PyDict>()?;
            rows.push((price.extract::<f64>()?, get(data, "buy_vol")?.extract::<f64>()?, get(data, "sell_vol")?.extract::<f64>()?, get(data, "trade_count")?.unbind()));
        }
        rows.sort_by(|a, b| a.0.total_cmp(&b.0));
        let profile = PyList::empty(py);
        for (price, buy, sell, count) in &rows {
            let row = PyDict::new(py);
            row.set_item("price", *price)?; row.set_item("buy_vol", *buy)?; row.set_item("sell_vol", *sell)?; row.set_item("total_vol", buy + sell)?; row.set_item("trade_count", count.bind(py))?;
            profile.append(row)?;
        }
        let out = PyDict::new(py);
        for key in ["timestamp", "vpoc", "vah", "val", "poc_delta"] { out.set_item(key, 0.0)?; }
        out.set_item("profile", profile)?;
        for key in ["single_prints", "high_vol_nodes", "low_vol_nodes"] { out.set_item(key, PyList::empty(py))?; }
        out.set_item("total_buy", super::pynum::py_fsum_builtin(&rows.iter().map(|r| r.1).collect::<Vec<_>>(), 0.0))?;
        out.set_item("total_sell", super::pynum::py_fsum_builtin(&rows.iter().map(|r| r.2).collect::<Vec<_>>(), 0.0))?;
        out.set_item("total_vol", super::pynum::py_fsum_builtin(&rows.iter().map(|r| r.1 + r.2).collect::<Vec<_>>(), 0.0))?;
        return Ok(Some(out));
    };
    let (singles, high, low) = nodes(py, &c)?;
    let vpoc = &c.levels[c.vpoc];
    let profile = PyList::empty(py);
    for l in &c.levels {
        let p = PyDict::new(py);
        let delta = l.buy - l.sell;
        p.set_item(pyo3::intern!(py, "price"), l.key.bind(py))?;
        p.set_item(pyo3::intern!(py, "buy_vol"), l.buy)?;
        p.set_item(pyo3::intern!(py, "sell_vol"), l.sell)?;
        p.set_item(pyo3::intern!(py, "total_vol"), l.total)?;
        p.set_item(pyo3::intern!(py, "trade_count"), l.count.bind(py))?;
        p.set_item(pyo3::intern!(py, "delta"), delta)?;
        p.set_item(pyo3::intern!(py, "buy_pct"), if l.total > 0.0 { l.buy / l.total * 100.0 } else { 0.0 })?;
        p.set_item(pyo3::intern!(py, "sell_pct"), if l.total > 0.0 { l.sell / l.total * 100.0 } else { 0.0 })?;
        p.set_item(pyo3::intern!(py, "share_pct"), if c.total_vol > 0.0 { l.total / c.total_vol * 100.0 } else { 0.0 })?;
        let side = if delta > 0.0 { "BUY" } else if delta < 0.0 { "SELL" } else { "NEUTRAL" };
        p.set_item(pyo3::intern!(py, "dominant_side"), side)?;
        p.set_item(pyo3::intern!(py, "is_vpoc"), l.price == vpoc.price)?;
        profile.append(p)?;
    }
    let out = PyDict::new(py);
    out.set_item(pyo3::intern!(py, "timestamp"), 0.0)?;
    out.set_item(pyo3::intern!(py, "vpoc"), vpoc.key.bind(py))?;
    out.set_item(pyo3::intern!(py, "vah"), c.levels[c.hi].key.bind(py))?;
    out.set_item(pyo3::intern!(py, "val"), c.levels[c.lo].key.bind(py))?;
    out.set_item(pyo3::intern!(py, "profile"), profile)?;
    out.set_item(pyo3::intern!(py, "single_prints"), singles)?;
    out.set_item(pyo3::intern!(py, "poc_delta"), vpoc.buy - vpoc.sell)?;
    out.set_item(pyo3::intern!(py, "high_vol_nodes"), high)?;
    out.set_item(pyo3::intern!(py, "low_vol_nodes"), low)?;
    out.set_item(pyo3::intern!(py, "total_buy"), c.total_buy)?;
    out.set_item(pyo3::intern!(py, "total_sell"), c.total_sell)?;
    out.set_item(pyo3::intern!(py, "total_vol"), c.total_vol)?;
    Ok(Some(out))
}

/// (vpoc, poc_delta, vah, val, single_prints, high_vol_nodes, low_vol_nodes)
#[pyfunction]
fn build_scalars<'py>(py: Python<'py>, fp: &Bound<'py, PyDict>) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let Some(c) = core(py, fp)? else { return Ok(None) };
    let (singles, high, low) = nodes(py, &c)?;
    let vpoc = &c.levels[c.vpoc];
    let items: Vec<Bound<'py, PyAny>> = vec![
        vpoc.key.bind(py).clone(),
        (vpoc.buy - vpoc.sell).into_pyobject(py)?.into_any(),
        c.levels[c.hi].key.bind(py).clone(),
        c.levels[c.lo].key.bind(py).clone(),
        singles.into_any(),
        high.into_any(),
        low.into_any(),
    ];
    Ok(Some(PyTuple::new(py, items)?))
}

