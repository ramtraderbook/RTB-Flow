/// Previous sign for one indicator and timeframe; independent for each cross.
#[derive(Default)]
pub(crate) struct CrossState { prev_sign: Option<i8> }

impl CrossState {
    pub(crate) fn update(&mut self, initialized: bool, a: f64, b: f64) -> Option<f64> {
        if !initialized {
            self.prev_sign = None;
            return None;
        }
        let diff = a - b;
        let sign = if diff > 0.0 { 1 } else if diff < 0.0 { -1 } else { 0 };
        let flag = match self.prev_sign {
            Some(prev) if prev <= 0 && sign > 0 => 1.0,
            Some(prev) if prev >= 0 && sign < 0 => -1.0,
            _ => 0.0,
        };
        self.prev_sign = Some(sign);
        Some(flag)
    }
}

#[derive(Default)]
pub(crate) struct DirectAverages {
    count: usize,
    ema: [f64; 3],
    sma_window: std::collections::VecDeque<f64>,
    cross: CrossState,
}

impl DirectAverages {
    pub(crate) fn update(&mut self, close: f64) -> ([Option<f64>; 4], Option<f64>) {
        self.count += 1;
        for (index, period) in [20, 50, 200].iter().enumerate() {
            let alpha = 2.0 / (*period as f64 + 1.0);
            if self.count == 1 { self.ema[index] = close; }
            self.ema[index] = alpha * close + (1.0 - alpha) * self.ema[index];
        }
        if self.sma_window.len() == 50 { self.sma_window.pop_front(); }
        self.sma_window.push_back(close);
        let sma = self.sma_window.iter().sum::<f64>() / self.sma_window.len() as f64;
        let cross = self.cross.update(self.count >= 150, self.ema[0], self.ema[1]);
        ([ (self.count >= 60).then_some(self.ema[0]), (self.count >= 150).then_some(self.ema[1]), (self.count >= 600).then_some(self.ema[2]), (self.count >= 50).then_some(sma) ], cross)
    }
}

#[derive(Default)]
pub(crate) struct Macd {
    count: usize,
    signal_count: usize,
    fast: f64,
    slow: f64,
    signal: f64,
    cross: CrossState,
}

fn ema_update(value: &mut f64, input: f64, period: usize, first: bool) {
    let alpha = 2.0 / (period as f64 + 1.0);
    if first { *value = input; }
    *value = alpha * input + (1.0 - alpha) * *value;
}

impl Macd {
    pub(crate) fn update(&mut self, close: f64) -> [Option<f64>; 4] {
        self.count += 1;
        ema_update(&mut self.fast, close, 12, self.count == 1);
        ema_update(&mut self.slow, close, 26, self.count == 1);
        let line = self.fast - self.slow;
        if self.count >= 26 {
            self.signal_count += 1;
            ema_update(&mut self.signal, line, 9, self.signal_count == 1);
        }
        let line_ready = self.count >= 78;
        let signal_ready = self.signal_count >= 87;
        let cross = self.cross.update(line_ready && signal_ready, line, self.signal);
        [line_ready.then_some(line), signal_ready.then_some(self.signal), signal_ready.then_some(line - self.signal), cross]
    }
}

#[derive(Default)]
pub(crate) struct Bollinger { prices: std::collections::VecDeque<f64> }

impl Bollinger {
    pub(crate) fn update(&mut self, high: f64, low: f64, close: f64) -> [Option<f64>; 5] {
        if self.prices.len() == 20 { self.prices.pop_front(); }
        self.prices.push_back((high + low + close) / 3.0);
        if self.prices.len() < 20 { return [None; 5]; }
        let middle = self.prices.iter().sum::<f64>() / 20.0;
        let deviation = (self.prices.iter().map(|x| (x - middle) * (x - middle)).sum::<f64>() / 20.0).sqrt();
        let upper = middle + 2.0 * deviation;
        let lower = middle - 2.0 * deviation;
        let range = upper - lower;
        [Some(upper), Some(middle), Some(lower), Some(if middle > 0.0 { range / middle } else { 0.0 }), if range != 0.0 { Some((close - lower) / range) } else { None }]
    }
}

#[derive(Default)]
pub(crate) struct Volatility {
    count: usize,
    previous_close: Option<f64>,
    atr14: f64,
    atr20: f64,
    middle: f64,
}
impl Volatility {
    pub(crate) fn update(&mut self, high: f64, low: f64, close: f64) -> [Option<f64>; 4] {
        self.count += 1;
        let tr = match self.previous_close { Some(prev) => (high - low).max((high - prev).abs()).max((low - prev).abs()), None => high - low };
        self.previous_close = Some(close);
        if self.count == 1 { self.atr14 = tr; self.atr20 = tr; }
        self.atr14 = tr * (1.0 / 14.0) + (1.0 - 1.0 / 14.0) * self.atr14;
        self.atr20 = tr * (1.0 / 20.0) + (1.0 - 1.0 / 20.0) * self.atr20;
        ema_update(&mut self.middle, (high + low + close) / 3.0, 20, self.count == 1);
        let ready = self.count >= 60;
        [(self.count >= 42).then_some(self.atr14), ready.then_some(self.middle + 2.0 * self.atr20), ready.then_some(self.middle), ready.then_some(self.middle - 2.0 * self.atr20)]
    }
}

#[derive(Default)]
pub(crate) struct Directional {
    count: usize,
    previous: Option<(f64, f64)>,
    positive: f64,
    negative: f64,
    atr: Volatility,
    dx_seed: Vec<f64>,
    adx: Option<f64>,
    adx_fed: usize,
}
impl Directional {
    pub(crate) fn update(&mut self, high: f64, low: f64, close: f64) -> [Option<f64>; 3] {
        self.count += 1;
        let (pos, neg) = if let Some((prev_high, prev_low)) = self.previous {
            let up = high - prev_high;
            let down = prev_low - low;
            (if up > down && up > 0.0 { up } else { 0.0 }, if down > up && down > 0.0 { down } else { 0.0 })
        } else { (0.0, 0.0) };
        self.previous = Some((high, low));
        let alpha = 1.0 / 14.0;
        self.positive = pos * alpha + (1.0 - alpha) * self.positive;
        self.negative = neg * alpha + (1.0 - alpha) * self.negative;
        let atr = self.atr.update(high, low, close)[0];
        if self.count >= 14 {
            self.adx_fed += 1;
            let denom = self.positive + self.negative;
            let dx = if denom > 0.0 { 100.0 * (self.positive - self.negative).abs() / denom } else { 0.0 };
            if let Some(adx) = self.adx {
                self.adx = Some((adx * 13.0 + dx) / 14.0);
            } else {
                self.dx_seed.push(dx);
                if self.dx_seed.len() >= 14 { self.adx = Some(crate::pynum::py_fsum_builtin(&self.dx_seed, 0.0) / 14.0); }
            }
        }
        let di = if self.count >= 42 { atr.filter(|&x| x > 0.0) } else { None };
        [di.map(|x| 100.0 * self.positive / x), di.map(|x| 100.0 * self.negative / x), if self.adx_fed >= 84 { self.adx } else { None }]
    }
}

#[derive(Default)]
pub(crate) struct Oscillators {
    count: usize, previous: Option<f64>, gain: f64, loss: f64,
    highs: std::collections::VecDeque<f64>, lows: std::collections::VecDeque<f64>,
    fast: std::collections::VecDeque<f64>, slow: std::collections::VecDeque<f64>, cross: CrossState, stoch_count: usize,
}
impl Oscillators {
    pub(crate) fn update(&mut self, high: f64, low: f64, close: f64) -> [Option<f64>; 4] {
        self.count += 1;
        let diff = self.previous.map_or(0.0, |prev| close - prev);
        self.previous = Some(close);
        let alpha = 1.0 / 14.0;
        self.gain = diff.max(0.0) * alpha + (1.0 - alpha) * self.gain;
        self.loss = (-diff).max(0.0) * alpha + (1.0 - alpha) * self.loss;
        let rsi = if self.loss == 0.0 { 100.0 } else { (1.0 - 1.0 / (1.0 + self.gain / self.loss)) * 100.0 };
        if self.highs.len() == 14 { self.highs.pop_front(); self.lows.pop_front(); }
        self.highs.push_back(high); self.lows.push_back(low);
        let highest = self.highs.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let lowest = self.lows.iter().copied().fold(f64::INFINITY, f64::min);
        if highest != lowest {
            self.stoch_count += 1;
            let fast = (close - lowest) / (highest - lowest) * 100.0;
            if self.fast.len() == 3 { self.fast.pop_front(); }
            self.fast.push_back(fast);
            let k = self.fast.iter().sum::<f64>() / self.fast.len() as f64;
            if self.slow.len() == 3 { self.slow.pop_front(); }
            self.slow.push_back(k);
        }
        let k = if self.fast.is_empty() { 0.0 } else { self.fast.iter().sum::<f64>() / self.fast.len() as f64 };
        let d = if self.slow.is_empty() { 0.0 } else { self.slow.iter().sum::<f64>() / self.slow.len() as f64 };
        let ready = self.count >= 17 && self.stoch_count >= 3;
        let cross = self.cross.update(ready, k, d);
        [(self.count >= 42).then_some(rsi), ready.then_some(k), ready.then_some(d), cross]
    }
}

#[derive(Default)]
pub(crate) struct RollingWindows {
    highs: std::collections::VecDeque<f64>,
    lows: std::collections::VecDeque<f64>,
    closes: std::collections::VecDeque<f64>,
}
impl RollingWindows {
    pub(crate) fn update(&mut self, high: f64, low: f64, close: f64) -> [Option<f64>; 5] {
        if self.highs.len() == 20 { self.highs.pop_front(); self.lows.pop_front(); self.closes.pop_front(); }
        self.highs.push_back(high); self.lows.push_back(low); self.closes.push_back(close);
        let roc = if self.closes.len() >= 15 {
            let old = self.closes[self.closes.len() - 15];
            Some(if old == 0.0 { 0.0 } else { (close - old) / old })
        } else { None };
        if self.closes.len() < 20 { return [None, None, None, roc, None]; }
        let upper = self.highs.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let lower = self.lows.iter().copied().fold(f64::INFINITY, f64::min);
        let weighted: Vec<f64> = self.closes.iter().enumerate().map(|(i, x)| *x * (i + 1) as f64).collect();
        // NumPy's contiguous pairwise sum uses eight accumulators for this window.
        let mut lanes = [0.0; 8];
        for i in 0..8 { lanes[i] = weighted[i] + weighted[i + 8]; }
        let mut sum = ((lanes[0] + lanes[1]) + (lanes[2] + lanes[3])) + ((lanes[4] + lanes[5]) + (lanes[6] + lanes[7]));
        for value in &weighted[16..] { sum += value; }
        let wma = sum / 210.0;
        [Some(upper), Some((upper + lower) / 2.0), Some(lower), roc, Some(wma)]
    }
}

#[derive(Default)]
pub(crate) struct TechnicalSlot {
    averages: DirectAverages, macd: Macd, bollinger: Bollinger,
    volatility: Volatility, directional: Directional, oscillators: Oscillators,
    rolling: RollingWindows, values: [Option<f64>; 30],
}
impl TechnicalSlot {
    /// Owned builtin-only snapshot for one timeframe, in declaration order.
    pub(crate) fn checkpoint<'py>(&self, py: pyo3::Python<'py>) -> pyo3::PyResult<pyo3::Bound<'py, pyo3::types::PyTuple>> {
        use pyo3::prelude::*;
        use pyo3::types::{PyList, PyTuple};
        macro_rules! tuple {
            ($($value:expr),* $(,)?) => {{
                let items: Vec<Bound<'py, PyAny>> = vec![$($value.into_pyobject(py)?.as_any().clone()),*];
                PyTuple::new(py, items)?
            }};
        }
        let averages = &self.averages;
        let macd = &self.macd;
        let volatility = |v: &Volatility| -> PyResult<Bound<'py, PyTuple>> {
            Ok(tuple!(v.count, v.previous_close, v.atr14, v.atr20, v.middle))
        };
        let directional = &self.directional;
        let oscillators = &self.oscillators;
        let rolling = &self.rolling;
        let queue = |v: &std::collections::VecDeque<f64>| PyList::new(py, v.iter().copied());
        Ok(tuple!(
            tuple!(averages.count, averages.ema.to_vec(), queue(&averages.sma_window)?, tuple!(averages.cross.prev_sign)),
            tuple!(macd.count, macd.signal_count, macd.fast, macd.slow, macd.signal, tuple!(macd.cross.prev_sign)),
            tuple!(queue(&self.bollinger.prices)?),
            volatility(&self.volatility)?,
            tuple!(directional.count, directional.previous, directional.positive, directional.negative,
                volatility(&directional.atr)?, directional.dx_seed.clone(), directional.adx, directional.adx_fed),
            tuple!(oscillators.count, oscillators.previous, oscillators.gain, oscillators.loss,
                queue(&oscillators.highs)?, queue(&oscillators.lows)?, queue(&oscillators.fast)?,
                queue(&oscillators.slow)?, tuple!(oscillators.cross.prev_sign), oscillators.stoch_count),
            tuple!(queue(&rolling.highs)?, queue(&rolling.lows)?, queue(&rolling.closes)?),
            self.values.to_vec(),
        ))
    }
    pub(crate) fn from_checkpoint(value: &pyo3::Bound<'_, pyo3::PyAny>) -> pyo3::PyResult<Self> {
        use pyo3::prelude::*;
        use pyo3::types::{PyFloat, PyInt, PyList, PyListMethods, PyTuple, PyTupleMethods};
        use std::collections::VecDeque;
        fn invalid() -> PyErr { pyo3::exceptions::PyValueError::new_err("invalid technical state") }
        fn tuple<'py>(v: &Bound<'py, PyAny>, n: usize) -> PyResult<Vec<Bound<'py, PyAny>>> {
            if !v.is_exact_instance_of::<PyTuple>() { return Err(invalid()); }
            let t = v.cast::<PyTuple>().map_err(|_| invalid())?;
            if t.len() != n { return Err(invalid()); }
            Ok(t.iter().collect())
        }
        fn float(v: &Bound<'_, PyAny>) -> PyResult<f64> {
            if !v.is_exact_instance_of::<PyFloat>() { return Err(invalid()); }
            v.extract().map_err(|_| invalid())
        }
        fn optional_float(v: &Bound<'_, PyAny>) -> PyResult<Option<f64>> {
            if v.is_none() { Ok(None) } else { Ok(Some(float(v)?)) }
        }
        fn count(v: &Bound<'_, PyAny>) -> PyResult<usize> {
            if !v.is_exact_instance_of::<PyInt>() { return Err(invalid()); }
            v.extract().map_err(|_| invalid())
        }
        fn list(v: &Bound<'_, PyAny>, max: usize) -> PyResult<Vec<f64>> {
            if !v.is_exact_instance_of::<PyList>() { return Err(invalid()); }
            let l = v.cast::<PyList>().map_err(|_| invalid())?;
            if l.len() > max { return Err(invalid()); }
            l.iter().map(|x| float(&x)).collect()
        }
        fn queue(v: &Bound<'_, PyAny>, max: usize) -> PyResult<VecDeque<f64>> {
            Ok(list(v, max)?.into())
        }
        fn cross(v: &Bound<'_, PyAny>) -> PyResult<CrossState> {
            let f = tuple(v, 1)?;
            let prev_sign = if f[0].is_none() { None } else {
                if !f[0].is_exact_instance_of::<PyInt>() { return Err(invalid()); }
                let sign: i8 = f[0].extract().map_err(|_| invalid())?;
                if !(-1..=1).contains(&sign) { return Err(invalid()); }
                Some(sign)
            };
            Ok(CrossState { prev_sign })
        }
        fn vol(v: &Bound<'_, PyAny>) -> PyResult<Volatility> {
            let f = tuple(v, 5)?;
            Ok(Volatility { count: count(&f[0])?, previous_close: optional_float(&f[1])?,
                atr14: float(&f[2])?, atr20: float(&f[3])?, middle: float(&f[4])? })
        }
        let f = tuple(value, 8)?;
        let a = tuple(&f[0], 4)?;
        let ema: [f64; 3] = list(&a[1], 3)?.try_into().map_err(|_| invalid())?;
        let averages = DirectAverages { count: count(&a[0])?, ema, sma_window: queue(&a[2], 50)?, cross: cross(&a[3])? };
        let m = tuple(&f[1], 6)?;
        let macd = Macd { count: count(&m[0])?, signal_count: count(&m[1])?, fast: float(&m[2])?, slow: float(&m[3])?, signal: float(&m[4])?, cross: cross(&m[5])? };
        let b = tuple(&f[2], 1)?;
        let bollinger = Bollinger { prices: queue(&b[0], 20)? };
        let volatility = vol(&f[3])?;
        let d = tuple(&f[4], 8)?;
        let previous = if d[1].is_none() { None } else {
            let p = tuple(&d[1], 2)?; Some((float(&p[0])?, float(&p[1])?))
        };
        let directional = Directional { count: count(&d[0])?, previous, positive: float(&d[2])?, negative: float(&d[3])?,
            atr: vol(&d[4])?, dx_seed: list(&d[5], 14)?, adx: optional_float(&d[6])?, adx_fed: count(&d[7])? };
        let o = tuple(&f[5], 10)?;
        let oscillators = Oscillators { count: count(&o[0])?, previous: optional_float(&o[1])?, gain: float(&o[2])?, loss: float(&o[3])?,
            highs: queue(&o[4], 14)?, lows: queue(&o[5], 14)?, fast: queue(&o[6], 3)?, slow: queue(&o[7], 3)?, cross: cross(&o[8])?, stoch_count: count(&o[9])? };
        let r = tuple(&f[6], 3)?;
        let rolling = RollingWindows { highs: queue(&r[0], 20)?, lows: queue(&r[1], 20)?, closes: queue(&r[2], 20)? };
        if !f[7].is_exact_instance_of::<PyList>() { return Err(invalid()); }
        let entries = f[7].cast::<PyList>().map_err(|_| invalid())?;
        if entries.len() != 30 { return Err(invalid()); }
        let values = entries.iter().map(|v| optional_float(&v)).collect::<PyResult<Vec<_>>>()?.try_into().map_err(|_| invalid())?;
        Ok(Self { averages, macd, bollinger, volatility, directional, oscillators, rolling, values })
    }
    pub(crate) fn update(&mut self, high: f64, low: f64, close: f64) {
        let v = self.volatility.update(high, low, close);
        let b = self.bollinger.update(high, low, close);
        let r = self.rolling.update(high, low, close);
        let o = self.oscillators.update(high, low, close);
        let m = self.macd.update(close);
        let (a, cross) = self.averages.update(close);
        let d = self.directional.update(high, low, close);
        self.values = [v[0], b[0], b[1], b[2], b[3], b[4], r[0], r[1], r[2], v[1], v[2], v[3], o[0], o[1], o[2], r[3], m[0], m[1], m[2], a[0], a[1], a[2], a[3], r[4], d[0], d[1], d[2], m[3], o[3], cross];
    }
    fn keys(tf: &str) -> Vec<String> {
        [format!("atr_{tf}"), format!("bb_{tf}_upper"), format!("bb_{tf}_middle"), format!("bb_{tf}_lower"), format!("bb_{tf}_width"), format!("bb_{tf}_pctb"), format!("donchian_{tf}_upper"), format!("donchian_{tf}_middle"), format!("donchian_{tf}_lower"), format!("keltner_{tf}_upper"), format!("keltner_{tf}_middle"), format!("keltner_{tf}_lower"), format!("rsi_{tf}"), format!("stoch_{tf}_k"), format!("stoch_{tf}_d"), format!("roc_{tf}"), format!("macd_{tf}"), format!("macd_signal_{tf}"), format!("macd_hist_{tf}"), format!("ema_{tf}_20"), format!("ema_{tf}_50"), format!("ema_{tf}_200"), format!("sma_{tf}_50"), format!("wma_{tf}_20"), format!("dmi_plus_{tf}"), format!("dmi_minus_{tf}"), format!("adx_{tf}"), format!("macd_cross_{tf}"), format!("stoch_cross_{tf}"), format!("ema_20_50_cross_{tf}")].into()
    }
    pub(crate) fn writes(&self, tf: &str) -> Vec<(String, Option<f64>)> {
        Self::keys(tf).into_iter().zip(self.values).enumerate().filter_map(|(i, (key, value))| if value.is_some() || (i == 5 && self.values[1].is_some()) { Some((key,value)) } else { None }).collect()
    }
    pub(crate) fn state<'py>(&self, py: pyo3::Python<'py>, tf: &str) -> pyo3::PyResult<pyo3::Bound<'py, pyo3::types::PyDict>> {
        use pyo3::types::{PyDict, PyDictMethods};
        let out = PyDict::new(py);
        // Inspection order differs from registry publication order.
        let keys = Self::keys(tf);
        for i in [0, 12, 13, 14, 15, 16, 17, 18, 26, 19, 20, 21, 22, 23,
                  1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 24, 25, 27, 28, 29] {
            let value = self.values[i];
            if ((1..=4).contains(&i) || (6..=11).contains(&i)) && value.is_none() { continue; }
            out.set_item(&keys[i], value)?;
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::{Bollinger, CrossState, DirectAverages, Directional, Macd, Oscillators, Volatility, RollingWindows};

    #[test]
    fn checkpoint_decode_roundtrip_and_reject_invalid() {
        use pyo3::prelude::*;
        use pyo3::types::{PyList, PyTuple, PyTupleMethods};
        pyo3::Python::initialize();
        Python::attach(|py| {
            for populated in [false, true] {
                let mut slot = super::TechnicalSlot::default();
                if populated {
                    for i in 0..180 { slot.update(101.0 + i as f64, 99.0 + i as f64, 100.0 + i as f64); }
                    slot.values[0] = Some(-0.0);
                }
                let snapshot = slot.checkpoint(py).unwrap();
                let restored = super::TechnicalSlot::from_checkpoint(snapshot.as_any()).unwrap();
                let encoded = restored.checkpoint(py).unwrap();
                assert!(snapshot.eq(encoded).unwrap());
                assert_eq!(restored.values[0].map(f64::to_bits), slot.values[0].map(f64::to_bits));
                let bad = PyTuple::new(py, [1]).unwrap();
                let err = super::TechnicalSlot::from_checkpoint(bad.as_any()).err().unwrap();
                assert_eq!(err.to_string(), "ValueError: invalid technical state");
                let mut fields: Vec<_> = snapshot.iter().collect();
                let avg = fields[0].cast::<PyTuple>().unwrap();
                let mut avg_fields: Vec<_> = avg.iter().collect();
                avg_fields[2] = PyList::new(py, vec![0.0; 51]).unwrap().into_any();
                fields[0] = PyTuple::new(py, avg_fields).unwrap().into_any();
                let overlong = PyTuple::new(py, fields).unwrap();
                assert!(super::TechnicalSlot::from_checkpoint(overlong.as_any()).is_err());
            }
        });
    }

    #[test]
    fn rolling_windows_match_actor_reference() {
        use std::process::Command;
        let python = std::env::var("PYO3_PYTHON").expect("reference interpreter");
        let script = r#"
import struct
import numpy as np
from collections import deque
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
from backend_nautilus.registry.adapter import RegistryAdapter

def bits(x):
    return '-' if x is None else format(struct.unpack('>Q', struct.pack('>d', x))[0], '016x')
bt = BarType(InstrumentId.from_str('BTCUSDT-PERP.BINANCE'), BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST))
keys = ('donchian_5m_upper', 'donchian_5m_middle', 'donchian_5m_lower', 'roc_5m', 'wma_5m_20')
for tape in range(5):
    a = TechnicalIndicatorsActor(RegistryAdapter())
    ind = a._inds['5m']
    prices = deque(maxlen=20)
    for i in range(160):
        c = 100000 if tape == 0 else 100000 + (i * 13 if tape == 1 else ((i // 23) % 2 * 2 - 1) * (i % 23) * 31)
        h = c + (0 if tape == 0 else (i % 7 + 1) * 3)
        l = c - (0 if tape == 0 else (i % 5 + 1) * 2)
        if tape >= 3 and i % 53 == 4: h += 20000
        if tape >= 3 and i % 47 == 8: l -= 10000
        divisor = 100 if tape == 4 else 1
        def price(n): return Price.from_str(f'{n / divisor:.2f}')
        bar = Bar(bt, price(c), price(h), price(l), price(c), Quantity.from_str('1'), i + 1, i + 1)
        a._update_indicators(ind, bar)
        out = a.get_indicators('5m')
        prices.append(float(bar.close))
        candidate = np.average(list(prices), weights=np.arange(1, 21)) if len(prices) == 20 else None
        print(*(bits(float(x)) for x in (bar.high, bar.low, bar.close)), *(bits(out.get(k)) for k in keys), bits(candidate))
"#;
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let output = Command::new(python).current_dir(root).args(["-B", "-c", script]).output().expect("run actor reference");
        assert!(output.status.success(), "actor reference failed: {}", String::from_utf8_lossy(&output.stderr));
        let text = String::from_utf8(output.stdout).unwrap();
        let mut lines = text.lines();
        for tape in 0..5 {
            let mut state = RollingWindows::default();
            for i in 0..160 {
                let line = lines.next().expect("reference row");
                let f: Vec<_> = line.split_whitespace().collect();
                let input = |n| f64::from_bits(u64::from_str_radix(f[n], 16).unwrap());
                let actual = state.update(input(0), input(1), input(2));
                for (j, value) in actual.iter().enumerate() {
                    let bits = value.map_or_else(|| "-".to_owned(), |x| format!("{:016x}", x.to_bits()));
                    assert_eq!(bits, f[3 + j], "tape {tape}, bar {}, field {j}, numpy average {}", i + 1, f[8]);
                }
            }
        }
        assert!(lines.next().is_none());
    }

    #[test]
    fn oscillators_match_actor_reference() {
        use std::process::Command;
        let python = std::env::var("PYO3_PYTHON").expect("reference interpreter");
        let script = r#"
import struct
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
from backend_nautilus.registry.adapter import RegistryAdapter

def bits(x):
    return '-' if x is None else format(struct.unpack('>Q', struct.pack('>d', x))[0], '016x')
bt = BarType(InstrumentId.from_str('BTCUSDT-PERP.BINANCE'), BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST))
for tape in range(5):
    actor = TechnicalIndicatorsActor(RegistryAdapter())
    ind = actor._inds['5m']
    for i in range(180):
        close = 100000 if tape < 2 else (100000 + i * 7 if tape == 2 else 100000 + (i // 40 % 2 * 2 - 1) * (i % 40) * 23)
        high = close + (i % 20 if tape == 1 else (i % 7 + 1 if tape >= 3 else 0))
        low = close - (i % 20 if tape == 1 else (i % 5 + 2 if tape >= 3 else 0))
        if tape == 4 and i % 30 >= 15:
            close += 2000; high += 2000; low += 2000
        bar = Bar(bt, Price.from_str(str(close)), Price.from_str(str(high)), Price.from_str(str(low)), Price.from_str(str(close)), Quantity.from_str('1'), i + 1, i + 1)
        actor._update_indicators(ind, bar)
        out = actor.get_indicators('5m')
        print(' '.join(bits(out.get(k)) for k in ('rsi_5m', 'stoch_5m_k', 'stoch_5m_d', 'stoch_cross_5m')))
"#;
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let output = Command::new(python).current_dir(root).args(["-B", "-c", script]).output().expect("run actor reference");
        assert!(output.status.success(), "actor reference failed: {}", String::from_utf8_lossy(&output.stderr));
        let text = String::from_utf8(output.stdout).unwrap();
        let mut lines = text.lines();
        for tape in 0..5 {
            let mut state = Oscillators::default();
            for i in 0..180 {
                let mut close: i64 = if tape < 2 { 100000 } else if tape == 2 { 100000 + i * 7 } else { 100000 + (i / 40 % 2 * 2 - 1) * (i % 40) * 23 };
                let mut high = close + if tape == 1 { i % 20 } else if tape >= 3 { i % 7 + 1 } else { 0 };
                let mut low = close - if tape == 1 { i % 20 } else if tape >= 3 { i % 5 + 2 } else { 0 };
                if tape == 4 && i % 30 >= 15 { close += 2000; high += 2000; low += 2000; }
                let actual = state.update(high as f64, low as f64, close as f64).into_iter().map(|v| v.map_or_else(|| "-".to_owned(), |x| format!("{:016x}", x.to_bits()))).collect::<Vec<_>>().join(" ");
                assert_eq!(actual, lines.next().expect("reference row"), "tape {tape}, bar {}", i + 1);
            }
        }
        assert!(lines.next().is_none());
    }

    #[test]
    fn stochastic_flat_transition_matches_actor_reference() {
        use std::process::Command;
        let python = std::env::var("PYO3_PYTHON").expect("reference interpreter");
        let script = r#"
import struct
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
from backend_nautilus.registry.adapter import RegistryAdapter

def bits(x):
    return '-' if x is None else format(struct.unpack('>Q', struct.pack('>d', x))[0], '016x')
bt = BarType(InstrumentId.from_str('BTCUSDT-PERP.BINANCE'), BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST))
def actor():
    a = TechnicalIndicatorsActor(RegistryAdapter())
    return a, a._inds['5m']
def feed(a, ind, i, h, l, c):
    p = lambda x: Price.from_str(str(x))
    a._update_indicators(ind, Bar(bt, p(c), p(h), p(l), p(c), Quantity.from_str('1'), i + 1, i + 1))
    out = a.get_indicators('5m')
    return [out[k] for k in ('stoch_5m_k', 'stoch_5m_d', 'stoch_cross_5m')]
# Determine the moving-tape publication boundary from the installed actor.
a, ind = actor()
for i in range(1000):
    c = 100000 + i * 7
    if feed(a, ind, i, c + 2, c - 2, c)[0] is not None:
        warmup = i + 1
        break
else:
    raise AssertionError('actor never published stochastic')
prefixes = sorted({0, 1, warmup - 1, warmup, warmup + 1, 100})
for tape, prefix in enumerate(prefixes + [-1] + list(range(-2, -2 - warmup))):
    a, ind = actor()
    if prefix >= 0:
        bars = [(100000, 100000, 100000)] * prefix
        bars += [(100011, 100009, 100010)]
        bars += [(100010 + (j % 9) * 7 + 3, 100010 + (j % 9) * 7 - 2, 100010 + (j % 9) * 7) for j in range(100)]
    else:
        moving = warmup + 10 if prefix == -1 else -prefix - 1
        bars = [(100000 + j * 7 + 2, 100000 + j * 7 - 2, 100000 + j * 7) for j in range(moving)]
        c = bars[-1][2]
        bars += [(c, c, c)] * 100
        bars += [(c + (j % 11) * 9 + 2, c + (j % 11) * 9 - 2, c + (j % 11) * 9) for j in range(100)]
    for i, (h, l, c) in enumerate(bars):
        out = feed(a, ind, i, h, l, c)
        print(tape, i, h, l, c, *(bits(v) for v in out), int(ind.stoch.initialized), bits(ind.stoch.value_k), bits(ind.stoch.value_d))
"#;
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let output = Command::new(python).current_dir(root).args(["-B", "-c", script]).output().expect("run actor reference");
        assert!(output.status.success(), "actor reference failed: {}", String::from_utf8_lossy(&output.stderr));
        let text = String::from_utf8(output.stdout).unwrap();
        let mut state = Oscillators::default();
        let mut tape = usize::MAX;
        for line in text.lines() {
            let fields: Vec<_> = line.split_whitespace().collect();
            let next_tape: usize = fields[0].parse().unwrap();
            let bar: usize = fields[1].parse().unwrap();
            if tape != next_tape { state = Oscillators::default(); tape = next_tape; }
            let parse = |n: usize| fields[n].parse::<f64>().unwrap();
            let actual = state.update(parse(2), parse(3), parse(4));
            for (index, value) in actual[1..].iter().enumerate() {
                let bits = value.map_or_else(|| "-".to_owned(), |x| format!("{:016x}", x.to_bits()));
                assert_eq!(bits, fields[5 + index], "tape {tape}, bar {}, field {index}; actor initialized={} raw k={} d={}", bar + 1, fields[8], fields[9], fields[10]);
            }
        }
    }

    #[test]
    fn directional_matches_actor_reference() {
        use std::process::Command;
        let python = std::env::var("PYO3_PYTHON").expect("reference interpreter");
        let script = r#"
import struct
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
from backend_nautilus.registry.adapter import RegistryAdapter

def bits(x):
    return '-' if x is None else format(struct.unpack('>Q', struct.pack('>d', x))[0], '016x')
bt = BarType(InstrumentId.from_str('BTCUSDT-PERP.BINANCE'), BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST))
for tape in range(5):
    actor = TechnicalIndicatorsActor(RegistryAdapter())
    ind = actor._inds['5m']
    for i in range(180):
        close = 100000 if tape < 2 else (100000 + i * 7 if tape == 2 else 100000 + (i // 40 % 2 * 2 - 1) * (i % 40) * 23)
        high = close + (i % 20 if tape == 1 else (i % 7 + 1 if tape >= 3 else 0))
        low = close - (i % 20 if tape == 1 else (i % 5 + 2 if tape >= 3 else 0))
        if tape == 4 and i % 30 >= 15:
            close += 2000; high += 2000; low += 2000
        bar = Bar(bt, Price.from_str(str(close)), Price.from_str(str(high)), Price.from_str(str(low)), Price.from_str(str(close)), Quantity.from_str('1'), i + 1, i + 1)
        actor._update_indicators(ind, bar)
        out = actor.get_indicators('5m')
        print(' '.join(bits(out.get(k)) for k in ('dmi_plus_5m', 'dmi_minus_5m', 'adx_5m')))
"#;
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let output = Command::new(python).current_dir(root).args(["-B", "-c", script]).output().expect("run actor reference");
        assert!(output.status.success(), "actor reference failed: {}", String::from_utf8_lossy(&output.stderr));
        let text = String::from_utf8(output.stdout).unwrap();
        let mut lines = text.lines();
        for tape in 0..5 {
            let mut state = Directional::default();
            for i in 0..180 {
                let mut close: i64 = if tape < 2 { 100000 } else if tape == 2 { 100000 + i * 7 } else { 100000 + (i / 40 % 2 * 2 - 1) * (i % 40) * 23 };
                let mut high = close + if tape == 1 { i % 20 } else if tape >= 3 { i % 7 + 1 } else { 0 };
                let mut low = close - if tape == 1 { i % 20 } else if tape >= 3 { i % 5 + 2 } else { 0 };
                if tape == 4 && i % 30 >= 15 { close += 2000; high += 2000; low += 2000; }
                let actual = state.update(high as f64, low as f64, close as f64).into_iter().map(|v| v.map_or_else(|| "-".to_owned(), |x| format!("{:016x}", x.to_bits()))).collect::<Vec<_>>().join(" ");
                assert_eq!(actual, lines.next().expect("reference row"), "tape {tape}, bar {}", i + 1);
            }
        }
        assert!(lines.next().is_none());
    }

    #[test]
    fn volatility_matches_actor_reference() {
        use std::process::Command;
        let python = std::env::var("PYO3_PYTHON").expect("reference interpreter");
        let script = r#"
import struct
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
from backend_nautilus.registry.adapter import RegistryAdapter

def bits(x):
    return '-' if x is None else format(struct.unpack('>Q', struct.pack('>d', x))[0], '016x')
bt = BarType(InstrumentId.from_str('BTCUSDT-PERP.BINANCE'), BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST))
for tape in range(4):
    actor = TechnicalIndicatorsActor(RegistryAdapter())
    ind = actor._inds['5m']
    for i in range(180):
        close = 100000 if tape == 0 else (100000 + i * 7 if tape == 1 else 100000 + (i // 40 % 2 * 2 - 1) * (i % 40) * 23)
        high = close + (i % 7 + 1 if tape >= 2 else 0)
        low = close - (i % 5 + 2 if tape >= 2 else 0)
        if tape == 3 and i % 30 >= 15:
            close += 2000; high += 2000; low += 2000
        bar = Bar(bt, Price.from_str(str(close)), Price.from_str(str(high)), Price.from_str(str(low)), Price.from_str(str(close)), Quantity.from_str('1'), i + 1, i + 1)
        actor._update_indicators(ind, bar)
        out = actor.get_indicators('5m')
        print(' '.join(bits(out.get(k)) for k in ('atr_5m', 'keltner_5m_upper', 'keltner_5m_middle', 'keltner_5m_lower')))
"#;
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let output = Command::new(python).current_dir(root).args(["-B", "-c", script]).output().expect("run actor reference");
        assert!(output.status.success(), "actor reference failed: {}", String::from_utf8_lossy(&output.stderr));
        let text = String::from_utf8(output.stdout).unwrap();
        let mut lines = text.lines();
        for tape in 0..4 {
            let mut state = Volatility::default();
            for i in 0..180 {
                let mut close: i64 = if tape == 0 { 100000 } else if tape == 1 { 100000 + i * 7 } else { 100000 + (i / 40 % 2 * 2 - 1) * (i % 40) * 23 };
                let mut high = close + if tape >= 2 { i % 7 + 1 } else { 0 };
                let mut low = close - if tape >= 2 { i % 5 + 2 } else { 0 };
                if tape == 3 && i % 30 >= 15 { close += 2000; high += 2000; low += 2000; }
                let actual = state.update(high as f64, low as f64, close as f64).into_iter().map(|v| v.map_or_else(|| "-".to_owned(), |x| format!("{:016x}", x.to_bits()))).collect::<Vec<_>>().join(" ");
                assert_eq!(actual, lines.next().expect("reference row"), "tape {tape}, bar {}", i + 1);
            }
        }
        assert!(lines.next().is_none());
    }

    #[test]
    fn bollinger_matches_actor_reference() {
        use std::process::Command;
        let python = std::env::var("PYO3_PYTHON").expect("reference interpreter");
        let script = r#"
import struct
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
from backend_nautilus.registry.adapter import RegistryAdapter

def bits(x):
    return '-' if x is None else format(struct.unpack('>Q', struct.pack('>d', x))[0], '016x')
bt = BarType(InstrumentId.from_str('BTCUSDT-PERP.BINANCE'), BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST))
for tape in range(4):
    actor = TechnicalIndicatorsActor(RegistryAdapter())
    ind = actor._inds['5m']
    for i in range(160):
        close = 100000 if tape == 0 else (100000 + i * 7 if tape == 1 else 100000 + (i // 40 % 2 * 2 - 1) * (i % 40) * 23)
        high = close + (i % 7 + 1 if tape == 3 else 0)
        low = close - (i % 5 + 2 if tape == 3 else 0)
        bar = Bar(bt, Price.from_str(str(close)), Price.from_str(str(high)), Price.from_str(str(low)), Price.from_str(str(close)), Quantity.from_str('1'), i + 1, i + 1)
        actor._update_indicators(ind, bar)
        out = actor.get_indicators('5m')
        print(' '.join(bits(out.get(k)) for k in ('bb_5m_upper', 'bb_5m_middle', 'bb_5m_lower', 'bb_5m_width', 'bb_5m_pctb')))
"#;
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let output = Command::new(python).current_dir(root).args(["-B", "-c", script]).output().expect("run actor reference");
        assert!(output.status.success(), "actor reference failed: {}", String::from_utf8_lossy(&output.stderr));
        let text = String::from_utf8(output.stdout).unwrap();
        let mut lines = text.lines();
        for tape in 0..4 {
            let mut state = Bollinger::default();
            for i in 0..160 {
                let close: i64 = if tape == 0 { 100000 } else if tape == 1 { 100000 + i * 7 } else { 100000 + (i / 40 % 2 * 2 - 1) * (i % 40) * 23 };
                let high = close + if tape == 3 { i % 7 + 1 } else { 0 };
                let low = close - if tape == 3 { i % 5 + 2 } else { 0 };
                let actual = state.update(high as f64, low as f64, close as f64).into_iter().map(|v| v.map_or_else(|| "-".to_owned(), |x| format!("{:016x}", x.to_bits()))).collect::<Vec<_>>().join(" ");
                assert_eq!(actual, lines.next().expect("reference row"), "tape {tape}, bar {}", i + 1);
            }
        }
        assert!(lines.next().is_none());
    }

    #[test]
    fn macd_matches_actor_reference() {
        use std::process::Command;
        let python = std::env::var("PYO3_PYTHON").expect("reference interpreter");
        let script = r#"
import struct
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
from backend_nautilus.registry.adapter import RegistryAdapter

def bits(x):
    return '-' if x is None else format(struct.unpack('>Q', struct.pack('>d', x))[0], '016x')
bt = BarType(InstrumentId.from_str('BTCUSDT-PERP.BINANCE'), BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST))
for tape in range(3):
    actor = TechnicalIndicatorsActor(RegistryAdapter())
    ind = actor._inds['5m']
    for i in range(300):
        close = 100000 if tape == 0 else (100000 + i * 7 if tape == 1 else 100000 + (i // 40 % 2 * 2 - 1) * (i % 40) * 23)
        price = Price.from_str(str(close))
        bar = Bar(bt, price, price, price, price, Quantity.from_str('1'), i + 1, i + 1)
        actor._update_indicators(ind, bar)
        out = actor.get_indicators('5m')
        print(' '.join(bits(out[k]) for k in ('macd_5m', 'macd_signal_5m', 'macd_hist_5m', 'macd_cross_5m')))
"#;
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let output = Command::new(python).current_dir(root).args(["-B", "-c", script]).output().expect("run actor reference");
        assert!(output.status.success(), "actor reference failed: {}", String::from_utf8_lossy(&output.stderr));
        let text = String::from_utf8(output.stdout).unwrap();
        let mut lines = text.lines();
        for tape in 0..3 {
            let mut state = Macd::default();
            for i in 0..300 {
                let close: i64 = if tape == 0 { 100000 } else if tape == 1 { 100000 + i * 7 } else { 100000 + (i / 40 % 2 * 2 - 1) * (i % 40) * 23 };
                let actual = state.update(close as f64).into_iter().map(|v| v.map_or_else(|| "-".to_owned(), |x| format!("{:016x}", x.to_bits()))).collect::<Vec<_>>().join(" ");
                assert_eq!(actual, lines.next().expect("reference row"), "tape {tape}, bar {}", i + 1);
            }
        }
        assert!(lines.next().is_none());
    }

    #[test]
    fn direct_averages_match_nautilus_reference_bits_and_boundaries() {
        use std::process::Command;
        let python = std::env::var("PYO3_PYTHON").expect("PYO3_PYTHON must name the reference interpreter");
        let script = r#"
import struct
from nautilus_trader.indicators.averages import ExponentialMovingAverage, SimpleMovingAverage
from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor, _TFIndicators

def bits(x):
    return '-' if x is None else format(struct.unpack('>Q', struct.pack('>d', x))[0], '016x')
for tape in range(4):
    averages = [ExponentialMovingAverage(20), ExponentialMovingAverage(50), ExponentialMovingAverage(200), SimpleMovingAverage(50)]
    ind = _TFIndicators(tf='5m')
    for i in range(620):
        raw = (1000000 + ((i * 7919) % 701) - 350) if tape == 0 else (800000 if tape == 1 else 900000 + ((i // 35) % 2 * 2 - 1) * (i % 35) * 31)
        close = raw / (10.0 if tape == 3 else 8.0)
        for avg in averages:
            avg.update_raw(close)
        gates = [60, 150, 600, 50]
        values = [avg.value if avg.initialized and i + 1 >= gate else None for avg, gate in zip(averages, gates)]
        cross = TechnicalIndicatorsActor._update_cross(ind, 'prev_ema_20_50_sign', averages[0].initialized and averages[1].initialized and i + 1 >= 150, averages[0].value, averages[1].value)
        print(' '.join(bits(v) for v in values + [cross] + [avg.value for avg in averages]) + ' ' + ''.join('1' if avg.initialized else '0' for avg in averages))
"#;
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let output = Command::new(python).current_dir(root).args(["-B", "-c", script]).output().expect("run Nautilus reference");
        assert!(output.status.success(), "reference failed: {}", String::from_utf8_lossy(&output.stderr));
        let text = String::from_utf8(output.stdout).unwrap();
        let mut lines = text.lines();
        for tape in 0..4 {
            let mut state = DirectAverages::default();
            for i in 0..620 {
                let raw: i64 = if tape == 0 { 1_000_000 + ((i * 7919) % 701) - 350 } else if tape == 1 { 800_000 } else { 900_000 + ((i / 35) % 2 * 2 - 1) * (i % 35) * 31 };
                let (values, cross) = state.update(raw as f64 / if tape == 3 { 10.0 } else { 8.0 });
                let sma = state.sma_window.iter().sum::<f64>() / state.sma_window.len() as f64;
                let mut actual = values.into_iter().chain([cross]).chain(state.ema.into_iter().map(Some)).chain([Some(sma)]).map(|v| v.map_or_else(|| "-".to_owned(), |x| format!("{:016x}", x.to_bits()))).collect::<Vec<_>>().join(" ");
                actual.push(' ');
                for period in [20, 50, 200, 50] { actual.push(if state.count >= period { '1' } else { '0' }); }
                assert_eq!(actual, lines.next().expect("reference row"), "tape {tape}, bar {}", i + 1);
            }
        }
        assert!(lines.next().is_none());
    }

    #[test]
    fn initial_and_warmup_reset() {
        let mut s = CrossState::default();
        assert_eq!(s.update(true, 2.0, 1.0), Some(0.0));
        assert_eq!(s.prev_sign, Some(1));
        assert_eq!(s.update(false, 0.0, 0.0), None);
        assert_eq!(s.prev_sign, None);
        assert_eq!(s.update(true, 0.0, 1.0), Some(0.0));
    }

    #[test]
    fn unchanged_and_direct_crosses() {
        let mut s = CrossState::default();
        assert_eq!(s.update(true, 0.0, 1.0), Some(0.0));
        assert_eq!(s.update(true, 0.0, 2.0), Some(0.0));
        assert_eq!(s.update(true, 2.0, 1.0), Some(1.0));
        assert_eq!(s.update(true, 3.0, 1.0), Some(0.0));
        assert_eq!(s.update(true, 0.0, 1.0), Some(-1.0));
    }

    #[test]
    fn equality_and_nan_are_zero_sign() {
        let mut s = CrossState::default();
        assert_eq!(s.update(true, 1.0, 1.0), Some(0.0));
        assert_eq!(s.update(true, 2.0, 1.0), Some(1.0));
        assert_eq!(s.update(true, 1.0, 1.0), Some(0.0));
        assert_eq!(s.update(true, 0.0, 1.0), Some(-1.0));
        assert_eq!(s.update(true, f64::NAN, 1.0), Some(0.0));
        assert_eq!(s.prev_sign, Some(0));
        assert_eq!(s.update(true, 2.0, 1.0), Some(1.0));
    }
}
