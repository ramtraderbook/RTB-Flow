//! PriceLevelTracker state machine. Seed and calendar helpers reuse the Python oracle.
use pyo3::prelude::*;
use pyo3::types::PyDict;

const PERIODS: [&str; 6] = ["daily", "weekly", "monthly", "quarterly", "semiannual", "annual"];
const DAY: i64 = 86_400_000;
const OFFSET: usize = 31;
const BREAKOUT: usize = OFFSET + 33;
type Writes = Vec<(usize, Py<PyAny>)>;
type BreakState = (u8, f64, bool, bool);
pub(crate) type LevelState = (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>, Vec<i64>, Vec<bool>, Vec<(f64,f64)>, Vec<(BreakState,BreakState)>, i64, i64, f64);

#[derive(Clone, Copy, Default)]
struct Breakout { state: u8, reference: f64, confirmed: bool, false_confirmed: bool }
impl Breakout {
    fn state(self) -> BreakState { (self.state,self.reference,self.confirmed,self.false_confirmed) }
    fn from_state(x: BreakState) -> Self { Self { state:x.0, reference:x.1, confirmed:x.2, false_confirmed:x.3 } }
}
#[derive(Clone)]
pub struct PriceLevels {
    high: [f64;6], low: [f64;6], prev_high: [f64;6], prev_low: [f64;6],
    start: [i64;6], complete: [bool;6], taps: [[f64;2];6],
    breakout: [[Breakout;2];6], day: i64, last_publish: i64, price: f64,
}
impl Default for PriceLevels {
    fn default() -> Self { Self { high:[0.0;6], low:[f64::INFINITY;6], prev_high:[0.0;6], prev_low:[0.0;6], start:[i64::MIN;6], complete:[false;6], taps:[[0.0;2];6], breakout:[[Breakout::default();2];6], day:i64::MIN, last_publish:-250, price:0.0 } }
}
pub fn keys() -> Vec<String> {
    let mut keys = Vec::new();
    for (i,p) in PERIODS.iter().enumerate() {
        for k in ["high", "low", "range", "prev_high", "prev_low"] { keys.push(format!("price_{k}_{p}")); }
        if i < 3 { keys.push(format!("price_position_{p}_pct")); }
    }
    for p in PERIODS {
        for k in ["high_tap", "low_tap", "high_breakout", "low_breakout", "high_breakout_false", "low_breakout_false"] {
            let (side, suffix) = k.split_once('_').unwrap(); keys.push(format!("price_{side}_{p}_{suffix}"));
        }
    }
    keys
}
fn bounds(py: Python<'_>, ts: i64) -> PyResult<([i64;6],[i64;6])> {
    let datetime = py.import("datetime")?;
    let tz = datetime.getattr("timezone")?.getattr("utc")?;
    let now = datetime.getattr("datetime")?.call_method1("fromtimestamp", (ts as f64 / 1000.0, tz))?;
    let calc = py.import("backend_nautilus.indicators.general.price_levels")?.getattr("_current_period_start")?;
    let delta = datetime.getattr("timedelta")?.call1((0,0,1000))?;
    let mut current = [0;6]; let mut previous = [0;6];
    for (i,p) in PERIODS.iter().enumerate() {
        let cur = calc.call1((*p, &now))?;
        let prev = calc.call1((*p, cur.call_method1("__sub__", (&delta,))?))?;
        // Python UTC datetimes span years 1..9999, whose millisecond timestamps fit i64.
        current[i] = (cur.call_method0("timestamp")?.extract::<f64>()? * 1000.0) as i64;
        previous[i] = (prev.call_method0("timestamp")?.extract::<f64>()? * 1000.0) as i64;
    }
    Ok((current,previous))
}
fn push_float(py: Python<'_>, out: &mut Writes, id: usize, value: Option<f64>) -> PyResult<()> {
    out.push((id, match value { Some(v) => v.into_pyobject(py)?.into_any().unbind(), None => py.None() })); Ok(())
}
fn push_bool(py: Python<'_>, out: &mut Writes, id: usize, value: bool) -> PyResult<()> {
    out.push((id, value.into_pyobject(py)?.to_owned().into_any().unbind())); Ok(())
}
fn exact_round(_py: Python<'_>, value: f64, digits: u8) -> PyResult<f64> {
    super::pynum::py_round(value, digits.into())
}
impl PriceLevels {
    pub fn seed(&mut self, py: Python<'_>, klines: &Bound<'_, PyAny>) -> PyResult<()> {
        if klines.len()? == 0 { return Ok(()); }
        let tracker = py.import("backend_nautilus.indicators.general.price_levels")?.getattr("PriceLevelTracker")?.call0()?;
        tracker.call_method1("seed_from_daily_klines", (klines,))?;
        for (i, p) in PERIODS.iter().enumerate() {
            self.high[i] = tracker.getattr("_high")?.get_item(*p)?.extract()?;
            self.low[i] = tracker.getattr("_low")?.get_item(*p)?.extract()?;
            self.prev_high[i] = tracker.getattr("_prev_high")?.get_item(*p)?.extract()?;
            self.prev_low[i] = tracker.getattr("_prev_low")?.get_item(*p)?.extract()?;
            self.complete[i] = tracker.getattr("_current_complete")?.get_item(*p)?.extract()?;
            self.breakout[i] = [Breakout::default(); 2];
            let starts = tracker.getattr("_period_start")?;
            // Seed period starts are UTC datetimes (years 1..9999), so milliseconds fit i64.
            if let Ok(start) = starts.get_item(*p) { self.start[i] = (start.call_method0("timestamp")?.extract::<f64>()? * 1000.0) as i64; }
        }
        Ok(())
    }
    pub fn tick(&mut self, py: Python<'_>, ts_ns: i128, price: f64) -> PyResult<Writes> {
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        let ts = (ts_ns.div_euclid(1_000_000) as i64);
        self.price = price;
        if ts == 0 {
            let error = py.import("backend_nautilus.indicators.errors")?.getattr("MissingSimTimeError")?;
            return Err(PyErr::from_value(error.call1(("PriceLevelTracker.update() requiere ts_ms (sim-time) > 0. El Actor siempre lo inyecta desde tick.ts_event — recibir 0/None indica un wiring bug, no una condición de runtime válida.",))?));
        }
        let day = ts.div_euclid(DAY);
        if day != self.day {
            self.day = day;
            let (cur,prev) = bounds(py, ts)?;
            for i in 0..6 {
                if self.start[i] != cur[i] {
                    let observed = self.high[i] > 0.0 && self.low[i] != f64::INFINITY;
                    if self.start[i] == prev[i] && self.complete[i] && observed { self.prev_high[i] = self.high[i]; self.prev_low[i] = self.low[i]; }
                    else { self.prev_high[i] = 0.0; self.prev_low[i] = 0.0; }
                    self.complete[i] = self.start[i] == prev[i];
                    self.high[i] = price; self.low[i] = price; self.start[i] = cur[i];
                    self.breakout[i] = [Breakout::default();2];
                }
            }
        }
        for i in 0..6 {
            if price > self.high[i] { self.high[i] = price; }
            if price < self.low[i] { self.low[i] = price; }
            for s in 0..2 {
                let prev = if s == 0 { self.prev_high[i] } else { self.prev_low[i] };
                if prev > 0.0 && (s == 0 || prev != f64::INFINITY) {
                    let now = ts as f64 / 1000.0;
                    if !((price - prev).abs() > prev * 0.0005) && now - self.taps[i][s] >= 300.0 { self.taps[i][s] = now; }
                    if self.breakout[i][s].state == 0 && ((s == 0 && price > prev) || (s == 1 && price < prev)) {
                        self.breakout[i][s].state = 1; self.breakout[i][s].reference = prev;
                    }
                }
            }
        }
        let mut writes = Vec::new();
        for i in 0..6 {
            let id = OFFSET + i*5 + i.min(3);
            let h = self.high[i]; let l = self.low[i];
            let range = if h > 0.0 && l != f64::INFINITY { h-l } else { 0.0 };
            push_float(py,&mut writes,id,if h > 0.0 && h != f64::NEG_INFINITY {Some(h)} else {None})?;
            push_float(py,&mut writes,id+1,if l != f64::INFINITY {Some(l)} else {None})?;
            push_float(py,&mut writes,id+2,if h > 0.0 && l != f64::INFINITY {Some(exact_round(py,range,2)?)} else {None})?;
            push_float(py,&mut writes,id+3,if self.prev_high[i] > 0.0 && self.prev_high[i] != f64::NEG_INFINITY {Some(self.prev_high[i])} else {None})?;
            push_float(py,&mut writes,id+4,if self.prev_low[i] > 0.0 && self.prev_low[i] != f64::INFINITY {Some(self.prev_low[i])} else {None})?;
            if i < 3 { push_float(py,&mut writes,id+5,if range > 0.0 && l != f64::INFINITY {Some(exact_round(py,(price-l)/range*100.0,1)?)} else {None})?; }
        }
        if ts - self.last_publish >= 250 { self.last_publish = ts; writes.extend(self.breakout_writes(py, ts)?); }
        Ok(writes)
    }
    fn breakout_writes(&mut self, py: Python<'_>, ts:i64) -> PyResult<Writes> {
        let mut writes=Vec::new(); let now=ts as f64/1000.0;
        for i in 0..6 {
            let id=BREAKOUT+i*6;
            for s in 0..2 {
                let prev=if s==0 {self.prev_high[i]} else {self.prev_low[i]};
                push_bool(py,&mut writes,id+s,prev>0.0 && self.taps[i][s]>0.0 && now-self.taps[i][s]<300.0)?;
            }
            for (j,(s,false_flag)) in [(0,false),(1,false),(0,true),(1,true)].iter().enumerate() {
                let b=&self.breakout[i][*s]; push_bool(py,&mut writes,id+2+j,if *false_flag {b.false_confirmed} else {b.confirmed})?;
            }
            for b in &mut self.breakout[i] { b.confirmed=false; b.false_confirmed=false; }
        }
        Ok(writes)
    }
    pub fn bar<'py>(&mut self, py:Python<'py>, tf:&str, ts_ns:i128, close:f64, _high:f64, _low:f64) -> PyResult<(Writes,Bound<'py,PyDict>)> {
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        let ts=(ts_ns.div_euclid(1_000_000) as i64); let mut writes=Vec::new();
        for i in 0..6 {
            let expected=if i<2 {"5m"} else if i==2 {"15m"} else {"1h"};
            if tf!=expected {continue;}
            for s in 0..2 {
                let b=&mut self.breakout[i][s]; let id=BREAKOUT+i*6;
                if b.state==1 {
                    if (s==0 && close>b.reference)||(s==1 && close<b.reference) {
                        push_bool(py,&mut writes,id+2+s,true)?; b.confirmed=true; b.false_confirmed=false; b.state=0;
                    } else if (s==0 && close<b.reference)||(s==1 && close>b.reference) { b.state=2; }
                } else if b.state==2 {
                    if (s==0 && close<b.reference)||(s==1 && close>b.reference) {
                        push_bool(py,&mut writes,id+4+s,true)?; b.false_confirmed=true; b.confirmed=false;
                    }
                    b.state=0;
                }
            }
        }
        writes.extend(self.breakout_writes(py,ts)?); self.last_publish=ts;
        let snapshot=PyDict::new(py); let key_names=keys();
        for (id,val) in &writes { snapshot.set_item(&key_names[*id-OFFSET],val.bind(py))?; }
        Ok((writes,snapshot))
    }
    pub fn state(&self) -> LevelState {
        (self.high.to_vec(),self.low.to_vec(),self.prev_high.to_vec(),self.prev_low.to_vec(),self.start.to_vec(),self.complete.to_vec(),self.taps.iter().map(|t|(t[0],t[1])).collect(),self.breakout.iter().map(|b|(b[0].state(),b[1].state())).collect(),self.day,self.last_publish,self.price)
    }
    pub fn restore(&mut self, s:LevelState) -> PyResult<()> {
        if [s.0.len(),s.1.len(),s.2.len(),s.3.len(),s.4.len(),s.5.len(),s.6.len(),s.7.len()].iter().any(|n|*n!=6) { return Err(pyo3::exceptions::PyValueError::new_err("invalid price level state")); }
        for i in 0..6 { self.high[i]=s.0[i];self.low[i]=s.1[i];self.prev_high[i]=s.2[i];self.prev_low[i]=s.3[i];self.start[i]=s.4[i];self.complete[i]=s.5[i];self.taps[i]=[s.6[i].0,s.6[i].1];self.breakout[i]=[Breakout::from_state(s.7[i].0),Breakout::from_state(s.7[i].1)]; }
        self.day=s.8;self.last_publish=s.9;self.price=s.10; Ok(())
    }
}
