"""Read-only projections of verified campaign performance evidence."""
import calendar
import hashlib
import json
import math
import re
from collections.abc import Mapping
from pathlib import Path

from backend_nautilus.campaign.errors import ContentMismatchError, ReportIntegrityError
from backend_nautilus.campaign.maker_replay import maker_metrics
from backend_nautilus.campaign.reporting import (
    _guard_identity_read_only, _verify_artifact_hash, assert_content_bound,
    _reject_reserved_window_leak, _parse_details_json, _oos_status_literal, _recompute_verdict,
)

METRICS = frozenset('initial_capital final_capital total_pnl total_pnl_pct total_pnl_haircut total_pnl_pct_haircut total_trades winners losers win_rate win_rate_haircut gross_profit gross_loss profit_factor profit_factor_haircut avg_win avg_loss avg_trade expectancy avg_rr max_consecutive_wins max_consecutive_losses max_drawdown_pct max_drawdown_abs max_drawdown_pct_mtm max_drawdown_abs_mtm sharpe_ratio sortino_ratio sharpe_ratio_haircut sortino_ratio_haircut sqn calmar_ratio total_fees total_funding max_stagnation_days avg_duration_seconds avg_winner_duration_seconds avg_loser_duration_seconds median_duration_seconds liquidation_halts days_requested days_covered'.split())
WFO_METRICS = frozenset('total_pnl total_pnl_pct total_trades win_rate sharpe_ratio profit_factor calmar_ratio max_drawdown_pct total_pnl_raw total_pnl_pct_raw haircut_roundtrip_bps'.split())
EXECUTION = ('execution_mode', 'exit_model', 'fill_model', 'capital', 'leverage', 'slippage_pct', 'fees_pct', 'maker_fees_pct', 'funding_modeled')
EXIT_REASONS = frozenset(('stop_loss', 'trailing_stop', 'take_profit_1', 'take_profit_2', 'context_invalidation', 'liquidation', 'end_of_data', 'END_OF_DATA', 'end_of_data_force_close', 'max_hold_time', 'exit_condition', 'tape_exhaustion', 'condition_exit', 'exit_on_exhaustion', 'nautilus_position_closed', 'other'))
MARKET_MODES = frozenset(('TRENDING_BULLISH', 'TRENDING_BEARISH', 'RANGE', 'TRANSITION', 'other'))
EXIT_MODELS = frozenset(('native_bracket', 'bar_close_heuristic', 'other'))
FILL_MODELS = frozenset(('nautilus_fill_model', 'default_certain_fill', 'trade_simulator', 'other'))


def _closed(value, allowed):
    if value is None:
        return None
    return value if isinstance(value, str) and value in allowed else 'other'


def _fill_model(value):
    if not isinstance(value, Mapping):
        return _closed(value, FILL_MODELS)
    result = {}
    for key in ('prob_fill_on_limit', 'prob_slippage'):
        v = value.get(key)
        if _number(v) and 0 <= v <= 1:
            result[key] = v
    seed = value.get('seed')
    if type(seed) is int and _number(seed) and 0 <= seed <= 2**63 - 1:
        result['seed'] = seed
    return result


def _breakdowns(payload):
    result = {}
    for key in ('by_exit_reason', 'by_market_mode', 'by_convergence_score'):
        result[key] = {}
        data = payload.get(key)
        if not isinstance(data, Mapping):
            continue
        for label, stats in data.items():
            if not isinstance(stats, Mapping):
                continue
            if key == 'by_convergence_score':
                name = str(label) if isinstance(label, (str, int)) and not isinstance(label, bool) and re.fullmatch(r'(0|[1-9][0-9]*)', str(label)) else 'other'
            else:
                name = _closed(label, EXIT_REASONS if key == 'by_exit_reason' else MARKET_MODES) or 'other'
            clean = {field: value for field, value in stats.items() if field in {"trades", "count", "win_rate", "total_pnl", "avg_pnl", "avg_duration_seconds"} and _number(value)}
            if name not in result[key]:
                result[key][name] = clean
            else:
                # Ambiguous collapsed labels must not fabricate aggregate metrics.
                result[key][name] = {}
    return result


def _number(v):
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def _metrics(data, fields=METRICS):
    return ({**{k: v for k, v in data.items() if k in fields and _number(v)}, **maker_metrics(data)}
            if isinstance(data, Mapping) else {})


def _latest(store, candidate_id):
    rows = {}
    for row in store.list_gate_results(candidate_id):
        old = rows.get(row['gate_id'])
        if old is None or row['id'] > old['id']:
            rows[row['gate_id']] = row
    return rows


def _payload(row, candidate, gate):
    data = _verify_artifact_hash(candidate_id=candidate['candidate_id'], gate_id=gate, row=row)
    try:
        payload = json.loads(data)
        if not isinstance(payload, dict):
            raise ValueError('expected object')
        assert_content_bound(artifact_path=row['artifact_path'], stored_hash=payload.get('strategy_yaml_sha256'), expected_yaml_sha256=candidate['yaml_sha256'])
    except (ValueError, UnicodeError, ContentMismatchError) as exc:
        raise ReportIntegrityError('invalid performance artifact or candidate binding') from exc
    return payload


def _details(row, candidate_id):
    details = _parse_details_json(candidate_id=candidate_id, gate_id=row['gate_id'], details_json=row['details_json'])
    _reject_reserved_window_leak(candidate_id=candidate_id, gate_id=row['gate_id'], details=details)
    if row['gate_id'] in ('replay', 'oos') and 'companion_binding' in details and 'companion_artifacts' not in details:
        raise ReportIntegrityError('companion binding lacks references')
    return details


def _verify_verdict(row, details, candidate_id):
    verdict = _recompute_verdict(row['gate_id'], details, candidate_id=candidate_id)
    if verdict is None or verdict.value != row['verdict']:
        raise ReportIntegrityError('gate verdict disagrees with evidence')


def _verify_lane(payload):
    # The backtester writes cache_source="none" for fresh replays (run_backtest_nautilus.py).
    if (payload.get('result_class') == 'SCREENING' or payload.get('cache_source') not in (None, 'none')
            or payload.get('execution_mode') != 'nautilus_trade_fill'):
        raise ReportIntegrityError('artifact is not fresh Replay evidence')


def _epoch_ms(value):
    if _number(value):
        divisor = 1000000 if abs(value) >= 1e17 else 1000 if abs(value) >= 1e14 else None
        millis = value // divisor if divisor and isinstance(value, int) else value / divisor if divisor else value * 1000 if abs(value) < 1e11 else value
        return int(millis) if abs(millis) <= 253402300799999 else None
    if not isinstance(value, str):
        return None
    m = re.fullmatch(r'(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)?', value)
    if not m:
        return None
    try:
        y, mo, day, h, minute, sec = map(int, m.groups()[:6])
        if not (1 <= mo <= 12 and 1 <= day <= calendar.monthrange(y, mo)[1] and 0 <= h <= 23 and 0 <= minute <= 59 and 0 <= sec <= 59):
            return None
        seconds = calendar.timegm((y, mo, day, h, minute, sec))
        zone = m.group(8)
        if zone and zone != 'Z':
            if int(zone[1:3]) > 23 or int(zone[4:6]) > 59:
                return None
            offset = int(zone[1:3]) * 60 + int(zone[4:6])
            seconds -= (1 if zone[0] == '+' else -1) * offset * 60
        return seconds * 1000 + int(((m.group(7) or '') + '000')[:3])
    except (ValueError, OverflowError):
        return None


def _within_window(value, lower, boundary, *, terminal):
    t = _epoch_ms(value)
    if t is None:
        # Only an absent timestamp is tolerated; a present value that does not
        # parse (invalid calendar date, out of range, wrong type) fails closed.
        return value is None
    if lower <= t < boundary:
        return True
    if not terminal or t != boundary:
        return False
    if _number(value):
        scale = 1000000 if abs(value) >= 1e17 else 1000 if abs(value) >= 1e14 else 0.001 if abs(value) < 1e11 else 1
        return value == boundary * scale
    match = re.fullmatch(r'.*?(?:\.(\d+))?(?:Z|[+-]\d\d:\d\d)?', value)
    return bool(match) and not any(c != '0' for c in (match.group(1) or ''))


def _other_snapshot_root(ref):
    """Old bindings do not identify a non-default root; do not read there."""
    from backend_nautilus.api import campaign_actions
    configured = campaign_actions._RESULTS_ROOT.resolve()
    snapshots = configured / '.campaign_snapshots'
    if snapshots.resolve() != snapshots:
        raise ReportIntegrityError('invalid companion reference')
    if not isinstance(ref, Mapping):
        return False
    path, digest = ref.get('path'), ref.get('sha256')
    if not isinstance(path, str) or not isinstance(digest, str) or re.fullmatch(r'[0-9a-f]{64}', digest) is None:
        return False
    if '\x00' in path:
        raise ReportIntegrityError('invalid companion reference')
    candidate = Path(path)
    return candidate.name == digest + '.json' and candidate.parent.name == '.campaign_snapshots' and candidate.parent.resolve() != snapshots


def _verified_companion(ref, candidate_id, gate, name):
    if not isinstance(ref, Mapping):
        raise ReportIntegrityError('invalid companion reference')
    digest, path = ref.get('sha256'), ref.get('path')
    if not isinstance(digest, str) or re.fullmatch(r'[0-9a-f]{64}', digest) is None or not isinstance(path, str):
        raise ReportIntegrityError('invalid companion reference')
    try:
        from backend_nautilus.api import campaign_actions
        configured = campaign_actions._RESULTS_ROOT.resolve()
        root = configured / '.campaign_snapshots'
        if root.resolve() != root:
            raise ReportIntegrityError('invalid companion reference')
        resolved = Path(path).resolve()
        if resolved.parent != root or resolved.name != digest + '.json':
            raise ReportIntegrityError('invalid companion reference')
    except (OSError, ValueError, RuntimeError) as exc:
        raise ReportIntegrityError('invalid companion reference') from exc
    return _verify_artifact_hash(candidate_id=candidate_id, gate_id=gate + ':' + name,
                                 row={'artifact_path': str(resolved), 'artifact_sha256': digest})


def _companion_binding(row, details, refs, candidate_id):
    binding = details.get('companion_binding')
    if 'companion_binding' not in details:
        return False  # Historical rows prove only the recorded content digest.
    if not isinstance(binding, Mapping) or binding != {
        'candidate_id': candidate_id, 'gate_id': row['gate_id'],
        'metrics_sha256': row['artifact_sha256'],
        'digests': {name: ref.get('sha256') for name, ref in refs.items() if isinstance(ref, Mapping)},
    } or any(not isinstance(ref, Mapping) for ref in refs.values()):
        raise ReportIntegrityError('companion binding disagrees with gate evidence')
    return True


def _check_sealed(payload, name, raw):
    """Enforce provenance sealed by the producer inside the hash-verified metrics.

    New Replay runs stamp `companion_sha256` in metrics.json with the digest of
    the exact trades/equity bytes they wrote. When present, a companion must
    match it; legacy runs without the field keep the consistency checks only.
    """
    if 'companion_sha256' not in payload:
        return False
    sealed = payload.get('companion_sha256')
    if not isinstance(sealed, Mapping) or not isinstance(sealed.get(name), str):
        raise ReportIntegrityError('invalid sealed companion digests')
    if hashlib.sha256(raw).hexdigest() != sealed[name]:
        raise ReportIntegrityError('companion does not match the sealed replay digest')
    return True


def _check_sealed_ref(payload, name, ref):
    """Compare the declared companion digest with the sealed one before any skip."""
    if 'companion_sha256' not in payload:
        return
    sealed = payload.get('companion_sha256')
    if not isinstance(sealed, Mapping) or not isinstance(sealed.get(name), str) or not isinstance(ref, Mapping) or ref.get('sha256') != sealed[name]:
        raise ReportIntegrityError('companion does not match the sealed replay digest')


def _companion(row, details, name, candidate_id, payload=None):
    refs = details.get('companion_artifacts')
    if 'companion_artifacts' in details:
        if not isinstance(refs, Mapping) or not set(refs) <= {'equity', 'trades'}:
            raise ReportIntegrityError('invalid companion references')
        bound = _companion_binding(row, details, refs, candidate_id)
        if name in refs:
            _check_sealed_ref(payload or {}, name, refs[name])
        if name not in refs:
            return 'unavailable', []
        if _other_snapshot_root(refs[name]):
            if 'companion_sha256' in (payload or {}):
                raise ReportIntegrityError('sealed companion outside configured root')
            return 'unavailable', []
        raw = _verified_companion(refs[name], candidate_id, 'replay', name)
        sealed = _check_sealed(payload or {}, name, raw)
        status = 'snapshot_verified' if sealed else 'digest_verified'
    else:
        source = details.get('source_results_dir')
        if not isinstance(source, str) or not source:
            return 'unavailable', []
        try:
            # Use the same configured root as the campaign action; resolve before reading.
            from backend_nautilus.api import campaign_actions
            root = campaign_actions._RESULTS_ROOT.resolve()
            directory = Path(source).resolve()
            if not directory.is_relative_to(root):
                return 'unavailable', []
            metrics_path = (directory / 'metrics.json').resolve()
            companion_path = (directory / (name + '.json')).resolve()
            if not metrics_path.is_relative_to(root) or not companion_path.is_relative_to(root):
                return 'unavailable', []
            if hashlib.sha256(metrics_path.read_bytes()).hexdigest() != row['artifact_sha256']:
                return 'unavailable', []
            raw = companion_path.read_bytes()
        except (OSError, ValueError, RuntimeError):
            return 'unavailable', []
        _check_sealed(payload or {}, name, raw)
        status = 'source_bound'
    try:
        result = json.loads(raw)
        if not isinstance(result, list):
            raise ValueError('expected list')
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ReportIntegrityError('invalid companion artifact') from exc
    return status, result


def _check_companion_consistency(name, values, metrics):
    """Reject inconsistent evidence as an integrity error (HTTP 409).

    This is a consistency check, not proof of provenance: different replays
    can have identical aggregate metrics. Compare with the independently hashed
    metrics artifact, allowing small rounding differences in monetary values.
    """
    def close(a, b):
        return math.isclose(a, b, rel_tol=1e-7, abs_tol=1e-4)

    if name == 'trades':
        count = metrics.get('total_trades')
        if _number(count) and count != len(values):
            raise ReportIntegrityError('companion disagrees with replay metrics')
        pnl = metrics.get('total_pnl')
        fields = ('total_pnl', 'winners', 'losers', 'gross_profit', 'gross_loss')
        if any(_number(metrics.get(field)) for field in fields):
            amounts = [v.get('pnl_net') if isinstance(v, Mapping) else None for v in values]
            if not all(_number(v) for v in amounts):
                raise ReportIntegrityError('companion disagrees with replay metrics')
            try:
                total = math.fsum(amounts)
            except (OverflowError, ValueError):
                raise ReportIntegrityError('companion disagrees with replay metrics')
            expected_pnl = total
            reconciliation = metrics.get('reconciliation')
            if (isinstance(reconciliation, Mapping) and reconciliation.get('ok') is True
                    and reconciliation.get('anomalous_rows') == 0
                    and all(_number(reconciliation.get(k)) for k in ('sum_trade_pnl', 'unscored_open_fees', 'unscored_open_funding'))
                    and reconciliation['unscored_open_fees'] >= 0
                    and close(reconciliation['sum_trade_pnl'], total)
                    and not (metrics.get('equity_floor_masked') is True or metrics.get('liquidated') is True)):
                expected_pnl = total - reconciliation['unscored_open_fees'] + reconciliation['unscored_open_funding']
            if not math.isfinite(total) or not math.isfinite(expected_pnl) or (_number(pnl) and not close(expected_pnl, pnl)):
                raise ReportIntegrityError('companion disagrees with replay metrics')
            winners = [v for v in amounts if v > 0]
            losers = [v for v in amounts if v <= 0]
            try:
                derived = {'winners': len(winners), 'losers': len(losers),
                           'gross_profit': math.fsum(winners), 'gross_loss': abs(math.fsum(losers))}
            except (OverflowError, ValueError):
                raise ReportIntegrityError('companion disagrees with replay metrics')
            if any(_number(metrics.get(k)) and not close(metrics[k], v) for k, v in derived.items()):
                raise ReportIntegrityError('companion disagrees with replay metrics')
    else:
        final = metrics.get('final_capital')
        if _number(final) and final < 0 and (metrics.get('equity_floor_masked') is True or metrics.get('liquidated') is True):
            final = 0
        checks = [(metrics.get('initial_capital'), 0), (final, -1)]
        if not values and metrics.get('total_trades') == 0 and metrics.get('total_pnl') == 0 and all(_number(v) for v, _ in checks) and close(checks[0][0], checks[1][0]):
            return
        if any(_number(expected) for expected, _ in checks):
            if not values or any(not isinstance(v, Mapping) or _epoch_ms(v.get('timestamp')) is None or not _number(v.get('equity')) for v in values):
                raise ReportIntegrityError('companion disagrees with replay metrics')
            ordered = sorted(values, key=lambda v: _epoch_ms(v['timestamp']))
            if any(_number(expected) and not close(ordered[index]['equity'], expected) for expected, index in checks):
                raise ReportIntegrityError('companion disagrees with replay metrics')
        if values and any(_number(metrics.get(k)) for k in ('max_drawdown_abs', 'max_drawdown_pct')):
            if any(not isinstance(v, Mapping) or _epoch_ms(v.get('timestamp')) is None or not _number(v.get('equity')) for v in values):
                raise ReportIntegrityError('companion disagrees with replay metrics')
            ordered = sorted(values, key=lambda v: _epoch_ms(v['timestamp']))
            peak = ordered[0]['equity']
            worst_pct, worst_abs = 0.0, 0.0
            for point in ordered:
                peak = max(peak, point['equity'])
                gap = peak - point['equity']
                pct = gap / peak * 100 if peak > 0 else 0.0
                if pct > worst_pct:
                    worst_pct, worst_abs = pct, gap
            reconciliation = metrics.get('reconciliation')
            zero_scored_fee = (metrics.get('total_trades') == 0 and isinstance(reconciliation, Mapping)
                               and reconciliation.get('ok') is True and reconciliation.get('anomalous_rows') == 0
                               and _number(reconciliation.get('unscored_open_fees'))
                               and _number(reconciliation.get('unscored_open_funding'))
                               and _number(reconciliation.get('sum_trade_pnl'))
                               and close(reconciliation['sum_trade_pnl'], 0)
                               and reconciliation['unscored_open_fees'] >= 0
                               and _number(metrics.get('total_pnl'))
                               and close(metrics['total_pnl'], -reconciliation['unscored_open_fees'] + reconciliation['unscored_open_funding'])
                               and worst_abs <= reconciliation['unscored_open_fees'] + 1e-4)
            for key, actual in (('max_drawdown_pct', worst_pct), ('max_drawdown_abs', worst_abs)):
                if zero_scored_fee and metrics.get(key) == 0:
                    continue
                if _number(metrics.get(key)) and not close(metrics[key], actual):
                    raise ReportIntegrityError('companion disagrees with replay metrics')


def _points(values):
    points = []
    for value in values:
        if isinstance(value, Mapping):
            t, equity = _epoch_ms(value.get('timestamp')), value.get('equity')
            if t is not None and _number(equity):
                points.append({'t': t, 'equity': equity})
    points.sort(key=lambda point: point['t'])  # stable; artifacts may be unordered
    if len(points) <= 1500:
        return points
    interior = points[1:-1]
    selected = [points[0]]
    for bucket in range(749):
        chunk = interior[bucket * len(interior) // 749:(bucket + 1) * len(interior) // 749]
        if chunk:
            lo = min(range(len(chunk)), key=lambda i: chunk[i]['equity'])
            hi = max(range(len(chunk)), key=lambda i: chunk[i]['equity'])
            selected.extend(chunk[i] for i in sorted({lo, hi}))
    return selected + [points[-1]]


def _trade(value):
    if not isinstance(value, Mapping):
        value = {}
    result = {'entry_time_ms': _epoch_ms(value.get('entry_time')), 'exit_time_ms': _epoch_ms(value.get('exit_time'))}
    for field, sources in {'side': ('side', 'direction', 'entry_side'), 'entry_price': ('entry_price',), 'exit_price': ('exit_price',), 'quantity': ('quantity', 'entry_quantity'), 'pnl_net': ('pnl_net',), 'pnl_pct': ('pnl_pct',), 'exit_reason': ('exit_reason',), 'duration_s': ('duration_s', 'duration_seconds'), 'market_mode': ('market_mode',)}.items():
        v = next((value[k] for k in sources if value.get(k) is not None), None)
        result[field] = v if (isinstance(v, str) if field in {'side', 'exit_reason', 'market_mode'} else _number(v)) else None
    if result['side'] in ('BUY', 'SELL'):
        result['side'] = {'BUY': 'LONG', 'SELL': 'SHORT'}[result['side']]
    result['side'] = _closed(result['side'], {'LONG', 'SHORT', 'other'})
    result['exit_reason'] = _closed(result['exit_reason'], EXIT_REASONS)
    result['market_mode'] = _closed(result['market_mode'], MARKET_MODES)
    if result['duration_s'] is None and result['entry_time_ms'] is not None and result['exit_time_ms'] is not None:
        result['duration_s'] = (result['exit_time_ms'] - result['entry_time_ms']) / 1000
    return result


def _replay(store, campaign_id, candidate, row, *, companions):
    payload = _payload(row, candidate, 'replay')
    details = _details(row, candidate['candidate_id'])
    _verify_lane(payload)
    _verify_verdict(row, details, candidate['candidate_id'])
    start, end = store.get_in_sample_window(campaign_id)
    window_from, window_to = payload.get('date_from'), payload.get('date_to')
    try:
        # The action's date type provides parsing without importing a clock in campaign/.
        from backend_nautilus.api.campaign_actions import date
        dates = (window_from, window_to)
        if any(not isinstance(v, str) or re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', v) is None for v in dates):
            raise ValueError('invalid date syntax')
        parsed_from, parsed_to = (date.fromisoformat(v) for v in dates)
        if not (date.fromisoformat(start) <= parsed_from <= parsed_to <= date.fromisoformat(end)):
            raise ValueError('outside IS window')
    except (ValueError, TypeError) as exc:
        raise ReportIntegrityError('replay window disagrees with campaign') from exc
    result = {'gate_result_id': row['id'], 'verdict': row['verdict'], 'window': {'from': window_from, 'to': window_to}, 'metrics': _metrics(payload)}
    if not companions:
        return result
    result['execution'] = {k: (v if _number(v) else None) for k in EXECUTION for v in [payload.get(k)]}
    result['execution']['execution_mode'] = _closed(payload.get('execution_mode'), {'nautilus_trade_fill'})
    result['execution']['funding_modeled'] = payload.get('funding_modeled') if type(payload.get('funding_modeled')) is bool else None
    result['execution']['exit_model'] = _closed(payload.get('exit_model'), EXIT_MODELS)
    result['execution']['fill_model'] = _fill_model(payload.get('fill_model'))
    result['breakdowns'] = _breakdowns(payload)
    equity_status, equity = _companion(row, details, 'equity', candidate['candidate_id'], payload)
    trade_status, trades = _companion(row, details, 'trades', candidate['candidate_id'], payload)
    if equity_status != 'unavailable':
        _check_companion_consistency('equity', equity, payload)
    if trade_status != 'unavailable':
        _check_companion_consistency('trades', trades, payload)
    lower = _epoch_ms(window_from + 'T00:00:00Z')
    upper = _epoch_ms(window_to + 'T23:59:59.999Z')
    points = _points(equity)
    mapped = [_trade(t) for t in trades]
    boundary = upper + 1
    if any(not _within_window(value.get('timestamp'), lower, boundary, terminal=True) for value in equity if isinstance(value, Mapping)) or any(
        not _within_window(value.get(key), lower, boundary, terminal=(key == 'exit_time'))
        for value in trades if isinstance(value, Mapping) for key in ('entry_time', 'exit_time')
    ):
        raise ReportIntegrityError('companion timestamp outside replay window')
    result['equity'] = {'status': equity_status, 'points': points, 'initial_capital': result['metrics'].get('initial_capital')}
    # Chronological by exit (fallback entry) time; rows without any time sort first,
    # so the cap keeps the 500 most recent timed trades.
    mapped.sort(key=lambda r: (r['exit_time_ms'] if r['exit_time_ms'] is not None else r['entry_time_ms']) if (r['exit_time_ms'] is not None or r['entry_time_ms'] is not None) else float('-inf'))
    result['trades'] = {'status': trade_status, 'total': len(trades), 'rows': mapped[-500:]}
    return result


def build_performance(store, *, campaign_id, candidate_id):
    candidate = _guard_identity_read_only(store, campaign_id, candidate_id)
    rows = _latest(store, candidate_id)
    result = {'campaign_id': campaign_id, 'candidate_id': candidate_id, 'replay': None, 'oos': None, 'wfo': None}
    row = rows.get('replay')
    if row is not None and row['verdict'] != 'ENGINE_ERROR':
        result['replay'] = _replay(store, campaign_id, candidate, row, companions=True)
    for gate in ('oos', 'wfo'):
        row = rows.get(gate)
        if row is None or row['verdict'] == 'ENGINE_ERROR':
            continue
        if gate == 'oos':
            look = store._conn.execute('SELECT candidate_id, yaml_sha256, verdict, gate_result_id FROM campaign_oos_looks WHERE campaign_id=?', (campaign_id,)).fetchone()
            if not look or look['candidate_id'] != candidate_id or look['yaml_sha256'] != candidate['yaml_sha256'] or look['verdict'] != row['verdict'] or look['gate_result_id'] != row['id']:
                continue
        details = _details(row, candidate_id)
        payload = _payload(row, candidate, gate)
        _verify_verdict(row, details, candidate_id)
        if gate == 'oos':
            _verify_lane(payload)
            refs = details.get('companion_artifacts')
            if 'companion_artifacts' in details:
                # Closed key set: an unknown key is refused without echoing it
                # (a persisted key could carry reserved-window text).
                if not isinstance(refs, Mapping) or not set(refs) <= {'equity', 'trades'}:
                    raise ReportIntegrityError('invalid companion references')
                _companion_binding(row, details, refs, candidate_id)
                for name, ref in refs.items():
                    _check_sealed_ref(payload, name, ref)
                    if _other_snapshot_root(ref):
                        if 'companion_sha256' in payload:
                            raise ReportIntegrityError('sealed companion outside configured root')
                        continue
                    raw = _verified_companion(ref, candidate_id, gate, name)
                    _check_sealed(payload, name, raw)
                    try:
                        values = json.loads(raw)
                        if not isinstance(values, list):
                            raise ValueError('expected list')
                    except (ValueError, UnicodeError, RecursionError) as exc:
                        raise ReportIntegrityError('invalid companion artifact') from exc
                    _check_companion_consistency(name, values, payload)
            revealed, consumed = store.get_oos_status(campaign_id)
            panel = {'gate_result_id': row['id'], 'verdict': row['verdict'], 'status': _oos_status_literal(revealed, consumed), 'metrics': _metrics(payload)}
        else:
            summary = {}
            for key in ('wfo_verdict', 'oos_profitable_count', 'median_decay_pct', 'dsr', 'fitness_metric', 'decay_metric'):
                value = payload.get('verdict' if key == 'wfo_verdict' else key)
                if key not in ('wfo_verdict', 'fitness_metric', 'decay_metric') and _number(value):
                    summary[key] = value
                elif key == 'wfo_verdict' and value in ('PASS', 'FAIL', 'WARNING', 'WARN', 'INCONCLUSIVE'):
                    summary[key] = value
                elif key in ('fitness_metric', 'decay_metric') and isinstance(value, str) and re.fullmatch(r'[a-z_]+', value):
                    summary[key] = value
            if type(payload.get('decay_scoreable')) is bool:
                summary['decay_scoreable'] = payload['decay_scoreable']
            raw_folds = payload.get('folds', [])
            if not isinstance(raw_folds, list):
                raise ReportIntegrityError('invalid WFO folds')
            folds = []
            for index, fold in enumerate(raw_folds):
                if not isinstance(fold, Mapping):
                    raise ReportIntegrityError('invalid WFO fold')
                fid, decay = fold.get('fold_id'), fold.get('decay_pct')
                folds.append({'fold_id': fid if isinstance(fid, int) and not isinstance(fid, bool) else index,
                              'decay_pct': decay if _number(decay) else None,
                              'is_metrics': _metrics(fold.get('is_metrics'), WFO_METRICS),
                              'oos_metrics': _metrics(fold.get('oos_metrics'), WFO_METRICS)})
                if isinstance(fold.get('decay_scoreable'), bool):
                    folds[-1]['decay_scoreable'] = fold['decay_scoreable']
            panel = {'gate_result_id': row['id'], 'verdict': row['verdict'], 'summary': summary, 'folds': folds}
        _reject_reserved_window_leak(candidate_id=candidate_id, gate_id=gate, details=panel)
        result[gate] = panel
    return result


def build_summary(store, *, campaign_id, candidate_id):
    candidate = _guard_identity_read_only(store, campaign_id, candidate_id)
    rows = _latest(store, candidate_id)
    row = rows.get('replay')
    if row is None or row['verdict'] == 'ENGINE_ERROR':
        return None
    replay = _replay(store, campaign_id, candidate, row, companions=False)
    # The summary also exposes stage verdicts: apply the same checks as the
    # detailed projection, and do not surface an unbound OOS attempt.
    panels = build_performance(store, campaign_id=campaign_id, candidate_id=candidate_id)
    from backend_nautilus.campaign.reporting import build_candidate_status_report
    report = build_candidate_status_report(store, campaign_id=campaign_id, candidate_id=candidate_id)
    stages = {stage.gate_id: stage.verdict for stage in report.stages if stage.present
              and (stage.gate_id not in ('wfo', 'oos') or stage.verdict == 'ENGINE_ERROR' or panels[stage.gate_id] is not None)}
    keys = ('total_trades', 'total_pnl', 'total_pnl_haircut', 'total_pnl_pct', 'profit_factor', 'win_rate', 'max_drawdown_pct', 'sharpe_ratio')
    return {'replay_verdict': replay['verdict'], **{k: replay['metrics'].get(k) for k in keys},
            **maker_metrics(replay['metrics']), 'window_from': replay['window']['from'], 'window_to': replay['window']['to'], 'stages': stages}
