use pyo3::prelude::*;
use pyo3::types::PyTuple;

#[path = "../../../../backend_nautilus/native/engine/src/extras.rs"]
mod extras;
#[path = "../../../../backend_nautilus/native/engine/src/velocity.rs"]
mod velocity;
#[path = "../../../../backend_nautilus/native/engine/src/pynum.rs"]
mod pynum;
const TF: [(&str, i64); 5] = [("5m", 300), ("15m", 900), ("1h", 3600), ("4h", 14400), ("1D", 86400)];

#[pyclass]
#[derive(Default)]
struct Pair { extras: extras::Extras, velocity: velocity::Velocity }

#[pymethods]
impl Pair {
    #[new]
    fn new() -> Self { Self::default() }
    fn begin(slf: &Bound<'_, Self>, py: Python<'_>, event: i128, init: i128, price: f64, size: f64, maker: bool, tick: &Bound<'_, PyAny>) -> PyResult<(bool, Vec<(String, Py<PyAny>)>)> {
        let effects = slf.borrow_mut().extras.on_trade(py, event, init, price, size, maker)?;
        if !effects.is_empty() { return Ok((true, effects)); }
        // Extraction can run Python: it occurs only after the Extras borrow ends.
        let ts: i128 = tick.getattr("ts_event")?.extract()?;
        let effects = slf.borrow_mut().velocity.on_trade(py, ts)?;
        Ok((false, effects))
    }
    fn dispatch_trade(slf: &Bound<'_, Self>, py: Python<'_>, event: i128, init: i128, price: f64, size: f64, maker: bool, tick: &Bound<'_, PyAny>, apply: &Bound<'_, PyAny>) -> PyResult<()> {
        let effects = slf.borrow_mut().extras.on_trade(py, event, init, price, size, maker)?;
        if !effects.is_empty() { apply.call1((effects,))?; }
        let ts: i128 = tick.getattr("ts_event")?.extract()?;
        let effects = slf.borrow_mut().velocity.on_trade(py, ts)?;
        if !effects.is_empty() { apply.call1((effects,))?; }
        Ok(())
    }
    fn finish(&mut self, py: Python<'_>, ts: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.velocity.on_trade(py, ts) }
    fn extras_on_bar(&mut self, py: Python<'_>, tf: &str, event: i128, init: i128) -> PyResult<Vec<(String, Py<PyAny>)>> { self.extras.on_bar(py, tf, event, init) }
    fn extras_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, pyo3::types::PyDict>> { self.extras.indicators(py) }
    fn velocity_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, pyo3::types::PyDict>> { self.velocity.snapshot(py) }
    fn raw_states(&self) -> (extras::ExtrasState, velocity::VelocityState) { (self.extras.state(), self.velocity.state()) }
}

#[pyfunction]
fn dispatch(callbacks: &Bound<'_, PyTuple>, tick: &Bound<'_, PyAny>) -> PyResult<()> {
    // No engine object or shared borrow is held across host calls.
    for callback in callbacks.iter() {
        callback.call1((tick,))?;
    }
    Ok(())
}

#[pyfunction]
fn primitive(value: i64) -> i64 { value + 1 }

#[pymodule]
fn dispatch_probe(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Pair>()?;
    module.add_function(wrap_pyfunction!(dispatch, module)?)?;
    module.add_function(wrap_pyfunction!(primitive, module)?)?;
    Ok(())
}
