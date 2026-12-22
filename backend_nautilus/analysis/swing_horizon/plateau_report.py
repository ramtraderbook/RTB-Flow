"""Deterministic reports for the opt-in plateau swing-horizon mode."""
from __future__ import annotations

import csv
from pathlib import Path
from tempfile import TemporaryDirectory

from .engine import GROUPS, SIDES, StudyResult
from .plateau import (
    PLATEAU_CELL_FIELDS, PLATEAU_HOLDS, PLATEAU_MIN_POSITIVE_YEARS,
    PLATEAU_MIN_QUALIFYING_CELLS, PLATEAU_RULES, PLATEAU_TF_NAMES,
    PLATEAU_TOTAL_YEARS, PLATEAU_WARMUP_DAYS, PLATEAU_WINDOWS,
    POOLED_FIELDS,
)
from .report import RESULT_FIELDS, _csv_value, _number


def _write_csv(path: Path, fields: tuple[str, ...], rows: list[dict],
               safety_check) -> None:
    with path.open('w', encoding='utf-8', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=list(fields), lineterminator='\n')
        writer.writeheader()
        for index, row in enumerate(rows):
            if index % 64 == 0:
                safety_check()
            writer.writerow({field: _csv_value(row.get(field)) for field in fields})


def _plateau_summary(result: StudyResult) -> str:
    config = result.config
    window_names = list(result.windows)
    count = len(window_names)
    rule_rows_per_window = len(PLATEAU_RULES) * len(SIDES) * len(PLATEAU_HOLDS)
    total_rule_rows = rule_rows_per_window * count
    baseline_rows_per_window = 2 * len(SIDES) * len(PLATEAU_HOLDS)
    pooled_rows = result.pooled_rows or []
    cells = result.plateau_cells or []
    criteria = result.plateau_criteria or []
    lines = [
        '# BTC Swing Horizon Plateau Study Summary',
        '',
        'Research-only standalone additive diagnostic (opt-in plateau rule set). '
        'It is not execution evidence, certification, strategy approval or '
        'promotion evidence. It never feeds the Signal Engine or bots and does not '
        'touch the Cribado cache hash surface.',
        '',
        '## Frozen plateau and intraday rules (no tuning, no fitting)',
        '',
        f'- Grid: prior-N lookbacks N={{10, 15, 20, 30, 55}} completed 1D bars x '
        f'holds H={"/".join(str(h) for h in PLATEAU_HOLDS)} minutes, mirrored '
        'LONG/SHORT. Rule names `donchian_1d_lbN` and `donchian_intraday_lbN`.',
        '- Daily rule: decision at the completed 1D close, strict close > max high '
        'of the previous N completed 1D bars (LONG) or < min low (SHORT); equality '
        'does not trigger; entry is the next 1m open; exit is the open at entry+H. '
        'The current day and all current/later bars are excluded from prior-N.',
        '- Intraday variant: during UTC day D, at each completed 5m bar close T, '
        'LONG if 5m close is strictly greater than the max high of the N completed '
        '1D bars before day D (SHORT strictly below their min low); entry is the '
        'next 1m open after T; same N and H grid. At most one admitted trade per '
        'rule/side/H per UTC day plus the usual greedy non-overlap '
        '(next entry >= previous entry + H).',
        '- Drift baseline: every completed decision bar of the rule decision TF '
        '(1D for daily rules, 5m for intraday rules) taken in that side with the '
        'same side/H/admission and same outcome function; timing_value_bps = rule '
        'gross - baseline gross (observational).',
        '- Nested flow layer on the same admitted cohort: '
        'side*(2*taker_buy - volume)/volume > 0 on the decision bar, strict with '
        'exact Decimal boundary near zero; report base, flow_aligned, flow_reject, '
        'flow_unknown; subsets never re-admit.',
        '- Funding diagnostic (optional read-only 8h table): -side * sum(rate*10000) '
        'over settlements entry < ts <= exit; any missing settlement makes funding '
        'unknown; never mixed into gross.',
        f'- Cost: {config.cost_bps:g} bps diagnostic taker cost; '
        'margin_after_cost_bps = gross_mean_bps - cost. Floors are reporting '
        'diagnostics: design >=60, eval >=30, other labels >=15 scored trades.',
        f'- Warmup: fresh state per window; at most {PLATEAU_WARMUP_DAYS} preceding '
        'UTC days capped at data start 2020-01-01. All plateau rules of a decision '
        'TF wait until the longest lookback (55 completed 1D bars prior) is ready.',
        '',
        '## Windows, pooling and plateau criterion',
        '',
        '- Seven preregistered calendar-year windows in one run:',
    ]
    for name, first, last in PLATEAU_WINDOWS:
        lines.append(f'  - {name}: {first}..{last} inclusive UTC')
    lines.extend([
        '- Pooled 2020-01-02..2026-12-12 is reported by aggregating the yearly '
        'scored trades (trade-count weighted gross and baseline means) rather than '
        're-running one pooled window, because a pooled re-run would change greedy '
        'admission at year boundaries. Yearly windows keep fresh admission/state.',
        f'- Preregistered criterion on base-group cells: a grid/side passes if '
        f'>= {PLATEAU_MIN_QUALIFYING_CELLS} of 25 (N,H) cells have pooled '
        f'timing_value > 0 AND timing_value > 0 in >= '
        f'{PLATEAU_MIN_POSITIVE_YEARS} of {PLATEAU_TOTAL_YEARS} years. Reported '
        'for LONG daily, SHORT daily, LONG intraday and SHORT intraday; no tuning.',
        '',
        '## Multiplicity',
        '',
        f'- Rule/TF variants: {len(PLATEAU_RULES)} '
        f'({", ".join(rule for rule, _tf in PLATEAU_RULES)}).',
        f'- Rule rows (rule x side x horizon): {rule_rows_per_window} per window, '
        f'{total_rule_rows} total across {count} windows; result rows including '
        f'{len(GROUPS)} groups: {rule_rows_per_window * len(GROUPS)} per window, '
        f'{len(result.rows)} total.',
        f'- Baseline rows (decision TF x side x horizon): {baseline_rows_per_window} '
        f'per window, {baseline_rows_per_window * count} total (columns on every '
        'rule row).',
        f'- Pooled rows (rule x TF x side x horizon x group): {len(pooled_rows)}.',
        f'- Plateau cell rows (grid x side x N x H, base group): {len(cells)}.',
        '',
        '## Run windows',
        '',
    ])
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
            f'{PLATEAU_TF_NAMES[tf]}={eligible.get(tf) or "none"}'
            for tf in (5, 1440))
        lines.extend([
            f'### {label} ({first}..{last} inclusive UTC)',
            '',
            f'- first eligible decision: {eligible_text}',
            f"- UTC days: total={coverage['days_total']}, "
            f"with_data={coverage['days_with_data']}, "
            f"missing={coverage['days_missing']}, "
            f"complete_1440m={coverage['days_complete']}, "
            f"partial={coverage['days_partial']}",
            f"- minutes: expected={coverage['minutes_expected']}, "
            f"observed={coverage['minutes_observed']}, "
            f"missing={coverage['minutes_missing']}",
            f"- extra-directory filled minutes: {coverage['extra_filled_minutes']}",
            f"- taker_buy known minutes: {coverage['taker_buy_known_minutes']}, "
            f"unknown observed minutes: "
            f"{coverage['taker_buy_unknown_observed_minutes']}",
            f'- missing UTC days: {missing_text}',
            '- split boundary: outcomes crossing the window end fail closed '
            '(split_censored); each window is evaluated independently with fresh '
            'state and its own warmup admission and coverage.',
            '',
        ])
    lines.extend([
        '### Resource and determinism',
        '',
        f'- diagnostic_cost_bps: {config.cost_bps:g}',
        f'- active-UTC-day block bootstrap: shared block_bootstrap_mean_ci reuse, '
        f'resamples={config.bootstrap_resamples}, seed={config.seed}; descriptive '
        'CI only, no p-value or certification',
        f'- resource guard: min_free_ram_gb={config.min_free_ram_gb:g}, '
        f'max_rss_gb={config.max_rss_gb:g}, low_priority={config.low_priority}, '
        'monitor_interval_seconds=0.25',
        '- bounded streaming: one 1m day buffer at a time, compact daily history '
        'and aggregates; 5m intraday decisions stream within each day and pending '
        'holds are bounded by max H=1440m; no worktree scratch writes',
        f'- funding diagnostic: {"enabled" if result.funding_enabled else "not provided"}',
        '- artifacts: SUMMARY.md, results.csv, pooled.csv, plateau_cells.csv '
        'written deterministically and published atomically',
        '',
        '## Plateau criterion results',
        '',
        'Criterion evaluated on the base group only, and only when the run windows '
        'are exactly the frozen seven-year S13 set; other windows report the '
        'criterion as not evaluated (non-preregistered windows). PASS requires at '
        'least 15 of 25 (N,H) cells with pooled timing value > 0 and timing value '
        '> 0 in at least 5 of 7 years.',
        '',
        '| Grid | Side | Cells | Positive pooled cells | Positive-year cells | '
        'Qualifying cells | Required cells | Required years | Years | Criterion |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---|',
    ])
    for item in criteria:
        if item['criterion_met'] is None:
            status = 'not evaluated'
        else:
            status = 'met' if item['criterion_met'] else 'not met'
        lines.append(
            f"| {item['grid']} | {item['side']} | {item['cells_total']} | "
            f"{item['positive_pooled_cells']} | {item['positive_year_cells']} | "
            f"{item['qualifying_cells']} | "
            f"{item['required_qualifying_cells']} | "
            f"{item['required_positive_years']} | {item['years_total']} | "
            f"{status} |")
    lines.append('')
    for item in criteria:
        if item['criterion_met'] is None:
            verdict = 'not evaluated (non-preregistered windows)'
        elif item['criterion_met']:
            verdict = 'PASS (met)'
        else:
            verdict = 'FAIL (not met)'
        lines.append(
            f"- {item['side']} {item['grid']} plateau criterion: {verdict}; "
            f"qualifying cells {item['qualifying_cells']}/{item['cells_total']} "
            f"(required >= {item['required_qualifying_cells']}), positive pooled "
            f"cells {item['positive_pooled_cells']}, positive-year cells "
            f"{item['positive_year_cells']}, years {item['years_total']}.")
    lines.extend([
        '',
        '## Per-cell pooled results (base group)',
        '',
        'Each cell is one (grid, side, N, H) base cohort. Pooled trades/gross are '
        'trade-count weighted; pooled timing value is the trade-count-weighted sum '
        'of yearly timing values (rule gross - baseline gross) divided by rule '
        'scored trades across years (years with zero rule trades contribute '
        'nothing), controlling for regime drift across years. '
        '`pooled.csv` also keeps the raw pooled gross minus pooled baseline '
        'difference separately as `pooled_gross_minus_pooled_baseline_bps`. '
        'Years positive gross/timing count the yearly windows. '
        '`margin_after_cost` subtracts the 13 bps diagnostic cost.',
        '',
        '| Grid | Rule | TF | Side | Horizon | Group | Pooled trades | '
        'Pooled gross bps | Pooled timing bps | Years positive gross | '
        'Years positive timing | Years | Margin after 13 bps | Grid qualifying | '
        'Grid criterion |',
        '|---|---|---:|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|',
    ])
    for cell in cells:
        lines.append(
            f"| {cell['grid']} | {cell['rule']} | {cell['tf_minutes']} | "
            f"{cell['side']} | {cell['horizon_minutes']} | {cell['group']} | "
            f"{cell['pooled_trades']} | {_number(cell['pooled_gross_mean_bps'])} | "
            f"{_number(cell['pooled_timing_value_bps'])} | "
            f"{cell['years_positive_gross']} | {cell['years_positive_timing']} | "
            f"{cell['years_total']} | {_number(cell['margin_after_cost_bps'])} | "
            f"{cell['grid_qualifying_cells']}/{cell['grid_cells_total']} | "
            f"{cell['grid_criterion_met'] if isinstance(cell['grid_criterion_met'], str) else ('met' if cell['grid_criterion_met'] else 'not met')} |")
    return '\n'.join(lines) + '\n'


def write_plateau_outputs(result: StudyResult, config, output: Path, *,
                          safety_check) -> None:
    if output.exists():
        raise ValueError(f'output must be a new directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.swing-horizon-', dir=output.parent) as temp:
        stage = Path(temp) / 'report'
        stage.mkdir()
        safety_check()
        _write_csv(stage / 'results.csv', RESULT_FIELDS, result.rows, safety_check)
        _write_csv(stage / 'pooled.csv', POOLED_FIELDS,
                   result.pooled_rows or [], safety_check)
        _write_csv(stage / 'plateau_cells.csv', PLATEAU_CELL_FIELDS,
                   result.plateau_cells or [], safety_check)
        (stage / 'SUMMARY.md').write_text(
            _plateau_summary(result), encoding='utf-8', newline='\n')
        safety_check()
        stage.rename(output)
