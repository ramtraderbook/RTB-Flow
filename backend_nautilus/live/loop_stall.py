"""Live-session loop protection (T37/S6): stall recorder and queued logging.

Nothing here feeds indicators, signals or orders; only live sessions start it.
"""
from __future__ import annotations

import atexit
import gc
import itertools
import logging
import sys
import threading
import time
import traceback
from collections import deque
from typing import Any

logger = logging.getLogger("live.loop_stall")

STALL_THRESHOLD_S = 0.5
STALL_INTERVAL_S = 0.1
_KEPT_EPISODES = 8
LOG_QUEUE_LIMIT = 20_000
# Argument types that cannot change between the log call and the write.
_FIXED_ARGS = (str, int, float, bool, bytes, type(None))


def _windows_readers():
    """Return (thread_cpu(native_id), page_faults()) or two None readers."""
    if sys.platform != "win32":
        return (lambda _tid: None), (lambda: None)
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenThread.restype = wintypes.HANDLE
    kernel32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetThreadTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (f"s{i}", ctypes.c_size_t) for i in range(8)
        ]

    memory_info = kernel32.K32GetProcessMemoryInfo
    memory_info.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    handles: dict[int, Any] = {}

    def thread_cpu(native_id):
        handle = handles.get(native_id)
        if handle is None:
            handle = handles[native_id] = kernel32.OpenThread(0x0800, False, native_id)
        times = (ctypes.c_uint64 * 4)()
        refs = [ctypes.byref(times, 8 * i) for i in range(4)]
        if not handle or not kernel32.GetThreadTimes(handle, *refs):
            return None
        return (times[2] + times[3]) / 1e7

    def close_handles():
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        while handles:
            handle = handles.popitem()[1]
            if handle:
                kernel32.CloseHandle(handle)

    thread_cpu.close = close_handles

    def page_faults():
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        ok = memory_info(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
        return int(counters.faults) if ok else None

    return thread_cpu, page_faults


class LoopStallRecorder:
    """Daemon thread that records every time the loop stands still too long.

    The loop only rebinds two attributes per beat: no lock is shared with it.
    """

    def __init__(
        self, loop: Any, *, threshold_s: float = STALL_THRESHOLD_S,
        interval_s: float = STALL_INTERVAL_S,
    ) -> None:
        self._loop = loop
        self._threshold_s = float(threshold_s)
        self._interval_s = float(interval_s)
        self._beat: tuple[float, int, int] | None = None
        self._gaps: tuple[tuple[float, float], ...] = ()
        self._gap_count = 0
        self._episodes: tuple[dict, ...] = ()
        self._count = 0
        self._max_s = 0.0
        self._current: dict | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._handle: Any = None  # the scheduled beat
        self._thread_cpu, self._page_faults = _windows_readers()
        self._gc_started = 0.0
        self._gc_last: dict | None = None
        self._gc_running: int | None = None

    def _on_gc(self, phase: str, info: dict) -> None:
        if info.get("generation") != 2:
            return
        if phase == "start":
            self._gc_started = time.monotonic()
            self._gc_running = 2
        else:
            self._gc_running = None
            self._gc_last = {
                "ended_monotonic": time.monotonic(),
                "duration_s": round(time.monotonic() - self._gc_started, 3),
                "collected": info.get("collected"),
            }

    def _on_beat(self) -> None:
        if self._stop_event.is_set():
            return
        now = time.monotonic()
        previous = self._beat
        self._beat = (now, threading.get_ident(), threading.get_native_id())
        if previous is not None and now - previous[0] > self._threshold_s + self._interval_s:
            self._gap_count += 1
            self._gaps = (*self._gaps, (previous[0], now))[-_KEPT_EPISODES:]
        self._handle = self._loop.call_later(self._interval_s, self._on_beat)

    def _sample(self, native_id: int) -> dict:
        return {
            "process_cpu": time.process_time(),
            "thread_cpu": self._thread_cpu(native_id),
            "page_faults": self._page_faults(),
        }

    def _capture(self, beat, base: dict, watcher_gap_s: float) -> dict:
        frame = sys._current_frames().get(beat[1])
        stack = "".join(traceback.format_stack(frame)) if frame is not None else None
        return {
            "started": beat[0], "base": base, "stack": stack,
            "watcher_gap_s": watcher_gap_s,
            "gc_running_generation": self._gc_running,
            "gc_count": list(gc.get_count()),
        }

    def _finish(self, start: float, end: float, native_id: int, base: dict) -> None:
        current = self._current
        if current is None or current["started"] != start:
            current = {
                "stack": None, "base": base, "watcher_gap_s": None,
                "gc_running_generation": None, "gc_count": list(gc.get_count()),
            }
        self._current = None
        now = self._sample(native_id)
        first = current["base"]

        def delta(key):
            if now[key] is None or first[key] is None:
                return None
            return round(now[key] - first[key], 3)

        gc_last = self._gc_last
        if gc_last is not None and gc_last["ended_monotonic"] < start:
            gc_last = None
        episode = {
            "at_utc": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ",
                time.gmtime(time.time() - (time.monotonic() - start)),
            ),
            "duration_s": round(end - start, 3),
            "process_cpu_s": delta("process_cpu"),
            "loop_thread_cpu_s": delta("thread_cpu"),
            "page_faults": delta("page_faults"),
            "watcher_max_gap_s": current["watcher_gap_s"],
            "gc_running_generation": current["gc_running_generation"],
            "gc_count": current["gc_count"],
            "gc_full_collection_s": None if gc_last is None else gc_last["duration_s"],
            "stack": current["stack"],
        }
        self._count += 1
        self._max_s = max(self._max_s, episode["duration_s"])
        self._episodes = (*self._episodes, episode)[-_KEPT_EPISODES:]
        logger.warning(
            "Event loop stood still %.3f s (process CPU %s s, loop thread CPU %s s, "
            "page faults %s, watcher max gap %s s, full GC %s s, GC running gen %s, "
            "GC counts %s). Loop thread stack:\n%s",
            episode["duration_s"], episode["process_cpu_s"],
            episode["loop_thread_cpu_s"], episode["page_faults"],
            episode["watcher_max_gap_s"], episode["gc_full_collection_s"],
            episode["gc_running_generation"], episode["gc_count"],
            episode["stack"] or "not captured: the recorder thread did not run "
            "either (GIL held or the whole process not scheduled)",
        )

    def _run(self) -> None:
        base: dict | None = None
        seen_gaps = 0
        last_poll = time.monotonic()
        max_poll_gap = 0.0
        while not self._stop_event.wait(self._interval_s):
            try:
                now = time.monotonic()
                max_poll_gap = max(max_poll_gap, now - last_poll)
                last_poll = now
                beat = self._beat
                if beat is None:
                    continue
                new = min(self._gap_count - seen_gaps, len(self._gaps))
                if new > 0:
                    for start, end in self._gaps[-new:]:
                        self._finish(start, end, beat[2], base or self._sample(beat[2]))
                    seen_gaps = self._gap_count
                    base = None
                age = now - beat[0]
                if age > self._threshold_s + self._interval_s:
                    if self._current is None or self._current["started"] != beat[0]:
                        self._current = self._capture(
                            beat, base or self._sample(beat[2]), round(max_poll_gap, 3),
                        )
                    else:
                        self._current["watcher_gap_s"] = round(max_poll_gap, 3)
                elif age <= 2 * self._interval_s:
                    base = self._sample(beat[2])
                    max_poll_gap = 0.0
            except Exception:
                logger.debug("Loop stall recorder error", exc_info=True)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        gc.callbacks.append(self._on_gc)
        self._handle = self._loop.call_soon_threadsafe(self._on_beat)
        self._thread = threading.Thread(
            target=self._run, name="LoopStallRecorder", daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._handle is not None:
            self._handle.cancel()
        if self._on_gc in gc.callbacks:
            gc.callbacks.remove(self._on_gc)
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        close = getattr(self._thread_cpu, "close", None)
        if close is not None and (self._thread is None or not self._thread.is_alive()):
            close()

    def stats(self) -> dict[str, Any]:
        current, beat = self._current, self._beat
        in_progress = None
        if current is not None and beat is not None and current["started"] == beat[0]:
            in_progress = {
                "for_s": round(time.monotonic() - current["started"], 3),
                "stack": current["stack"],
            }
        return {
            "threshold_s": self._threshold_s,
            "count": self._count,
            "max_s": self._max_s,
            "episodes": list(self._episodes),
            "in_progress": in_progress,
        }


class _LogQueue:
    """Bounded FIFO of log records; over the limit the least severe drop first.

    `put(None)` asks the writer to end: `get` returns None only once the queue
    is empty, and from then on `put` refuses, so no accepted record is lost.
    """

    LEVELS = ("DEBUG", "INFO", "WARNING", "CRITICAL")

    def __init__(self, limit: int) -> None:
        self._ready = threading.Condition()
        self._lanes = tuple(deque() for _ in self.LEVELS)
        self._sequence = itertools.count()
        self._limit = limit
        self._size = 0
        self._closing = False
        self._done = False
        self._dropped = [0] * len(self.LEVELS)

    def put(self, item) -> bool:
        with self._ready:
            if item is None:
                self._closing = True
            elif self._done:
                return False
            else:
                level = item[1].levelno
                rank = sum(level >= bound for bound in (
                    logging.INFO, logging.WARNING, logging.CRITICAL))
                self._lanes[rank].append((next(self._sequence), item))
                self._size += 1
                if self._size > self._limit:
                    rank, lane = next((i, x) for i, x in enumerate(self._lanes) if x)
                    lane.popleft()
                    self._size -= 1
                    self._dropped[rank] += 1
            self._ready.notify()
            return True

    def get(self):
        with self._ready:
            while not self._size and not self._closing:
                self._ready.wait()
            if not self._size:
                self._done = True
                return None
            lane = min((x for x in self._lanes if x), key=lambda x: x[0][0])
            self._size -= 1
            return lane.popleft()[1]

    def empty(self) -> bool:
        return not self._size

    def take_dropped(self) -> list[int]:
        with self._ready:
            dropped, self._dropped = self._dropped, [0] * len(self.LEVELS)
        return dropped


class QueuedLogging:
    """Write every log handler from one thread, in the order logged.

    The caller only queues the record: it never takes a handler lock nor waits
    for the stream. Handlers added later with `addHandler` are covered too.
    """

    def __init__(self) -> None:
        self._queue = _LogQueue(LOG_QUEUE_LIMIT)
        # handler -> (its own handle, the instance attribute it had before)
        self._handlers: dict[logging.Handler, tuple] = {}
        self._wrap_lock = threading.Lock()
        self._closed = False
        self._restored = False
        self._thread = threading.Thread(target=self._write, name="LogWriter", daemon=True)
        self._thread.start()
        add_handler = self._previous_add_handler = logging.Logger.addHandler

        def add_queued_handler(target, handler):
            self._wrap(handler)
            add_handler(target, handler)

        self._add_handler = logging.Logger.addHandler = add_queued_handler
        for item in [logging.getLogger()] + list(logging.Logger.manager.loggerDict.values()):
            for handler in getattr(item, "handlers", ()):
                self._wrap(handler)
        atexit.register(self.close)

    def _wrap(self, handler: logging.Handler) -> None:
        with self._wrap_lock:
            if self._restored or handler in self._handlers:
                return
            original = handler.handle
            self._handlers[handler] = (original, handler.__dict__.get("handle"))
            handler.handle = self._queued_handle(handler, original)

    def _queued_handle(self, handler: logging.Handler, original):
        def handle(record: logging.LogRecord):
            args = record.args
            fixed = type(record.msg) is str and (not args or (
                type(args) is tuple and all(type(a) in _FIXED_ARGS for a in args)))
            if not fixed:
                try:
                    record.msg, record.args = record.getMessage(), None
                except Exception:
                    handler.handleError(record)
                    return False
            if self._queue.put((handler, record)) is False:
                return original(record)  # the writer has finished
            return True

        return handle

    def _write(self) -> None:
        records = self._queue
        while True:
            item = records.get()
            if item is None:
                break
            handler, record = item
            try:
                self._handlers[handler][0](record)
            except Exception:
                handler.handleError(record)
            if records.empty():
                self._report_dropped(records)
        self._restore()

    def _report_dropped(self, records: _LogQueue) -> None:
        dropped = records.take_dropped()
        if any(dropped):
            logger.warning(
                "Log queue was full (a log sink blocked): %d records dropped (%s).",
                sum(dropped),
                ", ".join(f"{name}={n}" for name, n in zip(_LogQueue.LEVELS, dropped) if n),
            )

    def _restore(self) -> None:
        with self._wrap_lock:
            self._restored = True
            if logging.Logger.addHandler is self._add_handler:
                logging.Logger.addHandler = self._previous_add_handler
            for handler, (_, previous) in self._handlers.items():
                if previous is None:
                    handler.__dict__.pop("handle", None)
                else:
                    handler.handle = previous

    def close(self, timeout_s: float = 30.0) -> None:
        """Write everything queued and give the handlers back."""
        if self._closed:
            return
        self._closed = True
        self._queue.put(None)
        self._thread.join(timeout=timeout_s)
        if self._thread.is_alive():
            # A sink is still blocked: logging.shutdown() at exit must not wait for it.
            with self._wrap_lock:
                for handler in self._handlers:
                    self._release_from_shutdown(handler)

    def _release_from_shutdown(self, handler: logging.Handler) -> None:
        def while_free(call):
            def guarded():
                if not self._thread.is_alive() or threading.current_thread() is self._thread:
                    call()
            return guarded

        handler.flush = while_free(handler.flush)
        handler.close = while_free(handler.close)
        handler.lock = threading.RLock()  # the writer keeps holding the old one


def install_queued_logging() -> QueuedLogging:
    return QueuedLogging()
