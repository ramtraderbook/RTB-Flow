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

// Resolve the same dynamic UCRT used by CPython: Rust's statically linked
// math routines can differ by one ulp from ucrtbase.dll on Windows.
#[cfg(windows)]
fn crt_unary(name: &'static [u8], slot: &'static std::sync::OnceLock<unsafe extern "C" fn(f64) -> f64>, x: f64) -> f64 {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetModuleHandleA(name: *const u8) -> *mut std::ffi::c_void;
        fn GetProcAddress(module: *mut std::ffi::c_void, name: *const u8) -> *const std::ffi::c_void;
    }
    let f = slot.get_or_init(|| {
        let address = unsafe { GetProcAddress(GetModuleHandleA(b"ucrtbase.dll\0".as_ptr()), name.as_ptr()) };
        assert!(!address.is_null(), "UCRT function unavailable");
        unsafe { std::mem::transmute(address) }
    });
    unsafe { f(x) }
}
macro_rules! unary {
    ($name:ident, $symbol:literal, $method:ident) => {
        fn $name(x: f64) -> f64 {
            #[cfg(windows)] { static SLOT: std::sync::OnceLock<unsafe extern "C" fn(f64) -> f64> = std::sync::OnceLock::new(); crt_unary(concat!($symbol, "\0").as_bytes(), &SLOT, x) }
            #[cfg(not(windows))] { x.$method() }
        }
    }
}
unary!(crt_log, "log", ln);
unary!(crt_exp, "exp", exp);
unary!(crt_log1p, "log1p", ln_1p);
unary!(crt_sin, "sin", sin);
unary!(crt_cos, "cos", cos);

// CPython 3.14 mathmodule.c Lanczos approximation; keep evaluation order.
const LANCZOS_G: f64 = 6.024680040776729583740234375;
const LANCZOS_NUM: [f64; 13] = [
    23531376880.410759688572007674451636754734846804940,
    42919803642.649098768957899047001988850926355848959,
    35711959237.355668049440185451547166705960488635843,
    17921034426.037209699919755754458931112671403265390,
    6039542586.3520280050642916443072979210699388420708,
    1439720407.3117216736632230727949123939715485786772,
    248874557.86205415651146038641322942321632125127801,
    31426415.585400194380614231628318205362874684987640,
    2876370.6289353724412254090516208496135991145378768,
    186056.26539522349504029498971604569928220784236328,
    8071.6720023658162106380029022722506138218516325024,
    210.82427775157934587250973392071336271166969580291,
    2.5066282746310002701649081771338373386264310793408,
];
const LANCZOS_DEN: [f64; 13] = [0.0, 39916800.0, 120543840.0, 150917976.0, 105258076.0, 45995730.0, 13339535.0, 2637558.0, 357423.0, 32670.0, 1925.0, 66.0, 1.0];
fn lanczos_sum(x: f64) -> f64 {
    let (mut num, mut den) = (0.0, 0.0);
    if x < 5.0 { for i in (0..13).rev() { num = num * x + LANCZOS_NUM[i]; den = den * x + LANCZOS_DEN[i]; } }
    else { for i in 0..13 { num = num / x + LANCZOS_NUM[i]; den = den / x + LANCZOS_DEN[i]; } }
    num / den
}
fn sinpi(x: f64) -> f64 {
    let y = x.abs() % 2.0;
    let n = (2.0 * y).round() as i32;
    let pi = 3.141592653589793238462643383279502884197_f64;
    let r = match n { 0 => crt_sin(pi*y), 1 => crt_cos(pi*(y-0.5)), 2 => crt_sin(pi*(1.0-y)), 3 => -crt_cos(pi*(y-1.5)), 4 => crt_sin(pi*(y-2.0)), _ => unreachable!() };
    1.0_f64.copysign(x) * r
}
fn domain() -> PyErr { pyo3::exceptions::PyValueError::new_err("math domain error") }
fn range() -> PyErr { PyOverflowError::new_err("math range error") }
pub(crate) fn py_lgamma(x: f64) -> PyResult<f64> {
    if !x.is_finite() { return Ok(if x.is_nan() { x } else { f64::INFINITY }); }
    if x == x.floor() && x <= 2.0 { return if x <= 0.0 { Err(domain()) } else { Ok(0.0) }; }
    let absx = x.abs();
    if absx < 1e-20 { return Ok(-crt_log(absx)); }
    let mut r = crt_log(lanczos_sum(absx)) - LANCZOS_G;
    r += (absx - 0.5) * (crt_log(absx + LANCZOS_G - 0.5) - 1.0);
    if x < 0.0 { r = 1.144729885849400174143427351353058711647_f64 - crt_log(sinpi(absx).abs()) - crt_log(absx) - r; }
    if r.is_infinite() { Err(range()) } else { Ok(r) }
}
#[pyfunction] pub(crate) fn _pynum_lgamma(x: f64) -> PyResult<f64> { py_lgamma(x) }
#[pyfunction] pub(crate) fn _pynum_lgamma_parts(x: f64) -> (f64, f64, f64) { let s = lanczos_sum(x); (s, crt_log(s), crt_log(x + LANCZOS_G - 0.5)) }
#[pyfunction] pub(crate) fn _pynum_exp(x: f64) -> PyResult<f64> { let r = crt_exp(x); if r.is_infinite() && x.is_finite() { Err(range()) } else { Ok(r) } }
#[pyfunction] pub(crate) fn _pynum_log(x: f64) -> PyResult<f64> { if x.is_nan() { Ok(x) } else if x <= 0.0 { Err(domain()) } else { Ok(crt_log(x)) } }
#[pyfunction] pub(crate) fn _pynum_log1p(x: f64) -> PyResult<f64> { if x <= -1.0 { Err(domain()) } else { Ok(crt_log1p(x)) } }
#[pyfunction] pub(crate) fn _pynum_math_pow(x: f64, y: f64) -> PyResult<f64> {
    if y == 0.0 || x == 1.0 { return Ok(1.0); }
    if x.is_nan() { return Ok(x); }
    if y.is_nan() { return Ok(y); }
    if x == 0.0 && y < 0.0 && y.is_finite() { return Err(domain()); }
    if x.is_finite() && x < 0.0 && y.is_finite() && y.fract() != 0.0 { return Err(domain()); }
    let r = crt_pow(x, y);
    if r.is_infinite() && x.is_finite() && y.is_finite() { Err(range()) } else { Ok(r) }
}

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
