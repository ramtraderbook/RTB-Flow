"""Deterministic reports for the compression study, staged then published."""
from __future__ import annotations

import csv
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from .engine import Config, StudyResult, TF_MINUTES

RESULT_FIELDS = (
    'window', 'tf_minutes', 'side', 'horizon_minutes', 'group', 'is_common_cohort',
    'common_raw_breaks', 'common_overlap_rejected', 'admitted', 'scored', 'entry_unavailable',
    'path_unavailable', 'split_censored', 'active_days', 'flow_pass', 'flow_reject',
    'flow_unknown', 'gross_mean_bps', 'gross_day_ci_low_bps', 'gross_day_ci_high_bps',
    'base_gross_mean_bps', 'delta_vs_base_bps', 'common_base_admitted',
    'compressed_retention', 'diagnostic_cost_bps', 'margin_after_cost_bps',
    'count_floor', 'days_floor', 'count_floor_met', 'days_floor_met', 'floors_met',
)
THRESHOLD_FIELDS = ('tf_minutes', 'fit_n', 'q20_ratio')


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
    design = result.windows['design']
    evaluation = result.windows['eval']
    lines = [
        '# BTC Compression Study Summary',
        '',
        'Research-only standalone additive diagnostic. It is not execution evidence, '
        'certification, strategy approval or promotion evidence. It never feeds the '
        'Signal Engine or bots and does not touch the Cribado cache hash surface.',
        '',
        '## Study rules',
        '',
        f'- Design window (q20 fit and reported): {design[0]}..{design[1]} inclusive UTC',
        f'- Evaluation window (reported only, no threshold refit): {evaluation[0]}..{evaluation[1]} inclusive UTC',
        '- Historical windows were previously used with other rules; they are not untouched future evidence.',
        f'- Timeframes: {", ".join(f"{tf}m" for tf in TF_MINUTES)} UTC-aligned completed bars.',
        '- Box: previous exactly 4 completed TF bars excluding the trigger bar; box width = box high - box low.',
        '- ATR14: trailing simple mean of the last 14 true ranges of completed TF bars strictly before the trigger.',
        '  The first true range after a reset/gap is high-low; ATR14 becomes available after 14 contiguous completed bars.',
        '  A missing/incomplete bar resets ATR and box history; UTC midnight is continuous when bars are contiguous.',
        '- Compression ratio: box width / ATR14. q20 is fitted per TF on design complete eligible boxes only '
        '(linear quantile, no outcomes, no holdout/evaluation data) and frozen.',
        '- Trigger: strict close above box high (LONG) or below box low (SHORT), mirrored. The prior close is inside '
        'the box because the box contains the prior bar; repeated rolling breaks within a move are admitted only '
        'after common per-TF/side/horizon non-overlap admission.',
        '- Admission: one common greedy admission per (TF, side, horizon) over all base first-box breaks; next entry '
        'must be at or after the previous entry+H. Compressed and flow groups are subsets of the same admitted events '
        '(no rolling fork or separate admission for optional filters).',
        '- Flow filter: same-direction signed aggressor imbalance = (2*taker_buy_volume - volume)/volume, with '
        'side * signed_imbalance >= 0.20 (LONG positive, SHORT negative mirrored) on the trigger breakout bar, '
        'using complete known aggressor quantity only. Near the inclusive boundary a fast float path falls back to '
        'exact Decimal comparison of the market decimal values (no blanket tolerance); just-outside values reject. '
        'Unknown aggressor data is tracked separately and never treated as zero or rejected.',
        '- Outcome: entry at the exact open of the next 1m bar after trigger close; exit at the open exactly entry+H '
        'for fixed H=15/30/60 minutes. Every 1m bar in entry..exit must be present/valid (contiguous eligible path); '
        'missing next open -> entry_unavailable, gap in path -> path_unavailable, window/split boundary -> '
        'split_censored. No forward search and no fill at trigger close; no exit optimization.',
        f'- Diagnostic cost: {config.cost_bps:g} bps round trip reported separately; margin_after_cost_bps = '
        'gross_mean_bps - diagnostic_cost_bps is a continuous diagnostic margin, not executed PnL.',
        '',
        '## Design-based q20 compression thresholds',
        '',
        '| TF minutes | Complete eligible design boxes | q20 ratio |',
        '|---:|---:|---:|',
    ]
    for tf in TF_MINUTES:
        lines.append(f'| {tf} | {result.fit_n[tf]} | '
                     f'{_number(result.thresholds[tf], ".10g")} |')
    lines.extend(['', '## Coverage, split and resource', ''])
    for label in ('design', 'eval'):
        coverage = result.coverage[label]
        missing = coverage['missing_dates']
        missing_text = ', '.join(str(day) for day in missing) if missing else 'none'
        lines.extend([
            f'### {label}',
            '',
            f"- UTC days: total={coverage['days_total']}, with_data={coverage['days_with_data']}, "
            f"missing={coverage['days_missing']}, complete_1440m={coverage['days_complete']}, "
            f"partial={coverage['days_partial']}",
            f"- minutes: expected={coverage['minutes_expected']}, "
            f"observed={coverage['minutes_observed']}, missing={coverage['minutes_missing']}",
            f"- extra-directory filled minutes: {coverage['extra_filled_minutes']}",
            f"- taker_buy known minutes: {coverage['taker_buy_known_minutes']}, "
            f"unknown observed minutes: {coverage['taker_buy_unknown_observed_minutes']}",
            f"- missing UTC days: {missing_text}",
            '- split boundary: outcomes crossing the window end or design/evaluation split fail closed '
            '(split_censored); evaluation data is never used to fit q20 or score design outcomes.',
            '',
        ])
    lines.extend([
        '### Resource and determinism',
        '',
        f'- diagnostic_cost_bps: {config.cost_bps:g}',
        f'- active-UTC-day bootstrap: shared block_bootstrap_mean_ci reuse, '
        f'resamples={config.bootstrap_resamples}, seed={config.seed}; descriptive CI only, no p-value or certification',
        f'- resource guard: min_free_ram_gb={config.min_free_ram_gb:g}, max_rss_gb={config.max_rss_gb:g}, '
        f'low_priority={config.low_priority}, monitor_interval_seconds=0.25',
        '- bounded streaming: immediately preceding warmup day plus one 1m day buffer, one-day pending events '
        'and compact per-group aggregates; missing/duplicate slots are never fabricated; no worktree scratch writes',
        '- artifacts: SUMMARY.md, results.csv, thresholds.csv written deterministically and published atomically',
        '',
        '## Group results',
        '',
        '`base` is the common de-overlapped cohort. `compressed`, `base_flow_*` and `compressed_flow_*` are subsets '
        'of those same admitted events. `Common raw` and `Common overlap` are the inclusive base/common totals for '
        'that window/TF/side/horizon copied to every group row (not smaller group-specific counts). '
        '`flow_pass` = retained, `flow_reject` = known same-direction fail, '
        '`flow_unknown` = unknown aggressor. `active_days` counts UTC days of exact 1m entry. '
        'Floors: design scored>=60 and active days>=120; eval scored>=30 and active days>=90. '
        'Floors are reporting diagnostics, not a certification gate.',
        '',
        '| Window | TF | Side | Horizon | Group | Common raw | Common overlap | Admitted | Scored | '
        'Entry unavail | Path unavail | Split | Active days | Flow pass | Flow reject | Flow unknown | '
        'Gross bps | CI low | CI high | Base gross | Delta vs base | Cost bps | Margin after cost | '
        'Count floor | Days floor | Floors met |',
        '|---|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|'
        '---:|---:|---:|---:|---:|---:|---:|---:|---:|---|',
    ])
    for row in result.rows:
        lines.append(
            f"| {row['window']} | {row['tf_minutes']} | {row['side']} | {row['horizon_minutes']} | "
            f"{row['group']} | {row['common_raw_breaks']} | {row['common_overlap_rejected']} | {row['admitted']} | "
            f"{row['scored']} | {row['entry_unavailable']} | {row['path_unavailable']} | "
            f"{row['split_censored']} | {row['active_days']} | {row['flow_pass']} | "
            f"{row['flow_reject']} | {row['flow_unknown']} | "
            f"{_number(row['gross_mean_bps'])} | {_number(row['gross_day_ci_low_bps'])} | "
            f"{_number(row['gross_day_ci_high_bps'])} | {_number(row['base_gross_mean_bps'])} | "
            f"{_number(row['delta_vs_base_bps'])} | {_number(row['diagnostic_cost_bps'])} | "
            f"{_number(row['margin_after_cost_bps'])} | {row['count_floor']} | {row['days_floor']} | "
            f"{row['floors_met']} |")
    return '\n'.join(lines) + '\n'


def write_outputs(result: StudyResult, config: Config, output: Path, *, safety_check) -> None:
    if output.exists():
        raise ValueError(f'output must be a new directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.compression-study-', dir=output.parent) as temp:
        stage = Path(temp) / 'report'
        stage.mkdir()
        safety_check()
        with (stage / 'thresholds.csv').open('w', encoding='utf-8', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=list(THRESHOLD_FIELDS), lineterminator='\n')
            writer.writeheader()
            for tf in TF_MINUTES:
                writer.writerow({
                    'tf_minutes': tf,
                    'fit_n': result.fit_n[tf],
                    'q20_ratio': _csv_value(result.thresholds[tf]),
                })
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
