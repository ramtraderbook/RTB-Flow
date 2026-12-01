use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyFloat, PyAny};
use crate::{exact_f64, vp_compute_core};

#[derive(Clone)]
struct Level { price: f64, vol: f64, buy: f64, sell: f64 }

#[pyclass(dict, module = "backend_nautilus.native.vp_native")]
pub struct RustVPCalculator {
    #[pyo3(get)]
    timeframe: String,
    #[pyo3(get)]
    max_bars: usize,
    #[pyo3(get, set)]
    _bar_start_ms: i64,
    levels: Vec<Level>,
    closed: Vec<Py<PyAny>>,
}

impl RustVPCalculator {
    fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let state = PyDict::new(py);
        let levels = PyList::empty(py);
        for l in &self.levels { levels.append((l.price, l.vol, l.buy, l.sell))?; }
        let closed = PyList::empty(py);
        for bar in &self.closed { closed.append(bar.bind(py))?; }
        state.set_item("levels", levels)?;
        state.set_item("bar_start_ms", self._bar_start_ms)?;
        state.set_item("closed", closed)?;
        Ok(state)
    }

    fn restore(&mut self, state: &Bound<'_, PyDict>) -> PyResult<()> {
        let field = |key| state.get_item(key)?.ok_or_else(|| pyo3::exceptions::PyValueError::new_err(format!("missing VP state: {key}")));
        let rows: Vec<(f64, f64, f64, f64)> = field("levels")?.extract()?;
        let start = field("bar_start_ms")?.extract()?;
        let bars = field("closed")?.cast_into::<PyList>()?;
        let closed = bars.iter().map(|x| x.unbind()).collect();
        self.levels = rows.into_iter().map(|(price, vol, buy, sell)| Level { price, vol, buy, sell }).collect();
        self._bar_start_ms = start;
        self.closed = closed;
        Ok(())
    }

    fn add(&mut self, price: f64, qty: f64, buy: f64, sell: f64) {
        let price = (price / 10.0).floor() * 10.0;
        let index = match self.levels.iter().position(|v| v.price == price) {
            Some(i) => i,
            None => { self.levels.push(Level { price, vol: 0.0, buy: 0.0, sell: 0.0 }); self.levels.len() - 1 }
        };
        let level = &mut self.levels[index];
        level.vol += qty;
        level.buy += buy;
        level.sell += sell;
    }

    fn raw<'py>(&self, py: Python<'py>, current: f64) -> PyResult<Option<Bound<'py, pyo3::types::PyTuple>>> {
        if self.levels.is_empty() { return Ok(None); }
        if self.levels.iter().any(|l| !l.price.is_finite() || !l.vol.is_finite()) {
            return Err(pyo3::exceptions::PyValueError::new_err("numeric input must be finite"));
        }
        let total = crate::cpython_float_sum(&self.levels.iter().map(|l| l.vol).collect::<Vec<_>>());
        if total == 0.0 { return Ok(None); }
        let mut levels: Vec<_> = self.levels.iter().collect();
        levels.sort_by(|a,b| a.price.total_cmp(&b.price));
        let n = levels.len();
        let mut idx = 0;
        let mut best = levels[0].vol;
        let mut least = best;
        for (i,l) in levels.iter().enumerate().skip(1) {
            if l.vol < least { least = l.vol; }
            if l.vol > best { best = l.vol; idx = i; }
        }
        let mut up = idx + 1;
        let mut down = idx as isize - 1;
        let mut accumulated = levels[idx].vol;
        while accumulated < total * 0.70 {
            let uv = if up < n { levels[up].vol } else { 0.0 };
            let dv = if down >= 0 { levels[down as usize].vol } else { 0.0 };
            if uv == 0.0 && dv == 0.0 { break; }
            if uv >= dv { if up < n { accumulated += uv; up += 1; } }
            else if down >= 0 { accumulated += dv; down -= 1; }
        }
        let mut peaks = Vec::new();
        let mut valleys = Vec::new();
        if n >= 3 && best > 0.0 {
            for i in 1..n-1 {
                let v = levels[i].vol;
                if v > levels[i-1].vol && v > levels[i+1].vol && v >= 0.30 * best { peaks.push(i); }
                else if v < levels[i-1].vol && v < levels[i+1].vol && v <= 0.20 * best { valleys.push(i); }
            }
        }
        let nearest = |items: &Vec<usize>| -> Option<f64> {
            if current == 0.0 { return None; }
            let mut selected: Option<(f64, f64)> = None;
            for &i in items {
                let p = levels[i].price; let d = (current-p).abs();
                if selected.is_none_or(|(_,old)| d < old) { selected = Some((p,d)); }
            }
            selected.map(|(p,_)| p)
        };
        let poc = levels[idx].price;
        let first = levels[0].price; let last = levels[n-1].price;
        let shape = if poc == 0.0 || n < 3 || best <= 0.0 || least == best || first == last { None }
            else if peaks.len() >= 2 && peaks[peaks.len()-1] - peaks[0] >= 3 && valleys.iter().any(|v| peaks[0] < *v && *v < peaks[peaks.len()-1]) { Some(("DOUBLE_DISTRIBUTION", "NEUTRAL")) }
            else { let pos = (poc-first)/(last-first); Some(if pos >= 0.65 { ("P_SHAPE", "LONG") } else if pos <= 0.35 { ("B_SHAPE", "SHORT") } else { ("D_SHAPE", "NEUTRAL") }) };
        let number = |v: f64| PyFloat::new(py,v).into_any();
        let optional_number = |v: Option<f64>| v.map_or_else(|| py.None().into_bound(py), number);
        let label = |v: Option<&str>| v.map_or_else(|| py.None().into_bound(py), |s| pyo3::types::PyString::new(py,s).into_any());
        let values = [number(poc), number(levels[up-1].price), number(levels[(down+1) as usize].price), number(total),
                      optional_number(nearest(&peaks)), optional_number(nearest(&valleys)),
                      label(shape.map(|x| x.0)), label(shape.map(|x| x.1))];
        Ok(Some(pyo3::types::PyTuple::new(py, values)?))
    }

    fn compute_inner<'py>(&self, py: Python<'py>, include_profile: bool) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        let profile = PyDict::new(py);
        for l in &self.levels {
            let row = PyDict::new(py);
            row.set_item("vol", l.vol)?;
            profile.set_item(l.price, row)?;
        }
        let sorted = PyList::empty(py);
        let mut levels: Vec<_> = self.levels.iter().collect();
        levels.sort_by(|a,b| a.price.total_cmp(&b.price));
        for l in &levels { sorted.append((l.price, profile.get_item(l.price)?.unwrap()))?; }
        let f = |n| PyFloat::new(py, n).into_any();
        let raw = vp_compute_core(py, &profile, &sorted, &f(0.7), &f(0.0), &f(0.3), &f(0.2), 3, &f(0.65), &f(0.35))?;
        if let Some(raw) = raw {
            result.set_item("vpoc", raw.get_item(0)?)?;
            result.set_item("vah", raw.get_item(1)?)?;
            result.set_item("val", raw.get_item(2)?)?;
            result.set_item("total_volume", raw.get_item(3)?.call_method1("__round__", (4,))?)?;
            if include_profile {
                let output = PyList::empty(py);
                for l in levels {
                    let row = PyDict::new(py);
                    row.set_item("price", l.price)?;
                    for (key, value) in [("volume", l.vol), ("buy_vol", l.buy), ("sell_vol", l.sell)] {
                        row.set_item(key, PyFloat::new(py, value).call_method1("__round__", (4,))?)?;
                    }
                    output.append(row)?;
                }
                result.set_item("profile", output)?;
            }
        }
        Ok(result)
    }
}

#[pyfunction]
pub(crate) fn batch_trade<'py>(
    py: Python<'py>, mut c4: PyRefMut<'py, RustVPCalculator>,
    mut cd: PyRefMut<'py, RustVPCalculator>, mut cw: PyRefMut<'py, RustVPCalculator>,
    mut tracker: PyRefMut<'py, crate::tracker::RustNakedVPOCTracker>,
    price: &Bound<'py, PyAny>, qty: &Bound<'py, PyAny>, maker: bool,
    previous: [i64; 3], periods: [i64; 3],
) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
    let p = exact_f64(price)?;
    let q = exact_f64(qty)?;
    let removed = tracker.check_touched(py, price)?.get_item(0)?;
    let mut output = vec![removed];
    for (i, calc) in [&mut *c4, &mut *cd, &mut *cw].into_iter().enumerate() {
        let old = previous[i];
        let new = periods[i];
        let mut closed = py.None().into_bound(py);
        let mut completed = None;
        if old != 0 && new > old {
            let bar = calc.on_bar_close(py)?;
            if !bar.is_empty() { completed = Some(bar); }
        }
        if old == 0 || new > old { calc._bar_start_ms = new; }
        calc.add(p, q, if maker { 0.0 } else { q }, if maker { q } else { 0.0 });
        if let Some(bar) = completed {
            let datetime = py.import("datetime")?;
            let stamp = datetime.getattr("datetime")?.call_method1("fromtimestamp", (old as f64 / 1000.0, datetime.getattr("timezone")?.getattr("utc")?))?;
            let label: String = stamp.call_method1("strftime", (if i == 0 { "%Y-%m-%d %H:%M" } else { "%Y-%m-%d" },))?.extract()?;
            let timeframe = ["4h", "1D", "1W"][i];
            tracker.add(&bar.get_item("vpoc")?.unwrap(), timeframe.to_string(), label, &bar.get_item("total_volume")?.unwrap())?;
            let result = PyDict::new(py);
            result.set_item("closed", bar)?;
            result.set_item("bar_start_ms", old)?;
            closed = result.into_any();
        }
        output.push(closed);
    }
    pyo3::types::PyTuple::new(py, output)
}

#[pyclass(dict, module = "backend_nautilus.native.vp_native")]
pub struct RustKlineVPCalculator {
    #[pyo3(get)] timeframe: String,
    #[pyo3(get)] kline_source: String,
    #[pyo3(get)] max_klines: usize,
    #[pyo3(get)] rebuild_version: u64,
    #[pyo3(get)] candidate_cache_version: u64,
    peaks: Vec<f64>,
    valleys: Vec<f64>,
    #[pyo3(get)] _klines: Py<PyAny>,
    calc: RustVPCalculator,
    current: Py<PyDict>,
}

#[pymethods]
impl RustKlineVPCalculator {
    #[new]
    fn new(py: Python<'_>, timeframe: String, kline_source: String, max_klines: usize) -> PyResult<Self> {
        let kwargs = PyDict::new(py);
        kwargs.set_item("maxlen", max_klines)?;
        let klines = py.import("collections")?.getattr("deque")?.call((), Some(&kwargs))?.unbind();
        Ok(Self { calc: RustVPCalculator::new(timeframe.clone(), 0), timeframe, kline_source,
               max_klines, rebuild_version: 0, candidate_cache_version: 0, peaks: Vec::new(), valleys: Vec::new(), _klines: klines, current: PyDict::new(py).unbind() })
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>, py: Python<'py>) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
        let inner = slf.borrow();
        let state = PyDict::new(py);
        state.set_item("calc", inner.calc.snapshot(py)?)?;
        state.set_item("klines", inner._klines.bind(py))?;
        state.set_item("current", inner.current.bind(py))?;
        state.set_item("rebuild_version", inner.rebuild_version)?;
        state.set_item("candidate_cache_version", inner.candidate_cache_version)?;
        state.set_item("peaks", inner.peaks.clone())?;
        state.set_item("valleys", inner.valleys.clone())?;
        state.set_item("dict", slf.as_any().getattr("__dict__")?)?;
        let args = (inner.timeframe.clone(), inner.kline_source.clone(), inner.max_klines).into_pyobject(py)?;
        pyo3::types::PyTuple::new(py, [slf.get_type().into_any(), args.into_any(), state.into_any()])
    }

    fn __setstate__(slf: &Bound<'_, Self>, state: &Bound<'_, PyDict>) -> PyResult<()> {
        let field = |key| state.get_item(key)?.ok_or_else(|| pyo3::exceptions::PyValueError::new_err(format!("missing kline state: {key}")));
        {
            let mut inner = slf.borrow_mut();
            inner.calc.restore(&field("calc")?.cast_into::<PyDict>()?)?;
            inner._klines = field("klines")?.unbind();
            inner.current = field("current")?.cast_into::<PyDict>()?.unbind();
            inner.rebuild_version = field("rebuild_version")?.extract()?;
            inner.candidate_cache_version = field("candidate_cache_version")?.extract()?;
            inner.peaks = field("peaks")?.extract()?;
            inner.valleys = field("valleys")?.extract()?;
        }
        slf.as_any().getattr("__dict__")?.call_method1("update", (field("dict")?,))?;
        Ok(())
    }

    fn update_from_klines_1h<'py>(&mut self, py: Python<'py>, klines: &Bound<'py, PyList>) -> PyResult<Bound<'py, PyDict>> {
        let mut entries = Vec::new();
        for item in klines.iter() {
            let k = item.cast::<PyDict>()?;
            let get = |key| -> PyResult<f64> { match k.get_item(key)? { Some(v) => exact_f64(&v), None => Ok(0.0) } };
            entries.push((get("high")?, get("low")?, get("close")?, get("volume")?));
        }
        self._klines.bind(py).call_method0("clear")?;
        self._klines.bind(py).call_method1("extend", (klines,))?;
        if !entries.is_empty() && self.max_klines > 0 {
            let start = entries.len().saturating_sub(self.max_klines);
            self.calc.levels.clear();
            for &(h,l,c,v) in &entries[start..] {
                let typical = (h+l+c)/3.0;
                if typical > 0.0 && v > 0.0 { self.calc.add(typical, v, 0.0, 0.0); }
            }
            self.rebuild_version += 1;
            self.peaks.clear();
            self.valleys.clear();
            let mut levels: Vec<_> = self.calc.levels.iter().collect();
            levels.sort_by(|a,b| a.price.total_cmp(&b.price));
            if levels.len() >= 3 {
                let mut best = levels[0].vol;
                for level in &levels[1..] { if level.vol > best { best = level.vol; } }
                if best > 0.0 {
                    for i in 1..levels.len()-1 {
                        let v = levels[i].vol;
                        if v > levels[i-1].vol && v > levels[i+1].vol && v >= 0.30 * best { self.peaks.push(levels[i].price); }
                        if v < levels[i-1].vol && v < levels[i+1].vol && v <= 0.20 * best { self.valleys.push(levels[i].price); }
                    }
                }
            }
            self.candidate_cache_version = self.rebuild_version;
            let result = self.calc.compute_inner(py, false)?;
            self.current = result.clone().unbind();
            Ok(result)
        } else {
            let result = PyDict::new(py);
            self.current = result.clone().unbind();
            Ok(result)
        }
    }

    #[getter]
    fn _profile<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.calc._profile(py) }

    fn _compute<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> { self.calc.compute_inner(py, false) }

    fn _build_profile<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let items = PyList::empty(py);
        for item in self._klines.bind(py).try_iter()? { items.append(item?)?; }
        let current = self.current.clone_ref(py);
        let result = self.update_from_klines_1h(py, &items);
        self.current = current;
        result
    }

    fn update_from_klines_1d<'py>(&mut self, py: Python<'py>, klines: &Bound<'py, PyList>) -> PyResult<Bound<'py, PyDict>> {
        self.update_from_klines_1h(py, klines)
    }
    fn get_current<'py>(&self, py: Python<'py>) -> Bound<'py, PyDict> { self.current.bind(py).clone() }
    fn get_profile<'py>(&self, py: Python<'py>) -> Bound<'py, PyDict> { self.get_current(py) }
    pub(crate) fn publish<'py>(&self, py: Python<'py>, price: &Bound<'py, PyAny>) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
        let nodes = self.nearest_nodes(py, price)?;
        pyo3::types::PyTuple::new(py, [self.get_current(py).into_any(), nodes.get_item(0)?, nodes.get_item(1)?])
    }
    fn nearest_nodes<'py>(&self, py: Python<'py>, price: &Bound<'py, PyAny>) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
        let price = exact_f64(price)?;
        let nearest = |items: &Vec<f64>| -> Option<f64> {
            if price == 0.0 { return None; }
            let mut selected: Option<(f64, f64)> = None;
            for &p in items { let distance = (price-p).abs(); if selected.is_none_or(|(_,d)| distance < d) { selected = Some((p,distance)); } }
            selected.map(|(p,_)| p)
        };
        Ok(pyo3::types::PyTuple::new(py, [nearest(&self.peaks), nearest(&self.valleys)])?)
    }
}

#[pymethods]
impl RustVPCalculator {
    #[new]
    #[pyo3(signature=(timeframe, max_bars=50))]
    fn new(timeframe: String, max_bars: usize) -> Self {
        Self { timeframe, max_bars, _bar_start_ms: 0, levels: Vec::new(), closed: Vec::new() }
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>, py: Python<'py>) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
        let inner = slf.borrow();
        let state = inner.snapshot(py)?;
        state.set_item("dict", slf.as_any().getattr("__dict__")?)?;
        let args = (inner.timeframe.clone(), inner.max_bars).into_pyobject(py)?;
        pyo3::types::PyTuple::new(py, [slf.get_type().into_any(), args.into_any(), state.into_any()])
    }

    fn __setstate__(slf: &Bound<'_, Self>, state: &Bound<'_, PyDict>) -> PyResult<()> {
        slf.borrow_mut().restore(state)?;
        let attributes = state.get_item("dict")?.ok_or_else(|| pyo3::exceptions::PyValueError::new_err("missing VP attribute state"))?;
        slf.as_any().getattr("__dict__")?.call_method1("update", (attributes,))?;
        Ok(())
    }

    fn add_trade(&mut self, price: &Bound<'_, PyAny>, qty: &Bound<'_, PyAny>, is_maker: bool) -> PyResult<()> {
        let price = exact_f64(price)?;
        let qty = exact_f64(qty)?;
        self.add(price, qty, if is_maker { 0.0 } else { qty }, if is_maker { qty } else { 0.0 });
        Ok(())
    }

    fn seed_from_klines(&mut self, klines: &Bound<'_, PyList>) -> PyResult<()> {
        let mut entries = Vec::new();
        for item in klines.iter() {
            let k = item.cast::<PyDict>()?;
            let get = |key| -> PyResult<f64> { match k.get_item(key)? { Some(v) => exact_f64(&v), None => Ok(0.0) } };
            let (h,l,c,v) = (get("high")?, get("low")?, get("close")?, get("volume")?);
            entries.push((h,l,c,v));
        }
        self.levels.clear();
        for (h,l,c,v) in entries {
            if h > 0.0 && l > 0.0 && c > 0.0 && v > 0.0 { self.add((h+l+c)/3.0, v, v*0.5, v*0.5); }
        }
        Ok(())
    }

    #[getter]
    fn _profile<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let profile = PyDict::new(py);
        for l in &self.levels {
            let row = PyDict::new(py);
            row.set_item("vol", l.vol)?;
            row.set_item("buy", l.buy)?;
            row.set_item("sell", l.sell)?;
            profile.set_item(l.price, row)?;
        }
        Ok(profile)
    }

    fn _sorted_levels<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let profile = self._profile(py)?;
        let output = PyList::empty(py);
        let mut levels: Vec<_> = self.levels.iter().collect();
        levels.sort_by(|a, b| a.price.total_cmp(&b.price));
        for l in levels { output.append((l.price, profile.get_item(l.price)?.unwrap()))?; }
        Ok(output)
    }

    #[pyo3(signature=(include_profile=true))]
    fn compute<'py>(&self, py: Python<'py>, include_profile: bool) -> PyResult<Bound<'py, PyDict>> {
        self.compute_inner(py, include_profile)
    }

    pub(crate) fn publish<'py>(&self, py: Python<'py>, price: &Bound<'py, PyAny>) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
        let price = exact_f64(price)?;
        let raw = self.raw(py, price)?;
        let result = PyDict::new(py);
        if let Some(ref raw) = raw {
            result.set_item("vpoc", raw.get_item(0)?)?;
            result.set_item("vah", raw.get_item(1)?)?;
            result.set_item("val", raw.get_item(2)?)?;
            result.set_item("total_volume", raw.get_item(3)?.call_method1("__round__", (4,))?)?;
        }
        let mut out: Vec<Bound<'py, PyAny>> = vec![result.into_any()];
        if let Some(raw) = raw {
            for i in 4..8 { out.push(raw.get_item(i)?); }
        } else {
            for _ in 0..4 { out.push(py.None().into_bound(py)); }
        }
        pyo3::types::PyTuple::new(py, out)
    }

    fn on_bar_close<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = self.compute_inner(py, true)?;
        if !result.is_empty() && self.max_bars > 0 {
            let saved = result.copy()?;
            saved.set_item("bar_start_ms", self._bar_start_ms)?;
            if self.closed.len() == self.max_bars { self.closed.remove(0); }
            self.closed.push(saved.into_any().unbind());
        }
        self.levels.clear();
        Ok(result)
    }
}
