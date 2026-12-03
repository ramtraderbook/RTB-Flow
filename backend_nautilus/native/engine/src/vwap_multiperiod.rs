//! Multi-period VWAP state and ordered indicator keys.

use pyo3::prelude::*;

// Go through CPython: the extension may be linked against a different CRT.
pub(crate) fn python_pow(py: Python<'_>, base: f64, exponent: f64) -> PyResult<f64> {
    py.import("builtins")?.getattr("pow")?.call1((base, exponent))?.extract()
}

const PERIODS: [&str; 4] = ["weekly", "monthly", "semiannual", "annual"];
const BANDS: [&str; 4] = ["1sd_upper", "1sd_lower", "2sd_upper", "2sd_lower"];

/// Registry IDs follow the same group ordering as `get_indicators()`.
pub(crate) fn keys() -> Vec<String> {
    let mut keys = Vec::with_capacity(60);
    for suffix in ["", "_dev", "_position"] {
        for period in PERIODS { keys.push(format!("vwap_{period}{suffix}")); }
    }
    for period in PERIODS { for band in BANDS { keys.push(format!("vwap_{period}_{band}")); } }
    for period in PERIODS { keys.push(format!("vwap_{period}_tap")); }
    for period in PERIODS { for band in BANDS { keys.push(format!("vwap_{period}_{band}_tap")); } }
    for period in PERIODS { for suffix in ["reclaim", "stretch", "slope"] { keys.push(format!("vwap_{period}_{suffix}")); } }
    keys
}

fn daily_stats(py: Python<'_>, items: &[(f64, f64)]) -> PyResult<(Option<f64>, f64)> {
    let round = py.import("builtins")?.getattr("round")?;
    let (mut pv, mut volume, mut mu, mut m2, mut weight) = (0.0, 0.0, 0.0, 0.0, 0.0);
    for &(tp, qty) in items {
        if qty <= 0.0 { continue; }
        pv += tp * qty; volume += qty;
        (mu, m2) = west_step(mu, m2, weight, tp, qty); weight += qty;
    }
    if volume <= 0.0 { return Ok((None, 0.0)); }
    let variance = m2 / weight;
    Ok((Some(round.call1((pv / volume, 2))?.extract()?), if variance > 0.0 { round.call1((python_pow(py, variance, 0.5)?, 2))?.extract()? } else { 0.0 }))
}

#[derive(Clone, Default)]
struct Accumulator { pv: f64, volume: f64, pv2: f64, mu: f64, m2: f64, vwap: Option<f64> }

impl Accumulator {
    fn advance(&mut self, py: Python<'_>, price: f64, qty: f64) -> PyResult<()> {
        if self.mu == 0.0 && self.m2 == 0.0 && self.volume > 0.0 {
            self.mu = self.pv / self.volume;
            self.m2 = (self.pv2 / self.volume - python_pow(py, self.mu, 2.0)?).max(0.0) * self.volume;
        }
        (self.mu, self.m2) = west_step(self.mu, self.m2, self.volume, price, qty);
        self.pv += price * qty;
        self.volume += qty;
        self.pv2 += price * price * qty;
        if self.volume > 0.0 {
            self.vwap = Some(py.import("builtins")?.getattr("round")?.call1((self.pv / self.volume, 2))?.extract()?);
        }
        Ok(())
    }
}

/// Seed inputs are retained separately from the incremental West state: the
/// Python actor bootstraps that state lazily on the first trade.
#[derive(Clone, Default)]
pub(crate) struct VwapMultiperiod {
    weekly: Accumulator,
    monthly: Accumulator,
    semiannual: Vec<(f64, f64)>,
    annual: Vec<(f64, f64)>,
    semiannual_stats: (Option<f64>, f64),
    annual_stats: (Option<f64>, f64),
    anchor_ms: i64,
    week: Option<(i32, u32)>,
    month: Option<(i32, u32)>,
    reclaim: [Reclaim; 4],
    slopes: [Vec<(i64, f64)>; 4],
    taps: [[f64; 5]; 4],
    last_publish_ms: i64,
    last_ts_s: f64,
    current_price: f64,
    daily_year: Option<i32>,
    daily_half: Option<(i32, u32)>,
}

#[derive(Clone, Default)]
struct Reclaim { last: Option<bool>, fire: Option<bool>, fire_s: f64 }

impl Reclaim {
    fn update(&mut self, price: f64, vwap: f64, now: f64, cooldown: f64) {
        let side = price > vwap;
        if let Some(last) = self.last {
            if last != side {
                if self.fire.is_none() && self.fire_s == 0.0 || now - self.fire_s >= cooldown {
                    self.fire = Some(side);
                    self.fire_s = now;
                } else { self.fire = None; }
            }
        }
        self.last = Some(side);
    }
}


type AccState = (f64, f64, f64, f64, f64, Option<f64>);
type ReclaimState = (Option<bool>, Option<bool>, f64);
pub(crate) type VwapState = ((AccState, AccState, Vec<(f64, f64)>, Vec<(f64, f64)>), (i64, Option<(i32, u32)>, Option<(i32, u32)>, Option<i32>, Option<(i32, u32)>), (Vec<ReclaimState>, Vec<Vec<(i64, f64)>>, Vec<Vec<f64>>, i64, f64, f64));

impl Accumulator {
    fn state(&self) -> AccState { (self.pv, self.volume, self.pv2, self.mu, self.m2, self.vwap) }
    fn from_state(s: AccState) -> Self { Self { pv:s.0, volume:s.1, pv2:s.2, mu:s.3, m2:s.4, vwap:s.5 } }
}

impl VwapMultiperiod {
    pub(crate) fn new() -> Self { Self { last_publish_ms: -250, ..Self::default() } }

    fn refresh_daily_stats(&mut self, py: Python<'_>) -> PyResult<()> {
        self.semiannual_stats = daily_stats(py, &self.semiannual)?;
        self.annual_stats = daily_stats(py, &self.annual)?;
        Ok(())
    }

    pub(crate) fn state(&self) -> VwapState {
        ((self.weekly.state(), self.monthly.state(), self.semiannual.clone(), self.annual.clone()),
         (self.anchor_ms, self.week, self.month, self.daily_year, self.daily_half),
         (self.reclaim.iter().map(|r| (r.last, r.fire, r.fire_s)).collect(), self.slopes.to_vec(), self.taps.iter().map(|t| t.to_vec()).collect(), self.last_publish_ms, self.current_price, self.last_ts_s))
    }
    pub(crate) fn restore(&mut self, py: Python<'_>, s: VwapState) -> PyResult<()> {
        let ((weekly, monthly, semiannual, annual), (anchor_ms, week, month, daily_year, daily_half), (reclaim, slopes, taps, last_publish_ms, current_price, last_ts_s)) = s;
        if reclaim.len() != 4 || slopes.len() != 4 || taps.len() != 4 || taps.iter().any(|t| t.len() != 5) || slopes.iter().any(|s| s.len() > 4) || semiannual.len() > 180 || annual.len() > 365 {
            return Err(pyo3::exceptions::PyValueError::new_err("invalid vwap multiperiod state"));
        }
        *self = Self { weekly: Accumulator::from_state(weekly), monthly: Accumulator::from_state(monthly), semiannual, annual, semiannual_stats: (None, 0.0), annual_stats: (None, 0.0), anchor_ms, week, month, daily_year, daily_half,
            reclaim: std::array::from_fn(|i| Reclaim { last: reclaim[i].0, fire: reclaim[i].1, fire_s: reclaim[i].2 }),
            slopes: std::array::from_fn(|i| slopes[i].clone()), taps: std::array::from_fn(|i| std::array::from_fn(|j| taps[i][j])), last_publish_ms, current_price, last_ts_s };
        self.refresh_daily_stats(py)
    }
    pub(crate) fn seed(&mut self, py: Python<'_>, anchor_ms: i64, hourly: &Bound<'_, PyAny>, daily: &Bound<'_, PyAny>) -> PyResult<()> {
        if anchor_ms <= 0 { return Ok(()); }
        let mut next = self.clone();
        next.weekly = Accumulator::default();
        next.monthly = Accumulator::default();
        next.reclaim[0] = Reclaim::default();
        next.reclaim[1] = Reclaim::default();
        next.slopes[0].clear();
        next.slopes[1].clear();
        next.anchor_ms = anchor_ms;
        let datetime = py.import("datetime")?;
        let datetime_cls = datetime.getattr("datetime")?;
        let utc = datetime.getattr("timezone")?.getattr("utc")?;
        let date = |ms: i64| datetime_cls.call_method1("fromtimestamp", (ms as f64 / 1000.0, &utc));
        let anchor = date(anchor_ms)?;
        let anchor_week: (i32, u32, u32) = anchor.call_method0("isocalendar")?.extract()?;
        let year: i32 = anchor.getattr("year")?.extract()?;
        let month: u32 = anchor.getattr("month")?.extract()?;
        next.week = Some((anchor_week.0, anchor_week.1));
        next.month = Some((year, month));
        if daily.len()? > 0 { next.daily_year = Some(year); next.daily_half = Some((year, if month <= 6 { 1 } else { 2 })); }
        for item in hourly.try_iter()? {
            let item = item?;
            let dt = date(item.get_item("timestamp")?.extract()?)?;
            let week: (i32, u32, u32) = dt.call_method0("isocalendar")?.extract()?;
            let y: i32 = dt.getattr("year")?.extract()?;
            let m: u32 = dt.getattr("month")?.extract()?;
            let high: f64 = item.get_item("high")?.extract()?;
            let low: f64 = item.get_item("low")?.extract()?;
            let close: f64 = item.get_item("close")?.extract()?;
            let volume: f64 = item.get_item("volume")?.extract()?;
            let tp = (high + low + close) / 3.0;
            for acc in [&mut next.weekly, &mut next.monthly].into_iter().zip([week.0 == anchor_week.0 && week.1 == anchor_week.1, y == year && m == month]).filter_map(|(a, include)| include.then_some(a)) {
                acc.pv += tp * volume; acc.volume += volume; acc.pv2 += tp * tp * volume;
            }
        }
        // The actor only assigns the trade accumulators for positive total volume.
        if next.weekly.volume <= 0.0 { next.weekly = Accumulator::default(); }
        if next.monthly.volume <= 0.0 { next.monthly = Accumulator::default(); }
        let round = py.import("builtins")?.getattr("round")?;
        for acc in [&mut next.weekly, &mut next.monthly] {
            if acc.volume > 0.0 {
                acc.vwap = Some(round.call1((acc.pv / acc.volume, 2))?.extract()?);
            }
        }
        for item in daily.try_iter()? {
            let item = item?;
            let dt = date(item.get_item("timestamp")?.extract()?)?;
            let y: i32 = dt.getattr("year")?.extract()?;
            let m: u32 = dt.getattr("month")?.extract()?;
            if y != year { continue; }
            let high: f64 = item.get_item("high")?.extract()?;
            let low: f64 = item.get_item("low")?.extract()?;
            let close: f64 = item.get_item("close")?.extract()?;
            let volume: f64 = item.get_item("volume")?.extract()?;
            let value = ((high + low + close) / 3.0, volume);
            next.annual.push(value);
            if (m <= 6) == (month <= 6) { next.semiannual.push(value); }
        }
        if next.annual.len() > 365 { next.annual.drain(..next.annual.len() - 365); }
        if next.semiannual.len() > 180 { next.semiannual.drain(..next.semiannual.len() - 180); }
        next.refresh_daily_stats(py)?;
        *self = next;
        Ok(())
    }

    pub(crate) fn tick(&mut self, py: Python<'_>, ts_ns: i64, price: f64, qty: f64) -> PyResult<Vec<(usize, Py<PyAny>)>> {
        let ms = ts_ns.div_euclid(1_000_000);
        self.current_price = price;
        let now_s = if ms != 0 { ms as f64 / 1000.0 } else if self.last_ts_s > 0.0 { self.last_ts_s } else {
            let error = py.import("backend_nautilus.indicators.errors")?.getattr("MissingSimTimeError")?;
            return Err(PyErr::from_value(error.call1(("MultiPeriodVWAPCalculator.update_with_trade() requiere trade_timestamp_ms (sim-time) o un _last_ts_s previo. El Actor siempre lo inyecta — recibir 0/None en el primer trade indica un wiring bug, no una condición de runtime válida.",))?));
        };
        self.last_ts_s = now_s;
        let effective_ms = (now_s * 1000.0) as i64;
        self.advance_trade(py, effective_ms, price, qty)?;
        if ms - self.last_publish_ms < 250 { return Ok(Vec::new()); }
        self.last_publish_ms = ms;
        self.indicators(py, effective_ms, price)
    }

    fn indicators(&self, py: Python<'_>, ms: i64, price: f64) -> PyResult<Vec<(usize, Py<PyAny>)>> {
        let round = py.import("builtins")?.getattr("round")?;
        let rounded = |x: f64, n: u8| -> PyResult<f64> { round.call1((x, n))?.extract() };
        let (sv, ss) = self.semiannual_stats;
        let (av, asd) = self.annual_stats;
        let values = [self.weekly.vwap, self.monthly.vwap, sv, av];
        let trade_sd = |a: &Accumulator| -> PyResult<f64> {
            let var = if a.volume > 0.0 { a.m2 / a.volume } else { 0.0 };
            if var > 0.0 { rounded(python_pow(py, var, 0.5)?, 2) } else { Ok(0.0) }
        };
        let sd = [trade_sd(&self.weekly)?, trade_sd(&self.monthly)?, ss, asd];
        let mut out: Vec<(usize, Py<PyAny>)> = Vec::with_capacity(60);
        let mut push = |v: Py<PyAny>| { out.push((117 + out.len(), v)); };
        for value in values { push(value.into_pyobject(py)?.into_any().unbind()); }
        for value in values {
            let dev = if let Some(v) = value { if v != 0.0 && price != 0.0 { Some(rounded((price-v)/v*100.0, 4)?) } else { None } } else { None };
            push(dev.into_pyobject(py)?.into_any().unbind());
        }
        for value in values {
            let pos = value.and_then(|v| if v != 0.0 && price != 0.0 { Some(if price > v { "ABOVE" } else { "BELOW" }) } else { None });
            push(pos.into_pyobject(py)?.into_any().unbind());
        }
        for i in 0..4 {
            for delta in [sd[i], -sd[i], 2.0*sd[i], -2.0*sd[i]] {
                let value = match values[i] { Some(v) => Some(rounded(v + delta, 2)?), None => None };
                push(value.into_pyobject(py)?.into_any().unbind());
            }
        }
        let now = ms as f64 / 1000.0;
        for i in 0..4 { let last = self.taps[i][0]; push((now-last < 300.0 && last > 0.0).into_pyobject(py)?.to_owned().into_any().unbind()); }
        for i in 0..4 { for j in 1..5 { let last = self.taps[i][j]; push((now-last < 300.0 && last > 0.0).into_pyobject(py)?.to_owned().into_any().unbind()); } }
        for i in 0..4 {
            let r = &self.reclaim[i];
            let cooldown = if i < 2 { 300.0 } else { 86400.0 };
            let reclaim = if now-r.fire_s < cooldown { r.fire.map(|side| if side { "LONG_RECLAIM" } else { "SHORT_RECLAIM" }) } else { None };
            push(reclaim.into_pyobject(py)?.into_any().unbind());
            let stretch = match values[i] {
                Some(v) if !(price <= 0.0) && v != 0.0 && !(sd[i] <= 0.0) => Some(if price > v+2.0*sd[i] { "STRETCHED_ABOVE_2SD" } else if price > v+sd[i] { "STRETCHED_ABOVE_1SD" } else if price < v-2.0*sd[i] { "STRETCHED_BELOW_2SD" } else if price < v-sd[i] { "STRETCHED_BELOW_1SD" } else { "NORMAL" }),
                _ => None,
            };
            push(stretch.into_pyobject(py)?.into_any().unbind());
            let buf = &self.slopes[i];
            let slope = if buf.len() == 4 && buf[3].0-buf[0].0 == 3 && buf[0].1 != 0.0 {
                let bps = (buf[3].1-buf[0].1)/buf[0].1*1e4;
                Some(if bps > 2.0 { "RISING" } else if bps < -2.0 { "FALLING" } else { "FLAT" })
            } else { None };
            push(slope.into_pyobject(py)?.into_any().unbind());
        }
        Ok(out)
    }

    pub(crate) fn bar(&mut self, py: Python<'_>, ts_ns: i64, high: f64, low: f64, close: f64, qty: f64) -> PyResult<Vec<(usize, Py<PyAny>)>> {
        let ms = ts_ns.div_euclid(1_000_000);
        self.last_ts_s = ms as f64 / 1000.0;
        let dtmod = py.import("datetime")?;
        let utc = dtmod.getattr("timezone")?.getattr("utc")?;
        let dt = dtmod.getattr("datetime")?.call_method1("fromtimestamp", ((ms - 86_400_000) as f64 / 1000.0, utc))?;
        let year: i32 = dt.getattr("year")?.extract()?;
        let month: u32 = dt.getattr("month")?.extract()?;
        let half = (year, if month <= 6 { 1 } else { 2 });
        let old = self.indicators(py, ms, self.current_price)?;
        if self.daily_year != Some(year) { self.annual.clear(); self.daily_year = Some(year); self.reclaim[3] = Reclaim::default(); self.slopes[3].clear(); }
        if self.daily_half != Some(half) { self.semiannual.clear(); self.daily_half = Some(half); self.reclaim[2] = Reclaim::default(); self.slopes[2].clear(); }
        let value = ((high + low + close) / 3.0, qty);
        self.annual.push(value); if self.annual.len() > 365 { self.annual.remove(0); }
        self.semiannual.push(value); if self.semiannual.len() > 180 { self.semiannual.remove(0); }
        self.refresh_daily_stats(py)?;
        let new = self.indicators(py, ms, self.current_price)?;
        let now = ms as f64 / 1000.0;
        for i in 2..4 {
            let vwap: Option<f64> = new[i].1.extract(py)?;
            let previous: Option<f64> = old[i].1.extract(py)?;
            if let Some(v) = vwap {
                if previous.is_some() {
                    let (_, sd) = if i == 2 { self.semiannual_stats } else { self.annual_stats };
                    let levels = [v, v + sd, v - sd, v + 2.0 * sd, v - 2.0 * sd];
                    for j in 0..5 { if (j == 0 || sd > 0.0) && (self.current_price-levels[j]).abs() <= 5.0 && now-self.taps[i][j] >= 300.0 { self.taps[i][j] = now; } }
                }
                if self.current_price > 0.0 { self.reclaim[i].update(self.current_price, v, now, 86400.0); }
                let bucket = (now / 86400.0).floor() as i64;
                if self.slopes[i].last().is_none_or(|x| x.0 != bucket) { self.slopes[i].push((bucket, v)); if self.slopes[i].len() > 4 { self.slopes[i].remove(0); } }
            }
        }
        self.last_publish_ms = ms;
        self.indicators(py, ms, self.current_price)
    }

    fn advance_trade(&mut self, py: Python<'_>, timestamp_ms: i64, price: f64, qty: f64) -> PyResult<()> {
        if self.anchor_ms <= 0 { return Ok(()); }
        let datetime = py.import("datetime")?;
        let utc = datetime.getattr("timezone")?.getattr("utc")?;
        let dt = datetime.getattr("datetime")?.call_method1("fromtimestamp", (timestamp_ms as f64 / 1000.0, utc))?;
        let iso: (i32, u32, u32) = dt.call_method0("isocalendar")?.extract()?;
        let week = (iso.0, iso.1);
        let month = (dt.getattr("year")?.extract()?, dt.getattr("month")?.extract()?);
        // The reference only rolls forward at the next boundary; older ticks
        // do not reset an already active period.
        if self.week.is_some_and(|old| week > old) { self.weekly = Accumulator::default(); self.week = Some(week); self.reclaim[0] = Reclaim::default(); self.slopes[0].clear(); }
        if self.month.is_some_and(|old| month > old) { self.monthly = Accumulator::default(); self.month = Some(month); self.reclaim[1] = Reclaim::default(); self.slopes[1].clear(); }
        self.weekly.advance(py, price, qty)?;
        self.monthly.advance(py, price, qty)?;
        let now = timestamp_ms as f64 / 1000.0;
        let round = py.import("builtins")?.getattr("round")?;
        for (index, acc) in [&self.weekly, &self.monthly].into_iter().enumerate() {
            if let Some(vwap) = acc.vwap {
                let var = if acc.volume > 0.0 { acc.m2 / acc.volume } else { 0.0 };
                let sd: f64 = if var > 0.0 { round.call1((python_pow(py, var, 0.5)?, 2))?.extract()? } else { 0.0 };
                let diff = price - vwap;
                let distances = [diff.abs(), (diff-sd).abs(), (diff+sd).abs(), (diff-2.0*sd).abs(), (diff+2.0*sd).abs()];
                for (i, distance) in distances.into_iter().enumerate() {
                    if (i == 0 || sd > 0.0) && distance <= 5.0 && now - self.taps[index][i] >= 300.0 { self.taps[index][i] = now; }
                }
                self.reclaim[index].update(price, vwap, now, 300.0);
                let bucket = (now / 3600.0).floor() as i64;
                let slope = &mut self.slopes[index];
                if slope.last().is_none_or(|x| x.0 != bucket) {
                    slope.push((bucket, vwap));
                    if slope.len() > 4 { slope.remove(0); }
                }
            }
        }
        Ok(())
    }
}

pub(crate) fn west_step(mu: f64, m2: f64, weight: f64, price: f64, qty: f64) -> (f64, f64) {
    let next_weight = weight + qty;
    if next_weight > 0.0 {
        let delta = price - mu;
        let next_mu = mu + (qty / next_weight) * delta;
        let next_m2 = m2 + qty * delta * (price - next_mu);
        (next_mu, next_m2)
    } else {
        (mu, m2)
    }
}
