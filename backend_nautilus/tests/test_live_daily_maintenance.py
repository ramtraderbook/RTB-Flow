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
