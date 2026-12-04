//! Trapped detector checkpoint skeleton; calculation follows in a later step.
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;

// Ordered price bins and zones preserve Python dict insertion order.
pub(crate) type TrappedState = (Vec<Vec<(f64, f64, f64)>>, Vec<Vec<(f64, f64, f64, i64)>>, Vec<i64>, Vec<Vec<f64>>, Vec<Vec<(f64, i64, i64, i64, f64, f64)>>, Vec<f64>, f64);

pub(crate) struct Trapped { state: TrappedState }
impl Default for Trapped {
    fn default() -> Self {
        Self { state: (vec![Vec::new(); 5], vec![Vec::new(); 5], vec![0; 5], vec![Vec::new(); 5], vec![Vec::new(); 3], vec![0.0; 3], 0.0) }
    }
}
impl Trapped {
    pub(crate) fn seed(&mut self) { *self = Self::default(); }
    pub(crate) fn on_trade(&mut self, price: f64, size: f64, is_buyer_maker: bool) -> PyResult<()> {
        self.state.6 = price;
        let scaled = price / 50.0;
        if scaled.is_nan() {
            return Err(PyValueError::new_err("cannot convert float NaN to integer"));
        }
        if scaled.is_infinite() {
            return Err(PyOverflowError::new_err("cannot convert float infinity to integer"));
        }
        let level = scaled.floor() * 50.0;
        for buf in &mut self.state.0 {
            let index = match buf.iter().position(|entry| entry.0 == level) {
                Some(index) => index,
                None => { buf.push((level, 0.0, 0.0)); buf.len() - 1 }
            };
            if is_buyer_maker {
                buf[index].2 += size;
            } else {
                buf[index].1 += size;
            }
        }
        Ok(())
    }
    pub(crate) fn state(&self) -> TrappedState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: TrappedState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.2.len() != 5 || state.3.len() != 5 || state.4.len() != 3 || state.5.len() != 3 || state.3.iter().zip([96, 64, 24, 42, 30]).any(|(h, n)| h.len() > n) || state.4.iter().zip([96, 64, 24]).any(|(h, n)| h.len() > n) {
            return Err(PyValueError::new_err("invalid trapped state"));
        }
        self.state = state;
        Ok(())
    }
}
