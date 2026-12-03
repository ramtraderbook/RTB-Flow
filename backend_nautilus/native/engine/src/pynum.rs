//! Numeric operations matching CPython float semantics.
use pyo3::exceptions::PyOverflowError;
use pyo3::prelude::*;

pub(crate) fn py_round(x: f64, ndigits: i32) -> PyResult<f64> {
    if !x.is_finite() || x == 0.0 || ndigits > 323 { return Ok(x); }
    if ndigits < -308 { return Ok(0.0_f64.copysign(x)); }
    let rendered = if ndigits >= 0 {
        format!("{:.*}", ndigits as usize, x)
    } else {
        // Fixed decimal output with enough places to represent every binary64
        // exactly; round decimal digits without an intermediate binary scaling.
        let exact = format!("{:.1074}", x.abs());
        let (whole, fraction) = exact.split_once('.').unwrap();
        let k = (-ndigits) as usize;
        let padded = if whole.len() <= k { format!("{:0>width$}", whole, width = k + 1) } else { whole.to_owned() };
        let cut = padded.len() - k;
        let bytes = padded.as_bytes();
        let first = bytes[cut];
        let above = first > b'5' || (first == b'5' && (bytes[cut+1..].iter().any(|b| *b != b'0') || fraction.bytes().any(|b| b != b'0')));
        let tie = first == b'5' && !bytes[cut+1..].iter().any(|b| *b != b'0') && !fraction.bytes().any(|b| b != b'0');
        let mut digits = bytes[..cut].to_vec();
        if above || (tie && (digits[digits.len()-1] - b'0') % 2 == 1) {
            let mut i = digits.len();
            while i > 0 { i -= 1; if digits[i] < b'9' { digits[i] += 1; break; } digits[i] = b'0'; }
            if i == 0 && digits[0] == b'0' { digits.insert(0, b'1'); }
        }
        let integer = String::from_utf8(digits).unwrap();
        format!("{}{}{}", if x.is_sign_negative() { "-" } else { "" }, integer, "0".repeat(k))
    };
    let result: f64 = rendered.parse().expect("decimal float");
    if result.is_infinite() { return Err(PyOverflowError::new_err("rounded value too large to represent")); }
    Ok(result)
}

#[pyfunction]
pub(crate) fn pynum_round(x: f64, ndigits: i32) -> PyResult<f64> { py_round(x, ndigits) }

pub(crate) fn py_fsum_builtin(xs: &[f64], start: f64) -> f64 {
    let mut hi = start;
    let mut lo = 0.0;
    for &x in xs {
        let t = hi + x;
        if hi.abs() >= x.abs() { lo += (hi - t) + x; }
        else { lo += (x - t) + hi; }
        hi = t;
    }
    if lo != 0.0 && lo.is_finite() { hi + lo } else { hi }
}

#[pyfunction]
pub(crate) fn pynum_sum(xs: Vec<f64>, start: f64) -> f64 { py_fsum_builtin(&xs, start) }

#[cfg(windows)]
fn crt_pow(x: f64, y: f64) -> f64 {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetModuleHandleA(name: *const u8) -> *mut std::ffi::c_void;
        fn GetProcAddress(module: *mut std::ffi::c_void, name: *const u8) -> *const std::ffi::c_void;
    }
    let address = unsafe { GetProcAddress(GetModuleHandleA(b"ucrtbase.dll\0".as_ptr()), b"pow\0".as_ptr()) };
    assert!(!address.is_null(), "UCRT pow unavailable");
    let function: unsafe extern "C" fn(f64, f64) -> f64 = unsafe { std::mem::transmute(address) };
    unsafe { function(x, y) }
}
#[cfg(not(windows))]
fn crt_pow(x: f64, y: f64) -> f64 { x.powf(y) }

// Calculator audit: VWAP daily_stats, indicators and advance_trade use
// exponent 0.5 only under `variance > 0.0`; its bootstrap uses exponent 2.0.
// BarStats stddev squares deviations with exponent 2.0. Thus no calculator
// can supply a negative base with a fractional exponent. The test hooks can.
pub(crate) fn py_pow(x: f64, y: f64) -> PyResult<f64> {
    if y == 0.0 || x == 1.0 { return Ok(1.0); }
    if x == 0.0 && y.is_finite() && y < 0.0 {
        return Err(pyo3::exceptions::PyZeroDivisionError::new_err("0.0 cannot be raised to a negative power"));
    }
    if x.is_finite() && x < 0.0 && y.is_finite() && y.fract() != 0.0 {
        return Err(pyo3::exceptions::PyTypeError::new_err("type complex doesn't define __round__ method"));
    }
    let result = crt_pow(x, y);
    if result.is_infinite() && x.is_finite() && y.is_finite() {
        return Err(PyOverflowError::new_err("(34, 'Result too large')"));
    }
    Ok(result)
}

#[pyfunction]
pub(crate) fn pynum_pow(x: f64, y: f64) -> PyResult<f64> { py_pow(x, y) }

pub(crate) fn py_stddev(values: &[f64]) -> PyResult<f64> {
    let n = values.len();
    if n < 2 { return Ok(0.0); }
    let mean = py_fsum_builtin(values, 0.0) / n as f64;
    let mut squares = Vec::with_capacity(n);
    for &value in values { squares.push(py_pow(value - mean, 2.0)?); }
    let variance = py_fsum_builtin(&squares, 0.0) / (n - 1) as f64;
    if variance < 0.0 { return Err(pyo3::exceptions::PyValueError::new_err("math domain error")); }
    Ok(variance.sqrt())
}

#[pyfunction]
pub(crate) fn pynum_stddev(values: Vec<f64>) -> PyResult<f64> { py_stddev(&values) }
