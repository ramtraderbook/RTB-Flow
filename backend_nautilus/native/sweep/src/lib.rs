//! Native SweepDetector hot helpers, bit-identical to
//! backend_nautilus/indicators/orderflow/sweep.py (`_analyze_window`,
//! `_get_window_stats`, `_get_percentile_stats`). CPython `sum` and `round`
//! are called through the interpreter so float results keep identical bits.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyString};
use std::collections::HashSet;

const SWEEP_MIN_VOLUME: f64 = 0.05;
const SWEEP_MIN_LEVELS: usize = 3;

/// Exact finite Python float, else None (the caller falls back to Python).
fn finite_float(v: &Bound<'_, PyAny>) -> Option<f64> {
    if !v.is_exact_instance_of::<PyFloat>() {
        return None;
    }
    let x: f64 = v.extract().ok()?;
    x.is_finite().then_some(x)
}

#[pyfunction]
/// Returns the sweep dict, None, or NotImplemented when any row is irregular
/// (missing key, non-str side, non-float or non-finite price/qty) so the
/// Python oracle handles it with identical results and types.
fn analyze_window<'py>(py: Python<'py>, window: &Bound<'py, PyAny>, ts_ms: &Bound<'py, PyAny>) -> PyResult<Py<PyAny>> {
    let fallback = || Ok(py.NotImplemented());
    let (k_side, k_price, k_qty) = (pyo3::intern!(py, "side"), pyo3::intern!(py, "price"), pyo3::intern!(py, "qty"));
    let mut sides: [Vec<(f64, Bound<'py, PyAny>)>; 2] = [Vec::new(), Vec::new()];
    let mut any = false;
    for t in window.try_iter()? {
        let t = t?;
        any = true;
        let (Ok(side), Ok(price), Ok(qty)) = (t.get_item(k_side), t.get_item(k_price), t.get_item(k_qty)) else {
            return fallback();
        };
        let Ok(side) = side.cast_exact::<PyString>() else { return fallback() };
        let (Some(price), Some(_)) = (finite_float(&price), finite_float(&qty)) else { return fallback() };
        let idx = match side.to_str()? { "BUY" => 0, "SELL" => 1, _ => continue };
        sides[idx].push((price, qty));
    }
    if !any {
        return Ok(py.None());
    }
    let builtins = py.import("builtins")?;
    let (sum, round) = (builtins.getattr("sum")?, builtins.getattr("round")?);
    for (idx, direction) in [(0usize, "BUY"), (1usize, "SELL")] {
        let trades = &sides[idx];
        if trades.is_empty() {
            continue;
        }
        let qtys = PyList::new(py, trades.iter().map(|(_, q)| q))?;
        let total_vol_obj = sum.call1((qtys,))?;
        let total_vol: f64 = total_vol_obj.extract()?;
        if total_vol < SWEEP_MIN_VOLUME {
            continue;
        }
        // First-seen order, set membership like the oracle (finite floats;
        // -0.0 and 0.0 are one key, as in a Python set).
        let mut seen: HashSet<u64> = HashSet::with_capacity(trades.len());
        let mut unique: Vec<f64> = Vec::new();
        for (p, _) in trades {
            let bits = if *p == 0.0 { 0 } else { p.to_bits() };
            if seen.insert(bits) {
                unique.push(*p);
            }
        }
        if unique.len() < SWEEP_MIN_LEVELS {
            continue;
        }
        let ok = if idx == 0 {
            unique.windows(2).all(|w| w[0] <= w[1])
        } else {
            unique.windows(2).all(|w| w[0] >= w[1])
        };
        if !ok {
            continue;
        }
        let max = unique.iter().cloned().fold(f64::NEG_INFINITY, f64::max);
        let min = unique.iter().cloned().fold(f64::INFINITY, f64::min);
        let price_range = max - min;
        let levels = unique.len();
        let score = total_vol * levels as f64 * (price_range / 10.0);
        let out = PyDict::new(py);
        out.set_item(pyo3::intern!(py, "timestamp"), ts_ms)?;
        out.set_item(pyo3::intern!(py, "direction"), direction)?;
        out.set_item(pyo3::intern!(py, "volume"), round.call1((total_vol_obj, 4))?)?;
        out.set_item(pyo3::intern!(py, "price_range"), round.call1((price_range, 2))?)?;
        out.set_item(pyo3::intern!(py, "levels"), levels)?;
        out.set_item(pyo3::intern!(py, "score"), round.call1((score, 4))?)?;
        out.set_item(pyo3::intern!(py, "intensity"), py.None())?;
        return Ok(out.into_any().unbind());
    }
    Ok(py.None())
}

fn counts<'py>(py: Python<'py>, win: &Bound<'py, PyAny>) -> PyResult<(usize, usize, usize)> {
    let k = pyo3::intern!(py, "direction");
    let (mut total, mut buy, mut sell) = (0, 0, 0);
    for s in win.try_iter()? {
        let s = s?;
        total += 1;
        let d = s.get_item(k)?;
        if d.eq("BUY")? {
            buy += 1;
        } else if d.eq("SELL")? {
            sell += 1;
        }
    }
    Ok((total, buy, sell))
}

#[pyfunction]
fn window_stats<'py>(py: Python<'py>, win: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    let (total, buy, sell) = counts(py, win)?;
    let dominant = if total == 0 {
        "BALANCED"
    } else if buy as f64 > sell as f64 * 1.5 {
        "BUY"
    } else if sell as f64 > buy as f64 * 1.5 {
        "SELL"
    } else {
        "BALANCED"
    };
    let out = PyDict::new(py);
    out.set_item(pyo3::intern!(py, "count"), total)?;
    out.set_item(pyo3::intern!(py, "buy_count"), buy)?;
    out.set_item(pyo3::intern!(py, "sell_count"), sell)?;
    out.set_item(pyo3::intern!(py, "dominant"), dominant)?;
    Ok(out)
}

fn classify(pct: f64) -> &'static str {
    if pct >= 90.0 {
        "EXTREME"
    } else if pct >= 75.0 {
        "STRONG"
    } else if pct >= 50.0 {
        "NORMAL"
    } else {
        "WEAK"
    }
}

#[pyfunction]
/// Returns the stats dict or NotImplemented for irregular rows (missing or
/// non-float score, non-int count, non-float max_score) handled by Python.
fn percentile_stats<'py>(py: Python<'py>, hist: &Bound<'py, PyAny>, win: &Bound<'py, PyAny>) -> PyResult<Py<PyAny>> {
    let mut hist_counts: Vec<f64> = Vec::new();
    let mut hist_scores: Vec<f64> = Vec::new();
    for b in hist.try_iter()? {
        let b = b?;
        let (Ok(count), Ok(max_score)) = (b.get_item(pyo3::intern!(py, "count")), b.get_item(pyo3::intern!(py, "max_score"))) else {
            return Ok(py.NotImplemented());
        };
        let (true, Some(max_score)) = (count.is_exact_instance_of::<PyInt>(), finite_float(&max_score)) else {
            return Ok(py.NotImplemented());
        };
        let Ok(count) = count.extract::<i64>() else { return Ok(py.NotImplemented()) };
        if count.unsigned_abs() > 1 << 53 {
            return Ok(py.NotImplemented());
        }
        hist_counts.push(count as f64);
        hist_scores.push(max_score);
    }
    let out = PyDict::new(py);
    let n = hist_counts.len();
    if n < 5 {
        out.set_item(pyo3::intern!(py, "count_pct"), py.None())?;
        out.set_item(pyo3::intern!(py, "score_pct"), py.None())?;
        out.set_item(pyo3::intern!(py, "intensity"), py.None())?;
        out.set_item(pyo3::intern!(py, "bars_history"), n)?;
        return Ok(out.into_any().unbind());
    }
    let (mut count, mut score, mut any) = (0usize, f64::NEG_INFINITY, false);
    for s in win.try_iter()? {
        let s = s?;
        count += 1;
        let Some(v) = s.get_item(pyo3::intern!(py, "score")).ok().as_ref().and_then(finite_float) else {
            return Ok(py.NotImplemented());
        };
        if !any || v > score {
            score = v;
        }
        any = true;
    }
    let current_score = if any { score } else { 0.0 };
    let rank = |value: f64, h: &[f64]| h.iter().filter(|x| **x < value).count() as f64 / h.len() as f64 * 100.0;
    let count_pct = rank(count as f64, &hist_counts);
    let score_pct = rank(current_score, &hist_scores);
    let round = py.import("builtins")?.getattr("round")?;
    out.set_item(pyo3::intern!(py, "count_pct"), round.call1((count_pct, 1))?)?;
    out.set_item(pyo3::intern!(py, "score_pct"), round.call1((score_pct, 1))?)?;
    out.set_item(pyo3::intern!(py, "intensity"), classify(score_pct))?;
    out.set_item(pyo3::intern!(py, "bars_history"), n)?;
    Ok(out.into_any().unbind())
}

#[pymodule]
fn rtb_sweep(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(analyze_window, m)?)?;
    m.add_function(wrap_pyfunction!(window_stats, m)?)?;
    m.add_function(wrap_pyfunction!(percentile_stats, m)?)?;
    Ok(())
}
