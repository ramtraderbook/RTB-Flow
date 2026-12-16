"""Host resource safeguards for research scans."""
from __future__ import annotations

import os
import sys
import threading
import time
from functools import lru_cache


class InsufficientMemory(RuntimeError):
    """Available system memory is below the operator's minimum."""


def available_ram_bytes() -> int:
    import psutil
    return int(psutil.virtual_memory().available)


@lru_cache(maxsize=1)
def _current_process():
    import psutil
    return psutil.Process()


def process_rss_bytes() -> int:
    return int(_current_process().memory_info().rss)


def check_free_ram(min_gb: float) -> None:
    available = available_ram_bytes()
    if available < min_gb * 1024**3:
        raise InsufficientMemory(
            f"available system RAM {available / 1024**3:.2f} GiB is below "
            f"the minimum {min_gb:g} GiB; scan aborted"
        )


def lower_priority() -> None:
    """Lower CPU priority, or warn if the platform cannot do so."""
    try:
        import psutil
        process = psutil.Process()
        if os.name == "nt":
            process.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        else:
            process.nice(min(19, process.nice() + 5))
    except Exception as exc:
        print(f"edge_scan: warning: low priority unavailable: {exc}", file=sys.stderr)


class MemoryGuard:
    """Latch low-memory observations; checkpoints stop work on the main thread."""

    interval_seconds = 0.25

    def __init__(self, min_gb: float, max_rss_gb: float = 5):
        self.min_gb = min_gb
        self.max_rss_gb = max_rss_gb
        self._stop = threading.Event()
        self._aborted = threading.Event()
        self._failure: Exception | None = None
        self._thread = threading.Thread(target=self._monitor, daemon=True)

    def _sample(self) -> None:
        try:
            check_free_ram(self.min_gb)
            rss = process_rss_bytes() / 1024**3
        except InsufficientMemory:
            raise
        except Exception as exc:
            raise InsufficientMemory(f"unable to monitor memory; scan aborted: {exc}") from exc
        if rss > self.max_rss_gb:
            raise InsufficientMemory(
                f"process RSS {rss:.2f} GiB exceeds the maximum {self.max_rss_gb:g} GiB; scan aborted"
            )

    def _monitor(self) -> None:
        deadline = time.monotonic() + self.interval_seconds
        while not self._stop.wait(max(0, deadline - time.monotonic())):
            try:
                self._sample()
            except InsufficientMemory as exc:
                self._failure = exc
                self._aborted.set()
                return
            deadline += self.interval_seconds

    def __enter__(self) -> "MemoryGuard":
        self._sample()
        self._thread.start()
        return self

    def check(self) -> None:
        if self._aborted.is_set():
            assert self._failure is not None
            raise self._failure
        self._sample()

    def __exit__(self, *args: object) -> None:
        self._stop.set()
        self._thread.join()
