"""Public commands for the BTC combo live logger."""
from __future__ import annotations

from datetime import date, timedelta
import math
import json
from pathlib import Path
import sys

from .chain import StateLock, append_record, load_chain, verify_chain
from .engine import (
    _reconstruct_admission, _write_heartbeat, git_sha, init_locked,
    run_locked, signal_code_hash,
)
from .evaluation import build_portfolio_ledger, evaluate_s8, \
    select_contributing_trades
from .history import HistoryState
from .models import (
    COMPONENT_IDS, DEFAULT_STATE_DIR, LiveConfig, LockError, ChainError,
    TornRecordError, HistoryError, TailIntegrityError, S8_MIN_DAYS,
    S8_MIN_TRADES, HEALTH_MAX_AGE_MS,
)
from .sources import SystemClock, UrllibTransport
from .timeutil import (
    MINUTES, abs_minutes_to_ms, abs_to_iso, ms_to_abs_minutes, ms_to_iso,
)


def _record_error(state_dir: Path, command: str, exc: BaseException,
                  clock) -> None:
    state_dir = Path(state_dir)
    path = state_dir / 'records.jsonl'
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
    chain = load_chain(path)
    if not chain.valid:
        return
    now_ms = int(clock.now_ms())
    try:
        append_record(path, {
            'record_type': 'error',
            'command': command,
            'recorded_at_ms': now_ms,
            'recorded_at': ms_to_iso(now_ms),
            'error_type': type(exc).__name__,
            'message': str(exc),
            'git_sha': git_sha(),
            'signal_code_hash': signal_code_hash(),
        })
    except Exception:
        pass


def init_command(paths, state_dir: Path = DEFAULT_STATE_DIR, *,
                 config: LiveConfig | None = None, clock=None,
                 transport=None) -> int:
    config = config or LiveConfig()
    clock = clock or SystemClock()
    transport = transport or UrllibTransport()
    state_dir = Path(state_dir)
    try:
        with StateLock(state_dir):
            return init_locked(paths, state_dir, config, clock, transport)
    except Exception as exc:
        if not isinstance(exc, LockError):
            _record_error(state_dir, 'init', exc, clock)
        print(f'combo_live init: error: {exc}', file=sys.stderr)
        return 2


def run_command(state_dir: Path = DEFAULT_STATE_DIR, *,
                config: LiveConfig | None = None, clock=None,
                transport=None) -> int:
    config = config or LiveConfig()
    clock = clock or SystemClock()
    transport = transport or UrllibTransport()
    state_dir = Path(state_dir)
    try:
        with StateLock(state_dir):
            return run_locked(state_dir, config, clock, transport)
    except Exception as exc:
        if isinstance(exc, TailIntegrityError):
            try:
                with StateLock(state_dir):
                    chain = load_chain(state_dir / 'records.jsonl')
                    _write_heartbeat(state_dir, clock, chain.records, 2,
                                     str(exc))
            except Exception:
                pass
        elif not isinstance(exc, LockError):
            try:
                with StateLock(state_dir):
                    _record_error(state_dir, 'run', exc, clock)
                    chain = load_chain(state_dir / 'records.jsonl')
                    _write_heartbeat(state_dir, clock, chain.records, 2,
                                     str(exc))
            except Exception:
                pass
        print(f'combo_live run: error: {exc}', file=sys.stderr)
        return 2


def _verify_state_issues(state_dir: Path) -> list[str]:
    chain = load_chain(state_dir / 'records.jsonl')
    issues = list(chain.issues)
    history_path = state_dir / 'history.json'
    if history_path.is_file():
        try:
            payload = json.loads(history_path.read_text(encoding='utf-8'))
            if not isinstance(payload, dict):
                raise ValueError('history is not an object')
        except Exception as exc:
            issues.append(f'history unreadable: {exc}')
            return issues
        stored_seq = payload.get('last_record_seq')
        stored_hash = payload.get('last_record_hash')
        if stored_seq is not None:
            actual_seq = len(chain.records)
            actual_hash = (chain.records[-1]['hash']
                           if chain.records else '0' * 64)
            if actual_seq < int(stored_seq) or (
                    actual_seq == int(stored_seq)
                    and stored_hash is not None
                    and actual_hash != stored_hash):
                issues.append(
                    f'records tail removed/mismatch: history seq='
                    f'{stored_seq} chain seq={actual_seq}')
    return issues


def verify_command(state_dir: Path = DEFAULT_STATE_DIR) -> int:
    state_dir = Path(state_dir)
    issues = _verify_state_issues(state_dir)
    if not issues:
        chain = load_chain(state_dir / 'records.jsonl')
        print(f'verify: OK records={len(chain.records)}')
        return 0
    for issue in issues:
        print(f'verify: FAIL {issue}')
    return 2


def _source_invalid(record: dict) -> bool:
    if record.get('valid') is not False:
        return False
    reason = str(record.get('validity_reason')
                 or record.get('reason') or '')
    return (reason.startswith(('input_unavailable:', 'input_invalid:',
                               'rate_limited:'))
            or reason == 'latest_hour_unpublished')


def health_command(state_dir: Path = DEFAULT_STATE_DIR, *, clock=None) -> int:
    state_dir = Path(state_dir)
    clock = clock or SystemClock()
    now_ms = int(clock.now_ms())

    def fail(reason: str) -> int:
        print(f'health: FAIL {reason}')
        return 3

    chain = load_chain(state_dir / 'records.jsonl')
    if not chain.valid:
        issue = chain.issues[0] if chain.issues else 'invalid chain'
        return fail(f'chain invalid: {issue}')
    try:
        history = HistoryState.load(state_dir)
    except Exception as exc:
        return fail(f'history unreadable: {exc}')
    history_path = state_dir / 'history.json'
    try:
        payload = json.loads(history_path.read_text(encoding='utf-8'))
        stored_seq = payload.get('last_record_seq')
        stored_hash = payload.get('last_record_hash')
        if stored_seq is not None:
            actual_seq = len(chain.records)
            actual_hash = (chain.records[-1]['hash']
                           if chain.records else '0' * 64)
            if actual_seq < int(stored_seq) or (
                    actual_seq == int(stored_seq)
                    and stored_hash is not None
                    and actual_hash != stored_hash):
                return fail('records tail removed/mismatch')
    except Exception as exc:
        return fail(f'history unreadable: {exc}')
    on_time = [
        r for r in chain.records
        if r.get('record_type') == 'decision' and r.get('late') is False
    ]
    if not on_time:
        return fail('no on-time decision recorded')
    last_T = max(int(r['T_abs']) for r in on_time)
    age_ms = now_ms - abs_minutes_to_ms(last_T)
    if age_ms < 0 or age_ms >= HEALTH_MAX_AGE_MS:
        return fail(
            f'last on-time decision too old: age={age_ms / 3_600_000:.2f}h '
            f'(limit {HEALTH_MAX_AGE_MS / 3_600_000:.0f}h)')
    now_abs = ms_to_abs_minutes(now_ms)
    for comp in COMPONENT_IDS:
        recs = sorted(
            [r for r in on_time if str(r.get('component')) == comp
             and r.get('validity_reason') != 'not_decision_slot'
             and r.get('reason') != 'not_decision_slot'],
            key=lambda r: int(r.get('T_abs', 0)))
        if not recs:
            continue
        if comp == 'C1':
            recent = recs[-2:]
        else:
            recent = [r for r in recs
                      if int(r.get('T_abs', 0)) >= now_abs - MINUTES]
        if recent and all(_source_invalid(r) for r in recent):
            return fail(
                f'component {comp} invalid for a source reason in all of '
                'its on-time decisions of the last 24h')
    print(f'health: OK last_on_time_T={abs_to_iso(last_T)} '
          f'age_s={age_ms / 1000:.1f}')
    return 0


def _freshness_text(stamp_ms: int | None, now_ms: int) -> str:
    if stamp_ms is None:
        return 'missing'
    age_ms = max(0, int(now_ms) - int(stamp_ms))
    if age_ms < 60_000:
        return f'{ms_to_iso(stamp_ms)} (age {age_ms/1000:.1f}s)'
    if age_ms < 3_600_000:
        return f'{ms_to_iso(stamp_ms)} (age {age_ms/60_000:.1f}m)'
    return f'{ms_to_iso(stamp_ms)} (age {age_ms/3_600_000:.1f}h)'


def status_command(state_dir: Path = DEFAULT_STATE_DIR, *, clock=None) -> int:
    state_dir = Path(state_dir)
    clock = clock or SystemClock()
    now_ms = int(clock.now_ms())
    chain = load_chain(state_dir / 'records.jsonl')
    records = chain.records
    decisions = [r for r in records if r.get('record_type') == 'decision']
    on_time = [r for r in decisions if r.get('late') is False]
    late = [r for r in decisions if r.get('late') is True]
    entries = [r for r in records if r.get('record_type') == 'entry']
    exits = [r for r in records if r.get('record_type') == 'exit']
    errors = [r for r in records if r.get('record_type') == 'error']
    if chain.records:
        last_ms = max(int(r.get('recorded_at_ms') or 0)
                      for r in chain.records)
        last_run = ms_to_iso(last_ms)
    else:
        last_run = 'never'
    print(f'last_run: {last_run}')
    print(f'chain: records={len(records)} valid={str(chain.valid).lower()} '
          f'torn={str(chain.torn).lower()}')
    if chain.issues:
        for issue in chain.issues:
            print(f'chain_issue: {issue}')
    print(f'decisions: total={len(decisions)} on_time={len(on_time)} '
          f'late={len(late)} missed_timestamps='
          f'{len({int(r["T_abs"]) for r in late}) if late else 0}')
    by_comp = {comp: sum(1 for r in on_time
                         if r.get('component') == comp
                         and r.get('admitted') is True)
               for comp in COMPONENT_IDS}
    print('admitted_component_trades: '
          + ' '.join(f'{k}={by_comp[k]}' for k in COMPONENT_IDS))
    print(f'records_counts: entries={len(entries)} exits={len(exits)} '
          f'errors={len(errors)}')
    last_valid_parts = []
    for comp in COMPONENT_IDS:
        valid_recs = [r for r in on_time
                      if str(r.get('component')) == comp
                      and r.get('valid') is True]
        if valid_recs:
            latest_valid = max(valid_recs,
                               key=lambda r: int(r.get('T_abs', 0)))
            label = abs_to_iso(int(latest_valid['T_abs']))
        else:
            label = 'none'
        last_valid_parts.append(f'{comp}={label}')
    print('last_valid_decisions: ' + ' '.join(last_valid_parts))
    exit_keys = {(str(r.get('component')), int(r.get('T_abs')))
                 for r in exits}
    open_positions = [
        r for r in entries
        if (str(r.get('component')), int(r.get('T_abs'))) not in exit_keys
    ]
    open_positions.sort(key=lambda r: (int(r.get('entry_abs', 0)),
                                       str(r.get('component'))))
    print(f'open_virtual_positions: count={len(open_positions)}')
    for r in open_positions:
        comp = str(r.get('component'))
        side = int(r.get('side') or 0)
        entry_abs = int(r.get('entry_abs') or 0)
        hold = 720 if comp == 'C1' else 1440
        print(f'  open {comp} side={side:+d} weight={side/4:+.2f} '
              f'T={abs_to_iso(int(r.get("T_abs")))} '
              f'entry={abs_to_iso(entry_abs)} '
              f'scheduled_exit={abs_to_iso(entry_abs + hold)} '
              f'entry_price={r.get("entry_price")}')
    history = None
    history_error = None
    try:
        history = HistoryState.load(state_dir)
    except Exception as exc:
        history_error = str(exc)
    if history_error is not None:
        print(f'history: unreadable ({history_error})')
    if history is not None:
        def latest(mapping):
            return max(mapping) if mapping else None
        print('data_freshness: '
              f'funding={_freshness_text(latest(history.funding_rates), now_ms)} '
              f'metrics={_freshness_text(history.metrics_through_ms, now_ms)} '
              f'spot={_freshness_text(history.spot_through_ms, now_ms)} '
              f'coinbase={_freshness_text(history.coinbase_through_ms, now_ms)} '
              f'klines={_freshness_text(history.kline_through_ms, now_ms)}')
        if history.funding_skipped:
            last = history.funding_skipped[-1]
            print(f'funding_skipped_rows: {len(history.funding_skipped)} '
                  f'last={last.get("reason")} raw_stamp_ms='
                  f'{last.get("raw_stamp_ms")}')
        if history.gaps:
            for source, gaps in sorted(history.gaps.items()):
                spans = ','.join(
                    f'{abs_to_iso(ms_to_abs_minutes(a))}..'
                    f'{abs_to_iso(ms_to_abs_minutes(b))}'
                    for a, b in gaps)
                print(f'data_gap_{source}: {spans}')
    # S8 progress without computing any performance.
    start_date = None
    if on_time:
        first_T = min(int(r['T_abs']) for r in on_time)
        start_date = date.fromordinal(first_T // MINUTES)
    now_date = date.fromordinal(ms_to_abs_minutes(now_ms) // MINUTES)
    elapsed_days = max(0, (now_date - start_date).days) \
        if start_date is not None else 0
    contributing = select_contributing_trades(records)
    trades_logged = len(contributing)
    days_left = max(0, S8_MIN_DAYS - elapsed_days)
    trades_left = max(0, S8_MIN_TRADES - trades_logged)
    print(f's8_progress: elapsed_days={elapsed_days} days_left={days_left} '
          f'trades_logged={trades_logged} trades_left={trades_left} '
          f'eligible={str(elapsed_days >= S8_MIN_DAYS and trades_logged >= S8_MIN_TRADES).lower()}')
    return 0


def evaluate_command(state_dir: Path = DEFAULT_STATE_DIR, *, clock=None,
                     descriptive: bool = False, draws: int = 10_000,
                     seed: int = 12_345) -> int:
    state_dir = Path(state_dir)
    clock = clock or SystemClock()
    chain = load_chain(state_dir / 'records.jsonl')
    if not chain.valid:
        for issue in chain.issues:
            print(f'evaluate: error: {issue}', file=sys.stderr)
        return 2
    records = chain.records
    now_ms = int(clock.now_ms())
    on_time = [r for r in records
               if r.get('record_type') == 'decision'
               and r.get('late') is False]
    start_date = None
    if on_time:
        start_date = date.fromordinal(
            min(int(r['T_abs']) for r in on_time) // MINUTES)
    now_date = date.fromordinal(ms_to_abs_minutes(now_ms) // MINUTES)
    elapsed = max(0, (now_date - start_date).days) \
        if start_date is not None else 0
    trading_trades = len(select_contributing_trades(records))
    eligible = elapsed >= S8_MIN_DAYS and trading_trades >= S8_MIN_TRADES
    if not eligible and not descriptive:
        print(f'evaluate: refused before S8 thresholds '
              f'(calendar_days={elapsed}/{S8_MIN_DAYS}, '
              f'component_trades={trading_trades}/{S8_MIN_TRADES})')
        return 2
    history = None
    try:
        history = HistoryState.load(state_dir)
    except Exception:
        pass
    daily_marks = history.daily_marks if history is not None else {}
    try:
        result = evaluate_s8(records, daily_marks, now_ms, draws=draws,
                             seed=seed)
    except Exception as exc:
        print(f'evaluate: error: {exc}', file=sys.stderr)
        return 2
    if descriptive:
        print('evaluate: DESCRIPTIVE ONLY - not usable for decisions')
    else:
        print('evaluate: S8 live evidence rule')
    print(f"start_date: {result['start_date']} now_date: {result['now_date']}")
    print(f"calendar_days: {result['calendar_days']}/{S8_MIN_DAYS} "
          f"days_left: {result['days_left']}")
    print(f"component_trades_logged: {result['trades_logged']}/"
          f"{S8_MIN_TRADES} trades_left: {result['trades_left']}")
    print(f"eligible: {str(result['eligible']).lower()}")
    ann = result['annualized_return_bps']
    pval = result['bootstrap_p']
    print(f"annualized_return_bps: {ann}")
    print(f"cost_bps: {result['cost_bps']}")
    print(f"cost_with_full_round_trips: "
          f"{result['cost_with_full_round_trips']}")
    print(f"block_bootstrap_p: {pval} (blocks={result['block_days']}d "
          f"draws={result['draws']} seed={result['seed']})")
    if not descriptive and result['eligible']:
        print(f"success: {str(bool(result['success'])).lower()}")
    return 0


__all__ = [
    'evaluate_command', 'health_command', 'init_command', 'run_command',
    'status_command', 'verify_command',
]
