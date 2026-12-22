"""Deterministic reports for the trend-pullback study, staged then published."""
from __future__ import annotations

import csv
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from .engine import (
    ATR_PERIOD, Config, EMA_PERIOD, GROUPS, HORIZONS, PREREGISTERED_WINDOWS,
    PULLBACK_BARS, StudyResult, TRIGGER_LOOKBACK, TRIGGER_TF, PULLBACK_TF, TREND_TF,
)

RESULT_FIELDS = (
    'window', 'side', 'horizon_minutes', 'group', 'is_common_cohort',
    'raw_a_events', 'common_overlap_rejected', 'admitted', 'scored',
    'entry_unavailable', 'path_unavailable', 'split_censored', 'active_days',
    'flow_pass', 'flow_reject', 'flow_unknown',
    'gross_mean_bps', 'gross_day_ci_low_bps', 'gross_day_ci_high_bps',
    'a_gross_mean_bps', 'delta_vs_a_bps',
    'a_admitted', 'b_admitted', 'c_admitted',
    'b_retention_of_a', 'c_retention_of_b',
    'diagnostic_cost_bps', 'margin_after_cost_bps',
    'count_floor', 'days_floor', 'count_floor_met', 'days_floor_met', 'floors_met',
)


def _csv_value(value) -> str:
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'True' if value else 'False'
    if isinstance(value, float):
        if not math.isfinite(value):
            return ''
        return format(value, '.10g')
    return str(value)


def _number(value, spec: str = '.4f') -> str:
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'True' if value else 'False'
    if isinstance(value, int):
        return str(value)
    if not math.isfinite(value):
        return ''
    return format(value, spec)


def _summary(result: StudyResult) -> str:
    config = result.config
    lines = [
        '# BTC Trend Pullback Study Summary',
        '',
        'Research-only standalone additive diagnostic. It is not execution evidence, '
        'certification, strategy approval or promotion evidence. It never feeds the '
        'Signal Engine or bots and does not touch the Cribado cache hash surface.',
        '',
        '## Frozen rules',
        '',
        f'- Trigger timeframe: completed UTC-aligned {TRIGGER_TF}m bars; strict close above '
        f'the max high of the previous {TRIGGER_LOOKBACK} contiguous completed {TRIGGER_TF}m bars '
        '(LONG) or below their min low (SHORT). Equality does not trigger.',
        f'- 1h trend: only {TREND_TF}m bars completed at or before the {TRIGGER_TF}m close T. '
        f'EMA{EMA_PERIOD} seed = simple mean of the first {EMA_PERIOD} contiguous completed '
        f'closes after reset, then alpha=2/{EMA_PERIOD + 1}; UP if last close > EMA and EMA > '
        'EMA 4 completed 1h bars earlier; DOWN mirrored; else none. Incomplete bars reset '
        'history; contiguous UTC midnight is not a gap.',
        f'- 15m pullback: only {PULLBACK_TF}m bars completed at or before T. ATR14 = simple '
        f'trailing mean of the {ATR_PERIOD} completed 15m true ranges at T (first after reset '
        'high-low, later using prior close; must be finite and > 0). UP: max high of the last '
        f'{PULLBACK_BARS} completed 15m bars (latest tie) minus min low from that peak bar '
        'through the latest bar inclusive >= 1.0 * ATR14 and last 15m close > last 1h EMA20; '
        'DOWN mirrored.',
        '- Common cohort layers: A = trend + 5m trigger admitted greedily in chronological '
        'order per side and horizon (next entry >= previous entry + H). B = admitted A with '
        'pullback active. C = admitted B with aligned signed taker imbalance '
        'side*(2*taker_buy-volume)/volume >= 0.20 on the trigger 5m bar; exact Decimal '
        'near the inclusive boundary; unknown flow separate. Subsets never re-admit.',
        '- Observational contrasts: A_not_B (A without pullback), B_flow_reject (B with known '
        'rejected flow), B_flow_unknown (B with unknown flow).',
        f'- Outcomes: entry exact open of the next 1m bar after trigger close; exit exact '
        f'open at entry + H for fixed H={"/".join(str(h) for h in HORIZONS)} minutes. Every 1m '
        'bar in entry..exit inclusive must be present/valid; missing next open = '
        'entry_unavailable, path gap = path_unavailable, split/window-end crossing = '
        'split_censored. No forward search, no exit optimization.',
        f'- Diagnostic cost: {config.cost_bps:g} bps round trip reported separately; '
        'margin_after_cost_bps = gross_mean_bps - diagnostic_cost_bps is a continuous '
        'diagnostic margin, not executed PnL.',
        '- Floors are reporting diagnostics, not approval gates: label design requires '
        'scored >= 60 and active UTC days >= 120; eval and every other label require '
        'scored >= 30 and active UTC days >= 90.',
        '',
        '## Preregistered protocol windows (reference)',
        '',
    ]
    for name, first, last in PREREGISTERED_WINDOWS:
        lines.append(f'- {name}: {first}..{last} inclusive UTC')
    lines.extend([
        '',
        '## Run windows',
        '',
    ])
    configured = list(result.windows.items())
    if configured:
        for name, (first, last) in configured:
            lines.append(f'- {name}: {first}..{last} inclusive UTC')
    else:
        lines.append('- none')
    lines.extend(['', '## Coverage, split and resource', ''])
    for label, (first, last) in result.windows.items():
        coverage = result.coverage[label]
        missing = coverage['missing_dates']
        missing_text = ', '.join(str(day) for day in missing) if missing else 'none'
        lines.extend([
            f'### {label} ({first}..{last} inclusive UTC)',
            '',
            f"- UTC days: total={coverage['days_total']}, with_data={coverage['days_with_data']}, "
            f"missing={coverage['days_missing']}, complete_1440m={coverage['days_complete']}, "
            f"partial={coverage['days_partial']}",
            f"- minutes: expected={coverage['minutes_expected']}, "
            f"observed={coverage['minutes_observed']}, missing={coverage['minutes_missing']}",
            f"- extra-directory filled minutes: {coverage['extra_filled_minutes']}",
            f"- taker_buy known minutes: {coverage['taker_buy_known_minutes']}, "
            f"unknown observed minutes: {coverage['taker_buy_unknown_observed_minutes']}",
            f'- missing UTC days: {missing_text}',
            '- split boundary: outcomes crossing the window end fail closed '
            '(split_censored); each window is evaluated independently with fresh state '
            'and one preceding UTC warmup day.',
            '',
        ])
    lines.extend([
        '### Resource and determinism',
        '',
        f'- diagnostic_cost_bps: {config.cost_bps:g}',
        f'- active-UTC-day block bootstrap: shared edge_scan block_bootstrap_mean_ci reuse, '
        f'resamples={config.bootstrap_resamples}, seed={config.seed}; descriptive CI only, '
        'no p-value or certification',
        f'- resource guard: min_free_ram_gb={config.min_free_ram_gb:g}, '
        f'max_rss_gb={config.max_rss_gb:g}, low_priority={config.low_priority}, '
        'monitor_interval_seconds=0.25',
        '- bounded streaming: one preceding warmup day plus one 1m day buffer, one-day '
        'pending events and compact per-group aggregates; missing/duplicate slots are never '
        'fabricated; no worktree scratch writes',
        '- coverage is read-only via CompressionMarketSource (primary data root plus optional '
        'older 1m kline directory); input files are never modified',
        '- artifacts: SUMMARY.md, results.csv written deterministically and published atomically',
        '',
        '## Group results',
        '',
        '`A` is the common de-overlapped cohort. `B` is the pullback-active subset of A; '
        '`C` is the flow-pass subset of B. `A_not_B`, `B_flow_reject` and `B_flow_unknown` '
        'are observational contrasts on the same admitted cohort. `raw_a_events` and '
        '`common_overlap_rejected` are the inclusive common totals for that window/side/'
        'horizon copied to every group row. `active_days` counts distinct UTC days of exact '
        '1m entry. Floors are design scored>=60/active days>=120 and eval/other '
        'scored>=30/active days>=90. Floors are reporting diagnostics, not a certification gate.',
        '',
        '| Window | Side | Horizon | Group | Raw A | Overlap | Admitted | Scored | '
        'Entry unavail | Path unavail | Split | Active days | Flow pass | Flow reject | '
        'Flow unknown | Gross bps | CI low | CI high | A gross | Delta vs A | '
        'B/A retention | C/B retention | Cost bps | Margin after cost | Count floor | '
        'Days floor | Floors met |',
        '|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|'
        '---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|',
    ])
    for row in result.rows:
        lines.append(
            f"| {row['window']} | {row['side']} | {row['horizon_minutes']} | {row['group']} | "
            f"{row['raw_a_events']} | {row['common_overlap_rejected']} | {row['admitted']} | "
            f"{row['scored']} | {row['entry_unavailable']} | {row['path_unavailable']} | "
            f"{row['split_censored']} | {row['active_days']} | {row['flow_pass']} | "
            f"{row['flow_reject']} | {row['flow_unknown']} | "
            f"{_number(row['gross_mean_bps'])} | {_number(row['gross_day_ci_low_bps'])} | "
            f"{_number(row['gross_day_ci_high_bps'])} | {_number(row['a_gross_mean_bps'])} | "
            f"{_number(row['delta_vs_a_bps'])} | {_number(row['b_retention_of_a'])} | "
            f"{_number(row['c_retention_of_b'])} | {_number(row['diagnostic_cost_bps'])} | "
            f"{_number(row['margin_after_cost_bps'])} | {row['count_floor']} | "
            f"{row['days_floor']} | {row['floors_met']} |")
    return '\n'.join(lines) + '\n'


def write_outputs(result: StudyResult, config: Config, output: Path, *,
                  safety_check) -> None:
    if output.exists():
        raise ValueError(f'output must be a new directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.trend-pullback-', dir=output.parent) as temp:
        stage = Path(temp) / 'report'
        stage.mkdir()
        safety_check()
        with (stage / 'results.csv').open('w', encoding='utf-8', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=list(RESULT_FIELDS), lineterminator='\n')
            writer.writeheader()
            for index, row in enumerate(result.rows):
                if index % 64 == 0:
                    safety_check()
                writer.writerow({field: _csv_value(row[field]) for field in RESULT_FIELDS})
        (stage / 'SUMMARY.md').write_text(_summary(result), encoding='utf-8', newline='\n')
        safety_check()
        stage.rename(output)
