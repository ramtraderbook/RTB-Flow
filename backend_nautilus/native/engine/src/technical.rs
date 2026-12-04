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

#[derive(Default)]
pub(crate) struct DirectAverages {
    count: usize,
    ema: [f64; 3],
    sma_window: std::collections::VecDeque<f64>,
    cross: CrossState,
}

impl DirectAverages {
    pub(crate) fn update(&mut self, close: f64) -> ([Option<f64>; 4], Option<f64>) {
        self.count += 1;
        for (index, period) in [20, 50, 200].iter().enumerate() {
            let alpha = 2.0 / (*period as f64 + 1.0);
            if self.count == 1 { self.ema[index] = close; }
            self.ema[index] = alpha * close + (1.0 - alpha) * self.ema[index];
        }
        if self.sma_window.len() == 50 { self.sma_window.pop_front(); }
        self.sma_window.push_back(close);
        let sma = self.sma_window.iter().sum::<f64>() / self.sma_window.len() as f64;
        let cross = self.cross.update(self.count >= 150, self.ema[0], self.ema[1]);
        ([ (self.count >= 60).then_some(self.ema[0]), (self.count >= 150).then_some(self.ema[1]), (self.count >= 600).then_some(self.ema[2]), (self.count >= 50).then_some(sma) ], cross)
    }
}

#[cfg(test)]
mod tests {
    use super::{CrossState, DirectAverages};

    #[test]
    fn direct_averages_match_nautilus_reference_bits_and_boundaries() {
        use std::process::Command;
        let python = std::env::var("PYO3_PYTHON").expect("PYO3_PYTHON must name the reference interpreter");
        let script = r#"
import struct
from nautilus_trader.indicators.averages import ExponentialMovingAverage, SimpleMovingAverage
from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor, _TFIndicators

def bits(x):
    return '-' if x is None else format(struct.unpack('>Q', struct.pack('>d', x))[0], '016x')
for tape in range(4):
    averages = [ExponentialMovingAverage(20), ExponentialMovingAverage(50), ExponentialMovingAverage(200), SimpleMovingAverage(50)]
    ind = _TFIndicators(tf='5m')
    for i in range(620):
        raw = (1000000 + ((i * 7919) % 701) - 350) if tape == 0 else (800000 if tape == 1 else 900000 + ((i // 35) % 2 * 2 - 1) * (i % 35) * 31)
        close = raw / (10.0 if tape == 3 else 8.0)
        for avg in averages:
            avg.update_raw(close)
        gates = [60, 150, 600, 50]
        values = [avg.value if avg.initialized and i + 1 >= gate else None for avg, gate in zip(averages, gates)]
        cross = TechnicalIndicatorsActor._update_cross(ind, 'prev_ema_20_50_sign', averages[0].initialized and averages[1].initialized and i + 1 >= 150, averages[0].value, averages[1].value)
        print(' '.join(bits(v) for v in values + [cross] + [avg.value for avg in averages]) + ' ' + ''.join('1' if avg.initialized else '0' for avg in averages))
"#;
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let output = Command::new(python).current_dir(root).args(["-B", "-c", script]).output().expect("run Nautilus reference");
        assert!(output.status.success(), "reference failed: {}", String::from_utf8_lossy(&output.stderr));
        let text = String::from_utf8(output.stdout).unwrap();
        let mut lines = text.lines();
        for tape in 0..4 {
            let mut state = DirectAverages::default();
            for i in 0..620 {
                let raw: i64 = if tape == 0 { 1_000_000 + ((i * 7919) % 701) - 350 } else if tape == 1 { 800_000 } else { 900_000 + ((i / 35) % 2 * 2 - 1) * (i % 35) * 31 };
                let (values, cross) = state.update(raw as f64 / if tape == 3 { 10.0 } else { 8.0 });
                let sma = state.sma_window.iter().sum::<f64>() / state.sma_window.len() as f64;
                let mut actual = values.into_iter().chain([cross]).chain(state.ema.into_iter().map(Some)).chain([Some(sma)]).map(|v| v.map_or_else(|| "-".to_owned(), |x| format!("{:016x}", x.to_bits()))).collect::<Vec<_>>().join(" ");
                actual.push(' ');
                for period in [20, 50, 200, 50] { actual.push(if state.count >= period { '1' } else { '0' }); }
                assert_eq!(actual, lines.next().expect("reference row"), "tape {tape}, bar {}", i + 1);
            }
        }
        assert!(lines.next().is_none());
    }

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
