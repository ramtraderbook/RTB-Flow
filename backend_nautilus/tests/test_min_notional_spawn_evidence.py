import hashlib
import json
import multiprocessing
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'pytest.ini').is_file())
FIELD = 'min_notional_rejections'
DAY = '2026-03-10'
NAMES = ('under', 'penny_below', 'exact', 'above')


def _input_cache(cache_dir):
    from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot
    from backend_nautilus.backtest.nautilus_cache_evaluator import _resolve_cache_context

    context = _resolve_cache_context(symbol='btcusdt', execution_mode='compat_fixed_slippage',
                                     imbalance_warmup_enabled=False, imbalance_warmup_lookback_days=0)
    start = int(datetime.fromisoformat(DAY).replace(tzinfo=timezone.utc).timestamp() * 1000)
    snapshots = []
    for i in range(8):
        close = 80_000 + i * 10
        snapshots.append(RegistrySnapshot(timestamp_ms=start + i * 300_000, values={
            'ohlcv_close': close, 'ohlcv_5m_high': close + 2, 'ohlcv_5m_low': close - 2,
            'price_above_vwap_session': i % 2 == 0,
        }, metadata={}))
    CacheStorage(cache_dir).save(DayCache(key=CacheKey.from_context(context, date=DAY),
                                         snapshots=snapshots, total_ticks=8))


def _generator_inputs():
    fixture = ROOT / 'backend_nautilus/tests/fixtures/cribado_parallel_strategies/cribado_parallel_fixture_price_vwap_long.yaml'
    scaffold = yaml.safe_load(fixture.read_text(encoding='utf-8'))
    sizes = [
        {'sizing_mode': 'convergence', 'base_pct': 5, 'per_extra_optional': 0, 'max_pct': 5},
        *[{'sizing_mode': 'fixed_usd', 'fixed_usd_amount': v} for v in (99.99, 100, 150)],
    ]
    return [{'name': name, 'yaml': yaml.safe_dump(dict(scaffold, name=name, position_size=size))}
            for name, size in zip(NAMES, sizes, strict=True)]


@pytest.fixture(scope='module')
def real_batches(tmp_path_factory):
    from backend_nautilus.backtest import nautilus_cache_parallel as parallel
    from backend_nautilus.generator.nautilus_batch_worker import _run
    from backend_nautilus.signals.signal_observations import serialize_entry_signals
    from backend_nautilus.tests.test_nautilus_batch_worker import _read_run, _read_strategies, _setup_test_db

    scratch = tmp_path_factory.mktemp('min_notional_recheck')
    cache = scratch / 'cache'
    _input_cache(cache)
    def fingerprint():
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in cache.iterdir() if p.is_file()}
    before = fingerprint()
    assert before
    seen_spawn_pids = []
    real_pool = multiprocessing.get_context('spawn').Pool
    real_evaluation = parallel.batch_evaluate_parallel
    run_outputs = {}
    def tracked_pool(*args, **kwargs):
        pool = real_pool(*args, **kwargs)
        seen_spawn_pids.extend(p.pid for p in pool._pool)
        return pool
    for n_workers in [1, 2]:
        evaluator_output = {}
        def capture(*args, **kwargs):
            evaluated = real_evaluation(*args, **kwargs)
            for name, (trades, metrics, strategy) in evaluated.items():
                evaluator_output[name] = dict(trades=trades, metrics=metrics, equity=strategy._sim.equity_curve,
                    signals=serialize_entry_signals(strategy, 'a' * 64))
            return evaluated
        path = str(scratch / f'auto_{n_workers}.sqlite')
        _setup_test_db(path, 'probe_auto', _generator_inputs(), {'initial_capital': 1000, 'leverage': 1,
                                                                  'cribado_workers': n_workers})
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(multiprocessing, 'Pool', tracked_pool)
            mp.setattr(parallel, 'batch_evaluate_parallel', capture)
            _run('probe_auto', path, str(cache))
        assert fingerprint() == before
        summary = _read_run(path, 'probe_auto')
        assert summary['status'] == 'completed' and summary['total_tested'] == 4
        rows = {r['strategy_name']: r for r in _read_strategies(path, 'probe_auto')}
        assert tuple(evaluator_output) == NAMES and tuple(rows) == NAMES
        rejections, nested = {}, {}
        for (name, expected), row in zip(zip(NAMES, (0, 0, 4, 4), strict=True), rows.values(), strict=True):
            ev = evaluator_output[name]
            assert len(ev['trades']) == ev['signals']['count'] == ev['metrics']['total_trades'] == row['total_trades'] == expected
            assert bool(ev['metrics']['total_pnl']) == bool(expected)
            row.pop('created_at')
            fit = json.loads(row['fitness_json'])
            row['fitness_json'] = fit
            rejections[name] = fit.pop(FIELD, None)
            nested[name] = fit['screening_evidence'].pop(FIELD, None)
        assert rejections == nested
        canonical_data = json.dumps([evaluator_output, rows], sort_keys=True, default=str)
        run_outputs[n_workers] = (canonical_data.replace(json.dumps(str(cache))[1:-1], '<isolated cache>'), rejections)
        if n_workers == 1:
            assert not seen_spawn_pids
        else:
            assert len(set(seen_spawn_pids)) == 2 and all(pid and pid != os.getpid() for pid in seen_spawn_pids)
    return run_outputs


def test_differential_preserves_trade_and_database_contract(real_batches):
    assert real_batches[1][0] == real_batches[2][0]
@pytest.mark.parametrize('workers', [1, 2], ids=['serial', 'spawn_two'])
def test_persisted_rejections_match_for_real_workers(real_batches, workers):
    assert real_batches[workers][1] == {
        name: {'count': count, 'min_notional_usdt': 100, 'max_attempted_notional_usdt': attempted}
        for name, count, attempted in zip(NAMES, (4, 4, 0, 0), (50, 99.99, None, None), strict=True)
    }
