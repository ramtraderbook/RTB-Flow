"""Lab-only, read-only projection of candidate-linked stress receipts."""
import json
import re
from datetime import date
from pathlib import Path

from fastapi import APIRouter, HTTPException

from backend_nautilus.api import campaign_actions, campaign_routes
from backend_nautilus.campaign import library, reporting
from backend_nautilus.campaign.errors import CampaignNotFound, CandidateNotFound, ReportIntegrityError
from backend_nautilus.campaign.library_runner import staged_strategy_name
from backend_nautilus.campaign.performance import _number

router = APIRouter(prefix='/api/campaigns')


def _binding(store, campaign_id, candidate_id):
    links = store._conn.execute(
        'SELECT config_id FROM campaign_strategy_links WHERE campaign_id=? AND candidate_id=?',
        (campaign_id, candidate_id)).fetchall()
    if not links:
        return None
    if len(links) != 1:
        raise ReportIntegrityError('ambiguous binding')
    config_id = links[0]['config_id']
    try:
        link = library.get_config_candidate_link(store, config_id, candidate_id)
        if not link or link['status'] != 'YAML_HASH_MATCH':
            return None
        config = library.get_strategy_config(store, config_id)
        version = store.get_strategy_version(config['version_id'])
        library.validate_strategy_version(version['strategy_id'], version['yaml_bytes'], config['version_id'])
        return staged_strategy_name(config_id, campaign_id, candidate_id)
    except (ValueError, TypeError, KeyError) as exc:
        raise ReportIntegrityError('invalid binding') from exc


def _read(store, campaign_id, row, candidate_id, gate, strategy):
    path = row['artifact_path']
    try:
        if not isinstance(path, str) or not path or '\x00' in path:
            raise ValueError()
        root = campaign_actions._RESULTS_ROOT.resolve()
        original = Path(path)
        if '..' in original.parts:
            raise ValueError()
        resolved = original.resolve()
        if not resolved.is_relative_to(root) or resolved == root:
            raise ValueError()
        relative = resolved.relative_to(root)
        if any('oos' in part.casefold() for part in relative.parts):
            raise ValueError()
        expected_name = 'scenarios.json' if gate == 'scenarios' else 'summary.json'
        prefix = ('scenarios_' if gate == 'scenarios' else '') + strategy + '_'
        if resolved.name != expected_name or not resolved.parent.name.startswith(prefix):
            raise ValueError()
        reserved = store._conn.execute('SELECT oos_from, oos_to FROM campaigns WHERE campaign_id=?', (campaign_id,)).fetchone()
        lower, upper = date.fromisoformat(reserved['oos_from']), date.fromisoformat(reserved['oos_to'])
        for token in re.findall(r'(?<!\d)\d{4}(?:-\d{2}-\d{2}|\d{4})(?!\d)', str(relative)):
            normalized = token if '-' in token else f'{token[:4]}-{token[4:6]}-{token[6:]}'
            try:
                parsed = date.fromisoformat(normalized)
            except ValueError:
                continue
            if lower <= parsed <= upper:
                raise ValueError()
        if any(p.is_symlink() for p in (original, *original.parents)):
            raise ValueError()
        raw = reporting._verify_artifact_hash(candidate_id=candidate_id, gate_id=gate,
                    row={'artifact_path': str(resolved), 'artifact_sha256': row['artifact_sha256']})
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (ValueError, OSError, RuntimeError, UnicodeError, RecursionError) as exc:
        raise ReportIntegrityError('invalid stress evidence') from exc


def _window(store, campaign_id, start, end):
    try:
        if any(not isinstance(v, str) or re.fullmatch(r'\d{4}-\d{2}-\d{2}', v) is None for v in (start, end)):
            raise ValueError()
        a, b = date.fromisoformat(start), date.fromisoformat(end)
        low, high = map(date.fromisoformat, store.get_in_sample_window(campaign_id))
        if not low <= a <= b <= high:
            raise ValueError()
        store.assert_window_is_in_sample(campaign_id=campaign_id, window_from=start, window_to=end)
    except Exception as exc:
        raise ReportIntegrityError('invalid evidence window') from exc


def _num(value):
    if not _number(value):
        raise ReportIntegrityError('invalid numeric evidence')
    return value


def _scenario_name(name):
    if name in ('fee_shock', 'slippage_5x'):
        return True
    if not isinstance(name, str) or len(name) > 32:
        return False
    match = re.fullmatch(r'(?:fee|slippage)_x([0-9]+(?:\.[0-9]+)?(?:e[+-][0-9]{2,3})?)', name)
    if not match:
        return False
    value = float(match.group(1))
    return _number(value) and value > 0 and f'{value:g}' == match.group(1)


def _panel(store, campaign_id, candidate, strategy, row, gate, transitions):
    expected = 'SCENARIOS_PASSED' if gate == 'scenarios' else 'LATENCY_PASSED'
    sources = ('SENSITIVITY_PASSED', 'MONTE_CARLO_PASSED') if gate == 'scenarios' else ('SCENARIOS_PASSED',)
    linked = [t for t in transitions if t['gate_result_id'] == row['id']]
    if len(linked) != 1 or linked[0]['campaign_id'] != campaign_id or linked[0]['candidate_id'] != candidate['candidate_id']:
        raise ReportIntegrityError('missing transition binding')
    if linked[0]['from_state'] not in sources or linked[0]['to_state'] != (expected if row['verdict'] == 'PASS' else 'CANDIDATE_REJECTED') or row['verdict'] not in ('PASS', 'FAIL'):
        raise ReportIntegrityError('invalid transition binding')
    details = reporting._parse_details_json(candidate_id=candidate['candidate_id'], gate_id=gate, details_json=row['details_json'])
    reporting._reject_reserved_window_leak(candidate_id=candidate['candidate_id'], gate_id=gate, details=details)
    data = _read(store, campaign_id, row, candidate['candidate_id'], gate, strategy)
    meta = data.get('meta')
    if not isinstance(meta, dict) or meta.get('strategy') != strategy or meta.get('strategy_yaml_sha256') != candidate['yaml_sha256']:
        raise ReportIntegrityError('invalid identity')
    panel = {'gate_verdict': row['verdict']}
    if gate == 'scenarios':
        run = data.get('run')
        if not isinstance(run, dict) or run.get('strategy') != strategy or data.get('schema_version') != 'scenarios/2':
            raise ReportIntegrityError('invalid scenarios')
        _window(store, campaign_id, run.get('date_from'), run.get('date_to'))
        receipt = data.get('promotion_gate')
        opt = details.get('accept_caution_opt_in')
        rows = data.get('scenarios')
        if receipt not in ('ROBUST', 'CAUTION', 'REJECT', 'INCONCLUSIVE') or type(opt) is not bool or not isinstance(rows, list) or len(rows) > 20:
            raise ReportIntegrityError('invalid scenarios')
        projected = []
        for item in rows:
            if not isinstance(item, dict) or not _scenario_name(item.get('name')) or type(item.get('passed')) is not bool:
                raise ReportIntegrityError('invalid scenario row')
            baseline, stressed = item.get('baseline_metrics'), item.get('stressed_metrics')
            if not isinstance(baseline, dict) or not isinstance(stressed, dict):
                raise ReportIntegrityError('invalid scenario metrics')
            projected.append({'name': item['name'], 'baseline_pnl': _num(baseline.get('total_pnl')), 'stressed_pnl': _num(stressed.get('total_pnl')), 'retention_ratio': _num(item.get('retention_pct')), 'passed': item['passed']})
        panel.update(receipt_verdict=receipt, accept_caution_opt_in=opt, rows=projected)
    else:
        _window(store, campaign_id, meta.get('date_from'), meta.get('date_to'))
        cells, tiers, verdict = data.get('cells'), meta.get('latencies'), data.get('verdict')
        if not isinstance(cells, list) or not isinstance(tiers, list) or not isinstance(verdict, dict) or len(cells) > 100 or meta.get('exit_model') not in ('native_bracket', 'bar_close_heuristic'):
            raise ReportIntegrityError('invalid latency')
        projected = []
        for cell in cells:
            if not isinstance(cell, dict):
                raise ReportIntegrityError('invalid latency cell')
            projected.append({key: _num(cell.get(key)) for key in ('latency_ms', 'total_pnl', 'total_trades', 'win_rate', 'max_drawdown_pct')})
        numbers = [_num(v) for v in tiers]
        actual = [c['latency_ms'] for c in projected]
        judged = verdict.get('judged_tier_ms')
        passed = verdict.get('passes_latency_gate')
        receipt_valid = ('passes_latency_gate' in verdict and
                         ((type(passed) is bool and ('inconclusive' not in verdict or verdict['inconclusive'] is False)) or
                          (passed is None and verdict.get('inconclusive') is True and judged is None)))
        if len(set(actual)) != len(actual) or sorted(numbers) != sorted(actual) or (judged is not None and _num(judged) not in actual) or not receipt_valid:
            raise ReportIntegrityError('invalid latency tiers')
        panel.update(exit_model=meta['exit_model'], judged_tier_ms=judged, receipt_passed=verdict['passes_latency_gate'], cells=projected)
    return panel


@router.get('/{campaign_id}/candidates/{candidate_id}/stress-details')
def stress_details(campaign_id: str, candidate_id: str):
    with campaign_routes._store_session() as store:
        try:
            candidate = reporting._guard_identity_read_only(store, campaign_id, candidate_id)
        except (CampaignNotFound, CandidateNotFound) as exc:
            raise HTTPException(status_code=404, detail='candidate not found') from exc
        result = {'scenarios': None, 'latency': None}
        strategy = _binding(store, campaign_id, candidate_id)
        if strategy is None:
            return result
        rows = [r for r in store.list_gate_results(candidate_id) if r['gate_id'] in result]
        transitions = store.list_transitions(candidate_id)
        for gate in result:
            selected = [r for r in rows if r['gate_id'] == gate]
            if selected:
                row = max(selected, key=lambda r: r['id'])
                if row['campaign_id'] != campaign_id:
                    raise ReportIntegrityError('invalid gate identity')
                linked = any(t['gate_result_id'] == row['id'] for t in transitions)
                if row['verdict'] == 'INCONCLUSIVE' and not linked:
                    continue
                if row['verdict'] in ('PASS', 'FAIL') or linked or row['artifact_path'] is not None or row['artifact_sha256'] is not None:
                    result[gate] = _panel(store, campaign_id, candidate, strategy, row, gate, transitions)
        return campaign_routes._redact_campaign(store, campaign_id, result)
