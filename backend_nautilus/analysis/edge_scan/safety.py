"""Host resource safeguards for research scans."""
from __future__ import annotations

import os
import sys
import threading


class InsufficientMemory(RuntimeError):
    """Available system memory is below the operator's minimum."""


def available_ram_bytes() -> int:
    import psutil
    return int(psutil.virtual_memory().available)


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

    def __init__(self, min_gb: float):
        self.min_gb = min_gb
        self._stop = threading.Event()
        self._failure: Exception | None = None
        self._thread = threading.Thread(target=self._monitor, daemon=True)

    def _monitor(self) -> None:
        while not self._stop.wait(0.5):
            try:
                check_free_ram(self.min_gb)
            except Exception as exc:
                self._failure = exc
                return

    def __enter__(self) -> "MemoryGuard":
        check_free_ram(self.min_gb)
        self._thread.start()
        return self

    def check(self) -> None:
        if self._failure is not None:
            raise self._failure
        check_free_ram(self.min_gb)

    def __exit__(self, *args: object) -> None:
        self._stop.set()
        self._thread.join()
