//! Native `FootprintCalculator._build_profile` and the
//! live-scalar subset, bit-identical to backend_nautilus/indicators/orderflow/footprint.py.
//! Returns None for the empty / zero-volume shapes, which stay in Python.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyList, PyTuple};

const TICK_SIZE: f64 = 10.0;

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
        let x: f64 = v.extract().ok()?;
        x.is_finite().then_some(x)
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
    // CPython's float sum is compensated; call the builtin for identical bits.
    let sum = py.import("builtins")?.getattr("sum")?;
    let total = |f: fn(&Level) -> f64| -> PyResult<f64> {
        let values: Vec<f64> = levels.iter().map(f).collect();
        sum.call1((PyList::new(py, values)?,))?.extract()
    };
    let total_buy = total(|l| l.buy)?;
    let total_sell = total(|l| l.sell)?;
    let total_vol = total(|l| l.total)?;
    // Zero volume keeps the Python shape; an overflowed total stays in Python
    // so no native arithmetic ever produces a NaN.
    if total_vol == 0.0 || !(total_vol.is_finite() && total_buy.is_finite() && total_sell.is_finite())
        || levels.iter().any(|l| !l.total.is_finite())
    {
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
fn build_profile<'py>(py: Python<'py>, fp: &Bound<'py, PyDict>) -> PyResult<Option<Bound<'py, PyDict>>> {
    let Some(c) = core(py, fp)? else { return Ok(None) };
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

#[pymodule]
fn rtb_footprint(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(build_profile, m)?)?;
    m.add_function(wrap_pyfunction!(build_scalars, m)?)?;
    Ok(())
}
