"""Read-only, descriptive search-risk summary; never a promotion gate."""
from __future__ import annotations

import json
from datetime import date
from typing import Any

from backend.generator.rejection_funnel import build_rejection_funnel


def build_search_risk(row: dict, config: dict, iterations: list[dict],
                      candidates: int | None, fase_c: str) -> dict[str, Any]:
    """Summarize persisted information without manufacturing missing evidence."""
    iteration = row.get('iteration_number')
    relevant = [item for item in iterations if isinstance(iteration, int)
                and isinstance(item.get('iteration'), int) and item['iteration'] <= iteration]
    funnel = build_rejection_funnel(relevant)
    warnings = []
    trades = row.get('total_trades')
    if not isinstance(trades, int) or isinstance(trades, bool) or trades < 0:
        warnings.append('trades_unknown')
    elif trades < 30:
        warnings.append('low_trades')
    try:
        days = (date.fromisoformat(config['date_to']) - date.fromisoformat(config['date_from'])).days + 1
        if days <= 0:
            raise ValueError('invalid window')
        if days < 30:
            warnings.append('short_window')
    except (KeyError, TypeError, ValueError):
        warnings.append('window_unknown')
    fitness = row.get('fitness_json')
    if isinstance(fitness, str):
        try:
            fitness = json.loads(fitness)
        except (ValueError, TypeError):
            fitness = {}
    approval = fitness.get('replay_approval') if isinstance(fitness, dict) else None
    replay = 'missing'
    if isinstance(approval, dict) and approval.get('source') == 'fresh_replay' and approval.get('nautilus_run_id') and config.get('date_from') and config.get('date_to') and approval.get('date_from') == config['date_from'] and approval.get('date_to') == config['date_to']:
        if approval.get('verdict') in ('APPROVED', 'REJECTED'):
            replay = approval['verdict'].lower()
    return {
        'attempts': {'iterations': len(relevant) if isinstance(iteration, int) else None,
                     'candidates': candidates,
                     'rejections': {stage['stage']: stage['rejected'] for stage in funnel['stages']}},
        'robustness': {'fase_c': fase_c, 'wfo_oos': 'missing', 'dsr': 'missing', 'pbo': 'missing'},
        'sample_warnings': warnings, 'replay_approval': replay,
    }
