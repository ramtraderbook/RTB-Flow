/// Previous sign for one indicator and timeframe; independent for each cross.
#[derive(Default)]
pub(crate) struct CrossState { prev_sign: Option<i8> }

impl CrossState {
    pub(crate) fn update(&mut self, initialized: bool, a: f64, b: f64) -> Option<f64> {
        if !initialized {
            self.prev_sign = None;
            return None;
        }
        let diff = a - b;
        let sign = if diff > 0.0 { 1 } else if diff < 0.0 { -1 } else { 0 };
        let flag = match self.prev_sign {
            Some(prev) if prev <= 0 && sign > 0 => 1.0,
            Some(prev) if prev >= 0 && sign < 0 => -1.0,
            _ => 0.0,
        };
        self.prev_sign = Some(sign);
        Some(flag)
    }
}

#[cfg(test)]
mod tests {
    use super::CrossState;

    #[test]
    fn initial_and_warmup_reset() {
        let mut s = CrossState::default();
        assert_eq!(s.update(true, 2.0, 1.0), Some(0.0));
        assert_eq!(s.prev_sign, Some(1));
        assert_eq!(s.update(false, 0.0, 0.0), None);
        assert_eq!(s.prev_sign, None);
        assert_eq!(s.update(true, 0.0, 1.0), Some(0.0));
    }

    #[test]
    fn unchanged_and_direct_crosses() {
        let mut s = CrossState::default();
        assert_eq!(s.update(true, 0.0, 1.0), Some(0.0));
        assert_eq!(s.update(true, 0.0, 2.0), Some(0.0));
        assert_eq!(s.update(true, 2.0, 1.0), Some(1.0));
        assert_eq!(s.update(true, 3.0, 1.0), Some(0.0));
        assert_eq!(s.update(true, 0.0, 1.0), Some(-1.0));
    }

    #[test]
    fn equality_and_nan_are_zero_sign() {
        let mut s = CrossState::default();
        assert_eq!(s.update(true, 1.0, 1.0), Some(0.0));
        assert_eq!(s.update(true, 2.0, 1.0), Some(1.0));
        assert_eq!(s.update(true, 1.0, 1.0), Some(0.0));
        assert_eq!(s.update(true, 0.0, 1.0), Some(-1.0));
        assert_eq!(s.update(true, f64::NAN, 1.0), Some(0.0));
        assert_eq!(s.prev_sign, Some(0));
        assert_eq!(s.update(true, 2.0, 1.0), Some(1.0));
    }
}
