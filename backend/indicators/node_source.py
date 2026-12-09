"""Cliente aislado del nodo de indicadores de Data."""

import json
import logging
import os
import threading
import time
from urllib.request import urlopen

logger = logging.getLogger(__name__)


def resolve_indicator_source(environ=os.environ) -> str:
    source = environ.get("RTB_DATA_INDICATOR_SOURCE", "node")
    if source != "node":
        raise ValueError("legacy/shadow sources were removed; recovery tag archive/data-legacy-3x-before-removal")
    return source


class NodeSnapshotClient:
    def __init__(self):
        self.url = os.environ.get("RTB_INDICATOR_NODE_URL", "http://127.0.0.1:8002").rstrip("/")
        self.stale_s = float(os.environ.get("RTB_INDICATOR_NODE_STALE_S", "15"))
        self._lock = threading.Lock()
        self._snapshot = None
        self._last_success = None
        self._error = None
        self._last_warning = None
        self._stop = threading.Event()
        self._thread = None

    def poll_once(self):
        try:
            deadline = time.monotonic() + 1.5
            with urlopen(self.url + "/snapshot", timeout=1.5) as response:
                chunks = []
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Indicator node snapshot deadline exceeded")
                    if hasattr(response, 'fp'):
                        response.fp.raw._sock.settimeout(remaining)
                        chunk = response.read1(65536)
                    else:
                        # In-memory response doubles have no underlying socket.
                        chunk = response.read(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    if hasattr(response, 'isclosed') and response.isclosed():
                        break
                snapshot = json.loads(b''.join(chunks))
            if (not isinstance(snapshot, dict) or type(snapshot.get("schema")) is not int
                    or snapshot["schema"] != 1 or not isinstance(snapshot.get("values"), dict)
                    or type(snapshot.get("seq")) is not int
                    or type(snapshot.get("last_trade_ts_ms")) is not int):
                raise ValueError("Invalid indicator node snapshot")
            with self._lock:
                self._snapshot = snapshot
                self._last_success = time.monotonic()
                self._error = None
        except Exception as exc:
            now = time.monotonic()
            with self._lock:
                self._error = str(exc) or type(exc).__name__
                warn = self._last_warning is None or now - self._last_warning >= 60
                if warn:
                    self._last_warning = now
            if warn:
                logger.warning("Indicator node poll failed: %s", exc)

    def _state_locked(self, newest_exchange_ts_ms):
        snapshot = self._snapshot
        if snapshot is None:
            return {"fresh": False, "seq": None, "last_trade_ts_ms": None,
                    "age_ms": None, "error": self._error}
        poll_age = int((time.monotonic() - self._last_success) * 1000)
        age = (poll_age if newest_exchange_ts_ms is None else
               max(poll_age, newest_exchange_ts_ms - snapshot["last_trade_ts_ms"]))
        return {"fresh": age <= self.stale_s * 1000, "seq": snapshot["seq"],
                "last_trade_ts_ms": snapshot["last_trade_ts_ms"], "age_ms": age,
                "error": self._error}

    def state(self, newest_exchange_ts_ms: int | None) -> dict:
        with self._lock:
            return self._state_locked(newest_exchange_ts_ms)

    def snapshot(self, newest_exchange_ts_ms):
        """Return freshness and values atomically, never stale values."""
        with self._lock:
            state = self._state_locked(newest_exchange_ts_ms)
            values = dict(self._snapshot['values']) if state['fresh'] else {}
            return state, values

    def values_or_none(self, keys, newest_exchange_ts_ms):
        with self._lock:
            state = self._state_locked(newest_exchange_ts_ms)
            values = self._snapshot["values"] if state["fresh"] else {}
            return {key: values.get(key) for key in keys}

    def start(self, loop_interval_s=2.0):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            def run():
                while not self._stop.is_set():
                    self.poll_once()
                    if self._stop.wait(loop_interval_s):
                        break
            self._thread = threading.Thread(target=run, daemon=True, name="indicator-node-poll")
            self._thread.start()

    def stop(self):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3.0)
            if thread.is_alive():
                logger.warning("Indicator node poll thread still alive after shutdown timeout")
