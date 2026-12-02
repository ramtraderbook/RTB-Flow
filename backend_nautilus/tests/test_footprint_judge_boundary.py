import hashlib
import json
import logging
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest
from nautilus_trader.model.enums import AggressorSide
from backend_nautilus.backtest import state_checkpoint as ck
from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument, trade_ticks_from_df
from backend_nautilus.indicators.orderflow import footprint, footprint_actor as fa
from backend_nautilus.registry.adapter import RegistryAdapter

@pytest.fixture
def hostile_parent_logging():
    parent = logging.getLogger('backend_nautilus')
    level, propagate = parent.level, parent.propagate
    parent.setLevel(logging.CRITICAL)
    parent.propagate = False
    try:
        yield
    finally:
        parent.setLevel(level)
        parent.propagate = propagate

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


def count(a, tf):
    return a._calc.get_live_indicators(tf)[f'footprint_live_trade_count_{tf}']

def pending(a):
    return {tf:[t['timestamp'] for t in queue] for tf,queue in a._calc._pending_by_tf.items()}

def restore(a, calc):
    b = Actor(calc)
    raw = ck.capture_state([a], a._registry, SimpleNamespace())
    ck.restore_state(raw, [b], b._registry, SimpleNamespace(), expected_actor_names=ck.actor_names([a]))
    b._registry.trace[:] = a._registry.trace
    assert pending(a) == pending(b) and state(a) == state(b)
    return b


WARN = 'Footprint pending trade cap reached; discarding oldest copies'

@contextmanager
def records():
    gathered = []
    class Capture(logging.Handler):
        def emit(self,r):
            gathered.append((r.levelno,r.getMessage()))
    log = footprint.logger
    level, disabled = log.level, logging.root.manager.disable
    h = Capture(logging.WARNING)
    logging.disable(logging.NOTSET)
    log.setLevel(logging.DEBUG)
    log.addHandler(h)
    try:
        yield gathered
    finally:
        log.removeHandler(h)
        log.setLevel(level)
        logging.disable(disabled)

def discard(t, tf, low, high):
    return (logging.ERROR, f'Trade ts {t} fuera del periodo activo [{tf}] ({low}-{high}) — descartado')


def eviction(calc, baseline=False):
    e = S+3*P
    a = Actor(calc)
    for t in (S+P,S+2*P):
        a.on_bar(bar(t))
    first, earliest = e+2, e+1
    inputs = [first,earliest]+[e+i+3 for i in range(24_998)]
    with records() as initial:
        for t in inputs:
            a.on_trade_tick(tick(t))
    if baseline:
        assert len(initial) == 50_000
        assert initial[:4] == [discard(t,tf,low,e) for t in inputs[:2]
                              for tf,low in [('5m',e-P),('15m',S)]]
        with records() as rs:
            a.on_trade_tick(tick(e+25_100))
        assert rs == [discard(e+25_100,tf,low,e) for tf,low in [('5m',e-P),('15m',S)]]
        assert count(a,'1h') == 25_001 and a._calc._check_counter == 1
        return
    assert not initial and a._calc._pending_count == 50_000
    with records() as rs:
        a.on_trade_tick(tick(e+25_100))
    assert rs[0] == (logging.WARNING,WARN)
    assert count(a,'1h') == 25_001 and a._calc._check_counter == 1
    assert a._calc._pending_count == 50_000
    b = restore(a,calc)
    with records() as continuation:
        b.on_trade_tick(tick(e+25_101))
    assert len(continuation) == 2 and all(r[0]==logging.ERROR for r in continuation)
    arrival = {discard(first,'5m',e-P,e),discard(first,'15m',S,e)}
    event_time = {discard(earliest,'5m',e-P,e),discard(earliest,'15m',S,e)}
    assert set(rs[1:]) in (arrival,event_time), rs


from backend_nautilus.backtest.engine_runner import run_replay_loop
from backend_nautilus.backtest.l2_manifest import iter_continuous_bound_cycles
from backend_nautilus.backtest.l2_runner import _bound_cycle_events, _run_bound_cycle, add_l2_venue
from backend_nautilus.data.catalog_helpers import BoundBarAccumulator
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.model.objects import Money

TIMES = [S+1,S+2*P+1,S+3*P]
FRAME = pd.DataFrame(dict(timestamp=TIMES, price=[95010.,95220.,95430.],
                          quantity=[.25,.25,.25], is_buyer_maker=[False,False,True]))

class JudgeActor(Actor):
    def __init__(self, calc):
        super().__init__(calc,TIMES[0])
        self.events = []
        self.publications = []

    def on_start(self):
        self.subscribe_trade_ticks(I.id)
        for tf in fa._ALL_TFS:
            self.subscribe_bars(fa._make_bar_type_agg(I.id,tf))

    def route(self, label, ev, dispatch):
        i,j = len(self._registry.trace),len(self.snapshots)
        dispatch(ev)
        self.events.append((label,ev.ts_event//10**6))
        writes,snaps = self._registry.trace[i:],self.snapshots[j:]
        if writes or snaps:
            self.publications.append((self.events[-1],writes,snaps))

    def on_trade_tick(self, ev):
        self.route('trade',ev,super().on_trade_tick)

    def on_bar(self, ev):
        self.route(fa._bar_type_to_tf(ev.bar_type),ev,super().on_bar)

def catalog(a):
    for ev in sorted(trade_ticks_from_df(FRAME,I)+bars_from_df(FRAME,I),key=lambda ev:ev.ts_init):
        (a.on_bar if hasattr(ev,'bar_type') else a.on_trade_tick)(ev)

def compat(a):
    strategy = SimpleNamespace(on_stop=lambda: None, _config=SimpleNamespace(
        backtest_config=SimpleNamespace(initial_capital=100_000)))
    run_replay_loop(FRAME,[a],[a],I.id,strategy)

def bound(a):
    aux = [row|dict(kind='agg_trade',source_order=0,row_order=i)
           for i,row in enumerate(FRAME.to_dict('records'))]
    book = {'bid_prices':[95000.],'bid_qtys':[1.], 'ask_prices':[95500.],'ask_qtys':[1.]}
    raw = [book|dict(timestamp=S,kind='checkpoint',last_u=1)]
    raw += [book|dict(timestamp=t,kind='diff',U=i,u=i,pu=i-1) for i,t in enumerate(TIMES,2)]
    accumulator = BoundBarAccumulator(start_ms=S,end_ms=TIMES[-1])
    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('JUDGE-A-001'),
                                                logging=LoggingConfig(bypass_logging=True)))
    try:
        add_l2_venue(engine,venue=I.id.venue,oms_type=OmsType.NETTING,
                     account_type=AccountType.MARGIN,base_currency=USDT,
                     starting_balances=[Money(100_000,USDT)],default_leverage=Decimal('5'),
                     bar_execution=False,trade_execution=True)
        engine.add_instrument(I)
        engine.add_actor(a)
        active = {'bid':{},'ask':{}}
        for cycle in iter_continuous_bound_cycles(raw,aux,accumulator=accumulator):
            _run_bound_cycle(engine,*_bound_cycle_events(I,cycle,active))
        engine.end()
    finally:
        engine.dispose()

def judge(calc, producer):
    a = JudgeActor(calc)
    producer(a)
    at_boundary = [label for label,t in a.events if t == TIMES[-1]]
    assert at_boundary == (['trade','5m','15m'] if producer is bound else ['5m','15m','trade']), at_boundary
    vpoc = [v for k,v in a._registry.trace if k=='footprint_vpoc_5m']
    return vpoc,a._registry.get('footprint_vpoc_5m'),digest(encode(a.publications)),digest(state(a))

def test_fifo_and_normalization(hostile_parent_logging):
    for calc in CALCS:
        e=S+3*P
        with records() as seen:
            eviction(calc)
        assert seen == [(logging.WARNING,WARN)]+[discard(t,tf,low,e)
                                               for t in (e+2,e+1)
                                               for tf,low in [('5m',e-P),('15m',S)]]
        a = Actor(calc)
        row = dict(timestamp=str(S+P+1),price='95010',quantity='0.5',is_buyer_maker=True)
        a._calc.add_trade(row)
        row.update(timestamp='0',price='1',quantity='2',is_buyer_maker=False)
        copy, = a._calc._pending_by_tf['5m']
        assert copy == dict(timestamp=S+P+1,price=95010.,quantity=.5,is_buyer_maker=True,_sequence=1)
        a.on_bar(bar(S+P))
        active = a._calc._active['5m']
        assert active.fp[95010.]['sell_vol'] == .5 and active.fp[95010.]['trade_count'] == 1

def test_judge_real_producers_match_baseline():
    expected = {
        # master discarded 1 trade(s) after empty period(s); oracle-verified
        catalog: ([95010.,95220.,95430.],95430.,'4bdebb433e35806a8dd4db9427b4542065e3568d5c5e4fab56821e245b2d2cb9',
                  '518749ecf295ce9ba5fd0aa235d4b28f6c30f0cbd556dae9918df30d6ebfe25a'),
        # master discarded 1 trade(s) after empty period(s); oracle-verified
        compat: ([0.,95220.,95430.],95430.,'7d77e6aa78a2187248665f8edffdaabf835f1993dcb1362b4d7d0d6ff71547c2',
                 '983842e92be8e149142790eabf85434901e3e38c40ad225ca4ffd12a410d3c84'),
        # master discarded 2 trade(s) after empty period(s); oracle-verified
        bound: ([95010.,95220.],95220.,'a958ce8f8db3a8e2ef55595aa7b359129169d51c1fa0601daa8bba897fc9b55b',
                '3455026db25a4a10b9c78f298fc21dfa200bf725bbcf836d23efcdc75847d569'),
    }
    for calc in CALCS:
        for producer, baseline in expected.items():
            assert judge(calc,producer) == baseline
