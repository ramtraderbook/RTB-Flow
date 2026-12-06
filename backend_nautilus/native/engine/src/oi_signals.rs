//! OI signal detector state and ordered indicator output.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use crate::pynum::py_fsum_builtin;

type Row = (f64, f64, f64, f64, f64, f64);
pub(crate) type OISignalsState = (Vec<bool>, Vec<Vec<Row>>, Vec<u64>);
pub(crate) struct OISignalsSlot { state: OISignalsState }
impl Default for OISignalsSlot {
    fn default() -> Self { Self { state: (vec![false; 5], vec![Vec::new(); 5], vec![0; 5]) } }
}
impl OISignalsSlot {
    pub(crate) fn seed(&mut self) { self.state.0.fill(true); }
    pub(crate) fn state(&self) -> OISignalsState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: OISignalsState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.2.len() != 5 || state.1.iter().any(|rows| rows.len() > 20) {
            return Err(PyValueError::new_err("invalid oi_signals state"));
        }
        self.state = state; Ok(())
    }
    fn indicators<'py>(&self, py: Python<'py>, i: usize, tf: &str) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        let hist = &self.state.1[i];
        let Some(last) = hist.last() else { return Ok(d); };
        let (mut squeeze, mut streak) = (None, 0usize);
        if hist.len() >= 10 && hist.iter().any(|r| r.0 != 0.0) {
            let ranges: Vec<f64> = hist.iter().filter_map(|r| (r.5 > 0.0).then_some(r.5)).collect();
            let avg = if ranges.is_empty() { 1.0 } else { py_fsum_builtin(&ranges, 0.0) / ranges.len() as f64 };
            for row in hist.iter().rev() { if row.1 < 0.0 && row.5 < avg * 0.5 { streak += 1; } else { break; } }
            squeeze = Some(streak >= 3);
        }
        let (up, down, pos, neg) = (last.1 > 0.0, last.1 < 0.0, last.2 > 0.0, last.2 < 0.0);
        let (rising, falling) = (last.3 > 0.0 && last.4 > last.3, last.3 > 0.0 && last.4 < last.3);
        let alignment = if up && pos && rising { Some("BULLISH") } else if up && neg && falling { Some("BEARISH") } else { None };
        let components = PyDict::new(py);
        components.set_item("oi_rising", up)?;
        components.set_item("delta_direction", if pos { "POSITIVE" } else if neg { "NEGATIVE" } else { "FLAT" })?;
        components.set_item("price_direction", if rising { "UP" } else if falling { "DOWN" } else { "FLAT" })?;
        d.set_item(format!("oi_squeeze_{tf}"), squeeze)?;
        d.set_item(format!("oi_squeeze_{tf}_bars"), streak)?;
        d.set_item(format!("oi_alignment_{tf}"), alignment)?;
        d.set_item(format!("oi_alignment_{tf}_components"), components)?;
        d.set_item(format!("oi_alignment_strength_{tf}"), alignment.map(|_| "STRONG"))?;
        d.set_item(format!("oi_longs_entering_{tf}"), up && pos)?;
        d.set_item(format!("oi_shorts_entering_{tf}"), up && neg)?;
        d.set_item(format!("oi_longs_exiting_{tf}"), down && neg)?;
        d.set_item(format!("oi_shorts_exiting_{tf}"), down && pos)?;
        Ok(d)
    }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, tf: &str, oi: Option<f64>, delta: f64, open: f64, close: f64) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let Some(oi) = oi else { return Ok(Vec::new()); };
        let Some(i) = crate::TF.iter().position(|(name, _)| *name == tf) else { return Ok(Vec::new()); };
        let hist = &mut self.state.1[i];
        let change = hist.last().filter(|row| row.0 > 0.0).map_or(0.0, |row| oi - row.0);
        let range = if open > 0.0 { (close - open).abs() } else { 0.0 };
        if hist.len() == 20 { hist.remove(0); }
        hist.push((oi, change, delta, open, close, range));
        Ok(self.indicators(py, i, tf)?.iter().map(|(k, v)| Ok((k.extract::<String>()?, v.unbind()))).collect::<PyResult<_>>()?)
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, (tf, _)) in crate::TF.iter().enumerate() { result.set_item(tf, self.indicators(py, i, tf)?)?; }
        Ok(result)
    }
}
