"""Dual exit-model campaign gates and WFO command contract."""
import asyncio

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _make_driver, _make_store, _seed_campaign,
    _seed_candidate_at, _seed_post_replay, _write_metrics, _write_wfo, _IS_FROM, _IS_TO,
    _NOW_MS,
)


@pytest.mark.parametrize('stage,state', [('replay', 'CRIBADO_PASSED'), ('wfo', 'REPLAY_PASSED')])
def test_stage_runs_both_exit_models(tmp_path, stage, state):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    if stage == 'wfo':
        _seed_post_replay(store, tmp_path, db, 'camp1', 'cand1', state)
    else:
        _seed_candidate_at(db, 'camp1', 'cand1', state)
    paths = [tmp_path / 'native', tmp_path / 'legacy']
    def output(path):
        def make():
            if stage == 'replay':
                _write_metrics(path, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                                      'result_class': 'VALIDATED', 'total_trades': 20,
                                      'exit_model': 'native_bracket' if path == paths[0] else 'bar_close_heuristic'})
                for name in ('equity', 'trades'):
                    (path / f'{name}.json').write_text('[]', encoding='utf-8')
            else:
                model = 'native_bracket' if path == paths[0] else 'bar_close_heuristic'
                _write_wfo(path, folds=[{'is_window': [_IS_FROM, _IS_FROM],
                                        'oos_window': [_IS_TO, _IS_TO],
                                        'is_metrics': {'exit_model': model},
                                        'oos_metrics': {'exit_model': model}}])
            return str(path), 'done', None
        return make
    jobs = _FakeJobManager([output(path) for path in paths])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(), poll_interval_s=0))
    assert result.verdict == Verdict.PASS
    assert len(jobs.spawn_calls) == 2
    assert '--legacy-bar-exits' not in jobs.spawn_calls[0]['cmd_args']
    assert '--legacy-bar-exits' in jobs.spawn_calls[1]['cmd_args']
    assert result.details['exit_models']['native']['artifact_sha256']
    assert result.details['exit_models']['legacy']['artifact_sha256']


@pytest.mark.parametrize('legacy,reported', [(False, 'bar_close_heuristic'), (True, 'native_bracket'), (True, None)])
def test_fold_rejects_mismatched_exit_model(tmp_path, monkeypatch, legacy, reported):
    import subprocess
    from backend_nautilus.analysis.wfo.contracts import WfoError
    from backend_nautilus.analysis.wfo.fold_runner import run_fold
    from backend_nautilus.tests.test_wfo_runner import (
        _fold_spec, _default_run_fold_kwargs, _write_synthetic_outputs_matching_argv,
    )
    def fake_run(argv, **kwargs):
        _write_synthetic_outputs_matching_argv(argv, extra_metrics={'exit_model': reported})
        return subprocess.CompletedProcess(argv, 0, '', '')
    monkeypatch.setattr('backend_nautilus.analysis.wfo.fold_runner.subprocess.run', fake_run)
    with pytest.raises(WfoError, match='exit_model'):
        run_fold(_fold_spec(), legacy_bar_exits=legacy, **_default_run_fold_kwargs(tmp_path))


def test_fold_passes_legacy_flag_to_both_segments(tmp_path, monkeypatch):
    import subprocess
    from backend_nautilus.analysis.wfo.fold_runner import run_fold
    from backend_nautilus.tests.test_wfo_runner import (
        _fold_spec, _default_run_fold_kwargs, _write_synthetic_outputs_matching_argv,
    )
    calls = []
    def fake_run(argv, **kwargs):
        calls.append(argv)
        _write_synthetic_outputs_matching_argv(argv)
        return subprocess.CompletedProcess(argv, 0, '', '')
    monkeypatch.setattr('backend_nautilus.analysis.wfo.fold_runner.subprocess.run', fake_run)
    run_fold(_fold_spec(), legacy_bar_exits=True, **_default_run_fold_kwargs(tmp_path))
    assert len(calls) == 2
    assert all('--legacy-bar-exits' in argv for argv in calls)
    assert all('--use-nautilus-cache' not in argv for argv in calls)


def test_cribado_keeps_single_cache_spawn(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    path = tmp_path / 'screening'
    def output():
        _write_metrics(path, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                              'result_class': 'SCREENING', 'total_trades': 20})
        return str(path), 'done', None
    jobs = _FakeJobManager([output])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(), poll_interval_s=0))
    assert result.verdict == Verdict.PASS
    assert len(jobs.spawn_calls) == 1
    assert '--use-nautilus-cache' in jobs.spawn_calls[0]['cmd_args']
    assert '--legacy-bar-exits' not in jobs.spawn_calls[0]['cmd_args']


def test_wfo_cli_accepts_legacy_flag():
    from scripts.run_wfo_nautilus import _parse_args
    args = _parse_args(['--strategy', 'example', '--from', _IS_FROM, '--to', _IS_TO,
                        '--legacy-bar-exits', '--workers', '2'])
    assert args.legacy_bar_exits is True
    assert args.workers == 2
