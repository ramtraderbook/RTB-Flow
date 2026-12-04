//! Trade VP accumulation. Numeric algorithms follow native/src/state.rs and tracker.rs.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyFloat, PyTuple};
use std::collections::BTreeMap;

// Keep arrival order for CPython's compensated sum and sorted order for ties.
type Level = (f64, f64, f64, f64);
type Naked = (f64, String, String, f64);
type VpState = (Vec<Vec<Level>>, [i64; 3], Vec<Vec<Naked>>, Vec<Vec<Level>>, BTreeMap<String, f64>, i64);
pub struct VolumeProfile { profiles: [Vec<Level>; 3], starts: [i64; 3], naked: [Vec<Naked>; 4], klines: [Vec<Level>; 3], taps: BTreeMap<String, f64>, last_publish: i64 }
impl Default for VolumeProfile { fn default() -> Self { Self { profiles: Default::default(), starts: [0; 3], naked: Default::default(), klines: Default::default(), taps: BTreeMap::new(), last_publish: -250 } } }

// Adapted from the existing VP crate's cpython_float_sum.
fn total(levels: &[Level]) -> f64 {
    let mut it = levels.iter();
    let mut f = match it.next() { Some(v) => 0.0 + v.1, None => return 0.0 };
    let mut c = 0.0;
    for v in it { let x = v.1; let t = f + x; if f.abs() >= x.abs() { c += (f-t)+x; } else { c += (x-t)+f; } f=t; }
    if c != 0.0 && c.is_finite() { f += c; } f
}
fn round(_py: Python<'_>, x: f64, n: i32) -> PyResult<f64> { super::pynum::py_round(x, n) }
fn entry<'py>(py: Python<'py>, v: &Naked) -> PyResult<Bound<'py, PyDict>> {
    let d=PyDict::new(py); d.set_item("price",v.0)?; d.set_item("timeframe",&v.1)?; d.set_item("date_formed",&v.2)?; d.set_item("volume",v.3)?; Ok(d)
}
fn age_days(py: Python<'_>, ms: i64, date: &str, nearest: bool) -> PyResult<i64> {
    if ms <= 0 {
        let error = py.import("backend_nautilus.indicators.errors")?.getattr("MissingSimTimeError")?;
        let message = if nearest {
            "VolumeProfileCalculator.get_nearest() requiere now_ts_s (sim-time) > 0. El Actor siempre lo inyecta desde current_ts_ms/1000 — recibir None/0 indica un wiring bug."
        } else {
            "VolumeProfileCalculator._calc_age_days() requiere _current_ts_ms > 0 (sim-time del último trade procesado). El Actor siempre lo inyecta vía update_trade() antes de llamar este método — recibir <=0 indica un wiring bug."
        };
        return Err(PyErr::from_value(error.call1((message,))?));
    }
    let calculate = || -> PyResult<i64> {
        let datetime = py.import("datetime")?;
        let dt = datetime.getattr("datetime")?;
        // _parse_date_formed is exactly datetime.fromisoformat on this
        // normalized builtin string. Call the C implementation directly so
        // no Python bytecode runs while the engine is borrowed.
        let formed = dt.call_method1("fromisoformat", (date.replace('Z', "+00:00"),))?;
        let now = dt.call_method1("fromtimestamp", (ms as f64 / 1000.0, datetime.getattr("timezone")?.getattr("utc")?))?;
        now.call_method1("__sub__", (formed,))?.getattr("days")?.extract()
    };
    match calculate() {
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(py) || e.is_instance_of::<pyo3::exceptions::PyTypeError>(py) => Ok(0),
        result => result,
    }
}
fn compute<'py>(py: Python<'py>, profile: &[Level], include_profile: bool) -> PyResult<Option<Bound<'py, PyDict>>> {
    if profile.is_empty() { return Ok(None); }
    let sum=total(profile); if sum == 0.0 { return Ok(None); }
    let mut sorted: Vec<_> = profile.iter().collect(); sorted.sort_by(|a,b| a.0.total_cmp(&b.0));
    let mut idx=0; for i in 1..sorted.len() { if sorted[i].1 > sorted[idx].1 { idx=i; } }
    let mut up=idx+1; let mut down=idx as isize-1; let mut accumulated=sorted[idx].1;
    while accumulated < sum*0.7 {
        let uv=if up<sorted.len() { sorted[up].1 } else { 0.0 };
        let dv=if down>=0 { sorted[down as usize].1 } else { 0.0 };
        if uv==0.0 && dv==0.0 { break; }
        if uv>=dv { if up<sorted.len() { accumulated+=uv; up+=1; } }
        else if down>=0 { accumulated+=dv; down-=1; }
    }
    let out=PyDict::new(py); out.set_item("vpoc",sorted[idx].0)?; out.set_item("vah",sorted[up-1].0)?; out.set_item("val",sorted[(down+1) as usize].0)?; out.set_item("total_volume",round(py,sum,4)?)?;
    if include_profile { let rows=PyList::empty(py); for v in sorted { let row=PyDict::new(py); row.set_item("price",v.0)?; row.set_item("volume",round(py,v.1,4)?)?; row.set_item("buy_vol",round(py,v.2,4)?)?; row.set_item("sell_vol",round(py,v.3,4)?)?; rows.append(row)?; } out.set_item("profile",rows)?; } Ok(Some(out))
}
impl VolumeProfile {
    pub fn seed_trade_state(&mut self, calcs: &Bound<'_, PyDict>, starts: &Bound<'_, PyDict>, naked: &Bound<'_, PyDict>) -> PyResult<()> {
        for (i, tf) in ["4h", "1D", "1W"].iter().enumerate() {
            let calc=calcs.get_item(*tf)?.ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(*tf))?;
            let profile=calc.getattr("_profile")?.cast_into::<PyDict>()?;
            let mut rows=Vec::new();
            for (p, data) in profile.iter() {
                let data=data.cast::<PyDict>()?;
                let get=|key| -> PyResult<f64> { data.get_item(key)?.ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(key))?.extract() };
                rows.push((p.extract()?,get("vol")?,get("buy")?,get("sell")?));
            }
            self.profiles[i]=rows;
            self.starts[i]=starts.get_item(*tf)?.ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(*tf))?.extract()?;
        }
        for (i, name) in ["4h", "daily", "weekly", "monthly"].iter().enumerate() {
            let entries=naked.get_item(*name)?.ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(*name))?;
            let mut rows=Vec::new(); for item in entries.try_iter()? { let item=item?; let d=item.cast::<PyDict>()?;
                let get=|key| d.get_item(key)?.ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(key));
                rows.push((get("price")?.extract()?,get("timeframe")?.extract()?,get("date_formed")?.extract()?,get("volume")?.extract()?));
            } self.naked[i]=rows;
        }
        Ok(())
    }
    pub fn seed_klines(&mut self, hourly: &Bound<'_, PyList>, daily: &Bound<'_, PyList>) -> PyResult<()> {
        for (index, input, window) in [(0, hourly, 720usize), (1, daily, 180usize), (2, daily, 365usize)] {
            if input.is_empty() { continue; }
            let mut profile: Vec<Level> = Vec::new();
            for k in input.iter().skip(input.len().saturating_sub(window)) {
                let k = k.cast::<PyDict>()?;
                let number = |key| -> PyResult<f64> { match k.get_item(key)? { Some(v) => v.extract(), None => Ok(0.0) } };
                let tp = (number("high")? + number("low")? + number("close")?) / 3.0;
                let vol = number("volume")?;
                if tp > 0.0 && vol > 0.0 {
                    let bucket=(tp/10.0).floor()*10.0;
                    let pos=match profile.iter().position(|v| v.0==bucket) { Some(p)=>p, None=>{profile.push((bucket,0.0,0.0,0.0)); profile.len()-1} };
                    profile[pos].1 += vol;
                }
            }
            self.klines[index] = profile;
        }
        Ok(())
    }
    pub fn on_trade<'py>(&mut self, py: Python<'py>, ts_ns: i128, price: f64, qty: f64, maker: bool) -> PyResult<Bound<'py, PyAny>> {
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        let ms=(ts_ns.div_euclid(1_000_000) as i64);
        self.update(py,ms,price,qty,maker)?;
        let result=PyList::empty(py);
        if ms-self.last_publish < 250 { return Ok(result.into_any()); }
        self.last_publish=ms;
        let now=ms as f64/1000.0;
        let mut writes: Vec<(String, Py<PyAny>)> = Vec::new();
        let mut add = |key: String, value: Bound<'py, PyAny>| { writes.push((key,value.unbind())); };
        for (i,tf) in ["4h","1D","1W","1M","6M","1Y"].iter().enumerate() {
            let levels=if i<3 { &self.profiles[i] } else { &self.klines[i-3] };
            let Some(vp)=compute(py,levels,false)? else { continue; };
            let p: f64=vp.get_item("vpoc")?.unwrap().extract()?;
            let h: f64=vp.get_item("vah")?.unwrap().extract()?;
            let l: f64=vp.get_item("val")?.unwrap().extract()?;
            let mut sorted: Vec<_>=levels.iter().collect(); sorted.sort_by(|a,b| a.0.total_cmp(&b.0));
            let best=sorted.iter().map(|v| v.1).fold(f64::NEG_INFINITY,f64::max);
            let least=sorted.iter().map(|v| v.1).fold(f64::INFINITY,f64::min);
            let mut peaks=Vec::new(); let mut valleys=Vec::new();
            if sorted.len()>=3 && best>0.0 { for j in 1..sorted.len()-1 { let v=sorted[j].1; if v>sorted[j-1].1 && v>sorted[j+1].1 && v>=0.3*best { peaks.push(j); } if v<sorted[j-1].1 && v<sorted[j+1].1 && v<=0.2*best { valleys.push(j); } } }
            let nearest=|items: &Vec<usize>| -> Option<f64> { if price==0.0 { return None; } let mut winner=None; let mut distance=f64::INFINITY; for &j in items { let d=(price-sorted[j].0).abs(); if d<distance { winner=Some(sorted[j].0); distance=d; } } winner };
            for (name,v) in [("vpoc",p),("vah",h),("val",l)] { add(format!("{name}_{tf}"),round(py,v,2)?.into_pyobject(py)?.into_any()); }
            for (name,v) in [("vpoc",p),("vah",h)] { let value=if price==0.0 || v==0.0 {None} else {Some((price-v)/v*100.0)}; add(format!("price_vs_{name}_{tf}_pct"),value.into_pyobject(py)?.into_any()); }
            add(format!("hvn_nearest_{tf}"),nearest(&peaks).into_pyobject(py)?.into_any());
            add(format!("lvn_nearest_{tf}"),nearest(&valleys).into_pyobject(py)?.into_any());
            for (name,v) in [("vpoc",p),("vah",h),("val",l)] { let position=if price==0.0 || v==0.0 {None} else if price>v {Some("ABOVE")} else if price<v {Some("BELOW")} else {None}; add(format!("{name}_{tf}_position"),position.into_pyobject(py)?.into_any()); }
            let va=if price==0.0 {None} else if price>h {Some("ABOVE_VA")} else if price<l {Some("BELOW_VA")} else {Some("INSIDE_VA")};
            add(format!("value_area_state_{tf}"),va.into_pyobject(py)?.into_any());
            if i<3 {
                let shape=if p==0.0 || sorted.len()<3 || best<=0.0 || least==best || sorted[0].0==sorted[sorted.len()-1].0 {None} else if peaks.len()>=2 && peaks[peaks.len()-1]-peaks[0]>=3 && valleys.iter().any(|v| peaks[0]<*v && *v<peaks[peaks.len()-1]) {Some(("DOUBLE_DISTRIBUTION","NEUTRAL"))} else { let pos=(p-sorted[0].0)/(sorted[sorted.len()-1].0-sorted[0].0); Some(if pos>=0.65 {("P_SHAPE","LONG")} else if pos<=0.35 {("B_SHAPE","SHORT")} else {("D_SHAPE","NEUTRAL")}) };
                add(format!("profile_shape_{tf}"),shape.map(|v|v.0).into_pyobject(py)?.into_any()); add(format!("profile_bias_{tf}"),shape.map(|v|v.1).into_pyobject(py)?.into_any());
            }
            let cooldown=[60.0,180.0,300.0,300.0,600.0,600.0][i];
            for name in ["vpoc","vah","val"] { let key=format!("{name}_{tf}"); let last=*self.taps.get(&key).unwrap_or(&0.0); let active=now-last<cooldown && last>0.0; add(format!("{key}_tap"),active.into_pyobject(py)?.to_owned().into_any()); }
            if i<3 { for (name,v) in [("vpoc",p),("vah",h),("val",l)] { let key=format!("{name}_{tf}"); let last=*self.taps.get(&key).unwrap_or(&0.0); if (price-v).abs()<=5.0 && now-last>=cooldown { self.taps.insert(key,now); } } }
        }
        for (name, indices) in [("daily",vec![1,0]),("weekly",vec![2]),("monthly",vec![3])] {
            let mut values: Vec<&Naked>=indices.iter().flat_map(|&i| self.naked[i].iter()).collect(); if name=="daily" { values.sort_by(|a,b| a.2.cmp(&b.2)); }
            let rows=PyList::empty(py); for v in values { let row=entry(py,v)?; row.set_item("age_days",age_days(py,ms,&v.2,false)?)?; rows.append(row)?; } add(format!("naked_vpocs_{name}"),rows.into_any());
        }
        let mut flags=[false;3];
        for (i,group) in self.naked.iter().enumerate() { for v in group { let key=format!("naked_{}",v.1); let cooldown=match v.1.as_str() {"4h"|"1D"=>180.0,"1W"|"1M"=>300.0,_=>600.0}; let last=*self.taps.get(&key).unwrap_or(&0.0); if (price-v.0).abs()<=5.0 && now-last>=cooldown {self.taps.insert(key,now); flags[if i<2 {0} else {i-1}]=true;} } }
        for (i,name) in ["daily","weekly","monthly"].iter().enumerate() { add(format!("naked_vpoc_{name}_tap"),flags[i].into_pyobject(py)?.to_owned().into_any()); }
        let mut nearest: Option<&Naked>=None; for group in &self.naked { for v in group { if nearest.is_none_or(|old| (price-v.0).abs()<(price-old.0).abs()) { nearest=Some(v); } } }
        let nearest_obj=if let Some(v)=nearest { let row=PyDict::new(py); row.set_item("price",v.0)?; row.set_item("timeframe",&v.1)?; row.set_item("date_formed",&v.2)?; row.set_item("distance_usd",round(py,(price-v.0).abs(),2)?)?; row.set_item("age_days",age_days(py,ms,&v.2,true)?)?; row.into_any() } else {py.None().into_bound(py)};
        add("naked_vpoc_nearest".to_string(),nearest_obj);
        for (key,value) in writes { result.append((key,value))?; } Ok(result.into_any())
    }
    pub fn update<'py>(&mut self, py: Python<'py>, ts_ms: i64, price: f64, qty: f64, maker: bool) -> PyResult<Bound<'py, PyAny>> {
        if !price.is_finite() || !qty.is_finite() { return Err(pyo3::exceptions::PyValueError::new_err("numeric input must be finite")); }
        let removed=PyList::empty(py);
        for (i, group) in self.naked.iter_mut().enumerate() {
            let tol=[0.0003,0.0005,0.001,0.001][i];
            let mut kept=Vec::new(); for v in group.drain(..) { if (price-v.0).abs() <= v.0*tol { removed.append(entry(py,&v)?)?; } else { kept.push(v); } } *group=kept;
        }
        let day=ts_ms.div_euclid(86_400_000)*86_400_000;
        let periods=[ts_ms.div_euclid(14_400_000)*14_400_000,day,(ts_ms.div_euclid(86_400_000)+3).div_euclid(7)*604_800_000-3*86_400_000];
        let mut output=vec![removed.into_any()];
        for (i, tf) in ["4h","1D","1W"].iter().enumerate() {
            let mut closed=py.None().into_bound(py); let old=self.starts[i]; let new=periods[i];
            if old != 0 && new>old {
                if let Some(bar)=compute(py,&self.profiles[i],true)? {
                    let datetime=py.import("datetime")?; let stamp=datetime.getattr("datetime")?.call_method1("fromtimestamp",(old as f64/1000.0,datetime.getattr("timezone")?.getattr("utc")?))?;
                    let label: String=stamp.call_method1("strftime",(if i==0 {"%Y-%m-%d %H:%M"} else {"%Y-%m-%d"},))?.extract()?;
                    let poc: f64=bar.get_item("vpoc")?.unwrap().extract()?; let vol: f64=bar.get_item("total_volume")?.unwrap().extract()?;
                    let group=&mut self.naked[i]; let cap=[30,30,12][i]; if group.len()>=cap { group.remove(0); } group.push((round(py,poc,2)?,tf.to_string(),label,round(py,vol,2)?));
                    let out=PyDict::new(py); out.set_item("closed",bar)?; out.set_item("bar_start_ms",old)?; closed=out.into_any();
                }
                self.profiles[i].clear();
            }
            if old==0 || new>old { self.starts[i]=new; }
            let bucket=(price/10.0).floor()*10.0;
            let profile=&mut self.profiles[i]; let pos=match profile.iter().position(|v| v.0==bucket) { Some(p)=>p, None=>{profile.push((bucket,0.0,0.0,0.0)); profile.len()-1} };
            let row=&mut profile[pos]; row.1+=qty; if maker { row.3+=qty; } else { row.2+=qty; }
            output.push(closed);
        }
        Ok(PyTuple::new(py,output)?.into_any())
    }
    pub fn debug<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let out=PyDict::new(py); let profiles=PyDict::new(py); let starts=PyDict::new(py); let naked=PyDict::new(py);
        for (i,tf) in ["4h","1D","1W"].iter().enumerate() { let p=PyDict::new(py); for v in &self.profiles[i] { let row=PyDict::new(py); row.set_item("vol",v.1)?; row.set_item("buy",v.2)?; row.set_item("sell",v.3)?; p.set_item(v.0,row)?; } profiles.set_item(tf,p)?; starts.set_item(tf,self.starts[i])?; }
        for (i,name) in ["4h","daily","weekly","monthly"].iter().enumerate() { let rows=PyList::empty(py); for v in &self.naked[i] { rows.append(entry(py,v)?)?; } naked.set_item(name,rows)?; }
        out.set_item("profiles",profiles)?; out.set_item("bar_starts",starts)?; out.set_item("naked",naked)?; Ok(out)
    }
    pub fn state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        Ok((self.profiles.to_vec(),self.starts,self.naked.to_vec(),self.klines.to_vec(),self.taps.clone(),self.last_publish).into_pyobject(py)?.into_any())
    }
    pub fn restore(&mut self, state: &Bound<'_, PyAny>) -> PyResult<()> {
        let (profiles, starts, naked, klines, taps, last_publish): VpState=state.extract()?;
        self.profiles=profiles.try_into().map_err(|_| pyo3::exceptions::PyValueError::new_err("invalid VP profiles"))?;
        self.naked=naked.try_into().map_err(|_| pyo3::exceptions::PyValueError::new_err("invalid VP naked state"))?; self.starts=starts; self.klines=klines.try_into().map_err(|_| pyo3::exceptions::PyValueError::new_err("invalid VP kline state"))?; self.taps=taps; self.last_publish=last_publish; Ok(())
    }
}
