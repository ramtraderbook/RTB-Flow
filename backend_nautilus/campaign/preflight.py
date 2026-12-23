"""Read-only readiness checks; the reserved OOS window is never accessed."""
import json
import logging
import os
import re
import threading
from pathlib import Path

from backend_nautilus.api import _subprocess_job as jobs

from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.optimization_policy import _civil_day

_ROOT = Path(__file__).resolve().parents[2]
_STAGES = {'cribado', 'replay', 'wfo', 'sensitivity', 'monte_carlo', 'scenarios', 'latency', 'oos', 'approved_for_paper'}
_IS_SPAWNING = {'cribado', 'replay', 'wfo', 'sensitivity'}
_NEXT = {'MINTED': 'cribado', 'CRIBADO_PASSED': 'replay', 'REPLAY_PASSED': 'wfo',
         'WFO_PASSED': 'sensitivity', 'TRUE_WFO_PASSED': 'sensitivity', 'SENSITIVITY_PASSED': 'scenarios',
         'MONTE_CARLO_PASSED': 'scenarios',
         'SCENARIOS_PASSED': 'latency', 'LATENCY_PASSED': 'oos',
         'OOS_PASSED': 'approved_for_paper'}


def _coverage(start, end):
    from backend.backtest.data_loader import DataLoader
    return DataLoader(str(_ROOT / 'data')).check_data_availability(start, end, 'precise')


def _cache(start, end):
    """Mirror cache coverage using its read methods without constructing storage."""
    from backend.backtest.data_loader import DataLoader
    from backend_nautilus.backtest.cache import (
        CacheKey, CacheStorage, actor_plan_with_imbalance_warmup,
        default_actor_plan_metadata, is_dead_day, resolve_nautilus_cache_context,
    )

    class ReadOnlyCache:
        # Reuse the canonical reader's validation and stale/corrupt handling;
        # never expose its constructor or write methods on this view.
        _path_for = CacheStorage._path_for
        _read_path_for = CacheStorage._read_path_for
        _candidate_paths_for_date = CacheStorage._candidate_paths_for_date
        _read_raw = CacheStorage._read_raw
        _raw_key = CacheStorage._raw_key
        _stale_fields = CacheStorage._stale_fields
        _artifact_stale_fields = CacheStorage._artifact_stale_fields
        _stale_message = CacheStorage._stale_message
        _warn_stale = CacheStorage._warn_stale
        _validate_snapshot_payload_structure = CacheStorage._validate_snapshot_payload_structure
        _build_day_cache = CacheStorage._build_day_cache
        load = CacheStorage.load

    storage = ReadOnlyCache()
    storage.cache_dir = _ROOT / 'data/nautilus_indicator_cache/btcusdt_precise'
    plan = actor_plan_with_imbalance_warmup(default_actor_plan_metadata(), enabled=False, lookback_days=0)
    context = resolve_nautilus_cache_context(symbol='btcusdt', execution_mode='compat_fixed_slippage', actor_plan=plan)
    uncovered = []
    warmup_by_day = {}
    for day in DataLoader()._date_range(start, end):
        cached = storage.load(CacheKey.from_context(context, date=day))
        if cached is None or is_dead_day(cached.snapshots):
            uncovered.append(day)
        else:
            metadata = cached.metadata
            if 'warmup_days_achieved' in metadata:
                warmup_by_day[day] = {key: metadata.get(key) for key in (
                    'warmup_days_requested', 'warmup_days_achieved', 'warmup_degraded', 'chunk_start_day')}
    first, final = (uncovered[0], uncovered[-1]) if uncovered else (start, end)
    result = {'uncovered_dates': uncovered,
              'build_command': f'python scripts/build_cache_nautilus.py --from {first} --to {final}'}
    if warmup_by_day:
        result['warmup_by_day'] = warmup_by_day
    return result


def _kline_seed_coverage(start):
    """Inspect dated kline files without loading or modifying production data."""
    folder = _ROOT / 'data/btcusdt/klines_1m'
    days = sorted(path.stem for path in folder.glob('*.parquet')
                  if path.is_file() and _civil_day(path.stem) is not None and path.stem < start)
    return {'available_from': days[0] if days else None, 'exists': bool(days)}


def recommend_wfo(brief):
    """Use read-only preflight readers and the longest continuous validated IS segment."""
    from backend_nautilus.campaign import preflight
    from backend_nautilus.campaign.wfo_tf_policy import resolve_wfo_policy
    from backend_nautilus.backtest import cache as cache_module
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    selection = sorted(native_engine_selection())
    plan = cache_module.actor_plan_with_imbalance_warmup(cache_module.default_actor_plan_metadata(), enabled=False, lookback_days=0)
    context = cache_module.resolve_nautilus_cache_context(symbol='btcusdt', execution_mode='compat_fixed_slippage', actor_plan=plan)
    start, end = brief['is_from'], brief['is_to']
    days = list(_days(start, end))
    if not days:
        raise ValueError('invalid IS window')
    agg = _coverage(start, end)
    stale_dates = set()
    stale_count = 0
    owner = threading.get_ident()
    class StaleFilter(logging.Filter):
        def filter(self, record):
            nonlocal stale_count
            message = record.getMessage()
            if record.thread == owner and message.startswith('Stale cache artifact rejected for nautilus_native:'):
                stale_count += 1
                match = re.search(r'date=(\d{4}-\d{2}-\d{2})\b.*stale_fields=\[([^]]*)\]', message)
                if match and "'code_hash'" in match.group(2):
                    stale_dates.add(match.group(1))
                return False
            return True
    logger = logging.getLogger(cache_module.__name__)
    stale_filter = StaleFilter()
    logger.addFilter(stale_filter)
    try:
        cache = _cache(start, end)
    finally:
        logger.removeFilter(stale_filter)
        if stale_count:
            logger.warning('Cribado cache: rejected %d stale artifacts (%d dates with code_hash mismatch)', stale_count, len(stale_dates))
    oi = _oi_coverage(start, end)
    if (not isinstance(agg.get('complete'), bool) or not isinstance(agg.get('missing_days'), list)
            or not isinstance(cache.get('uncovered_dates'), list) or not isinstance(oi, list)):
        raise ValueError('coverage unavailable')
    missing = set(agg['missing_days']) | set(cache['uncovered_dates']) | set(oi)
    available = {day for day, _ in days}
    if not missing <= available or agg['complete'] != (not agg['missing_days']):
        raise ValueError('inconsistent coverage')
    best = current = []
    for day, _ in days:
        if day in missing:
            current = []
        else:
            current = current + [day]
            if len(current) > len(best):
                best = current
    if not best:
        result = resolve_wfo_policy(brief['timeframe'], usable_is_days=0)
    else:
        result = resolve_wfo_policy(brief['timeframe'], is_from=start, is_to=end,
                                    coverage_from=best[0], coverage_to=best[-1])
    result['cribado_engine_selection'] = selection
    result['cribado_code_hash'] = context.code_hash
    result['coverage_gaps'] = {'aggTrades': agg['missing_days'], 'oi': oi,
                               'cribado': cache['uncovered_dates']}
    # ADR-0012 is a recommendation, not an assertion about a cache build.
    # Missing provenance is insufficient evidence, never assumed to be 60 days.
    metadata = cache.get('warmup_by_day', {})
    selected = {day: metadata.get(day) for day in best}
    gaps = []
    for day, entry in selected.items():
        if (not isinstance(entry, dict)
                or type(entry.get('warmup_days_achieved')) is not int
                or entry['warmup_days_achieved'] < 60
                or type(entry.get('warmup_days_requested')) is not int
                or entry['warmup_days_requested'] < entry['warmup_days_achieved']
                or _civil_day(entry.get('chunk_start_day')) is None
                or _civil_day(day) - _civil_day(entry['chunk_start_day']) < entry['warmup_days_achieved']
                or entry.get('warmup_degraded') is not False):
            gaps.append(day)
    klines = _kline_seed_coverage(best[0]) if best else {'available_from': None, 'exists': False}
    result['warmup'] = {
        'required_days_by_leg': {'replay_aggtrades': 0, 'cribado_recommended': 60},
        'available_from_by_source': {'klines_1m': klines['available_from']},
        'replay': {'aggtrades_preroll_days': 0,
                   'kline_seeding': {**klines, 'source': 'data/btcusdt/klines_1m/*.parquet',
                                     'method': 'pre-start 1m OHLCV bars, aggregated for seeded actors; filename presence only'},
                   'note': 'Replay has no aggTrades pre-roll; first-fold indicators depend on kline seeding',
                   'ok': False},
        'cribado': {'recommended_days': 60, 'days': selected, 'gaps': gaps,
                    'ok': bool(best) and not gaps},
        'ok': False, 'gaps': gaps,
    }
    if available and set(cache['uncovered_dates']) == available and stale_dates >= available:
        result['reason'] = ('cribado cache stale for engine selection ' + (','.join(selection) or 'python')
                            + '; set RTB_NATIVE_ENGINE like scripts/start_lab.cmd')
    return result



def _plan(data):
    import yaml
    from backend_nautilus.signals.planning import plan_with_indicator_operands
    from backend_nautilus.signals.strategy_loader import (
        parse_strategy_dict,
        reject_duplicate_evaluation_keys,
    )
    from backend_nautilus.signals.strategy_validator import validate_and_normalize_strategy
    document = yaml.safe_load(data)
    reject_duplicate_evaluation_keys(data, document, source="preflight")
    strategy = parse_strategy_dict(document)
    if strategy is None:
        raise ValueError('empty strategy')
    strategy = validate_and_normalize_strategy(strategy, document, source='preflight')
    return plan_with_indicator_operands([strategy], include_context=False)


def _depth(data):
    plan = _plan(data)
    return bool(plan.depth_actor_trust_tiers or any(ref.module == 'depth' for ref in plan.indicator_refs))


def _oi(data):
    return any(ref.key.lower().startswith('oi_') for ref in _plan(data).indicator_refs)


def _funding():
    return (_ROOT / 'data/btcusdt/funding_rate/funding_rates.json').is_file()


def _days(start, end):
    """Iterate strict Gregorian UTC dates without a clock dependency."""
    first, last = _civil_day(start), _civil_day(end)
    if first is None or last is None:
        raise ValueError('invalid date')
    year, month, day = int(start[:4]), int(start[5:7]), int(start[8:])
    for ordinal in range(first, last + 1):
        yield f'{year:04d}-{month:02d}-{day:02d}', ordinal
        leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
        lengths = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
        day += 1
        if day > lengths[month - 1]:
            day = 1
            month += 1
            if month == 13:
                month = 1
                year += 1


def _funding_coverage(start, end):
    from backend_nautilus.backtest.funding_rates import FUNDING_GRID_MS, load_table
    table = load_table(str(_ROOT / 'data/btcusdt/funding_rate/funding_rates.json'))
    rates = table.rates if table else {}
    epoch = _civil_day('1970-01-01')
    return [f'{day}T{hour:02d}:00Z'
            for day, ordinal in _days(start, end)
            for hour in range(0, 24, FUNDING_GRID_MS // 3_600_000)
            if (ordinal - epoch) * 86_400_000 + hour * 3_600_000 not in rates]


def _oi_details(start, end):
    folder = _ROOT / 'data/btcusdt/oi_history'
    days = {path.stem for path in folder.glob('*.parquet')
            if _civil_day(path.stem) is not None and path.is_file() and path.stem <= end}
    first = min(days) if days else None
    missing = [day for day, _ in _days(start, end) if day not in days]
    return first, missing


def _fidelity(*, clock=jobs._utc_iso):
    """Read the summary without importing the executable or binding a Fresh run."""
    path = os.environ.get('RTB_FIDELITY_GATES_SUMMARY', str(_ROOT / 'fidelity_gates_summary.json'))
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        python = data['python_executable']
        failed = data['failed_gates']
        untested = data.get('untested_gates', [])
        if (not isinstance(python, str) or not python
                or not isinstance(failed, list) or failed
                or not isinstance(untested, list) or untested):
            return False
        normalize = lambda value: os.path.normcase(os.path.realpath(value))
        if normalize(python) != normalize(jobs.resolve_nautilus_python()):
            return False
        generated = jobs.datetime.fromisoformat(data['generated_at_utc'].replace('Z', '+00:00'))
        now = jobs.datetime.fromisoformat(clock().replace('Z', '+00:00'))
        age = (now - generated).total_seconds()
        return (data.get('nautilus_trader_available') is True
                and data.get('gate_status') == 'passed'
                and 0 <= age <= 7 * 86400)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False


def _oi_coverage(start, end):
    from backend_nautilus.backtest.data_coverage import historical_feed_coverage
    return historical_feed_coverage(str(_ROOT / 'data'), 'btcusdt', start, end)['feeds']['oi_history']['missing_dates']


# Fixed public messages avoid leaking provider details, paths or reserved dates.
ADVISORY_MESSAGES = {
    'aggtrades_coverage_is': 'In-sample aggTrades coverage is incomplete or unavailable.',
    'depth_routing': 'Fresh Replay Nautilus is required for depth routing.',
    'oi_window': 'In-sample OI history is incomplete or unavailable.',
    'funding_table': 'Funding coverage is incomplete or unavailable.',
    'smoke_window': 'A short smoke window with zero trades is inconclusive.',
    'oi_history_coverage': 'In-sample OI history is incomplete or unavailable.',
}


def preflight_advisories(report):
    return [dict(id=item['id'], severity='advisory', message=ADVISORY_MESSAGES[item['id']])
            for item in report['items'] if item.get('severity') == 'advisory'
            and item.get('status') in ('fail', 'unknown') and item.get('id') in ADVISORY_MESSAGES]


def run_preflight(db_path_or_store, campaign_id, candidate_id, *, stage=None, providers=None, smoke_from=None, smoke_to=None):
    """Return deterministic JSON-ready readiness evidence, without any writes."""
    if not isinstance(db_path_or_store, CampaignStore):
        with CampaignStore(str(db_path_or_store), read_only=True) as store:
            return run_preflight(store, campaign_id, candidate_id, stage=stage, providers=providers, smoke_from=smoke_from, smoke_to=smoke_to)
    store = db_path_or_store
    candidate = store.get_candidate(candidate_id)
    if candidate is None or candidate['campaign_id'] != campaign_id:
        raise ValueError('campaign candidate not found')
    start, end = store.get_in_sample_window(campaign_id)
    try:
        store.assert_window_is_in_sample(campaign_id=campaign_id, window_from=start, window_to=end)
    except Exception:
        return {'ok': False, 'items': [dict(id='window_integrity', severity='blocking',
                status='fail', detail='in-sample window integrity cannot be established', stage_scope='all')]}
    links = store._link_rows_for_candidate(candidate_id) if hasattr(store, '_link_rows_for_candidate') else [
        row for row in store._all_link_rows() if row['candidate_id'] == candidate_id]
    if len(links) != 1 or links[0]['campaign_id'] != campaign_id:
        raise ValueError('campaign strategy link unavailable')
    config = store._get_strategy_config(links[0]['config_id'])
    if config is None:
        raise ValueError('campaign strategy configuration unavailable')
    version = store.get_strategy_version(config['version_id'])
    if version is None or (candidate['yaml_sha256'] is not None and candidate['yaml_sha256'] != config['version_id']):
        raise ValueError('campaign strategy version unavailable')
    data = version['yaml_bytes']
    stage = stage or _NEXT.get(candidate['state'], 'cribado')
    if stage not in _STAGES:
        raise ValueError('unknown preflight stage')
    supplied = providers or {}
    defaults = {'aggtrades_coverage_is': _coverage, 'cribado_cache_coverage': _cache,
                'depth_routing': _depth, 'oi_window': _oi, 'funding_table': _funding,
                'fidelity_gate_fresh': _fidelity, 'oi_history_coverage': _oi_coverage,
                'oi_details': _oi_details, 'funding_coverage': _funding_coverage}
    items = []

    def item(key, severity, scope, action):
        try:
            status, detail = action(supplied.get(key, defaults[key]))
        except Exception:
            status, detail = 'unknown', 'provider unavailable'
        items.append(dict(id=key, severity=severity, status=status, detail=detail, stage_scope=scope))

    def coverage(fn):
        result = fn(start, end)
        if not isinstance(result['complete'], bool):
            raise ValueError('invalid coverage')
        return ('pass' if result['complete'] else 'fail', f"missing days: {len(result['missing_days'])}")
    item('aggtrades_coverage_is', 'blocking' if stage in _IS_SPAWNING else 'advisory', 'spawning IS stages', coverage)
    items.append(dict(id='aggtrades_coverage_oos', severity='advisory', status='deferred',
                      detail='checked by the OOS gate under the one-look accessor', stage_scope='oos'))
    def cache(fn):
        if stage != 'cribado':
            return 'deferred', 'only required for Cribado'
        result = fn(start, end)
        count = len(result['uncovered_dates'])
        return ('fail' if count else 'pass', f"uncovered days: {count}; build command: {result['build_command']}")
    item('cribado_cache_coverage', 'blocking' if stage == 'cribado' else 'advisory', 'cribado', cache)
    def depth(fn):
        found = fn(data)
        if not isinstance(found, bool):
            raise ValueError('invalid routing')
        return ('fail' if found else 'pass', 'fresh Replay Nautilus required; non-promotable SCREENING-only tier' if found else 'no SCREENING-only routing')
    item('depth_routing', 'blocking' if stage == 'cribado' else 'advisory', 'cribado', depth)
    def oi(fn):
        found = fn(data)
        if not isinstance(found, bool):
            raise ValueError('invalid OI result')
        if not found:
            return 'pass', 'no OI window warning'
        first, missing = supplied.get('oi_details', defaults['oi_details'])(start, end)
        return ('fail' if missing else 'pass',
                f"first covered date: {first or 'none'}; IS OI missing dates: {', '.join(missing) if missing else 'none'}")
    item('oi_window', 'advisory', 'IS', oi)
    def funding(fn):
        found = fn()
        if not isinstance(found, bool):
            raise ValueError('invalid funding result')
        missing = supplied.get('funding_coverage', defaults['funding_coverage'])(start, end)
        return ('fail' if missing or not found else 'pass',
                ('funding table absent; ' if not found else '') +
                f"missing IS funding settlements: {len(missing)}" +
                (f'; range: {missing[0]} to {missing[-1]}' if missing else ''))
    item('funding_table', 'advisory', 'IS', funding)
    if smoke_from is not None or smoke_to is not None:
        if smoke_from is None or smoke_to is None:
            raise ValueError('both smoke dates are required')
        first, last = _civil_day(smoke_from), _civil_day(smoke_to)
        if first is None or last is None or first > last:
            raise ValueError('invalid smoke window')
        store.assert_window_is_in_sample(campaign_id=campaign_id, window_from=smoke_from, window_to=smoke_to)
        short = last - first + 1 < 3
        items.append(dict(id='smoke_window', severity='advisory', status='fail' if short else 'pass',
                          detail='zero trades on a short smoke is inconclusive; use a multi-day window' if short else 'smoke window is at least three days', stage_scope='smoke'))
    def fidelity(fn):
        if stage not in {'replay', 'oos', 'wfo'}:
            return 'deferred', 'only required for Replay, OOS and WFO'
        passed = fn()
        if not isinstance(passed, bool):
            raise ValueError('invalid fidelity status')
        return ('pass' if passed else 'fail', 'fresh fidelity gate passed' if passed else 'run scripts/run_fidelity_gates.py --gate-scope pr')
    item('fidelity_gate_fresh', 'blocking' if stage in {'replay', 'oos', 'wfo'} else 'advisory', 'replay/oos/wfo', fidelity)
    def oi_coverage(fn):
        if stage not in {'replay', 'oos'}:
            return 'deferred', 'only required for Replay and OOS'
        missing = fn(start, end)
        if not isinstance(missing, list):
            raise ValueError('invalid OI coverage')
        return ('fail' if missing else 'pass', f'IS OI missing days: {len(missing)}; OOS deferred')
    item('oi_history_coverage', 'blocking' if stage == 'replay' else 'advisory', 'IS only', oi_coverage)
    return {'ok': not any(i['severity'] == 'blocking' and i['status'] in ('fail', 'unknown') for i in items), 'items': items}
