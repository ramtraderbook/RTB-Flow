//! Native BarStats calculator for the Nautilus actor (finite float actor domain).
//! Parity oracle: backend_nautilus/indicators/general/bar_stats.py.
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyList, PyString, PyTuple};
use std::collections::VecDeque;

const TF: [(&str, i64, usize, usize, usize); 5] = [
    ("5m", 300, 288, 300, 144),
    ("15m", 900, 96, 100, 48),
    ("1h", 3_600, 24, 30, 12),
    ("4h", 14_400, 6, 10, 3),
    ("1D", 86_400, 14, 20, 7),
];
const KEYS: [&str; 9] = ["current", "last", "avg_volume", "avg_delta", "avg_oi_change",
    "volume_stddev", "delta_stddev", "vol_vs_avg_pct", "delta_vs_avg_pct"];

fn rounded(x: f64, decimals: usize) -> f64 {
    if !x.is_finite() {
        return x;
    }
    // Scale the exact binary significand as an integer, not as f64: that
    // would round the scaled value before testing its decimal midpoint.
    let scale: u32 = if decimals == 2 { 100 } else { 10_000 };
    let bits = x.to_bits();
    let exponent = ((bits >> 52) & 0x7ff) as u32;
    if exponent >= 1075 {
        return x; // Already integral; decimal rounding cannot change it.
    }
    let fraction = bits & ((1_u64 << 52) - 1);
    let (significand, shift) = if exponent == 0 {
        (fraction, 1074)
    } else {
        ((1_u64 << 52) | fraction, 1075 - exponent)
    };
    let scaled = u128::from(significand) * u128::from(scale);
    if shift >= 128 {
        return 0.0_f64.copysign(x);
    }
    let whole = scaled >> shift;
    let remainder = scaled - (whole << shift);
    let half = 1_u128 << (shift - 1);
    let integer = whole + u128::from(remainder > half || (remainder == half && whole & 1 == 1));
    // Both operands are exactly representable here, so one division rounds
    // the exact decimal. Above that bound retain the tested decimal fallback.
    if integer <= 1_u128 << 53 {
        return (integer as f64 / f64::from(scale)).copysign(x);
    }
    format!("{x:.decimals$}").parse().expect("Rust formatted a finite f64")
}

fn required<'py>(row: &Bound<'py, PyDict>, key: &str) -> PyResult<Bound<'py, PyAny>> {
    row.get_item(key)?.ok_or_else(|| PyKeyError::new_err(key.to_string()))
}

fn finite(value: &Bound<'_, PyAny>) -> PyResult<f64> {
    let n: f64 = value.cast_exact::<PyFloat>()?.extract()?;
    if !n.is_finite() {
        return Err(PyValueError::new_err("BarStats requires finite price and quantity"));
    }
    Ok(n)
}

#[derive(Clone, Copy)]
struct Acc {
    buy: f64,
    sell: f64,
    count: u64,
    open: f64,
    high: f64,
    low: f64,
    close: f64,
    start: i64,
}

impl Acc {
    fn new(start: i64) -> Self {
        Self { buy: 0.0, sell: 0.0, count: 0, open: 0.0, high: 0.0,
            low: f64::INFINITY, close: 0.0, start }
    }

    fn add(&mut self, price: f64, quantity: f64, maker: bool) {
        if self.open == 0.0 { self.open = price; }
        if price > self.high { self.high = price; }
        if price < self.low { self.low = price; }
        self.close = price;
        self.count += 1;
        if maker { self.sell += quantity; } else { self.buy += quantity; }
    }

    fn output<'py>(&self, py: Python<'py>, oi: Option<f64>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        let low_empty = self.low == f64::INFINITY;
        let range = self.high - if low_empty { self.high } else { self.low };
        let range_pct = if self.open > 0.0 { range / self.open * 100.0 } else { 0.0 };
        let ratio = if self.sell > 0.0 { self.buy / self.sell } else { 0.0 };
        d.set_item(pyo3::intern!(py, "delta"), rounded(self.buy - self.sell, 4))?;
        d.set_item(pyo3::intern!(py, "buy_volume"), rounded(self.buy, 4))?;
        d.set_item(pyo3::intern!(py, "sell_volume"), rounded(self.sell, 4))?;
        d.set_item(pyo3::intern!(py, "total_volume"), rounded(self.buy + self.sell, 4))?;
        d.set_item(pyo3::intern!(py, "trade_count"), self.count)?;
        d.set_item(pyo3::intern!(py, "oi_change"), oi.map(|v| rounded(v, 4)))?;
        d.set_item(pyo3::intern!(py, "open"), self.open)?;
        d.set_item(pyo3::intern!(py, "high"), self.high)?;
        d.set_item(pyo3::intern!(py, "low"), if low_empty { 0.0 } else { self.low })?;
        d.set_item(pyo3::intern!(py, "close"), self.close)?;
        d.set_item(pyo3::intern!(py, "range_pct"), rounded(range_pct, 4))?;
        d.set_item(pyo3::intern!(py, "buy_sell_ratio"), rounded(ratio, 4))?;
        d.set_item(pyo3::intern!(py, "period_start_ms"), self.start)?;
        Ok(d)
    }

    fn save(&self) -> (f64, f64, u64, f64, f64, f64, f64, i64) {
        (self.buy, self.sell, self.count, self.open, self.high, self.low, self.close, self.start)
    }

    fn load(value: &Bound<'_, PyAny>) -> PyResult<Self> {
        let (buy, sell, count, open, high, low, close, start) = value.extract()?;
        Ok(Self { buy, sell, count, open, high, low, close, start })
    }
}

struct Window {
    avg_vol: f64,
    avg_delta: f64,
    rounded: [Option<f64>; 5],
    has_min: bool,
}

struct Period {
    acc: Acc,
    history: VecDeque<Py<PyDict>>,
    oi_start: f64,
    saw_oi: bool,
    keys: [Py<PyString>; 9],
    window: Option<Window>,
}

impl Period {
    fn new(py: Python<'_>, tf: &str) -> Self {
        Self { acc: Acc::new(0), history: VecDeque::new(), oi_start: 0.0, saw_oi: false,
            keys: std::array::from_fn(|i| PyString::intern(py, &format!("bar_stats_{tf}_{}", KEYS[i])).unbind()),
            window: None }
    }

    fn recompute(&self, py: Python<'_>, lookback: usize, minimum: usize) -> PyResult<Window> {
        // At period rollover, use the reference's exact CPython sum and pow
        // order. This rare path is not a candidate for acceleration yet.
        let sum = py.import("builtins")?.getattr("sum")?;
        let mut vols = Vec::new();
        let mut deltas = Vec::new();
        let mut oi = Vec::new();
        for row in self.history.iter().skip(self.history.len().saturating_sub(lookback)) {
            let d = row.bind(py);
            vols.push(required(d, "total_volume")?.extract::<f64>()?);
            deltas.push(required(d, "delta")?.extract::<f64>()?);
            if let Some(value) = required(d, "oi_change")?.extract::<Option<f64>>()? {
                oi.push(value);
            }
        }
        let mean = |items: &[f64]| -> PyResult<f64> {
            if items.is_empty() { return Ok(0.0); }
            Ok(sum.call1((PyList::new(py, items)?,))?.extract::<f64>()? / items.len() as f64)
        };
        let has_min = vols.len() >= minimum;
        let (std_vol, std_delta) = if has_min {
            let stddev = py.import("backend_nautilus.indicators.general.bar_stats")?.getattr("_stddev")?;
            (Some(stddev.call1((PyList::new(py, &vols)?,))?.extract()?),
             Some(stddev.call1((PyList::new(py, &deltas)?,))?.extract()?))
        } else { (None, None) };
        let avg_vol = mean(&vols)?;
        let avg_delta = mean(&deltas)?;
        let avg_oi = if oi.is_empty() { None } else { Some(mean(&oi)?) };
        let rounded = [Some(avg_vol), Some(avg_delta), avg_oi, std_vol, std_delta]
            .map(|value| value.map(|v| rounded(v, 4)));
        Ok(Window { avg_vol, avg_delta, rounded, has_min })
    }

    fn add(&mut self, py: Python<'_>, meta: (&str, i64, usize, usize, usize),
           tick: (i64, f64, f64, bool), last_oi: f64) -> PyResult<()> {
        let (_, duration, lookback, maxlen, minimum) = meta;
        let (ts, px, qty, maker) = tick;
        let span = duration * 1000;
        let start = ts.div_euclid(span) * span;
        if self.acc.start == 0 {
            self.acc.start = start;
            self.oi_start = last_oi;
        }
        if start > self.acc.start {
            let change = self.saw_oi.then_some(last_oi - self.oi_start);
            let closed = self.acc.output(py, change)?;
            if self.history.len() == maxlen { self.history.pop_front(); }
            self.history.push_back(closed.unbind());
            self.acc = Acc::new(start);
            self.oi_start = last_oi;
            self.saw_oi = false;
            self.window = None;
        }
        self.acc.add(px, qty, maker);
        if self.window.is_none() {
            self.window = Some(self.recompute(py, lookback, minimum)?);
        }
        Ok(())
    }

    fn output<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let w = self.window.as_ref().expect("stats initialized by Period::add");
        let d = PyDict::new(py);
        let k = &self.keys;
        let vol_vs_avg = (w.has_min && w.avg_vol > 0.0).then(||
            rounded((self.acc.buy + self.acc.sell - w.avg_vol) / w.avg_vol * 100.0, 2));
        let delta_vs_avg = (w.has_min && w.avg_delta != 0.0).then(||
            rounded((self.acc.buy - self.acc.sell - w.avg_delta) / w.avg_delta * 100.0, 2));
        d.set_item(k[0].bind(py), self.acc.output(py, None)?)?;
        if let Some(last) = self.history.back() {
            d.set_item(k[1].bind(py), last.bind(py))?;
        } else {
            d.set_item(k[1].bind(py), PyDict::new(py))?;
        }
        for (i, value) in w.rounded.iter().enumerate() {
            d.set_item(k[i + 2].bind(py), *value)?;
        }
        d.set_item(k[7].bind(py), vol_vs_avg)?;
        d.set_item(k[8].bind(py), delta_vs_avg)?;
        Ok(d)
    }
}

pub(crate) struct BarStatsCalculator {
    periods: [Period; 5],
    last_oi: f64,
    last_periods: [i64; 5],
}

impl BarStatsCalculator {
    pub(crate) fn new(py: Python<'_>) -> Self {
        Self { periods: std::array::from_fn(|i| Period::new(py, TF[i].0)), last_oi: 0.0, last_periods: [0; 5] }
    }

    pub(crate) fn update_oi(&mut self, oi: &Bound<'_, PyAny>) -> PyResult<()> {
        // OILookup maps a null Parquet value to NaN; the Python oracle stores
        // it and propagates NaN into oi_change, so accept any float here.
        self.last_oi = oi.cast_exact::<PyFloat>()?.extract()?;
        for period in &mut self.periods { period.saw_oi = true; }
        Ok(())
    }

    pub(crate) fn actor_trade<'py>(&mut self, py: Python<'py>, ts_ns: i64, px: f64, qty: f64, maker: bool, lookup: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
        let ts = ts_ns.div_euclid(1_000_000);
        let starts = TF.map(|meta| ts.div_euclid(meta.1 * 1000) * meta.1 * 1000);
        if let Some(start) = starts.iter().zip(self.last_periods).find_map(|(&start, last)| (start > last).then_some(start)) {
            let oi = lookup.call1((start,))?;
            if !oi.is_none() { self.update_oi(&oi)?; }
        }
        for (last, start) in self.last_periods.iter_mut().zip(starts) { if start > *last { *last = start; } }
        let out = PyList::empty(py);
        for (period, meta) in self.periods.iter_mut().zip(TF) {
            period.add(py, meta, (ts, px, qty, maker), self.last_oi)?;
            for (key, value) in period.output(py)?.iter() { out.append((key, value))?; }
        }
        out.append(("bar_stats_4h_history", self.get_history(py, "4h", 24)?))?;
        Ok(out)
    }

    pub(crate) fn update_trade<'py>(&mut self, py: Python<'py>, trade: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyDict>> {
        let ts: i64 = required(trade, "timestamp")?.extract()?;
        if ts < 0 { return Err(PyValueError::new_err("negative timestamp outside actor domain")); }
        let px = finite(&required(trade, "price")?)?;
        let qty = finite(&required(trade, "quantity")?)?;
        let maker = match trade.get_item("is_buyer_maker")? {
            Some(v) => v.cast_exact::<PyBool>()?.is_true(),
            None => false,
        };
        let out = PyDict::new(py);
        for (period, meta) in self.periods.iter_mut().zip(TF) {
            period.add(py, meta, (ts, px, qty, maker), self.last_oi)?;
            out.set_item(meta.0, period.output(py)?)?;
        }
        Ok(out)
    }

    pub(crate) fn get_history<'py>(&self, py: Python<'py>, tf: &str, bars: i64) -> PyResult<Bound<'py, PyList>> {
        let Some(i) = TF.iter().position(|m| m.0 == tf) else { return Ok(PyList::empty(py)); };
        let history = &self.periods[i].history;
        // Python [-bars:] treats zero as a full slice and negative bars as
        // a positive start offset.
        let skip = if bars > 0 { history.len().saturating_sub(bars as usize) }
            else { (bars.unsigned_abs() as usize).min(history.len()) };
        PyList::new(py, history.iter().skip(skip).map(|d| d.bind(py)))
    }

    pub(crate) fn state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let states = PyList::empty(py);
        for p in &self.periods {
            let hist = PyList::new(py, p.history.iter().map(|d| d.bind(py)))?;
            states.append((p.acc.save(), hist, p.oi_start, p.saw_oi))?;
        }
        (self.last_oi, states, self.last_periods).into_pyobject(py)
    }

    pub(crate) fn restore(&mut self, py: Python<'_>, state: &Bound<'_, PyTuple>) -> PyResult<()> {
        let (last_oi, states, last_periods): (f64, Bound<'_, PyList>, [i64; 5]) = state.extract()?;
        if states.len() != TF.len() { return Err(PyValueError::new_err("bad BarStats checkpoint shape")); }
        let mut restored = Self::new(py);
        restored.last_oi = last_oi;
        restored.last_periods = last_periods;
        for (i, row) in states.iter().enumerate() {
            let (acc, hist, oi_start, saw_oi): (Bound<'_, PyAny>, Vec<Py<PyDict>>, f64, bool) = row.extract()?;
            if hist.len() > TF[i].3 { return Err(PyValueError::new_err("BarStats checkpoint exceeds window")); }
            let p = &mut restored.periods[i];
            p.acc = Acc::load(&acc)?;
            p.history = hist.into();
            p.oi_start = oi_start;
            p.saw_oi = saw_oi;
        }
        // Derived stats are lazily recomputed from exactly the saved history.
        *self = restored;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::rounded;
    #[test]
    fn binary_exact_decimal_ties_are_even() {
        assert_eq!(rounded(0.03125, 4).to_bits(), 0.0312_f64.to_bits());
        assert_eq!(rounded(0.09375, 4).to_bits(), 0.0938_f64.to_bits());
        assert_eq!(rounded(0.125, 2).to_bits(), 0.12_f64.to_bits());
        assert_eq!(rounded(0.375, 2).to_bits(), 0.38_f64.to_bits());
        assert_eq!(rounded(-0.0, 4).to_bits(), (-0.0_f64).to_bits());
    }
}
