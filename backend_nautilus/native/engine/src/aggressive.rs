//! Native aggressive-order tracking. Event time is supplied by the actor.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::VecDeque;

const OFFSET: usize = 100;
const KEYS: [&str; 17] = ["aggressive_whale_buy_count", "aggressive_whale_sell_count", "aggressive_whale_buy_volume", "aggressive_whale_sell_volume", "aggressive_large_buy_count", "aggressive_large_sell_count", "aggressive_whale_ratio", "aggressive_whale_dominance", "aggressive_burst_detected", "aggressive_burst_direction", "aggressive_recent_list", "aggressive_rolling_5m", "aggressive_rolling_15m", "aggressive_rolling_1h", "aggressive_percentile_5m", "aggressive_percentile_15m", "aggressive_percentile_1h"];
const WINDOWS: [i64;3] = [300,900,3600];
const CAPS: [usize;3] = [96,64,24];

type Order = (i64, f64, f64, usize);
type Raw = (usize,usize,usize,usize,f64,f64,f64,f64);
type Cache = Option<(i64, Raw)>;
pub type AggState = (Vec<Vec<Order>>,Vec<Order>,Vec<(f64,usize)>,Vec<Vec<(i64,f64)>>,Vec<f64>,Vec<Vec<Raw>>,Vec<f64>,Vec<Cache>,i64,Vec<f64>,bool);

pub fn keys() -> Vec<String> { KEYS.iter().map(|k| k.to_string()).collect() }

pub struct Aggressive {
    buckets: [VecDeque<Order>;4], recent: VecDeque<Order>, recent_objects: VecDeque<Py<PyDict>>, burst: VecDeque<(f64,usize)>,
    windows: [VecDeque<(i64,f64)>;12], sums: [f64;12],
    history: [VecDeque<Raw>;3], sorted: [[Vec<f64>;8];3], last_snap: [f64;3], cache: [Cache;3], last_publish: i64, whale_sum: [f64;2], burst_warned: bool,
}
impl Default for Aggressive {
    fn default() -> Self { Self { buckets: std::array::from_fn(|_|VecDeque::new()), recent:VecDeque::new(), recent_objects:VecDeque::new(), burst:VecDeque::new(), windows:std::array::from_fn(|_|VecDeque::new()), sums:[0.0;12], history:std::array::from_fn(|_|VecDeque::new()), sorted:std::array::from_fn(|_|std::array::from_fn(|_|Vec::new())), last_snap:[0.0;3], cache:[None;3], last_publish:-250, whale_sum:[0.0;2], burst_warned:false } }
}
impl Aggressive {
    fn add(&mut self, py:Python<'_>, ts:i64, price:f64, qty:f64, maker:bool) -> PyResult<()> {
        if qty < 0.01 {return Ok(());}
        let bucket = if qty >= 0.1 {if maker {1} else {0}} else if maker {3} else {2};
        let order=(ts,price,qty,bucket);
        self.buckets[bucket].push_back(order);
        if bucket < 2 { self.whale_sum[bucket] += qty; }
        if self.buckets[bucket].len()>5000 { let old = self.buckets[bucket].pop_front().unwrap(); if bucket < 2 { self.whale_sum[bucket] -= old.2; } }
        // Preserve the Python tracker's shared order dict identity while avoiding
        // rebuilding all 100 dicts at every publication. After restore, lazily
        // rebuild the derived object cache before the next publication.
        let cached = self.recent_objects.len() == self.recent.len();
        if cached { self.recent_objects.push_back(Self::order_dict(py, order)?.unbind()); }
        self.recent.push_back(order);
        if self.recent.len()>100 { self.recent.pop_front(); if cached { self.recent_objects.pop_front(); } }
        for w in 0..3 {let i=bucket*3+w; self.windows[i].push_back((ts,qty)); self.sums[i]+=qty;}
        self.cache=[None;3];
        let now=ts as f64/1000.0;
        while self.burst.front().is_some_and(|x|x.0<now-60.0) {self.burst.pop_front();}
        if self.burst.len()==120000 {self.burst.pop_front();}
        self.burst.push_back((now,bucket));
        if self.burst.len()==120000 && !self.burst_warned {
            self.burst_warned=true;
            py.import("backend_nautilus.indicators.orderflow.aggressive")?.getattr("logger")?.call_method1("warning", ("AggressiveOrderTracker: _burst_window reached maxlen=%d — the heuristic cap (BURST_WINDOW_MAXLEN) was hit; events older than the newest %d may have been evicted before the 60s cutoff could prune them.",120000,120000))?;
        }
        Ok(())
    }
    fn raw(&mut self, w:usize, now:f64) -> Raw {
        let floor=now as i64;
        if let Some((saved,raw))=self.cache[w] {if floor==saved {return raw;}}
        let cutoff=(now-WINDOWS[w] as f64)*1000.0;
        let mut count=[0;4]; let mut sum=[0.0;4];
        for b in 0..4 {let i=b*3+w; while self.windows[i].front().is_some_and(|x|(x.0 as f64)<cutoff) {let x=self.windows[i].pop_front().unwrap(); self.sums[i]-=x.1;} count[b]=self.windows[i].len();sum[b]=self.sums[i];}
        let raw=(count[0],count[1],count[2],count[3],super::rounded(sum[0]),super::rounded(sum[1]),super::rounded(sum[0]+sum[2]),super::rounded(sum[1]+sum[3]));
        self.cache[w]=Some((floor,raw));raw
    }
    fn raw_dict<'py>(&self,py:Python<'py>,raw:Raw)->PyResult<Bound<'py,PyDict>> {
        let d=PyDict::new(py);d.set_item("buy_count",raw.0+raw.2)?;d.set_item("sell_count",raw.1+raw.3)?;d.set_item("buy_vol",raw.6)?;d.set_item("sell_vol",raw.7)?;Ok(d)
    }
    fn rebuild_sorted(&mut self, w:usize) {
        for values in &mut self.sorted[w] { values.clear(); }
        for r in &self.history[w] {
            let values=[r.0 as f64,r.1 as f64,r.2 as f64,r.3 as f64,(r.0+r.1) as f64,(r.2+r.3) as f64,r.4,r.5];
            for (dst,value) in self.sorted[w].iter_mut().zip(values) { dst.push(value); }
        }
        for values in &mut self.sorted[w] { values.sort_by(f64::total_cmp); }
    }
    fn order_dict<'py>(py:Python<'py>,o:Order)->PyResult<Bound<'py,PyDict>> {
        let x=PyDict::new(py);x.set_item("timestamp",o.0)?;x.set_item("price",o.1)?;x.set_item("quantity",o.2)?;x.set_item("side",if o.3%2==0 {"BUY"} else {"SELL"})?;x.set_item("category",if o.3<2 {"WHALE"} else {"LARGE"})?;x.set_item("value_usd",o.2*o.1)?;Ok(x)
    }
    fn pct<'py>(&self,py:Python<'py>,w:usize,raw:Raw)->PyResult<Bound<'py,PyDict>> {
        let d=PyDict::new(py);let n=self.history[w].len();
        let keys=["whale_buy_pct","whale_sell_pct","large_buy_pct","large_sell_pct","total_whale_pct","total_large_pct","vol_buy_pct","vol_sell_pct"];
        if n<5 {for k in keys {d.set_item(k,py.None())?;} d.set_item("regime",py.None())?;d.set_item("dominant","NEUTRAL")?;d.set_item("bars_history",n)?;return Ok(d);}
        let cur=[raw.0 as f64,raw.1 as f64,raw.2 as f64,raw.3 as f64,(raw.0+raw.1) as f64,(raw.2+raw.3) as f64,raw.4,raw.5];
        let mut ranks=[0.0;8];
        for j in 0..8 {ranks[j]=self.sorted[w][j].partition_point(|x|*x<cur[j]) as f64 / n as f64 * 100.0;let rounded=super::pynum::py_round(ranks[j],1)?;d.set_item(keys[j],rounded)?;}
        let regime=if ranks[4]>=95.0 {"EXTREME"} else if ranks[4]>=80.0 {"HIGH"} else if ranks[4]>=60.0 {"ABOVE_AVG"} else if ranks[4]>=40.0 {"NORMAL"} else {"LOW"};
        let dominant=if raw.4>raw.5*1.3 {"BUY"} else if raw.5>raw.4*1.3 {"SELL"} else {"NEUTRAL"};
        d.set_item("regime",regime)?;d.set_item("dominant",dominant)?;d.set_item("bars_history",n)?;d.set_item("whale_buy_now",raw.0)?;d.set_item("whale_sell_now",raw.1)?;d.set_item("whale_vol_buy",raw.4)?;d.set_item("whale_vol_sell",raw.5)?;Ok(d)
    }
    fn indicators<'py>(&mut self,py:Python<'py>,now:f64)->PyResult<Bound<'py,PyDict>> {
        let d=PyDict::new(py);
        let buy=self.whale_sum[0];let sell=self.whale_sum[1];
        d.set_item(KEYS[0],self.buckets[0].len())?;d.set_item(KEYS[1],self.buckets[1].len())?;d.set_item(KEYS[2],buy)?;d.set_item(KEYS[3],sell)?;d.set_item(KEYS[4],self.buckets[2].len())?;d.set_item(KEYS[5],self.buckets[3].len())?;
        if buy==0.0 && sell==0.0 {d.set_item(KEYS[6],py.None())?;} else if sell>0.0 {d.set_item(KEYS[6],buy/sell)?;} else {d.set_item(KEYS[6],1000.0)?;}
        d.set_item(KEYS[7],if buy>sell*1.2 {"BUY"} else if sell>buy*1.2 {"SELL"} else {"NEUTRAL"})?;
        while self.burst.front().is_some_and(|x|x.0<now-60.0) {self.burst.pop_front();}
        let bc=self.burst.iter().filter(|x|x.1==0).count();let sc=self.burst.iter().filter(|x|x.1==1).count();
        d.set_item(KEYS[8],bc>=5||sc>=5)?;if bc>=5 {d.set_item(KEYS[9],"BUY")?;} else if sc>=5 {d.set_item(KEYS[9],"SELL")?;} else {d.set_item(KEYS[9],py.None())?;}
        if self.recent_objects.len()!=self.recent.len() {
            self.recent_objects.clear();
            for o in &self.recent { self.recent_objects.push_back(Self::order_dict(py,*o)?.unbind()); }
        }
        let recent=PyList::empty(py);for o in &self.recent_objects {recent.append(o.bind(py))?;}d.set_item(KEYS[10],recent)?;
        let raws=[self.raw(0,now),self.raw(1,now),self.raw(2,now)];
        for w in 0..3 {d.set_item(KEYS[11+w],self.raw_dict(py,raws[w])?)?;}
        for w in 0..3 {d.set_item(KEYS[14+w],self.pct(py,w,raws[w])?)?;}
        Ok(d)
    }
    fn writes(py:Python<'_>,d:&Bound<'_,PyDict>)->PyResult<Vec<(usize,Py<PyAny>)>> {let mut out=Vec::new();for (i,k) in KEYS.iter().enumerate(){out.push((OFFSET+i,d.get_item(k)?.unwrap().unbind()));}let _=py;Ok(out)}
    pub fn tick(&mut self,py:Python<'_>,ts_ns:i128,price:f64,qty:f64,maker:bool)->PyResult<Vec<(usize,Py<PyAny>)>> {
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        let ts=(ts_ns.div_euclid(1_000_000) as i64);self.add(py,ts,price,qty,maker)?;
        if ts-self.last_publish<250 {return Ok(Vec::new());}self.last_publish=ts;
        let d=self.indicators(py,ts_ns as f64/1e9)?;Self::writes(py,&d)
    }
    pub fn bar<'py>(&mut self,py:Python<'py>,tf:&str,ts_ns:i128)->PyResult<(Vec<(usize,Py<PyAny>)>,Bound<'py,PyDict>)> {
        let now=ts_ns as f64/1e9;let d=self.indicators(py,now)?;
        if let Some(w)=["5m","15m","1h"].iter().position(|x|*x==tf) {if now-self.last_snap[w]>=10.0 {let raw=self.raw(w,now);if self.history[w].len()==CAPS[w]{self.history[w].pop_front();}self.history[w].push_back(raw);self.last_snap[w]=now;self.rebuild_sorted(w);}}
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        self.last_publish=(ts_ns.div_euclid(1_000_000) as i64);Ok((Self::writes(py,&d)?,d))
    }
    pub fn state(&self)->AggState {(self.buckets.iter().map(|v|v.iter().copied().collect()).collect(),self.recent.iter().copied().collect(),self.burst.iter().copied().collect(),self.windows.iter().map(|v|v.iter().copied().collect()).collect(),self.sums.to_vec(),self.history.iter().map(|v|v.iter().copied().collect()).collect(),self.last_snap.to_vec(),self.cache.to_vec(),self.last_publish,self.whale_sum.to_vec(),self.burst_warned)}
    pub fn restore(&mut self,s:AggState)->PyResult<()> {if [s.0.len(),s.3.len(),s.4.len(),s.5.len(),s.6.len(),s.7.len(),s.9.len()]!=[4,12,12,3,3,3,2] {return Err(pyo3::exceptions::PyValueError::new_err("invalid aggressive state"));}for i in 0..4 {self.buckets[i]=s.0[i].iter().copied().collect();}self.recent=s.1.into();self.recent_objects.clear();self.burst=s.2.into();for i in 0..12 {self.windows[i]=s.3[i].iter().copied().collect();self.sums[i]=s.4[i];}for i in 0..3 {self.history[i]=s.5[i].iter().copied().collect();self.rebuild_sorted(i);self.last_snap[i]=s.6[i];self.cache[i]=s.7[i];}self.last_publish=s.8;self.whale_sum=[s.9[0],s.9[1]];self.burst_warned=s.10;Ok(())}
}
