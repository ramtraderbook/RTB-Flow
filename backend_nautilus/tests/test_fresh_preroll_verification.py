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
        'native_fills': [{'ts_ms': stamp, 'side': 'BUY'}, {'ts_ms': stamp + 1, 'side': 'SELL'}],
        'native_fill_count': 2,
        'entry_signal_observations': {'count': 1, 'observations': [{'timestamp_ms': stamp + 1, 'side': 'LONG'}]},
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


def test_preroll_missing_oi_experimental_result_is_rejected(tmp_path):
    from backend_nautilus.api.fresh_run_artifacts import ArtifactVerificationError, verify_fresh_artifacts
    def missing_oi(metrics, _):
        metrics['result_class'] = 'EXPERIMENTAL'
        metrics['historical_feed_coverage'] = {'feeds': {'oi_history': {'missing_dates': ['2026-09-08']}}}
        metrics['historical_feed_coverage_validation_status'] = 'WARNING'
    run, binding = _completed_preroll(tmp_path, missing_oi)
    with pytest.raises(ArtifactVerificationError, match='fresh result is not VALIDATED'):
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
