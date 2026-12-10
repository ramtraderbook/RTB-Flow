from datetime import date

import pandas as pd

from backend_nautilus.live.daily_maintenance import DailyMaintenance
from backend_nautilus.tests.test_live_warm_checkpoint import days
import pytest


def test_order_retry_validation_and_no_overwrite(tmp_path):
    data = tmp_path / 'data'; state = tmp_path / 'state'
    folder = data / 'btcusdt' / 'aggTrades'; folder.mkdir(parents=True)
    state.mkdir()
    (folder / '2026-01-01.parquet').write_bytes(b'existing')
    calls = []; extended = []; checkpoint = {'day': '2026-01-01', 'id': 1}
    async def download(root, day):
        calls.append(day)
        if day == '2026-01-03' and calls.count(day) == 1:
            return
        path = root / 'btcusdt' / 'aggTrades' / (day + '.parquet')
        path.parent.mkdir(parents=True)
        start = int(pd.Timestamp(day, tz='UTC').timestamp() * 1000)
        n = int(day[-2:])
        pd.DataFrame({'timestamp': [start, start + 86399000], 'agg_trade_id': [2*n-2, 2*n-1]}).to_parquet(path)
    def latest(): return checkpoint.copy()
    def extend():
        day = date.fromisoformat(checkpoint['day']).toordinal() + 1
        checkpoint.update(day=date.fromordinal(day).isoformat(), id=checkpoint['id'] + 2)
        extended.append(checkpoint['day'])
        return {'retained': [checkpoint['day']], 'removed': ['older']}
    job = DailyMaintenance(data, state, download=download, latest=latest, extend=extend, today=lambda: date(2026, 1, 5))
    job.run_once()
    assert calls == ['2026-01-02', '2026-01-03']
    assert extended == ['2026-01-02']
    assert job.health()['pending_days'] == ['2026-01-03', '2026-01-04']
    job.run_once()
    assert calls == ['2026-01-02', '2026-01-03', '2026-01-03', '2026-01-04']
    assert extended == ['2026-01-02', '2026-01-03', '2026-01-04']
    assert (folder / '2026-01-01.parquet').read_bytes() == b'existing'
    assert job.health()['checkpoint_day'] == '2026-01-04'
    assert job.health()['retained'] == ['2026-01-04']
    assert job.health()['removed'] == ['older']


@pytest.mark.parametrize('outcome', ['match', 'mismatch', 'unavailable'])
def test_tape_comparison_is_read_only(tmp_path, outcome, caplog):
    from pathlib import Path
    from backend_nautilus.live.tape_recorder import TapeRecorder
    fixture = Path('backend_nautilus/tests/fixtures/data/btcusdt/aggTrades/2026-03-10.parquet')
    data = tmp_path / 'data'
    folder = data / 'btcusdt/aggTrades'
    folder.mkdir(parents=True)
    target = folder / '2026-03-10.parquet'
    frame = pd.read_parquet(fixture).iloc[:10].copy()
    frame.to_parquet(target, index=False)
    before = target.read_bytes()
    tape = TapeRecorder(data / 'btcusdt/aggTrades_tape')
    if outcome != 'unavailable':
        rows = frame.iloc[:3].to_dict('records')
        if outcome == 'mismatch':
            rows[1]['price'] += 1
        for row in rows:
            tape.record(row)
    tape.stop()
    segments = list((data / 'btcusdt/aggTrades_tape').glob('*/*.parquet'))
    original = {p: p.read_bytes() for p in segments}
    job = DailyMaintenance(data, tmp_path / 'state', latest=lambda: {'day': '2026-03-10', 'id': int(frame.agg_trade_id.iloc[-1])},
                           extend=lambda: None, today=lambda: date(2026, 3, 11))
    job.run_once(downloads_only=True)
    result = job.health()['tape_vs_datavision']['2026-03-10']
    assert result['status'] == outcome
    if outcome == 'mismatch':
        assert result['id'] == int(frame.agg_trade_id.iloc[1]) and result['field'] == 'price'
        assert 'mismatch' in caplog.text.lower()
    assert target.read_bytes() == before
    assert {p: p.read_bytes() for p in segments} == original


@pytest.mark.parametrize('case', ['midday', 'mismatch', 'no_tape', 'gap'])
def test_tape_comparison_partial_coverage(tmp_path, case):
    from pathlib import Path
    from backend_nautilus.live.tape_recorder import TapeRecorder

    frame = pd.read_parquet(Path('backend_nautilus/tests/fixtures/data/btcusdt/aggTrades/2026-03-10.parquet')).iloc[:10].copy()
    data = tmp_path / 'data'
    target = data / 'btcusdt/aggTrades/2026-03-10.parquet'
    target.parent.mkdir(parents=True)
    frame.to_parquet(target, index=False)
    before = target.read_bytes()
    recorder = TapeRecorder(data / 'btcusdt/aggTrades_tape', flush_rows=1)
    indexes = [] if case == 'no_tape' else ([3, 4, 6] if case == 'gap' else [3, 4, 5])
    for index in indexes:
        row = frame.iloc[index].to_dict()
        if case == 'mismatch' and index == 4:
            row['price'] += 1
        recorder.record(row)
    recorder.stop()
    segments = list((data / 'btcusdt/aggTrades_tape').glob('*/*.parquet'))
    originals = {path: path.read_bytes() for path in segments}
    job = DailyMaintenance(data, tmp_path / 'state', latest=lambda: {'day': '2026-03-10', 'id': 0},
                           extend=lambda: None, today=lambda: date(2026, 3, 11))
    job.run_once(downloads_only=True)
    result = job.health()['tape_vs_datavision']['2026-03-10']
    count = 0 if case == 'no_tape' else (2 if case in ('mismatch', 'gap') else 3)
    assert result['status'] == ('unavailable' if case == 'no_tape' else 'mismatch' if case == 'mismatch' else 'match')
    assert result['coverage'] == {'first_id': int(frame.agg_trade_id.iloc[3]) if count else None,
                                  'last_id': int(frame.agg_trade_id.iloc[3 + count - 1]) if count else None,
                                  'rows_compared': count, 'dv_rows': 10}
    if case == 'mismatch':
        assert (result['id'], result['field']) == (int(frame.agg_trade_id.iloc[4]), 'price')
    assert target.read_bytes() == before
    assert {path: path.read_bytes() for path in segments} == originals


def test_startup_download_precedes_prepare(monkeypatch):
    from backend_nautilus.live import indicator_node, warm_startup, daily_maintenance
    calls = []
    class Job:
        def __init__(self, *args): pass
        def download_before_startup(self): calls.append('download')
    monkeypatch.setattr(daily_maintenance, 'DailyMaintenance', Job)
    monkeypatch.setattr(indicator_node, 'configure_engine', lambda: [])
    def prepare(*args):
        calls.append('prepare')
        raise ValueError('stop')
    monkeypatch.setattr(warm_startup, 'prepare_warm_state', prepare)
    with pytest.raises(ValueError, match='stop'):
        indicator_node.run('BTCUSDT', 8002, 'INFO')
    assert calls == ['download', 'prepare']


def test_missing_day_rest_fallback_and_limit(days, tmp_path, monkeypatch, caplog):
    from backend_nautilus.live import warm_checkpoint, warm_startup
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    state = tmp_path / 'state'
    warm_checkpoint.bootstrap(days, state, '2026-03-11', warmup_days=1)
    _, manifest = warm_checkpoint.load_latest(state, warm_checkpoint._identity())
    now = int(pd.Timestamp('2026-03-13T00:00:10Z').timestamp() * 1000)
    calls = []
    def fetch(first):
        calls.append(first)
        return [dict(agg_trade_id=first, timestamp=now, price=50000., quantity=.01, is_buyer_maker=False)]
    prepared = warm_startup.prepare_warm_state(state, days, now, fetch, max_lag_ms=0)
    assert calls == [manifest['last_trade_id'] + 1]
    assert prepared.context.last_trade_id == calls[0]
    assert 'Missing 2026-03-12; catching up entire checkpoint gap from REST' in caplog.text
    calls.clear()
    later = int(pd.Timestamp('2026-03-14T12:00:00Z').timestamp() * 1000)
    with pytest.raises(ValueError, match='2026-03-12'):
        warm_startup.prepare_warm_state(state, days, later, fetch, max_lag_ms=0)
    assert not calls


def test_closed_day_uses_utc_not_local_date(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from backend_nautilus.live import daily_maintenance
    instant = datetime(2026, 12, 7, 22, 55, tzinfo=timezone.utc)
    assert (instant + timedelta(hours=3)).date() == date(2026, 12, 8)
    class OffsetClock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return instant
    monkeypatch.setattr(daily_maintenance, 'datetime', OffsetClock)
    calls = []
    async def download(root, day):
        calls.append(day)
    job = DailyMaintenance(tmp_path / 'data', tmp_path / 'state', download=download,
                           latest=lambda: {'day': '2026-12-06', 'id': 1}, extend=lambda: None)
    job.run_once(downloads_only=True)
    assert calls == []
    assert job.health()['pending_days'] == []
    job = DailyMaintenance(tmp_path / 'data', tmp_path / 'state', download=download,
                           latest=lambda: {'day': '2026-12-05', 'id': 1}, extend=lambda: None)
    job.run_once(downloads_only=True)
    assert calls == ['2026-12-06']
    assert job.health()['pending_days'] == ['2026-12-06']


def test_tape_retention_requires_checkpoint_and_data(tmp_path, monkeypatch, caplog):
    data = tmp_path / 'data'
    tape = data / 'btcusdt' / 'aggTrades_tape'
    folder = data / 'btcusdt' / 'aggTrades'
    folder.mkdir(parents=True)
    for day in range(1, 13):
        name = f'2026-01-{day:02d}'
        (tape / name).mkdir(parents=True)
        (tape / name / 'segment').write_bytes(b'tape')
        if day != 2:
            (folder / f'{name}.parquet').write_bytes(b'data')
    job = DailyMaintenance(data, tmp_path / 'state', latest=lambda: {'day': '2026-01-09', 'id': 1},
                           extend=lambda: None, today=lambda: date(2026, 1, 10))
    def compare(day, target):
        if day == '2026-01-03':
            return {'status': 'mismatch', 'id': 1, 'field': 'price'}
        return {'status': 'match'}
    monkeypatch.setattr(job, '_compare_tape', compare)
    job.run_once()
    assert job.health()['tape_removed_days'] == ['2026-01-01', '2026-01-04', '2026-01-05', '2026-01-06', '2026-01-07', '2026-01-08']
    assert sorted(p.name for p in tape.iterdir()) == ['2026-01-02', '2026-01-03', '2026-01-09', '2026-01-10', '2026-01-11', '2026-01-12']
    assert 'mismatch' in caplog.text.lower()


def test_tape_retention_keeps_recent_two_even_if_old(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    tape = data / 'btcusdt' / 'aggTrades_tape'
    folder = data / 'btcusdt' / 'aggTrades'
    folder.mkdir(parents=True)
    for day in range(1, 4):
        name = f'2026-01-{day:02d}'
        (tape / name).mkdir(parents=True)
        (folder / f'{name}.parquet').write_bytes(b'data')
    job = DailyMaintenance(data, tmp_path / 'state', latest=lambda: {'day': '2026-01-09', 'id': 1},
                           today=lambda: date(2026, 1, 10))
    monkeypatch.setattr(job, '_compare_tape', lambda *args: {'status': 'match'})
    job.run_once()
    assert job.health()['tape_removed_days'] == ['2026-01-01']
    assert sorted(p.name for p in tape.iterdir()) == ['2026-01-02', '2026-01-03']


def test_tape_retention_does_not_run_on_maintenance_error(tmp_path):
    tape = tmp_path / 'btcusdt' / 'aggTrades_tape'
    for day in range(1, 4):
        (tape / f'2026-01-{day:02d}').mkdir(parents=True)
    def latest():
        raise ValueError('checkpoint unavailable')
    job = DailyMaintenance(tmp_path, tmp_path / 'state', latest=latest)
    job.run_once()
    assert job.health()['last_error']
    assert job.health()['tape_removed_days'] == []
    assert len(list(tape.iterdir())) == 3


def test_tape_comparison_error_aborts_all_removal(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    tape = data / 'btcusdt' / 'aggTrades_tape'
    folder = data / 'btcusdt' / 'aggTrades'
    folder.mkdir(parents=True)
    for day in range(1, 5):
        name = f'2026-01-{day:02d}'
        (tape / name).mkdir(parents=True)
        (folder / f'{name}.parquet').write_bytes(b'data')
    job = DailyMaintenance(data, tmp_path / 'state', latest=lambda: {'day': '2026-01-09', 'id': 1},
                           today=lambda: date(2026, 1, 10))
    def compare(day, target):
        if day == '2026-01-02':
            raise ValueError('comparison failed')
        return {'status': 'match'}
    monkeypatch.setattr(job, '_compare_tape', compare)
    job.run_once()
    assert job.health()['tape_removed_days'] == []
    assert len(list(tape.iterdir())) == 4


def test_thread_survives_exception(tmp_path):
    import threading
    ready = threading.Event()
    calls = []
    def latest():
        calls.append(1)
        if len(calls) == 1: raise RuntimeError('transient')
        ready.set()
        return {'day': '2026-01-01', 'id': 1}
    job = DailyMaintenance(tmp_path, tmp_path, latest=latest, extend=lambda: None, today=lambda: date(2026, 1, 2), interval=0.01)
    job.start()
    try:
        assert ready.wait(2)
        assert job.thread.is_alive()
    finally:
        job.stop()
        job.thread.join(2)
    assert len(calls) >= 2


def test_invalid_file_and_errors_retry(tmp_path):
    data = tmp_path / 'data'; folder = data / 'btcusdt' / 'aggTrades'; folder.mkdir(parents=True)
    (folder / '2026-01-02.parquet').write_bytes(b'invalid')
    calls = []
    async def download(root, day): calls.append(day)
    job = DailyMaintenance(data, tmp_path / 'state', download=download,
                           latest=lambda: {'day': '2026-01-01', 'id': 1},
                           extend=lambda: calls.append('extend'), today=lambda: date(2026, 1, 3))
    job.run_once()
    assert job.health()['last_error']
    job.run_once()
    assert job.health()['last_error'] and calls == []
    assert (folder / '2026-01-02.parquet').read_bytes() == b'invalid'


def _make_tape_and_dv(tmp_path, dv_frame, tape_rows, *, day='2026-03-10'):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from backend_nautilus.live.tape_recorder import _SCHEMA

    data = tmp_path / 'data'
    target = data / 'btcusdt' / 'aggTrades' / f'{day}.parquet'
    target.parent.mkdir(parents=True, exist_ok=True)
    dv_frame.to_parquet(target, index=False)
    tape_dir = data / 'btcusdt' / 'aggTrades_tape' / day
    tape_dir.mkdir(parents=True, exist_ok=True)
    if tape_rows:
        first_id = int(tape_rows[0]['agg_trade_id'])
        last_id = int(tape_rows[-1]['agg_trade_id'])
        seg = tape_dir / f'seg-{first_id}-{last_id}.parquet'
        pq.write_table(pa.Table.from_pylist(tape_rows, schema=_SCHEMA), seg)
    job = DailyMaintenance(data, tmp_path / 'state', latest=lambda: {'day': day, 'id': 0},
                           extend=lambda: None, today=lambda: date(2026, 3, 11))
    return job, target


def _base_dv_frame(n=5):
    return pd.DataFrame({
        'agg_trade_id': [100 + i for i in range(n)],
        'price': [50000.0 + i for i in range(n)],
        'quantity': [0.1 * (i + 1) for i in range(n)],
        'first_trade_id': [1000 + i for i in range(n)],
        'last_trade_id': [1000 + i for i in range(n)],
        'timestamp': [1773100800000 + i * 1000 for i in range(n)],
        'is_buyer_maker': [bool(i % 2) for i in range(n)],
    })


def test_compare_tape_mismatch_precedence(tmp_path):
    # Case 1: Earlier row beats later row regardless of field order (row 1 is_buyer_maker beats row 2 price and row 3 missing id).
    dv = _base_dv_frame(5)
    tape_rows = dv.to_dict('records')
    tape_rows[1]['is_buyer_maker'] = not tape_rows[1]['is_buyer_maker']
    tape_rows[2]['price'] += 10.0
    dv_missing_3 = dv[dv['agg_trade_id'] != 103].reset_index(drop=True)
    job, target = _make_tape_and_dv(tmp_path / 'c1', dv_missing_3, tape_rows)
    res = job._compare_tape('2026-03-10', target)
    assert res == {
        'status': 'mismatch',
        'id': 101,
        'field': 'is_buyer_maker',
        'coverage': {'first_id': 100, 'last_id': 101, 'rows_compared': 2, 'dv_rows': 4},
    }

    # Case 2: Earlier field beats later field on the same row (quantity beats timestamp on row 1).
    tape_rows2 = dv.to_dict('records')
    tape_rows2[1]['quantity'] += 5.0
    tape_rows2[1]['timestamp'] += 500
    job2, target2 = _make_tape_and_dv(tmp_path / 'c2', dv, tape_rows2)
    res2 = job2._compare_tape('2026-03-10', target2)
    assert res2 == {
        'status': 'mismatch',
        'id': 101,
        'field': 'quantity',
        'coverage': {'first_id': 100, 'last_id': 101, 'rows_compared': 2, 'dv_rows': 5},
    }

    # Case 3: Missing agg_trade_id beats field mismatch (and missing required column) on the same row.
    dv_no_100 = dv[dv['agg_trade_id'] != 100].drop(columns=['price']).reset_index(drop=True)
    tape_rows3 = dv.to_dict('records')
    job3, target3 = _make_tape_and_dv(tmp_path / 'c3', dv_no_100, tape_rows3)
    res3 = job3._compare_tape('2026-03-10', target3)
    assert res3 == {
        'status': 'mismatch',
        'id': 100,
        'field': 'agg_trade_id',
        'coverage': {'first_id': 100, 'last_id': 100, 'rows_compared': 1, 'dv_rows': 4},
    }


def test_compare_tape_missing_columns_and_nan_semantics(tmp_path):
    # Missing optional columns (first_trade_id, last_trade_id) -> match.
    dv = _base_dv_frame(4)
    tape_rows = dv.to_dict('records')
    job_opt, target_opt = _make_tape_and_dv(
        tmp_path / 'opt', dv.drop(columns=['first_trade_id', 'last_trade_id']), tape_rows
    )
    assert job_opt._compare_tape('2026-03-10', target_opt)['status'] == 'match'

    # Missing required column (quantity) -> mismatch at row 0 even if price mismatches at row 2.
    tape_rows_req = dv.to_dict('records')
    tape_rows_req[2]['price'] += 1.0
    job_req, target_req = _make_tape_and_dv(tmp_path / 'req', dv.drop(columns=['quantity']), tape_rows_req)
    res_req = job_req._compare_tape('2026-03-10', target_req)
    assert res_req == {
        'status': 'mismatch',
        'id': 100,
        'field': 'quantity',
        'coverage': {'first_id': 100, 'last_id': 100, 'rows_compared': 1, 'dv_rows': 4},
    }

    # NaN in first_trade_id / last_trade_id is skipped, while non-NaN mismatch is reported.
    dv_nan_opt = dv.copy()
    dv_nan_opt['first_trade_id'] = dv_nan_opt['first_trade_id'].astype(float)
    dv_nan_opt.loc[1, 'first_trade_id'] = float('nan')
    tape_nan_opt = dv.to_dict('records')
    tape_nan_opt[0]['first_trade_id'] = None
    tape_nan_opt[2]['last_trade_id'] = None
    job_nan_opt, target_nan_opt = _make_tape_and_dv(tmp_path / 'nan_opt', dv_nan_opt, tape_nan_opt)
    assert job_nan_opt._compare_tape('2026-03-10', target_nan_opt)['status'] == 'match'

    tape_nan_opt_bad = dv.to_dict('records')
    tape_nan_opt_bad[2]['first_trade_id'] = 9999
    job_bad_opt, target_bad_opt = _make_tape_and_dv(tmp_path / 'bad_opt', dv_nan_opt, tape_nan_opt_bad)
    res_bad_opt = job_bad_opt._compare_tape('2026-03-10', target_bad_opt)
    assert res_bad_opt['status'] == 'mismatch'
    assert (res_bad_opt['id'], res_bad_opt['field']) == (102, 'first_trade_id')

    # NaN in price (even when BOTH tape and Data Vision have NaN) is a mismatch (matches Python nan != nan).
    dv_nan_price = dv.copy()
    dv_nan_price.loc[2, 'price'] = float('nan')
    tape_nan_price = dv.to_dict('records')
    tape_nan_price[2]['price'] = float('nan')
    job_nan_price, target_nan_price = _make_tape_and_dv(tmp_path / 'nan_price', dv_nan_price, tape_nan_price)
    res_nan_price = job_nan_price._compare_tape('2026-03-10', target_nan_price)
    assert res_nan_price == {
        'status': 'mismatch',
        'id': 102,
        'field': 'price',
        'coverage': {'first_id': 100, 'last_id': 102, 'rows_compared': 3, 'dv_rows': 4},
    }


def test_compare_tape_unsorted_and_duplicate_dv_ids(tmp_path):
    dv = _base_dv_frame(5)
    tape_rows = dv.to_dict('records')

    # Unsorted (unique) agg_trade_id matches properly.
    dv_unsorted = dv.iloc[[3, 1, 4, 0, 2]].reset_index(drop=True)
    job_u, target_u = _make_tape_and_dv(tmp_path / 'unsorted', dv_unsorted, tape_rows)
    res_u = job_u._compare_tape('2026-03-10', target_u)
    assert res_u == {
        'status': 'match',
        'coverage': {'first_id': 100, 'last_id': 104, 'rows_compared': 5, 'dv_rows': 5},
    }

    # Duplicate agg_trade_id in Data Vision raises ValueError -> _compare_day returns unavailable.
    dv_dup = pd.concat([dv, dv.iloc[[2]]], ignore_index=True)
    job_d, target_d = _make_tape_and_dv(tmp_path / 'dup', dv_dup, tape_rows)
    with pytest.raises(ValueError, match='Duplicate agg_trade_id'):
        job_d._compare_tape('2026-03-10', target_d)
    day_res = job_d._compare_day('2026-03-10', target_d)
    assert day_res == {
        'status': 'unavailable',
        'coverage': {'first_id': None, 'last_id': None, 'rows_compared': 0, 'dv_rows': None},
    }


def test_comparison_cache_hit_invalidation_and_no_exception_caching(tmp_path, monkeypatch, caplog):
    import os
    import pyarrow as pa
    import pyarrow.parquet as pq
    from backend_nautilus.live.tape_recorder import _SCHEMA

    dv = _base_dv_frame(4)
    tape_rows = dv.iloc[:2].to_dict('records')
    job, target = _make_tape_and_dv(tmp_path / 'cache', dv, tape_rows)

    real_compare = job._compare_tape
    calls = []
    def spy_compare(day, t):
        calls.append(day)
        return real_compare(day, t)
    monkeypatch.setattr(job, '_compare_tape', spy_compare)

    # First pass computes comparison; second pass with unchanged files hits cache.
    job.run_once(downloads_only=True)
    assert calls == ['2026-03-10']
    first_result = job.health()['tape_vs_datavision']['2026-03-10']
    assert first_result['status'] == 'match'
    first_result['coverage']['rows_compared'] = 999  # Mutating returned copy must not affect cache.

    job.run_once(downloads_only=True)
    assert calls == ['2026-03-10']
    assert job.health()['tape_vs_datavision']['2026-03-10']['coverage']['rows_compared'] == 2

    # Modifying target parquet invalidates cache.
    dv_modified = dv.copy()
    dv_modified.loc[1, 'price'] += 5.0
    dv_modified.to_parquet(target, index=False)
    st = target.stat()
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    caplog.clear()
    job.run_once(downloads_only=True)
    assert calls == ['2026-03-10', '2026-03-10']
    assert job.health()['tape_vs_datavision']['2026-03-10']['status'] == 'mismatch'
    assert 'mismatch' in caplog.text.lower()

    # Cached mismatch still logs warning without re-running _compare_tape.
    caplog.clear()
    job.run_once(downloads_only=True)
    assert calls == ['2026-03-10', '2026-03-10']
    assert 'mismatch' in caplog.text.lower()

    # Adding a new tape segment invalidates cache.
    seg2 = job.data_dir / 'btcusdt' / 'aggTrades_tape' / '2026-03-10' / 'seg-102-103.parquet'
    pq.write_table(pa.Table.from_pylist(dv.iloc[2:4].to_dict('records'), schema=_SCHEMA), seg2)
    job.run_once(downloads_only=True)
    assert calls == ['2026-03-10', '2026-03-10', '2026-03-10']

    # Transient exceptions are never cached.
    job_err, target_err = _make_tape_and_dv(tmp_path / 'err', dv, tape_rows)
    err_calls = []
    def flaky_compare(day, t):
        err_calls.append(day)
        if len(err_calls) == 1:
            raise RuntimeError('transient io failure')
        return DailyMaintenance._compare_tape(job_err, day, t)
    monkeypatch.setattr(job_err, '_compare_tape', flaky_compare)
    job_err.run_once(downloads_only=True)
    assert job_err.health()['tape_vs_datavision']['2026-03-10']['status'] == 'unavailable'
    assert job_err.health()['tape_vs_datavision']['2026-03-10']['coverage']['dv_rows'] is None
    job_err.run_once(downloads_only=True)
    assert err_calls == ['2026-03-10', '2026-03-10']
    assert job_err.health()['tape_vs_datavision']['2026-03-10']['status'] == 'match'


def test_extend_in_subprocess_cli_success(days, tmp_path, monkeypatch):
    import threading
    from backend_nautilus.live import warm_checkpoint
    from backend_nautilus.live.daily_maintenance import _extend_in_subprocess

    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    state = tmp_path / 'state'
    warm_checkpoint.bootstrap(days, state, '2026-03-10', warmup_days=1)
    retention = _extend_in_subprocess(days, state, stop_event=threading.Event(), keep=2, poll_interval=0.05)
    assert retention == {'retained': ['2026-03-10', '2026-03-11'], 'removed': []}
    _, manifest = warm_checkpoint.load_latest(state, warm_checkpoint._identity())
    assert manifest['end_day'] == '2026-03-11'


def test_extend_in_subprocess_nonzero_exit_and_stop_termination(tmp_path, monkeypatch):
    import subprocess
    import sys
    import threading
    from backend_nautilus.live import daily_maintenance
    from backend_nautilus.live.daily_maintenance import _extend_in_subprocess

    # Non-zero exit (no checkpoint in empty state_dir) propagates as RuntimeError with stderr tail.
    empty_state = tmp_path / 'empty_state'
    empty_state.mkdir()
    with pytest.raises(RuntimeError, match='exited with code'):
        _extend_in_subprocess(tmp_path, empty_state, stop_event=threading.Event(), poll_interval=0.05)

    # Already-set stop_event aborts immediately without spawning a subprocess.
    already_stopped = threading.Event()
    already_stopped.set()
    with pytest.raises(RuntimeError, match='stop signal'):
        _extend_in_subprocess(tmp_path, empty_state, stop_event=already_stopped)

    # Setting stop_event while child is running terminates the child cleanly,
    # and repo_root is unconditionally prepended (and deduplicated) in PYTHONPATH.
    import os
    import time
    from pathlib import Path
    repo_root = str(Path(daily_maintenance.__file__).resolve().parents[2])
    other_path = str(tmp_path / 'other_site')
    dup_root = repo_root.replace('\\', '/').lower() if os.name == 'nt' else repo_root
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join([other_path, dup_root]))

    spawned = []
    seen_env = []
    seen_kwargs = []
    started = threading.Event()
    real_popen = subprocess.Popen
    def slow_popen(cmd, **kwargs):
        seen_env.append(kwargs.get('env', {}).get('PYTHONPATH', ''))
        seen_kwargs.append(kwargs)
        proc = real_popen([sys.executable, '-c', 'import time; time.sleep(30)'], **kwargs)
        spawned.append(proc)
        started.set()
        return proc
    monkeypatch.setattr(daily_maintenance.subprocess, 'Popen', slow_popen)

    # DailyMaintenance.stop() immediately terminates a tracked active extend subprocess.
    job = DailyMaintenance(tmp_path, empty_state)
    errors = []
    def run_extend():
        try:
            job.extend()
        except Exception as exc:
            errors.append(exc)
    worker = threading.Thread(target=run_extend, daemon=True)
    worker.start()
    assert started.wait(5)
    # Wait briefly for on_proc registration before calling stop().
    deadline = time.monotonic() + 2
    while job._active_proc is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert job._active_proc is spawned[0]
    job.stop()
    assert spawned[0].poll() is not None
    worker.join(5)
    assert not worker.is_alive()
    assert job._active_proc is None
    assert len(errors) == 1 and isinstance(errors[0], RuntimeError) and 'stop signal' in str(errors[0])

    pp_entries = [p for p in seen_env[0].split(os.pathsep) if p]
    assert pp_entries == [repo_root, other_path]
    assert seen_kwargs[0]['stdin'] == subprocess.DEVNULL
    if os.name == 'nt':
        assert seen_kwargs[0]['creationflags'] == getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)


def test_relative_paths_outside_repo_root_and_subprocess_skips_in_process_day(days, tmp_path, monkeypatch):
    import os
    import shutil
    import threading
    from pathlib import Path
    from backend_nautilus.live import warm_checkpoint
    from backend_nautilus.live.daily_maintenance import _extend_in_subprocess

    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    outside_cwd = tmp_path / 'outside_cwd'
    outside_cwd.mkdir()

    # Copy 2-day fixture under outside_cwd with relative directory names.
    shutil.copytree(days, outside_cwd / 'rel_data')
    shutil.copytree(days, outside_cwd / 'rel_data_direct')
    warm_checkpoint.bootstrap(outside_cwd / 'rel_data', outside_cwd / 'rel_state', '2026-03-10', warmup_days=1)
    warm_checkpoint.bootstrap(outside_cwd / 'rel_data_direct', outside_cwd / 'rel_state_direct', '2026-03-10', warmup_days=1)

    monkeypatch.chdir(outside_cwd)

    # Direct _extend_in_subprocess resolves relative paths against parent cwd, not repo_root.
    direct_ret = _extend_in_subprocess('rel_data_direct', 'rel_state_direct', stop_event=threading.Event(), poll_interval=0.05)
    assert direct_ret == {'retained': ['2026-03-10', '2026-03-11'], 'removed': []}
    assert (outside_cwd / 'rel_state_direct' / 'warm_2026-03-11.ckpt').is_file()

    # DailyMaintenance anchors relative paths at __init__ and skips redundant in-process _day() when extend=None.
    job = DailyMaintenance('rel_data', 'rel_state', today=lambda: date(2026, 3, 12))
    assert job._uses_subprocess_extend is True
    assert job.data_dir == Path(os.path.abspath(outside_cwd / 'rel_data'))
    assert job.state_dir == Path(os.path.abspath(outside_cwd / 'rel_state'))

    # Even if cwd changes again later, DailyMaintenance keeps the paths anchored at construction time.
    other_cwd = tmp_path / 'other_cwd'
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    def forbidden_in_process_day(*args, **kwargs):
        raise AssertionError('in-process _day must not run when _uses_subprocess_extend is True')

    monkeypatch.setattr(warm_checkpoint, '_day', forbidden_in_process_day)
    job.run_once()
    health = job.health()
    assert health['last_error'] is None
    assert health['checkpoint_day'] == '2026-03-11'
    assert health['pending_days'] == []
    assert health['retained'] == ['2026-03-10', '2026-03-11']
    assert (outside_cwd / 'rel_state' / 'warm_2026-03-11.ckpt').is_file()

    # Subprocess validation failure still sets last_error without calling in-process _day().
    bad_target = outside_cwd / 'rel_data' / 'btcusdt' / 'aggTrades' / '2026-03-12.parquet'
    bad_target.write_bytes(b'corrupt_parquet')
    job_fail = DailyMaintenance(outside_cwd / 'rel_data', outside_cwd / 'rel_state', today=lambda: date(2026, 3, 13))
    job_fail.run_once()
    fail_health = job_fail.health()
    assert fail_health['last_error'] is not None and 'RuntimeError' in fail_health['last_error']
    assert fail_health['checkpoint_day'] == '2026-03-11'


def test_terminate_process_swallows_timeout_and_oserror(tmp_path):
    import subprocess
    from backend_nautilus.live.daily_maintenance import _terminate_process

    # Case 1: initial wait raises TimeoutExpired, fallback kill raises PermissionError (WinError 5).
    calls = []
    class TimeoutThenPermissionProc:
        def poll(self):
            return None
        def terminate(self):
            calls.append('terminate')
        def wait(self, timeout=None):
            calls.append(('wait', timeout))
            raise subprocess.TimeoutExpired(cmd=['python'], timeout=timeout)
        def kill(self):
            calls.append('kill')
            raise PermissionError(5, 'Access is denied')

    proc1 = TimeoutThenPermissionProc()
    job = DailyMaintenance(tmp_path / 'data', tmp_path / 'state', extend=lambda: None)
    job._active_proc = proc1
    job.stop()
    assert calls == ['terminate', ('wait', 5), 'kill']

    # Case 2: both initial wait and post-kill wait raise TimeoutExpired.
    calls2 = []
    class DoubleTimeoutProc:
        def terminate(self):
            calls2.append('terminate')
        def wait(self, timeout=None):
            calls2.append(('wait', timeout))
            raise subprocess.TimeoutExpired(cmd=['python'], timeout=timeout)
        def kill(self):
            calls2.append('kill')

    _terminate_process(DoubleTimeoutProc())
    assert calls2 == ['terminate', ('wait', 5), 'kill', ('wait', 5)]


def test_extend_in_subprocess_popen_kwargs_windows_and_posix(tmp_path, monkeypatch):
    import json
    import os
    import subprocess
    import types
    from pathlib import Path
    from backend_nautilus.live import daily_maintenance
    from backend_nautilus.live.daily_maintenance import _extend_in_subprocess

    captured = []
    class DummyProc:
        def poll(self):
            return 0

    def fake_popen(cmd, **kwargs):
        captured.append((cmd, kwargs))
        result_idx = cmd.index('--result-file') + 1
        Path(cmd[result_idx]).write_text(json.dumps({'retained': ['2026-03-11'], 'removed': []}), encoding='utf-8')
        return DummyProc()

    monkeypatch.setattr(daily_maintenance.subprocess, 'Popen', fake_popen)

    # Windows branch: stdin=DEVNULL and creationflags=CREATE_NO_WINDOW.
    win_os = types.SimpleNamespace(**{**vars(os), 'name': 'nt'})
    monkeypatch.setattr(daily_maintenance, 'os', win_os)
    res_nt = _extend_in_subprocess(tmp_path / 'data', tmp_path / 'state')
    assert res_nt == {'retained': ['2026-03-11'], 'removed': []}
    assert captured[-1][1]['stdin'] == subprocess.DEVNULL
    assert captured[-1][1]['creationflags'] == getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)

    # POSIX branch: stdin=DEVNULL and no creationflags passed.
    posix_os = types.SimpleNamespace(**{**vars(os), 'name': 'posix'})
    monkeypatch.setattr(daily_maintenance, 'os', posix_os)
    res_posix = _extend_in_subprocess(tmp_path / 'data', tmp_path / 'state')
    assert res_posix == {'retained': ['2026-03-11'], 'removed': []}
    assert captured[-1][1]['stdin'] == subprocess.DEVNULL
    assert 'creationflags' not in captured[-1][1]
