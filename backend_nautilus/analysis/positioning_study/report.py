"""Deterministic atomic reports for the BTC positioning study."""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .models import StudyResult

TRADES_FIELDS = (
    'stage', 'row_kind', 'idea', 'name', 'side',
    'decision_time', 'entry_time', 'exit_time',
    'decision_abs', 'entry_abs', 'exit_abs',
    'status', 'entry_price', 'exit_price', 'exposure',
    'gross_bps', 'cost_bps', 'funding_known', 'funding_bps', 'net_bps',
    'net_11bps', 'net_20bps',
    'gross_return', 'cost_return', 'funding_return', 'net_return',
    'timing_excess',
)
PER_YEAR_FIELDS = (
    'stage', 'idea', 'name', 'year', 'scored_trades', 'long_trades',
    'short_trades', 'gross_mean_bps', 'funding_mean_bps', 'net_mean_bps',
    'net_median_bps', 'net_11bps_mean_bps', 'net_20bps_mean_bps',
    'win_rate', 'profit_factor', 'worst_bps',
    'max_drawdown_bps', 'annualized_return', 'sharpe', 'max_drawdown',
    'time_in_market', 'turnover', 'timing_excess_mean_bps',
)
NEIGHBOURS_FIELDS = (
    'stage', 'idea', 'name', 'variant', 'description', 'scored',
    'long_trades', 'short_trades', 'net_mean_bps',
    'timing_excess_mean_bps', 'positive',
)
NULL_FIELDS = (
    'stage', 'idea', 'name', 'statistic', 'observed', 'observed_unit',
    'null_mean', 'null_sd', 'null_p05', 'null_p95', 'null_max',
    'exceedances', 'valid_draws', 'draws', 'seed', 'p_value', 'mde_bps',
    'bootstrap_ci_low', 'bootstrap_ci_high', 'bootstrap_p',
)
COVERAGE_FIELDS = (
    'stage', 'month', 'idea', 'decision_slots', 'feature_available',
    'threshold_ready', 'signals', 'trades_scored',
)


def _csv_value(value) -> str:
    if value is None:
        return ''
    if isinstance(value, (bool, np.bool_)):
        return 'True' if bool(value) else 'False'
    if isinstance(value, (float, np.floating)):
        number = float(value)
        if not math.isfinite(number):
            return ''
        return format(number, '.10g')
    if isinstance(value, (int, np.integer)) and not isinstance(value, bool):
        return str(int(value))
    return str(value)


def _json_safe(value):
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if math.isfinite(number) else None
    return value


def _number(value, spec: str = '.2f') -> str:
    if value is None:
        return 'n/a'
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return 'n/a'
    return format(number, spec)


def _gate_cell(gate: dict) -> str:
    status = gate.get('status', 'FAIL')
    obs = gate.get('observed')
    detail = ''
    if isinstance(obs, dict):
        if 'scored_trades' in obs:
            detail = f" ({obs['scored_trades']})"
        elif 'net_mean_bps' in obs:
            detail = f" ({_number(obs['net_mean_bps'])} bps)"
        elif 'timing_null_p' in obs:
            detail = f" (p={_number(obs['timing_null_p'], '.4g')})"
        elif 'positive_neighbours' in obs:
            detail = f" ({obs['positive_neighbours']}/4)"
        elif 'timing_p' in obs:
            detail = (f" (p={_number(obs['timing_p'], '.4g')}, "
                      f"boot={_number(obs['bootstrap_p'], '.4g')})")
        elif 'remove_top5_mean_bps' in obs:
            detail = f" ({_number(obs['remove_top5_mean_bps'])} bps)"
        elif 'remove_best1_annualized_return' in obs:
            detail = f" ({_number(obs['remove_best1_annualized_return'], '.4f')})"
    return f'{status}{detail}'


def build_summary(result: StudyResult) -> str:
    payload = result.gates_payload
    stage = result.stage
    config = payload.get('config', {})
    ideas = payload.get('ideas', {})
    lines = [
        f'# BTC Positioning Study Summary — {stage}',
        '',
        '## Gate table',
        '',
    ]
    if stage == 'discovery':
        lines.extend([
            '| Idea | Name | a scored floor | b net mean > 0 | '
            'c timing-null p <= 0.10 | d >= 3/4 neighbours | Label | Survivor |',
            '|---|---|---|---|---|---|---|---|',
        ])
        for idea in ideas:
            item = ideas[idea]
            g = item.get('gates', {})
            lines.append(
                f"| {idea} | {item.get('name')} | {_gate_cell(g.get('a', {}))} | "
                f"{_gate_cell(g.get('b', {}))} | {_gate_cell(g.get('c', {}))} | "
                f"{_gate_cell(g.get('d', {}))} | {item.get('label')} | "
                f"{'YES' if item.get('survivor') else 'NO'} |")
        survivors = payload.get('survivors', [])
        lines.extend([
            '',
            f"**Discovery survivors: {', '.join(survivors) if survivors else 'none'}**",
            '',
        ])
    else:
        lines.extend([
            '| Idea | Name | a scored floor | b net mean > 0 | '
            'c Holm p-values <= 0.05 | d trimmed mean > 0 | '
            'e >= 3/4 neighbours | Verdict |',
            '|---|---|---|---|---|---|---|---|',
        ])
        for idea in ideas:
            item = ideas[idea]
            g = item.get('gates', {})
            lines.append(
                f"| {idea} | {item.get('name')} | {_gate_cell(g.get('a', {}))} | "
                f"{_gate_cell(g.get('b', {}))} | {_gate_cell(g.get('c', {}))} | "
                f"{_gate_cell(g.get('d', {}))} | {_gate_cell(g.get('e', {}))} | "
                f"{item.get('verdict')} |")
        confirmed = payload.get('confirmed', [])
        lines.extend([
            '',
            f"**Confirmed: {', '.join(confirmed) if confirmed else 'none'}**",
            '',
        ])
    lines.extend([
        'Plain wording: PASS means the preregistered gate passed. '
        'Survivor/Discovery requires all four gates; CONFIRMED requires all '
        'five confirmation gates. Even CONFIRMED only means it is worth '
        'building a tradable version with a stop and validating it with a '
        'fresh Replay Nautilus; it is not evidence for paper/real by itself '
        '(S11). NOT CONFIRMED or no survivor is a negative result, not proof '
        'that no edge exists.',
        '',
        '## Disclosure and clock boundaries',
        '',
        f"- {payload.get('disclosure', '')}",
        f"- Stage decisions: {config.get('stage_first')}..{config.get('stage_last')} "
        'inclusive UTC; trades may not cross the stage boundary.',
        '- Decision timing: metrics snapshot the last 5m row in '
        '[T-60min, T-10min]; funding feature uses the last 3 settlements '
        'strictly before T-1min; P5 needs all 24 perp minutes and all 24 '
        'spot 1h bars closed by T. Entry is the 1m open at T+5min, exit at '
        'entry+H.',
        '- Thresholds are trailing-180-day causal percentiles at the same '
        'schedule, excluding the current value, with >=80% expected valid '
        'samples; no full-sample statistic is used.',
        '- Costs: 13 bps round trip primary plus signed funding over '
        'entry < ts <= exit (long pays positive rates); 11 and 20 bps also '
        'reported in trades/per-year stats.',
        '',
        '## Statistics, timing null and minimum detectable effect',
        '',
        '| Idea | Scored | Long | Short | Net mean bps | Net median bps | '
        'Win rate | Profit factor | Worst bps | Max DD bps | '
        'Remove top 5% mean bps | Timing-null p | Bootstrap p | '
        'Null mean | Null sd | MDE bps |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    null_by_idea = {row['idea']: row for row in result.null_rows}
    for idea in ideas:
        stats = ideas[idea].get('stats', {})
        nrow = null_by_idea.get(idea, {})
        lines.append(
            f"| {idea} | {_csv_value(stats.get('scored_trades', stats.get('scored_days')))} | "
            f"{_csv_value(stats.get('long_trades'))} | "
            f"{_csv_value(stats.get('short_trades'))} | "
            f"{_number(stats.get('net_mean_bps'))} | "
            f"{_number(stats.get('net_median_bps'))} | "
            f"{_number(stats.get('win_rate'), '.4f')} | "
            f"{_number(stats.get('profit_factor'), '.4f')} | "
            f"{_number(stats.get('worst_bps'))} | "
            f"{_number(stats.get('max_drawdown_bps'))} | "
            f"{_number(stats.get('remove_top5_mean_bps'))} | "
            f"{_number(nrow.get('p_value'), '.4g')} | "
            f"{_number(stats.get('bootstrap_p'), '.4g')} | "
            f"{_number(nrow.get('null_mean'))} | "
            f"{_number(nrow.get('null_sd'))} | "
            f"{_number(nrow.get('mde_bps'))} |")
    lines.extend([
        '',
        'P1-P5 timing null circularly shifts the signal series within the '
        'stage by a random offset of at least 10 days (same admission, costs '
        'and funding); P6 shifts the exposure series the same way. '
        'One-sided p = (1 + #{null >= observed}) / (valid_draws + 1). '
        'Bootstrap p is the share of UTC-month block bootstrap means <= 0. '
        'MDE is (z_0.95 + z_0.80) x null spread (80% power, one-sided 5%).',
        '',
        '## P6 performance detail',
        '',
    ])
    p6 = ideas.get('P6')
    if p6:
        s = p6.get('stats', {})
        lines.extend([
            f"- P6 scored days: {s.get('scored_days', s.get('scored_trades'))}; "
            f"daily net mean {_number(s.get('net_mean_bps'))} bps; "
            f"annualized return {_number(s.get('annualized_return'), '.4f')}; "
            f"Sharpe {_number(s.get('sharpe'), '.4f')}; "
            f"max drawdown {_number(s.get('max_drawdown'), '.4f')}; "
            f"time in market {_number(s.get('time_in_market'), '.4f')}; "
            f"turnover {_number(s.get('turnover'), '.4f')}; "
            f"timing excess mean {_number(s.get('timing_excess_mean_bps'))} bps; "
            f"remove-best-1% annualized "
            f"{_number(s.get('remove_best1_annualized_return'), '.4f')}.",
            '',
        ])
    else:
        lines.extend(['- P6 not evaluated in this stage.', ''])
    lines.extend([
        '## Neighbours (stability only, never selectable)',
        '',
        '| Idea | Variant | Description | Scored | Net mean bps | '
        'Timing excess mean bps | Positive |',
        '|---|---|---|---:|---:|---:|---|',
    ])
    for row in result.neighbours_rows:
        lines.append(
            f"| {row.get('idea')} | {row.get('variant')} | "
            f"{row.get('description')} | {row.get('scored')} | "
            f"{_number(row.get('net_mean_bps'))} | "
            f"{_number(row.get('timing_excess_mean_bps'))} | "
            f"{'YES' if row.get('positive') else 'NO'} |")
    lines.extend([
        '',
        '## Coverage and inputs',
        '',
        '- Feature availability per idea and month is in `coverage.csv`. '
        'premium_index_1h is reported in coverage only and is not used by '
        'any idea. P5 requires complete 24-hour spot and perpetual flow '
        'windows. Metrics null/zero/non-finite values are missing.',
        '- Discovery loaders and input fingerprints exclude data after '
        '2023-12-31 23:59 UTC; confirmation re-checks the shared discovery '
        'prefix fingerprints before evaluating only survivors.',
        '- Data-quality note: sum/count_toptrader ratios are null for most of '
        '2022-01..2022-12; P4 has no signal then and needs time to recover '
        '80% of the 180-day sample. If P4 fails only the scored-count floor it '
        'is labelled INSUFFICIENT DATA and is still not a survivor.',
        '',
        '## Determinism and artifacts',
        '',
        f"- Bootstrap: {config.get('bootstrap_draws')} draws, seed "
        f"{config.get('seed')}; timing null: {config.get('timing_null_draws')} "
        f"draws, seed {int(config.get('seed', 0)) + 1}; month blocks are UTC "
        'calendar months.',
        '- Artifacts are deterministic (no timestamps or output paths) and '
        'published atomically: SUMMARY.md (gate table first), gates.json, '
        'trades.csv, per_year.csv, neighbours.csv, null.csv, coverage.csv.',
        '',
    ])
    return '\n'.join(lines)


def _write_csv(path: Path, fields: tuple[str, ...], rows: list[dict],
               safety_check) -> None:
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields),
                                lineterminator='\n')
        writer.writeheader()
        for index, row in enumerate(rows):
            if index % 128 == 0:
                safety_check()
            writer.writerow({field: _csv_value(row.get(field))
                             for field in fields})


def write_outputs(result: StudyResult, output: Path, *,
                  safety_check=lambda: None) -> None:
    output = Path(output)
    if output.exists():
        raise ValueError(f'output must be a new directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.positioning-', dir=output.parent) as temp:
        stage = Path(temp) / 'report'
        stage.mkdir()
        safety_check()
        _write_csv(stage / 'trades.csv', TRADES_FIELDS,
                   result.trades_rows, safety_check)
        _write_csv(stage / 'per_year.csv', PER_YEAR_FIELDS,
                   result.per_year_rows, safety_check)
        _write_csv(stage / 'neighbours.csv', NEIGHBOURS_FIELDS,
                   result.neighbours_rows, safety_check)
        _write_csv(stage / 'null.csv', NULL_FIELDS,
                   result.null_rows, safety_check)
        _write_csv(stage / 'coverage.csv', COVERAGE_FIELDS,
                   result.coverage_rows, safety_check)
        (stage / 'gates.json').write_text(
            json.dumps(_json_safe(result.gates_payload), indent=2,
                       sort_keys=True, allow_nan=False) + '\n',
            encoding='utf-8', newline='\n')
        (stage / 'SUMMARY.md').write_text(
            result.summary, encoding='utf-8', newline='\n')
        safety_check()
        stage.rename(output)
