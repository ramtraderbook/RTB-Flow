//! Checkpoint and interface skeleton for the bar-only flow confluence actor.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[derive(Default)]
pub(crate) struct FlowConfluence { warmed: [bool; 5] }

impl FlowConfluence {
    pub(crate) fn seed(&mut self) { self.warmed = [true; 5]; }
    pub(crate) fn state(&self) -> Vec<bool> { self.warmed.to_vec() }
    pub(crate) fn restore(&mut self, state: Vec<bool>) -> PyResult<()> {
        self.warmed = state.try_into().map_err(|_| PyValueError::new_err("invalid flow_confluence state"))?;
        Ok(())
    }
    pub(crate) fn on_bar(&self, py: Python<'_>, inputs: &Bound<'_, PyDict>) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let get = |key: &str| -> PyResult<Bound<'_, PyAny>> {
            Ok(inputs.get_item(key)?.unwrap_or_else(|| py.None().into_bound(py)))
        };
        let cvd_1h = get("cvd_direction_1h")?;
        let cvd_4h = get("cvd_direction_4h")?;
        let mut long: i64 = 0;
        let mut short: i64 = 0;
        if cvd_1h.eq("RISING")? && cvd_4h.eq("RISING")? { long += 1; }
        if cvd_1h.eq("FALLING")? && cvd_4h.eq("FALLING")? { short += 1; }
        let delta = get("delta_dominance_15m")?;
        if delta.eq("BUYERS")? { long += 1; } else if delta.eq("SELLERS")? { short += 1; }
        let value_area = get("value_area_state_4h")?;
        if value_area.eq("ABOVE_VA")? { long += 1; } else if value_area.eq("BELOW_VA")? { short += 1; }
        let vwap = get("vwap_session_position")?;
        if vwap.eq("ABOVE")? { long += 1; } else if vwap.eq("BELOW")? { short += 1; }
        let mut confirm = get("absorption_active_15m")?;
        if confirm.is_none() { confirm = get("volume_15m_unusual")?; }
        if confirm.is_truthy()? {
            if long > short { long += 1; } else if short > long { short += 1; }
        }
        let signal = if long >= 3 && long > short { "LONG" } else if short >= 3 && short > long { "SHORT" } else { "NEUTRAL" };
        Ok(vec![
            ("flow_confluence_long".into(), long.into_pyobject(py)?.into_any().unbind()),
            ("flow_confluence_short".into(), short.into_pyobject(py)?.into_any().unbind()),
            ("flow_confluence_signal".into(), signal.into_pyobject(py)?.into_any().unbind()),
        ])
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for (i, (tf, _)) in super::TF.iter().enumerate() { result.set_item(tf, self.warmed[i])?; }
        Ok(result)
    }
}
