"""Deterministic atomic reports for the BTC external-feature study."""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from backend_nautilus.analysis.positioning_study.report import (
    COVERAGE_FIELDS, NEIGHBOURS_FIELDS, NULL_FIELDS, PER_YEAR_FIELDS,
    TRADES_FIELDS, _csv_value, _json_safe, _number,
)

from .models import StudyResult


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
        elif 'min_quarter_removal_mean_bps' in obs:
            detail = (f" ({_number(obs['min_quarter_removal_mean_bps'])}"
                      " bps)")
        elif 'timing_p' in obs:
            detail = (f" (p={_number(obs['timing_p'], '.4g')}, "
                      f"boot={_number(obs['bootstrap_p'], '.4g')})")
        elif 'positive_years' in obs:
            detail = f" ({obs['positive_years']}/3)"
    return f'{status}{detail}'


def build_summary(result: StudyResult) -> str:
    payload = result.gates_payload
    stage = result.stage
    config = payload.get('config', {})
    ideas = payload.get('ideas', {})
    lines = [
        f'# BTC External-Feature Study Summary — {stage}',
        '',
        '## Gate table',
        '',
    ]
    if stage == 'discovery':
        lines.extend([
            '| Idea | Name | a scored floor | b net mean > 0 | '
            'c timing-null p <= 0.05 | d >= 3/4 neighbours | '
            'e min-quarter-removed mean > 0 | Label | Survivor |',
            '|---|---|---|---|---|---|---|---|---|',
        ])
        for idea in ideas:
            item = ideas[idea]
            g = item.get('gates', {})
            lines.append(
                f"| {idea} | {item.get('name')} | "
                f"{_gate_cell(g.get('a', {}))} | "
                f"{_gate_cell(g.get('b', {}))} | "
                f"{_gate_cell(g.get('c', {}))} | "
                f"{_gate_cell(g.get('d', {}))} | "
                f"{_gate_cell(g.get('e', {}))} | "
                f"{item.get('label')} | "
                f"{'YES' if item.get('survivor') else 'NO'} |")
        survivors = payload.get('survivors', [])
        lines.extend([
            '',
            "**Discovery survivors: "
            f"{', '.join(survivors) if survivors else 'none'}**",
            '',
        ])
    else:
        lines.extend([
            '| Idea | Name | a scored floor | b net mean > 0 | '
            'c Holm p-values <= 0.05 | d min-quarter-removed mean > 0 | '
            'e >= 3/4 neighbours | f >= 2/3 years positive | Verdict |',
            '|---|---|---|---|---|---|---|---|---|',
        ])
        for idea in ideas:
            item = ideas[idea]
            g = item.get('gates', {})
            lines.append(
                f"| {idea} | {item.get('name')} | "
                f"{_gate_cell(g.get('a', {}))} | "
                f"{_gate_cell(g.get('b', {}))} | "
                f"{_gate_cell(g.get('c', {}))} | "
                f"{_gate_cell(g.get('d', {}))} | "
                f"{_gate_cell(g.get('e', {}))} | "
                f"{_gate_cell(g.get('f', {}))} | "
                f"{item.get('verdict')} |")
        confirmed = payload.get('confirmed', [])
        lines.extend([
            '',
            "**Confirmed: "
            f"{', '.join(confirmed) if confirmed else 'none'}**",
            '',
        ])
    lines.extend([
        'Plain wording: PASS means the preregistered gate passed. '
        'Discovery survivor requires all five gates (a-e); confirmation '
        'CONFIRMED requires all six gates (a-f). Even CONFIRMED only means '
        'it is worth building a tradable version: these external features do '
        'not exist in the trading engine, so that requires new data feeds, a '
        'stop and a fresh Replay Nautilus; it is not evidence for paper/real '
        'by itself (S9). NOT CONFIRMED, a non-survivor, or a negative result '
        'is not proof that no edge exists.',
        '',
        '## Disclosure and clock boundaries',
        '',
        f"- {payload.get('disclosure', '')}",
        f"- Running count caveat (S9): {payload.get('running_ideas_this_study')} "
        f"ideas here, {payload.get('running_ideas_with_positioning_study')} "
        'with the positioning study, and earlier studies in this search '
        'screened thousands of rule variants on the same BTC prices, so '
        'nominal p-values understate the chance of a false positive.',
        f"- Stage decisions: {config.get('stage_first')}.."
        f"{config.get('stage_last')} inclusive UTC; trades may not cross the "
        'stage boundary.',
        '- Timing inherited from positioning_study (S1/S3): entry is the 1m '
        'open at T+5min, exit at entry+H; greedy non-overlap admission per '
        'idea with both sides together; split-censored entries consume '
        'admission. Q1/Q2/Q3 decide every 4h (00/04/08/12/16/20 UTC); Q4 at '
        '00:00 UTC daily; Q5 at 22:00 UTC on US trading days only. Hourly '
        'external closes are known only when their hour has ended by T.',
        '- Q1 needs >=22/24 and >=150/168 matched hourly Coinbase/Binance '
        'spot premiums; Q2 needs >=95% of 720 hourly perpetual log returns '
        'and a DVOL close not older than 3h (ts is bar open, close known at '
        'ts+1h); Q3 needs >=22/24 hours from the single quarterly contract '
        'chosen at T (nearest expiry >=30 days away, expiry 08:00 UTC; '
        'post-expiry rows never used); Q4 uses the last supply row <=T-24h '
        'and exact 7-day prior stamp (provider revisions not clean, not '
        'point-in-time); Q5 uses QQQ sessions closed by T (20:00 UTC EDT / '
        '21:00 UTC EST), holidays absent, null adjclose treated as missing.',
        '- Thresholds are trailing-180-day causal percentiles at the same '
        'schedule, excluding the current value, with >=80% expected valid '
        'samples (for Q5, of the sessions in the window); no full-sample '
        'statistic is used.',
        '- Costs inherited: 13 bps round trip primary plus signed funding '
        'for settlements entry < ts <= exit (long pays positive rates); 11 '
        'and 20 bps also reported in trades/per-year stats.',
        '',
        '## Statistics, timing null and minimum detectable effect',
        '',
        '| Idea | Scored | Long | Short | Net mean bps | Net median bps | '
        'Win rate | Profit factor | Worst bps | Max DD bps | '
        'Remove top 5% mean bps | Symmetric 5% trimmed mean bps | '
        'Min-quarter-removal mean bps | Min-removal quarter | '
        'Min-removal quarter trades | Min-removal quarter net share | '
        'Timing-null p | Bootstrap p | Null mean | Null sd | MDE bps |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    null_by_idea = {row['idea']: row for row in result.null_rows}
    for idea in ideas:
        stats = ideas[idea].get('stats', {})
        nrow = null_by_idea.get(idea, {})
        lines.append(
            f"| {idea} | {_csv_value(stats.get('scored_trades'))} | "
            f"{_csv_value(stats.get('long_trades'))} | "
            f"{_csv_value(stats.get('short_trades'))} | "
            f"{_number(stats.get('net_mean_bps'))} | "
            f"{_number(stats.get('net_median_bps'))} | "
            f"{_number(stats.get('win_rate'), '.4f')} | "
            f"{_number(stats.get('profit_factor'), '.4f')} | "
            f"{_number(stats.get('worst_bps'))} | "
            f"{_number(stats.get('max_drawdown_bps'))} | "
            f"{_number(stats.get('remove_top5_mean_bps'))} | "
            f"{_number(stats.get('symmetric_trimmed_mean_bps'))} | "
            f"{_number(stats.get('min_quarter_removal_mean_bps'))} | "
            f"{_csv_value(stats.get('min_quarter_removal_quarter'))} | "
            f"{_csv_value(stats.get('min_quarter_removal_trades'))} | "
            f"{_number(stats.get('min_quarter_removal_net_share'), '.4f')} | "
            f"{_number(nrow.get('p_value'), '.4g')} | "
            f"{_number(stats.get('bootstrap_p'), '.4g')} | "
            f"{_number(nrow.get('null_mean'))} | "
            f"{_number(nrow.get('null_sd'))} | "
            f"{_number(nrow.get('mde_bps'))} |")
    lines.extend([
        '',
        'Q1-Q5 timing null circularly shifts the signal series within the '
        'stage by a random offset of at least 10 days (same admission, costs '
        'and funding); Q1-Q4 use their scheduled slot grid, Q5 uses a '
        'calendar-daily 22:00 grid with zeros on non-trading days so the '
        'shift is whole calendar days. One-sided p = (1 + #{null >= '
        'observed}) / (valid_draws + 1). Bootstrap p is the share of '
        'UTC-month block bootstrap means <= 0. MDE is (z_0.95 + z_0.80) x '
        'null spread (80% power, one-sided 5%). S8/L5 change: gate d/e is the '
        'MINIMUM over calendar quarters (by UTC entry date) of the net mean '
        'of all remaining trades after removing that quarter; it must be > 0, '
        'and all trades in one quarter fails. The quarter giving the minimum, '
        'its trade count and its share of total net are reported. Top-5%-'
        'removal and symmetric 5% trimming are also reported for every idea.',
        '',
        '## Confirmation Holm family',
        '',
        'Confirmation gate (c) uses the four confirmation p-values already '
        'spent by the previous study (0.07529, 0.2176, 0.08529, 0.3228) plus '
        'two p-values per survivor (timing-null and bootstrap) in standard '
        'step-down Holm at alpha 0.05; both of a survivor\'s p-values must '
        'be rejected. Gate (f) requires net mean > 0 in at least 2 of the 3 '
        'years 2024, 2025, 2026 (missing/non-positive year counts as not '
        'positive).',
        '',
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
        '- Idea feature availability / threshold readiness / signals / '
        'scored trades per month are in `coverage.csv`. Missing/null/'
        'non-finite external values are missing; no forward-fill beyond the '
        'preregistered limits.',
        '- Data-quality facts (L3): coinbase_btcusd_1h has 7 gaps; '
        'deribit_dvol_1h starts 2021-03-24 with 1 gap (Q2 has no percentile '
        'until about late August 2021); cm_btcusd_1h has 27 quarterlies '
        'plus BTCUSD_PERP and about 400 rows stamped after contract expiry '
        'which are never used; stablecoin_supply_1d has no gaps but 29 days '
        'with |change|>3% (early-2021 provider revisions/launches and the '
        'May-2022 UST collapse) which are not cleaned; qqq_1d is one row '
        'per session and its last row (2026-12-22) is null/missing.',
        '- Discovery loaders and input fingerprints exclude external and '
        'price data after 2023-12-31 23:59 UTC; confirmation re-checks the '
        'shared discovery-prefix fingerprints and recomputes discovery '
        'survivors from stored five gates before evaluating only survivors.',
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
    with TemporaryDirectory(prefix='.external-study-',
                            dir=output.parent) as temp:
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
