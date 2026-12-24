"""Deterministic atomic reports for the zone + order-flow study."""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from .models import Config, StudyResult

TRADES_FIELDS = (
    'stage', 'trigger', 'name', 'side', 'direction', 'decision_date',
    'decision_time', 'decision_abs', 'entry_time', 'entry_abs', 'exit_time',
    'exit_abs', 'entry_price', 'exit_price', 'stop_price',
    'stop_distance_atr', 'stop_distance_bps', 'atr', 'zone_type',
    'zone_price', 'touch_time', 'touch_abs', 'trigger_bar_abs', 'bar_close',
    'prev_5m_close', 'delta_ratio_15m', 'p10_15m', 'p90_15m',
    'prior_delta_2h', 'large_ratio_60m', 'small_ratio_60m', 'p20_60m',
    'p80_60m', 'low_15m', 'high_15m', 'gross_bps', 'funding_known',
    'funding_bps', 'net_bps', 'net_8bps', 'net_20bps', 'avg_r',
    'exit_reason', 'hours_held', 'mfe_atr', 'mae_atr',
)
PER_YEAR_FIELDS = (
    'stage', 'trigger', 'name', 'year', 'scored_trades', 'long_trades',
    'short_trades', 'win_rate', 'avg_win_bps', 'avg_loss_bps', 'payoff',
    'profit_factor', 'gross_mean_bps', 'net_mean_bps', 'net_median_bps',
    'net_8bps_mean_bps', 'net_20bps_mean_bps', 'avg_r', 'stop_rate',
    'median_hours_held', 'mfe_atr_mean', 'mae_atr_mean', 'worst_bps',
    'max_drawdown_bps', 'annualized_return', 'funding_known',
    'funding_unknown',
)
NEIGHBOURS_FIELDS = (
    'stage', 'trigger', 'name', 'variant', 'description', 'scored_trades',
    'net_mean_bps', 'win_rate', 'positive',
)
NULL_FIELDS = (
    'stage', 'trigger', 'name', 'statistic', 'observed', 'null_mean',
    'null_sd', 'null_p05', 'null_p95', 'null_max', 'exceedances',
    'valid_draws', 'draws', 'seed', 'p_value', 'mde_bps',
    'mde_bps_1_25pct', 'bootstrap_ci_low', 'bootstrap_ci_high',
)
COVERAGE_FIELDS = (
    'stage', 'month', 'trigger', 'days_total', 'days_klines_complete',
    'days_footprint_present', 'days_footprint_missing', 'days_trend_up',
    'days_trend_down', 'days_atr_ready', 'days_day_zones_ready',
    'days_week_zones_ready', 'zones_touched', 'setups', 'signals',
    'trades_admitted', 'trades_scored', 'skipped_stop_distance',
    'skipped_entry_unavailable', 'path_unavailable',
)


def _csv_value(value) -> str:
    if value is None:
        return ''
    if hasattr(value, 'item') and not isinstance(value, (str, bytes)):
        try:
            value = value.item()
        except (TypeError, ValueError):
            pass
    if isinstance(value, bool):
        return 'True' if value else 'False'
    if isinstance(value, float):
        if not math.isfinite(value):
            return ''
        return format(value, '.10g')
    return str(value)


def _json_safe(value):
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if hasattr(value, 'item') and not isinstance(value, (str, bytes)):
        try:
            value = value.item()
        except (TypeError, ValueError):
            pass
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return value


def _number(value, spec: str = '.4f') -> str:
    if value is None:
        return 'n/a'
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return 'n/a'
    return format(number, spec)


def _gate_cell(gate: dict | None) -> str:
    if not isinstance(gate, dict):
        return 'n/a'
    status = gate.get('status', 'FAIL')
    obs = gate.get('observed')
    detail = ''
    if isinstance(obs, dict):
        if 'scored_trades' in obs:
            detail = f" ({obs['scored_trades']})"
        elif 'net_mean_bps' in obs:
            detail = f" ({_number(obs['net_mean_bps'], '.2f')} bps)"
        elif 'matched_null_p' in obs:
            detail = f" (p={_number(obs['matched_null_p'], '.4g')})"
        elif 'positive_neighbours' in obs:
            detail = f" ({obs['positive_neighbours']}/5)"
        elif 'min_quarter_removal_mean_bps' in obs:
            detail = f" ({_number(obs['min_quarter_removal_mean_bps'], '.2f')} bps)"
        elif 'null_p' in obs:
            detail = (f" (null={_number(obs['null_p'], '.4g')}, "
                      f"uplift={_number(obs.get('uplift_p'), '.4g')})")
        elif 'positive_years' in obs:
            detail = f" ({obs['positive_years']})"
    return f'{status}{detail}'


def build_summary(result: StudyResult) -> str:
    payload = result.gates_payload
    stage = result.stage
    config = payload.get('config', {})
    triggers = payload.get('triggers', {})
    lines = [
        f'# BTC Zone + Order-Flow Study Summary — {stage}',
        '',
        '## Gate table',
        '',
    ]
    if stage == 'discovery':
        lines.extend([
            '| Trigger | Name | a scored >=80 | b net mean >0 | '
            'c matched-null p | d >=4/5 neighbours | '
            'e quarter-removed mean >0 | f >=3/4 years | Label | Survivor |',
            '|---|---|---|---|---|---|---|---|---|---|',
        ])
        for trigger, item in triggers.items():
            gates = item.get('gates') or {}
            lines.append(
                f"| {trigger} | {item.get('name')} | "
                f"{_gate_cell(gates.get('a'))} | {_gate_cell(gates.get('b'))} | "
                f"{_gate_cell(gates.get('c'))} | {_gate_cell(gates.get('d'))} | "
                f"{_gate_cell(gates.get('e'))} | {_gate_cell(gates.get('f'))} | "
                f"{item.get('label')} | "
                f"{'YES' if item.get('survivor') and trigger != 'G0' else 'NO'} |")
        survivors = payload.get('survivors', [])
        lines.extend([
            '',
            f"**Discovery survivors: {', '.join(survivors) if survivors else 'none'}**",
            '',
        ])
    else:
        lines.extend([
            '| Trigger | Name | a scored >=50 | b net mean >0 | '
            'c Holm null+uplift <=0.05 | d >=4/5 neighbours | '
            'e quarter-removed mean >0 | f >=2/3 years | Verdict |',
            '|---|---|---|---|---|---|---|---|---|',
        ])
        for trigger, item in triggers.items():
            gates = item.get('gates') or {}
            lines.append(
                f"| {trigger} | {item.get('name')} | "
                f"{_gate_cell(gates.get('a'))} | {_gate_cell(gates.get('b'))} | "
                f"{_gate_cell(gates.get('c'))} | {_gate_cell(gates.get('d'))} | "
                f"{_gate_cell(gates.get('e'))} | {_gate_cell(gates.get('f'))} | "
                f"{item.get('verdict')} |")
        confirmed = payload.get('confirmed', [])
        lines.extend([
            '',
            f"**Confirmed: {', '.join(confirmed) if confirmed else 'none'}**",
            '',
        ])
    lines.extend([
        'Plain wording: PASS means the preregistered gate passed. '
        'Discovery survivor requires all six gates (a-f); confirmation '
        'CONFIRMED requires all six gates (a-f). G0 is the zone-and-trend-only '
        'control, judged with the same discovery gates (p<=0.05) and reported '
        'apart, never a discovery survivor. Even CONFIRMED is research-only, '
        'not execution evidence, strategy approval or promotion evidence, '
        'and the trading engine does not implement this study.',
        '',
        '## Disclosure and clock boundaries',
        '',
        f"- {payload.get('disclosure', '')}",
        f"- Stage decisions: {config.get('stage_first')}..{config.get('stage_last')} "
        'inclusive UTC; no position crosses the stage boundary (closed at the '
        'last minute of the stage).',
        '- Discovery reads no kline or footprint file after the discovery '
        'cutoff 2023-12-31. An existing fp+sz day file pair is a present day; '
        'absent minute rows inside it are zero flow (not missing data). A '
        'missing/invalid day file pair leaves its day/week zones and '
        'order-flow statistics missing (no silent fill).',
        '- Trend uses completed days D-25..D-1 (SMA20(D-1) vs SMA20(D-6), '
        'strict); ATR14 uses D-15..D-1; value-area expansion ties include both '
        'sides. Trailing percentiles use 30 completed UTC days before the '
        'decision day (288 five-minute values/day, >=80% required) and exclude '
        'the current day/value.',
        '- Costs: 13 bps round trip primary plus funding over entry < ts <= '
        'exit (long pays positive rate); 8 bps (maker entry, taker exit; '
        'labelled optimistic) and 20 bps also reported. Stop fills carry the '
        'preregistered 5 bps adverse slip.',
        f"- Draws: matched null {config.get('null_draws')} fixed-seed draws; "
        f"uplift month-block bootstrap {config.get('bootstrap_draws')} draws; "
        f"seed {config.get('seed')}.",
        '',
        '## Statistics per trigger',
        '',
        '| Trigger | Scored | Long | Short | Win rate | Avg win bps | '
        'Avg loss bps | Payoff | Profit factor | Net mean bps | '
        'Net median bps | Avg R | Stop rate | Median hours | MFE ATR | '
        'MAE ATR | Worst bps | Max DD bps | Annualized 1x | MDE bps | '
        'MDE bps (1.25%) |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|'
        '---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    matched_by_trigger = {row['trigger']: row for row in result.null_rows
                          if row['statistic'] == 'matched_null_mean_net_bps'}
    for trigger, item in triggers.items():
        stats = item.get('stats', {})
        nrow = matched_by_trigger.get(trigger, {})
        lines.append(
            f"| {trigger} | {_csv_value(stats.get('scored_trades'))} | "
            f"{_csv_value(stats.get('long_trades'))} | "
            f"{_csv_value(stats.get('short_trades'))} | "
            f"{_number(stats.get('win_rate'), '.4f')} | "
            f"{_number(stats.get('avg_win_bps'), '.2f')} | "
            f"{_number(stats.get('avg_loss_bps'), '.2f')} | "
            f"{_number(stats.get('payoff'), '.4f')} | "
            f"{_number(stats.get('profit_factor'), '.4f')} | "
            f"{_number(stats.get('net_mean_bps'), '.2f')} | "
            f"{_number(stats.get('net_median_bps'), '.2f')} | "
            f"{_number(stats.get('avg_r'), '.4f')} | "
            f"{_number(stats.get('stop_rate'), '.4f')} | "
            f"{_number(stats.get('median_hours_held'), '.2f')} | "
            f"{_number(stats.get('mfe_atr_mean'), '.3f')} | "
            f"{_number(stats.get('mae_atr_mean'), '.3f')} | "
            f"{_number(stats.get('worst_bps'), '.2f')} | "
            f"{_number(stats.get('max_drawdown_bps'), '.2f')} | "
            f"{_number(stats.get('annualized_return'), '.4f')} | "
            f"{_number(nrow.get('mde_bps'), '.2f')} | "
            f"{_number(nrow.get('mde_bps_1_25pct'), '.2f')} |")
    lines.extend([
        '',
        'Annualized 1x compounds the scored net trade returns sequentially '
        'over the stage calendar days; median hours held and MFE/MAE are in '
        'ATR units. MDE bps is the 5% one-sided minimum detectable effect; '
        'MDE bps (1.25%) is the same null spread at the 1.25% one-sided '
        'level used by the G1-G4 discovery gate. Costs 8/20 bps means are in '
        'per_year.csv and trades.csv.',
        '',
        '## Trades per year',
        '',
        '| Trigger | Year | Scored | Long | Short | Net mean bps | Win rate | '
        'Profit factor | Avg R | Stop rate | Annualized 1x |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    for row in result.per_year_rows:
        lines.append(
            f"| {row['trigger']} | {row['year']} | {row['scored_trades']} | "
            f"{_csv_value(row.get('long_trades'))} | "
            f"{_csv_value(row.get('short_trades'))} | "
            f"{_number(row.get('net_mean_bps'), '.2f')} | "
            f"{_number(row.get('win_rate'), '.4f')} | "
            f"{_number(row.get('profit_factor'), '.4f')} | "
            f"{_number(row.get('avg_r'), '.4f')} | "
            f"{_number(row.get('stop_rate'), '.4f')} | "
            f"{_number(row.get('annualized_return'), '.4f')} |")
    lines.extend([
        '',
        '## Per direction (descriptive only)',
        '',
        '| Trigger | Direction | Scored | Net mean bps | Win rate |',
        '|---|---|---:|---:|---:|',
    ])
    for trigger, item in triggers.items():
        for label, sub in (item.get('breakdowns') or {}).get(
                'by_direction', {}).items():
            lines.append(
                f"| {trigger} | {label} | {sub.get('scored_trades')} | "
                f"{_number(sub.get('net_mean_bps'), '.2f')} | "
                f"{_number(sub.get('win_rate'), '.4f')} |")
    lines.extend([
        '',
        '## Per zone type (descriptive only)',
        '',
        '| Trigger | Zone type | Scored | Net mean bps | Win rate |',
        '|---|---|---:|---:|---:|',
    ])
    for trigger, item in triggers.items():
        for zone, sub in (item.get('breakdowns') or {}).get(
                'by_zone', {}).items():
            lines.append(
                f"| {trigger} | {zone} | {sub.get('scored_trades')} | "
                f"{_number(sub.get('net_mean_bps'), '.2f')} | "
                f"{_number(sub.get('win_rate'), '.4f')} |")
    lines.extend([
        '',
        '## Neighbours (stability only, never selectable)',
        '',
        '| Trigger | Variant | Description | Scored | Net mean bps | '
        'Positive |',
        '|---|---|---|---:|---:|---|',
    ])
    for row in result.neighbours_rows:
        lines.append(
            f"| {row['trigger']} | {row['variant']} | {row['description']} | "
            f"{row['scored_trades']} | "
            f"{_number(row.get('net_mean_bps'), '.2f')} | "
            f"{'YES' if row.get('positive') else 'NO'} |")
    lines.extend([
        '',
        '## Matched null and uplift over G0',
        '',
        '| Trigger | Statistic | Observed bps | Null mean bps | Null sd | '
        'Draws | p-value | CI low | CI high |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|',
    ])
    for row in result.null_rows:
        lines.append(
            f"| {row['trigger']} | {row['statistic']} | "
            f"{_number(row.get('observed'), '.2f')} | "
            f"{_number(row.get('null_mean'), '.2f')} | "
            f"{_number(row.get('null_sd'), '.2f')} | "
            f"{_csv_value(row.get('valid_draws'))}/{_csv_value(row.get('draws'))} | "
            f"{_number(row.get('p_value'), '.4g')} | "
            f"{_number(row.get('bootstrap_ci_low'), '.2f')} | "
            f"{_number(row.get('bootstrap_ci_high'), '.2f')} |")
    # Explicit order-flow-over-zone-and-trend statement.
    evidence = []
    for trigger in ('G1', 'G2', 'G3', 'G4'):
        item = triggers.get(trigger)
        if not item:
            continue
        uplift = item.get('uplift') or {}
        p_uplift = uplift.get('p_value')
        diff = uplift.get('observed_diff_bps')
        if (p_uplift is not None and diff is not None
                and float(diff) > 0.0 and float(p_uplift) <= 0.05):
            evidence.append(f'{trigger} (uplift {float(diff):.2f} bps, '
                            f'p={float(p_uplift):.4g})')
    if evidence:
        flow_sentence = (
            'Order flow adds evidence over zone and trend for '
            + ', '.join(evidence)
            + ' (descriptive uplift; final judgement uses the preregistered gates).')
    else:
        flow_sentence = (
            'Order flow adds nothing demonstrable over zone and trend in this '
            'run: no trigger reached a positive uplift bootstrap p <= 0.05 '
            'over G0, and the gate table above decides survivors.')
    lines.extend([
        '',
        '## Does order flow add over zone and trend?',
        '',
        flow_sentence,
        '',
        '## Coverage and resource notes',
        '',
        '- Per-month data and trigger coverage is in coverage.csv '
        '(missing footprint day files are reported, never filled; absent '
        'minute rows in an existing day are zero flow).',
        '- Reused read-only helpers: CompressionMarketSource (1m klines), '
        'positioning funding loader/Holm, external-study min_quarter_removal, '
        'safe deterministic atomic report pattern. No Cribado cache surface '
        'was touched.',
        '- Artifacts are deterministic (no timestamps or paths) and published '
        'atomically: SUMMARY.md, gates.json, trades.csv, per_year.csv, '
        'neighbours.csv, null.csv, coverage.csv.',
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


def write_outputs(result: StudyResult, config: Config, output: Path, *,
                  safety_check=lambda: None) -> None:
    output = Path(output)
    if output.exists():
        raise ValueError(f'output must be a new directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.zone-flow-', dir=output.parent) as temp:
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
        (stage / 'SUMMARY.md').write_text(result.summary, encoding='utf-8',
                                          newline='\n')
        safety_check()
        stage.rename(output)
