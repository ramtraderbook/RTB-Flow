"""Deep-book callback parity. Baseline sources and recorded data are opt-in inputs.

Supply PASSIVE_ABSORPTION_BASE_ACTOR and PASSIVE_ABSORPTION_BASE_TRACKER with
pre-change source text. For recorded parity also supply PASSIVE_ABSORPTION_ARCHIVE
(the read-only provider data root containing btcusdt/) and
PASSIVE_ABSORPTION_START_MS. Set PASSIVE_ABSORPTION_BENCHMARK=1 to time callbacks.
"""
from datetime import datetime, timezone
from itertools import tee
import json
import os
import sys
from time import perf_counter
from types import ModuleType, SimpleNamespace

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.passive_absorption_actor import PassiveAbsorptionActor
from backend_nautilus.indicators.depth.raw_book_tracker import RawBookTracker
from backend_nautilus.tests.test_pulling_actor import ID, snapshot, tick


@pytest.fixture
def original_actor(monkeypatch):
    actor_source = os.getenv('PASSIVE_ABSORPTION_BASE_ACTOR')
    tracker_source = os.getenv('PASSIVE_ABSORPTION_BASE_TRACKER')
    if not (actor_source or tracker_source):
        pytest.skip('pre-change source not provided')
    assert actor_source and tracker_source, 'both pre-change modules are required'
    tracker = ModuleType('_passive_absorption_original_tracker')
    actor = ModuleType('_passive_absorption_original_actor')
    monkeypatch.setitem(sys.modules, tracker.__name__, tracker)
    exec(compile(tracker_source, tracker.__name__, 'exec'), tracker.__dict__)
    with monkeypatch.context() as imports:
        imports.setitem(sys.modules, 'backend_nautilus.indicators.depth.raw_book_tracker', tracker)
        exec(compile(actor_source, actor.__name__, 'exec'), actor.__dict__)
    assert actor.RawBookTracker is tracker.RawBookTracker
    return actor.PassiveAbsorptionActor


class Publications:
    def __init__(self):
        self.writes = []

    def set(self, key, value):
        self.writes.append((key, value))


def _encoding(value):
    # Compare ordering, scalar types and exact float encodings (including -0.0).
    return json.dumps(value, allow_nan=False, separators=(',', ':'))


def _apply(actor, event):
    if isinstance(event, RawL2Snapshot):
        actor.on_data(event)
    else:
        actor.on_trade_tick(event)


def _trace(actor_class, events):
    registry = Publications()
    actor = actor_class(registry, ID, max_trades=8)
    for event in events:
        registry.writes.clear()
        _apply(actor, event)
        state = vars(actor._detector).copy()
        state['_tracked_levels'] = {key: vars(level) for key, level in state['_tracked_levels'].items()}
        yield _encoding((registry.writes, state))


def _assert_parity(original_actor, events):
    # Deliver identical instances without pre-materializing a deep recorded stream.
    left, right = tee(events)
    baseline = _trace(original_actor, left)
    candidate = _trace(PassiveAbsorptionActor, right)
    for step, (expected, observed) in enumerate(zip(baseline, candidate, strict=True)):
        assert observed == expected, f'callback {step}'


def _deep_books(levels):
    bids = [(float(price), 10.0) for price in range(60_000, 60_000 - levels, -1)]
    asks = [(float(price), 10.0) for price in range(60_001, 60_001 + levels)]
    return bids, asks


def _synthetic():
    bids, asks = _deep_books(20_000)
    yield snapshot(1000, bids, asks)
    # Multiple changed prices in non-sorted input order, including a deep trade.
    for price, qty in [('60000', '0.5'), ('40002', '0.7'), ('59999', '1.1')]:
        yield tick(1050, price=price, qty=qty)
    yield tick(1050, price='60002', qty='2.3', side=AggressorSide.BUYER)
    yield tick(1150, price='60000', qty='0.5')  # future to the first update
    changed = bids[2:-1] + [(60_000.0, 9.5), (59_999.0, 10.25), (40_000.0, 1.0)]
    changed[changed.index((40_002.0, 10.0))] = (40_002.0, 9.8)
    yield snapshot(1100, changed, [(60_002.0, 9.75), asks[0], *asks[2:]])
    yield snapshot(1200, bids, asks)
    yield snapshot(31_200, bids, asks)
    yield snapshot(31_201, bids, asks)

    # Each invalidation follows a populated detector and is followed by reseed.
    for index, bad in enumerate(('crossed', 'duplicate', 'length', 'nan', 'inf', 'bool',
                                 'zero', 'negative', 'empty', 'nonarray', 'backwards',
                                 'gap', 'reseed', 'no_data', 'flags', 'overflow')):
        ms = 32_000 + 500 * index
        yield snapshot(ms, gap=True)
        yield snapshot(ms + 100, bids, asks)
        yield tick(ms + 150, price='60000', qty='0.5')
        yield snapshot(ms + 200, [(60_000.0, 9.5), *bids[1:]], asks)
        broken = snapshot(ms + 300, bids, asks, gap=bad == 'gap', no_data=bad == 'no_data')
        if bad == 'crossed':
            broken.bid_prices[-1] = asks[0][0]
        if bad == 'duplicate':
            broken.bid_prices[-1] = broken.bid_prices[0]
        if bad == 'length':
            broken.ask_qtys.pop()
        if bad in ('nan', 'inf', 'bool', 'zero', 'negative'):
            broken.ask_qtys[-1] = {'nan': float('nan'), 'inf': float('inf'), 'bool': True,
                                   'zero': 0.0, 'negative': -1.0}[bad]
        if bad == 'empty':
            broken.ask_prices = broken.ask_qtys = []
        if bad == 'nonarray':
            broken.ask_qtys = dict(enumerate(broken.ask_qtys))
        if bad == 'backwards':
            broken = snapshot(ms + 100, bids, asks)
        if bad == 'reseed':
            broken.reseed = True
        if bad == 'flags':
            broken.gap = 1
        if bad == 'overflow':
            for i in range(9):
                yield tick(ms + 201 + i, price='60000')
        yield broken
        # Mixed numeric types must still use the legacy behavior.
        yield snapshot(ms + 400, ((60_000, 10),), ((60_001, 10),))


def test_deep_book_publishes_all_qualifying_levels_in_legacy_order():
    traces = list(_trace(PassiveAbsorptionActor, _synthetic()))
    step = json.loads(traces[6])
    assert [level['price'] for level in dict(step[0])['passive_absorption_levels']] == [
        40_002.0, 59_999.0, 60_000.0, 60_002.0,
    ]
    assert list(step[1]['_tracked_levels']) == [
        'bid:40002.0', 'bid:59999.0', 'bid:60000.0', 'ask:60002.0',
    ]


def test_prechange_synthetic_parity(original_actor):
    _assert_parity(original_actor, _synthetic())


def test_tracker_still_defensively_copies_caller_dicts():
    tracker = RawBookTracker()
    bids, asks = {100.0: 10.0}, {101.0: 10.0}
    assert tracker.process_snapshot(1000, bids, asks).status == 'seed'
    bids[100.0] = 9.0
    asks[101.0] = 11.0
    result = tracker.process_snapshot(1100, bids, asks)
    assert [(ch.side, ch.qty_before, ch.qty_after) for ch in result.changes] == [
        ('bid', 10.0, 9.0), ('ask', 10.0, 11.0),
    ]


def _recorded(root, start):
    from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor
    from backend_nautilus.backtest.data_loader import DataLoader

    stop = start + 4000
    reconstructor = DepthL2Reconstructor(data_dir=root)
    reconstructor.load(start, stop)
    previous = None
    ready = probes = max_bids = max_asks = 0
    for ms in range(start, stop, 100):
        book = reconstructor.reconstruct_book_at(ms)
        event = DataLoader._raw_l2_snapshot_from_book(book, SimpleNamespace(id=ID), RawL2Snapshot)
        event.reseed = reconstructor.has_reference_boundary(ms - 100, ms)
        if not (event.gap or event.no_data or event.reseed):
            ready += 1
            max_bids = max(max_bids, len(event.bid_prices))
            max_asks = max(max_asks, len(event.ask_prices))
            if previous is not None:
                # Depth is recorded; add deterministic probe trades to exercise attribution.
                for price, qty in book['bids'].items():
                    if price in previous and qty != previous[price]:
                        probes += 1
                        yield tick(ms - 50, price=str(price), qty='0.5')
                        break
            previous = book['bids']
        else:
            previous = None
        yield event
    assert ready >= 30 and probes > 0, (ready, probes)
    print(f'{ready} usable recorded snapshots starting {datetime.fromtimestamp(start / 1000, timezone.utc)}; '
          f'max depth {max_bids:,}/{max_asks:,}, {probes} synthetic trade probes')


def test_prechange_recorded_parity(original_actor):
    root = os.getenv('PASSIVE_ABSORPTION_ARCHIVE')
    if not root:
        pytest.skip('recorded provider root not provided')
    _assert_parity(original_actor, _recorded(root, int(os.environ['PASSIVE_ABSORPTION_START_MS'])))


def test_deep_book_microbenchmark(original_actor):
    if os.getenv('PASSIVE_ABSORPTION_BENCHMARK') != '1':
        pytest.skip('callback microbenchmark not requested')
    # 30k levels per side; same-cardinality removal/addition and sparse qty changes.
    bids, asks = _deep_books(30_000)
    alternate_bids = [(60_000.0, 9.5), *bids[1:-1], (30_000.0, 1.0)]
    alternate_asks = [(60_001.0, 10.25), *asks[1:]]
    first = snapshot(1000, bids, asks)
    second = snapshot(1100, alternate_bids, alternate_asks)
    count = 2000

    def snapshots_per_second(actor_class):
        registry = Publications()
        actor = actor_class(registry, ID)
        start = perf_counter()
        for i in range(count):
            template = first if i % 2 == 0 else second
            ns = (1000 + i * 100) * 1_000_000
            actor.on_data(RawL2Snapshot(instrument_id=ID, bid_prices=template.bid_prices,
                bid_qtys=template.bid_qtys, ask_prices=template.ask_prices, ask_qtys=template.ask_qtys,
                gap=False, no_data=False, ts_event=ns, ts_init=ns))
            registry.writes.clear()
        return count / (perf_counter() - start)

    before = snapshots_per_second(original_actor)
    after = snapshots_per_second(PassiveAbsorptionActor)
    print(f'{count} snapshots, 30k levels/side: before={before:.2f} snapshots/s, '
          f'after={after:.2f} snapshots/s, speedup={after / before:.2f}x')
