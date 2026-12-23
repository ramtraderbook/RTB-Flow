"""Deterministic reports for the Donchian robustness study."""
from __future__ import annotations

import csv
from datetime import date
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .engine import (
    COST_BPS, REPORT_COSTS, STOP_KS, StudyResult,
)

TRADES_FIELDS = (
    'dataset', 'window', 'year', 'rule', 'lookback', 'side',
    'horizon_minutes', 'decision_day', 'entry_time', 'exit_time',
    'entry_price', 'exit_price', 'stop_k', 'stop_price', 'stop_hit', 'atr14',
    'mae_bps', 'gross_bps', 'cost_bps', 'funding_known', 'funding_bps',
    'net_bps', 'net_before_funding_bps', 'net_11bps', 'net_20bps',
)
PER_YEAR_FIELDS = (
    'dataset', 'window', 'scored_trades', 'funding_known', 'funding_unknown',
    'gross_mean_bps', 'net_mean_bps', 'net_median_bps', 'win_rate',
    'net_ci_low_bps', 'net_ci_high_bps', 'net_11bps_mean_bps',
    'net_20bps_mean_bps',
)
GRID_FIELDS = (
    'dataset', 'rule', 'lookback', 'horizon_minutes', 'side',
    'scored_trades', 'gross_mean_bps', 'net_before_funding_bps',
    'funding_known', 'funding_unknown', 'funding_mean_bps', 'net_mean_bps',
    'net_11bps_mean_bps', 'net_20bps_mean_bps',
)
STOPS_FIELDS = (
    'dataset', 'stop_k', 'scored_trades', 'funding_known', 'funding_unknown',
    'stop_hit_rate', 'net_mean_bps', 'net_median_bps', 'win_rate',
    'profit_factor', 'worst_bps', 'max_drawdown_bps',
    'top_1pct_net_share', 'top_2pct_net_share', 'top_5pct_net_share',
    'top_10pct_net_share', 'remove_top5_mean_bps',
    'remove_top_bottom5_mean_bps', 'net_ci_low_bps', 'net_ci_high_bps',
    'mae_p50_bps', 'mae_p90_bps', 'mae_p95_bps', 'mae_max_bps',
)
NULL_FIELDS = (
    'statistic', 'observed_bps', 'null_mean_bps', 'null_p95_bps',
    'null_max_bps', 'exceedances', 'draws', 'seed', 'p_value',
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
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    return str(value)


def _json_safe(value):
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, date):
        return value.isoformat()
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


def _write_csv(path: Path, fields: tuple[str, ...], rows: list[dict],
               safety_check) -> None:
    with path.open('w', encoding='utf-8', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=list(fields),
                                lineterminator='\n')
        writer.writeheader()
        for index, row in enumerate(rows):
            if index % 64 == 0:
                safety_check()
            writer.writerow({field: _csv_value(row.get(field))
                             for field in fields})


def _gate_observed_text(key: str, observed: dict) -> str:
    if key == 'G1':
        return (f"net mean {_number(observed.get('net_mean_bps'))} bps, "
                f"CI low {_number(observed.get('ci_low_bps'))} bps")
    if key == 'G2':
        return (f"remove-top-5% mean "
                f"{_number(observed.get('remove_top5_mean_bps'))} bps")
    if key == 'G3':
        loyo = observed.get('loyo_means_bps') or {}
        parts = [f"{year}={_number(value)}" for year, value in loyo.items()]
        return 'LOYO bps: ' + (', '.join(parts) if parts else 'n/a')
    if key == 'G4':
        return f"p_b={_number(observed.get('p_b'), '.4g')}"
    if key == 'G5':
        return (f"k=2 mean {_number(observed.get('primary_stop_net_mean_bps'))} "
                f"bps, no-stop {_number(observed.get('no_stop_net_mean_bps'))} "
                f"bps, positive k count "
                f"{observed.get('positive_stop_k_count')}/4")
    if key == 'G6':
        return (f"spot scored={observed.get('spot_scored')}, "
                f"net mean {_number(observed.get('spot_net_mean_bps'))} bps")
    return json.dumps(_json_safe(observed), sort_keys=True)


def _summary(result: StudyResult) -> str:
    gates_payload = result.gates['gates']
    verdict = result.gates['verdict']
    seen = result.seen_primary
    spot = result.spot_primary
    spot2 = result.spot_secondary
    config = result.config
    lines = [
        '# BTC Donchian Robustness Study Summary',
        '',
        '## Gates',
        '',
        '| Gate | Requirement | Observed | Status |',
        '|---|---|---|---|',
    ]
    for key in ('G1', 'G2', 'G3', 'G4', 'G5', 'G6'):
        gate = gates_payload[key]
        lines.append(
            f"| {key} | {gate['requirement']} | "
            f"{_gate_observed_text(key, gate['observed'])} | "
            f"{gate['status']} |")
    lines.extend([
        '',
        f'**Verdict: {verdict}**',
        '',
        'Plain wording: PASS means every preregistered gate passed. A PASS is '
        'not evidence for paper by itself; it only means it is worth writing a '
        'tradable YAML with a stop and validating it with a fresh Replay '
        'Nautilus (S11). FAIL means G6 failed, the G1 point estimate was <= 0, '
        'or at least two gates failed. Otherwise the verdict is INCONCLUSIVE.',
        '',
        '## Seen data and honesty note',
        '',
        '- The seven yearly windows y2020..y2026 (2020-01-02..2026-12-12, '
        '`y2026` ending 2026-12-12) were already used to pick this rule: these '
        'are not out-of-sample data. Pooled "seen" aggregates the yearly '
        'scored trades by trade count without re-running a pooled window.',
        '- Spot (`spot_2017_2019`, 2017-08-17..2019-12-31) is a proxy for the '
        'perpetual, not the perpetual itself; it has no funding. Primary spot '
        'uses the amended completeness rule (>= 800 of 1440 slots and slot '
        '23:59 exists) and drives G6; the strict all-1440-slots secondary '
        'variant is reported only and never used for the verdict.',
        '- `funding_bps` is the signed funding cost (long pays positive '
        'rates); `net = gross - cost - funding`. Trades with a missing '
        'settlement are funding unknown, excluded from net-of-funding '
        'statistics and counted.',
        '',
        '## Headline numbers (primary cell donchian_1d_lb20 LONG H=720)',
        '',
        '| Dataset | Scored | Funding known | Funding unknown | Gross mean bps | '
        'Net mean bps | CI low bps | CI high bps |',
        '|---|---:|---:|---:|---:|---:|---:|---:|',
        f"| seen | {seen.get('scored')} | {seen.get('funding_known')} | "
        f"{seen.get('funding_unknown')} | "
        f"{_number(seen.get('gross_mean_bps'))} | "
        f"{_number(seen.get('net_mean_bps'))} | "
        f"{_number(seen.get('ci_low_bps'))} | "
        f"{_number(seen.get('ci_high_bps'))} |",
        f"| spot primary | {spot.get('scored')} | "
        f"{spot.get('funding_known') if spot.get('funding_known') is not None else 'n/a'} | "
        f"{spot.get('funding_unknown') if spot.get('funding_unknown') is not None else 'n/a'} | "
        f"{_number(spot.get('gross_mean_bps'))} | "
        f"{_number(spot.get('net_mean_bps'))} | "
        f"{_number(spot.get('ci_low_bps'))} | "
        f"{_number(spot.get('ci_high_bps'))} |",
        f"| spot secondary strict | {spot2.get('scored')} | n/a | n/a | "
        f"{_number(spot2.get('gross_mean_bps'))} | "
        f"{_number(spot2.get('net_mean_bps'))} | "
        f"{_number(spot2.get('ci_low_bps'))} | "
        f"{_number(spot2.get('ci_high_bps'))} |",
        '',
        '### Cost sensitivity (gross, 11/13/20 bps diagnostic taker cost)',
        '',
    ])
    for dataset, label in (('seen', 'seen'), ('spot', 'spot primary')):
        row = next(
            (item for item in result.per_year_rows
             if item['dataset'] == dataset
             and item['window'] in ('seen', 'spot_2017_2019')),
            None)
        if row is not None:
            lines.append(
                f"- {label}: gross {_number(row.get('gross_mean_bps'))} bps; "
                f"net@11 {_number(row.get('net_11bps_mean_bps'))} bps; "
                f"net@13 {_number(row.get('net_mean_bps'))} bps; "
                f"net@20 {_number(row.get('net_20bps_mean_bps'))} bps.")
    lines.extend([
        '',
        '## Concentration (primary cell)',
        '',
        '| Dataset | Mean bps | Median bps | Win rate | Profit factor | '
        'Worst bps | Max drawdown bps | Top 1% share | Top 2% share | '
        'Top 5% share | Top 10% share | Remove top 5% mean | '
        'Remove top+bottom 5% mean |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    for dataset, label in (('seen', 'seen'), ('spot', 'spot primary')):
        row = next(
            (item for item in result.per_year_rows
             if item['dataset'] == dataset
             and item['window'] in ('seen', 'spot_2017_2019')),
            None)
        if row is not None:
            # Concentration detail lives in stops.csv (no-stop row) too.
            stop_row = next(
                (item for item in result.stops_rows
                 if item['dataset'] == dataset and item['stop_k'] == '0'),
                None)
            if stop_row is not None:
                lines.append(
                    f"| {label} | {_number(stop_row.get('net_mean_bps'))} | "
                    f"{_number(stop_row.get('net_median_bps'))} | "
                    f"{_number(stop_row.get('win_rate'), '.4f')} | "
                    f"{_number(stop_row.get('profit_factor'), '.4f')} | "
                    f"{_number(stop_row.get('worst_bps'))} | "
                    f"{_number(stop_row.get('max_drawdown_bps'))} | "
                    f"{_number(stop_row.get('top_1pct_net_share'), '.4f')} | "
                    f"{_number(stop_row.get('top_2pct_net_share'), '.4f')} | "
                    f"{_number(stop_row.get('top_5pct_net_share'), '.4f')} | "
                    f"{_number(stop_row.get('top_10pct_net_share'), '.4f')} | "
                    f"{_number(stop_row.get('remove_top5_mean_bps'))} | "
                    f"{_number(stop_row.get('remove_top_bottom5_mean_bps'))} |")
    lines.extend([
        '',
        '## Stops (primary cell)',
        '',
        '| Dataset | stop k | Scored | Stop hit rate | Net mean bps | '
        'Worst bps | Max drawdown bps | Remove top 5% mean | MAE p50 | '
        'MAE p90 | MAE p95 | MAE max |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    for row in result.stops_rows:
        lines.append(
            f"| {row['dataset']} | {row['stop_k']} | "
            f"{row['scored_trades']} | "
            f"{_number(row.get('stop_hit_rate'), '.4f')} | "
            f"{_number(row.get('net_mean_bps'))} | "
            f"{_number(row.get('worst_bps'))} | "
            f"{_number(row.get('max_drawdown_bps'))} | "
            f"{_number(row.get('remove_top5_mean_bps'))} | "
            f"{_number(row.get('mae_p50_bps'))} | "
            f"{_number(row.get('mae_p90_bps'))} | "
            f"{_number(row.get('mae_p95_bps'))} | "
            f"{_number(row.get('mae_max_bps'))} |")
    lines.extend([
        '',
        '## Timing null (circular shifts within each year, same offset for all '
        '25 cells)',
        '',
        '| Statistic | Observed bps | Null mean | Null p95 | Null max | '
        'Exceedances | Draws | Seed | p-value |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    for row in result.null_rows:
        lines.append(
            f"| {row['statistic']} | {_number(row['observed_bps'])} | "
            f"{_number(row['null_mean_bps'])} | "
            f"{_number(row['null_p95_bps'])} | "
            f"{_number(row['null_max_bps'])} | {row['exceedances']} | "
            f"{row['draws']} | {row['seed']} | "
            f"{_number(row['p_value'], '.4g')} |")
    lines.extend([
        '',
        '## Per-year table (primary cell)',
        '',
        '| Dataset | Window | Scored | Funding known | Funding unknown | '
        'Gross mean bps | Net mean bps | Net median bps | Win rate | '
        'CI low bps | CI high bps | Net@11 bps | Net@20 bps |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    for row in result.per_year_rows:
        lines.append(
            f"| {row['dataset']} | {row['window']} | "
            f"{row['scored_trades']} | "
            f"{_csv_value(row.get('funding_known'))} | "
            f"{_csv_value(row.get('funding_unknown'))} | "
            f"{_number(row.get('gross_mean_bps'))} | "
            f"{_number(row.get('net_mean_bps'))} | "
            f"{_number(row.get('net_median_bps'))} | "
            f"{_number(row.get('win_rate'), '.4f')} | "
            f"{_number(row.get('net_ci_low_bps'))} | "
            f"{_number(row.get('net_ci_high_bps'))} | "
            f"{_number(row.get('net_11bps_mean_bps'))} | "
            f"{_number(row.get('net_20bps_mean_bps'))} |")
    lines.extend([
        '',
        '## Grid (25 cells per dataset, pooled across windows)',
        '',
        '| Dataset | Rule | Lookback | Horizon | Scored | Gross bps | '
        'Net before funding bps | Funding known | Funding unknown | '
        'Net mean bps | Net@11 bps | Net@20 bps |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    for row in result.grid_rows:
        lines.append(
            f"| {row['dataset']} | {row['rule']} | {row['lookback']} | "
            f"{row['horizon_minutes']} | {row['scored_trades']} | "
            f"{_number(row.get('gross_mean_bps'))} | "
            f"{_number(row.get('net_before_funding_bps'))} | "
            f"{_csv_value(row.get('funding_known'))} | "
            f"{_csv_value(row.get('funding_unknown'))} | "
            f"{_number(row.get('net_mean_bps'))} | "
            f"{_number(row.get('net_11bps_mean_bps'))} | "
            f"{_number(row.get('net_20bps_mean_bps'))} |")
    reconciliation = result.reconciliation
    lines.extend([
        '',
        '## Reconciliation and determinism',
        '',
        '- Reconciliation against plateau report: ' + (
            f"matched ({', '.join(reconciliation.get('checked', []))}; "
            f"pooled scored {reconciliation.get('pooled_scored')}, gross "
            f"{_number(reconciliation.get('pooled_gross_mean_bps'))} bps)."
            if reconciliation else 'not requested'),
        f"- Bootstrap: UTC active calendar-month blocks, "
        f"{config.bootstrap_draws} draws, seed {config.seed}; timing null "
        f"{config.timing_null_draws} draws, seed {config.seed + 1}.",
        f"- Costs reported: 11/13/20 bps (primary {COST_BPS:g} bps).",
        '- Artifacts are deterministic and published atomically: SUMMARY.md, '
        'gates.json, trades.csv, per_year.csv, grid.csv, stops.csv, null.csv.',
        '',
    ])
    return '\n'.join(lines)


def write_outputs(result: StudyResult, output: Path, *, safety_check) -> None:
    output = Path(output)
    if output.exists():
        raise ValueError(f'output must be a new directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.swing-robustness-', dir=output.parent) as temp:
        stage = Path(temp) / 'report'
        stage.mkdir()
        safety_check()
        _write_csv(stage / 'trades.csv', TRADES_FIELDS,
                   result.trades_rows, safety_check)
        _write_csv(stage / 'per_year.csv', PER_YEAR_FIELDS,
                   result.per_year_rows, safety_check)
        _write_csv(stage / 'grid.csv', GRID_FIELDS,
                   result.grid_rows, safety_check)
        _write_csv(stage / 'stops.csv', STOPS_FIELDS,
                   result.stops_rows, safety_check)
        _write_csv(stage / 'null.csv', NULL_FIELDS,
                   result.null_rows, safety_check)
        gates_payload = {
            'verdict': result.gates['verdict'],
            'gates': result.gates['gates'],
            'seen_primary': result.seen_primary,
            'spot_primary': result.spot_primary,
            'spot_secondary_strict': result.spot_secondary,
            'timing_null': result.timing,
            'reconciliation': result.reconciliation or {
                'matched': None, 'checked': []},
            'config': {
                'bootstrap_draws': result.config.bootstrap_draws,
                'timing_null_draws': result.config.timing_null_draws,
                'seed': result.config.seed,
                'cost_bps': result.config.cost_bps,
                'costs_reported': list(REPORT_COSTS),
                'stop_ks': list(STOP_KS),
            },
        }
        (stage / 'gates.json').write_text(
            json.dumps(_json_safe(gates_payload), indent=2, sort_keys=True,
                       allow_nan=False) + '\n',
            encoding='utf-8', newline='\n')
        (stage / 'SUMMARY.md').write_text(
            _summary(result), encoding='utf-8', newline='\n')
        safety_check()
        stage.rename(output)
