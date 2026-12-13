"""Offline rolling checkpoint tests; fixture copies add a synthetic last-minute trade."""
from pathlib import Path
import io
import math
import pickle
import struct
from collections import defaultdict, deque
import pandas as pd
import pytest

from backend_nautilus.tests.test_live_warm_state import SLOTS


@pytest.fixture
def days(tmp_path):
    root = tmp_path / 'data'
    dest = root / 'btcusdt' / 'aggTrades'
    dest.mkdir(parents=True)
    source = Path(__file__).parent / 'fixtures/data/btcusdt/aggTrades/2026-03-10.parquet'
    original = pd.read_parquet(source).iloc[:100].copy()
    # The committed fixture is a partial day. Add a synthetic final-minute trade
    # with the next ID, same price and small quantity; no network or real data.
    tail = original.iloc[[-1]].copy()
    tail['timestamp'] = int(pd.Timestamp('2026-03-10T23:59:30Z').timestamp() * 1000)
    tail['agg_trade_id'] = int(original.agg_trade_id.iloc[-1]) + 1
    tail['quantity'] = 0.001
    original = pd.concat([original, tail], ignore_index=True)
    for i, day in enumerate(('2026-03-10', '2026-03-11')):
        frame = original.copy()
        frame['timestamp'] += i * 86400000
        frame['agg_trade_id'] += i * len(original)
        frame.to_parquet(dest / f'{day}.parquet', index=False)
    return root


def semantic_difference(a, b, path='root', seen=None):
    """Compare all captured state recursively, including native serialized state."""
    if seen is None:
        seen = {}
    if type(a) is not type(b):
        return f'{path}: types {type(a)} != {type(b)}'
    pair = (id(a), id(b))
    if pair in seen:
        return None
    seen[pair] = (a, b)  # Keep decoded temporary states alive; ids must not be reused.
    if isinstance(a, float):
        return None if (math.isnan(a) and math.isnan(b)) or struct.pack('>d', a) == struct.pack('>d', b) else f'{path}: {a!r} != {b!r}'
    if isinstance(a, (str, bytes, int, bool, type(None))):
        return None if a == b else f'{path}: {a!r} != {b!r}'
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return f'{path}: keys differ'
        if isinstance(a, defaultdict):
            if (a.default_factory is None) != (b.default_factory is None):
                return f'{path}: default factory differs'
            if a.default_factory is not None:
                diff = semantic_difference(a.default_factory(), b.default_factory(), path + '.default', seen)
                if diff:
                    return diff
        for key in a:
            diff = semantic_difference(a[key], b[key], f'{path}[{key!r}]', seen)
            if diff:
                return diff
        return None
    if isinstance(a, (list, tuple, deque)):
        if len(a) != len(b):
            return f'{path}: length {len(a)} != {len(b)}'
        for i, (left, right) in enumerate(zip(a, b)):
            diff = semantic_difference(left, right, f'{path}[{i}]', seen)
            if diff:
                return diff
        return None
    if type(a).__name__ == 'IndicatorEngine':
        return semantic_difference(pickle.loads(a.__getstate__()), pickle.loads(b.__getstate__()), path + '.__getstate__', seen)
    if hasattr(a, '__dict__'):
        return semantic_difference(vars(a), vars(b), path + '.__dict__', seen)
    try:
        ra, rb = a.__reduce__(), b.__reduce__()
        if isinstance(ra, tuple) and len(ra) >= 3 and ra[2] is not None:
            return semantic_difference(ra[1:], rb[1:], path + '.__reduce__', seen)
        state_a, state_b = a.__getstate__(), b.__getstate__()
        if state_a is not None or state_b is not None:
            return semantic_difference(state_a, state_b, path + '.__getstate__', seen)
    except (TypeError, AttributeError):
        pass
    from backend_nautilus.tests.test_live_warm_state import difference
    return difference(a, b, path)


@pytest.mark.parametrize('lane', ['python', 'native'])
def test_bootstrap_extend_and_context(days, tmp_path, monkeypatch, lane):
    if lane == 'python':
        monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    else:
        monkeypatch.delenv('RTB_INDICATOR_NODE_ENGINE', raising=False)
        monkeypatch.setenv('RTB_NATIVE_ENGINE', SLOTS)
    from backend_nautilus.live.warm_checkpoint import bootstrap, extend, load_latest, _identity
    import backend_nautilus.live.warm_checkpoint as checkpoint
    import backend_nautilus.backtest.cache_build_core as core
    from backend_nautilus.tests.test_live_warm_state import RecordingStore
    stores = []
    original_build = checkpoint._build
    original_replay = core.replay_one_day
    original_restore = checkpoint.restore_warm_state
    def recording_build(*args):
        result = original_build(*args)
        store = RecordingStore()
        result[2]._store = store
        stores.append(store)
        return result
    def recording_replay(**kwargs):
        stores[-1].enabled = int(kwargs['df'].timestamp.iloc[0]) >= 1773187200000
        return original_replay(**kwargs)
    def recording_restore(actors, registry, blob, expected):
        # Seeding writes precede RestoreActor.on_start; omit them from D+1.
        registry._store.enabled = False
        result = original_restore(actors, registry, blob, expected)
        registry._store.writes.clear()
        registry._store.enabled = True
        return result
    monkeypatch.setattr(checkpoint, '_build', recording_build)
    monkeypatch.setattr(core, 'replay_one_day', recording_replay)
    monkeypatch.setattr(checkpoint, 'restore_warm_state', recording_restore)
    out = tmp_path / 'rolling'
    bootstrap(days, out, '2026-03-10', warmup_days=1)
    extend(days, out)
    with pytest.raises(ValueError, match='expected context'):
        load_latest(out, None)
    identity = _identity()
    blob, manifest = load_latest(out, identity)
    assert blob and manifest['end_day'] == '2026-03-11'
    assert len(list(out.glob('*.ckpt'))) == 2
    for field in ('code_hash', 'native_binary_sha256'):
        bad = dict(manifest)
        bad[field] = 'incorrect'
        with pytest.raises(ValueError, match=field):
            load_latest(out, bad)
    direct = tmp_path / 'direct'
    bootstrap(days, direct, '2026-03-11', warmup_days=2)
    _, expected = load_latest(direct, identity)
    assert stores[1].writes and stores[2].writes
    assert semantic_difference(stores[1].writes, stores[2].writes, 'writes') is None
    assert semantic_difference(dict(stores[1]), dict(stores[2]), 'registry') is None
    assert manifest['last_trade_id'] == expected['last_trade_id']
    assert manifest['last_trade_ts_ms'] == expected['last_trade_ts_ms']
    # Semantic registry and actor state comparison uses the real warm-state decoder.
    from backend_nautilus.backtest.state_checkpoint import _Unpickler
    from backend_nautilus.tests.test_live_warm_state import build
    actual_blob, _ = load_latest(out, identity)
    expected_blob, _ = load_latest(direct, identity)
    actors, registry = build()
    actual = _Unpickler(io.BytesIO(actual_blob['state']), registry=registry, actors=actors, snapper=None).load()
    actors2, registry2 = build()
    expected = _Unpickler(io.BytesIO(expected_blob['state']), registry=registry2, actors=actors2, snapper=None).load()
    assert semantic_difference(actual, expected) is None
    assert semantic_difference(actual_blob['carry'], expected_blob['carry']) is None


def test_retention_after_verified_extend(tmp_path, monkeypatch):
    from backend_nautilus.live import warm_checkpoint as wc
    identity = {'code_hash': 'hash', 'native_slots': [], 'native_binary_sha256': None}
    monkeypatch.setattr(wc, '_identity', lambda: identity)
    def save(day):
        wc._save(tmp_path, day, {'day': day}, dict(identity, symbol='BTCUSDT',
                 start_day='2026-01-01', end_day=day))
    save('2026-01-01')
    monkeypatch.setattr(wc, '_run', lambda data, out, start, end, *args: save(str(end)))
    for _ in range(3):
        result = wc.extend(tmp_path, tmp_path)
    assert result == {'retained': ['2026-01-03', '2026-01-04'], 'removed': ['2026-01-02']}
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        'warm_2026-01-03.ckpt', 'warm_2026-01-03.json',
        'warm_2026-01-04.ckpt', 'warm_2026-01-04.json']
    result = wc.extend(tmp_path, tmp_path, keep=1)
    assert result == {'retained': ['2026-01-05'], 'removed': ['2026-01-03', '2026-01-04']}
    with pytest.raises(ValueError):
        wc.extend(tmp_path, tmp_path, keep=0)


def test_failed_extend_never_prunes(tmp_path, monkeypatch):
    from backend_nautilus.live import warm_checkpoint as wc
    identity = {'code_hash': 'hash', 'native_slots': [], 'native_binary_sha256': None}
    monkeypatch.setattr(wc, '_identity', lambda: identity)
    for day in ('2026-01-01', '2026-01-02', '2026-01-03'):
        wc._save(tmp_path, day, {}, dict(identity, symbol='BTCUSDT', start_day='2026-01-01', end_day=day))
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    def fail(*args):
        wc._save(tmp_path, '2026-01-04', {}, dict(identity, symbol='BTCUSDT', start_day='2026-01-01', end_day='2026-01-04'))
        (tmp_path / 'warm_2026-01-04.ckpt').write_bytes(b'corrupt')
    monkeypatch.setattr(wc, '_run', fail)
    with pytest.raises(ValueError, match='checksum'):
        wc.extend(tmp_path, tmp_path)
    assert all((tmp_path / name).read_bytes() == contents for name, contents in before.items())


def test_checkpoint_corruption_rejected(days, tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    from backend_nautilus.live.warm_checkpoint import bootstrap, load_latest, _identity
    out = tmp_path / 'out'
    bootstrap(days, out, '2026-03-10', warmup_days=1)
    path = out / 'warm_2026-03-10.ckpt'
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 1
    path.write_bytes(data)
    with pytest.raises(ValueError, match='checksum'):
        load_latest(out, _identity())


@pytest.mark.parametrize('failure', ['gap', 'boundary'])
def test_bad_day_rejected(days, tmp_path, monkeypatch, failure):
    monkeypatch.setenv('RTB_INDICATOR_NODE_ENGINE', 'python')
    from backend_nautilus.live.warm_checkpoint import bootstrap, extend
    out = tmp_path / 'out'
    bootstrap(days, out, '2026-03-10', warmup_days=1)
    path = days / 'btcusdt/aggTrades/2026-03-11.parquet'
    frame = pd.read_parquet(path)
    if failure == 'gap':
        frame.loc[2:, 'agg_trade_id'] += 1
    else:
        frame.loc[0, 'agg_trade_id'] += 1
    frame.to_parquet(path, index=False)
    with pytest.raises(ValueError, match='2026-03-11'):
        extend(days, out)
    assert not (out / 'warm_2026-03-11.ckpt').exists()


def test_save_and_prune_ordering_and_orphan_manifest_recovery(tmp_path, monkeypatch):
    from backend_nautilus.live import warm_checkpoint as wc

    identity = {'code_hash': 'hash', 'native_slots': [], 'native_binary_sha256': None}
    monkeypatch.setattr(wc, '_identity', lambda: identity)

    real_atomic = wc._atomic
    atomic_calls = []
    def spy_atomic(path, content):
        json_exists_before = path.with_suffix('.json').is_file()
        real_atomic(path, content)
        atomic_calls.append((path.name, json_exists_before))

    monkeypatch.setattr(wc, '_atomic', spy_atomic)
    wc._save(
        tmp_path, '2026-01-01', {'day': '2026-01-01'},
        dict(identity, symbol='BTCUSDT', start_day='2026-01-01', end_day='2026-01-01'),
    )
    # _save publishes .json first and .ckpt second (with .json already present when .ckpt is written).
    assert atomic_calls == [
        ('warm_2026-01-01.json', False),
        ('warm_2026-01-01.ckpt', True),
    ]

    # Simulate hard termination mid-save of 2026-01-02 right after .json is published.
    def interrupted_atomic(path, content):
        if path.suffix == '.ckpt':
            raise RuntimeError('simulated mid-save kill')
        real_atomic(path, content)

    monkeypatch.setattr(wc, '_atomic', interrupted_atomic)
    with pytest.raises(RuntimeError, match='simulated mid-save kill'):
        wc._save(
            tmp_path, '2026-01-02', {'day': '2026-01-02', 'stale': True},
            dict(identity, symbol='BTCUSDT', start_day='2026-01-01', end_day='2026-01-02'),
        )
    assert (tmp_path / 'warm_2026-01-02.json').is_file()
    assert not (tmp_path / 'warm_2026-01-02.ckpt').exists()

    # Orphan newer warm_2026-01-02.json is ignored by load_latest(), which returns 2026-01-01.
    loaded_payload, loaded_manifest = wc.load_latest(tmp_path, identity)
    assert loaded_payload == {'day': '2026-01-01'}
    assert loaded_manifest['end_day'] == '2026-01-01'

    # Later extend/save overwrites orphan warm_2026-01-02.json cleanly and prunes .ckpt before .json.
    monkeypatch.setattr(wc, '_atomic', real_atomic)
    monkeypatch.setattr(
        wc, '_run',
        lambda data, out, start, end, *args: wc._save(
            out, str(end), {'day': str(end), 'recovered': True},
            dict(identity, symbol='BTCUSDT', start_day='2026-01-01', end_day=str(end)),
        ),
    )

    real_unlink = Path.unlink
    unlink_events = []
    def spy_unlink(self, *args, **kwargs):
        if self.parent == tmp_path and self.name.startswith('warm_'):
            json_present = self.with_suffix('.json').is_file()
            ckpt_present = self.with_suffix('.ckpt').is_file()
            unlink_events.append((self.name, ckpt_present, json_present))
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', spy_unlink)
    retention = wc.extend(tmp_path, tmp_path, keep=1)
    assert retention == {'retained': ['2026-01-02'], 'removed': ['2026-01-01']}
    assert unlink_events == [
        ('warm_2026-01-01.ckpt', True, True),
        ('warm_2026-01-01.json', False, True),
    ]
    recovered_payload, recovered_manifest = wc.load_latest(tmp_path, identity)
    assert recovered_payload == {'day': '2026-01-02', 'recovered': True}
    assert recovered_manifest['end_day'] == '2026-01-02'


def test_day_same_millisecond_burst_and_genuine_inversion_rejected(tmp_path):
    from backend_nautilus.live.warm_checkpoint import _day

    day = '2026-03-10'
    folder = tmp_path / 'btcusdt' / 'aggTrades'
    folder.mkdir(parents=True)
    target = folder / f'{day}.parquet'
    start = int(pd.Timestamp(day, tz='UTC').value // 1000000)
    end = start + 86400000

    # Same-millisecond burst written with scrambled agg_trade_id order on disk.
    burst_ids_scrambled = [14, 11, 16, 10, 15, 12, 13]
    rows = [
        {
            'agg_trade_id': tid,
            'timestamp': start + 1000,
            'price': 50000.0 + tid,
            'quantity': 0.01,
            'is_buyer_maker': False,
        }
        for tid in burst_ids_scrambled
    ]
    rows.append({
        'agg_trade_id': 17,
        'timestamp': end - 1000,
        'price': 50017.0,
        'quantity': 0.01,
        'is_buyer_maker': True,
    })
    pd.DataFrame(rows).to_parquet(target, index=False)

    frame, info = _day(tmp_path, 'BTCUSDT', day, previous=9)
    assert frame['agg_trade_id'].tolist() == list(range(10, 18))
    assert frame['price'].tolist() == [50000.0 + tid for tid in range(10, 18)]
    assert info['size'] == target.stat().st_size

    # Genuine timestamp/ID inversion (id=15 has strictly smaller timestamp than id=14) still fails.
    inverted_mid = pd.DataFrame([
        {'agg_trade_id': 10, 'timestamp': start + 1000, 'price': 50010.0, 'quantity': 0.01, 'is_buyer_maker': False},
        {'agg_trade_id': 11, 'timestamp': start + 999, 'price': 50011.0, 'quantity': 0.01, 'is_buyer_maker': False},
        {'agg_trade_id': 12, 'timestamp': end - 1000, 'price': 50012.0, 'quantity': 0.01, 'is_buyer_maker': True},
    ])
    inverted_mid.to_parquet(target, index=False)
    with pytest.raises(ValueError, match='expected first id 10, actual 11'):
        _day(tmp_path, 'BTCUSDT', day, previous=9)
    with pytest.raises(ValueError, match='expected id 12, actual 10'):
        _day(tmp_path, 'BTCUSDT', day, previous=None)

    inverted_interior = pd.DataFrame([
        {'agg_trade_id': 10, 'timestamp': start + 500, 'price': 50010.0, 'quantity': 0.01, 'is_buyer_maker': False},
        {'agg_trade_id': 11, 'timestamp': start + 1000, 'price': 50011.0, 'quantity': 0.01, 'is_buyer_maker': False},
        {'agg_trade_id': 12, 'timestamp': start + 999, 'price': 50012.0, 'quantity': 0.01, 'is_buyer_maker': False},
        {'agg_trade_id': 13, 'timestamp': end - 1000, 'price': 50013.0, 'quantity': 0.01, 'is_buyer_maker': True},
    ])
    inverted_interior.to_parquet(target, index=False)
    with pytest.raises(ValueError, match='expected id 11, actual 12'):
        _day(tmp_path, 'BTCUSDT', day, previous=9)
