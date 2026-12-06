//! Checkpoint skeleton for volume and trade activity accumulators.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

const NAMES: [&str; 5] = ["5m", "15m", "1h", "4h", "1D"];
const LOOKBACK: [usize; 5] = [864, 1440, 360, 180, 90];
const MINIMUM: [usize; 5] = [432, 672, 168, 84, 30];
const LABEL: [&str; 5] = ["3d", "15d", "15d", "30d", "90d"];
fn mean(xs: &[f64]) -> f64 { if xs.is_empty() { 0.0 } else { crate::pynum::py_fsum_builtin(xs, 0.0) / xs.len() as f64 } }
fn tail(xs: &[f64], n: usize) -> &[f64] { &xs[xs.len().saturating_sub(n)..] }
fn percentile(sorted: &[f64], value: f64) -> PyResult<i64> {
    if sorted.is_empty() || value <= sorted[0] { return Ok(0); }
    if value >= sorted[sorted.len()-1] { return Ok(100); }
    let (mut lo, mut hi) = (0, sorted.len()-1);
    while lo < hi { let mid = (lo + hi) / 2; if sorted[mid] < value { lo = mid + 1; } else { hi = mid; } }
    if lo == 0 { return Ok(0); }
    let prev = sorted[lo-1]; let next = sorted[lo];
    let p = if next == prev { lo as f64 / sorted.len() as f64 * 100.0 } else { (lo as f64 - 1.0 + (value-prev)/(next-prev)) / sorted.len() as f64 * 100.0 };
    if p.is_nan() { return Err(PyValueError::new_err("cannot convert float NaN to integer")); }
    if p.is_infinite() { return Err(pyo3::exceptions::PyOverflowError::new_err("cannot convert float infinity to integer")); }
    Ok(p as i64)
}

// Per timeframe: volume history/current/seeded, trade history/current/seeded,
// actor trade counter and volume bar timestamps.
pub(crate) type GeneralState = (Vec<Vec<f64>>, Vec<f64>, Vec<bool>, Vec<Vec<u64>>, Vec<u64>, Vec<bool>, Vec<u64>, Vec<Vec<f64>>);
pub(crate) struct GeneralAccumulators { state: GeneralState }
impl Default for GeneralAccumulators {
    fn default() -> Self {
        Self { state: (vec![Vec::new(); 5], vec![0.0; 5], vec![false; 5], vec![Vec::new(); 5], vec![0; 5], vec![false; 5], vec![0; 5], vec![Vec::new(); 5]) }
    }
}
impl GeneralAccumulators {
    // The Python actor increments each timeframe on every trade, independently
    // of timestamp, price, quantity and aggressor, without publishing writes.
    pub(crate) fn on_trade(&mut self) -> PyResult<()> {
        if self.state.6.iter().any(|&count| count >= (1_u64 << 53)) {
            return Err(PyValueError::new_err("general_accumulators count exceeds float precision"));
        }
        for count in &mut self.state.6 { *count += 1; }
        Ok(())
    }
    // A u64 counter cannot overflow with any practically attainable tick stream.
    // Volume computation must complete before consuming the trade count: it can fail.
    pub(crate) fn record_volume(&mut self, index: usize, volume: f64) {
        let limits = [912, 1488, 408, 228, 138];
        let value = if volume > 0.0 { volume } else { self.state.1[index] };
        if value > 0.0 {
            self.state.0[index].push(value);
            if self.state.0[index].len() > limits[index] { self.state.0[index].remove(0); }
        }
        self.state.1[index] = 0.0;
    }
    pub(crate) fn record_trades(&mut self, index: usize) -> u64 {
        let limits = [912, 1488, 408, 228, 138];
        let count = self.state.6[index];
        self.state.6[index] = 0;
        self.state.3[index].push(count);
        if self.state.3[index].len() > limits[index] { self.state.3[index].remove(0); }
        self.state.4[index] = count;
        count
    }
    fn volume<'py>(&self, py: Python<'py>, i: usize) -> PyResult<(Bound<'py, PyDict>, Option<i64>)> {
        let tf = NAMES[i]; let history = &self.state.0[i]; let last = *history.last().unwrap_or(&0.0);
        let window = tail(history, LOOKBACK[i]); let baseline = if window.len() > 1 { &window[..window.len()-1] } else { &[] };
        let d = PyDict::new(py); let key = |s: &str| format!("volume_{tf}{s}");
        d.set_item(key(""), crate::pynum::py_round(last, 4)?)?;
        let (avg, short, long, zscore, pct, atr, unusual, increasing, regime) = if baseline.len() >= MINIMUM[i] {
            let avg = mean(baseline); let std = crate::pynum::py_stddev(baseline)?;
            let z = if std > 0.0 { (last-avg)/std } else { 0.0 };
            let mut sorted = baseline.to_vec(); sorted.sort_by(|a,b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
            let p = percentile(&sorted, last)?;
            let diffs: Vec<f64> = baseline.windows(2).map(|w| (w[1]-w[0]).abs()).collect();
            let atr = mean(tail(&diffs, 14));
            let s = if baseline.len() < 6 { 0.0 } else { mean(tail(baseline, 6)) };
            let l = if baseline.len() < 24 { 0.0 } else { mean(tail(baseline, 24)) };
            let ratio = if l == 0.0 { 1.0 } else { s/l };
            let inc = if ratio > 1.3 { "SURGE" } else if ratio > 1.1 { "RISING" } else if ratio > 0.9 { "NORMAL" } else if ratio > 0.7 { "DECLINING" } else { "DRY" };
            let reg = if p >= 95 { "EXPLOSIVE" } else if p >= 75 { "HIGH" } else if p >= 25 { "NORMAL" } else if p >= 10 { "LOW" } else { "DEAD" };
            (Some(crate::pynum::py_round(avg,4)?),Some(crate::pynum::py_round(s,4)?),Some(crate::pynum::py_round(l,4)?),Some(crate::pynum::py_round(z,2)?),Some(p),Some(crate::pynum::py_round(atr,4)?),Some(z > 2.0 || p >= 99),Some(inc),Some(reg))
        } else { (None,None,None,None,None,None,None,None,None) };
        d.set_item(key("_avg"), avg)?; d.set_item(key("_sma_short"), short)?; d.set_item(key("_sma_long"), long)?; d.set_item(key("_zscore"), zscore)?; d.set_item(key("_percentile"), pct)?; d.set_item(key("_atr"), atr)?; d.set_item(key("_unusual"), unusual)?; d.set_item(key("_increasing"), increasing)?; d.set_item(key("_regime"), regime)?; d.set_item(key("_lookback"), LABEL[i])?;
        Ok((d,pct))
    }
    fn trades<'py>(&self, py: Python<'py>, i: usize, count: u64, vol_pct: Option<i64>) -> PyResult<Bound<'py, PyDict>> {
        let tf = NAMES[i]; let key = |s: &str| format!("trades_{tf}{s}"); let d = PyDict::new(py);
        d.set_item(key(""), count)?; d.set_item(key("_lookback"), LABEL[i])?;
        let h = &self.state.3[i]; let window = &h[h.len().saturating_sub(LOOKBACK[i])..];
        let base = if window.len()>1 { &window[..window.len()-1] } else { &[] };
        if base.len() < MINIMUM[i] { for s in ["_avg","_zscore","_percentile","_unusual","_increasing","_regime","_vol_divergence"] { d.set_item(key(s), py.None())?; } return Ok(d); }
        let floats: Vec<f64> = base.iter().map(|&x| x as f64).collect(); let avg = mean(&floats); let std = crate::pynum::py_stddev(&floats)?;
        let z = if std <= 0.0 || avg == 0.0 { None } else { Some((count as f64-avg)/std) };
        let rank = base.iter().filter(|&&v| v < count).count(); let p = crate::pynum::py_round(rank as f64/base.len() as f64*100.0,0)? as i64;
        let mut sorted = floats.clone(); sorted.sort_by(|a,b| a.partial_cmp(b).unwrap()); let idx = 0.99 * (sorted.len()-1) as f64; let lower = idx as usize; let upper = lower+1;
        let p99 = if upper >= sorted.len() { sorted[lower] } else { sorted[lower] + (idx-lower as f64)*(sorted[upper]-sorted[lower]) };
        let ratio = if avg <= 0.0 { 1.0 } else { mean(tail(&floats,6))/avg };
        let inc = if ratio > 2.0 { "SURGE" } else if ratio > 1.2 { "RISING" } else if ratio < 0.5 { "DRY" } else if ratio < 0.8 { "DECLINING" } else { "NORMAL" };
        let reg = if p>=95 { "FRENZY" } else if p>=75 { "ACTIVE" } else if p>=25 { "NORMAL" } else if p>=10 { "QUIET" } else { "DEAD" };
        let divergence = vol_pct.map(|v| if v>=75 && p<50 { "WHALE" } else if p>=75 && v<50 { "RETAIL" } else { "NEUTRAL" });
        d.set_item(key("_avg"), crate::pynum::py_round(avg,2)?)?; d.set_item(key("_zscore"), z.map(|v| crate::pynum::py_round(v,2)).transpose()?)?; d.set_item(key("_percentile"), p)?; d.set_item(key("_unusual"), z.map_or(false, |v| v.abs()>2.0) || count as f64 >= p99)?; d.set_item(key("_increasing"), inc)?; d.set_item(key("_regime"), reg)?; d.set_item(key("_vol_divergence"), divergence)?;
        Ok(d)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, tf: &str, ts_event: i128, ts_init: i128, volume: f64) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let Some(i) = NAMES.iter().position(|v| *v == tf) else { return Ok(Vec::new()); };
        self.record_volume(i, volume);
        let (vol, pct) = self.volume(py, i)?;
        let mut writes: Vec<(String, Py<PyAny>)> = vol.iter().map(|(k,v)| Ok((k.extract::<String>()?, v.unbind()))).collect::<PyResult<_>>()?;
        let count = self.record_trades(i); let trades = self.trades(py,i,count,pct)?;
        for (k,v) in trades.iter() { writes.push((k.extract()?,v.unbind())); }
        for (name, indicators) in [("VolumeSnapshot", vol), ("TradesSnapshot", trades)] {
            let kwargs = PyDict::new(py); kwargs.set_item("instrument_id", "BTCUSDT-PERP.BINANCE")?; kwargs.set_item("timeframe", tf)?; kwargs.set_item("ts_event", ts_event)?; kwargs.set_item("ts_init", ts_init)?; kwargs.set_item("indicators", indicators)?;
            writes.push(("__data__".into(), (name, kwargs).into_pyobject(py)?.into_any().unbind()));
        }
        Ok(writes)
    }
    pub(crate) fn seed(&mut self, py: Python<'_>, tf: &str, volumes: Vec<std::collections::HashMap<String, f64>>, counts: Vec<std::collections::HashMap<String, u64>>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let Some(i) = NAMES.iter().position(|v| *v == tf) else { return Ok(Vec::new()); };
        let mut writes = Vec::new();
        let mut pct = None;
        let limit = LOOKBACK[i] + 48;
        if !volumes.is_empty() {
            for row in volumes { let value = row.get("volume").copied().unwrap_or(0.0); if value > 0.0 { self.state.0[i].push(value); if self.state.0[i].len() > limit { self.state.0[i].remove(0); } } }
            self.state.2[i] = true;
            if !self.state.0[i].is_empty() { let (values, p) = self.volume(py, i)?; pct = p; for (k,v) in values.iter() { writes.push((k.extract()?,v.unbind())); } }
        }
        if !counts.is_empty() {
            for row in counts { let value = row.get("num_trades").copied().unwrap_or(0); if value > 0 { self.state.3[i].push(value); if self.state.3[i].len() > limit { self.state.3[i].remove(0); } } }
            self.state.5[i] = true;
            if let Some(&last) = self.state.3[i].last() { self.state.4[i] = last; let values = self.trades(py,i,last,pct)?; for (k,v) in values.iter() { writes.push((k.extract()?,v.unbind())); } }
        }
        Ok(writes)
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, tf) in NAMES.iter().enumerate() {
            let item = PyDict::new(py);
            item.set_item("volume", self.volume(py, i)?.0)?;
            item.set_item("trades", self.trades(py, i, self.state.4[i], None)?)?;
            result.set_item(*tf, item)?;
        }
        Ok(result)
    }
    pub(crate) fn state(&self) -> GeneralState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: GeneralState) -> PyResult<()> {
        let limits = [912, 1488, 408, 228, 138];
        if state.0.len() != 5 || state.1.len() != 5 || state.2.len() != 5 || state.3.len() != 5 || state.4.len() != 5 || state.5.len() != 5 || state.6.len() != 5 || state.7.len() != 5 || state.0.iter().zip(limits).any(|(v, n)| v.len() > n) || state.3.iter().zip(limits).any(|(v, n)| v.len() > n) || state.7.iter().zip(limits).any(|(v, n)| v.len() > n) { return Err(PyValueError::new_err("invalid general_accumulators state")); }
        if state.3.iter().flatten().chain(state.4.iter()).chain(state.6.iter()).any(|&count| count > (1_u64 << 53)) {
            return Err(PyValueError::new_err("general_accumulators count exceeds float precision"));
        }
        self.state = state;
        Ok(())
    }
}
