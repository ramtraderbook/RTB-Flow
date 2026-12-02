import hashlib, io, json, logging, pickle, sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path.cwd()))
import pandas as pd
from nautilus_trader.model.enums import AggressorSide
from backend_nautilus.backtest import state_checkpoint as ck
from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument, trade_ticks_from_df
from backend_nautilus.indicators.orderflow import footprint_actor as fa
from backend_nautilus.registry.adapter import RegistryAdapter

S, P = 1767312000000, 300000
I = make_instrument()
CALCS = [fa.FootprintCalculator, fa.NativeFootprintCalculator]

def encode(x):
    return json.dumps(x, default=str, separators=(',', ':')).encode()

class Registry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.trace = []

    def set(self, key, value):
        self.trace.append((key, value))
        super().set(key, value)

class Actor(fa.FootprintActor):
    def __init__(self, calc, start=S):
        super().__init__(Registry(), replay_start_ms=start)
        self._calc = calc()
        self._open_all_periods(start)
        self.snapshots = []

    def publish_data(self, _, snap):
        self.snapshots.append((snap.tf, snap.indicators))

def tick(t, price=95000):
    return SimpleNamespace(trade_id='input', ts_event=t*10**6, price=price,
                           size=0.25, aggressor_side=AggressorSide.BUYER)

def bar(t, tf='5m'):
    return SimpleNamespace(bar_type=fa._make_bar_type_agg(I.id, tf),
                           ts_init=t*10**6-1, ts_event=t*10**6, close=95000)

def state(a):
    c = a._calc
    return encode((a._registry._store, a._registry.trace, a.snapshots, c._check_counter,
                   c.naked_vpoc_tracker._vpocs,
                   [c.get_live_indicators(tf) for tf in fa._ALL_TFS]))

def digest(x):
    return hashlib.sha256(x).hexdigest()

def live(calc, frames, count, missing=False, resume=False):
    e = S + frames*P
    a, r = Actor(calc), Actor(calc)
    early = [tick(e+1+1300*i, 95000+10*i) for i in range(count)]
    prefix = [tick(e-8000+1000*i) for i in range(8)]
    before = [bar(S+i*P) for i in range(1, frames)] + prefix
    for dest in (a, r):
        dest._calc.naked_vpoc_tracker.add_vpoc('5m', 95010, 1, datetime(2026,1,1,tzinfo=timezone.utc))
        for item in before:
            (dest.on_bar if hasattr(item, 'bar_type') else dest.on_trade_tick)(item)
    for t in early:
        a.on_trade_tick(t)
    a.on_bar(bar(e))
    if frames == 3:
        assert a._calc._pending_count == count
    if resume:
        q = Actor(calc)
        saved = ck.capture_state([a], a._registry, SimpleNamespace())
        ck.restore_state(saved, [q], q._registry, SimpleNamespace(), expected_actor_names=ck.actor_names([a]))
        assert q._calc._pending_by_tf == a._calc._pending_by_tf
        q._registry.trace[:] = a._registry.trace
    else:
        q = None
    r.on_bar(bar(e))
    event = bar(e+P) if missing else bar(e, '15m') if frames == 3 else None
    if event and not missing:
        r.on_bar(event)
    for t in early:
        if missing:  # pre-change replay path (no queue)
            ts = t.ts_event//10**6
            r._calc.add_trade(dict(timestamp=ts, price=t.price, quantity=t.size, is_buyer_maker=False))
            r._publish_live_indicators(ts)
        else:
            r.on_trade_tick(t)
    if event and missing:
        r.on_bar(event)
    if event:
        a.on_bar(event)
        if q:
            q.on_bar(event)
    if not missing:
        for dest in [a, r] + ([q] if q else []):
            dest.on_trade_tick(tick(e+22000))
    assert a._calc._pending_count == 0
    assert not q or q._calc._pending_count == a._calc._pending_count and state(q) == state(a)
    for tf in fa._ALL_TFS:
        assert a._calc.get_live_indicators(tf) == r._calc.get_live_indicators(tf)
    assert a.snapshots == r.snapshots
    if not missing:
        for key in r._registry._store:
            if key.startswith('footprint_') and '_live_' in key:
                assert a._registry._store[key] == r._registry._store[key]
    if count > 1:
        assert any(row['visited_at'] == datetime.fromtimestamp((e+1301)/1000, tz=timezone.utc)
                   for row in a._calc.naked_vpoc_tracker._vpocs['5m'])
    return digest(state(a))

def ordered(calc, data, sparse=False):
    a = Actor(calc, int(data.timestamp.iloc[0]))
    events = sorted(trade_ticks_from_df(data, I) + bars_from_df(data, I), key=lambda x:x.ts_init)
    held = 0
    after_gap = None
    for ev in events:
        if hasattr(ev, 'bar_type'):
            a.on_bar(ev)
        else:
            a.on_trade_tick(ev)
            if sparse and ev.ts_event//10**6 == S+2*P+1:
                assert a._calc._pending_count == 1
                after_gap = (a._registry.get('footprint_live_trade_count_1h'), a._calc._check_counter, digest(state(a)))
        held += getattr(a._calc, '_pending_count', 0) != 0
    if sparse:
        assert a._calc._pending_count == 0
    return digest(state(a)), held, after_gap

def ties(calc):
    results = []
    for first in (True, False):
        a = Actor(calc)
        t, b = tick(S+P), bar(S+P)
        if first:
            a.on_trade_tick(t)
        a.on_bar(b)
        if not first:
            a.on_trade_tick(t)
        assert a._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == int(not first)
        results.append(digest(state(a)))
    return results

def sparse_result(calc):
    data = pd.DataFrame(dict(timestamp=[S+1,S+2*P+1], price=[95000.,95500.],
                             quantity=[.25,.25], is_buyer_maker=[False,False]))
    return ordered(calc, data, sparse=True)

def check_sparse(calc):
    observed = sparse_result(calc)
    assert (observed[1], *observed[2][:2]) == (1, 2, 2), observed
    assert observed[0] == 'cfe92ca1cded59a9a2d32ffe015f4564b732ecd55857f4f3b0f1552b78793353'
    assert observed[2][2] == 'fbc7ca52a6813807bfa2792ae824a97fb67a606b23779de9ab8d15481fdb548d'

def test_backtest_gap_keeps_longer_periods_current():
    for calc in CALCS:
        check_sparse(calc)


def test_empty_period_boundary_matches_master_producers():
    data = pd.DataFrame(dict(timestamp=[S+1, S+2*P+1, S+3*P],
                             price=[95000., 95100., 95200.], quantity=[.25]*3,
                             is_buyer_maker=[False]*3))
    for calc in CALCS:
        result, _, _ = ordered(calc, data)
        assert result == 'cc9eceb7d3b9c43c99b4cdab5422224db712d9aac815177742453f77c4df860d'


def test_sparse2_matches_master():
    data = pd.DataFrame(dict(timestamp=[S+1, S+7*P+1], price=[95000., 95500.],
                             quantity=[.25, .25], is_buyer_maker=[False, False]))
    for calc in CALCS:
        result, _, _ = ordered(calc, data)
        assert result == '31bfa69b5f5fb449101d92f55af590b4ac22ee6c26cd416d26e5ef507eca0776'


def dense_gap_data():
    timestamps = [S + 1] + [S + 86_400_001 + 10*i for i in range(13_000)]
    return pd.DataFrame(dict(timestamp=timestamps, price=[95000.] * len(timestamps),
                             quantity=[.25] * len(timestamps), is_buyer_maker=[False] * len(timestamps)))


def test_dense_gap_matches_master():
    for calc in CALCS:
        result, _, _ = ordered(calc, dense_gap_data())
        assert result == 'c3afd01d04a7fa81efebd50c6772217bd052905d8c32265e36b9123c8841d2dc'


def test_multiday_gap_matches_master():
    base = Path('backend_nautilus/tests/fixtures/data/btcusdt/aggTrades')
    data = pd.concat([pd.read_parquet(base / f'2026-03-{day}.parquet')
                      for day in ('04', '10')], ignore_index=True)
    assert len(data) == 100_000
    for calc in CALCS:
        result, _, _ = ordered(calc, data)
        assert result == '73511d70b98b3ea51e7ad6231f0d29dbc42965566f6866b11d2065757bbeedd2'

if __name__ == '__main__':
    mode = sys.argv[1]
    for calc in CALCS if len(sys.argv) == 2 else [CALCS[int(sys.argv[2])]]:
        print(calc.__name__, flush=True)
        if mode == 'live':
            for opts in [(1,1), (1,12), (3,12), (3,12,True), (3,12,False,True)]:
                logs = io.StringIO()
                h = logging.StreamHandler(logs); h.setLevel(logging.ERROR)
                root = logging.getLogger(); root.addHandler(h)
                try:
                    print(opts, live(calc, *opts))
                finally:
                    root.removeHandler(h)
                lines = logs.getvalue().splitlines()
                expected = [f'Trade ts {S+3*P+1+1300*i} fuera del periodo activo [15m] ({S}-{S+3*P}) — descartado' for i in range(12)]
                assert lines == (expected * 2 if len(opts) == 3 else []), lines
            a = Actor(calc)
            for i in range(50_000):
                a.on_trade_tick(tick(S+P+i+1))
            a.on_trade_tick(tick(S+P+50_001))
            assert a._calc._pending_count == 50_000
            assert a._calc._pending_by_tf['5m'][0]['timestamp'] == S+P+2
            print('overflow 50000 oldest discarded')
        elif mode == 'ordered':
            data = pd.read_parquet('backend_nautilus/tests/fixtures/data/btcusdt/aggTrades/2026-03-10.parquet')
            a = ordered(calc, data)
            assert ordered(calc, data) == a
            print('50k fixture', a, 'ties', ties(calc))
            assert a[1] == 0
        elif mode in ('red', 'green'):
            e = 1796206200000
            a = Actor(calc, e-P)
            logs = io.StringIO()
            h = logging.StreamHandler(logs); h.setLevel(logging.ERROR)
            root = logging.getLogger(); root.addHandler(h)
            try:
                for _ in range(3):
                    a.on_trade_tick(tick(e+228))
                a.on_bar(bar(e))
            finally:
                root.removeHandler(h)
            assert logs.getvalue().splitlines() == ([f'Trade ts {e+228} fuera del periodo activo [5m] ({e-P}-{e}) — descartado']*3 if mode=='red' else [])
            assert a._calc.get_live_indicators('5m')['footprint_live_trade_count_5m'] == 3
        elif mode == 'sparse':
            print('sparse sorted', sparse_result(calc))
            check_sparse(calc)
