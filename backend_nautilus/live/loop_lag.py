"""Cheap per-session event-loop lag measurement (max and p99 in ms).

A daemon thread schedules one tiny callback on the node's owning loop at a
fixed interval and records how long the loop takes to run it.  Histogram bins
bound memory regardless of session length; no data-path decision reads this.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Any


class LoopLagMonitor:
    def __init__(
        self,
        loop: Any,
        *,
        interval_s: float = 0.1,
        max_bin_ms: int = 1000,
    ) -> None:
        if loop is None or getattr(loop, "is_closed", lambda: False)():
            raise ValueError("an open owning loop is required")
        try:
            interval = float(interval_s)
        except (TypeError, ValueError) as exc:
            raise ValueError("interval_s must be positive") from exc
        if not math.isfinite(interval) or interval <= 0.0:
            raise ValueError("interval_s must be positive")
        if type(max_bin_ms) is not int or max_bin_ms < 10:
            raise ValueError("max_bin_ms must be an integer >= 10")
        self._loop = loop
        self._interval_s = max(0.01, interval)
        self._max_bin_ms = max_bin_ms
        self._bins = [0] * max_bin_ms
        self._overflow = 0
        self._samples = 0
        self._max_ms = 0.0
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def record(self, latency_ms: float) -> None:
        try:
            value = float(latency_ms)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value) or value < 0.0:
            return
        with self._lock:
            self._record_locked(value)

    def _record_locked(self, value: float) -> None:
        self._samples += 1
        if value > self._max_ms:
            self._max_ms = value
        index = int(value)
        if index >= self._max_bin_ms:
            self._overflow += 1
        else:
            self._bins[index] += 1

    def _on_callback(self, started_perf: float, done: threading.Event) -> None:
        value = (time.perf_counter() - started_perf) * 1000.0
        with self._lock:
            self._record_locked(max(0.0, value))
        done.set()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            done = threading.Event()
            started = time.perf_counter()
            try:
                self._loop.call_soon_threadsafe(self._on_callback, started, done)
            except RuntimeError:
                break
            deadline = time.monotonic() + max(2.0, self._interval_s * 20.0)
            while not done.is_set() and not self._stop_event.is_set():
                if time.monotonic() >= deadline:
                    break
                done.wait(timeout=0.05)
            if self._stop_event.wait(self._interval_s):
                break

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="LoopLagMonitor", daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=1.0)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            samples = self._samples
            max_ms = self._max_ms
            bins = list(self._bins)
            overflow = self._overflow
        if samples <= 0:
            return {"max_ms": 0.0, "p99_ms": 0.0, "samples": 0}
        target = max(1, math.ceil(samples * 0.99))
        cumulative = 0
        p99_ms = float(self._max_bin_ms)
        for index, count in enumerate(bins):
            cumulative += count
            if cumulative >= target:
                p99_ms = float(index)
                break
        else:
            if overflow:
                p99_ms = float(self._max_bin_ms)
        return {
            "max_ms": round(float(max_ms), 3),
            "p99_ms": round(float(p99_ms), 3),
            "samples": int(samples),
        }
