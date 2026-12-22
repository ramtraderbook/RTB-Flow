"""Deterministic reports for the swing-horizon study, staged then published."""
from __future__ import annotations

import csv
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from .engine import (
    ATR_PERIOD, Config, DIAGNOSTIC_COST_BPS, GROUPS, HOLDS, PREREGISTERED_WINDOWS,
    RULES, SIDES, StudyResult, TFS, TF_NAMES, WARMUP_DAYS,
)

RESULT_FIELDS = (
    'window', 'rule', 'tf_minutes', 'side', 'horizon_minutes', 'group',
    'is_common_cohort', 'raw_events', 'common_overlap_rejected', 'admitted',
    'scored', 'entry_unavailable', 'path_unavailable', 'split_censored',
    'active_days', 'flow_aligned', 'flow_reject', 'flow_unknown',
    'gross_mean_bps', 'gross_day_ci_low_bps', 'gross_day_ci_high_bps',
    'baseline_admitted', 'baseline_scored', 'baseline_gross_mean_bps',
    'timing_value_bps', 'diagnostic_cost_bps', 'margin_after_cost_bps',
    'funding_known', 'funding_unknown', 'funding_mean_bps',
    'gross_known_funding_mean_bps', 'margin_after_cost_and_funding_bps',
    'count_floor', 'count_floor_met', 'floors_met',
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
    window_names = list(result.windows)
    count = len(window_names)
    rule_rows_per_window = len(RULES) * len(SIDES) * len(HOLDS)
    total_rule_rows = rule_rows_per_window * count
    baseline_rows_per_window = len(TFS) * len(SIDES) * len(HOLDS)
    lines = [
        '# BTC Swing Horizon Study Summary',
        '',
        'Research-only standalone additive diagnostic. It is not execution evidence, '
        'certification, strategy approval or promotion evidence. It never feeds the '
        'Signal Engine or bots and does not touch the Cribado cache hash surface.',
        '',
        '## Frozen rules (no tuning, no fitting)',
        '',
        '- Decision TFs: 4h (240m) and 1D (1440m), completed UTC-aligned bars aggregated '
        'from exact 1m klines via the read-only compression adapter; any incomplete bar '
        'resets that TF history; contiguous UTC midnight is not a gap; missing bars are '
        'never fabricated.',
        f'- Warmup: fresh state per window, reads at most {WARMUP_DAYS} preceding UTC days '
        '(capped at data start 2020-01-01); if preceding data is absent, signals start once '
        'warmup completes. First eligible decision timestamp is reported per window/TF. '
        'No rule of a TF emits raw events or is admitted/scored before that TF first becomes '
        'eligible; after any incomplete/missing bar or gap resets state the same gate applies '
        'until eligibility is re-established; drift baseline entries use the same gate.',
        '- F1 tsmom: sign of close return, mirrored LONG/SHORT, zero return -> no trade. '
        '4h uses close_t / close_(t-6) - 1; 1D has separate lookback 1 and lookback 7 rules.',
        '- F2 Donchian: 1D close strictly above max high / below min low of previous 20 '
        'completed 1D bars; 4h uses previous 30 completed 4h bars; strict inequality, mirrored.',
        '- F3 large_move_cont and large_move_rev on both TFs: |close - open| >= 2.0 * ATR14, '
        'where ATR14 is the simple trailing mean of 14 prior completed bars\' true ranges '
        f'(period {ATR_PERIOD}; first TR after reset is high-low; the decision bar\'s own TR '
        'is excluded). cont trades in bar direction, rev opposite; mirrored sides.',
        f'- Fixed holds: H={"/".join(str(h) for h in HOLDS)} minutes. Entry = exact open of the '
        'next 1m bar after decision close; exit = exact open at entry+H; every 1m bar in '
        'entry..exit inclusive must be present/valid; missing next open = entry_unavailable, '
        'path gap = path_unavailable, window-end/split crossing = split_censored; no forward '
        'search and no exit optimization.',
        '- Common admission per rule/TF/side/H: greedy chronological, next entry >= previous '
        'entry + H; admitted cohort is base. Nested layer on the same admitted cohort: '
        'flow_aligned = side*(2*taker_buy - volume)/volume > 0 on the decision bar (strict, '
        'exact Decimal near zero; exact zero rejects; unknown separate). Report base, '
        'flow_aligned, flow_reject, flow_unknown; subsets never re-admit.',
        '- Drift baseline per TF/side/H/window: every completed decision bar of that TF taken '
        'in that side with the same greedy non-overlap admission and same outcome function; '
        'timing_value_bps = rule gross - baseline gross (observational).',
        '- Floors are reporting diagnostics, not approval gates: scored trades >= 60 design, '
        '>= 30 eval, >= 15 later/other; active UTC days reported with no day floor.',
        f'- Diagnostic cost: {config.cost_bps:g} bps taker cost reported separately; '
        'margin_after_cost_bps = gross_mean_bps - cost is continuous diagnostic margin, '
        'not executed PnL.',
        '- Funding diagnostic (optional read-only 8h table, strictly validated locally): for each scored trade '
        'funding_bps = -side * sum(rate*10000) over settlements with entry < ts <= exit '
        '(long pays positive rate); any settlement in the hold window missing from the '
        'table makes funding unknown. Funding means and margin_after_cost_and_funding are '
        'reported only over trades with known funding; funding is never mixed into gross.',
        '',
        '## Multiplicity',
        '',
        f'- Rule/TF variants: {len(RULES)} ({", ".join(rule for rule, _tf in RULES)}).',
        f'- Rule rows (rule x side x horizon): {rule_rows_per_window} per window, '
        f'{total_rule_rows} total across {count} windows.',
        f'- Result rows (rule x side x horizon x {len(GROUPS)} groups): '
        f'{rule_rows_per_window * len(GROUPS)} per window, {len(result.rows)} total.',
        f'- Baseline rows (TF x side x horizon): {baseline_rows_per_window} per window, '
        f'{baseline_rows_per_window * count} total (reported as columns on every rule row).',
        '',
        '## Preregistered protocol windows (reference)',
        '',
    ]
    for name, first, last in PREREGISTERED_WINDOWS:
        lines.append(f'- {name}: {first}..{last} inclusive UTC')
    lines.extend(['', '## Run windows', ''])
    if window_names:
        for name, (first, last) in result.windows.items():
            lines.append(f'- {name}: {first}..{last} inclusive UTC')
    else:
        lines.append('- none')
    lines.extend(['', '## Coverage, split and resource', ''])
    for label, (first, last) in result.windows.items():
        coverage = result.coverage[label]
        missing = coverage['missing_dates']
        missing_text = ', '.join(str(day) for day in missing) if missing else 'none'
        eligible = result.first_eligible.get(label, {})
        eligible_text = ', '.join(
            f'{TF_NAMES[tf]}={eligible.get(tf) or "none"}' for tf in TFS)
        lines.extend([
            f'### {label} ({first}..{last} inclusive UTC)',
            '',
            f"- first eligible decision: {eligible_text}",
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
            'and its own warmup admission and coverage.',
            '',
        ])
    lines.extend([
        '### Resource and determinism',
        '',
        f'- diagnostic_cost_bps: {config.cost_bps:g}',
        f'- active-UTC-day block bootstrap: shared block_bootstrap_mean_ci reuse, '
        f'resamples={config.bootstrap_resamples}, seed={config.seed}; descriptive CI only, '
        'no p-value or certification',
        f'- resource guard: min_free_ram_gb={config.min_free_ram_gb:g}, '
        f'max_rss_gb={config.max_rss_gb:g}, low_priority={config.low_priority}, '
        'monitor_interval_seconds=0.25',
        '- bounded streaming: one 1m day buffer at a time with compact TF states/aggregates; '
        'missing/duplicate slots are never fabricated; no worktree scratch writes',
        '- coverage is read-only via CompressionMarketSource (primary data root plus optional '
        'older 1m kline directory); input files are never modified',
        f'- funding diagnostic: {"enabled" if result.funding_enabled else "not provided"}',
        '- artifacts: SUMMARY.md, results.csv written deterministically and published atomically',
        '',
        '## Rule results',
        '',
        'Each row is window x rule x TF x side x horizon x group. `base` is the common '
        'admitted cohort; `flow_aligned`, `flow_reject` and `flow_unknown` are nested '
        'subsets of that same admitted cohort. `raw_events` and common_overlap_rejected '
        'are inclusive common totals copied to every group row. `active_days` counts '
        'distinct UTC days of exact 1m entry. Baseline columns use every completed '
        'decision bar of that TF/side/horizon; timing_value_bps is observational. '
        'Floors are reporting diagnostics, not gates.',
        '',
        '| Window | Rule | TF | Side | Horizon | Group | Raw | Overlap | Admitted | '
        'Scored | Entry unavail | Path unavail | Split | Active days | Aligned | Reject | '
        'Unknown | Gross bps | CI low | CI high | Baseline gross | Timing value | Cost bps | '
        'Margin after cost | Funding known | Funding unknown | Funding mean | '
        'Margin after cost+funding | Count floor | Floors met |',
        '|---|---|---:|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|'
        '---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    for row in result.rows:
        lines.append(
            f"| {row['window']} | {row['rule']} | {row['tf_minutes']} | {row['side']} | "
            f"{row['horizon_minutes']} | {row['group']} | {row['raw_events']} | "
            f"{row['common_overlap_rejected']} | {row['admitted']} | {row['scored']} | "
            f"{row['entry_unavailable']} | {row['path_unavailable']} | "
            f"{row['split_censored']} | {row['active_days']} | {row['flow_aligned']} | "
            f"{row['flow_reject']} | {row['flow_unknown']} | "
            f"{_number(row['gross_mean_bps'])} | {_number(row['gross_day_ci_low_bps'])} | "
            f"{_number(row['gross_day_ci_high_bps'])} | "
            f"{_number(row['baseline_gross_mean_bps'])} | "
            f"{_number(row['timing_value_bps'])} | {_number(row['diagnostic_cost_bps'])} | "
            f"{_number(row['margin_after_cost_bps'])} | {row['funding_known']} | "
            f"{row['funding_unknown']} | {_number(row['funding_mean_bps'])} | "
            f"{_number(row['margin_after_cost_and_funding_bps'])} | "
            f"{row['count_floor']} | {row['floors_met']} |")
    return '\n'.join(lines) + '\n'


def write_outputs(result: StudyResult, config: Config, output: Path, *,
                  safety_check) -> None:
    if config.rule_set == 'plateau':
        from .plateau_report import write_plateau_outputs
        return write_plateau_outputs(result, config, output,
                                     safety_check=safety_check)
    if output.exists():
        raise ValueError(f'output must be a new directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.swing-horizon-', dir=output.parent) as temp:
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
