"""Deterministic reports published together from a sibling staging directory."""
from __future__ import annotations

import csv
from pathlib import Path
from tempfile import TemporaryDirectory

from .engine import Config, Result
from .liquidations import CONTEXT_FAMILY, CONTEXT_VARIANTS, PERCENTILES
from .volume_profile import FAMILY as VP_FAMILY, VP_VARIANTS
from .market_profile import (
    FAMILY as MP_FAMILY, MANAGEMENT_MODES, MP_BY_NAME, MP_FILTERS, MP_VARIANTS,
)
from .footprint import (
    FAMILY as FOOTPRINT_FAMILY, FP_BY_NAME, FP_FILTERS, FP_VARIANTS,
)


def _maker_on(config: Config) -> bool:
    return config.entry_model == 'maker'


def _summary(result: Result, config: Config, schema: str) -> str:
    rows = result.rows
    survivors = [row for row in rows if row['survivor']]
    maker = _maker_on(config)
    taker_side = (config.taker_side_bps if config.taker_side_bps is not None
                  else config.cost_bps / 2)
    cost_line = (f'- Cost: maker {config.maker_bps:g} bps per side, taker exit floor '
                 f'{taker_side:g} bps per side (taker round trip {config.cost_bps:g} bps); '
                 f'min_n={config.min_n}; BH q={config.bh_q:g}'
                 if maker else
                 f'- Cost: {config.cost_bps:g} bps round trip; min_n={config.min_n}; BH q={config.bh_q:g}')
    lines = [
        '# Setup Lab Summary', '',
        'Research only — not execution, approval or promotion evidence.', '',
        f'- Design: {config.design[0]}..{config.design[1]} inclusive UTC',
        f'- Holdout: {config.holdout[0]}..{config.holdout[1]} inclusive UTC',
        f'- Selected families: {", ".join(sorted(config.selected))}',
        f'- Family size (BH denominator): {len(rows)}', f'- Survivors: {len(survivors)}',
        cost_line,
        f'- Day-block bootstrap: resamples={config.resamples}; seed={config.seed}',
        f'- Funding schema: {schema}', '', '## Coverage and skipped inputs', '',
    ]
    for label, days in result.coverage.items():
        klines, oi, ratio, funding, extra = map(sum, zip(*days.values()))
        expected = len(days)
        n = sum(row[f'{label}_n'] for row in rows)
        ambiguous = sum(row[f'{label}_ambiguous'] for row in rows)
        lines.extend([
            f'### {label}', '',
            f'- klines: {klines}/{expected*1440} minutes ({extra} from extra directory)',
            f'- OI: {oi}/{expected*288} five-minute samples',
            f'- long/short ratio: {ratio}/{expected*288} five-minute samples',
            f'- funding: {funding}/{expected*3} scheduled settlements',
        ])
        if label in result.liquidation_gaps:
            gaps = result.liquidation_gaps[label]
            lines.append(f'- liquidation files: {expected-len(gaps)}/{expected} UTC days ({len(gaps)} missing)')
            if gaps:
                lines.append(f'- liquidation missing UTC days: {", ".join(map(str, gaps))}')
        if label in result.footprint_gaps:
            gaps = result.footprint_gaps[label]
            lines.append(f'- aggTrades footprint files: {expected-len(gaps)}/{expected} UTC days '
                         f'({len(gaps)} unavailable)')
            if gaps:
                lines.append('- aggTrades unavailable UTC days: ' +
                             ', '.join(f'{day} ({status})' for day, status in gaps))
        lines.extend([
            f'- Same-bar ambiguous: {ambiguous}/{n}' + (f' ({ambiguous/n:.2%})' if n else ' (no scored trades)'),
            '- Missing signal inputs (one count per unavailable family/variant opportunity):',
        ])
        lines.extend(f'  - {k}: {v}' for k,v in sorted(result.missing[label].items()))
        for field in ('entry_gap','path_gap','window_end','invalid_levels_or_atr','overlap'):
            lines.append(f'- Skipped {field}: {sum(row[f"{label}_skipped_{field}"] for row in rows)}')
        gaps = [(day, k,o,r,f) for day, (k,o,r,f,_) in days.items() if (k,o,r,f) != (1440,288,288,3)]
        if gaps:
            lines.extend(['', '| UTC day | Kline missing | OI missing | Ratio missing | Funding missing |',
                          '|---|---:|---:|---:|---:|'])
            lines.extend(f'| {day} | {1440-k} | {288-o} | {288-r} | {3-f} |' for day,k,o,r,f in gaps)
        lines.append('')
    fit = result.thresholds
    lines.extend(['## Frozen design thresholds', '', f'- Funding deciles: {fit.funding}',
                  f'- Ratio deciles by TF: {dict(sorted(fit.ratio.items()))}',
                  f'- OI quintiles by (TF, hours): {dict(sorted(fit.oi.items()))}',
                  f'- 1h OI change (mean, SD) by TF: {dict(sorted(fit.oi_z.items()))}', ''])
    if fit.mp is not None:
        lines.extend([f'- Market Profile realized-volatility percentile thresholds: '
                      f'low<={fit.mp.rv_low:.6g}, high>={fit.mp.rv_high:.6g}', ''])
    if fit.footprint is not None:
        fp_fit = fit.footprint
        tape = ', '.join(f'{tf}m={value:.12g}'
                         for tf, value in sorted(fp_fit.tps_p95.items()))
        lines.extend([
            f'- Footprint large-trade notional threshold (p99.9 design, log-bin upper edge): '
            f'{fp_fit.large_notional:.12g}',
            f'- Footprint tape trades/sec p95 by TF (design): {tape}',
            f'- Footprint realized-volatility percentile thresholds: '
            f'low<={fp_fit.rv_low:.6g}, high>={fp_fit.rv_high:.6g}', ''])
    if fit.l2_zone is not None:
        lines.extend([
            '- L2 zone trigger absorb volume quintile threshold (design, BTC per 60s): '
            f'{fit.l2_zone.absorb_volume:.12g}', ''])
    if fit.cascades:
        lines.extend(['Liquidation notional thresholds (USDT):', '',
                      '| Minutes | Force order side | Known design windows | '
                      + ' | '.join(tail for tail, _ in PERCENTILES) + ' |',
                      '|---:|---|---:|---:|---:|---:|'])
        for (tf, side), threshold in sorted(fit.cascades.items()):
            levels = ' | '.join(f'{v:.12g}' for v in threshold.levels)
            lines.append(f'| {tf} | {side} | {threshold.n} | {levels} |')
        lines.append('')
    if fit.context is not None:
        context = fit.context
        lines.extend(['Liquidation context raw notional p99 thresholds (USDT):', '',
                      '| Minutes | Force order side | Known design windows | Raw p99 |',
                      '|---:|---|---:|---:|',
                      *[f'| {tf} | {side} | {context.raw_p99[tf, side][0]} | '
                        f'{context.raw_p99[tf, side][1]:.12g} |'
                        for tf, side in sorted(context.raw_p99)], ''
                      ])
        lines.extend(['Liquidation context relative-intensity thresholds:', '',
                      '| Minutes | Force order side | Valid design windows | Ratio p95 | Ratio p99 |',
                      '|---:|---|---:|---:|---:|',
                      *[f'| {tf} | {side} | {n} | {p95:.12g} | {p99:.12g} |'
                        for (tf, side), (n, p95, p99) in sorted(context.ratio.items())], ''])
        lines.extend(['Liquidation notional per-minute medians (USDT):', '',
                      '| Force order side | Active design minutes | Median |',
                      '|---|---:|---:|',
                      *[f'| {side} | {n} | {median:.12g} |'
                        for side, (n, median) in sorted(context.median.items())], ''])
    if result.l2_zone is not None:
        lines.extend(_l2_zone_summary(result))
    lines.extend(['## Survivors', ''])
    if not survivors:
        lines.append('No survivors.')
    else:
        lines.extend(_table(sorted(survivors, key=lambda row: -row['holdout_mean_net_bps'])))
    lines.extend(['', '## Top 20 by holdout mean net bps (descriptive, not a selection gate)', ''])
    ranked = sorted((row for row in rows if row['holdout_n']), key=lambda row: -row['holdout_mean_net_bps'])
    lines.extend(_table(ranked[:20]) if ranked else ['No scored holdout trades.'])
    context_rows = [row for row in rows if row['family'] == CONTEXT_FAMILY]
    if context_rows:
        lines.extend(_context_dimension_summary(context_rows))
    vp_rows = [row for row in rows if row['family'] == VP_FAMILY]
    if vp_rows:
        lines.extend(_vp_dimension_summary(vp_rows))
    mp_rows = [row for row in rows if row['family'] == MP_FAMILY]
    if mp_rows:
        lines.extend(_mp_dimension_summary(mp_rows))
    fp_rows = [row for row in rows if row['family'] == FOOTPRINT_FAMILY]
    if fp_rows:
        lines.extend(_footprint_dimension_summary(fp_rows))
    if maker:
        lines.extend(_maker_summary(rows, config))
    return '\n'.join(lines) + '\n'


def _l2_zone_summary(result: Result) -> list[str]:
    info = result.l2_zone
    lines = ['## L2 zone trigger events', '',
             f'- Feature directory: {info["l2_zone_dir"]}',
             '- One-minute decision clock; decision cutoff T is the bar exclusive end; '
             'L2 features use the last whole-second sample at or before T - 1 s with '
             'its trailing 60 s; entry at the next 1m open.',
             '- Aggressive volume counts trades with timestamp in [T - 60 s, T) and is '
             'validated causally; an event whose slice reaches or follows the day\'s first '
             'invalid aggTrades row is excluded from all variants.',
             '- Absorb volume threshold is fitted on design admitted events and frozen.']
    for label in ('design', 'holdout'):
        stats = info[label]
        lines.append(
            f'- {label.capitalize()}: {stats.get("admitted", 0)} admitted events, '
            f'{stats.get("excluded", 0)} excluded (l2_rows='
            f'{stats.get("excluded_l2_rows", 0)}, agg_invalid='
            f'{stats.get("excluded_agg_invalid", 0)})')
    lines.extend([
        '',
        '### Event-level uplift (independent simulation, no overlap skipping)',
        '',
        'Every admitted event is simulated independently for each exit config. Means are '
        'gross bps over scored events; the difference is triggered mean minus all-admitted '
        'mean, with a deterministic day-block bootstrap 95% interval. The bootstrap '
        'interval is conditional on resampled draws containing a triggered event. The '
        '30-trade floor of the S6 verdict uses the de-overlapped holdout trade count, not '
        'the event-level table count.',
        '',
        '| Window | Zone | Side | Variant | Stop bps | Target bps | Timeout min | '
        'Triggered N | Triggered gross bps | Admitted N | Admitted gross bps | '
        'Difference bps | CI low bps | CI high bps |',
        '|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])

    def fmt(value) -> str:
        return '' if value is None else f'{value:.6f}'

    for label in ('design', 'holdout'):
        for row in info[label].get('event_rows', []):
            lines.append(
                f"| {row['window']} | {row['zone']} | {row['side']} | {row['variant']} | "
                f"{row['stop_bps']:g} | {row['target_bps']:g} | {row['timeout_minutes']} | "
                f"{row['triggered_n']} | {fmt(row['triggered_mean_gross_bps'])} | "
                f"{row['admitted_n']} | {fmt(row['admitted_mean_gross_bps'])} | "
                f"{fmt(row['difference_bps'])} | {fmt(row['ci_low_bps'])} | "
                f"{fmt(row['ci_high_bps'])} |")
    lines.append('')
    return lines


def _maker_summary(rows: list[dict], config: Config) -> list[str]:
    taker_side = (config.taker_side_bps if config.taker_side_bps is not None
                  else config.cost_bps / 2)
    lines = [
        '', '## Maker entry model', '',
        '- Entry model: maker',
        f'- maker_offset_bps: {config.maker_offset_bps:g}',
        f'- maker_timeout_minutes: {config.maker_timeout_minutes}',
        f'- maker_fill_rule: {config.maker_fill_rule}',
        f'- maker_bps: {config.maker_bps:g} (per side)',
        f'- tp_maker: {config.tp_maker}',
        f'- Taker exit cost: {config.cost_bps:g} bps round trip ({taker_side:g} bps per side)',
        '- Costs: maker entry and (when tp_maker is True) take-profit legs use maker_bps per side; '
        'stops, breakeven and timeout exits use taker cost.',
        '- Fill rate = filled / (filled + missed) summed across selected grid rows. Entry improvement '
        'is the signed bps difference between the fill price and the next 1m open reference.',
        '',
    ]

    def stats(selected: list[dict]):
        result = {}
        for label in ('design', 'holdout'):
            filled = sum(int(row[f'{label}_filled_entries']) for row in selected)
            missed = sum(int(row[f'{label}_missed_entries']) for row in selected)
            attempts = filled + missed
            improvement_sum = sum(
                (row[f'{label}_mean_entry_improvement_bps'] or 0.) *
                int(row[f'{label}_filled_entries']) for row in selected)
            result[label] = (filled, missed,
                             filled / attempts if attempts else None,
                             improvement_sum / filled if filled else None)
        return result

    def cell_block(values):
        filled, missed, rate, improvement = values
        rate_text = f'{rate:.2%}' if rate is not None else ''
        improvement_text = f'{improvement:.4f}' if improvement is not None else ''
        return f'{filled} | {missed} | {rate_text} | {improvement_text}'

    groups = sorted({(row['family'], row['setup'], row['tf_minutes'], row['side']) for row in rows})
    lines.extend([
        '| Hypothesis | Side | TF | Design filled entries | Design missed entries | Design fill rate | '
        'Design entry improvement bps | Holdout filled entries | Holdout missed entries | '
        'Holdout fill rate | Holdout entry improvement bps |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    overall = stats(rows)
    lines.append('| OVERALL | ALL | ALL | ' +
                 ' | '.join(cell_block(overall[label]) for label in ('design', 'holdout')) + ' |')
    for family, setup, tf, side in groups:
        selected = [row for row in rows
                    if (row['family'], row['setup'], row['tf_minutes'], row['side']) ==
                    (family, setup, tf, side)]
        values = stats(selected)
        lines.append(f'| {family} / {setup} | {side} | {tf} | ' +
                     ' | '.join(cell_block(values[label]) for label in ('design', 'holdout')) + ' |')
    rate = {label: (f'{overall[label][2]:.2%}' if overall[label][2] is not None else '')
            for label in ('design', 'holdout')}
    improvement = {label: (f'{overall[label][3]:.4f}' if overall[label][3] is not None else '')
                   for label in ('design', 'holdout')}
    lines.extend([
        '',
        f'- Overall missed entries: design={overall["design"][1]}, holdout={overall["holdout"][1]}',
        f'- Overall fill rate: design={rate["design"]}, holdout={rate["holdout"]}',
        f'- Overall mean entry improvement bps: design={improvement["design"]}, '
        f'holdout={improvement["holdout"]}',
    ])
    return lines


def _context_dimension_summary(rows: list[dict]) -> list[str]:
    specs = {variant.name: variant for variant in CONTEXT_VARIANTS}
    dimensions = (
        ('mode', ('fade', 'continuation'), lambda row: specs[row['setup']].mode),
        ('entry', ('next', 'exh1', 'exh3'), lambda row: specs[row['setup']].entry),
        ('trigger', ('ratio99', 'ratio95', 'raw99'), lambda row: specs[row['setup']].trigger),
        ('displacement', ('d1', 'd2'), lambda row: f'd{specs[row["setup"]].displacement:g}'),
        ('filter', ('none', 'trend', 'vwap', 'vwapdist', 'oi'), lambda row: specs[row['setup']].context),
        ('tf_minutes', ('5', '15', '60'), lambda row: str(row['tf_minutes'])),
        ('side', ('LONG', 'SHORT'), lambda row: row['side']),
    )
    lines = ['', '## Liquidation context dimension summaries', '',
             'Trade-count weighted across the family exit grid; descriptive only.', '',
             '| Dimension | Value | Design rows | Design N | Design gross bps | Design net bps | ' +
             'Holdout N | Holdout gross bps | Holdout net bps |',
             '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for name, values, extract in dimensions:
        for value in values:
            selected = [row for row in rows if extract(row) == value]
            if not selected:
                continue
            cells = []
            for label in ('design', 'holdout'):
                n = sum(int(row[f'{label}_n']) for row in selected)
                gross = sum((row[f'{label}_mean_gross_bps'] or 0.) * int(row[f'{label}_n'])
                            for row in selected)
                net = sum((row[f'{label}_mean_net_bps'] or 0.) * int(row[f'{label}_n'])
                          for row in selected)
                cells.append((n, gross/n if n else None, net/n if n else None))
            dn, dg, dnet = cells[0]
            hn, hg, hnet = cells[1]
            fmt = lambda v: f'{v:.4f}' if v is not None else ''
            lines.append(f'| {name} | {value} | {len(selected)} | {dn} | {fmt(dg)} | {fmt(dnet)} | '
                         f'{hn} | {fmt(hg)} | {fmt(hnet)} |')
    return lines


def _vp_dimension_summary(rows: list[dict]) -> list[str]:
    specs = {variant.name: variant for variant in VP_VARIANTS}
    dimensions = (
        ('level', tuple(dict.fromkeys(v.level for v in VP_VARIANTS)),
         lambda row: specs[row['setup']].level),
        ('event', tuple(dict.fromkeys(v.event for v in VP_VARIANTS)),
         lambda row: specs[row['setup']].event),
        ('tf_minutes', ('5', '15', '60'), lambda row: str(row['tf_minutes'])),
        ('confirmation', tuple(dict.fromkeys(v.confirm for v in VP_VARIANTS)),
         lambda row: specs[row['setup']].confirm),
        ('side', ('LONG', 'SHORT'), lambda row: row['side']),
    )
    lines = ['', '## Volume profile dimension summaries', '',
             'Trade-count weighted across the predeclared family exit grid; descriptive only.', '',
             '| Dimension | Value | Design rows | Design N | Design gross bps | Design net bps | ' +
             'Holdout N | Holdout gross bps | Holdout net bps |',
             '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for name, values, extract in dimensions:
        for value in values:
            selected = [row for row in rows if extract(row) == value]
            if not selected:
                continue
            cells = []
            for label in ('design', 'holdout'):
                n = sum(int(row[f'{label}_n']) for row in selected)
                gross = sum((row[f'{label}_mean_gross_bps'] or 0.) * int(row[f'{label}_n'])
                            for row in selected)
                net = sum((row[f'{label}_mean_net_bps'] or 0.) * int(row[f'{label}_n'])
                          for row in selected)
                cells.append((n, gross/n if n else None, net/n if n else None))
            dn, dg, dnet = cells[0]
            hn, hg, hnet = cells[1]
            fmt = lambda value: f'{value:.4f}' if value is not None else ''
            lines.append(f'| {name} | {value} | {len(selected)} | {dn} | {fmt(dg)} | {fmt(dnet)} | '
                         f'{hn} | {fmt(hg)} | {fmt(hnet)} |')
    return lines


def _mp_dimension_summary(rows: list[dict]) -> list[str]:
    dimensions = (
        ('event', tuple(dict.fromkeys(v.event for v in MP_VARIANTS)),
         lambda row: MP_BY_NAME[row['setup']].event),
        ('level', tuple(dict.fromkeys(v.level for v in MP_VARIANTS)),
         lambda row: MP_BY_NAME[row['setup']].level),
        ('tf_minutes', ('5', '15', '60'), lambda row: str(row['tf_minutes'])),
        ('regime_filter', MP_FILTERS,
         lambda row: MP_BY_NAME[row['setup']].filter),
        ('management', MANAGEMENT_MODES, lambda row: row['management']),
        ('side', ('LONG', 'SHORT'), lambda row: row['side']),
    )
    lines = ['', '## Market Profile dimension summaries', '',
             'Trade-count weighted across the predeclared family exit grid; descriptive only.', '',
             '| Dimension | Value | Design rows | Design N | Design gross bps | Design net bps | ' +
             'Holdout N | Holdout gross bps | Holdout net bps |',
             '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for name, values, extract in dimensions:
        for value in values:
            selected = [row for row in rows if extract(row) == value]
            if not selected:
                continue
            cells = []
            for label in ('design', 'holdout'):
                n = sum(int(row[f'{label}_n']) for row in selected)
                gross = sum((row[f'{label}_mean_gross_bps'] or 0.) * int(row[f'{label}_n'])
                            for row in selected)
                net = sum((row[f'{label}_mean_net_bps'] or 0.) * int(row[f'{label}_n'])
                          for row in selected)
                cells.append((n, gross/n if n else None, net/n if n else None))
            dn, dg, dnet = cells[0]
            hn, hg, hnet = cells[1]
            fmt = lambda value: f'{value:.4f}' if value is not None else ''
            lines.append(f'| {name} | {value} | {len(selected)} | {dn} | {fmt(dg)} | {fmt(dnet)} | '
                         f'{hn} | {fmt(hg)} | {fmt(hnet)} |')
    return lines


def _footprint_dimension_summary(rows: list[dict]) -> list[str]:
    dimensions = (
        ('event', tuple(dict.fromkeys(v.base for v in FP_VARIANTS)),
         lambda row: FP_BY_NAME[row['setup']].base),
        ('tf_minutes', ('5', '15', '60'), lambda row: str(row['tf_minutes'])),
        ('filter', FP_FILTERS, lambda row: FP_BY_NAME[row['setup']].filter),
        ('side', ('LONG', 'SHORT'), lambda row: row['side']),
    )
    lines = ['', '## Footprint dimension summaries', '',
             'Trade-count weighted across the predeclared family exit grid; descriptive only.', '',
             '| Dimension | Value | Design rows | Design N | Design gross bps | Design net bps | ' +
             'Holdout N | Holdout gross bps | Holdout net bps |',
             '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for name, values, extract in dimensions:
        for value in values:
            selected = [row for row in rows if extract(row) == value]
            if not selected:
                continue
            cells = []
            for label in ('design', 'holdout'):
                n = sum(int(row[f'{label}_n']) for row in selected)
                gross = sum((row[f'{label}_mean_gross_bps'] or 0.) * int(row[f'{label}_n'])
                            for row in selected)
                net = sum((row[f'{label}_mean_net_bps'] or 0.) * int(row[f'{label}_n'])
                          for row in selected)
                cells.append((n, gross/n if n else None, net/n if n else None))
            dn, dg, dnet = cells[0]
            hn, hg, hnet = cells[1]
            fmt = lambda value: f'{value:.4f}' if value is not None else ''
            lines.append(f'| {name} | {value} | {len(selected)} | {dn} | {fmt(dg)} | {fmt(dnet)} | '
                         f'{hn} | {fmt(hg)} | {fmt(hnet)} |')
    return lines


def _table(rows):
    yield '| Family / setup | Side | TF | Stop ATR | Target R | Timeout min | Partial | Holdout N | Net bps | Robustness | Survivor |'
    yield '|---|---|---:|---:|---:|---:|---|---:|---:|---:|---|'
    for r in rows:
        yield ('| {family} / {setup} | {side} | {tf_minutes} | {stop_atr:g} | {target_r:g} | '
               '{timeout_minutes} | {partial} | {holdout_n} | {holdout_mean_net_bps:.4f} | '
               '{robustness:.1%} | {survivor} |').format(**r)


def write_outputs(result: Result, config: Config, schema: str, output: Path, *, safety_check) -> None:
    if output.exists():
        raise ValueError(f'output must be a new directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.setup-lab-', dir=output.parent) as temp:
        stage = Path(temp) / 'report'
        stage.mkdir()
        with (stage/'trades_summary.csv').open('w', encoding='utf-8', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=list(result.rows[0]), lineterminator='\n')
            writer.writeheader()
            for i, row in enumerate(result.rows):
                if i % 256 == 0:
                    safety_check()
                writer.writerow(row)
        (stage/'SUMMARY.md').write_text(_summary(result, config, schema), encoding='utf-8', newline='\n')
        safety_check()
        stage.rename(output)