"""Known minimum convergence windows for bounded Fresh, in calendar days.

Technical thresholds mirror ADR-0012's _CONVERGE_BARS in technical_actor.py.
Unknown keys are not evidence of a particular warmup requirement.
"""
from __future__ import annotations

from backend_nautilus.api.fresh_run_artifacts import FRESH_PREROLL_DAYS

MAX_BOUNDED_FRESH_WARMUP_DAYS = FRESH_PREROLL_DAYS + 7

_TF_DAYS = {'5m': 5 / 1440, '15m': 15 / 1440, '1h': 1 / 24, '4h': 4 / 24, '1d': 1.0}


def required_warmup_days(indicator_key: str) -> float | None:
    """Return the documented convergence threshold, or None when unknown."""
    key = indicator_key.strip().lower()
    for tf, duration in _TF_DAYS.items():
        marker = '_' + tf
        if marker not in key:
            continue
        prefix, suffix = key.split(marker, 1)
        bars = None
        if suffix == '':
            bars = {'changepoint_prob': 250, 'changepoint_detected': 250,
                    'changepoint_run_length': 250, 'atr': 42, 'rsi': 42, 'roc': 15, 'macd': 78,
                    'macd_signal': 87, 'macd_hist': 87, 'macd_cross': 87,
                    'stoch_cross': 17, 'ema_20_50_cross': 150,
                    'dmi_plus': 42, 'dmi_minus': 42, 'adx': 84}.get(prefix)
        elif prefix in ('bb', 'donchian', 'keltner', 'stoch'):
            bars = {'bb': {'_upper': 20, '_middle': 20, '_lower': 20, '_width': 20, '_pctb': 20},
                    'donchian': {'_upper': 20, '_middle': 20, '_lower': 20},
                    'keltner': {'_upper': 60, '_middle': 60, '_lower': 60},
                    'stoch': {'_k': 17, '_d': 17}}[prefix].get(suffix)
        elif prefix in ('ema', 'sma', 'wma'):
            bars = {('ema', '_20'): 60, ('ema', '_50'): 150, ('ema', '_200'): 600,
                    ('sma', '_50'): 50, ('wma', '_20'): 20}.get((prefix, suffix))
        if bars is not None:
            return bars * duration
    return None
