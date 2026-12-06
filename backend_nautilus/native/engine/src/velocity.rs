//! Checkpointable state skeleton for trade velocity.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

pub(crate) type VelocityState = (Option<i64>, u64, Vec<f64>, u64, Option<f64>, Option<f64>);

#[derive(Default)]
pub(crate) struct Velocity { state: VelocityState }
impl Velocity {
    pub(crate) fn state(&self) -> VelocityState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: VelocityState) -> PyResult<()> {
        if state.2.len() > 180 { return Err(PyValueError::new_err("invalid velocity state")); }
        self.state = state; Ok(())
    }
    pub(crate) fn seed(&mut self) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    pub(crate) fn on_trade(&mut self, py: Python<'_>, ts: i128) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let bucket = i64::try_from(ts.div_euclid(10_000_000_000))
            .map_err(|_| pyo3::exceptions::PyOverflowError::new_err("timestamp bucket out of range"))?;
        let Some(current) = self.state.0 else {
            self.state.0 = Some(bucket);
            self.state.1 = 1;
            return Ok(Vec::new());
        };
        if bucket == current {
            self.state.1 += 1;
            return Ok(Vec::new());
        }
        let peak = self.close_bucket(self.state.1)?;
        let gap = bucket - current - 1;
        let capped_gap = gap.min(180);
        for _ in 0..capped_gap { self.close_bucket(0)?; }
        let extra = gap - capped_gap;
        if extra > 0 {
            self.state.3 += extra as u64;
            self.state.4 = Some(0.0);
            self.state.5 = Some(0.0);
        }
        self.state.0 = Some(bucket);
        self.state.1 = 1;
        Ok(vec![
            ("trade_velocity_rate".into(), peak.0.into_pyobject(py)?.into_any().unbind()),
            ("trade_velocity_z".into(), peak.1.into_pyobject(py)?.into_any().unbind()),
            ("trade_velocity_bucket_count".into(), self.state.3.into_pyobject(py)?.into_any().unbind()),
        ])
    }
    fn close_bucket(&mut self, count: u64) -> PyResult<(f64, Option<f64>)> {
        let rate = count as f64 / 10.0;
        if self.state.2.len() == 180 { self.state.2.remove(0); }
        self.state.2.push(rate);
        self.state.3 += 1;
        self.state.4 = Some(rate);
        let z = if self.state.3 < 180 { None } else {
            let mean = super::pynum::pynum_sum(self.state.2.clone(), 0.0) / self.state.2.len() as f64;
            let squares = self.state.2.iter().map(|v| super::pynum::py_pow(v - mean, 2.0)).collect::<PyResult<Vec<_>>>()?;
            let variance = super::pynum::pynum_sum(squares, 0.0) / (self.state.2.len() - 1) as f64;
            let std = super::pynum::py_pow(variance, 0.5)?;
            Some(if std == 0.0 { 0.0 } else { (rate - mean) / std })
        };
        self.state.5 = z;
        Ok((rate, z))
    }
    pub(crate) fn on_bar(&mut self, _tf: &str, _event: i128, _init: i128) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("trade_velocity_rate", self.state.4)?;
        d.set_item("trade_velocity_z", self.state.5)?;
        d.set_item("trade_velocity_bucket_count", self.state.3)?;
        Ok(d)
    }
}
