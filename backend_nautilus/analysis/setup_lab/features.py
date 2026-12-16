"""Causal signal-bar features constructed from completed minute slots."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import math
from typing import Iterator

import numpy as np

from .source import MarketDay, MarketSource, MINUTES, MINUTE_MS, start_ms

TFS = (5, 15, 60)
SESSIONS = (('asia', 0), ('europe', 480), ('us', 810))
DAY = timedelta(days=1)
NAN = float('nan')


def days(first: date, last: date) -> Iterator[date]:
    for i in range((last-first).days+1):
        yield first + timedelta(days=i)


@dataclass(slots=True)
class _ATR:
    count: int = 0
    atr: float = 0.
    close: float = NAN

    def update(self, high: float, low: float, close: float) -> float:
        if not math.isfinite(close):
            self.count, self.atr, self.close = 0, 0., NAN
            return NAN
        tr = high-low if not self.count else max(high-low, high-self.close, self.close-low)
        self.close = close
        self.count += 1
        self.atr += (tr-self.atr) / min(14, self.count)
        return self.atr if self.count >= 14 else NAN


@dataclass(frozen=True, slots=True)
class Frame:
    day: date
    minute: int
    tf: int
    high: float
    low: float
    close: float
    prev_close: float
    atr: float
    day_open: float
    prior_high: float
    prior_low: float
    vah: float
    val: float
    value_reentry: bool
    opening_ranges: tuple[tuple[str, float, float], ...]
    vwap: float
    sigma: float
    previous_move: float
    post_mark_move: float
    quarter_mark: bool
    funding_mark: bool
    # (price change, OI fractional change) at 1h and 4h.
    positioning: tuple[tuple[float, float], ...]
    ratio: float
    funding_window: str | None
    funding_rate: float


def value_area(bars: np.ndarray) -> tuple[float, float]:
    """Approximate prior-day 70% VP on $25 bins; allocate minute volume at HLC/3."""
    if len(bars) != MINUTES or not np.isfinite(bars[:, 0]).all() or bars[:, 4].sum() <= 0:
        return NAN, NAN
    indexes = np.floor(bars[:, 1:4].mean(axis=1)/25).astype(np.int64)
    # Sparse bins avoid allocating memory proportional to an input price outlier.
    volumes = {}
    for index, volume in zip(indexes, bars[:, 4]):
        volumes[index] = volumes.get(index, 0.) + volume
    low = high = min(volumes, key=lambda k: (-volumes[k], k))
    total, goal = volumes[low], .7 * float(bars[:, 4].sum())
    positive = sorted(k for k, v in volumes.items() if v > 0)
    center = positive.index(low)
    left, right = center-1, center+1
    while total < goal:
        l = volumes[positive[left]] if left >= 0 and positive[left] == low-1 else 0.
        r = volumes[positive[right]] if right < len(positive) and positive[right] == high+1 else 0.
        if l > 0 and l >= r:
            low = positive[left]
            total += l
            left -= 1
        elif r > 0:
            high = positive[right]
            total += r
            right += 1
        elif left >= 0:
            low = positive[left]
            total += volumes[low]
            left -= 1
        elif right < len(positive):
            high = positive[right]
            total += volumes[high]
            right += 1
        else:
            break
    return (high+1)*25., low*25.


def _positioning(t, u, bars, oi, good_prices, good_oi) -> tuple[tuple[float, float], ...]:
    result = []
    for minutes in (60, 240):
        back = t-minutes-1
        oldest_oi = u-minutes//5
        price_move = (float(bars[t-1, 3]-bars[back, 3])
                      if good_prices[t]-good_prices[back] == minutes+1 else NAN)
        oi_move = (float(oi[u]/oi[oldest_oi]-1)
                   if good_oi[u+1]-good_oi[oldest_oi] == minutes//5+1 else NAN)
        result.append((price_move, oi_move))
    return tuple(result)


def _ohlc(bars: np.ndarray, tf: int) -> tuple[np.ndarray, ...]:
    return (bars[:, 1].reshape(-1, tf).max(axis=1), bars[:, 2].reshape(-1, tf).min(axis=1),
            bars[tf-1::tf, 3])


def _session_features(bars):
    """VWAP moments and opening ranges for the active UTC session."""
    moments = np.full((MINUTES, 2), np.nan)
    ranges = {}
    for idx, (name, start) in enumerate(SESSIONS):
        end = SESSIONS[idx+1][1] if idx+1 < len(SESSIONS) else MINUTES
        values = bars[start:end]
        # Center prices to keep the second moment numerically stable.
        center = values[0, 0]
        price = values[:, 1:4].mean(axis=1)-center
        weights = values[:, 4].cumsum()
        with np.errstate(divide='ignore', invalid='ignore'):
            mean = (price*values[:, 4]).cumsum()/weights
            var = ((price**2*values[:, 4]).cumsum()/weights-mean**2).clip(min=0)
        moments[start:end, 0] = mean+center
        moments[start:end, 1] = var**.5
        for width in (30, 60):
            opening = values[:width]
            ranges[(name, start, end, width)] = (float(opening[:, 1].max()), float(opening[:, 2].min()))
    return moments, ranges


def iter_features(source: MarketSource, first: date, last: date, *, safety_check=lambda: None) -> Iterator[Frame]:
    """Yield features in chronological close order; previous UTC day seeds ATR."""
    atr_states = {tf: _ATR() for tf in TFS}
    previous = source.day(first-DAY)
    for tf, state in atr_states.items():
        for high, low, close in zip(*_ohlc(previous.bars, tf)):
            state.update(float(high), float(low), float(close) if math.isfinite(high) else NAN)
    for day in days(first, last):
        safety_check()
        market = source.day(day)
        yield from _day_frames(source, day, previous, market, atr_states)
        previous = market


def _day_frames(source: MarketSource, day: date, previous: MarketDay, market: MarketDay,
                atr_states: dict[int, _ATR]) -> Iterator[Frame]:
    bars = np.concatenate((previous.bars, market.bars))
    oi = np.concatenate((previous.oi, market.oi))
    good_prices = np.r_[0, np.cumsum(np.isfinite(bars[:, 0]))]
    good_oi = np.r_[0, np.cumsum(np.isfinite(oi))]
    prior_high, prior_low = float(previous.bars[:, 1].max()), float(previous.bars[:, 2].min())
    vah, val = value_area(previous.bars)
    moments, ranges = _session_features(market.bars)
    day_open = float(market.bars[0, 0])
    seen_reentry = set()
    stamp = start_ms(day)
    for minute in range(5, MINUTES+1, 5):
        t = MINUTES + minute
        # Observe positioning strictly before the next 1m open, never a later sample.
        u = (t-1)//5
        ratio = float(market.ratio[(minute-1)//5])
        positioning = _positioning(t, u, bars, oi, good_prices, good_oi)
        settlement = (minute//480)*480
        since = minute-settlement
        if 0 < since <= 60:
            phase, known_mark = 'post', settlement
        elif since == 0 or since >= 420:
            phase, known_mark = 'pre', settlement-480 if since == 0 else settlement
        else:
            phase, known_mark = None, None
        funding = NAN if known_mark is None else source.funding.get(stamp+known_mark*MINUTE_MS, NAN)
        for tf in TFS:
            if minute % tf:
                continue
            arr = bars[t-tf:t]
            high, low = float(arr[:, 1].max()), float(arr[:, 2].min())
            close = float(arr[-1, 3]) if math.isfinite(high) else NAN
            atr = atr_states[tf].update(high, low, close)
            prev = float(bars[t-tf-1, 3])
            reentry = (tf not in seen_reentry and (day_open > vah or day_open < val) and
                       val <= close <= vah and good_prices[t]-good_prices[MINUTES] == minute)
            if reentry:
                seen_reentry.add(tf)
            session_ranges = tuple((f'{name}_{width}', hi, lo)
                                   for (name, a, b, width), (hi, lo) in ranges.items()
                                   if minute > a+width and minute <= b)
            prev_move = (float(prev-bars[t-2*tf, 0])
                         if good_prices[t-tf]-good_prices[t-2*tf] == tf else NAN)
            yield Frame(day, minute, tf, high, low, close, prev, atr, day_open, prior_high,
                        prior_low, vah, val, reentry, session_ranges, *map(float, moments[minute-1]),
                        prev_move, close-float(arr[0, 0]), tf < 60 and (minute-tf)%15 == 0,
                        tf < 60 and (minute-tf)%480 == 0, positioning, ratio, phase, funding)