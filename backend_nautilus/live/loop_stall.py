"""Live-session loop protection (T37/S6): stall recorder and queued logging.

Nothing here feeds indicators, signals or orders; only live sessions start it.
"""
from __future__ import annotations

import atexit
import gc
import itertools
import logging
import os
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

_PRIORITY_ENV = "RTB_LIVE_ABOVE_NORMAL"
_PRIORITY_NAMES = {
    0x40: "IDLE_PRIORITY_CLASS",
    0x4000: "BELOW_NORMAL_PRIORITY_CLASS",
    0x20: "NORMAL_PRIORITY_CLASS",
    0x8000: "ABOVE_NORMAL_PRIORITY_CLASS",
    0x80: "HIGH_PRIORITY_CLASS",
    0x100: "REALTIME_PRIORITY_CLASS",
}
_ABOVE_NORMAL = 0x8000
_LEFT_BELOW_NORMAL = (0x40, 0x4000)
_LEFT_ABOVE_NORMAL = (0x80, 0x100)


def _priority_label(value: int) -> str:
    name = _PRIORITY_NAMES.get(value)
    return f"{name} (0x{value:x})" if name else f"UNKNOWN (0x{value:x})"


def _load_priority_api():
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE
    kernel32.GetCurrentProcess.restype = handle
    kernel32.GetPriorityClass.argtypes = [handle]
    kernel32.GetPriorityClass.restype = wintypes.DWORD
    kernel32.SetPriorityClass.argtypes = [handle, wintypes.DWORD]
    kernel32.SetPriorityClass.restype = wintypes.BOOL

    def get_priority():
        return int(kernel32.GetPriorityClass(kernel32.GetCurrentProcess()))

    def set_priority(value):
        return bool(kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), value))

    return get_priority, set_priority


def raise_live_priority() -> None:
    """Best-effort ABOVE_NORMAL for a live session process on Windows only."""
    if sys.platform != "win32":
        return
    try:
        get_priority, set_priority = _load_priority_api()
        before = get_priority()
    except Exception as exc:
        logger.warning(
            "Process priority class: before/after unavailable (%s); left unchanged.",
            exc,
        )
        return
    before_text = _priority_label(before)
    disabled = os.environ.get(_PRIORITY_ENV, "").strip().lower() in (
        "0", "false", "no", "off")
    if disabled:
        logger.info(
            "Process priority class: before %s, after %s; disabled by %s=%s.",
            before_text, before_text, _PRIORITY_ENV, os.environ.get(_PRIORITY_ENV),
        )
        return
    if before in _LEFT_BELOW_NORMAL:
        logger.info(
            "Process priority class: before %s, after %s; left unchanged "
            "(started below normal).", before_text, before_text,
        )
        return
    if before in _LEFT_ABOVE_NORMAL:
        logger.info(
            "Process priority class: before %s, after %s; left unchanged "
            "(already above normal).", before_text, before_text,
        )
        return
    if before == _ABOVE_NORMAL:
        logger.info(
            "Process priority class: before %s, after %s; already above normal.",
            before_text, before_text,
        )
        return
    try:
        ok = set_priority(_ABOVE_NORMAL)
        after = get_priority()
    except Exception as exc:
        try:
            after = get_priority()
        except Exception:
            after = before
        logger.warning(
            "Process priority class: before %s, after %s; raise failed (%s).",
            before_text, _priority_label(after), exc,
        )
        return
    after_text = _priority_label(after)
    if ok:
        logger.info(
            "Process priority class: before %s, after %s.", before_text, after_text)
    else:
        logger.warning(
            "Process priority class: before %s, after %s; raise failed.",
            before_text, after_text)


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


def _system_times_reader():
    """Return a reader of cumulative (idle, total) system time ticks, or None."""
    if sys.platform != "win32":
        return lambda: None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class FileTime(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    kernel32.GetSystemTimes.argtypes = [ctypes.POINTER(FileTime)] * 3
    kernel32.GetSystemTimes.restype = wintypes.BOOL

    def system_times():
        idle, kernel, user = FileTime(), FileTime(), FileTime()
        ok = kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        if not ok:
            return None

        def ticks(value):
            return (value.high << 32) | value.low

        return ticks(idle), ticks(kernel) + ticks(user)

    return system_times


_THREAD_STATES = {
    0: "Initialized", 1: "Ready", 2: "Running", 3: "Standby",
    4: "Terminated", 5: "Waiting", 6: "Transition", 7: "DeferredReady",
    8: "GateWaitObsolete", 9: "WaitingForProcessInSwap",
}
_WAIT_REASONS = {
    0: "Executive", 1: "FreePage", 2: "PageIn", 3: "PoolAllocation",
    4: "DelayExecution", 5: "Suspended", 6: "UserRequest", 7: "WrExecutive",
    8: "WrFreePage", 9: "WrPageIn", 10: "WrPoolAllocation",
    11: "WrDelayExecution", 12: "WrSuspended", 13: "WrUserRequest",
    14: "WrEventPair", 15: "WrQueue", 16: "WrLpcReceive", 17: "WrLpcReply",
    18: "WrVirtualMemory", 19: "WrPageOut", 20: "WrRendezvous",
    21: "WrKeyedEvent", 22: "WrTerminated", 23: "WrProcessInSwap",
    24: "WrCpuRateControl", 25: "WrCalloutStack", 26: "WrKernel",
    27: "WrResource", 28: "WrPushLock", 29: "WrMutex", 30: "WrQuantumEnd",
    31: "WrDispatchInt", 32: "WrPreempted", 33: "WrYieldExecution",
    34: "WrFastMutex", 35: "WrGuardedMutex", 36: "WrRundown",
    37: "WrAlertByThreadId", 38: "WrDeferredPreempt", 39: "WrPhysicalFault",
    40: "WrIoRing", 41: "WrMdlCache", 42: "WrRcu",
}


def _load_ntdll():
    """Return a query(native_id) using NtQuerySystemInformation, or raise."""
    import ctypes
    from ctypes import wintypes

    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise OSError("unsupported architecture")

    class LargeInteger(ctypes.Structure):
        _fields_ = [("QuadPart", ctypes.c_int64)]

    class UnicodeString(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
            ("Buffer", ctypes.c_void_p),
        ]

    class ClientId(ctypes.Structure):
        _fields_ = [("UniqueProcess", ctypes.c_void_p),
                    ("UniqueThread", ctypes.c_void_p)]

    class ThreadInformation(ctypes.Structure):
        _fields_ = [
            ("KernelTime", LargeInteger), ("UserTime", LargeInteger),
            ("CreateTime", LargeInteger), ("WaitTime", wintypes.ULONG),
            ("StartAddress", ctypes.c_void_p), ("ClientId", ClientId),
            ("Priority", wintypes.LONG), ("BasePriority", wintypes.LONG),
            ("ContextSwitches", wintypes.ULONG),
            ("ThreadState", wintypes.ULONG), ("WaitReason", wintypes.ULONG),
        ]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [
            ("NextEntryOffset", wintypes.ULONG),
            ("NumberOfThreads", wintypes.ULONG),
            ("WorkingSetPrivateSize", LargeInteger),
            ("HardFaultCount", wintypes.ULONG),
            ("NumberOfThreadsHighWatermark", wintypes.ULONG),
            ("CycleTime", ctypes.c_ulonglong),
            ("CreateTime", LargeInteger), ("UserTime", LargeInteger),
            ("KernelTime", LargeInteger), ("ImageName", UnicodeString),
            ("BasePriority", wintypes.LONG),
            ("UniqueProcessId", ctypes.c_void_p),
            ("InheritedFromUniqueProcessId", ctypes.c_void_p),
            ("HandleCount", wintypes.ULONG), ("SessionId", wintypes.ULONG),
            ("UniqueProcessKey", ctypes.c_void_p),
            ("PeakVirtualSize", ctypes.c_size_t),
            ("VirtualSize", ctypes.c_size_t),
            ("PageFaultCount", wintypes.ULONG),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivatePageCount", ctypes.c_size_t),
            ("ReadOperationCount", LargeInteger),
            ("WriteOperationCount", LargeInteger),
            ("OtherOperationCount", LargeInteger),
            ("ReadTransferCount", LargeInteger),
            ("WriteTransferCount", LargeInteger),
            ("OtherTransferCount", LargeInteger),
        ]

    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    query_system = ntdll.NtQuerySystemInformation
    query_system.argtypes = [
        wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    query_system.restype = wintypes.LONG
    process_size = ctypes.sizeof(ProcessInformation)
    thread_size = ctypes.sizeof(ThreadInformation)
    pid = os.getpid()

    def query(native_id):
        size = 1 << 20
        for _ in range(5):
            buffer = ctypes.create_string_buffer(size)
            returned = wintypes.ULONG(0)
            status = query_system(
                5, buffer, size, ctypes.byref(returned)) & 0xFFFFFFFF
            if status == 0:
                break
            if status == 0xC0000004 and returned.value > size:
                size = min(max(returned.value + 65536, size * 2), 64 << 20)
                continue
            return None
        else:
            return None
        base = ctypes.addressof(buffer)
        offset = 0
        while offset + process_size <= size:
            process = ProcessInformation.from_address(base + offset)
            if (process.UniqueProcessId or 0) == pid:
                hard_faults = int(process.HardFaultCount)
                threads_at = base + offset + process_size
                for index in range(int(process.NumberOfThreads)):
                    thread = ThreadInformation.from_address(
                        threads_at + index * thread_size)
                    if (thread.ClientId.UniqueThread or 0) == native_id:
                        state = int(thread.ThreadState)
                        reason = int(thread.WaitReason)
                        return {
                            "state": _THREAD_STATES.get(state, f"Unknown({state})"),
                            "wait_reason": _WAIT_REASONS.get(
                                reason, f"Unknown({reason})"),
                            "hard_faults": hard_faults,
                        }
                return None
            next_offset = int(process.NextEntryOffset)
            if next_offset <= 0:
                break
            offset += next_offset
        return None

    return query


def _thread_state_reader():
    if sys.platform != "win32":
        return lambda _native_id: None
    try:
        query = _load_ntdll()
    except Exception:
        return lambda _native_id: None

    def reader(native_id):
        try:
            return query(native_id)
        except Exception:
            return None

    return reader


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
        self._system_times = _system_times_reader()
        self._thread_state = _thread_state_reader()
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
        system = self._system_times()
        return {
            "process_cpu": time.process_time(),
            "thread_cpu": self._thread_cpu(native_id),
            "page_faults": self._page_faults(),
            "machine_idle": None if system is None else system[0],
            "machine_total": None if system is None else system[1],
        }

    def _capture(self, beat, base: dict, watcher_gap_s: float) -> dict:
        frame = sys._current_frames().get(beat[1])
        stack = "".join(traceback.format_stack(frame)) if frame is not None else None
        return {
            "started": beat[0], "base": base, "stack": stack,
            "watcher_gap_s": watcher_gap_s,
            "gc_running_generation": self._gc_running,
            "gc_count": list(gc.get_count()),
            "thread_states": {}, "wait_reasons": {},
            "later_stacks": [], "last_stack": stack,
            "hard_fault_base": None, "hard_fault_last": None,
            "thread_state_query_ms": 0.0,
        }

    def _poll_state(self, current: dict, beat) -> None:
        started = time.perf_counter()
        try:
            info = self._thread_state(beat[2])
        except Exception:
            info = None
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        current["thread_state_query_ms"] = max(
            current.get("thread_state_query_ms", 0.0), elapsed_ms)
        if info is None:
            state = "unknown"
            wait_reason = None
        else:
            state = info.get("state") or "unknown"
            wait_reason = info.get("wait_reason") if state == "Waiting" else None
            hard = info.get("hard_faults")
            if hard is not None:
                if current.get("hard_fault_base") is None:
                    current["hard_fault_base"] = hard
                current["hard_fault_last"] = hard
        states = current.setdefault("thread_states", {})
        states[state] = states.get(state, 0) + 1
        if state == "Waiting" or state == "unknown":
            reason = wait_reason or "unknown"
            reasons = current.setdefault("wait_reasons", {})
            reasons[reason] = reasons.get(reason, 0) + 1
        frame = sys._current_frames().get(beat[1])
        stack = "".join(traceback.format_stack(frame)) if frame is not None else None
        if stack is not None and stack != current.get("last_stack"):
            current["last_stack"] = stack
            later = current.setdefault("later_stacks", [])
            if len(later) < 2:
                later.append(stack)

    def _finish(self, start: float, end: float, native_id: int, base: dict) -> None:
        current = self._current
        if current is None or current["started"] != start:
            current = {
                "stack": None, "base": base, "watcher_gap_s": None,
                "gc_running_generation": None, "gc_count": list(gc.get_count()),
                "thread_states": {}, "wait_reasons": {},
                "later_stacks": [], "hard_fault_base": None,
                "hard_fault_last": None, "thread_state_query_ms": 0.0,
            }
        self._current = None
        now = self._sample(native_id)
        first = current["base"]

        def delta(key):
            if now[key] is None or first[key] is None:
                return None
            return round(now[key] - first[key], 3)

        machine_cpu_pct = None
        idle0, total0 = first.get("machine_idle"), first.get("machine_total")
        idle1, total1 = now.get("machine_idle"), now.get("machine_total")
        if None not in (idle0, total0, idle1, total1):
            total_delta = total1 - total0
            if total_delta > 0:
                busy = (total_delta - (idle1 - idle0)) / total_delta
                machine_cpu_pct = round(100.0 * max(0.0, min(1.0, busy)), 1)

        hard_base = current.get("hard_fault_base")
        hard_last = current.get("hard_fault_last")
        hard_page_faults = (
            None if hard_base is None or hard_last is None
            else max(0, int(hard_last - hard_base)))
        thread_states = dict(current.get("thread_states") or {})
        wait_reasons = dict(current.get("wait_reasons") or {})
        later_stacks = list(current.get("later_stacks") or [])
        thread_query_ms = round(current.get("thread_state_query_ms", 0.0), 3)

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
            "hard_page_faults": hard_page_faults,
            "thread_states": thread_states,
            "wait_reasons": wait_reasons,
            "thread_state_query_ms": thread_query_ms,
            "later_stacks": later_stacks,
            "machine_cpu_pct": machine_cpu_pct,
            "watcher_max_gap_s": current["watcher_gap_s"],
            "gc_running_generation": current["gc_running_generation"],
            "gc_count": current["gc_count"],
            "gc_full_collection_s": None if gc_last is None else gc_last["duration_s"],
            "stack": current["stack"],
        }
        self._count += 1
        self._max_s = max(self._max_s, episode["duration_s"])
        self._episodes = (*self._episodes, episode)[-_KEPT_EPISODES:]
        machine_text = (
            "unknown" if machine_cpu_pct is None else f"{machine_cpu_pct:.1f}%")
        stack_text = episode["stack"] or (
            "not captured: the recorder thread did not run either "
            "(GIL held or the whole process not scheduled)")
        if later_stacks:
            stack_text += "\nLater stacks while still stalled:\n" + "\n---\n".join(
                later_stacks)
        logger.warning(
            "Event loop stood still %.3f s (process CPU %s s, loop thread CPU %s s, "
            "page faults %s, hard page faults %s, machine CPU %s, thread states %s, "
            "wait reasons %s, state query max %s ms, watcher max gap %s s, full GC %s s, "
            "GC running gen %s, GC counts %s). Loop thread stack:\n%s",
            episode["duration_s"], episode["process_cpu_s"],
            episode["loop_thread_cpu_s"], episode["page_faults"],
            episode["hard_page_faults"], machine_text, thread_states, wait_reasons,
            thread_query_ms, episode["watcher_max_gap_s"],
            episode["gc_full_collection_s"], episode["gc_running_generation"],
            episode["gc_count"], stack_text,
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
                    self._poll_state(self._current, beat)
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
