"""Deterministic reports published together from a sibling staging directory."""
from __future__ import annotations

import csv
from pathlib import Path
from tempfile import TemporaryDirectory

from .engine import Config, Result
from .liquidations import CONTEXT_FAMILY, CONTEXT_VARIANTS, PERCENTILES


def _summary(result: Result, config: Config, schema: str) -> str:
    rows = result.rows
    survivors = [row for row in rows if row['survivor']]
    lines = [
        '# Setup Lab Summary', '',
        'Research only — not execution, approval or promotion evidence.', '',
        f'- Design: {config.design[0]}..{config.design[1]} inclusive UTC',
        f'- Holdout: {config.holdout[0]}..{config.holdout[1]} inclusive UTC',
        f'- Selected families: {", ".join(sorted(config.selected))}',
        f'- Family size (BH denominator): {len(rows)}', f'- Survivors: {len(survivors)}',
        f'- Cost: {config.cost_bps:g} bps round trip; min_n={config.min_n}; BH q={config.bh_q:g}',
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
    return '\n'.join(lines) + '\n'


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