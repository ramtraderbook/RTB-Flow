//! Bayesian online changepoint detector with Python-exact arithmetic.
use crate::pynum::{_pynum_exp, _pynum_log, _pynum_log1p, py_lgamma, py_pow};

fn logsumexp(values: &[f64]) -> PyResult<f64> {
    if values.is_empty() { return Ok(f64::NEG_INFINITY); }
    let mut m = values[0];
    for &v in &values[1..] { if v > m { m = v; } }
    if m == f64::NEG_INFINITY { return Ok(m); }
    let mut total = 0.0;
    for &v in values { total += _pynum_exp(v - m)?; }
    Ok(m + _pynum_log(total)?)
}
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

// A missing posterior corresponds to a timeframe not yet observed by the detector.
pub(crate) type Posterior = (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>, u64);
pub(crate) type ChangepointState = (Vec<bool>, Vec<i128>, Vec<Option<Posterior>>);

pub(crate) struct ChangepointSlot { state: ChangepointState }
impl Default for ChangepointSlot {
    fn default() -> Self {
        Self { state: (vec![false; 5], vec![-1; 5], vec![None; 5]) }
    }
}
impl ChangepointSlot {
    pub(crate) fn seed(&mut self) { self.state.0.fill(true); }
    pub(crate) fn on_bar(&mut self, py: Python<'_>, tf: &str, ts_ns: i128, x: f64) -> PyResult<Vec<(String, Py<PyAny>)>> {
        let Some(i) = crate::TF.iter().position(|(name, _)| *name == tf) else { return Ok(Vec::new()); };
        let p = self.state.2[i].get_or_insert_with(|| (vec![0.0], vec![0.0], vec![1.0], vec![1.0], vec![1.0], 0));
        let n = p.0.len();
        let mut g = Vec::with_capacity(n);
        for r in 0..n {
            let (mu, kappa, alpha, beta) = (p.1[r], p.2[r], p.3[r], p.4[r]);
            let nu = 2.0 * alpha;
            let sigma_sq = beta * (kappa + 1.0) / (alpha * kappa);
            let term1 = py_lgamma((nu + 1.0) / 2.0)? - py_lgamma(nu / 2.0)?;
            let term2 = -0.5 * _pynum_log(nu * std::f64::consts::PI * sigma_sq)?;
            let term3 = -((nu + 1.0) / 2.0) * _pynum_log(1.0 + py_pow(x - mu, 2.0)? / (nu * sigma_sq))?;
            g.push(p.0[r] + (term1 + term2 + term3));
        }
        let cp = logsumexp(&g)? + _pynum_log(1.0 / 250.0)?;
        let log_growth = _pynum_log1p(-(1.0 / 250.0))?;
        let (mut logp, mut mu, mut kappa, mut alpha, mut beta) = (vec![cp], vec![0.0], vec![1.0], vec![1.0], vec![1.0]);
        for r in 0..n {
            logp.push(g[r] + log_growth);
            let k = p.2[r] + 1.0;
            mu.push((p.2[r] * p.1[r] + x) / k);
            kappa.push(k);
            alpha.push(p.3[r] + 0.5);
            beta.push(p.4[r] + p.2[r] * py_pow(x - p.1[r], 2.0)? / (2.0 * k));
        }
        if logp.len() > 501 {
            let folded = logsumexp(&logp[500..])?;
            logp.truncate(500); logp.push(folded);
            for values in [&mut mu, &mut kappa, &mut alpha, &mut beta] {
                let last = *values.last().unwrap(); values.truncate(500); values.push(last);
            }
        }
        let norm = logsumexp(&logp)?;
        for v in &mut logp { *v -= norm; }
        *p = (logp, mu, kappa, alpha, beta, p.5 + 1);
        let now = ts_ns.div_euclid(1_000_000);
        if now - self.state.1[i] < 500 { return Ok(Vec::new()); }
        self.state.1[i] = now;
        let names = ["prob", "detected", "run_length"];
        let values: Vec<Py<PyAny>> = if p.5 < 250 {
            vec![py.None(), py.None(), py.None()]
        } else {
            let prob = _pynum_exp(logsumexp(&p.0[..p.0.len().min(4)])?)?;
            let mut max_i = 0;
            for j in 1..p.0.len() { if p.0[j] > p.0[max_i] { max_i = j; } }
            vec![prob.into_pyobject(py)?.into_any().unbind(), (prob >= 0.5).into_pyobject(py)?.to_owned().into_any().unbind(), max_i.into_pyobject(py)?.into_any().unbind()]
        };
        Ok(names.into_iter().zip(values).map(|(name, value)| (format!("changepoint_{name}_{tf}"), value)).collect())
    }
    pub(crate) fn state(&self) -> ChangepointState { self.state.clone() }
    pub(crate) fn restore(&mut self, state: ChangepointState) -> PyResult<()> {
        if state.0.len() != 5 || state.1.len() != 5 || state.2.len() != 5 || state.2.iter().flatten().any(|p| {
            let n = p.0.len();
            n == 0 || n > 501 || p.1.len() != n || p.2.len() != n || p.3.len() != n || p.4.len() != n
        }) {
            return Err(PyValueError::new_err("invalid changepoint state"));
        }
        self.state = state;
        Ok(())
    }
    pub(crate) fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        result.set_item("warmed", &self.state.0)?;
        result.set_item("last_publish_ts_ms", &self.state.1)?;
        result.set_item("posterior", &self.state.2)?;
        Ok(result)
    }
}
