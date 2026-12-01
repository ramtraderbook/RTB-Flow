//! Isolated experiment: native per-timeframe block of
//! `VolumeProfileCalculator.get_indicators` (volume_profile.py), bit-identical.
//! Returns False when any input is irregular so the Python code runs instead.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyTuple};

const TAP_TOLERANCE: f64 = 5.0;

fn finite_float(v: &Bound<'_, PyAny>) -> Option<f64> {
    if !v.is_exact_instance_of::<PyFloat>() {
        return None;
    }
    let x: f64 = v.extract().ok()?;
    x.is_finite().then_some(x)
}

/// CPython `round(x, 2)` for finite floats: exact decimal rounding of the
/// binary value with ties to even (same algorithm as the BarStats port).
fn round2(x: f64) -> f64 {
    let scale: u32 = 100;
    let bits = x.to_bits();
    let exponent = ((bits >> 52) & 0x7ff) as u32;
    if exponent >= 1075 {
        return x;
    }
    let fraction = bits & ((1_u64 << 52) - 1);
    let (significand, shift) = if exponent == 0 { (fraction, 1074) } else { ((1_u64 << 52) | fraction, 1075 - exponent) };
    let scaled = u128::from(significand) * u128::from(scale);
    if shift >= 128 {
        return 0.0_f64.copysign(x);
    }
    let whole = scaled >> shift;
    let remainder = scaled - (whole << shift);
    let half = 1_u128 << (shift - 1);
    let integer = whole + u128::from(remainder > half || (remainder == half && whole & 1 == 1));
    if integer <= 1_u128 << 53 {
        return (integer as f64 / f64::from(scale)).copysign(x);
    }
    format!("{x:.2}").parse().expect("finite")
}

fn pct_diff(price: f64, level: f64) -> Option<f64> {
    if level == 0.0 || price == 0.0 {
        return None;
    }
    Some((price - level) / level * 100.0)
}

fn position(price: f64, level: f64) -> Option<&'static str> {
    if price == 0.0 || level == 0.0 {
        None
    } else if price > level {
        Some("ABOVE")
    } else if price < level {
        Some("BELOW")
    } else {
        None
    }
}

fn va_state(price: f64, vah: f64, val: f64) -> Option<&'static str> {
    if price == 0.0 {
        None
    } else if price > vah {
        Some("ABOVE_VA")
    } else if price < val {
        Some("BELOW_VA")
    } else {
        Some("INSIDE_VA")
    }
}

/// `_TapTracker.get` values as f64 (int 0 / int cooldown / float timestamp).
fn tap_value(d: &Bound<'_, PyDict>, key: &Bound<'_, PyAny>, default: f64) -> PyResult<Option<f64>> {
    match d.get_item(key)? {
        None => Ok(Some(default)),
        Some(v) => {
            if let Ok(x) = v.extract::<i64>() {
                if v.is_exact_instance_of::<pyo3::types::PyInt>() && x.unsigned_abs() <= 1 << 53 {
                    return Ok(Some(x as f64));
                }
                return Ok(None);
            }
            Ok(finite_float(&v))
        }
    }
}

/// Fill one timeframe block into `result`. `keys` holds the 13 (kline) or 15
/// (trade) output keys in publication order; `tap_keys` the 3 tap keys.
/// Returns False (nothing written) when the Python path must run instead.
#[pyfunction]
#[pyo3(signature = (result, keys, tap_keys, price, now_s, vp, hvn, lvn, shape, bias, trade_tf, tap_last, tap_cd))]
#[allow(clippy::too_many_arguments)]
fn fill_block<'py>(
    py: Python<'py>,
    result: &Bound<'py, PyDict>,
    keys: &Bound<'py, PyTuple>,
    tap_keys: &Bound<'py, PyTuple>,
    price: &Bound<'py, PyAny>,
    now_s: &Bound<'py, PyAny>,
    vp: &Bound<'py, PyAny>,
    hvn: &Bound<'py, PyAny>,
    lvn: &Bound<'py, PyAny>,
    shape: &Bound<'py, PyAny>,
    bias: &Bound<'py, PyAny>,
    trade_tf: bool,
    tap_last: &Bound<'py, PyDict>,
    tap_cd: &Bound<'py, PyDict>,
) -> PyResult<bool> {
    if !vp.is_truthy()? {
        return Ok(true); // `if vp:` false: nothing published for this tf
    }
    let Ok(vp) = vp.cast_exact::<PyDict>() else { return Ok(false) };
    let field = |k: &str| -> PyResult<Option<f64>> { Ok(vp.get_item(k)?.as_ref().and_then(finite_float)) };
    let (Some(p), Some(now), Some(vpoc), Some(vah), Some(val)) =
        (finite_float(price), finite_float(now_s), field("vpoc")?, field("vah")?, field("val")?)
    else {
        return Ok(false);
    };
    let mut taps = [false; 3];
    let mut lasts = [0.0; 3];
    let mut cds = [0.0; 3];
    for i in 0..3 {
        let k = tap_keys.get_item(i)?;
        let (Some(last), Some(cd)) = (tap_value(tap_last, &k, 0.0)?, tap_value(tap_cd, &k, 180.0)?) else {
            return Ok(false);
        };
        lasts[i] = last;
        cds[i] = cd;
        taps[i] = (now - last) < cd && last > 0.0;
    }
    let k = |i: usize| keys.get_item(i);
    result.set_item(k(0)?, round2(vpoc))?;
    result.set_item(k(1)?, round2(vah))?;
    result.set_item(k(2)?, round2(val))?;
    result.set_item(k(3)?, pct_diff(p, vpoc))?;
    result.set_item(k(4)?, pct_diff(p, vah))?;
    result.set_item(k(5)?, hvn)?;
    result.set_item(k(6)?, lvn)?;
    result.set_item(k(7)?, position(p, vpoc))?;
    result.set_item(k(8)?, position(p, vah))?;
    result.set_item(k(9)?, position(p, val))?;
    result.set_item(k(10)?, va_state(p, vah, val))?;
    let mut next = 11;
    if trade_tf {
        result.set_item(k(11)?, shape)?;
        result.set_item(k(12)?, bias)?;
        next = 13;
    }
    for i in 0..3 {
        result.set_item(k(next + i)?, taps[i])?;
    }
    if trade_tf {
        // _TapTracker.check_tap for each level within tolerance, in order.
        for (i, level) in [vpoc, vah, val].into_iter().enumerate() {
            if (p - level).abs() <= TAP_TOLERANCE && !(now - lasts[i] < cds[i]) {
                tap_last.set_item(tap_keys.get_item(i)?, now_s)?;
            }
        }
    }
    let _ = py;
    Ok(true)
}

#[pyfunction]
fn round_probe(x: f64) -> f64 {
    round2(x)
}

#[pymodule]
fn vp_glue_native_ext(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(fill_block, m)?)?;
    m.add_function(wrap_pyfunction!(round_probe, m)?)?;
    Ok(())
}
