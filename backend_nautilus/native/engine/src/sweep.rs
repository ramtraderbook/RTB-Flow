//! Sweep state skeleton; detection and publication are not ported yet.
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[derive(Default)]
pub(crate) struct Sweep {
    seed_ms: i64,
    window100: Vec<(i64, f64, f64, bool)>,
    recent_sweeps: Vec<(i64, String, f64)>,
    last_sweep: Option<(i64, String, f64)>,
    last_sweep_ts: f64,
    windows: [Vec<(i64, String, f64)>; 3],
    snap_history: [Vec<(f64, u64, u64, u64, f64, f64)>; 3],
    last_snap_ts: [f64; 3],
    ft_candidate: [Option<(String, f64)>; 3],
    ft_pending: [Vec<(String, f64, i64)>; 3],
    ft_last: [Option<f64>; 3],
    last_publish_ts_ms: i64,
}

pub(crate) type SweepState = (i64, Vec<(i64, f64, f64, bool)>, Vec<(i64, String, f64)>, Option<(i64, String, f64)>, f64, Vec<Vec<(i64, String, f64)>>, Vec<Vec<(f64, u64, u64, u64, f64, f64)>>, Vec<f64>, Vec<Option<(String, f64)>>, Vec<Vec<(String, f64, i64)>>, Vec<Option<f64>>, i64);

impl Sweep {
    pub(crate) fn seed(&mut self, start_ms: i64) { self.seed_ms = start_ms; self.last_publish_ts_ms = -250; }
    pub(crate) fn on_trade(&mut self, _ts_ns: i64, _price: f64, _qty: f64, _maker: bool) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    pub(crate) fn on_bar(&mut self, _tf: &str, _ts_ns: i64, _close: f64) -> Vec<(String, Py<PyAny>)> { Vec::new() }
    pub(crate) fn state(&self) -> SweepState {
        (self.seed_ms, self.window100.clone(), self.recent_sweeps.clone(), self.last_sweep.clone(), self.last_sweep_ts, self.windows.to_vec(), self.snap_history.to_vec(), self.last_snap_ts.to_vec(), self.ft_candidate.to_vec(), self.ft_pending.to_vec(), self.ft_last.to_vec(), self.last_publish_ts_ms)
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("seed_ms", self.seed_ms)?; d.set_item("window100", &self.window100)?; d.set_item("recent_sweeps", &self.recent_sweeps)?; d.set_item("last_sweep", &self.last_sweep)?; d.set_item("last_sweep_ts", self.last_sweep_ts)?;
        d.set_item("windows", self.windows.to_vec())?; d.set_item("snap_history", self.snap_history.to_vec())?; d.set_item("last_snap_ts", self.last_snap_ts.to_vec())?; d.set_item("ft_candidate", self.ft_candidate.to_vec())?; d.set_item("ft_pending", self.ft_pending.to_vec())?; d.set_item("ft_last", self.ft_last.to_vec())?; d.set_item("last_publish_ts_ms", self.last_publish_ts_ms)?;
        Ok(d)
    }
    pub(crate) fn restore(&mut self, s: SweepState) {
        self.seed_ms = s.0; self.window100 = s.1; self.recent_sweeps = s.2; self.last_sweep = s.3; self.last_sweep_ts = s.4;
        self.windows = s.5.try_into().unwrap_or_default(); self.snap_history = s.6.try_into().unwrap_or_default(); self.last_snap_ts = s.7.try_into().unwrap_or_default(); self.ft_candidate = s.8.try_into().unwrap_or_default(); self.ft_pending = s.9.try_into().unwrap_or_default(); self.ft_last = s.10.try_into().unwrap_or_default(); self.last_publish_ts_ms = s.11;
    }
}
