"""Complete UTC-day evidence for session live states."""
from math import isfinite

import pandas as pd

from backend.probability.calendar import date_str_to_day_start_ms
from backend.probability.features.klines_spine import klines_to_5m_snapshots

LOCATIONS = ('above', 'inside', 'below')
OUTCOMES = tuple('reach_' + x for x in LOCATIONS) + ('reach_vpoc',) + tuple('close_' + x for x in LOCATIONS)


def samples_for_day(day, frame, levels):
    """Return (classification, samples); never use partial or malformed days."""
    try:
        val, vpoc, vah = (float(levels[k]) for k in ('val_1D', 'vpoc_1D', 'vah_1D'))
        if not all(map(isfinite, (val, vpoc, vah))) or not val < vpoc < vah:
            return 'missing_context', []
    except (KeyError, TypeError, ValueError, OverflowError):
        return 'missing_context', []
    start = date_str_to_day_start_ms(day)
    try:
        df = frame.drop_duplicates('open_time', keep='first')
        df = df[(df.open_time >= start) & (df.open_time < start + 86400000)].sort_values('open_time').copy()
        for column in ('open', 'high', 'low', 'close'):
            df[column] = pd.to_numeric(df[column], errors='raise')
        if len(df) != 1440 or list(df.open_time) != [start + i * 60000 for i in range(1440)]:
            return 'missing_data', []
        for column in ('open', 'high', 'low', 'close'):
            if not all(isfinite(float(x)) for x in df[column]):
                return 'missing_data', []
        bars = klines_to_5m_snapshots(df)
        if len(bars) != 288:
            return 'missing_data', []
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return 'missing_data', []

    def location(x):
        return 'above' if x > vah else 'below' if x < val else 'inside'

    opening = location(float(df.iloc[0]['open']))
    locations = [location(values['ohlcv_5m_close']) for _, values in bars]
    visited = {opening}
    seen = set()
    samples = []
    for i, (stamp, values) in enumerate(bars[:-1]):
        current = locations[i]
        visited.add(current)
        key = '|'.join((opening, current, '+'.join(x for x in LOCATIONS if x in visited)))
        block = str((stamp - start) // 21600000)
        identity = (key, block)
        if identity in seen:
            continue
        seen.add(identity)
        later = locations[i + 1:]
        targets = {f'reach_{x}': x in later for x in LOCATIONS}
        targets['reach_vpoc'] = any(v['ohlcv_5m_low'] <= vpoc <= v['ohlcv_5m_high'] for _, v in bars[i + 1:])
        targets.update({f'close_{x}': locations[-1] == x for x in LOCATIONS})
        samples.append((key, block, day[:4], targets))
    return 'complete', samples
