"""Filter verdict for a fresh, full-window Replay."""
from __future__ import annotations

import math
import sys
from datetime import date

from backend.generator.fitness import FitnessEvaluator, FitnessFilters


class ReplayApprovalError(ValueError):
    """Replay evidence is missing or invalid."""


def run_economics(config: dict) -> tuple[dict, list[str]]:
    """Resolve persisted fractional fees into replay percentages, recording defaults."""
    result = {}
    defaults = []
    for name, fractional, default in (('fees_pct', 'taker_fee', 0.055),
                                      ('maker_fees_pct', 'maker_fee', 0.02),
                                      ('slippage_pct', None, 0.01)):
        value = config.get(name)
        if value is None and fractional and config.get(fractional) is not None:
            raw = config[fractional]
            # bool is an int subclass: False * 100 would silently become 0 fees.
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise ReplayApprovalError(f'invalid run economics: {name}')
            value = raw * 100
        if value is None:
            value = default
            defaults.append(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ReplayApprovalError(f'invalid run economics: {name}')
        result[name] = value
    return result, defaults


FILTER_NAMES = ('min_profit_factor', 'max_drawdown_pct', 'min_trades', 'min_win_rate',
                'max_consecutive_losses', 'min_avg_trade_pnl', 'max_stagnation_pct',
                'min_payout_ratio')


def validate_operator_filters(filters: FitnessFilters) -> None:
    """Raise unless every operator threshold is a finite number.

    A NaN threshold makes every comparison False, i.e. "no failure": it would
    approve anything.
    """
    for name in FILTER_NAMES:
        threshold = getattr(filters, name, None)
        if (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                or not math.isfinite(threshold)):
            raise ReplayApprovalError(f'Operator filter {name} invalid')


def replay_approval(metrics: dict, equity_curve: list, trades: list | None,
                    filters: FitnessFilters, date_from: str, date_to: str,
                    nautilus_run_id: str) -> dict:
    if not isinstance(metrics, dict) or not isinstance(equity_curve, list):
        raise ReplayApprovalError('Replay metrics or equity unavailable')
    validate_operator_filters(filters)

    def required(key: str, *, allow_infinity: bool = False) -> float:
        try:
            value = float(metrics[key])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ReplayApprovalError(f'Replay metric {key} unavailable') from exc
        if math.isnan(value) or (not allow_infinity and not math.isfinite(value)):
            raise ReplayApprovalError(f'Replay metric {key} invalid')
        return value

    count = required('total_trades')
    if count < 0 or not count.is_integer():
        raise ReplayApprovalError('Replay metric total_trades invalid')
    required('profit_factor_haircut' if 'profit_factor_haircut' in metrics else 'profit_factor', allow_infinity=True)
    required('max_drawdown_pct')
    required('win_rate_haircut' if 'win_rate_haircut' in metrics else 'win_rate')
    required('max_consecutive_losses')
    if 'total_pnl_haircut' in metrics and count > 0:
        required('total_pnl_haircut')
    else:
        required('avg_trade')
    if filters.min_payout_ratio > 0:
        required('avg_win')
        required('avg_loss')
    # Nonzero trades need an equity observation, not an empty curve. Native
    # Replay emits close snapshots without an initial-capital point: one trade
    # legitimately has one point. Filter decisions still belong to the evaluator.
    if count > 0 and not equity_curve:
        raise ReplayApprovalError('Replay equity curve is empty or incomplete')
    for point in equity_curve:
        try:
            if not math.isfinite(float(point['equity'])):
                raise ValueError('non-finite equity')
        except (KeyError, TypeError, ValueError) as exc:
            raise ReplayApprovalError('Replay equity invalid') from exc
    try:
        days = (date.fromisoformat(date_to) - date.fromisoformat(date_from)).days + 1
    except (ValueError, TypeError):
        days = 1
    evaluator = FitnessEvaluator(filters)
    result = evaluator.evaluate('', metrics, equity_curve, trades or [], period_days=days)
    # _check_filters is the sole authority for each comparison. Its stable failure
    # prefixes associate its decisions with the structured presentation below.
    failures = {failure.split(' ', 1)[0] for failure in result.filter_failures}
    fields = [
        ('min_profit_factor', result.profit_factor, '>=', 'PF'),
        ('max_drawdown_pct', abs(result.max_drawdown_pct), '<=', 'DD'),
        ('min_trades', result.total_trades, '>=', 'Trades'),
        ('min_win_rate', result.win_rate, '>=', 'WR'),
        ('max_consecutive_losses', result.max_consecutive_losses, '<=', 'ConsecLoss'),
        ('min_avg_trade_pnl', result.avg_trade_pnl, '>=', 'AvgTrade'),
        ('max_stagnation_pct', result.stagnation_pct, '<=', 'Stagnation'),
    ]
    if not filters.min_avg_trade_pnl_enabled:
        fields = [field for field in fields if field[0] != 'min_avg_trade_pnl']
    if filters.min_payout_ratio > 0:
        fields.append(('min_payout_ratio', result.payout_ratio, '>=', 'Payout'))
    if not failures.issubset({field[3] for field in fields}) or bool(failures) == result.passes_filters:
        raise ReplayApprovalError('Fitness filter decisions cannot be mapped safely')
    checks = [{'filter': 'has_trades', 'observed': int(count), 'required': 1,
               'comparison': '>=', 'passed': count >= 1}]
    for name, observed, comparison, prefix in fields:
        # JSON cannot encode infinity; the largest finite float preserves ordering.
        if math.isinf(observed):
            observed = math.copysign(sys.float_info.max, observed)
        checks.append({'filter': name, 'observed': observed, 'required': getattr(filters, name),
                       'comparison': comparison, 'passed': prefix not in failures})
    return {'schema_version': '1.0', 'verdict': 'APPROVED' if checks[0]['passed'] and result.passes_filters else 'REJECTED',
            'source': 'fresh_replay', 'nautilus_run_id': nautilus_run_id,
            'date_from': date_from, 'date_to': date_to, 'checks': checks}


_LLM_TARGET_KEYS = (
    ('min_profit_factor', 'min_pf', float),
    ('max_drawdown_pct', 'max_dd', float),
    ('min_trades', 'min_trades', int),
    ('min_win_rate', 'min_win_rate', float),
    ('max_consecutive_losses', 'max_consec_loss', int),
    ('min_avg_trade_pnl', 'min_avg_pnl', float),
    ('max_stagnation_pct', 'max_stagnation', float),
    ('min_payout_ratio', 'min_payout', float),
)
# Defaults of the LLM mapping (`iterator._make_fitness_filters`); they differ
# from the bare `FitnessFilters()` defaults the AUTO mapping falls back to.
_LLM_DEFAULTS = {
    'min_profit_factor': 1.0, 'max_drawdown_pct': 15.0, 'min_trades': 10,
    'min_win_rate': 40.0, 'max_consecutive_losses': 15, 'min_avg_trade_pnl': 0.0,
    'max_stagnation_pct': 30.0, 'min_payout_ratio': 0.0,
}


def operator_filters_from_run_config(config: dict) -> FitnessFilters | None:
    """Resolve the operator's filters from the owning run's stored config.

    LLM runs keep them under ``fitness_targets`` (short keys); AUTO/manual runs
    keep them as top-level keys. Returns ``None`` when the run stored no filter
    at all, so callers fail closed instead of approving against defaults.
    The two mappings mirror ``iterator._make_fitness_filters`` and the Cribado
    worker's ``_build_fitness_filters`` (pinned by tests), so the Replay is
    judged with the same thresholds the screening used.
    """
    if not isinstance(config, dict):
        return None
    targets = config.get('fitness_targets')
    has_top_level = any(field in config for field, _, _ in _LLM_TARGET_KEYS)
    has_llm_keys = isinstance(targets, dict) and any(
        key in targets for _, key, _ in _LLM_TARGET_KEYS
    )
    # A default LLM run stores `fitness_targets` with no filter key (only
    # `target_passed`): screening then used the iterator defaults, so the Replay
    # is judged with those same defaults rather than failing closed.
    if has_llm_keys or (isinstance(targets, dict) and not has_top_level):
        return FitnessFilters(**{
            field: cast(targets.get(key, _LLM_DEFAULTS[field]))
            for field, key, cast in _LLM_TARGET_KEYS
        }, min_avg_trade_pnl_enabled=targets.get('min_avg_pnl_enabled') is not False)
    if has_top_level:
        defaults = FitnessFilters()
        return FitnessFilters(**{
            field: cast(config[field]) if config.get(field) is not None else getattr(defaults, field)
            for field, _, cast in _LLM_TARGET_KEYS
        }, min_avg_trade_pnl_enabled=config.get('min_avg_trade_pnl_enabled') is not False)
    return None
