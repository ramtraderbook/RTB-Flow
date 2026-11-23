"""WFO replay timeout tuning: optional, timeout-only, argv unchanged when unset."""
import asyncio

import pytest

from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _make_driver, _make_store, _seed_campaign, _seed_candidate_at,
)


def _spawn(tmp_path, **kwargs):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'REPLAY_PASSED')
    out = tmp_path / 'wfo.json'
    jobs = _FakeJobManager([lambda: (out.write_text('{}'), (out, 'done', None))[1]])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    asyncio.run(driver._spawn_wfo(date_from='2026-01-01', date_to='2026-01-31', poll_interval_s=0, **kwargs))
    return jobs.spawn_calls[0]['cmd_args']


def test_wfo_argv_unchanged_without_timeout_flags(tmp_path):
    argv = _spawn(tmp_path)
    assert argv == ['--strategy', 'momentum_long', '--strategies-dir', str(tmp_path / 'strategies'),
                    '--from', '2026-01-01', '--to', '2026-01-31']


def test_wfo_timeout_flags_are_forwarded(tmp_path):
    argv = _spawn(tmp_path, seconds_per_day=400.0, fixed_overhead_s=2400.0)
    assert argv[-4:] == ['--seconds-per-day', '400.0', '--fixed-overhead-s', '2400.0']


@pytest.mark.parametrize('value', ['0', '-5', 'inf', 'nan'])
def test_cli_rejects_non_positive_timeout_values(value):
    from scripts.run_campaign import _positive_float
    import argparse
    with pytest.raises((argparse.ArgumentTypeError, ValueError)):
        _positive_float(value)
