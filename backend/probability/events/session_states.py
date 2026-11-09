"""Complete UTC-day evidence for session live states."""
from math import isfinite

import pandas as pd

from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.features.klines_spine import klines_to_5m_snapshots

LOCATIONS = ('above', 'inside', 'below')
OUTCOMES = tuple('reach_' + x for x in LOCATIONS) + ('reach_vpoc',) + tuple('close_' + x for x in LOCATIONS)


def evaluate_outcomes(later_bars, val, vpoc, vah):
    """Evaluate H outcomes on the bars strictly following a sample."""
    def location(x):
        return 'above' if x > vah else 'below' if x < val else 'inside'

    locations = [location(values['ohlcv_5m_close']) for _, values in later_bars]
    targets = {f'reach_{x}': x in locations for x in LOCATIONS}
    targets['reach_vpoc'] = any(
        values['ohlcv_5m_low'] <= vpoc <= values['ohlcv_5m_high']
        for _, values in later_bars
    )
    targets.update({f'close_{x}': locations[-1] == x for x in LOCATIONS})
    return targets


def parse_levels(levels):
    """Return finite (VAL, VPOC, VAH) with VAL < VAH and VAL <= VPOC <= VAH, or None.

    VPOC may sit on VAL or VAH when the value area expanded from the POC in one direction only.
    """
    try:
        val, vpoc, vah = (float(levels[k]) for k in ('val_1D', 'vpoc_1D', 'vah_1D'))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not all(map(isfinite, (val, vpoc, vah))) or not (val < vah and val <= vpoc <= vah):
        return None
    return val, vpoc, vah


def complete_day_bars(day, frame):
    """Return (00:00 open, 288 five-minute bars) of a complete UTC day, or None."""
    start = date_str_to_day_start_ms(day)
    try:
        df = frame.drop_duplicates('open_time', keep='first')
        df = df[(df.open_time >= start) & (df.open_time < start + 86400000)].sort_values('open_time').copy()
        for column in ('open', 'high', 'low', 'close'):
            df[column] = pd.to_numeric(df[column], errors='raise')
        if len(df) != 1440 or list(df.open_time) != [start + i * 60000 for i in range(1440)]:
            return None
        for column in ('open', 'high', 'low', 'close'):
            if not all(isfinite(float(x)) for x in df[column]):
                return None
        bars = klines_to_5m_snapshots(df)
        if len(bars) != 288:
            return None
        return float(df.iloc[0]['open']), bars
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None


def day_samples(day, frame, levels):
    """Return (classification, bars, rows); each row is (bar index, key, block, year, targets)."""
    parsed = parse_levels(levels)
    if parsed is None:
        return 'missing_context', [], []
    loaded = complete_day_bars(day, frame)
    if loaded is None:
        return 'missing_data', [], []
    val, vpoc, vah = parsed
    first_open, bars = loaded
    start = date_str_to_day_start_ms(day)

    def location(x):
        return 'above' if x > vah else 'below' if x < val else 'inside'

    opening = location(first_open)
    locations = [location(values['ohlcv_5m_close']) for _, values in bars]
    visited = {opening}
    seen = set()
    rows = []
    for i, (stamp, values) in enumerate(bars[:-1]):
        current = locations[i]
        visited.add(current)
        key = '|'.join((opening, current, '+'.join(x for x in LOCATIONS if x in visited)))
        block = str((stamp - start) // 21600000)
        identity = (key, block)
        if identity in seen:
            continue
        seen.add(identity)
        rows.append((i, key, block, day[:4], evaluate_outcomes(bars[i + 1:], val, vpoc, vah)))
    return 'complete', bars, rows


def samples_for_day(day, frame, levels):
    """Return (classification, samples); never use partial or malformed days."""
    classification, _, rows = day_samples(day, frame, levels)
    return classification, [(key, block, year, targets) for _, key, block, year, targets in rows]
