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
    summary: Option<ClosedSnapshot>,
}

impl Event {
    fn as_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        result.set_item("timestamp", self.timestamp)?;
        result.set_item("timestamp_s", self.timestamp_s)?;
        result.set_item("price", self.price)?;
        result.set_item("quantity", self.quantity)?;
        result.set_item("side", &self.side)?;
        result.set_item("liq_type", if self.short { "SHORT" } else { "LONG" })?;
        result.set_item("pressure", if self.short { "BULLISH" } else { "BEARISH" })?;
        let signal = if self.short { "SHORT_SQUEEZE" } else { "LONG_SQUEEZE" };
        result.set_item("signal", signal)?;
        result.set_item("raw_signal", signal)?;
        result.set_item("value_usd", self.value_usd)?;
        result.set_item("cascade_active", self.cascade_active)?;
        result.set_item("cascade_direction", &self.cascade_direction)?;
        result.set_item("cascade_count", self.cascade_count)?;
        result.set_item("cascade_volume", self.cascade_volume)?;
        if let Some(summary) = &self.summary {
            result.set_item("readiness", summary.readiness)?;
            result.set_item("confidence_score", summary.confidence)?;
            result.set_item("summary_dominant", summary.summary.raw_dominant)?;
            result.set_item("summary_signal", if summary.readiness == "mature" { summary.summary.raw_signal } else { "BALANCED" })?;
            result.set_item("summary_context", summary.context)?;
            result.set_item("summary_severity", summary.severity)?;
            result.set_item("summary_imbalance_pct", summary.summary.imbalance_pct)?;
            result.set_item("summary_window_label", "8h")?;
            result.set_item("summary_total_count", summary.summary.total_count)?;
            result.set_item("summary_total_value_usd", summary.summary.total_value_usd)?;
        }
        Ok(result)
    }
}

#[derive(Clone, Default)]
struct WindowSummary {
    long_volume: f64,
    short_volume: f64,
    long_count: usize,
    short_count: usize,
    long_value_usd: f64,
    short_value_usd: f64,
    total_volume: f64,
    total_count: usize,
    total_value_usd: f64,
    imbalance_pct: f64,
    raw_dominant: &'static str,
    raw_signal: &'static str,
}

#[derive(Clone, Default)]
struct HistoryEntry {
    total_value_usd: f64,
    total_count: u64,
}

#[derive(Clone, Default)]
struct ClosedSnapshot {
    open_price: f64,
    close_price: f64,
    high_price: f64,
    low_price: f64,
    summary: WindowSummary,
    readiness: &'static str,
    confidence: f64,
    severity: &'static str,
    above_avg: bool,
    price_direction: &'static str,
    context: &'static str,
    raw_context: &'static str,
    bar_range_pct: f64,
    events_per_min: f64,
    value_pct: Option<f64>,
    count_pct: Option<f64>,
}

fn decode_window_summary(value: &Bound<'_, PyAny>) -> PyResult<WindowSummary> {
    let (long_volume, short_volume, long_count, short_count, long_value_usd, short_value_usd,
        total_volume, total_count, total_value_usd, imbalance_pct, dominant, signal):
        (f64, f64, usize, usize, f64, f64, f64, usize, f64, f64, String, String) = value.extract()?;
    fn label(value: &str) -> PyResult<&'static str> {
        match value {
            "" => Ok(""), "LONGS" => Ok("LONGS"), "SHORTS" => Ok("SHORTS"),
            "BALANCED" => Ok("BALANCED"), "LONG_SQUEEZE" => Ok("LONG_SQUEEZE"),
            "SHORT_SQUEEZE" => Ok("SHORT_SQUEEZE"),
            _ => Err(pyo3::exceptions::PyValueError::new_err("invalid summary label")),
        }
    }
    Ok(WindowSummary { long_volume, short_volume, long_count, short_count, long_value_usd,
        short_value_usd, total_volume, total_count, total_value_usd, imbalance_pct,
        raw_dominant: label(&dominant)?, raw_signal: label(&signal)? })
}

fn decode_closed_snapshot(value: &Bound<'_, PyAny>) -> PyResult<ClosedSnapshot> {
    let fields: Vec<Bound<'_, PyAny>> = value.extract()?;
    if fields.len() != 16 { return Err(pyo3::exceptions::PyValueError::new_err("invalid closed snapshot length")); }
    fn label(value: String) -> PyResult<&'static str> {
        match value.as_str() {
            "" => Ok(""), "warming_up" => Ok("warming_up"), "preliminary" => Ok("preliminary"),
            "mature" => Ok("mature"), "WARMING_UP" => Ok("WARMING_UP"), "LOW" => Ok("LOW"),
            "NORMAL" => Ok("NORMAL"), "HIGH" => Ok("HIGH"), "EXTREME" => Ok("EXTREME"),
            "UP" => Ok("UP"), "DOWN" => Ok("DOWN"), "FLAT" => Ok("FLAT"),
            "CONTINUATION" => Ok("CONTINUATION"), "EXHAUSTION" => Ok("EXHAUSTION"),
            "NEUTRAL" => Ok("NEUTRAL"),
            _ => Err(pyo3::exceptions::PyValueError::new_err("invalid snapshot label")),
        }
    }
    Ok(ClosedSnapshot { open_price: fields[0].extract()?, close_price: fields[1].extract()?,
        high_price: fields[2].extract()?, low_price: fields[3].extract()?,
        summary: decode_window_summary(&fields[4])?, readiness: label(fields[5].extract()?)?,
        confidence: fields[6].extract()?, severity: label(fields[7].extract()?)?,
        above_avg: fields[8].extract()?, price_direction: label(fields[9].extract()?)?,
        context: label(fields[10].extract()?)?, raw_context: label(fields[11].extract()?)?,
        bar_range_pct: fields[12].extract()?, events_per_min: fields[13].extract()?,
        value_pct: fields[14].extract()?, count_pct: fields[15].extract()? })
}

fn decode_event(value: &Bound<'_, PyAny>) -> PyResult<Event> {
    let (timestamp, timestamp_s, price, quantity, side, short, value_usd, cascade_active,
        cascade_direction, cascade_count, cascade_volume, summary):
        (i64, f64, f64, f64, String, bool, f64, bool, Option<String>, usize, f64, Option<Bound<'_, PyAny>>) = value.extract()?;
    Ok(Event { timestamp, timestamp_s, price, quantity, side, short, value_usd,
        cascade_active, cascade_direction, cascade_count, cascade_volume,
        summary: summary.as_ref().map(decode_closed_snapshot).transpose()? })
}

fn decode_period(value: &Bound<'_, PyAny>) -> PyResult<Period> {
    let fields: Vec<Bound<'_, PyAny>> = value.extract()?;
    if fields.len() != 13 { return Err(pyo3::exceptions::PyValueError::new_err("invalid period length")); }
    Ok(Period { long_vol: fields[0].extract()?, short_vol: fields[1].extract()?,
        long_count: fields[2].extract()?, short_count: fields[3].extract()?,
        long_value_usd: fields[4].extract()?, short_value_usd: fields[5].extract()?,
        events: fields[6].extract()?, open_price: fields[7].extract()?,
        close_price: fields[8].extract()?, high_price: fields[9].extract()?,
        low_price: fields[10].extract()?, first_ts: fields[11].extract()?, last_ts: fields[12].extract()? })
}

fn decode_history_entry(value: &Bound<'_, PyAny>) -> PyResult<HistoryEntry> {
    let (total_value_usd, total_count): (f64, u64) = value.extract()?;
    Ok(HistoryEntry { total_value_usd, total_count })
}

pub(crate) fn decode_slot(value: &Bound<'_, PyAny>) -> PyResult<LiquidationSlot> {
    fn events(value: &Bound<'_, PyAny>) -> PyResult<VecDeque<Event>> {
        value.extract::<Vec<Bound<'_, PyAny>>>()?.iter().map(decode_event).collect()
    }
    fn array<T>(values: Vec<T>) -> PyResult<[T; 5]> {
        values.try_into().map_err(|_| pyo3::exceptions::PyValueError::new_err("expected five entries"))
    }
    let fields: Vec<Bound<'_, PyAny>> = value.extract()?;
    if fields.len() != 14 { return Err(pyo3::exceptions::PyValueError::new_err("invalid slot length")); }
    let period = array(fields[6].extract::<Vec<Bound<'_, PyAny>>>()?.iter().map(decode_period).collect::<PyResult<Vec<_>>>()?)?;
    let windows = array(fields[7].extract::<Vec<Bound<'_, PyAny>>>()?.iter().map(events).collect::<PyResult<Vec<_>>>()?)?;
    let history = array(fields[8].extract::<Vec<Bound<'_, PyAny>>>()?.iter().map(|entries| {
        entries.extract::<Vec<Bound<'_, PyAny>>>()?.iter().map(decode_history_entry).collect::<PyResult<VecDeque<_>>>()
    }).collect::<PyResult<Vec<_>>>()?)?;
    let last_closed = array(fields[9].extract::<Vec<Bound<'_, PyAny>>>()?.iter().map(decode_closed_snapshot).collect::<PyResult<Vec<_>>>()?)?;
    Ok(LiquidationSlot { warmed: fields[0].extract()?, actor_has_data: fields[1].extract()?,
        last_publish_ms: fields[2].extract()?, liqs: events(&fields[3])?, recent: events(&fields[4])?,
        cascade_buffer: events(&fields[5])?, period, windows, history, last_closed,
        last_event_ts_s: fields[10].extract()?, has_any_data: fields[11].extract()?,
        cascade_buffer_maxlen_warned: fields[12].extract()?, window_maxlen_warned: array(fields[13].extract()?)? })
}

struct Classification {
    value_pct: f64,
    count_pct: f64,
    readiness: &'static str,
    confidence: f64,
    severity: &'static str,
    above_avg: bool,
}

fn classify(history: &VecDeque<HistoryEntry>, total_count: u64, total_value: f64) -> Classification {
    let n = history.len();
    let rank = |count: usize| if n == 0 { 0.0 } else { (count as f64 / n as f64) * 100.0 };
    let value_pct = rank(history.iter().filter(|h| h.total_value_usd < total_value).count());
    let count_pct = rank(history.iter().filter(|h| h.total_count < total_count).count());
    let score = if count_pct > value_pct { count_pct } else { value_pct };
    let readiness = if n < 1 || total_count < 2 { "warming_up" }
        else if n < 5 || total_count < 3 { "preliminary" } else { "mature" };
    let confidence = if readiness == "warming_up" { 0.0 } else {
        let bars = (n as f64 / 5.0).min(1.0);
        let count = (total_count as f64 / 3.0).min(1.0);
        crate::pynum::py_round(((0.5 * bars) + (0.35 * count) + (0.15 * bars)) * 100.0, 1)
            .expect("one-place confidence rounding")
    };
    let severity = if total_count == 0 && total_value <= 0.0 { "WARMING_UP" }
        else if readiness == "warming_up" { "WARMING_UP" }
        else if readiness == "preliminary" { "LOW" }
        else if n < 5 {
            if total_count >= 10 { "EXTREME" } else if total_count >= 5 { "HIGH" }
            else if total_count >= 2 { "NORMAL" } else { "LOW" }
        } else if score >= 90.0 { "EXTREME" } else if score >= 75.0 { "HIGH" }
        else if score >= 50.0 { "NORMAL" } else { "LOW" };
    let values: Vec<f64> = history.iter().skip(n.saturating_sub(5)).map(|h| h.total_value_usd).collect();
    let average = if values.is_empty() { 0.0 } else {
        crate::pynum::py_fsum_builtin(&values, 0.0) / values.len() as f64
    };
    Classification { value_pct, count_pct, readiness, confidence, severity,
        above_avg: readiness == "mature" && average > 0.0 && total_value > average * 1.5 }
}

pub(crate) struct LiquidationSlot {
    warmed: bool,
    pub(crate) actor_has_data: bool,
    pub(crate) last_publish_ms: i128,
    liqs: VecDeque<Event>,
    recent: VecDeque<Event>,
    cascade_buffer: VecDeque<Event>,
    period: [Period; 5],
    windows: [VecDeque<Event>; 5],
    history: [VecDeque<HistoryEntry>; 5],
    last_closed: [ClosedSnapshot; 5],
    last_event_ts_s: f64,
    has_any_data: bool,
    cascade_buffer_maxlen_warned: bool,
    window_maxlen_warned: [bool; 5],
}

impl Default for LiquidationSlot {
    fn default() -> Self {
        Self {
            warmed: false,
            actor_has_data: false,
            last_publish_ms: -250,
            liqs: VecDeque::new(),
            recent: VecDeque::new(),
            cascade_buffer: VecDeque::new(),
            period: std::array::from_fn(|_| Period::default()),
            windows: std::array::from_fn(|_| VecDeque::new()),
            history: std::array::from_fn(|_| VecDeque::new()),
            last_closed: std::array::from_fn(|_| ClosedSnapshot::default()),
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

    fn prune(queue: &mut VecDeque<Event>, cutoff: f64) {
        while queue.front().is_some_and(|event| event.timestamp_s < cutoff) {
            queue.pop_front();
        }
    }

    // Snapshot aggregation follows Python's grouping and addition order.
    fn aggregate_window(&mut self, i: usize, now_ts_s: f64) -> WindowSummary {
        let window = &mut self.windows[i];
        Self::prune(window, now_ts_s - WINDOW_SECONDS[i] as f64);
        let sum = |short: bool, value_usd: bool| {
            let values: Vec<f64> = window.iter().filter(|e| e.short == short)
                .map(|e| if value_usd { e.value_usd } else { e.quantity }).collect();
            crate::pynum::py_fsum_builtin(&values, 0.0)
        };
        let long_volume = sum(false, false);
        let short_volume = sum(true, false);
        let long_count = window.iter().filter(|e| !e.short).count();
        let short_count = window.iter().filter(|e| e.short).count();
        let long_value_usd = sum(false, true);
        let short_value_usd = sum(true, true);
        let total_volume = long_volume + short_volume;
        let total_count = long_count + short_count;
        let total_value_usd = long_value_usd + short_value_usd;
        let raw_dominant = if long_value_usd > short_value_usd * 1.5 { "LONGS" }
            else if short_value_usd > long_value_usd * 1.5 { "SHORTS" }
            else { "BALANCED" };
        let raw_signal = match raw_dominant { "LONGS" => "LONG_SQUEEZE", "SHORTS" => "SHORT_SQUEEZE", _ => "BALANCED" };
        let imbalance_pct = if total_value_usd > 0.0 {
            ((short_value_usd - long_value_usd) / total_value_usd) * 100.0
        } else { 0.0 };
        WindowSummary { long_volume, short_volume, long_count, short_count,
            long_value_usd, short_value_usd, total_volume, total_count,
            total_value_usd, imbalance_pct, raw_dominant, raw_signal }
    }

    fn window_snapshot(&mut self, i: usize, now_ts_s: f64) -> ClosedSnapshot {
        let mut summary = self.aggregate_window(i, now_ts_s);
        let classification = classify(&self.history[i], summary.total_count as u64, summary.total_value_usd);
        let old = &self.last_closed[i];
        let mut open = old.open_price;
        let mut close = old.close_price;
        if open == 0.0 { open = self.windows[i].front().map_or(0.0, |event| event.price); }
        if close == 0.0 { close = self.windows[i].back().map_or(0.0, |event| event.price); }
        let direction = if open > 0.0 && close > 0.0 {
            if close > open { "UP" } else if close < open { "DOWN" } else { "FLAT" }
        } else { "FLAT" };
        let raw_context = match (summary.raw_dominant, direction) {
            ("LONGS", "DOWN") | ("SHORTS", "UP") => "CONTINUATION",
            ("LONGS", "UP") | ("SHORTS", "DOWN") => "EXHAUSTION",
            _ => "NEUTRAL",
        };
        let round = |value, digits| crate::pynum::py_round(value, digits).expect("fixed decimal rounding");
        let range = if open > 0.0 && close > 0.0 { (close - open).abs() / open * 100.0 } else { 0.0 };
        let events_per_min = summary.total_count as f64 / (WINDOW_SECONDS[i] as f64 / 60.0);
        let mature = classification.readiness == "mature";
        summary.long_volume = round(summary.long_volume, 6);
        summary.short_volume = round(summary.short_volume, 6);
        summary.long_value_usd = round(summary.long_value_usd, 2);
        summary.short_value_usd = round(summary.short_value_usd, 2);
        summary.total_volume = round(summary.total_volume, 6);
        summary.total_value_usd = round(summary.total_value_usd, 2);
        summary.imbalance_pct = round(summary.imbalance_pct, 2);
        let snapshot = ClosedSnapshot { open_price: 0.0, close_price: 0.0, high_price: 0.0, low_price: 0.0,
            summary, readiness: classification.readiness, confidence: classification.confidence,
            severity: classification.severity, above_avg: classification.above_avg,
            price_direction: direction, context: if mature { raw_context } else { "NEUTRAL" },
            raw_context, bar_range_pct: round(range, 3), events_per_min: round(events_per_min, 2),
            value_pct: if mature { Some(round(classification.value_pct, 1)) } else { None },
            count_pct: if mature { Some(round(classification.count_pct, 1)) } else { None } };
        self.last_closed[i] = snapshot.clone();
        snapshot
    }

    fn detect_cascade(&mut self, now_ts_s: Option<f64>) -> (bool, Option<&'static str>, f64, usize) {
        let now = now_ts_s.unwrap_or(self.last_event_ts_s);
        Self::prune(&mut self.cascade_buffer, now - 60.0);
        let longs: Vec<&Event> = self.cascade_buffer.iter().filter(|item| !item.short).collect();
        let shorts: Vec<&Event> = self.cascade_buffer.iter().filter(|item| item.short).collect();
        if longs.len() < 10 && shorts.len() < 10 { return (false, None, 0.0, 0); }
        let long_wins = if longs.len() != shorts.len() { longs.len() > shorts.len() } else {
            let long_values: Vec<f64> = longs.iter().map(|event| event.value_usd).collect();
            let short_values: Vec<f64> = shorts.iter().map(|event| event.value_usd).collect();
            crate::pynum::py_fsum_builtin(&long_values, 0.0) >= crate::pynum::py_fsum_builtin(&short_values, 0.0)
        };
        let selected = if long_wins { &longs } else { &shorts };
        let quantities: Vec<f64> = selected.iter().map(|event| event.quantity).collect();
        let volume = crate::pynum::py_round(crate::pynum::py_fsum_builtin(&quantities, 0.0), 6)
            .expect("six-place float rounding");
        (true, Some(if long_wins { "LONG_LIQUIDATION" } else { "SHORT_LIQUIDATION" }), volume, selected.len())
    }

    fn add_windows(&mut self) -> (bool, bool) {
        let mut event = self.recent.back().expect("event already appended").clone();
        let ts_s = event.timestamp_s;
        Self::prune(&mut self.cascade_buffer, ts_s - 60.0);
        if self.cascade_buffer.len() == 500 { self.cascade_buffer.pop_front(); }
        self.cascade_buffer.push_back(event.clone());
        let cascade_warning = self.cascade_buffer.len() == 500 && !self.cascade_buffer_maxlen_warned;
        self.cascade_buffer_maxlen_warned |= cascade_warning;

        let (active, direction, volume, count) = self.detect_cascade(Some(ts_s));
        event.cascade_active = active;
        event.cascade_direction = direction.map(str::to_owned);
        event.cascade_count = count;
        event.cascade_volume = volume;
        *self.liqs.back_mut().expect("event already appended") = event.clone();
        *self.recent.back_mut().expect("event already appended") = event.clone();
        let mut window_warning = false;
        for (i, window) in self.windows.iter_mut().enumerate() {
            Self::prune(window, ts_s - WINDOW_SECONDS[i] as f64);
            let cap = WINDOW_SECONDS[i] as usize * 2;
            if window.len() == cap { window.pop_front(); }
            window.push_back(event.clone());
            if window.len() == cap && !self.window_maxlen_warned[i] {
                self.window_maxlen_warned[i] = true;
                window_warning = true;
            }
        }
        (cascade_warning, window_warning)
    }

    pub(crate) fn add(&mut self, quantity: f64, price: f64, ts_ms: i64, side: &str) -> (bool, bool) {
        self.add_period_event(quantity, price, ts_ms, side);
        let warnings = self.add_windows();
        let summary = self.window_snapshot(0, self.last_event_ts_s);
        self.liqs.back_mut().expect("event already appended").summary = Some(summary.clone());
        self.recent.back_mut().expect("event already appended").summary = Some(summary);
        warnings
    }

    pub(crate) fn close_period(&mut self, tf: &str, bar_open: f64, bar_close: f64) {
        let Some(i) = ["5m", "15m", "1h", "4h", "1D"].iter().position(|name| *name == tf) else { return; };
        let period = &self.period[i];
        let open = if bar_open != 0.0 { bar_open } else if period.open_price != 0.0 { period.open_price } else { bar_close };
        let close = if bar_close != 0.0 { bar_close } else { period.close_price };
        let high = if period.high_price != 0.0 { period.high_price } else { open.max(close) };
        let low = if period.low_price != 0.0 { period.low_price } else { open.min(close) };
        let count = period.long_count + period.short_count;
        let value = period.long_value_usd + period.short_value_usd;
        let volume = period.long_vol + period.short_vol;
        let dominant = if period.long_value_usd > period.short_value_usd * 1.5 { "LONGS" }
            else if period.short_value_usd > period.long_value_usd * 1.5 { "SHORTS" } else { "BALANCED" };
        let signal = match dominant { "LONGS" => "LONG_SQUEEZE", "SHORTS" => "SHORT_SQUEEZE", _ => "BALANCED" };
        let direction = if open > 0.0 && close > 0.0 { if close > open { "UP" } else if close < open { "DOWN" } else { "FLAT" } } else { "FLAT" };
        let context = match (dominant, direction) { ("LONGS", "DOWN") | ("SHORTS", "UP") => "CONTINUATION", ("LONGS", "UP") | ("SHORTS", "DOWN") => "EXHAUSTION", _ => "NEUTRAL" };
        let classification = classify(&self.history[i], count, value);
        let mature = classification.readiness == "mature";
        let round = |v, digits| crate::pynum::py_round(v, digits).expect("fixed decimal rounding");
        let duration = if period.first_ts != 0 && period.last_ts != 0 { (period.last_ts as i128 - period.first_ts as i128).max(0) as f64 / 1000.0 } else { WINDOW_SECONDS[i] as f64 };
        let summary = WindowSummary { long_volume: round(period.long_vol, 6), short_volume: round(period.short_vol, 6), long_count: period.long_count as usize, short_count: period.short_count as usize,
            long_value_usd: round(period.long_value_usd, 2), short_value_usd: round(period.short_value_usd, 2), total_volume: round(volume, 6), total_count: count as usize, total_value_usd: round(value, 2),
            imbalance_pct: round(if value > 0.0 { (period.short_value_usd - period.long_value_usd) / value * 100.0 } else { 0.0 }, 2), raw_dominant: dominant, raw_signal: signal };
        let snapshot = ClosedSnapshot { open_price: round(open, 2), close_price: round(close, 2), high_price: round(high, 2), low_price: round(low, 2), summary,
            readiness: classification.readiness, confidence: classification.confidence, severity: classification.severity, above_avg: classification.above_avg, price_direction: direction,
            context: if mature { context } else { "NEUTRAL" }, raw_context: context,
            bar_range_pct: round(if open > 0.0 && close > 0.0 { (close - open).abs() / open * 100.0 } else { 0.0 }, 3),
            events_per_min: round(if duration > 0.0 { count as f64 / (duration / 60.0) } else { 0.0 }, 2),
            value_pct: if mature { Some(round(classification.value_pct, 1)) } else { None }, count_pct: if mature { Some(round(classification.count_pct, 1)) } else { None } };
        if self.history[i].len() == HISTORY_LENGTHS[i] { self.history[i].pop_front(); }
        self.history[i].push_back(HistoryEntry { total_value_usd: snapshot.summary.total_value_usd, total_count: count });
        self.last_closed[i] = snapshot;
        self.period[i] = Period::default();
    }

    pub(crate) fn none_snapshot<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for key in ["liq_cascade_active", "liq_cascade_direction", "liq_cascade_volume", "liq_cascade_count", "liq_recent_list"] {
            result.set_item(key, py.None())?;
        }
        for tf in ["5m", "15m", "1h", "4h", "1D"] {
            for base in [
                "liq_long_volume", "liq_short_volume", "liq_long_count", "liq_short_count",
                "liq_long_value_usd", "liq_short_value_usd", "liq_total_volume", "liq_total_count",
                "liq_total_value_usd", "liq_imbalance_pct", "liq_readiness", "liq_confidence_score",
                "liq_raw_dominant", "liq_raw_signal", "liq_raw_context", "liq_dominant", "liq_signal",
                "liq_severity", "liq_context", "liq_price_direction", "liq_bar_range_pct", "liq_events_per_min",
                "liq_above_avg", "liq_history_bars", "liq_window_label", "liq_percentile_ready",
                "liq_value_percentile", "liq_count_percentile",
            ] {
                result.set_item(format!("{base}_{tf}"), py.None())?;
            }
        }
        Ok(result)
    }

    pub(crate) fn state<'py>(&mut self, py: Python<'py>, now: Option<f64>) -> PyResult<Bound<'py, PyDict>> {
        if !self.has_any_data && self.history.iter().all(VecDeque::is_empty) {
            return Self::none_snapshot(py);
        }
        let (active, direction, volume, count) = self.detect_cascade(now);
        let result = PyDict::new(py);
        result.set_item("liq_cascade_active", active)?;
        result.set_item("liq_cascade_direction", direction)?;
        result.set_item("liq_cascade_volume", volume)?;
        result.set_item("liq_cascade_count", count)?;
        let recent = pyo3::types::PyList::empty(py);
        for event in &self.recent { recent.append(event.as_dict(py)?)?; }
        result.set_item("liq_recent_list", recent)?;
        let round = |value, digits| crate::pynum::py_round(if value == 0.0 { 0.0 } else { value }, digits);
        for (i, tf) in ["5m", "15m", "1h", "4h", "1D"].iter().enumerate() {
            let period = &self.period[i];
            let last = &self.last_closed[i];
            let current = period.events > 0;
            let (long_vol, short_vol, long_count, short_count, long_value, short_value) = if current {
                (period.long_vol, period.short_vol, period.long_count, period.short_count, period.long_value_usd, period.short_value_usd)
            } else {
                (last.summary.long_volume, last.summary.short_volume, last.summary.long_count as u64, last.summary.short_count as u64, last.summary.long_value_usd, last.summary.short_value_usd)
            };
            let total_volume = if current { long_vol + short_vol } else { last.summary.total_volume };
            let total_count = long_count + short_count;
            let total_value = if current { long_value + short_value } else { last.summary.total_value_usd };
            let dominant = if current {
                if long_value > short_value * 1.5 { "LONGS" } else if short_value > long_value * 1.5 { "SHORTS" } else { "BALANCED" }
            } else if last.summary.raw_dominant.is_empty() { "BALANCED" } else { last.summary.raw_dominant };
            let raw_signal = match dominant { "LONGS" => "LONG_SQUEEZE", "SHORTS" => "SHORT_SQUEEZE", _ => "BALANCED" };
            let classification = classify(&self.history[i], total_count, total_value);
            let mature = classification.readiness == "mature";
            let price_direction = if current {
                if period.close_price > period.open_price { "UP" } else if period.close_price < period.open_price { "DOWN" } else { "FLAT" }
            } else if last.price_direction.is_empty() { "FLAT" } else { last.price_direction };
            let raw_context = if current { match (dominant, price_direction) {
                ("LONGS", "DOWN") | ("SHORTS", "UP") => "CONTINUATION",
                ("LONGS", "UP") | ("SHORTS", "DOWN") => "EXHAUSTION", _ => "NEUTRAL",
            }} else if last.raw_context.is_empty() { "NEUTRAL" } else { last.raw_context };
            let imbalance = if current { if total_value > 0.0 { ((short_value-long_value)/total_value)*100.0 } else { 0.0 } } else { last.summary.imbalance_pct };
            let range = if current { if period.open_price > 0.0 && period.close_price > 0.0 { (period.close_price-period.open_price).abs()/period.open_price*100.0 } else { 0.0 } } else { last.bar_range_pct };
            let duration = if period.first_ts != 0 && period.last_ts != 0 { ((period.last_ts as i128 - period.first_ts as i128).max(0) as f64) / 1000.0 } else { WINDOW_SECONDS[i] as f64 };
            let rate = if current { if duration > 0.0 { total_count as f64 / (duration / 60.0) } else { 0.0 } } else { last.events_per_min };
            macro_rules! put { ($name:literal,$value:expr) => { result.set_item(format!(concat!("liq_", $name, "_{}"),tf), $value)? }; }
            put!("long_volume", round(long_vol,6)?); put!("short_volume", round(short_vol,6)?);
            put!("long_count",long_count); put!("short_count",short_count);
            put!("long_value_usd",round(long_value,2)?); put!("short_value_usd",round(short_value,2)?);
            put!("total_volume",round(total_volume,6)?); put!("total_count",total_count);
            put!("total_value_usd",round(total_value,2)?); put!("imbalance_pct",round(imbalance,2)?);
            put!("readiness",classification.readiness); put!("confidence_score",round(if current { 0.0 } else { last.confidence },1)?);
            put!("raw_dominant",dominant); put!("raw_signal",raw_signal); put!("raw_context",raw_context);
            let snapshot_mature = if current { mature } else { last.readiness == "mature" };
            put!("dominant",if snapshot_mature { dominant } else { "BALANCED" }); put!("signal",if snapshot_mature { raw_signal } else { "BALANCED" });
            put!("severity",classification.severity); put!("context",if snapshot_mature { raw_context } else { "NEUTRAL" });
            put!("price_direction",price_direction); put!("bar_range_pct",round(range,3)?); put!("events_per_min",round(rate,2)?);
            put!("above_avg",classification.above_avg); put!("history_bars",self.history[i].len());
            put!("window_label",["8h","16h","1d","7d","1m"][i]); put!("percentile_ready",mature);
            put!("value_percentile",if mature { Some(round(classification.value_pct,1)?) } else { None });
            put!("count_percentile",if mature { Some(round(classification.count_pct,1)?) } else { None });
        }
        Ok(result)
    }
    pub(crate) fn checkpoint<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
        use pyo3::types::{PyList, PyTuple};
        macro_rules! tuple {
            ($py:expr; $($value:expr),* $(,)?) => {{
                let items: Vec<Bound<'py, PyAny>> = vec![$($value.into_pyobject($py)?.as_any().clone()),*];
                PyTuple::new($py, items)?
            }};
        }
        fn summary<'py>(py: Python<'py>, s: &WindowSummary) -> PyResult<Bound<'py, PyTuple>> {
            Ok(tuple!(py; s.long_volume, s.short_volume, s.long_count, s.short_count,
                s.long_value_usd, s.short_value_usd, s.total_volume, s.total_count,
                s.total_value_usd, s.imbalance_pct, s.raw_dominant, s.raw_signal))
        }
        fn closed<'py>(py: Python<'py>, s: &ClosedSnapshot) -> PyResult<Bound<'py, PyTuple>> {
            Ok(tuple!(py; s.open_price, s.close_price, s.high_price, s.low_price,
                summary(py, &s.summary)?, s.readiness, s.confidence, s.severity,
                s.above_avg, s.price_direction, s.context, s.raw_context,
                s.bar_range_pct, s.events_per_min, s.value_pct, s.count_pct))
        }
        fn event<'py>(py: Python<'py>, e: &Event) -> PyResult<Bound<'py, PyTuple>> {
            let snapshot = match &e.summary {
                Some(s) => closed(py, s)?.into_any(),
                None => py.None().into_bound(py),
            };
            Ok(tuple!(py; e.timestamp, e.timestamp_s, e.price, e.quantity, e.side.as_str(),
                e.short, e.value_usd, e.cascade_active, e.cascade_direction.as_deref(),
                e.cascade_count, e.cascade_volume, snapshot))
        }
        fn events<'py>(py: Python<'py>, values: &VecDeque<Event>) -> PyResult<Bound<'py, PyList>> {
            PyList::new(py, values.iter().map(|e| event(py, e)).collect::<PyResult<Vec<_>>>()?)
        }
        let periods = PyList::new(py, self.period.iter().map(|p| {
            Ok(tuple!(py; p.long_vol, p.short_vol, p.long_count, p.short_count,
                p.long_value_usd, p.short_value_usd, p.events, p.open_price,
                p.close_price, p.high_price, p.low_price, p.first_ts, p.last_ts))
        }).collect::<PyResult<Vec<_>>>()?)?;
        let windows = PyList::new(py, self.windows.iter().map(|v| events(py, v)).collect::<PyResult<Vec<_>>>()?)?;
        let history = PyList::new(py, self.history.iter().map(|entries| {
            PyList::new(py, entries.iter().map(|h| (h.total_value_usd, h.total_count)))
        }).collect::<PyResult<Vec<_>>>()?)?;
        let last_closed = PyList::new(py, self.last_closed.iter().map(|s| closed(py, s)).collect::<PyResult<Vec<_>>>()?)?;
        Ok(tuple!(py; self.warmed, self.actor_has_data, self.last_publish_ms,
            events(py, &self.liqs)?, events(py, &self.recent)?, events(py, &self.cascade_buffer)?,
            periods, windows, history, last_closed, self.last_event_ts_s, self.has_any_data,
            self.cascade_buffer_maxlen_warned, self.window_maxlen_warned.to_vec()))
    }
    pub(crate) fn restore(&mut self, state: (bool,)) { self.warmed = state.0; }
}
