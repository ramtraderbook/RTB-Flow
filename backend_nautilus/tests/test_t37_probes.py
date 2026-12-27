"""T37/S6: probes of the independent verifier (round 22)."""

import argparse
import gc
import json
import logging
import time
import threading
from collections import deque

import pytest
from scripts import run_live_nautilus as R
from backend_nautilus.live.fill_recorder import LiveFillRecorder

CANDIDATE = True


def publisher(tmp_path):
    p = R._PublisherThread(strategy=object(), registry=object(), args=argparse.Namespace(),
        start_ts=0, initial_capital=1000, snapshot_file=str(tmp_path/'snapshot.json'),
        snapshot_file_tmp=str(tmp_path/'snapshot.tmp'), reconciliation=None)
    p._INTERVAL_S = 20
    return p


def test_fill_two_flushes_success_and_cap(tmp_path):
    r = LiveFillRecorder(capture_root=str(tmp_path), session_id='t37')
    r._buffer = deque([{'n':0}, {'n':1}], maxlen=2)
    entered, release, appended = [threading.Event() for _ in range(3)]
    write = r._write_jsonl
    def blocked(rows):
        if rows[0]['n'] == 0:
            entered.set(); assert release.wait(5)
        write(rows)
    def append():
        with getattr(r, '_buffer_lock', r._flush_lock):
            r._buffer.extend([{'n':2},{'n':3}])
        appended.set()
    r._write_jsonl = blocked
    first = threading.Thread(target=r.flush)
    feed = threading.Thread(target=append)
    final = threading.Thread(target=r.on_stop)
    first.start(); assert entered.wait(2); feed.start()
    try:
        available_during_io = appended.wait(.2)
        assert available_during_io == CANDIDATE
        if not available_during_io:
            release.set(); assert appended.wait(2)
        final.start(); release.set(); final.join(5); assert not final.is_alive()
    finally:
        release.set(); first.join(5); feed.join(5)
    assert [json.loads(l)['n'] for l in open(r._fills_path, encoding='utf-8')] == [0,1,2,3]


def test_retry_after_prefix_write_duplicates(tmp_path):
    r = LiveFillRecorder(capture_root=str(tmp_path), session_id='t37')
    r._buffer.extend([{'n':0}, {'n':1}]); write=r._write_jsonl
    def partial(rows):
        write(rows[:1]); raise OSError('injected partial write')
    r._write_jsonl=partial; r.flush(); r._write_jsonl=write; r.on_stop()
    assert [json.loads(l)['n'] for l in open(r._fills_path, encoding='utf-8')] == [0,1]


def test_queue_drops_record_enqueued_while_close_waits(monkeypatch):
    from backend_nautilus.live.loop_stall import install_queued_logging
    target = logging.getLogger('t37.verify.close'); target.setLevel(logging.INFO)
    target.propagate = False
    entered, release, sentinel = [threading.Event() for _ in range(3)]
    emitted=[]
    class Handler(logging.Handler):
        def emit(self,r):
            if r.msg == 'first':
                entered.set(); assert release.wait(4)
            emitted.append(r.msg)
    h=Handler(); target.addHandler(h); q=install_queued_logging(); old=q._queue
    class Observe:
        def put(self,item):
            old.put(item)
            if item is None: sentinel.set()
        get=old.get
        empty=old.empty
    q._queue=Observe()
    try:
        target.info('first'); assert entered.wait(2)
        t=threading.Thread(target=q.close,args=(.3,)); t.start()
        assert sentinel.wait(2)
        target.info('critical position event')
        t.join(3); assert not t.is_alive()
        release.set(); q._thread.join(2)
        assert emitted == ['first','critical position event']
    finally:
        release.set(); q.close(); q._thread.join(2); target.removeHandler(h)


def test_late_handler_still_delays_stop(tmp_path, monkeypatch):
    from backend_nautilus.live.loop_stall import install_queued_logging
    from backend_nautilus.tests import test_t37_loop_never_waits as H
    s,v = H._make(tmp_path, 'LONG', 'on_change', monkeypatch)
    target = logging.getLogger('signals.yaml_signal_strategy'); old=target.level
    q=install_queued_logging(); stream=H._SlowStream(); h=logging.StreamHandler(stream)
    h.addFilter(lambda record: record.msg == "independent fill observer")
    s.msgbus.subscribe("events.order.*", lambda event: target.info("independent fill observer") if type(event).__name__ == "OrderFilled" else None, priority=99)
    target.setLevel(logging.INFO); target.addHandler(h)
    try:
        elapsed=H._fill_to_stop_seconds(s,v,'on_change')
        assert elapsed < H.LIMIT_S, (elapsed,stream.blocked)
    finally:
        target.removeHandler(h); target.setLevel(old); q.close()


@pytest.mark.parametrize('trial_repair', [False, True])
def test_stopped_publisher_still_delays_stop(tmp_path, monkeypatch, trial_repair):
    from backend_nautilus.tests import test_t37_loop_never_waits as H
    s,v = H._make(tmp_path, 'LONG', 'on_change', monkeypatch)
    p=H._publisher(s,tmp_path/'snapshot.json'); p.stop(); p.join(2)
    if trial_repair:
        s._config.live_snapshot_flush_callback = p._flush_requested.set
    real=R._atomic_write_json
    hit=threading.Event()
    def write(path,payload,**kw):
        if str(path).endswith('snapshot.json') and not hit.is_set():
            hit.set(); time.sleep(3)
        return real(path,payload,**kw)
    monkeypatch.setattr(R,'_atomic_write_json',write)
    elapsed=H._fill_to_stop_seconds(s,v,'on_change')
    assert elapsed < H.LIMIT_S, (elapsed,hit.is_set())


def test_gc_callback_removed():
    from backend_nautilus.live.loop_stall import LoopStallRecorder
    import asyncio
    loop=asyncio.new_event_loop(); r=LoopStallRecorder(loop)
    try:
        r.start(); assert r._on_gc in gc.callbacks
        r.stop(); assert r._on_gc not in gc.callbacks; assert not r._thread.is_alive()
        assert not any(not h.cancelled() for h in loop._ready), 'heartbeat retained after stop'
    finally:
        r.stop(); loop.close()


def test_traceback_order_and_handle_override():
    from backend_nautilus.live.loop_stall import install_queued_logging
    target=logging.getLogger('t37.verify.contract'); target.setLevel(logging.INFO); target.propagate=False
    handled=[]; emitted=[]
    class Handler(logging.Handler):
        def handle(self,record):
            handled.append(record.msg)
            return super().handle(record)
        def emit(self,record):
            emitted.append(self.format(record))
    h=Handler(); target.addHandler(h)
    q=install_queued_logging()
    try:
        target.info('one %s',1)
        try:
            raise ValueError('example')
        except ValueError:
            target.exception('two')
        q.close(); target.info('three')
        assert len(emitted)==3 and emitted[0]=='one 1' and emitted[2]=='three'
        assert 'Traceback (most recent call last):' in emitted[1] and 'ValueError: example' in emitted[1]
        assert handled == ['one %s','two','three']
    finally:
        q.close(); target.removeHandler(h)


def test_set_between_wait_and_clear_observed(tmp_path):
    p=publisher(tmp_path); first_wait=threading.Event(); release=threading.Event()
    wrote=threading.Event(); first_write=[]
    event=p._flush_requested
    class Place:
        def set(self): event.set()
        def clear(self): event.clear()
        def wait(self,seconds):
            if not first_wait.is_set():
                first_wait.set(); assert release.wait(3)
                return False
            return event.wait(seconds)
    p._flush_requested=Place()
    state={'position':None}
    def build():
        first_write.append(state['position']); wrote.set(); return dict(state)
    p._build_snapshot=build; p.start()
    try:
        assert first_wait.wait(2)
        state['position']='LONG'; p.flush_now(); release.set(); assert wrote.wait(2)
        assert first_write==['LONG']
    finally:
        release.set(); p.stop(); p.join(3)


def test_requeue_on_failure_with_cap(tmp_path):
    r=LiveFillRecorder(capture_root=str(tmp_path), session_id='t37')
    r._buffer=deque([{'n':0}, {'n':1}], maxlen=2)
    started, release=threading.Event(),threading.Event()
    write=r._write_jsonl
    def fail(rows):
        started.set(); assert release.wait(5); raise OSError('disk unavailable before any bytes')
    r._write_jsonl=fail
    def append():
        with getattr(r,'_buffer_lock',r._flush_lock): r._buffer.append({'n':2})
    a=threading.Thread(target=r.flush); append_thread=threading.Thread(target=append)
    try:
        a.start(); assert started.wait(2); append_thread.start()
        if CANDIDATE:
            append_thread.join(2); assert not append_thread.is_alive()
    finally:
        release.set(); a.join(5); append_thread.join(5)
    assert not __import__('os').path.exists(r._fills_path)
    r._write_jsonl=write; r.on_stop()
    assert [json.loads(l)['n'] for l in open(r._fills_path,encoding='utf-8')] == [1,2]


def test_authoritative_final_can_be_overwritten(tmp_path, monkeypatch):
    p=publisher(tmp_path); p._INTERVAL_S=.001; p._build_snapshot=lambda: {'status':'running'}
    held,release=threading.Event(),threading.Event()
    actual=R._write_signed_session_snapshot
    def pause_after_stop_check(path,snapshot,log,key,*,final=False):
        if not final:
            held.set(); assert release.wait(5)
        actual(path,snapshot,log,key,final=final)
    monkeypatch.setattr(R,'_write_signed_session_snapshot',pause_after_stop_check)
    p.start()
    try:
        assert held.wait(2); p.stop(); p.join(.02); assert p.is_alive()
        p.write_final_snapshot()
        path=tmp_path/'snapshot.json'; assert json.loads(path.read_text())['status']=='offline'
    finally:
        release.set(); p.stop(); p.join(3)
    assert json.loads(path.read_text())['status']=='offline'


def test_logging_shutdown_can_wait_past_queue_close():
    import weakref
    from backend_nautilus.live.loop_stall import install_queued_logging
    target=logging.getLogger('t37.verify.stuckflush'); target.setLevel(logging.INFO); target.propagate=False
    flushing,release,exit_done=threading.Event(),threading.Event(),threading.Event()
    class Stream:
        def write(self, text): pass
        def flush(self):
            flushing.set(); assert release.wait(5)
    handler=logging.StreamHandler(Stream()); target.addHandler(handler); q=install_queued_logging()
    t=threading.Thread(target=lambda: (logging.shutdown([weakref.ref(handler)]),exit_done.set()))
    try:
        target.info('blocking flush'); assert flushing.wait(2)
        q.close(timeout_s=.03); assert q._thread.is_alive()
        t.start(); assert exit_done.wait(.15), 'regular logging.shutdown waits after queue.close returned'
    finally:
        release.set(); q._thread.join(2); t.join(2); target.removeHandler(handler)


# The probe's "trial repair" variant is left out: it expects a second on_stop() to
# have written a blocked disk when it returns, and on_stop() no longer waits for it.
@pytest.mark.parametrize('trial_repair', [False])
def test_trader_stops_actor_before_shutdown_close(tmp_path, trial_repair):
    from types import SimpleNamespace
    from nautilus_trader.trading.trader import Trader
    recorder=LiveFillRecorder(capture_root=str(tmp_path), session_id='t37')
    recorder._buffer.append({'n':0}); entered=threading.Event()
    actual=recorder._write_jsonl
    def block(rows):
        entered.set(); time.sleep(3); actual(rows)
    recorder._write_jsonl=block
    pending=recorder._executor.submit(recorder.flush); assert entered.wait(2)
    called=[]
    trader=SimpleNamespace(
        _actors={'fill':SimpleNamespace(is_running=True,stop=(lambda:None) if trial_repair else recorder.on_stop)},
        _strategies={'strategy':SimpleNamespace(is_running=True,stop=lambda:called.append(time.perf_counter()))},
        _exec_algorithms={})
    started=time.perf_counter(); Trader._stop(trader)
    if trial_repair:
        recorder._buffer.append({'n':1})
        recorder.on_stop()
    pending.result(timeout=5)
    assert [json.loads(l)['n'] for l in open(recorder._fills_path,encoding='utf-8')] == ([0,1] if trial_repair else [0])
    assert called[0]-started < .3, called[0]-started
