//! Ordered OHLCV registry writes, matching the Python OHLCV actor.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use std::collections::VecDeque;
mod pynum;
mod price_levels;
mod aggressive;
mod vwap_multiperiod;
mod volume_profile;
mod bar_stats;
mod footprint;
mod sweep;
mod cvd;
mod delta;
mod imbalance;
mod absorption;
mod level_rejection;
mod trapped;
mod changepoint;
mod oi_signals;
mod liquidation;
mod vwap;
mod extras;
mod velocity;
mod flow_ema;
mod flow_confluence;
mod general_accumulators;
mod oi_tracker;
mod funding;
mod net_positions;
mod technical;

const TF: [(&str, i64); 5] = [("5m", 300), ("15m", 900), ("1h", 3600), ("4h", 14400), ("1D", 86400)];
type BarState = (f64, f64, f64, f64, f64, u64, i64);

fn missing_sim_time_after_borrow(py: Python<'_>, error: PyErr, prefix: &str) -> PyErr {
    if error.is_instance_of::<pyo3::exceptions::PyRuntimeError>(py) {
        if let Ok(message) = error.value(py).str().and_then(|s| Ok(s.to_str()?.to_owned())) {
            if message.starts_with(prefix) {
                return match py.import("backend_nautilus.indicators.errors")
                    .and_then(|m| m.getattr("MissingSimTimeError"))
                    .and_then(|class| class.call1((message,))) {
                        Ok(value) => PyErr::from_value(value),
                        Err(error) => error,
                    };
            }
        }
    }
    error
}

fn calendar_ms_i64(py: Python<'_>, ts_ms: i128) -> PyResult<i64> {
    match i64::try_from(ts_ms) {
        Ok(value) => Ok(value),
        Err(_) => {
            // Python's datetime rejects these values; preserve its platform-specific exception.
            let datetime = py.import("datetime")?;
            let seconds = py.import("operator")?.getattr("truediv")?.call1((ts_ms, 1000))?;
            datetime.getattr("datetime")?.call_method1("fromtimestamp", (seconds, datetime.getattr("timezone")?.getattr("utc")?))?;
            Err(pyo3::exceptions::PyOverflowError::new_err("timestamp out of range"))
        }
    }
}

// Same exact-binary-significand algorithm as the BarStats native port.
fn rounded(x: f64) -> f64 {
    if !x.is_finite() { return x; }
    let bits = x.to_bits();
    let exponent = ((bits >> 52) & 0x7ff) as u32;
    if exponent >= 1075 { return x; }
    let fraction = bits & ((1_u64 << 52) - 1);
    let (significand, shift) = if exponent == 0 { (fraction, 1074) } else { ((1_u64 << 52) | fraction, 1075 - exponent) };
    let scaled = u128::from(significand) * 10_000;
    if shift >= 128 { return 0.0_f64.copysign(x); }
    let whole = scaled >> shift;
    let remainder = scaled - (whole << shift);
    let half = 1_u128 << (shift - 1);
    let integer = whole + u128::from(remainder > half || (remainder == half && whole & 1 == 1));
    if integer <= 1_u128 << 53 { return (integer as f64 / 10_000.0).copysign(x); }
    format!("{x:.4}").parse().expect("finite float")
}

#[derive(Clone)]
struct Bar { open: f64, high: f64, low: f64, close: f64, volume: f64, count: u64, start: i64 }
impl Bar {
    fn new(price: f64, qty: f64, start: i64) -> Self { Self { open: price, high: price, low: price, close: price, volume: qty, count: 1, start } }
    fn state(&self) -> BarState { (self.open, self.high, self.low, self.close, self.volume, self.count, self.start) }
    fn from_state(s: BarState) -> Self { Self { open:s.0, high:s.1, low:s.2, close:s.3, volume:s.4, count:s.5, start:s.6 } }
    fn dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("open", self.open)?; d.set_item("high", self.high)?; d.set_item("low", self.low)?;
        d.set_item("close", self.close)?; d.set_item("volume", self.volume)?; d.set_item("trade_count", self.count)?;
        d.set_item("period_start_ms", self.start)?; Ok(d)
    }
}

#[pyclass(module = "rtb_indicator_engine")]
struct IndicatorEngine { bars: Vec<Option<Bar>>, history: Vec<VecDeque<Bar>>, price_levels: price_levels::PriceLevels, aggressive: aggressive::Aggressive, vwap_multiperiod: vwap_multiperiod::VwapMultiperiod, volume_profile: volume_profile::VolumeProfile, bar_stats: bar_stats::BarStatsCalculator, footprint: footprint::Footprint, sweep: sweep::Sweep, cvd: cvd::Cvd, delta: delta::Delta, imbalance: imbalance::Imbalance, absorption: absorption::Absorption, extras: extras::Extras, velocity: velocity::Velocity, flow_ema: flow_ema::FlowEma, level_rejection: level_rejection::LevelRejection, trapped: trapped::Trapped, flow_confluence: flow_confluence::FlowConfluence, vwap: vwap::Vwap, general_accumulators: general_accumulators::GeneralAccumulators, oi_tracker: oi_tracker::OiTracker, funding: funding::Funding, net_positions: net_positions::NetPositions, changepoint: changepoint::ChangepointSlot, oi_signals: oi_signals::OISignalsSlot, liquidation: liquidation::LiquidationSlot, technical: [technical::TechnicalSlot; 5] }
fn drain_net_positions(slf: &Py<IndicatorEngine>, py: Python<'_>, ns: i128) -> PyResult<()> {
    let ms = ns.div_euclid(1_000_000);
    loop {
        let pending = slf.borrow(py).net_positions.pending(py);
        let Some((events, index, price)) = pending else { break; };
        let events = events.bind(py);
        if index >= events.len() { break; }
        let event = events.get_item(index)?;
        let timestamp = event.get_item("timestamp")?;
        if !timestamp.rich_compare(ms, pyo3::basic::CompareOp::Le)?.is_truthy()? { break; }
        let copied = py.import("builtins")?.getattr("dict")?.call1((event,))?.cast_into::<PyDict>()?;
        copied.set_item("price", price)?;
        let row = net_positions::NetPositions::parse_row(copied.as_any())?;
        let old = slf.borrow(py).net_positions.cached(py);
        let result = slf.borrow_mut(py).net_positions.feed_recorded(py, row);
        drop(old);
        result?;
    }
    Ok(())
}

#[pymethods]
impl IndicatorEngine {
    #[new]
    fn new(py: Python<'_>) -> Self { Self { bars: vec![None; 5], history: vec![VecDeque::new(); 5], price_levels: price_levels::PriceLevels::default(), aggressive: aggressive::Aggressive::default(), vwap_multiperiod: vwap_multiperiod::VwapMultiperiod::new(), volume_profile: volume_profile::VolumeProfile::default(), bar_stats: bar_stats::BarStatsCalculator::new(py), footprint: footprint::Footprint::default(), sweep: sweep::Sweep::default(), cvd: cvd::Cvd::default(), delta: delta::Delta::default(), imbalance: imbalance::Imbalance::default(), absorption: absorption::Absorption::default(), extras: extras::Extras::default(), velocity: velocity::Velocity::default(), flow_ema: flow_ema::FlowEma::default(), level_rejection: level_rejection::LevelRejection::default(), trapped: trapped::Trapped::default(), flow_confluence: flow_confluence::FlowConfluence::default(), vwap: vwap::Vwap::default(), general_accumulators: general_accumulators::GeneralAccumulators::default(), oi_tracker: oi_tracker::OiTracker::default(), funding: funding::Funding::default(), net_positions: net_positions::NetPositions::default(), changepoint: changepoint::ChangepointSlot::default(), oi_signals: oi_signals::OISignalsSlot::default(), liquidation: liquidation::LiquidationSlot::default(), technical: std::array::from_fn(|_| technical::TechnicalSlot::default()) } }
    fn checkpoint_slot_names(&self) -> Vec<&'static str> { vec!["bars", "history", "price_levels", "aggressive", "vwap_multiperiod", "volume_profile", "bar_stats", "footprint", "sweep", "cvd", "delta", "imbalance", "extras", "velocity", "flow_ema", "absorption", "level_rejection", "trapped", "flow_confluence", "vwap", "general_accumulators", "oi_tracker", "funding", "net_positions", "changepoint", "oi_signals", "liquidation", "technical"] }
    fn key_table(&self) -> Vec<String> {
        let mut keys = Vec::new();
        for (tf, _) in TF { for suffix in ["open", "high", "low", "close", "volume", "current"] { keys.push(format!("ohlcv_{tf}_{suffix}")); } }
        keys.push("ohlcv_close".into()); keys.extend(price_levels::keys()); keys.extend(aggressive::keys()); keys.extend(vwap_multiperiod::keys()); keys
    }
    fn on_trade(&mut self, py: Python<'_>, ts_ns: i128, price: f64, qty: f64, is_buyer_maker: bool) -> PyResult<Vec<(usize, Py<PyAny>)>> {
        let _ = is_buyer_maker;
        // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
        let ts_ms = ts_ns.div_euclid(1_000_000) as i64;
        let mut writes = Vec::with_capacity(30);
        for (i, (_, seconds)) in TF.iter().enumerate() {
            let start = ts_ms.div_euclid(1000).div_euclid(*seconds) * seconds * 1000;
            match &mut self.bars[i] {
                None => self.bars[i] = Some(Bar::new(price, qty, start)),
                Some(bar) if start > bar.start => {
                    if self.history[i].len() == 100 { self.history[i].pop_front(); }
                    self.history[i].push_back(bar.clone()); self.bars[i] = Some(Bar::new(price, qty, start));
                }
                Some(bar) => { if price > bar.high { bar.high = price; } if price < bar.low { bar.low = price; } bar.close = price; bar.volume += qty; bar.count += 1; }
            }
            let b = self.bars[i].as_ref().unwrap();
            for (j, value) in [b.open, b.high, b.low, b.close, rounded(b.volume)].iter().enumerate() {
                writes.push((i * 6 + j, value.into_pyobject(py)?.into_any().unbind()));
            }
            writes.push((i * 6 + 5, b.dict(py)?.into_any().unbind()));
        }
        Ok(writes)
    }
    fn on_bar(&self, tf_code: &str, _ts_event_ns: i128, o: f64, h: f64, l: f64, c: f64, v: f64) -> PyResult<Vec<(usize, f64)>> {
        let Some(i) = TF.iter().position(|(tf, _)| *tf == tf_code) else { return Ok(Vec::new()); };
        let mut w = Vec::new();
        if c > 0.0 { w.push((30, c)); } if h > 0.0 { w.push((i*6+1, h)); }
        if l > 0.0 { w.push((i*6+2, l)); } if o > 0.0 { w.push((i*6, o)); }
        if c > 0.0 { w.push((i*6+3, c)); } if v >= 0.0 { w.push((i*6+4, v)); } Ok(w)
    }
    fn seed_price_levels(&mut self, high: [f64;6], low: [f64;6], prev_high: [f64;6], prev_low: [f64;6], start: [i64;6], complete: [bool;6]) { self.price_levels.seed(high, low, prev_high, prev_low, start, complete) }
    fn price_levels_start_trade(&mut self, py: Python<'_>, ts_ns: i128, price: f64) -> PyResult<Option<Vec<(usize, Py<PyAny>)>>> {
        if self.price_levels.begin_tick(ts_ns, price) { Ok(None) }
        else { Ok(Some(self.price_levels.tick(py, ts_ns, price, None)?)) }
    }
    fn price_levels_begin_trade(&mut self, ts_ns: i128, price: f64) -> bool { self.price_levels.begin_tick(ts_ns, price) }
    fn price_levels_on_trade(&mut self, py: Python<'_>, ts_ns: i128, price: f64, bounds: Option<([i64;6],[i64;6])>) -> PyResult<Vec<(usize, Py<PyAny>)>> { self.price_levels.tick(py, ts_ns, price, bounds) }
    fn price_levels_on_bar<'py>(&mut self, py: Python<'py>, tf: &str, ts_ns: i128, close: f64, high: f64, low: f64) -> PyResult<(Vec<(usize, Py<PyAny>)>, Bound<'py, PyDict>)> { self.price_levels.bar(py, tf, ts_ns, close, high, low) }
    fn aggressive_begin_trade(&mut self, py: Python<'_>, ts_ns: i128, price: f64, qty: f64, maker: bool) -> PyResult<bool> { self.aggressive.begin_tick(py, ts_ns, price, qty, maker) }
    fn aggressive_finish_trade(&mut self, py: Python<'_>, ts_ns: i128) -> PyResult<Vec<(usize, Py<PyAny>)>> { self.aggressive.tick(py, ts_ns) }
    fn aggressive_on_trade(&mut self, py: Python<'_>, ts_ns: i128, price: f64, qty: f64, maker: bool) -> PyResult<Vec<(usize, Py<PyAny>)>> { self.aggressive.begin_tick(py, ts_ns, price, qty, maker)?; self.aggressive.tick(py, ts_ns) }
    fn aggressive_on_bar<'py>(&mut self, py: Python<'py>, tf: &str, ts_ns: i128) -> PyResult<(Vec<(usize, Py<PyAny>)>, Bound<'py, PyDict>)> { self.aggressive.bar(py, tf, ts_ns) }
    fn seed_vwap_multiperiod(&mut self, py: Python<'_>, anchor_ms: i64, hourly: &Bound<'_, PyAny>, daily: &Bound<'_, PyAny>) -> PyResult<()> {
        self.vwap_multiperiod.seed(py, anchor_ms, hourly, daily)
    }
    fn vwap_multiperiod_on_trade(slf: &Bound<'_, Self>, py: Python<'_>, ts_ns: i128, price: f64, qty: f64) -> PyResult<Vec<(usize, Py<PyAny>)>> {
        let result = { slf.borrow_mut().vwap_multiperiod.tick(py, ts_ns, price, qty) };
        result.map_err(|error| missing_sim_time_after_borrow(py, error, "MultiPeriodVWAPCalculator.update_with_trade() requiere"))
    }
    fn vwap_multiperiod_on_bar(&mut self, py: Python<'_>, ts_ns: i128, high: f64, low: f64, close: f64, qty: f64) -> PyResult<Vec<(usize, Py<PyAny>)>> {
        self.vwap_multiperiod.bar(py, ts_ns, high, low, close, qty)
    }
    fn vwap_multiperiod_python_pow(&self, py: Python<'_>, base: f64, exponent: f64) -> PyResult<f64> {
        vwap_multiperiod::python_pow(py, base, exponent)
    }
    fn vwap_multiperiod_daily_recomputes(&self) -> u64 { self.vwap_multiperiod.daily_recomputes() }
    fn vwap_multiperiod_west_step(&self, mu: f64, m2: f64, weight: f64, price: f64, qty: f64) -> (f64, f64) {
        vwap_multiperiod::west_step(mu, m2, weight, price, qty)
    }
    fn volume_profile_update_trade<'py>(&mut self, py: Python<'py>, ts_ms: i64, price: f64, qty: f64, maker: bool) -> PyResult<Bound<'py, PyAny>> {
        self.volume_profile.update(py, ts_ms, price, qty, maker)
    }
    fn volume_profile_seed_trade_state(&mut self, profiles: Vec<Vec<(f64, f64, f64, f64)>>, starts: Vec<i64>, naked: Vec<Vec<(f64, String, String, f64)>>) -> PyResult<()> {
        self.volume_profile.seed_trade_state(profiles, starts, naked)
    }
    fn volume_profile_seed_klines(&mut self, hourly: &Bound<'_, PyList>, daily: &Bound<'_, PyList>) -> PyResult<()> {
        self.volume_profile.seed_klines(hourly, daily)
    }
    fn volume_profile_on_trade<'py>(slf: &Bound<'py, Self>, py: Python<'py>, ts_ns: i128, price: f64, qty: f64, maker: bool) -> PyResult<Bound<'py, PyAny>> {
        let result = { slf.borrow_mut().volume_profile.on_trade(py, ts_ns, price, qty, maker) };
        result.map_err(|error| missing_sim_time_after_borrow(py, error, "VolumeProfileCalculator."))
    }
    fn volume_profile_debug_state<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        self.volume_profile.debug(py)
    }
    fn bar_stats_seed(slf: &Bound<'_, Self>, oi: &Bound<'_, PyAny>) -> PyResult<()> {
        let value: Option<f64> = if oi.is_none() { None } else if oi.is_exact_instance_of::<PyFloat>() {
            Some(oi.extract()?)
        } else {
            return Err(pyo3::exceptions::PyTypeError::new_err("bar stats OI must be exact float or None"));
        };
        slf.borrow_mut().bar_stats.update_oi(value);
        Ok(())
    }
    fn bar_stats_lookup_timestamp(&self, ts_ns: i128) -> Option<i64> { self.bar_stats.lookup_timestamp(ts_ns) }
    fn bar_stats_on_trade<'py>(&mut self, py: Python<'py>, ts_ns: i128, price: f64, qty: f64, maker: bool, oi: Option<f64>) -> PyResult<Bound<'py, PyList>> { self.bar_stats.actor_trade(py, ts_ns, price, qty, maker, oi) }
    fn bar_stats_on_bar(&self) {}
    fn bar_stats_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> { self.bar_stats.state(py) }
    fn bar_stats_history<'py>(&self, py: Python<'py>, tf: &str, bars: i64) -> PyResult<Bound<'py, PyList>> { self.bar_stats.get_history(py, tf, bars) }
    fn footprint_build_profile<'py>(slf: &Bound<'py, Self>, py: Python<'py>, fp: &Bound<'py, PyAny>) -> PyResult<Option<Bound<'py, PyDict>>> {
        let invalid = || pyo3::exceptions::PyTypeError::new_err("footprint profile requires plain builtin values");
        if !fp.is_exact_instance_of::<PyDict>() { return Err(invalid()); }
        let fp = fp.cast::<PyDict>()?;
        for (price, row) in fp.iter() {
            if !(price.is_exact_instance_of::<PyInt>() || price.is_exact_instance_of::<PyFloat>()) || !row.is_exact_instance_of::<PyDict>() { return Err(invalid()); }
            for (key, value) in row.cast::<PyDict>()?.iter() {
                if !key.is_exact_instance_of::<PyString>() || !(value.is_exact_instance_of::<PyInt>() || value.is_exact_instance_of::<PyFloat>() || value.is_exact_instance_of::<PyBool>() || value.is_none()) { return Err(invalid()); }
            }
        }
        let _borrow = slf.borrow();
        footprint::build_profile(py, fp)
    }
    fn footprint_seed_calculator(&mut self, state: footprint::FootprintState) -> PyResult<()> { self.footprint.restore(state) }
    fn footprint_seed(slf: &Bound<'_, Self>, start_ms: &Bound<'_, PyAny>) -> PyResult<()> {
        if !start_ms.is_exact_instance_of::<PyInt>() { return Err(pyo3::exceptions::PyTypeError::new_err("footprint seed requires exact int")); }
        let value: i128 = start_ms.extract().map_err(|e: PyErr| if e.is_instance_of::<pyo3::exceptions::PyOverflowError>(start_ms.py()) { PyValueError::new_err("footprint seed timestamp exceeds i128") } else { e })?;
        for duration in [300_000_i128, 900_000, 3_600_000, 14_400_000, 86_400_000] {
            let start = value.div_euclid(duration).checked_mul(duration).ok_or_else(|| PyValueError::new_err("footprint seed timestamp exceeds i128"))?;
            let end = start.checked_add(duration).ok_or_else(|| PyValueError::new_err("footprint seed timestamp exceeds i128"))?;
            if footprint::roundtrip_overflows(start) || footprint::roundtrip_overflows(end) { return Err(PyValueError::new_err("footprint timestamp exceeds float precision")); }
        }
        slf.borrow_mut().footprint.seed(value); Ok(())
    }
    fn footprint_on_trade(&mut self, py: Python<'_>, ts_ns: i128, price: f64, qty: f64, maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> { self.footprint.on_trade(py, ts_ns, price, qty, maker, &mut Vec::new()) }
    fn footprint_trade_with_discards(&mut self, py: Python<'_>, ts_ns: i128, price: f64, qty: f64, maker: bool) -> PyResult<(Vec<(String, Py<PyAny>)>, Vec<(i128, String, i128, i128)>)> {
        let mut discarded = Vec::new();
        let writes = self.footprint.on_trade(py, ts_ns, price, qty, maker, &mut discarded)?;
        Ok((writes, discarded))
    }
    fn footprint_close(&mut self, py: Python<'_>, tf: &str, ts_ns: i128, close: f64) -> PyResult<(bool, Vec<(String, Py<PyAny>)>)> { self.footprint.close(py, tf, ts_ns, close) }
    fn footprint_open_next(&mut self, py: Python<'_>, tf: &str, ts_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.footprint.open_next(py, tf, ts_ns) }
    fn footprint_on_bar(&mut self, py: Python<'_>, tf: &str, ts_ns: i128, close: f64) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let (open, mut writes) = self.footprint.close(py, tf, ts_ns, close)?;
        if open { writes.extend(self.footprint.open_next(py, tf, ts_ns)?); }
        Ok(writes)
    }
    fn footprint_state(&self) -> footprint::FootprintState { self.footprint.state() }
    fn footprint_naked_len(&self, tf: &str) -> usize { self.footprint.naked_len(tf) }
    fn sweep_seed(&mut self, start_ms: i64) { self.sweep.seed(start_ms); }
    fn sweep_on_trade(&mut self, py: Python<'_>, ts_ns: i128, price: f64, qty: f64, maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> { self.sweep.on_trade(py, ts_ns, price, qty, maker) }
    fn sweep_on_bar(&mut self, py: Python<'_>, tf: &str, ts_ns: i128, close: f64) -> PyResult<Vec<(String, Py<PyAny>)>> { self.sweep.on_bar(py, tf, ts_ns, close) }
    fn sweep_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.sweep.snapshot(py) }
    fn cvd_seed(&mut self, tf: &str, klines: &Bound<'_, PyAny>) -> PyResult<()> {
        let i = TF.iter().position(|(name, _)| *name == tf).ok_or_else(|| PyValueError::new_err("invalid cvd timeframe"))?;
        self.cvd.seed(i, klines)
    }
    fn cvd_on_trade(&mut self, py: Python<'_>, ts_ms: i128, price: f64, size: f64, is_buyer_maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> { self.cvd.on_trade(calendar_ms_i64(py, ts_ms)?, price, size, is_buyer_maker); Ok(Vec::new()) }
    #[pyo3(signature = (tf, ts_event_ns, ts_init_ns, regular=None, hidden=None))]
    fn cvd_on_bar(&mut self, py: Python<'_>, tf: &str, ts_event_ns: i128, ts_init_ns: i128, regular: Option<Vec<Option<String>>>, hidden: Option<Vec<Option<String>>>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let i = TF.iter().position(|(name, _)| *name == tf).ok_or_else(|| PyValueError::new_err("invalid cvd timeframe"))?;
        self.cvd.on_bar(py, i, ts_event_ns, ts_init_ns, regular, hidden)
    }
    // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
    fn cvd_reset_timer(&mut self, group: &str, ts_ns: i128) -> PyResult<()> { self.cvd.reset_timer(group, ts_ns.div_euclid(86_400_000_000_000) as i64) }
    fn cvd_confluence(&self, regular: Vec<Option<String>>, hidden: Vec<Option<String>>) -> PyResult<(bool, bool)> {
        if regular.len() != 3 || hidden.len() != 3 { return Err(PyValueError::new_err("invalid cvd confluence inputs")); }
        let count = |direction: &str| (0..3).filter(|&i| regular[i].as_deref() == Some(direction) || hidden[i].as_deref() == Some(direction)).count() >= 2;
        Ok((count("BULLISH"), count("BEARISH")))
    }
    fn cvd_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, (tf, _)) in TF.iter().enumerate() { result.set_item(tf, self.cvd.indicators(py, i)?)?; }
        Ok(result)
    }
    fn delta_seed(&mut self, tf: &str, klines: &Bound<'_, PyAny>) -> PyResult<()> {
        let i = TF.iter().position(|(name, _)| *name == tf).ok_or_else(|| PyValueError::new_err("invalid delta timeframe"))?;
        self.delta.seed(i, klines)
    }
    fn delta_on_trade(&mut self, py: Python<'_>, ts_ms: i128, _price: f64, size: f64, is_buyer_maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> { self.delta.on_trade(py, calendar_ms_i64(py, ts_ms)?, size, is_buyer_maker) }
    fn delta_on_bar(&mut self, py: Python<'_>, tf: &str, ts_event_ns: i128, ts_init_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let i = TF.iter().position(|(name, _)| *name == tf).ok_or_else(|| PyValueError::new_err("invalid delta timeframe"))?;
        self.delta.on_bar(py, i, ts_event_ns, ts_init_ns)
    }
    // For u64 nanosecond timestamps, milliseconds (and days) are < 2**63.
    fn delta_reset_timer(&mut self, ts_ns: i128) { self.delta.reset_timer(ts_ns.div_euclid(86_400_000_000_000) as i64); }
    fn delta_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, (tf, _)) in TF.iter().enumerate() { result.set_item(tf, self.delta.indicators(py, i)?)?; }
        Ok(result)
    }
    fn imbalance_seed(&mut self, trades: &Bound<'_, PyAny>, replay_start_ms: &Bound<'_, PyAny>, timeframes: Vec<String>) -> PyResult<Vec<(String, Py<PyAny>)>> { self.imbalance.seed(trades, replay_start_ms, timeframes) }
    fn imbalance_on_trade(&mut self, py: Python<'_>, ts_ms: i128, price: f64, size: f64, is_buyer_maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> { self.imbalance.on_trade(py, ts_ms, price, size, is_buyer_maker) }
    fn imbalance_on_bar(&mut self, py: Python<'_>, tf: &str, ts_event_ns: i128, ts_init_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.imbalance.on_bar(py, tf, ts_event_ns, ts_init_ns) }
    fn imbalance_current_indicators<'py>(&self, py: Python<'py>, tf: &str) -> PyResult<Bound<'py, PyDict>> {
        let i = TF.iter().position(|(name, _)| *name == tf).ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(tf.to_owned()))?;
        self.imbalance.current_indicators(py, i)
    }
    fn imbalance_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, (tf, _)) in TF.iter().enumerate() { result.set_item(tf, self.imbalance.indicators(py, i)?)?; }
        Ok(result)
    }
    fn absorption_seed(&mut self, tf: &str, klines: &Bound<'_, PyAny>, replay_start_ms: &Bound<'_, PyAny>) -> PyResult<()> { self.absorption.seed(tf, klines, replay_start_ms) }
    fn absorption_on_trade(&mut self, py: Python<'_>, ts_ms: i128, price: f64, size: f64, is_buyer_maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> { self.absorption.on_trade(py, ts_ms, price, size, is_buyer_maker) }
    fn absorption_on_bar(&mut self, py: Python<'_>, tf: &str, ts_event_ns: i128, ts_init_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.absorption.on_bar(py, tf, ts_event_ns, ts_init_ns) }
    fn absorption_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, (tf, _)) in TF.iter().enumerate() { result.set_item(tf, self.absorption.indicators(py, i)?)?; }
        Ok(result)
    }
    fn liquidation_seed(&mut self, py: Python<'_>, events: Vec<(f64, f64, i64, String)>) -> PyResult<(Vec<(String, Py<PyAny>)>, (bool, bool))> {
        let mut warnings = (false, false);
        let has_data = !events.is_empty();
        for (quantity, price, ts_ms, side) in events {
            let next = self.liquidation.add(quantity, price, ts_ms, &side);
            warnings.0 |= next.0;
            warnings.1 |= next.1;
        }
        self.liquidation.actor_has_data = has_data;
        let values = if has_data { self.liquidation.state(py, None)? } else { liquidation::LiquidationSlot::none_snapshot(py)? };
        Ok((values.iter().map(|(key,value)| (key.extract::<String>().unwrap(), value.unbind())).collect(), warnings))
    }
    fn liquidation_on_trade(&mut self, py: Python<'_>, ts_ns: i128, events: Vec<(f64, f64, i64, String)>) -> PyResult<(Vec<(String, Py<PyAny>)>, (bool, bool))> {
        let mut warnings = (false, false);
        for (quantity, price, ts_ms, side) in events {
            let next = self.liquidation.add(quantity, price, ts_ms, &side);
            warnings.0 |= next.0; warnings.1 |= next.1;
            self.liquidation.actor_has_data = true;
        }
        let ms = ts_ns.div_euclid(1_000_000);
        if !self.liquidation.actor_has_data || ms - self.liquidation.last_publish_ms < 250 { return Ok((Vec::new(), warnings)); }
        self.liquidation.last_publish_ms = ms;
        let values = self.liquidation.state(py, Some(ms as f64 / 1000.0))?;
        Ok((values.iter().map(|(key,value)| (key.extract::<String>().unwrap(), value.unbind())).collect(), warnings))
    }
    fn liquidation_on_bar(&mut self, py: Python<'_>, tf: &str, ts_ns: i128, open: f64, close: f64, due: Vec<(f64, f64, i64, String)>) -> PyResult<(Vec<(String, Py<PyAny>)>, (bool, bool))> {
        let mut warnings = (false, false);
        if !["5m", "15m", "1h", "4h", "1D"].contains(&tf) { return Ok((Vec::new(), warnings)); }
        for (quantity, price, ts_ms, side) in due {
            let next = self.liquidation.add(quantity, price, ts_ms, &side);
            warnings.0 |= next.0; warnings.1 |= next.1;
            self.liquidation.actor_has_data = true;
        }
        if !self.liquidation.actor_has_data { return Ok((Vec::new(), warnings)); }
        self.liquidation.close_period(tf, open, close);
        let ms = ts_ns.div_euclid(1_000_000);
        let values = self.liquidation.state(py, Some(ms as f64 / 1000.0))?;
        self.liquidation.last_publish_ms = ms;
        Ok((values.iter().map(|(key,value)| (key.extract::<String>().unwrap(), value.unbind())).collect(), warnings))
    }
    fn liquidation_state<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        if self.liquidation.actor_has_data { self.liquidation.state(py, None) } else { liquidation::LiquidationSlot::none_snapshot(py) }
    }
    fn liquidation_inject_live(&mut self, py: Python<'_>, ev: (f64, f64, i64, String)) -> PyResult<(Vec<(String, Py<PyAny>)>, (bool, bool))> {
        let warnings = self.liquidation.add(ev.0, ev.1, ev.2, &ev.3);
        self.liquidation.actor_has_data = true;
        let values = self.liquidation.state(py, None)?;
        Ok((values.iter().map(|(key,value)| (key.extract::<String>().unwrap(), value.unbind())).collect(), warnings))
    }
    fn technical_on_bar(&mut self, tf: &str, _ts_event: u64, _ts_init: u64, _open: f64, high: f64, low: f64, close: f64, _volume: f64) -> Vec<(String, Option<f64>)> {
        let Some(i) = TF.iter().position(|(name, _)| *name == tf) else { return Vec::new(); };
        self.technical[i].update(high, low, close);
        self.technical[i].writes(tf)
    }
    fn technical_state<'py>(&self, py: Python<'py>, tf: &str) -> PyResult<Bound<'py, PyDict>> {
        match TF.iter().position(|(name, _)| *name == tf) {
            Some(i) => self.technical[i].state(py, tf),
            None => Ok(PyDict::new(py)),
        }
    }
    fn technical_seed(&self) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    #[pyo3(signature = (ts_ns, price, size))]
    fn technical_on_trade(&self, ts_ns: u64, price: f64, size: f64) -> Vec<(String, Py<PyAny>)> {
        let _ = (ts_ns, price, size);
        Vec::new()
    }
    fn oi_signals_seed(&mut self) -> Vec<(String, Py<PyAny>)> { self.oi_signals.seed(); Vec::new() }
    fn oi_signals_on_trade(&self, _ts_ns: i128, _price: f64, _size: f64) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    fn oi_signals_on_bar(&mut self, py: Python<'_>, tf: &str, _ts_ns: i128, oi: Option<f64>, delta: f64, open: f64, close: f64) -> PyResult<Vec<(String, Py<PyAny>)>> { self.oi_signals.on_bar(py, tf, oi, delta, open, close) }
    fn oi_signals_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.oi_signals.snapshot(py) }
    fn changepoint_seed(&mut self) -> Vec<(String, Py<PyAny>)> { self.changepoint.seed(); Vec::new() }
    fn changepoint_on_trade(&self, _ts_ns: i128, _price: f64, _size: f64) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    fn changepoint_on_bar(&mut self, py: Python<'_>, tf: &str, ts_ns: i128, delta: f64) -> PyResult<Vec<(String, Py<PyAny>)>> { self.changepoint.on_bar(py, tf, ts_ns, delta) }
    fn changepoint_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.changepoint.snapshot(py) }
    fn trapped_seed(&mut self) { self.trapped.seed(); }
    fn trapped_on_trade(&mut self, _ts_ms: i128, price: f64, size: f64, is_buyer_maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> {
        self.trapped.on_trade(price, size, is_buyer_maker)?;
        Ok(Vec::new())
    }
    fn trapped_on_bar(&mut self, py: Python<'_>, tf: &str, ts_event_ns: i128, ts_init_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.trapped.on_bar(py, tf, ts_event_ns, ts_init_ns) }
    fn trapped_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, (tf, _)) in TF.iter().enumerate() { result.set_item(tf, self.trapped.indicators(py, i)?)?; }
        Ok(result)
    }
    fn level_rejection_seed(&mut self) { self.level_rejection.seed(); }
    fn level_rejection_set_levels(&mut self, levels: Vec<(f64, String)>) { self.level_rejection.set_levels(levels); }
    fn level_rejection_set_vwap(&mut self, price: f64) { self.level_rejection.set_vwap(price); }
    fn level_rejection_has_price(&self) -> bool { self.level_rejection.has_price() }
    fn level_rejection_finish_bar(&mut self, py: Python<'_>, ts_event_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.level_rejection.finish_bar(py, ts_event_ns) }
    fn level_rejection_on_trade(&mut self, py: Python<'_>, ts_event_ns: i128, price: f64, size: f64, is_buyer_maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> { self.level_rejection.on_trade(py, ts_event_ns, price, size, is_buyer_maker) }
    fn level_rejection_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.level_rejection.indicators(py) }
    fn extras_seed(&mut self) { self.extras.seed(); }
    fn extras_on_trade(&mut self, py: Python<'_>, ts_event_ns: i128, ts_init_ns: i128, price: f64, size: f64, is_buyer_maker: bool) -> PyResult<Vec<(String, Py<PyAny>)>> { self.extras.on_trade(py, ts_event_ns, ts_init_ns, price, size, is_buyer_maker) }
    fn extras_velocity_begin(slf: &Bound<'_, Self>, py: Python<'_>, event: i128, init: i128, price: f64, size: f64, maker: bool, tick: &Bound<'_, PyAny>) -> PyResult<(bool, Vec<(String, Py<PyAny>)>)> {
        let effects = slf.borrow_mut().extras.on_trade(py, event, init, price, size, maker)?;
        if !effects.is_empty() { return Ok((true, effects)); }
        // Attribute access may execute Python and must occur after dropping the engine borrow.
        let ts: i128 = tick.getattr("ts_event")?.extract()?;
        let effects = slf.borrow_mut().velocity.on_trade(py, ts)?;
        Ok((false, effects))
    }
    fn extras_velocity_finish(&mut self, py: Python<'_>, ts: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.velocity.on_trade(py, ts) }
    fn extras_on_bar(&mut self, py: Python<'_>, tf: &str, ts_event_ns: i128, ts_init_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.extras.on_bar(py, tf, ts_event_ns, ts_init_ns) }
    fn extras_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.extras.indicators(py) }
    fn velocity_seed(&mut self) -> Vec<(String, Py<PyAny>)> { self.velocity.seed() }
    fn velocity_on_trade(&mut self, py: Python<'_>, ts_event_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.velocity.on_trade(py, ts_event_ns) }
    fn velocity_on_bar(&mut self, tf: &str, ts_event_ns: i128, ts_init_ns: i128) -> Vec<(String, Py<PyAny>)> { self.velocity.on_bar(tf, ts_event_ns, ts_init_ns) }
    fn velocity_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.velocity.snapshot(py) }
    fn flow_confluence_seed(&mut self) -> Vec<(String, Py<PyAny>)> { self.flow_confluence.seed(); Vec::new() }
    fn flow_confluence_emit(&self, py: Python<'_>, long: i64, short: i64, signal: &str) -> PyResult<Vec<(String, Py<PyAny>)>> {
        Ok(vec![("flow_confluence_long".into(), long.into_pyobject(py)?.into_any().unbind()), ("flow_confluence_short".into(), short.into_pyobject(py)?.into_any().unbind()), ("flow_confluence_signal".into(), signal.into_pyobject(py)?.into_any().unbind())])
    }
    fn flow_confluence_on_trade(&self, _ts_ns: i128, _price: f64, _size: f64, _is_buyer_maker: bool) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    fn flow_confluence_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.flow_confluence.snapshot(py) }
    fn flow_ema_seed(&mut self) {}
    fn flow_ema_on_trade(&self, _ts_event_ns: i128, _price: f64, _size: f64, _is_buyer_maker: bool) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    fn flow_ema_on_bar(&self, _tf: &str, _ts_event_ns: i128, _ts_init_ns: i128) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    fn flow_ema_on_data(&mut self, py: Python<'_>, tf: &Bound<'_, PyAny>, indicators: &Bound<'_, PyAny>, _ts_event_ns: i128, _ts_init_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.flow_ema.on_data(py, tf, indicators) }
    fn flow_ema_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.flow_ema.snapshot(py) }
    fn vwap_seed(&mut self, klines: Vec<std::collections::HashMap<String, f64>>) -> PyResult<Vec<(String, Py<PyAny>)>> { self.vwap.seed(klines)?; Ok(Vec::new()) }
    fn vwap_on_trade(&mut self, py: Python<'_>, ts_ms: i128, price: f64, size: f64, seller: bool) -> PyResult<Vec<(String, Py<PyAny>)>> {
        self.vwap.on_trade(py, calendar_ms_i64(py, ts_ms)?, price, size, seller)
    }
    fn vwap_on_bar(&mut self, py: Python<'_>, tf: &str, ts_event_ns: i128, ts_init_ns: i128, open: f64, high: f64, low: f64, close: f64, volume: f64) -> PyResult<Vec<(String, Py<PyAny>)>> { self.vwap.on_bar(py, tf, ts_event_ns, ts_init_ns, open, high, low, close, volume) }
    fn vwap_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { let out = PyDict::new(py); for (key, value) in self.vwap.indicators(py)? { out.set_item(key, value)?; } Ok(out) }
    fn general_accumulators_seed(&mut self, py: Python<'_>, tf: &str, volume_rows: Vec<std::collections::HashMap<String, f64>>, count_rows: &Bound<'_, PyAny>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        // Counts exceeding u64 cannot occur in a realizable tick stream; reject before mutation.
        let rows = count_rows.extract::<Vec<std::collections::HashMap<String, u64>>>().map_err(|e| if e.is_instance_of::<pyo3::exceptions::PyOverflowError>(py) { PyValueError::new_err("general_accumulators count exceeds u64") } else { e })?;
        if rows.iter().any(|row| row.get("num_trades").is_some_and(|&count| count > (1_u64 << 53))) { return Err(PyValueError::new_err("general_accumulators count exceeds float precision")); }
        self.general_accumulators.seed(py, tf, volume_rows, rows)
    }
    fn general_accumulators_on_trade(&mut self, _ts_ns: i128, _price: f64, _size: f64, _seller: bool) -> PyResult<Vec<(String, Py<PyAny>)>> { self.general_accumulators.on_trade()?; Ok(Vec::new()) }
    fn general_accumulators_on_bar(&mut self, py: Python<'_>, tf: &str, ts_event_ns: i128, ts_init_ns: i128, volume: f64) -> PyResult<Vec<(String, Py<PyAny>)>> { self.general_accumulators.on_bar(py, tf, ts_event_ns, ts_init_ns, volume) }
    fn general_accumulators_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.general_accumulators.snapshot(py) }
    fn oi_tracker_seed(&mut self, date_from_ms: u64, lookup_map: std::collections::HashMap<u64, f64>) -> PyResult<Vec<(String, Py<PyAny>)>> { self.oi_tracker.seed(date_from_ms, lookup_map)?; Ok(Vec::new()) }
    fn oi_tracker_on_trade(&mut self, py: Python<'_>, ts_ms: u64, price: f64, oi_or_none: Option<f64>) -> PyResult<Vec<(String, Py<PyAny>)>> { self.oi_tracker.on_trade(py, ts_ms, price, oi_or_none) }
    fn oi_tracker_begin_trade(&mut self, ts_ms: u64, price: f64) -> bool { self.oi_tracker.begin_trade(ts_ms, price) }
    fn oi_tracker_begin_trade_period(&mut self, ts_ms: u64, price: f64) -> Option<(i128, bool)> {
        if self.oi_tracker.begin_trade(ts_ms, price) { Some(self.oi_tracker.period_warning()) } else { None }
    }
    fn oi_tracker_finish_trade(&mut self, py: Python<'_>, ts_ms: u64, oi: Option<f64>) -> PyResult<Vec<(String, Py<PyAny>)>> { self.oi_tracker.finish_trade(py, ts_ms, oi) }
    fn oi_tracker_inject_live(&mut self, py: Python<'_>, oi: f64, ts_ms: f64) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let period = (ts_ms as i128).div_euclid(300_000) * 300_000;
        if !self.oi_tracker.claim_live(period) { return Ok(Vec::new()); }
        self.oi_tracker.sample(oi, ts_ms)?;
        self.oi_tracker.compute_indicators(py, oi, ts_ms)
    }
    fn oi_tracker_claim_period(&mut self, period: i128) -> bool { self.oi_tracker.claim_live(period) }
    fn oi_tracker_push_short(&mut self, oi: f64, ts: f64) { self.oi_tracker.push_short(oi, ts); }
    fn oi_tracker_push_price(&mut self, ts: f64) { self.oi_tracker.push_price(ts); }
    fn oi_tracker_push_long(&mut self, oi: f64, ts: f64) { self.oi_tracker.push_long(oi, ts); }
    fn oi_tracker_set_long_ts(&mut self, ts: f64) { self.oi_tracker.set_long_ts(ts); }
    fn oi_tracker_push_week(&mut self, oi: f64, ts: f64) { self.oi_tracker.push_week(oi, ts); }
    fn oi_tracker_compute(&self, py: Python<'_>, oi: f64, ts: f64) -> PyResult<Vec<(String, Py<PyAny>)>> { self.oi_tracker.compute_indicators(py, oi, ts) }
    fn oi_tracker_period_warning(&self) -> (i128, bool) { self.oi_tracker.period_warning() }
    fn oi_tracker_state(&self) -> oi_tracker::OiState { self.oi_tracker.state() }
    fn funding_seed(slf: &Bound<'_, Self>, py: Python<'_>, events: &Bound<'_, PyAny>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let events = events.cast::<PyList>()?;
        if events.is_empty() {
            slf.borrow_mut().funding.set_has_data(false);
            return Ok(funding::Funding::writes(funding::Funding::default().none_snapshot(py)?));
        }
        let builtins = py.import("builtins")?;
        for ev in events {
            let get = ev.getattr("get")?;
            let rate: f64 = builtins.getattr("float")?.call1((get.call1(("funding_rate", 0.0))?,))?.extract()?;
            let next = builtins.getattr("int")?.call1((get.call1(("next_funding_time", 0))?,))?.str()?.to_str()?.to_owned();
            let value = get.call1(("timestamp",))?;
            let ts = if value.is_truthy()? {
                builtins.getattr("float")?.call1((value,))?.extract()?
            } else {
                let (last_ts, last_next) = slf.borrow().funding.fallback();
                if last_ts != 0.0 { last_ts } else { builtins.getattr("float")?.call1((builtins.getattr("int")?.call1((last_next,))?,))?.extract()? }
            };
            let cached = slf.borrow_mut().funding.seed_row(rate, next, ts);
            let indicators = funding::Funding::indicators(py, &cached)?;
            let old = slf.borrow_mut().funding.set_cached(indicators.unbind());
            drop(old);
        }
        slf.borrow_mut().funding.set_has_data(true);
        let snapshot = slf.borrow().funding.snapshot(py)?;
        Ok(funding::Funding::writes(snapshot))
    }
    fn funding_on_trade(&mut self, py: Python<'_>, ts_event_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.funding.trade(py, ts_event_ns) }
    fn funding_on_bar(&mut self, py: Python<'_>, tf: &str, ts_event_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.funding.bar(py, tf, ts_event_ns) }
    fn funding_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.funding.snapshot(py) }
    fn net_positions_seed(slf: Py<Self>, py: Python<'_>, events: &Bound<'_, PyList>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        net_positions::validate_pending_precision(events)?;
        Ok(slf.borrow_mut(py).net_positions.seed(events.clone().unbind()))
    }
    fn net_positions_on_trade(slf: Py<Self>, py: Python<'_>, ts_event_ns: i128, price: f64, _size: f64) -> PyResult<Vec<(String, Py<PyAny>)>> {
        slf.borrow_mut(py).net_positions.set_price(price);
        drain_net_positions(&slf, py, ts_event_ns)?;
        slf.borrow_mut(py).net_positions.trade(py, ts_event_ns, price)
    }
    fn net_positions_on_bar(slf: Py<Self>, py: Python<'_>, tf: &str, ts_event_ns: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        if tf == "1h" { drain_net_positions(&slf, py, ts_event_ns)?; }
        slf.borrow_mut(py).net_positions.bar(py, tf, ts_event_ns)
    }
    fn net_positions_on_data(slf: Py<Self>, py: Python<'_>, event: &Bound<'_, PyAny>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let row = net_positions::NetPositions::parse_row(event)?;
        let old = slf.borrow(py).net_positions.cached(py);
        let result = slf.borrow_mut(py).net_positions.data(py, row);
        drop(old);
        result
    }
    fn net_positions_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.net_positions.snapshot(py) }
    fn history_lengths(&self) -> Vec<usize> {
        self.history.iter().map(VecDeque::len).collect()
    }
    fn get_history<'py>(&self, py: Python<'py>, tf: &str) -> PyResult<Vec<Bound<'py, PyDict>>> {
        match TF.iter().position(|(name, _)| *name == tf) { Some(i) => self.history[i].iter().map(|b| b.dict(py)).collect(), None => Ok(Vec::new()) }
    }
    fn on_period_close<'py>(&self, py: Python<'py>, tf: &str) -> PyResult<Option<Bound<'py, PyDict>>> {
        match TF.iter().position(|(name, _)| *name == tf) { Some(i) => self.history[i].back().map(|b| b.dict(py)).transpose(), None => Ok(None) }
    }
    fn __getstate__<'py>(slf: &Bound<'py, Self>, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let this = slf.borrow();
        let self_ = &*this;
        let bars: Vec<Option<BarState>> = self_.bars.iter().map(|b| b.as_ref().map(Bar::state)).collect();
        let hist: Vec<Vec<BarState>> = self_.history.iter().map(|h| h.iter().map(Bar::state).collect()).collect();
        let base = (bars, hist, self_.price_levels.state(), self_.aggressive.state(), self_.vwap_multiperiod.state(), self_.volume_profile.state(py)?, self_.bar_stats.state(py)?, self_.footprint.state(), self_.sweep.state(), self_.cvd.state(), self_.delta.state(), self_.imbalance.state()).into_pyobject(py)?;
        let mut slots: Vec<Bound<'_, PyAny>> = base.iter().collect();
        slots.push(self_.extras.state().into_pyobject(py)?.into_any());
        slots.push(self_.velocity.state().into_pyobject(py)?.into_any());
        slots.push(self_.flow_ema.state(py)?.into_any());
        slots.push(self_.absorption.state().into_pyobject(py)?.into_any());
        slots.push(self_.level_rejection.state().into_pyobject(py)?.into_any());
        slots.push(self_.trapped.state().into_pyobject(py)?.into_any());
        slots.push(self_.flow_confluence.state().into_pyobject(py)?.into_any());
        slots.push(self_.vwap.state().into_pyobject(py)?.into_any());
        slots.push(self_.general_accumulators.state().into_pyobject(py)?.into_any());
        slots.push(self_.oi_tracker.state().into_pyobject(py)?.into_any());
        let mut funding = self_.funding.state();
        let funding_cached = self_.funding.cached(py);
        let net = self_.net_positions.state(py);
        let net_cached = self_.net_positions.cached(py);
        let changepoint = self_.changepoint.state();
        let oi_signals = self_.oi_signals.state();
        let liquidation = self_.liquidation.checkpoint(py)?;
        let technical = PyList::new(py, self_.technical.iter().map(|slot| slot.checkpoint(py)).collect::<PyResult<Vec<_>>>()?)?;
        drop(this);
        funding.7 = match funding_cached {
            Some(value) => Some(py.import("pickle")?.call_method1("dumps", (value,))?.cast::<PyBytes>()?.as_bytes().to_vec()),
            None => None,
        };
        slots.push(funding.into_pyobject(py)?.into_any());
        let net_state = net.into_pyobject(py)?;
        let mut net_items: Vec<Bound<'_, PyAny>> = net_state.iter().collect();
        net_items.push(net_cached.into_pyobject(py)?.into_any());
        slots.push(PyTuple::new(py, net_items)?.into_any());
        slots.push(changepoint.into_pyobject(py)?.into_any());
        slots.push(oi_signals.into_pyobject(py)?.into_any());
        slots.push(liquidation.into_pyobject(py)?.into_any());
        slots.push(technical.into_any());
        let state = PyTuple::new(py, slots)?;
        Ok(py.import("pickle")?.call_method1("dumps", (state,))?.cast_into::<PyBytes>()?)
    }
    fn __setstate__(slf: &Bound<'_, Self>, py: Python<'_>, data: &Bound<'_, PyBytes>) -> PyResult<()> {
        // Decode and validate without holding an engine borrow: pickle input
        // must never execute reducers or produce non-builtin objects.
        let state = py.import("backend_nautilus.native.engine_native")?.getattr("_safe_load_checkpoint")?.call1((data,))?
            .cast_into::<PyTuple>().map_err(|_| PyValueError::new_err("invalid engine state"))?;
        if state.len() != 28 { return Err(PyValueError::new_err("invalid engine state")); }
        let technical_item = state.get_item(27)?;
        if !technical_item.is_exact_instance_of::<PyList>() { return Err(PyValueError::new_err("invalid technical state")); }
        let technical_list = technical_item.cast::<PyList>().map_err(|_| PyValueError::new_err("invalid technical state"))?;
        if technical_list.len() != 5 { return Err(PyValueError::new_err("invalid technical state")); }
        let technical: [technical::TechnicalSlot; 5] = technical_list.iter()
            .map(|item| technical::TechnicalSlot::from_checkpoint(&item))
            .collect::<PyResult<Vec<_>>>()?.try_into().map_err(|_| PyValueError::new_err("invalid technical state"))?;
        let liquidation = liquidation::decode_slot(&state.get_item(26)?).map_err(|_| PyValueError::new_err("invalid liquidation state"))?;
        let oi_signals: oi_signals::OISignalsState = state.get_item(25)?.extract().map_err(|_| PyValueError::new_err("invalid oi_signals state"))?;
        let changepoint: changepoint::ChangepointState = state.get_item(24)?.extract().map_err(|_| PyValueError::new_err("invalid changepoint state"))?;
        let net_item = state.get_item(23)?.cast_into::<PyTuple>().map_err(|_| PyValueError::new_err("invalid net_positions state"))?;
        if net_item.len() != 12 { return Err(PyValueError::new_err("invalid net_positions state")); }
        let net_base = PyTuple::new(py, net_item.iter().take(11))?;
        let net_positions: net_positions::NetPositionsState = net_base.extract().map_err(|_| PyValueError::new_err("invalid net_positions state"))?;
        let net_cached: Option<Py<PyDict>> = net_item.get_item(11)?.extract().map_err(|_| PyValueError::new_err("invalid net_positions state"))?;
        let funding: funding::FundingState = state.get_item(22)?.extract().map_err(|_| PyValueError::new_err("invalid funding state"))?;
        let oi_tracker: oi_tracker::OiState = state.get_item(21)?.extract().map_err(|_| PyValueError::new_err("invalid oi_tracker state"))?;
        let general: general_accumulators::GeneralState = state.get_item(20)?.extract::<general_accumulators::GeneralState>().map_err(|e| if e.is_instance_of::<pyo3::exceptions::PyOverflowError>(py) { PyValueError::new_err("general_accumulators count exceeds u64") } else { PyValueError::new_err("invalid general_accumulators state") })?;
        let vwap_state: vwap::VwapState = state.get_item(19)?.extract().map_err(|_| PyValueError::new_err("invalid vwap state"))?;
        let flow_confluence: Vec<bool> = state.get_item(18)?.extract().map_err(|_| PyValueError::new_err("invalid flow_confluence state"))?;
        if flow_confluence.len() != 5 { return Err(PyValueError::new_err("invalid flow_confluence state")); }
        let trapped: trapped::TrappedState = state.get_item(17)?.extract().map_err(|_| PyValueError::new_err("invalid trapped state"))?;
        let level_rejection: level_rejection::LevelRejectionState = state.get_item(16)?.extract().map_err(|_| PyValueError::new_err("invalid level_rejection state"))?;
        let absorption_item = state.get_item(15)?;
        let absorption: absorption::AbsorptionState = match absorption_item.extract() {
            Ok(value) => value,
            Err(_) => {
                let (buffers, history, last, seeded): (Vec<(f64, f64, f64, f64, bool)>, Vec<Vec<(f64, f64, f64, f64, f64, Option<f64>, Option<f64>, bool, bool)>>, i128, Vec<bool>) = absorption_item.extract().map_err(|_| PyValueError::new_err("invalid absorption state"))?;
                (buffers, history, last, seeded, Vec::new())
            }
        };
        let flow_ema = state.get_item(14)?.cast_into::<PyList>().map_err(|_| PyValueError::new_err("invalid flow_ema state"))?;
        if flow_ema.len() != 5 { return Err(PyValueError::new_err("invalid flow_ema state")); }
        let velocity: velocity::VelocityState = state.get_item(13)?.extract().map_err(|_| PyValueError::new_err("invalid velocity state"))?;
        let extras: extras::ExtrasState = state.get_item(12)?.extract().map_err(|_| PyValueError::new_err("invalid extras state"))?;
        let base = PyTuple::new(py, state.iter().take(12))?;
        let (bars, hist, levels, aggressive, vwap, vp, bar_stats, footprint, sweep, cvd, delta, imbalance): (Vec<Option<BarState>>, Vec<Vec<BarState>>, price_levels::LevelState, aggressive::AggState, vwap_multiperiod::VwapState, Py<PyAny>, Py<PyTuple>, footprint::FootprintState, sweep::SweepState, cvd::CvdState, Py<PyAny>, Py<PyAny>) = base.extract()?;
        let delta: delta::DeltaState = delta.extract(py).map_err(|_| PyValueError::new_err("invalid delta state"))?;
        let imbalance: imbalance::ImbalanceState = imbalance.extract(py).map_err(|_| PyValueError::new_err("invalid imbalance state"))?;
        if bars.len() != 5 || hist.len() != 5 || hist.iter().any(|h| h.len() > 100) { return Err(PyValueError::new_err("invalid engine state")); }
        // Restore into a detached engine: a later slot may still reject its state.
        let mut candidate = Self::new(py);
        candidate.bars = bars.into_iter().map(|b| b.map(Bar::from_state)).collect();
        candidate.history = hist.into_iter().map(|h| h.into_iter().map(Bar::from_state).collect()).collect(); candidate.price_levels.restore(levels)?; candidate.aggressive.restore(aggressive)?; candidate.vwap_multiperiod.restore(py, vwap)?; candidate.volume_profile.restore(vp.bind(py))?; candidate.bar_stats.restore(py, bar_stats.bind(py))?; candidate.footprint.restore(footprint)?; candidate.sweep.restore(sweep)?; candidate.cvd.restore(cvd)?; candidate.delta.restore(delta)?; candidate.imbalance.restore(imbalance)?; candidate.extras.restore(extras)?; candidate.velocity.restore(velocity)?; candidate.flow_ema.restore(&flow_ema)?; candidate.absorption.restore(absorption)?; candidate.level_rejection.restore(level_rejection)?; candidate.trapped.restore(trapped)?; candidate.flow_confluence.restore(flow_confluence)?; candidate.vwap.restore(vwap_state)?; candidate.general_accumulators.restore(general)?; candidate.oi_tracker.restore(oi_tracker)?; candidate.funding.restore(py, funding)?; candidate.net_positions.restore(py, net_positions, net_cached)?;
        candidate.changepoint.restore(changepoint)?;
        candidate.oi_signals.restore(oi_signals)?;
        candidate.liquidation = liquidation;
        candidate.technical = technical;
        let previous = std::mem::replace(&mut *slf.borrow_mut(), candidate);
        drop(previous);
        Ok(())
    }
    fn __reduce__<'py>(slf: &Bound<'py, Self>, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let restore = py.import("backend_nautilus.native.engine_native")?.getattr("_restore_engine")?;
        PyTuple::new(py, [restore, PyTuple::new(py, [slf.call_method0("__getstate__")?])?.into_any()])
    }
}

#[pymodule]
fn rtb_indicator_engine(module: &Bound<'_, PyModule>) -> PyResult<()> { vwap::init_exception(module.py())?; module.add_class::<IndicatorEngine>()?; module.add_function(wrap_pyfunction!(pynum::pynum_round, module)?)?; module.add_function(wrap_pyfunction!(pynum::pynum_sum, module)?)?; module.add_function(wrap_pyfunction!(pynum::pynum_pow, module)?)?; module.add_function(wrap_pyfunction!(pynum::pynum_stddev, module)?)?; module.add_function(wrap_pyfunction!(pynum::_pynum_lgamma, module)?)?; module.add_function(wrap_pyfunction!(pynum::_pynum_lgamma_parts, module)?)?; module.add_function(wrap_pyfunction!(pynum::_pynum_exp, module)?)?; module.add_function(wrap_pyfunction!(pynum::_pynum_log, module)?)?; module.add_function(wrap_pyfunction!(pynum::_pynum_log1p, module)?)?; module.add_function(wrap_pyfunction!(pynum::_pynum_math_pow, module)?)?; Ok(()) }
