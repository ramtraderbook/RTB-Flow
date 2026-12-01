//! Experimental Rust port of the numeric core of `_VPCalculator.compute()`
//! (backend_nautilus/indicators/general/volume_profile.py @ ba68cf0c).
//!
//! Contract (Design A, pure, no state):
//!   vp_compute_core(profile: dict[float, dict], sorted_levels: list[tuple[float, dict]],
//!                   value_area_pct: float) -> None | tuple[vpoc, vah, val, total_vol_raw]
//! * `profile` is iterated in insertion order (as `self._profile.values()`),
//!   `sorted_levels` is `self._sorted_levels()` (ascending price, live dicts).
//! * Returns None exactly where Python returns `{}` (empty profile or total == 0).
//! * vpoc/vah/val are the ORIGINAL Python float key objects (identity kept);
//!   total_vol_raw is the unrounded sum: the caller applies `round(x, 4)` in Python.
//! * Any non-exact-float `vol` raises TypeError so the caller can fall back to Python.
//! No caching, no globals, no threads: deterministic and re-entrant.

mod state;
mod tracker;
mod publication;

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

#[inline]
fn exact_f64(obj: &Bound<'_, PyAny>) -> PyResult<f64> {
    match obj.cast_exact::<PyFloat>() {
        Ok(f) if f.value().is_finite() => Ok(f.value()),
        Ok(_) => Err(PyValueError::new_err("numeric input must be finite")),
        Err(_) if obj.cast_exact::<PyInt>().is_ok() => {
            let value: f64 = obj.extract()?;
            if value.abs() > 2_251_799_813_685_248.0 {
                Err(PyValueError::new_err("integer input exceeds exact VP range"))
            } else { Ok(value) }
        },
        Err(_) => Err(PyTypeError::new_err("numeric input must be an exact float or int")),
    }
}

#[inline]
fn vol_of(d: &Bound<'_, PyAny>, key: &Bound<'_, PyString>) -> PyResult<f64> {
    let d = d.cast::<PyDict>()?;
    match d.get_item(key)? {
        Some(v) => exact_f64(&v),
        None => Err(PyTypeError::new_err("level dict without 'vol'")),
    }
}

/// CPython >= 3.12 `sum()` over floats with int start 0:
/// first item: 0 + x (int + float == 0.0 + x), then Neumaier compensation,
/// final `if (c && isfinite(c)) f += c`.
#[inline]
fn cpython_float_sum(values: &[f64]) -> f64 {
    let mut it = values.iter();
    let mut f = match it.next() {
        Some(&x) => 0.0_f64 + x,
        None => return 0.0,
    };
    let mut c = 0.0_f64;
    for &x in it {
        let t = f + x;
        if f.abs() >= x.abs() {
            c += (f - t) + x;
        } else {
            c += (x - t) + f;
        }
        f = t;
    }
    if c != 0.0 && c.is_finite() {
        f += c;
    }
    f
}

#[pyfunction]
fn vp_compute_core<'py>(
    py: Python<'py>,
    profile: &Bound<'py, PyDict>,
    sorted_levels: &Bound<'py, PyList>,
    value_area_pct: &Bound<'py, PyAny>,
    current: &Bound<'py, PyAny>, high: &Bound<'py, PyAny>, low: &Bound<'py, PyAny>, separation: usize, upper: &Bound<'py, PyAny>, lower: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let value_area_pct = exact_f64(value_area_pct)?;
    let current = exact_f64(current)?;
    let high = exact_f64(high)?;
    let low = exact_f64(low)?;
    let upper = exact_f64(upper)?;
    let lower = exact_f64(lower)?;
    // Validate every entry before computing, even when total volume is zero.
    for (price, row) in profile.iter() {
        exact_f64(&price)?;
        vol_of(&row, &PyString::intern(py, "vol"))?;
    }
    for item in sorted_levels.iter() {
        let tup = item.cast::<PyTuple>()?;
        exact_f64(&tup.get_item(0)?)?;
        vol_of(&tup.get_item(1)?, &PyString::intern(py, "vol"))?;
    }
    if profile.is_empty() {
        return Ok(None);
    }
    let vol_key = PyString::intern(py, "vol");

    // total_vol = sum(v["vol"] for v in self._profile.values())  (insertion order)
    let mut in_order: Vec<f64> = Vec::with_capacity(profile.len());
    for (_, v) in profile.iter() {
        in_order.push(vol_of(&v, &vol_key)?);
    }
    let total = cpython_float_sum(&in_order);
    if total == 0.0 {
        return Ok(None);
    }

    // Read sorted levels once: price objects + vols (same live dicts).
    let n = sorted_levels.len();
    let mut prices: Vec<Bound<'py, PyAny>> = Vec::with_capacity(n);
    let mut vols: Vec<f64> = Vec::with_capacity(n);
    for item in sorted_levels.iter() {
        let tup = item.cast::<PyTuple>()?;
        prices.push(tup.get_item(0)?);
        vols.push(vol_of(&tup.get_item(1)?, &vol_key)?);
    }
    if n == 0 {
        return Err(PyTypeError::new_err("empty sorted_levels with non-empty profile"));
    }

    // max(sorted_levels, key=vol): first maximum wins (strict >).
    let mut vpoc_idx = 0usize;
    let mut best = vols[0];
    // Like Python min/max: start at the first element and replace only on
    // strict comparison. f64::min and all-equal differ for unordered NaNs.
    let mut least = vols[0];
    for (i, &v) in vols.iter().enumerate().skip(1) {
        if v < least { least = v; }
        if v > best {
            best = v;
            vpoc_idx = i;
        }
    }

    let target = total * value_area_pct;
    let mut accumulated = vols[vpoc_idx];
    let mut up = vpoc_idx + 1; // == Python up_idx
    let mut dn = vpoc_idx as isize - 1; // == Python dn_idx
    while accumulated < target {
        let up_vol = if up < n { vols[up] } else { 0.0 };
        let dn_vol = if dn >= 0 { vols[dn as usize] } else { 0.0 };
        if up_vol == 0.0 && dn_vol == 0.0 {
            break;
        }
        if up_vol >= dn_vol {
            if up < n {
                accumulated += up_vol;
                up += 1;
            }
        } else if dn >= 0 {
            accumulated += dn_vol;
            dn -= 1;
        }
    }
    // included == contiguous [dn+1, up-1]  ->  val = prices[dn+1], vah = prices[up-1]
    let vah = &prices[up - 1];
    let val = &prices[(dn + 1) as usize];
    let vpoc = &prices[vpoc_idx];
    let mut nodes: [Option<(usize,f64)>;2] = [None,None];
    let mut peaks = Vec::new();
    let mut valleys = Vec::new();
    if n >= 3 && best > 0.0 {
        for i in 1..n-1 {
            let v = vols[i];
            let kind = if v > vols[i-1] && v > vols[i+1] && v >= high*best {
                peaks.push(i); 0
            } else if v < vols[i-1] && v < vols[i+1] && v <= low*best {
                valleys.push(i); 1
            } else { continue };
            let dist = (current-prices[i].extract::<f64>()?).abs();
            if nodes[kind].is_none_or(|(_,old)| dist < old) { nodes[kind]=Some((i,dist)); }
        }
    }
    let p=vpoc.extract::<f64>()?;
    let first=prices[0].extract::<f64>()?;
    let last=prices[n-1].extract::<f64>()?;
    let shape = if p == 0.0 || n<3 || best<=0.0 || least == best || last==first { None }
        else if peaks.len()>=2 && peaks[peaks.len()-1]-peaks[0]>=separation && valleys.iter().any(|v| peaks[0]<*v && *v<peaks[peaks.len()-1]) { Some(("DOUBLE_DISTRIBUTION","NEUTRAL")) }
        else { let pos=(p-first)/(last-first); Some(if pos>=upper {("P_SHAPE","LONG")} else if pos<=lower {("B_SHAPE","SHORT")} else {("D_SHAPE","NEUTRAL")}) };
    let node=|k:usize| nodes[k].map_or_else(|| py.None().into_bound(py), |(i,_)| prices[i].clone());
    let label=|s: Option<&str>| s.map_or_else(|| py.None().into_bound(py), |v| PyString::new(py,v).into_any());
    let out = PyTuple::new(
        py,
        [vpoc.clone(), vah.clone(), val.clone(), PyFloat::new(py, total).into_any(), node(0),node(1),label(shape.map(|v|v.0)),label(shape.map(|v|v.1))],
    )?;
    Ok(Some(out))
}

/// Exposes the summation alone for differential tests against builtins.sum.
#[pyfunction]
fn cpython_sum(values: &Bound<'_, PyList>) -> PyResult<f64> {
    let values: PyResult<Vec<f64>> = values.iter().map(|x| exact_f64(&x)).collect();
    Ok(cpython_float_sum(&values?))
}

#[cfg(test)]
mod tests {
    use super::cpython_float_sum;
    #[test]
    fn neumaier_preserves_low_order() {
        assert_eq!(cpython_float_sum(&[1e16, 1.0, -1e16]), 1.0);
        assert_eq!(cpython_float_sum(&[1.0, 2.0, 3.0]), 6.0);
    }
}

#[pymodule]
fn rtb_vp_actor(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<state::RustVPCalculator>()?;
    m.add_class::<state::RustKlineVPCalculator>()?;
    m.add_class::<tracker::RustNakedVPOCTracker>()?;
    m.add_function(wrap_pyfunction!(state::batch_trade, m)?)?;
    m.add_function(wrap_pyfunction!(publication::full_publish, m)?)?;
    m.add_function(wrap_pyfunction!(vp_compute_core, m)?)?;
    m.add_function(wrap_pyfunction!(cpython_sum, m)?)?;
    Ok(())
}
