//! Liquidation slot; event-driven state mirrors LiquidationCalculator.
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::VecDeque;

const WINDOW_SECONDS: [i64; 5] = [28_800, 57_600, 86_400, 604_800, 2_592_000];
const HISTORY_LENGTHS: [usize; 5] = [96, 64, 24, 42, 30];

#[derive(Clone, Default)]
struct Period {
    long_vol: f64,
    short_vol: f64,
    long_count: u64,
    short_count: u64,
    long_value_usd: f64,
    short_value_usd: f64,
    events: u64,
    open_price: f64,
    close_price: f64,
    high_price: f64,
    low_price: f64,
    first_ts: i64,
    last_ts: i64,
}

#[derive(Clone, Default)]
struct Event {
    timestamp: i64,
    timestamp_s: f64,
    price: f64,
    quantity: f64,
    side: String,
    short: bool,
    value_usd: f64,
    cascade_active: bool,
    cascade_direction: Option<String>,
    cascade_count: usize,
    cascade_volume: f64,
}

pub(crate) struct LiquidationSlot {
    warmed: bool,
    liqs: VecDeque<Event>,
    recent: VecDeque<Event>,
    cascade_buffer: VecDeque<Event>,
    period: [Period; 5],
    windows: [VecDeque<Event>; 5],
    last_event_ts_s: f64,
    has_any_data: bool,
    cascade_buffer_maxlen_warned: bool,
    window_maxlen_warned: [bool; 5],
}

impl Default for LiquidationSlot {
    fn default() -> Self {
        Self {
            warmed: false,
            liqs: VecDeque::new(),
            recent: VecDeque::new(),
            cascade_buffer: VecDeque::new(),
            period: std::array::from_fn(|_| Period::default()),
            windows: std::array::from_fn(|_| VecDeque::new()),
            last_event_ts_s: 0.0,
            has_any_data: false,
            cascade_buffer_maxlen_warned: false,
            window_maxlen_warned: [false; 5],
        }
    }
}

impl LiquidationSlot {
    // First event-ingestion chunk: the snapshot and warning paths are not yet wired.
    fn add_period_event(&mut self, quantity: f64, price: f64, ts_ms: i64, side: &str) {
        self.has_any_data = true;
        let ts_s = if ts_ms > 10_000_000_000 {
            ts_ms as f64 / 1000.0
        } else if ts_ms != 0 {
            ts_ms as f64
        } else {
            self.last_event_ts_s
        };
        let short = side == "BUY";
        let value_usd = quantity * price;
        let event = Event { timestamp: ts_ms, timestamp_s: ts_s, price, quantity,
            side: side.to_owned(), short, value_usd, ..Event::default() };
        self.last_event_ts_s = ts_s;
        if self.liqs.len() == 200 { self.liqs.pop_front(); }
        self.liqs.push_back(event.clone());
        if self.recent.len() == 50 { self.recent.pop_front(); }
        self.recent.push_back(event);
        for period in &mut self.period {
            if period.events == 0 {
                period.open_price = price;
                period.high_price = price;
                period.low_price = price;
                period.first_ts = ts_ms;
            }
            period.close_price = price;
            if period.high_price == 0.0 || price > period.high_price { period.high_price = price; }
            if period.low_price == 0.0 || price < period.low_price { period.low_price = price; }
            period.last_ts = ts_ms;
            period.events += 1;
            if short {
                period.short_vol += quantity;
                period.short_count += 1;
                period.short_value_usd += value_usd;
            } else {
                period.long_vol += quantity;
                period.long_count += 1;
                period.long_value_usd += value_usd;
            }
        }
    }

    pub(crate) fn state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        Ok(PyDict::new(py))
    }
    pub(crate) fn checkpoint(&self) -> (bool,) { (self.warmed,) }
    pub(crate) fn restore(&mut self, state: (bool,)) { self.warmed = state.0; }
}
