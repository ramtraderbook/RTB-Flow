"""S6/S24–26: a negative read is not final while a signed submit can land."""
from types import SimpleNamespace
import pytest
from nautilus_trader.model.identifiers import ClientOrderId
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8


def _wait(s, v, t):
    D.run(s, v, v.t, t, 50000, 50)


def _only_first_delay(v, kind, delay):
    original = v.call
    ids = []
    async def call(role, cid, perform):
        if role == kind and not ids:
            ids.append(str(cid))
            fut = v.loop.create_future()
            v.at(delay, lambda: fut.set_result(None))
            await fut
        return await original(role, cid, perform)
    v.call = call
    return ids


@pytest.mark.parametrize('side', ['LONG', 'SHORT'])
@pytest.mark.parametrize('role', ['entry', 'stop', 'close'])
def test_first_negative_read_cannot_end_inflight_order(tmp_path, side, role):
    s, v = R8._make(tmp_path, side, cool=10**7, eo='limit_fok', entry=[(5, .1)])
    v.client._recv_window = 7500
    v.client._rtb_clock_offset_ms = -450.0
    if role != 'entry':
        # Observe normal initial entry; then lost private stream answers for the tested leg.
        s._live_user_stream_watcher = SimpleNamespace(is_alive=lambda: not bool(ids))
    ids = _only_first_delay(v, role, 5200)
    D.enter(s, v)
    if role == 'close':
        _wait(s, v, 1800)
        s._submit_native_exit(D.ExitSignal('max_hold_time', v.px), v.px, D.B+v.t)
        v.pump()
    _wait(s, v, 4600)
    assert ids
    order = v.cache.order(ClientOrderId(ids[0]))
    assert order.status.name == 'SUBMITTED', (role, order, v.reqt)
    _wait(s, v, 12500)
    # A doubtful stop or close is sent again (reduce-only); an entry never.
    assert v.req[role] == (1 if role == 'entry' else 2), v.reqt
    if role == 'close':
        assert v.pos == 0
        assert [x['status'] for x in s.native_trade_history] == ['CLOSED']
    else:
        assert abs(v.pos) == pytest.approx(.1)
        assert v.stops() == pytest.approx(.1)
        assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos)


@pytest.mark.parametrize('side', ['LONG', 'SHORT'])
def test_read_sent_before_cutoff_cannot_be_final_even_when_it_returns_after(tmp_path, side):
    s, v = R8._make(tmp_path, side, cool=10**7, eo='limit_fok', entry=[(5, .1)])
    # The timestamp correction is constant. A read at 1.5 s is old even if the
    # response arrives seconds after recvWindow + margin. Both absence
    # endpoints report the old snapshot; the next read must be a new request.
    v.client._recv_window = 7500
    v.client._rtb_clock_offset_ms = 625.0
    cid = _only_first_delay(v, 'entry', 9300)
    query = v.query_order
    starts = []
    async def stale_query(*args, **kwargs):
        starts.append(v.t)
        if len(starts) == 1:
            f = v.loop.create_future(); v.at(7600, lambda: f.set_result(None))
            await f
            raise D.err(-2013, 'Order does not exist.')
        return await query(*args, **kwargs)
    v.query_order = stale_query
    rec = s._live_mass_status_reconciler
    rec.poll = lambda *a, **k: None  # issue the two reads on an exact schedule
    D.enter(s, v)
    _wait(s, v, 2510)
    order = v.cache.order(ClientOrderId(cid[0]))
    first = v.loop.create_task(rec._single_order_report(cid[0], order, D.B+v.t))
    v.pump()
    _wait(s, v, 10175)
    assert starts == [2510]
    assert first.result() == (None, 'query_failed')
    assert order.status.name == 'SUBMITTED'
    _wait(s, v, 15500)
    assert abs(v.pos) == pytest.approx(.1)
    assert v.stops() == pytest.approx(.1)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos)


@pytest.mark.parametrize('side', ['LONG', 'SHORT'])
def test_late_fill_after_confirmed_absence_recovered_by_position_read(tmp_path, side):
    s, v = R8._make(tmp_path, side, cool=10**7, eo='limit_fok', entry=[(5, .1)])
    v.client._recv_window = 3100
    v.client._rtb_clock_offset_ms = 0.0  # a session measures it on connect
    ids = _only_first_delay(v, 'entry', 13000)
    v.drop = lambda msg: bool(ids) and msg.get('o', {}).get('c') == ids[0]
    v.fail['close'] = D.err(-1008, 'busy')  # Cannot rely on a working emergency close.
    D.enter(s, v)
    _wait(s, v, 9500)
    assert v.pos == 0
    assert v.cache.order(ClientOrderId(ids[0])).is_closed
    _wait(s, v, 48000)
    assert abs(v.pos) == pytest.approx(.1)
    assert v.stops() >= abs(v.pos), (v.reqt, [str(o) for o in v.cache.orders()])
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos)


def test_unknown_cancel_is_not_a_terminal_status_for_a_delayed_stop(tmp_path):
    s, v = R8._make(tmp_path, 'LONG', cool=10**7, eo='limit_fok', entry=[(5, .1)])
    v.client._recv_window = 7500
    ids = _only_first_delay(v, 'stop', 6800)
    D.enter(s, v)
    _wait(s, v, 6250)
    oid = ids[0]; owner = s._protection_owner()
    order = v.cache.order(ClientOrderId(oid))
    # First cancel reaches venue before the pending stop. Venue truth is still unknown.
    assert owner._cancel_order_cid(oid, is_stop=True, order=order, force=True)
    _wait(s, v, 6500)
    assert not v.o.get(oid)
    assert oid not in owner.reconciled_missing_ids
    assert v.req['cancel_stop'] == 1
    assert not order.is_closed


def test_stock_client_lookup_keeps_static_helper_signature():
    from backend_nautilus.live.binance_exec_client import (
        RTBBinanceFuturesExecutionClient, install_stock_futures_authoritative_lookup,
    )
    from nautilus_trader.adapters.binance.futures.execution import BinanceFuturesExecutionClient
    # Use the real stock class, bypass network construction, and supply just
    # the attributes the installer needs before node.connect().
    c = BinanceFuturesExecutionClient.__new__(BinanceFuturesExecutionClient)
    c._submit_order_method = {}
    assert install_stock_futures_authoritative_lookup(c)
    command = SimpleNamespace(client_order_id=ClientOrderId('own-1'), venue_order_id=None)
    assert c._lookup_key(command) == RTBBinanceFuturesExecutionClient._lookup_key(command)


@pytest.mark.parametrize('lane', ['intrabar', 'bar_close'])
def test_shutdown_bound_names_unresolved_entry(tmp_path, monkeypatch, lane):
    import scripts.run_live_nautilus as runner
    build = D.H._build
    if lane == 'bar_close':
        monkeypatch.setattr(D.H, '_build', lambda *a, **k: build(*a, **{**k, 'mode': lane}))
    s, v = R8._make(tmp_path, 'LONG', cool=10**7, eo='market', entry=[(5, .1)])
    v.client._recv_window = 12000
    ids = _only_first_delay(v, 'entry', 120000)
    if lane == 'intrabar':
        D.enter(s, v)
    else:
        D.tick(s, v, 1000, 50000)
        s._bridge._adapter.set('ohlcv_close', 50000.0)
        s._evaluate(float(D.B + v.t))
        v.pump()
    assert ids
    s.stop()
    for _ in range(190):
        v.run_to(v.t + 50)
        v.pump()
    reason = runner._wait_for_shutdown_close_booking(s, wait_s=0)
    assert 'entry_outcome_unresolved=true' in (reason or '')
    assert v.cache.order(ClientOrderId(ids[0])).status.name == 'SUBMITTED'
    assert not s.native_trade_history and not v.o


def test_hand_fill_after_own_absence_is_not_adopted(tmp_path):
    s, v = R8._make(tmp_path, 'LONG', cool=10**7, eo='limit_fok', entry=[(5, .1)])
    v.client._recv_window = 3100
    v.client._rtb_clock_offset_ms = 0.0
    ids = _only_first_delay(v, 'entry', 130000)
    D.enter(s, v)
    _wait(s, v, 9500)
    assert v.cache.order(ClientOrderId(ids[0])).is_closed
    hand = dict(c='web_hand', S='BUY', k='MARKET', q=.1, z=0., r=False,
                p=None, f='GTC', oid=next(v.oid), live=True)
    v.o[hand['c']] = hand
    v.drop = lambda msg: msg.get('o', {}).get('c') == hand['c']
    v.fill(hand, .1)
    _wait(s, v, 47000)
    assert v.pos == pytest.approx(.1)
    assert not v.reqt  # no stop, close, cancel or second entry on the hand position
    assert not s.native_trade_history
    assert s._intrabar_entry_guards_reason(D.B + v.t, (D.B + v.t) * 1_000_000, v.px) == "foreign_position"
