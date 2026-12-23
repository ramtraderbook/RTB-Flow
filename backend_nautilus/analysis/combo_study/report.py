"""Deterministic atomic reports for the read-only BTC combo study."""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from backend_nautilus.analysis.positioning_study.report import (
    _csv_value, _json_safe, _number,
)

from .models import StudyResult, StudyPaths

DAILY_FIELDS = (
    'date', 'gross_bps', 'funding_bps', 'cost_bps', 'net_bps', 'turnover',
    'exposure', 'abs_exposure', 'minutes_exposed', 'netting_saved_bps',
    'net_5_5bps', 'net_10bps', 'net_2bps', 'raw_cost_bps',
    'standalone_cost_bps', 'net_no_netting_bps', 'rollover_saved_bps',
)
EXPOSURE_CHANGES_FIELDS = (
    'time', 'timestamp_abs', 'day', 'delta', 'exposure_before',
    'exposure_after', 'raw_abs_delta', 'cost_bps', 'standalone_cost_bps',
    'raw_cost_bps', 'netting_saved_bps', 'rollover_saved_bps', 'components',
)
COMPONENTS_FIELDS = (
    'component', 'name', 'side', 'status', 'decision_time', 'entry_time',
    'exit_time', 'decision_abs', 'entry_abs', 'exit_abs', 'entry_price',
    'exit_price', 'gross_bps', 'funding_known', 'funding_bps',
    'standalone_net_bps_quarter',
)
PER_YEAR_FIELDS = (
    'year', 'days', 'gross_total_bps', 'funding_total_bps',
    'cost_total_bps', 'net_total_bps', 'net_mean_bps',
    'annualized_return_bps', 'volatility_bps', 'sharpe',
    'max_drawdown_bps', 'turnover', 'turnover_per_year',
    'time_with_exposure', 'average_abs_exposure', 'netting_saved_bps',
    'rollover_saved_bps', 'net_no_netting_bps',
    'net_5_5bps_total', 'net_10bps_total', 'net_2bps_total',
)
NULL_FIELDS = (
    'method', 'statistic', 'observed', 'observed_unit', 'ci_low', 'ci_high',
    'p_value', 'draw_mean', 'draw_sd', 'null_mean', 'null_sd', 'null_p05',
    'null_p95', 'null_max', 'exceedances', 'valid_draws', 'draws', 'seed',
)


def _p_text(p, draws) -> str:
    if p is None or isinstance(p, bool):
        return 'None'
    try:
        number = float(p)
    except (TypeError, ValueError):
        return 'None'
    if not math.isfinite(number):
        return 'None'
    try:
        denominator = int(draws) if draws is not None else 0
    except (TypeError, ValueError):
        denominator = 0
    if denominator > 0 and (number <= 0.0
                            or number < 1.0 / float(denominator)):
        return f'< 1/{denominator}'
    return _number(number, '.4g')


def _gate_detail(gate: dict, p_draws=None) -> str:
    obs = gate.get('observed')
    detail = ''
    if isinstance(obs, dict):
        if 'annualized_return_bps' in obs and not isinstance(
                obs['annualized_return_bps'], dict):
            detail = f"{_number(obs['annualized_return_bps'])} bps"
        elif 'bootstrap_p' in obs:
            detail = (f"p={_p_text(obs['bootstrap_p'], p_draws)} "
                      f"(does not account for selection)")
        elif 'portfolio_sharpe' in obs:
            detail = (f"Sharpe {_number(obs['portfolio_sharpe'], '.3f')} vs "
                      f"{_number(obs.get('best_component_sharpe'), '.3f')}")
        elif 'annualized_return_bps' in obs and isinstance(
                obs['annualized_return_bps'], dict):
            vals = ', '.join(f'{k}={_number(v)}' for k, v in
                             sorted(obs['annualized_return_bps'].items()))
            detail = vals
        elif 'quarter' in obs:
            detail = (f"{obs.get('quarter')}: "
                      f"{_number(obs.get('annualized_bps'))} bps")
    return detail


def build_summary(result: StudyResult) -> str:
    p = result.gates_payload
    stats = p.get('stats', {})
    sub = p.get('subperiod_stats', {})
    sim = p.get('cost_sensitivity', {})
    dec = p.get('decomposition', {})
    boot = p.get('bootstrap', {})
    tn = p.get('timing_null', {})
    lines = [
        '# BTC Combo Study Summary',
        '',
        '## Disclosure (S4) — first',
        '',
        '**NOTHING here is out of sample: every component was examined before '
        'on this window, and all four components were kept because they looked '
        'positive on this window: C1 was picked from 162 rule rows, and C2, C3 '
        'and C4 each failed their own confirmation. The p-values below do not '
        'account for selection. This study can only discard the combination, '
        'never confirm it.** It is research-only: it never feeds the Signal '
        'Engine or bots, never touches the Cribado cache or its hashed '
        'surface, and is not paper/real evidence.',
        '',
        '## Gate table',
        '',
        f"**Label: {p.get('label')}** "
        f"(discarded={str(bool(p.get('discarded'))).lower()})",
        '',
        '| Gate | Requirement | Status | Observed |',
        '|---|---|---|---|',
    ]
    for key in ('a', 'b', 'c', 'd', 'e', 'f'):
        gate = p.get('gates', {}).get(key, {})
        p_draws = boot.get('draws') if key == 'd' else None
        lines.append(
            f"| {key} | {gate.get('requirement')} | "
            f"{gate.get('status', 'FAIL')} | "
            f"{_gate_detail(gate, p_draws)} |")
    lines.extend([
        '',
        'S6: all six gates must pass for NOT DISCARDED; any failure is '
        'DISCARDED. No parameter change after results.',
        '',
        '## Portfolio definition and costs',
        '',
        '- S1/S2: BTCUSDT perpetual only. Components C1 donchian_long '
        '(swing_horizon donchian_1d_lb20, LONG-only, 12h hold, T=00:00 UTC), '
        'C2 funding_neg_long (positioning P1, 24h), C3 smart_vs_crowd '
        '(positioning P4, 24h both sides), C4 coinbase_premium (external Q1, '
        '24h both sides). All enter at T+5min and exit at entry+hold; '
        'per-component non-overlapping admission; truncated-spot-hour rule '
        'inherited.',
        '- Exposure = (C1+C2+C3+C4 sides)/4, always divided by 4 (missing '
        'feature = 0). Exposure changes only at component entries/exits; '
        'simultaneous changes are netted. No votes, weights, filters, '
        'volatility targeting or stops.',
        '- S3 costs: 6.5 bps per unit of |change in netted exposure| '
        '(13 bps full round trip); funding on exposure held at each settlement '
        '(entry < ts <= exit; long pays positive rate). Daily net = gross - '
        'cost - funding_bps.',
        '',
        '## Statistics (full window)',
        '',
        f"- Window: {p.get('window', {}).get('first')}.."
        f"{p.get('window', {}).get('last')} inclusive UTC "
        f"({stats.get('days')} daily rows).",
        f"- Annualized return (sum/years, years=days/365): "
        f"{_number(stats.get('annualized_return_bps'))} bps; total net "
        f"{_number(stats.get('net_total_bps'))} bps; mean daily "
        f"{_number(stats.get('net_mean_bps'))} bps.",
        f"- Volatility: daily {_number(stats.get('volatility_bps'))} bps; "
        f"annualized {_number(stats.get('volatility_annualized_bps'))} bps; "
        f"Sharpe (sqrt 365) {_number(stats.get('sharpe'), '.4f')}; max "
        f"drawdown {_number(stats.get('max_drawdown_bps'))} bps.",
        f"- Time with exposure {_number(stats.get('time_with_exposure'), '.4f')}; "
        f"average |exposure| {_number(stats.get('average_abs_exposure'), '.4f')}; "
        f"turnover {_number(stats.get('turnover'))} units "
        f"({_number(stats.get('turnover_per_year'))}/yr).",
        f"- Totals: gross {_number(stats.get('gross_total_bps'))} bps, "
        f"funding {_number(stats.get('funding_total_bps'))} bps, net "
        f"{_number(stats.get('net_total_bps'))} bps; portfolio cost "
        f"{_number(dec.get('portfolio_cost_total_bps'))} bps; netting saving "
        f"between components (sum standalone costs - combination cost) "
        f"{_number(p.get('netting_savings_bps'))} bps; rollover saving (cost "
        f"not paid because a component rolls into its own next same-side "
        f"trade = 13 bps x {dec.get('active_trades')} active trades / 4 - sum "
        f"standalone costs) {_number(p.get('rollover_savings_bps'))} bps; "
        f"standalone costs {_number(dec.get('standalone_cost_total_bps'))} bps.",
        f"- Subperiod 2024-01-01..2026-12-20 annualized net: "
        f"{_number(sub.get('annualized_return_bps'))} bps "
        f"({sub.get('days')} days, total {_number(sub.get('net_total_bps'))} "
        f"bps).",
        f"- Least-favourable quarter removal: "
        f"{p.get('quarter_removal', {}).get('quarter')} removed -> annualized "
        f"remaining {_number(p.get('quarter_removal', {}).get('annualized_bps'))} "
        f"bps (days {p.get('quarter_removal', {}).get('days')}, net share "
        f"{_number(p.get('quarter_removal', {}).get('net_share'), '.4f')}).",
        f"- Month-block bootstrap: p(mean <= 0) = "
        f"{_p_text(boot.get('p_share_le_zero'), boot.get('draws'))}, "
        f"95% CI [{_number(boot.get('ci_low'))}, "
        f"{_number(boot.get('ci_high'))}] bps "
        f"(draws {boot.get('draws')}, seed {boot.get('seed')}); this p-value "
        f"does not account for selection.",
        f"- Joint timing null (all four signals shifted together by one whole-"
        f"day offset >=10 days, admission/cost/funding rebuilt): observed mean "
        f"{_number(tn.get('observed_mean_bps'))} bps; "
        f"null mean {_number(tn.get('null_mean_bps'))}, "
        f"sd {_number(tn.get('null_std_bps'))}, "
        f"p = {_p_text(tn.get('p_value'), tn.get('draws'))} "
        f"(valid draws {tn.get('valid_draws')}, seed "
        f"{tn.get('seed')}); this p-value does not account for selection.",
        f"- Beta/alpha vs BTC daily open-to-open returns: beta "
        f"{_number(p.get('beta'), '.4f')}, alpha daily "
        f"{_number(p.get('alpha_daily_bps'))} bps, alpha annualized "
        f"{_number(p.get('alpha_annualized_bps'))} bps (paired days "
        f"{p.get('beta_alpha_paired_days')}).",
        '',
        '## Cost sensitivity (S3; gate uses 6.5 bps)',
        '',
        '| Cost bps/unit | Label | Annualized net bps | Sharpe | Total cost bps |',
        '|---:|---|---:|---:|---:|',
    ])
    for key in ('6.5', '5.5', '10', '2'):
        row = sim.get(key, {})
        label = row.get('label', 'primary' if key == '6.5' else '')
        lines.append(
            f"| {row.get('cost_bps_per_unit', key)} | {label} | "
            f"{_number(row.get('annualized_return_bps'))} | "
            f"{_number(row.get('sharpe'), '.4f')} | "
            f"{_number(row.get('cost_total_bps'))} |")
    no_free = sim.get('no_free_rollover')
    if isinstance(no_free, dict) and no_free:
        lines.extend([
            '',
            f"### Sensitivity (not used by any gate): {no_free.get('label')}",
            '',
            f"- Annualized net {_number(no_free.get('annualized_return_bps'))} "
            f"bps; Sharpe {_number(no_free.get('sharpe'), '.4f')}; total net "
            f"{_number(no_free.get('net_total_bps'))} bps; cost total "
            f"{_number(no_free.get('cost_total_bps'))} bps.",
        ])
        per_year_nf = no_free.get('per_year_net_bps') or {}
        if per_year_nf:
            parts = ', '.join(
                f"{year}: {_number(value)}"
                for year, value in sorted(per_year_nf.items()))
            lines.append(f"- Per-year net bps: {parts}.")
    lines.extend([
        '',
        '## Per year',
        '',
        '| Year | Days | Gross bps | Funding bps | Cost bps | Net bps | '
        'Annualized bps | Sharpe | Max DD bps | Turnover |',
        '|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ])
    for row in result.per_year_rows:
        lines.append(
            f"| {row.get('year')} | {row.get('days')} | "
            f"{_number(row.get('gross_total_bps'))} | "
            f"{_number(row.get('funding_total_bps'))} | "
            f"{_number(row.get('cost_total_bps'))} | "
            f"{_number(row.get('net_total_bps'))} | "
            f"{_number(row.get('annualized_return_bps'))} | "
            f"{_number(row.get('sharpe'), '.4f')} | "
            f"{_number(row.get('max_drawdown_bps'))} | "
            f"{_number(row.get('turnover'))} |")
    lines.extend([
        '',
        '## Per-component contribution (standalone at 1/4 weight; LOO keeps /4)',
        '',
        '| Component | Standalone annualized bps | Standalone net bps | '
        'Standalone Sharpe | LOO annualized bps | Trades |',
        '|---|---:|---:|---:|---:|---:|',
    ])
    comp_stats = p.get('component_standalone', {})
    loo = p.get('leave_one_out', {})
    for comp in ('C1', 'C2', 'C3', 'C4'):
        c = comp_stats.get(comp, {})
        lo = loo.get(comp, {})
        lines.append(
            f"| {comp} | {_number(c.get('annualized_return_bps'))} | "
            f"{_number(c.get('net_total_bps'))} | "
            f"{_number(c.get('sharpe'), '.4f')} | "
            f"{_number(lo.get('annualized_return_bps'))} | "
            f"{c.get('trades')} |")
    lines.extend([
        '',
        f"Decomposition check: sum standalone net + netting saving = "
        f"portfolio net ({_number(dec.get('standalone_net_sum_bps'))} + "
        f"{_number(dec.get('netting_savings_bps'))} = "
        f"{_number(dec.get('portfolio_net_bps'))} bps; identity diff "
        f"{_number(dec.get('identity_diff_bps'), '.4g')} bps). Netting saving "
        f"= sum standalone costs - combination cost "
        f"({_number(dec.get('standalone_cost_total_bps'))} - "
        f"{_number(dec.get('portfolio_cost_total_bps'))} = "
        f"{_number(dec.get('netting_savings_bps'))} bps). Rollover saving "
        f"{_number(dec.get('rollover_savings_bps'))} bps is reported "
        f"separately and is not part of this identity.",
        '',
        '### Daily-return correlation matrix of components',
        '',
        '| | C1 | C2 | C3 | C4 |',
        '|---|---:|---:|---:|---:|',
    ])
    corr = p.get('component_correlation', {})
    for a in ('C1', 'C2', 'C3', 'C4'):
        cells = ' | '.join(
            _number(corr.get(a, {}).get(b), '.3f')
            for b in ('C1', 'C2', 'C3', 'C4'))
        lines.append(f'| {a} | {cells} |')
    live = p.get('live_evidence_rule', {})
    lines.extend([
        '',
        '## S8 live evidence rule and approximate power',
        '',
        f"- Rule fixed now: evaluate once after at least "
        f"{live.get('min_calendar_days')} calendar days AND "
        f"{live.get('min_component_trades')} component trades logged. Success "
        f"= net annualized return > 0 and one-sided {live.get('block_days')}-day "
        f"block bootstrap p <= {live.get('p_max')}. Intermediate looks are "
        f"descriptive and never stop or change anything. T2 live logging "
        f"without money is run in either case.",
        f"- Approximate power from the study's own annualized Sharpe "
        f"({_number(p.get('stats', {}).get('sharpe'), '.4f')}): "
        f"{_number(p.get('power_estimate'), '.4f')} (normal approximation "
        f"over 180 days, ignores the 120-trade floor and block dependence).",
        '',
        '## Determinism and artifacts',
        '',
        '- Deterministic (no timestamps or output paths) and atomically '
        'published: SUMMARY.md (disclosure first, then gate table), '
        'gates.json, daily.csv, exposure_changes.csv, components.csv, '
        'per_year.csv, null.csv.',
        '',
    ])
    recon = p.get('reconciliation')
    if recon:
        lines.extend([
            '## Reconciliation against earlier stage-separated runs',
            '',
            '- Old discovery/confirmation trades.csv rows for C2(P1), C3(P4) '
            'and C4(Q1) were required to match on entry time, side, status, '
            'gross and funding against a rebuilt stage-separated admission '
            '(old 2024-01-01T00:00Z cancellation and fresh confirmation '
            'admission). Only continuous-window differences causally linked '
            'to that boundary (the split-censored crossing trade and the '
            'admission restart chain until both sequences reconverge) are '
            'tolerated and listed below; any other difference is refused.',
            '',
            '| Component | Matched old rows | Tolerated differences |',
            '|---|---:|---:|',
        ])
        for comp, item in sorted(recon.get('components', {}).items()):
            lines.append(
                f"| {comp} | {item.get('matched_old_rows')} | "
                f"{len(item.get('diffs', []))} |")
        diffs = []
        for comp, item in sorted(recon.get('components', {}).items()):
            for d in item.get('diffs', []):
                diffs.append(d)
        if diffs:
            lines.extend([
                '',
                '| Component | Entry time | Side | Continuous | Old stage | '
                'Reason |',
                '|---|---|---:|---|---|---|',
            ])
            for d in diffs:
                lines.append(
                    f"| {d.get('component')} | {d.get('entry_time')} | "
                    f"{d.get('side')} | {d.get('continuous_status')} | "
                    f"{d.get('stage_separated_status')} | {d.get('reason')} |")
        else:
            lines.append('\n- No tolerated boundary differences.')
        lines.append('')
    return '\n'.join(lines)


def _write_csv(path: Path, fields: tuple[str, ...], rows: list[dict],
               safety_check) -> None:
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields),
                                lineterminator='\n')
        writer.writeheader()
        for index, row in enumerate(rows):
            if index % 256 == 0:
                safety_check()
            writer.writerow({field: _csv_value(row.get(field))
                             for field in fields})


def write_outputs(result: StudyResult, output: Path, *,
                  safety_check=lambda: None) -> None:
    output = Path(output)
    if output.exists():
        raise ValueError(f'output must be a new directory: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.combo-study-', dir=output.parent) as temp:
        stage = Path(temp) / 'report'
        stage.mkdir()
        safety_check()
        _write_csv(stage / 'daily.csv', DAILY_FIELDS, result.daily_rows,
                   safety_check)
        _write_csv(stage / 'exposure_changes.csv', EXPOSURE_CHANGES_FIELDS,
                   result.exposure_changes_rows, safety_check)
        _write_csv(stage / 'components.csv', COMPONENTS_FIELDS,
                   result.components_rows, safety_check)
        _write_csv(stage / 'per_year.csv', PER_YEAR_FIELDS,
                   result.per_year_rows, safety_check)
        _write_csv(stage / 'null.csv', NULL_FIELDS, result.null_rows,
                   safety_check)
        (stage / 'gates.json').write_text(
            json.dumps(_json_safe(result.gates_payload), indent=2,
                       sort_keys=True, allow_nan=False) + '\n',
            encoding='utf-8', newline='\n')
        (stage / 'SUMMARY.md').write_text(
            result.summary, encoding='utf-8', newline='\n')
        safety_check()
        stage.rename(output)
