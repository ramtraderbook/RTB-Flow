use pyo3::prelude::*;
use pyo3::types::{PyAny, PyDict, PyList, PyTuple};
use crate::exact_f64;

#[derive(Clone)]
struct Entry { price: f64, timeframe: String, date_formed: String, volume: f64 }

#[pyclass(module = "backend_nautilus.native.vp_native")]
pub struct RustNakedVPOCTracker { categories: [Vec<Entry>; 4] }

impl RustNakedVPOCTracker {
    fn row<'py>(py: Python<'py>, e: &Entry) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("price", e.price)?;
        d.set_item("timeframe", &e.timeframe)?;
        d.set_item("date_formed", &e.date_formed)?;
        d.set_item("volume", e.volume)?;
        Ok(d)
    }
    fn category_list<'py>(py: Python<'py>, values: &[Entry]) -> PyResult<Bound<'py, PyList>> {
        let list = PyList::empty(py);
        for e in values { list.append(Self::row(py, e)?)?; }
        Ok(list)
    }
}

#[pymethods]
impl RustNakedVPOCTracker {
    #[new]
    fn new() -> Self { Self { categories: std::array::from_fn(|_| Vec::new()) } }
    fn __reduce__<'py>(slf: &Bound<'py, Self>, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let inner = slf.borrow();
        let categories = PyList::empty(py);
        for group in &inner.categories {
            let rows = PyList::empty(py);
            for e in group { rows.append((e.price, &e.timeframe, &e.date_formed, e.volume))?; }
            categories.append(rows)?;
        }
        let state = PyDict::new(py);
        state.set_item("categories", categories)?;
        let args = PyTuple::empty(py);
        PyTuple::new(py, [slf.get_type().into_any(), args.into_any(), state.into_any()])
    }

    fn __setstate__(&mut self, state: &Bound<'_, PyDict>) -> PyResult<()> {
        let value = state.get_item("categories")?.ok_or_else(|| pyo3::exceptions::PyValueError::new_err("missing tracker categories"))?;
        let groups: Vec<Vec<(f64, String, String, f64)>> = value.extract()?;
        if groups.len() != 4 { return Err(pyo3::exceptions::PyValueError::new_err("invalid tracker categories")); }
        let mut categories: [Vec<Entry>; 4] = std::array::from_fn(|_| Vec::new());
        for (i, group) in groups.into_iter().enumerate() {
            categories[i] = group.into_iter().map(|(price,timeframe,date_formed,volume)| Entry { price, timeframe, date_formed, volume }).collect();
        }
        self.categories = categories;
        Ok(())
    }

    fn _get_tolerance<'py>(&self, py: Python<'py>, timeframe: &str, price: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        // History supplies numpy.float64, a Python float subclass. Preserve its
        // multiplication semantics, but keep non-floats and nonfinite values closed.
        let value = price.cast::<pyo3::types::PyFloat>().map_err(|_| pyo3::exceptions::PyTypeError::new_err("price must be a float"))?.value();
        if !value.is_finite() { return Err(pyo3::exceptions::PyValueError::new_err("price must be finite")); }
        let pct = match timeframe { "4h" => 0.0003, "1D" => 0.0005, "1W" | "1M" => 0.001, "6M" => 0.0015, "1Y" => 0.002, _ => 0.0005 };
        py.import("operator")?.getattr("mul")?.call1((price, pct))
    }
    pub(crate) fn add(&mut self, price: &Bound<'_, PyAny>, timeframe: String, date_formed: String, volume: &Bound<'_, PyAny>) -> PyResult<()> {
        exact_f64(price)?;
        exact_f64(volume)?;
        let price: f64 = price.call_method1("__round__", (2,))?.extract()?;
        let volume: f64 = volume.call_method1("__round__", (2,))?.extract()?;
        let i = match timeframe.as_str() { "4h" => 0, "1D" => 1, "1W" => 2, _ => 3 };
        let cap = [30, 30, 12, 6][i];
        if self.categories[i].len() >= cap { self.categories[i].remove(0); }
        self.categories[i].push(Entry { price, timeframe, date_formed, volume });
        Ok(())
    }
    #[getter]
    fn _vpocs<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        self.get_all_by_category(py)
    }

    pub(crate) fn get_all_by_category<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        for (i, name) in ["4h", "daily", "weekly", "monthly"].iter().enumerate() {
            d.set_item(name, Self::category_list(py, &self.categories[i])?)?;
        }
        Ok(d)
    }
    fn get_all_flat<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let list = PyList::empty(py);
        for category in &self.categories { for e in category { list.append(Self::row(py, e)?)?; } }
        Ok(list)
    }
    #[pyo3(signature=(current_price, now_ts_s=None))]
    pub(crate) fn get_nearest<'py>(&self, py: Python<'py>, current_price: &Bound<'py, PyAny>, now_ts_s: Option<&Bound<'py, PyAny>>) -> PyResult<Bound<'py, PyAny>> {
        let price = exact_f64(current_price)?;
        let mut nearest: Option<&Entry> = None;
        for entry in self.categories.iter().flatten() {
            if nearest.is_none_or(|old| (price-entry.price).abs() < (price-old.price).abs()) { nearest = Some(entry); }
        }
        let Some(entry) = nearest else { return Ok(py.None().into_bound(py)); };
        let now = match now_ts_s { Some(v) => exact_f64(v)?, None => 0.0 };
        if now <= 0.0 {
            let class = py.import("backend_nautilus.indicators.general.volume_profile")?.getattr("MissingSimTimeError")?;
            let message = "VolumeProfileCalculator.get_nearest() requiere now_ts_s (sim-time) > 0. El Actor siempre lo inyecta desde current_ts_ms/1000 — recibir None/0 indica un wiring bug.";
            return Err(PyErr::from_value(class.call1((message,))?));
        }
        let datetime = py.import("datetime")?;
        let cls = datetime.getattr("datetime")?;
        let tz = datetime.getattr("timezone")?.getattr("utc")?;
        let age = (|| -> PyResult<i64> {
            let formed = cls.call_method1("fromisoformat", (entry.date_formed.replace('Z', "+00:00"),))?;
            let now_dt = cls.call_method1("fromtimestamp", (now, tz))?;
            now_dt.call_method1("__sub__", (formed,))?.getattr("days")?.extract()
        })().unwrap_or(0);
        let distance = pyo3::types::PyFloat::new(py, (price-entry.price).abs()).call_method1("__round__", (2,))?;
        let out = PyDict::new(py);
        out.set_item("price", entry.price)?;
        out.set_item("timeframe", &entry.timeframe)?;
        out.set_item("date_formed", &entry.date_formed)?;
        out.set_item("distance_usd", distance)?;
        out.set_item("age_days", age)?;
        Ok(out.into_any())
    }

    pub(crate) fn check_naked_vpoc_tap<'py>(&self, py: Python<'py>, price: &Bound<'py, PyAny>, now: &Bound<'py, PyAny>, tap: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
        let price = exact_f64(price)?;
        let now = exact_f64(now)?;
        let mut flags = [false; 3];
        for entry in self.categories.iter().flatten() {
            let key = format!("naked_{}", entry.timeframe);
            let touched: bool = tap.call_method1("check_tap", (key, price, entry.price, 5.0, now))?.extract()?;
            if touched {
                let index = match entry.timeframe.as_str() { "4h" | "1D" => 0, "1W" => 1, _ => 2 };
                flags[index] = true;
            }
        }
        let out = PyDict::new(py);
        for (i,key) in ["naked_vpoc_daily_tap", "naked_vpoc_weekly_tap", "naked_vpoc_monthly_tap"].iter().enumerate() { out.set_item(key, flags[i])?; }
        Ok(out)
    }

    pub(crate) fn check_touched<'py>(&mut self, py: Python<'py>, current_price: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyTuple>> {
        let price = exact_f64(current_price)?;
        let removed = PyList::empty(py);
        for category in &mut self.categories {
            let mut retained = Vec::new();
            for e in category.drain(..) {
                let pct = match e.timeframe.as_str() { "4h" => 0.0003, "1D" => 0.0005, "1W" | "1M" => 0.001, "6M" => 0.0015, "1Y" => 0.002, _ => 0.0005 };
                if (price - e.price).abs() <= e.price * pct { removed.append(Self::row(py, &e)?)?; } else { retained.push(e); }
            }
            *category = retained;
        }
        PyTuple::new(py, [removed.into_any(), self.get_all_by_category(py)?.into_any()])
    }
}
