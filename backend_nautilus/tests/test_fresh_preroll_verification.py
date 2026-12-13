"""Launch and durable result checks for bounded Fresh pre-roll."""

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from backend_nautilus.api.fresh_run_artifacts import validate_fresh_launch_binding


@pytest.mark.parametrize(
    "date_from,signal_start,accepted",
    [
        ("2026-09-08", "2026-09-22", True),
        ("2026-09-08", None, False),
        ("2026-09-09", "2026-09-22", False),
        ("2026-09-08", "2026-09-23", False),
        ("2026-09-22", None, True),
    ],
)
def test_launch_window(date_from, signal_start, accepted):
    binding = {
        "date_from": "2026-09-22", "date_to": "2026-09-29",
        "window_semantics": "exclusive_end",
        "economics": {"capital_e8": 50_000_000_000, "leverage": 5,
                      "slippage_rate_ppb": 0, "taker_fee_rate_ppb": 0,
                      "maker_fee_rate_ppb": 0},
        "cache_mode": "none", "execution_mode": "nautilus_trade_fill",
        "planner_mode": "strict",
    }
    kwargs = dict(date_from=date_from, date_to="2026-09-28", signal_start=signal_start,
                  capital=500, leverage=5, slippage_pct=0, fees_pct=0,
                  maker_fees_pct=0, cache_mode="none",
                  execution_mode="nautilus_trade_fill", planner_mode="strict")
    if accepted:
        validate_fresh_launch_binding(binding, **kwargs)
    else:
        with pytest.raises(ValueError):
            validate_fresh_launch_binding(binding, **kwargs)


def test_inclusive_legacy_binding_accepts_preroll():
    binding = {'date_from': '2026-09-22', 'date_to': '2026-09-28',
               'economics': {'capital_e8': 50_000_000_000, 'leverage': 5,
                             'slippage_rate_ppb': 0, 'taker_fee_rate_ppb': 0, 'maker_fee_rate_ppb': 0},
               'cache_mode': 'none', 'execution_mode': 'nautilus_trade_fill', 'planner_mode': 'strict'}
    validate_fresh_launch_binding(binding, date_from='2026-09-08', date_to='2026-09-28',
                                  signal_start='2026-09-22', capital=500, leverage=5,
                                  slippage_pct=0, fees_pct=0, maker_fees_pct=0,
                                  cache_mode='none', execution_mode='nautilus_trade_fill', planner_mode='strict')


def test_preroll_constant_matches_dispatch():
    from backend.generator.milestone_runtime import FRESH_PREROLL_DAYS as dispatch_days
    from backend_nautilus.api.fresh_run_artifacts import FRESH_PREROLL_DAYS

    assert dispatch_days == FRESH_PREROLL_DAYS == 14


def _completed_preroll(tmp_path, mutate=None, checkpoint_mutate=None):
    from backend_nautilus.api.fresh_run_artifacts import (
        append_fresh_daily_checkpoint, bind_fresh_process_identity,
        finalize_fresh_artifacts, prepare_fresh_artifacts,
    )
    start = date(2026, 9, 22)
    binding = {
        'date_from': start.isoformat(), 'date_to': '2026-09-29',
        'window_semantics': 'exclusive_end', 'purpose': 'BOUNDED_EXECUTABILITY_FIDELITY',
        'selector': 'screening-signal-trailing-7d/v1', 'generation_id': 'generation',
        'fidelity_gate_sha256': 'f' * 64,
    }
    run = prepare_fresh_artifacts(
        result_root=tmp_path, nautilus_run_id='naut_preroll', expected_binding=binding,
        yaml_content='name: example\n',
        argv=['python', 'runner', '--from', '2026-09-08', '--to', '2026-09-28', '--signal-start', '2026-09-22'],
        process_identity={'pid': 1, 'started_at_ns': 2},
    )
    binding = json.loads((run / 'request.json').read_text())['expected_binding']
    intervals = [(start + timedelta(days=i - 14), start + timedelta(days=i - 13),
                  {'completed_day_count': i + 1, 'observed_trade_count': 0}) for i in range(21)]
    if checkpoint_mutate:
        checkpoint_mutate(intervals)
    previous = None
    for i, (day, end, progress) in enumerate(intervals):
        checkpoint = append_fresh_daily_checkpoint(
            run, generation_id='generation', day_index=i, interval_from=day.isoformat(),
            interval_to=end.isoformat(), progress=progress, previous_sha256=previous,
        )
        previous = checkpoint['checkpoint_sha256']
    stamp = int(datetime(2026, 9, 22, tzinfo=timezone.utc).timestamp() * 1000)
    metrics = {
        'result_class': 'VALIDATED', 'execution_mode': 'nautilus_trade_fill', 'total_trades': 1,
        'date_from': '2026-09-08', 'date_to': '2026-09-28',
        'signal_start': '2026-09-22', 'preroll_from': '2026-09-08', 'preroll_days': 14,
        'processed_aggtrade_days_utc': [(start + timedelta(days=i)).isoformat() for i in range(-14, 7)],
        'native_fills': [{'ts_ms': stamp + 299999, 'side': 'BUY', 'seq': 1, 'role': 'entry', 'client_order_id': 'entry'},
                         {'ts_ms': stamp + 300001, 'side': 'SELL', 'seq': 2, 'role': 'exit', 'client_order_id': 'exit'}],
        'native_fill_count': 2,
        'entry_signal_observations': {'count': 1, 'observations': [{'timestamp_ms': stamp + 300000, 'side': 'LONG'}]},
    }
    if mutate:
        mutate(metrics, stamp)
    bind_fresh_process_identity(run, pid=1, started_at_ns=2)
    finalize_fresh_artifacts(run, status='done', metrics=metrics,
        fidelity_gate={'status': 'passed', 'sha256': 'f' * 64},
        process_identity={'pid': 1, 'started_at_ns': 2})
    return run, binding


@pytest.mark.parametrize('mutate', [
    lambda rows: rows.__setitem__(slice(None), [(rows[0][0], rows[-1][1], rows[0][2])]),
    lambda rows: rows[0][2].update(observed_trade_count=1),
    lambda rows: rows[13][2].update(observed_trade_count=1),
    lambda rows: rows[0][2].pop('observed_trade_count'),
    lambda rows: rows[0][2].update(observed_trade_count=False),
])
def test_preroll_rejects_rehashed_bad_checkpoints(tmp_path, mutate):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    run, binding = _completed_preroll(tmp_path, checkpoint_mutate=mutate)
    with pytest.raises(ArtifactVerificationError):
        verify_fresh_artifacts(run, binding)


@pytest.mark.parametrize('kind', ['empty', 'wrong_side', 'too_early', 'boundary'])
def test_preroll_rejects_unexplained_first_fill(tmp_path, kind):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    def mutate(metrics, stamp):
        metrics['native_fills'][0]['ts_ms'] = stamp + 1000
        metrics['native_fills'][1]['ts_ms'] = stamp + 1002
        obs = metrics['entry_signal_observations']
        obs['observations'][0]['timestamp_ms'] = stamp + 1001
        if kind == 'empty':
            obs.update(count=0, observations=[])
        elif kind == 'wrong_side':
            obs['observations'][0]['side'] = 'SHORT'
        elif kind == 'too_early':
            metrics['native_fills'][0]['ts_ms'] = stamp + 998
        else:
            metrics['native_fills'][0]['ts_ms'] = stamp
            obs['observations'][0]['timestamp_ms'] = stamp + 1
    run, binding = _completed_preroll(tmp_path, mutate)
    with pytest.raises(ArtifactVerificationError):
        verify_fresh_artifacts(run, binding)


@pytest.mark.parametrize('first_side', ['BUY', 'SELL'])
def test_preroll_rejects_ambiguous_first_fill_ties(tmp_path, first_side):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    def mutate(metrics, stamp):
        other = 'SELL' if first_side == 'BUY' else 'BUY'
        metrics['native_fills'] = [{'ts_ms': stamp + 299999, 'side': first_side, 'seq': 1, 'role': 'entry', 'client_order_id': 'one'},
                                   {'ts_ms': stamp + 299999, 'side': other, 'seq': 2, 'role': 'entry', 'client_order_id': 'two'}]
        metrics['entry_signal_observations']['observations'][0]['side'] = (
            'LONG' if first_side == 'BUY' else 'SHORT')
    run, binding = _completed_preroll(tmp_path, mutate)
    with pytest.raises(ArtifactVerificationError):
        verify_fresh_artifacts(run, binding)


@pytest.mark.parametrize('first_side', ['BUY', 'SELL'])
def test_preroll_rejects_hidden_earlier_fill(tmp_path, first_side):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    def mutate(metrics, stamp):
        other = 'SELL' if first_side == 'BUY' else 'BUY'
        metrics['native_fills'] = [{'ts_ms': stamp + 299999, 'side': first_side, 'seq': 1, 'role': 'entry', 'client_order_id': 'one'},
                                   {'ts_ms': stamp + 299998, 'side': other, 'seq': 2, 'role': 'exit', 'client_order_id': 'two'}]
        metrics['entry_signal_observations']['observations'][0]['side'] = (
            'LONG' if first_side == 'BUY' else 'SHORT')
    run, binding = _completed_preroll(tmp_path, mutate)
    with pytest.raises(ArtifactVerificationError):
        verify_fresh_artifacts(run, binding)


def test_preroll_accepts_same_side_first_fill_tie(tmp_path):
    from backend_nautilus.api.fresh_run_artifacts import verify_fresh_artifacts
    def mutate(metrics, stamp):
        metrics['native_fills'][1].update(ts_ms=stamp + 299999, side='BUY')
    run, binding = _completed_preroll(tmp_path, mutate)
    assert verify_fresh_artifacts(run, binding)['accepted'] is True


def test_preroll_rejects_non_bar_projection(tmp_path):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    def mutate(metrics, stamp):
        metrics['native_fills'][0]['ts_ms'] = stamp + 999
        metrics['entry_signal_observations']['observations'][0]['timestamp_ms'] = stamp + 1000
    run, binding = _completed_preroll(tmp_path, mutate)
    with pytest.raises(ArtifactVerificationError):
        verify_fresh_artifacts(run, binding)


def test_preroll_missing_oi_experimental_result_is_rejected(tmp_path):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    def missing_oi(metrics, _):
        metrics['result_class'] = 'EXPERIMENTAL'
        metrics['historical_feed_coverage'] = {'feeds': {'oi_history': {'missing_dates': ['2026-09-08']}}}
        metrics['historical_feed_coverage_validation_status'] = 'WARNING'
    run, binding = _completed_preroll(tmp_path, missing_oi)
    with pytest.raises(ArtifactVerificationError, match='fresh result is not VALIDATED'):
        verify_fresh_artifacts(run, binding)


def test_preroll_accepts_ordered_entry_exit_tie(tmp_path):
    from backend_nautilus.api.fresh_run_artifacts import verify_fresh_artifacts
    def mutate(metrics, stamp):
        metrics['native_fills'] = [
            {'ts_ms': stamp + 299999, 'side': side, 'seq': seq,
             'role': role, 'client_order_id': order_id}
            for seq, (side, role, order_id) in enumerate([
                ('BUY', 'entry', 'entry-1'), ('BUY', 'entry', 'entry-1'),
                ('SELL', 'exit', 'exit-1'), ('SELL', 'exit', 'exit-1'),
            ], 1)
        ]
        metrics['native_fill_count'] = 4
    run, binding = _completed_preroll(tmp_path, mutate)
    assert verify_fresh_artifacts(run, binding)['accepted'] is True


@pytest.mark.parametrize('field', ['seq', 'role', 'client_order_id'])
def test_preroll_rejects_missing_fill_provenance(tmp_path, field):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    run, binding = _completed_preroll(tmp_path, lambda m, _: m['native_fills'][0].pop(field))
    with pytest.raises(ArtifactVerificationError):
        verify_fresh_artifacts(run, binding)


@pytest.mark.parametrize('kind', ['exit_first', 'duplicate_seq', 'reordered'])
def test_preroll_rejects_invalid_fill_order(tmp_path, kind):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    def mutate(metrics, _):
        fills = metrics['native_fills']
        if kind == 'exit_first':
            fills[0]['role'] = 'exit'
        elif kind == 'duplicate_seq':
            fills[1]['seq'] = fills[0]['seq']
        else:
            fills[0]['ts_ms'] = fills[1]['ts_ms']
            fills.reverse()
    run, binding = _completed_preroll(tmp_path, mutate)
    with pytest.raises(ArtifactVerificationError):
        verify_fresh_artifacts(run, binding)


def test_preroll_receipt_binds_metadata(tmp_path):
    from backend_nautilus.api.fresh_run_artifacts import verify_fresh_artifacts
    run, binding = _completed_preroll(tmp_path)
    receipt = verify_fresh_artifacts(run, binding)
    assert receipt['accepted'] is True
    assert receipt['preroll'] == {'signal_start': '2026-09-22', 'preroll_from': '2026-09-08', 'preroll_days': 14}


@pytest.mark.parametrize('mutate', [
    lambda m, t: m.pop('signal_start'),
    lambda m, t: m.update(signal_start='2026-09-23'),
    lambda m, t: m.update(preroll_from='2026-09-09'),
    lambda m, t: m.update(preroll_days=13),
    lambda m, t: m['processed_aggtrade_days_utc'].pop(0),
    lambda m, t: m['processed_aggtrade_days_utc'].reverse(),
    lambda m, t: m.pop('native_fills'),
    lambda m, t: m.pop('native_fill_count'),
    lambda m, t: m.update(native_fill_count=3),
    lambda m, t: m['native_fills'][0].update(ts_ms=t-1),
    lambda m, t: m['native_fills'].reverse(),
    lambda m, t: m['native_fills'][0].update(side='LONG'),
    lambda m, t: m['entry_signal_observations']['observations'][0].update(timestamp_ms=t-1),
    lambda m, t: m['entry_signal_observations']['observations'][0].update(timestamp_ms=t),
    lambda m, t: m.pop('entry_signal_observations'),
])
def test_preroll_rejects_bad_evidence(tmp_path, mutate):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    run, binding = _completed_preroll(tmp_path, mutate)
    with pytest.raises(ArtifactVerificationError):
        verify_fresh_artifacts(run, binding)


@pytest.mark.parametrize('mutate', [
    lambda m, t: m.update(native_fills=[], native_fill_count=0),
    lambda m, t: m.update(total_trades=3),
    lambda m, t: [f.update(ts_ms=t + 7 * 86400000) for f in m['native_fills']],
    lambda m, t: m['entry_signal_observations']['observations'][0].update(timestamp_ms=t + 7 * 86400000),
])
def test_preroll_rejects_missing_or_out_of_window_execution(tmp_path, mutate):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    run, binding = _completed_preroll(tmp_path, mutate)
    with pytest.raises(ArtifactVerificationError):
        verify_fresh_artifacts(run, binding)
