//! Experimental full-wrapper publication. Time and tap callbacks remain Python-owned.
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyDict, PyFloat, PyList};
use crate::state::{RustVPCalculator, RustKlineVPCalculator};
use crate::tracker::RustNakedVPOCTracker;

#[pyfunction]
pub(crate) fn full_publish<'py>(py: Python<'py>, wrapper: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    let price_obj = wrapper.getattr("_current_price")?;
    let price = crate::exact_f64(&price_obj)?;
    let ts: i64 = wrapper.getattr("_current_ts_ms")?.extract()?;
    let now = if ts != 0 { ts as f64 / 1000.0 } else { 0.0 };
    let now_obj = PyFloat::new(py, now).into_any();
    let taps = wrapper.getattr("_tap")?;
    let trades = wrapper.getattr("_trade_calcs")?.cast_into::<PyDict>()?;
    let klines = wrapper.getattr("_kline_calcs")?.cast_into::<PyDict>()?;
    let result = PyDict::new(py);

    for (index, tf) in ["4h", "1D", "1W", "1M", "6M", "1Y"].iter().enumerate() {
        let trade = index < 3;
        let object = if trade { trades.get_item(*tf)? } else { klines.get_item(*tf)? }
            .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(*tf))?;
        let publication = if trade {
            let calc: PyRef<'_, RustVPCalculator> = object.extract()?;
            calc.publish(py, &price_obj)?
        } else {
            let calc: PyRef<'_, RustKlineVPCalculator> = object.extract()?;
            calc.publish(py, &price_obj)?
        };
        let vp = publication.get_item(0)?.cast_into::<PyDict>()?;
        if vp.is_empty() { continue; }
        let node_offset = 1;
        let level = |key: &str| -> PyResult<Bound<'py, PyAny>> {
            vp.get_item(key)?.ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(key.to_string()))
        };
        let poc = level("vpoc")?;
        let vah = level("vah")?;
        let val = level("val")?;
        let p: f64 = poc.extract()?;
        let h: f64 = vah.extract()?;
        let l: f64 = val.extract()?;
        for (name, value) in [("vpoc", &poc), ("vah", &vah), ("val", &val)] {
            result.set_item(format!("{name}_{tf}"), value.call_method1("__round__", (2,))?)?;
        }
        for (name, v) in [("vpoc", p), ("vah", h)] {
            let key = format!("price_vs_{name}_{tf}_pct");
            if price == 0.0 || v == 0.0 { result.set_item(key, py.None())?; }
            else { result.set_item(key, (price-v)/v*100.0)?; }
        }
        result.set_item(format!("hvn_nearest_{tf}"), publication.get_item(node_offset)?)?;
        result.set_item(format!("lvn_nearest_{tf}"), publication.get_item(node_offset+1)?)?;
        for (name, v) in [("vpoc", p), ("vah", h), ("val", l)] {
            let value = if price == 0.0 || v == 0.0 { None }
                        else if price > v { Some("ABOVE") }
                        else if price < v { Some("BELOW") } else { None };
            result.set_item(format!("{name}_{tf}_position"), value)?;
        }
        let va = if price == 0.0 { None } else if price > h { Some("ABOVE_VA") }
                 else if price < l { Some("BELOW_VA") } else { Some("INSIDE_VA") };
        result.set_item(format!("value_area_state_{tf}"), va)?;
        if trade {
            result.set_item(format!("profile_shape_{tf}"), publication.get_item(3)?)?;
            result.set_item(format!("profile_bias_{tf}"), publication.get_item(4)?)?;
        }
        for name in ["vpoc", "vah", "val"] {
            let key = format!("{name}_{tf}");
            let active = taps.call_method1("is_active", (&key, now))?;
            result.set_item(format!("{key}_tap"), active)?;
        }
        if trade {
            for (name, v) in [("vpoc", p), ("vah", h), ("val", l)] {
                if (price-v).abs() <= 5.0 {
                    taps.call_method1("check_tap", (format!("{name}_{tf}"), price, v, 5.0, now))?;
                }
            }
        }
    }

    let tracker_obj = wrapper.getattr("_naked")?;
    let tracker: PyRef<'_, RustNakedVPOCTracker> = tracker_obj.extract()?;
    let categories = tracker.get_all_by_category(py)?;
    for (output, inputs) in [("daily", vec!["daily", "4h"]), ("weekly", vec!["weekly"]), ("monthly", vec!["monthly"])] {
        let mut rows = Vec::new();
        for input in inputs {
            let list = categories.get_item(input)?.unwrap().cast_into::<PyList>()?;
            for item in list.iter() {
                let dict = item.cast_into::<PyDict>()?;
                let date = dict.get_item("date_formed")?.unwrap().extract::<String>()?;
                rows.push((date, dict));
            }
        }
        if output == "daily" { rows.sort_by(|a,b| a.0.cmp(&b.0)); }
        let list = PyList::empty(py);
        for (_, row) in rows {
            let age = wrapper.call_method1("_calc_age_days", (row.get_item("date_formed")?.unwrap(),))?;
            row.set_item("age_days", age)?;
            list.append(row)?;
        }
        result.set_item(format!("naked_vpocs_{output}"), list)?;
    }
    for (key, value) in tracker.check_naked_vpoc_tap(py, &price_obj, &now_obj, &taps)?.iter() {
        result.set_item(key, value)?;
    }
    let nearest_now = if ts > 0 { Some(&now_obj) } else { None };
    result.set_item("naked_vpoc_nearest", tracker.get_nearest(py, &price_obj, nearest_now)?)?;
    Ok(result)
}
