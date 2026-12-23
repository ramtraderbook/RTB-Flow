"""Pure, shared signal construction for the four combo components.

The same pure functions are used by the historical study and must be reused
by the live logger (T2). Inputs contain data up to T only; future entries are
never read for a decision. Missing/invalid inputs return side 0 with an
explicit validity reason and never raise for missing market data.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Mapping, Sequence

from backend_nautilus.analysis.external_study.features import (
    q1_d_value, q1_signal,
)
from backend_nautilus.analysis.external_study.inputs import HourlyCloseRows
from backend_nautilus.analysis.positioning_study.engine import (
    _ratio_d, funding_feature_at, p1_signal, p4_signal,
    threshold_from_history,
)
from backend_nautilus.analysis.positioning_study.inputs import MetricSeries
from backend_nautilus.analysis.swing_horizon.engine import TFState

WINDOW_DAYS = 180
MIN_FRACTION = 0.8
C1_PRIOR_BARS = 20
C2_EXPECTED = 540
C3_EXPECTED = 1080
C4_EXPECTED = 1080
C2_HOURS = (0, 8, 16)
FOUR_HOURS = (0, 4, 8, 12, 16, 20)
DAY_MINUTES = 1440


@dataclass(frozen=True, slots=True)
class ComponentDecision:
    component: str
    decision_abs: int
    feature: float | None
    thresholds: dict[str, float] | None
    side: int
    valid: bool
    reason: str


@dataclass(frozen=True, slots=True)
class SignalInputs:
    history: Sequence[tuple[int, float | None]] = ()
    prior_daily_bars: Sequence[tuple[float, float, float, float]] = ()
    decision_daily_bar: tuple[float, float, float, float] | None = None
    funding_rates: Mapping[int, float] | None = None
    metrics: MetricSeries | None = None
    coinbase: HourlyCloseRows | None = None
    spot: HourlyCloseRows | None = None


def _finite(value) -> bool:
    if value is None:
        return False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number)


def _min_samples(expected: int) -> int:
    return int(math.ceil(MIN_FRACTION * expected))


def _threshold(history: Sequence[tuple[int, float | None]], T_abs: int,
               expected: int, levels: Sequence[int]) -> dict | None:
    if len(history) < _min_samples(expected):
        return None
    return threshold_from_history(history, T_abs, expected, levels)


def _result(component: str, T_abs: int, *, feature=None, thresholds=None,
            side: int = 0, valid: bool = False, reason: str = 'missing'
            ) -> ComponentDecision:
    return ComponentDecision(
        component=component, decision_abs=int(T_abs),
        feature=(float(feature) if feature is not None else None),
        thresholds=thresholds, side=int(side), valid=bool(valid),
        reason=reason)


def _is_slot(T_abs: int, hours: Sequence[int]) -> bool:
    minute = int(T_abs) % DAY_MINUTES
    if minute % 60 != 0:
        return False
    return (minute // 60) in hours


def _c1_donchian_long(T_abs: int, inputs: SignalInputs) -> ComponentDecision:
    if (int(T_abs) % DAY_MINUTES != 0):
        return _result('C1', T_abs, reason='not_decision_slot')
    decision_bar = inputs.decision_daily_bar
    if decision_bar is None:
        return _result('C1', T_abs, reason='invalid_bar')
    try:
        o, h, l, c = (float(v) for v in decision_bar)
    except (TypeError, ValueError):
        return _result('C1', T_abs, reason='invalid_bar')
    if not all(math.isfinite(v) for v in (o, h, l, c)):
        return _result('C1', T_abs, reason='invalid_bar')
    prior = list(inputs.prior_daily_bars)
    if len(prior) < C1_PRIOR_BARS:
        return _result('C1', T_abs, feature=c, valid=False,
                       reason='state_not_ready')
    window = prior[-C1_PRIOR_BARS:]
    try:
        values = [tuple(float(v) for v in bar) for bar in window]
    except (TypeError, ValueError):
        return _result('C1', T_abs, feature=c, valid=False,
                       reason='invalid_bar')
    if any(len(bar) < 4 or not all(math.isfinite(v) for v in bar[:4])
           for bar in values):
        return _result('C1', T_abs, feature=c, valid=False,
                       reason='invalid_bar')
    high_20 = max(bar[1] for bar in values)
    low_20 = min(bar[2] for bar in values)
    # Reuse swing_horizon's own 1D Donchian state/rule for the side decision.
    state = TFState(1440)
    for idx, bar in enumerate(values):
        state.feed(idx * 1440, True, bar[0], bar[1], bar[2], bar[3])
    swing_signals, eligible = state.feed(
        len(values) * 1440, True, o, h, l, c)
    rule_side = (swing_signals.get('donchian_1d_lb20', 0)
                 if eligible else 0)
    side = 1 if rule_side == 1 else 0
    return _result(
        'C1', T_abs, feature=c,
        thresholds={'high_20': float(high_20), 'low_20': float(low_20)},
        side=side, valid=True,
        reason=('signal_long' if side == 1 else 'no_signal'))


def _c2_funding_neg_long(T_abs: int, inputs: SignalInputs) -> ComponentDecision:
    if not _is_slot(T_abs, C2_HOURS):
        return _result('C2', T_abs, reason='not_decision_slot')
    if inputs.funding_rates is None:
        return _result('C2', T_abs, reason='feature_missing')
    feature = funding_feature_at(int(T_abs), inputs.funding_rates)
    if feature is None or not _finite(feature):
        return _result('C2', T_abs, reason='feature_missing')
    thresholds = _threshold(inputs.history, T_abs, C2_EXPECTED, (10,))
    if thresholds is None:
        return _result('C2', T_abs, feature=feature,
                       reason='threshold_unavailable')
    p10 = float(thresholds[10])
    side = int(p1_signal(feature, p10))
    return _result('C2', T_abs, feature=feature,
                   thresholds={'p10': p10}, side=side, valid=True,
                   reason=('signal_long' if side == 1 else 'no_signal'))


def _c3_smart_vs_crowd(T_abs: int, inputs: SignalInputs) -> ComponentDecision:
    if not _is_slot(T_abs, FOUR_HOURS):
        return _result('C3', T_abs, reason='not_decision_slot')
    if inputs.metrics is None:
        return _result('C3', T_abs, reason='feature_missing')
    feature = _ratio_d(inputs.metrics, int(T_abs))
    if feature is None or not _finite(feature):
        return _result('C3', T_abs, reason='feature_missing')
    thresholds = _threshold(inputs.history, T_abs, C3_EXPECTED, (10, 90))
    if thresholds is None:
        return _result('C3', T_abs, feature=feature,
                       reason='threshold_unavailable')
    p10, p90 = float(thresholds[10]), float(thresholds[90])
    side = int(p4_signal(feature, p90, p10))
    reason = ('signal_long' if side == 1 else
              ('signal_short' if side == -1 else 'no_signal'))
    return _result('C3', T_abs, feature=feature,
                   thresholds={'p10': p10, 'p90': p90}, side=side,
                   valid=True, reason=reason)


def _c4_coinbase_premium(T_abs: int, inputs: SignalInputs) -> ComponentDecision:
    if not _is_slot(T_abs, FOUR_HOURS):
        return _result('C4', T_abs, reason='not_decision_slot')
    if inputs.coinbase is None or inputs.spot is None:
        return _result('C4', T_abs, reason='feature_missing')
    feature = q1_d_value(inputs.coinbase, inputs.spot, int(T_abs))
    if feature is None or not _finite(feature):
        return _result('C4', T_abs, reason='feature_missing')
    thresholds = _threshold(inputs.history, T_abs, C4_EXPECTED, (10, 90))
    if thresholds is None:
        return _result('C4', T_abs, feature=feature,
                       reason='threshold_unavailable')
    p10, p90 = float(thresholds[10]), float(thresholds[90])
    side = int(q1_signal(feature, p10, p90))
    reason = ('signal_long' if side == 1 else
              ('signal_short' if side == -1 else 'no_signal'))
    return _result('C4', T_abs, feature=feature,
                   thresholds={'p10': p10, 'p90': p90}, side=side,
                   valid=True, reason=reason)


def evaluate_component_signal(component: str, T_abs: int,
                              inputs: SignalInputs | None = None
                              ) -> ComponentDecision:
    """Evaluate one component's pure signal decision at UTC absolute minute T.

    Public shared entry point for the live logger (T2): pass only inputs up to
    T. Returns feature, thresholds, side and a validity reason. Missing inputs
    always return side=0 (flat) and never raise.
    """
    if component not in ('C1', 'C2', 'C3', 'C4'):
        raise ValueError(f'unknown component: {component!r}')
    if inputs is None:
        inputs = SignalInputs()
    if not isinstance(inputs, SignalInputs):
        raise TypeError('inputs must be a SignalInputs instance')
    T = int(T_abs)
    if component == 'C1':
        return _c1_donchian_long(T, inputs)
    if component == 'C2':
        return _c2_funding_neg_long(T, inputs)
    if component == 'C3':
        return _c3_smart_vs_crowd(T, inputs)
    return _c4_coinbase_premium(T, inputs)


__all__ = [
    'ComponentDecision', 'SignalInputs', 'evaluate_component_signal',
]
