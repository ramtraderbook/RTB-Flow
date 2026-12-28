"""Persistent UTC-day daily-loss ledger for real live execution lanes.

S4 (real-operation backend): the daily loss budget belongs to the whole UTC
day and to the whole lane account, not to one process run or one session id.
It sums realized results (already net of fees and booked funding in the
strategy ledger) and the open loss of the current position at the newest
price.

Design choices:
  - One ledger file per (lane, account).  ``lane`` is ``testnet`` or
    ``mainnet`` (never shared); ``account`` identifies the venue account.
  - Days are keyed by the UTC day of the EXCHANGE timestamp of the event that
    realized the result, never by wall-clock.
  - All writes are atomic (same-directory temp file + fsync + os.replace).
  - Opening a ledger takes an exclusive, non-blocking process lock.  Two
    armed sessions for the same lane+account at the same time therefore do
    NOT share a running budget: the second one is refused at arm time.  This
    is the simpler of the two allowed behaviours (share or refuse) and also
    makes "locked by another live process" refuse to arm deterministic.
  - A missing ledger is a clean zero.  An unreadable/corrupt file, a ledger
    whose day or update timestamp is in the future, and a lock held by
    another live process all raise ``DailyLossLedgerError`` so the runner
    refuses to arm.
  - Updates happen only when a realized result is booked (a trade close /
    partial close), never on the 0.5 s decision loop: ``used_loss`` is an
    in-memory constant-time computation with no disk access.
  - From ``begin_session`` on, one writer thread persists the latest state and
    the caller never waits for the disk (T37).  ``begin_session`` first marks
    the file, synchronously; only a clean ``close`` removes the mark.  A ledger
    opened with the mark (the process died or did not end in order) may miss a
    result, so the current UTC day is refused unless the operator declares it.
"""
from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

_log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
FUTURE_SKEW_S = 300.0


class DailyLossLedgerError(RuntimeError):
    """Base error: the runner must refuse to arm when this is raised."""


class DailyLossLedgerUnreadable(DailyLossLedgerError):
    """The ledger file exists but cannot be parsed/validated."""


class DailyLossLedgerFuture(DailyLossLedgerError):
    """The ledger contains a day or timestamp from the future."""


class DailyLossLedgerLocked(DailyLossLedgerError):
    """Another live process (or session) already owns this lane+account."""


# In-process guard: OS advisory locks on some platforms are per-process, so a
# second handle opened in the SAME process could otherwise appear free.
_HELD_PATHS: set[str] = set()
_HELD_PATHS_LOCK = threading.Lock()

_VALID_LANES = frozenset({"testnet", "mainnet"})


def utc_day_for_ts_ns(exchange_ts_ns: Optional[int], *, now_fn: Callable[[], float] = time.time) -> str:
    """UTC YYYY-MM-DD for an exchange timestamp in nanoseconds.

    Falls back to the current UTC day only when no exchange timestamp is
    available (e.g. startup/snapshot before the first trade).
    """
    if exchange_ts_ns is not None:
        try:
            ts = float(exchange_ts_ns)
            if math.isfinite(ts) and ts > 0:
                # Normalize the supported epoch scales: ns (~1e18), ms (~1e12),
                # seconds (~1e9). Nautilus exchange events use nanoseconds.
                if ts > 1e17:
                    seconds = ts / 1_000_000_000.0
                elif ts > 1e11:
                    seconds = ts / 1_000.0
                else:
                    seconds = ts
                return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OSError, OverflowError):
            pass
    return datetime.fromtimestamp(float(now_fn()), tz=timezone.utc).strftime("%Y-%m-%d")


def default_ledger_path(root: str | Path, lane: str, account: str) -> Path:
    """Deterministic ledger path for a (lane, account) pair."""
    def _safe(value: str) -> str:
        text = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in str(value))
        return text.strip("._") or "_"

    return Path(root) / f"{_safe(lane)}__{_safe(account)}.json"


class _ExclusiveFileLock:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._fd: Optional[int] = None
        self._key = os.path.realpath(str(path))

    def acquire(self) -> None:
        with _HELD_PATHS_LOCK:
            if self._key in _HELD_PATHS:
                raise DailyLossLedgerLocked(
                    f"daily-loss ledger is already locked by another live session: {self._path}"
                )
            _HELD_PATHS.add(self._key)
        try:
            os.makedirs(self._path.parent, exist_ok=True)
            fd = os.open(str(self._path), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            with _HELD_PATHS_LOCK:
                _HELD_PATHS.discard(self._key)
            raise DailyLossLedgerLocked(
                f"daily-loss ledger lock could not be opened: {self._path} ({exc})"
            ) from exc
        try:
            if os.name == "nt":
                import msvcrt

                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"0")
                    os.fsync(fd)
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            try:
                os.close(fd)
            finally:
                with _HELD_PATHS_LOCK:
                    _HELD_PATHS.discard(self._key)
            raise DailyLossLedgerLocked(
                f"daily-loss ledger is locked by another live process: {self._path}"
            ) from exc
        self._fd = fd

    def release(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                os.close(fd)
            finally:
                with _HELD_PATHS_LOCK:
                    _HELD_PATHS.discard(self._key)


def load_ledger_data(
    path: str | Path,
    *,
    lane: str,
    account: str,
    now_fn: Callable[[], float] = time.time,
    max_future_skew_s: float = FUTURE_SKEW_S,
) -> dict:
    """Read and strictly validate an existing ledger file without locking or writing."""
    file_path = Path(path)
    try:
        raw = file_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DailyLossLedgerUnreadable(
            f"daily-loss ledger could not be read/parsed: {file_path} ({exc})"
        ) from exc
    if not isinstance(data, dict):
        raise DailyLossLedgerUnreadable("daily-loss ledger is not a JSON object")
    if data.get("schema") != SCHEMA_VERSION:
        raise DailyLossLedgerUnreadable(
            f"daily-loss ledger schema mismatch: {data.get('schema')!r}"
        )
    if data.get("lane") != lane or data.get("account") != account:
        raise DailyLossLedgerUnreadable(
            "daily-loss ledger lane/account mismatch "
            f"(file={data.get('lane')!r}/{data.get('account')!r}, "
            f"expected={lane!r}/{account!r})"
        )
    required = (
        "updated_at_ts", "days", "tripped_days", "unresolved_result_day",
        "session_open",
    )
    missing = [key for key in required if key not in data]
    if missing:
        raise DailyLossLedgerUnreadable(
            f"daily-loss ledger is missing required field(s): {', '.join(missing)}"
        )
    now_ts = float(now_fn())
    today = datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d")
    updated_ts = data.get("updated_at_ts")
    if (
        isinstance(updated_ts, bool)
        or not isinstance(updated_ts, (int, float))
        or not math.isfinite(float(updated_ts))
    ):
        raise DailyLossLedgerUnreadable("daily-loss ledger updated_at_ts is not numeric")
    if float(updated_ts) > now_ts + float(max_future_skew_s):
        raise DailyLossLedgerFuture(
            f"daily-loss ledger update timestamp is in the future: {file_path}"
        )
    days = data.get("days")
    if not isinstance(days, dict):
        raise DailyLossLedgerUnreadable("daily-loss ledger 'days' is missing/not an object")
    parsed: dict[str, float] = {}
    declared: dict[str, float] = {}
    for day, entry in days.items():
        if not isinstance(day, str):
            raise DailyLossLedgerUnreadable("daily-loss ledger day key is not a string")
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError as exc:
            raise DailyLossLedgerUnreadable(
                f"daily-loss ledger has invalid UTC day key: {day!r}"
            ) from exc
        if day > today:
            raise DailyLossLedgerFuture(
                f"daily-loss ledger contains a future UTC day ({day}): {file_path}"
            )
        if not isinstance(entry, dict):
            raise DailyLossLedgerUnreadable(f"daily-loss ledger day {day} is not an object")
        if "realized_pnl_usdt" not in entry or "declared_pnl_usdt" not in entry:
            raise DailyLossLedgerUnreadable(
                f"daily-loss ledger day {day} is missing realized_pnl_usdt/declared_pnl_usdt"
            )
        value = entry["realized_pnl_usdt"]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            raise DailyLossLedgerUnreadable(
                f"daily-loss ledger realized_pnl_usdt for {day} is not finite numeric"
            )
        parsed[day] = float(value)
        declared_raw = entry["declared_pnl_usdt"]
        if (
            isinstance(declared_raw, bool)
            or not isinstance(declared_raw, (int, float))
            or not math.isfinite(float(declared_raw))
        ):
            raise DailyLossLedgerUnreadable(
                f"daily-loss ledger declared_pnl_usdt for {day} is not finite numeric"
            )
        # A declared result may only lower or keep the remaining budget.
        declared[day] = min(0.0, float(declared_raw))
    tripped_raw = data.get("tripped_days")
    if not isinstance(tripped_raw, list):
        raise DailyLossLedgerUnreadable("daily-loss ledger 'tripped_days' is not a list")
    tripped: set[str] = set()
    for day in tripped_raw:
        if not isinstance(day, str):
            raise DailyLossLedgerUnreadable("daily-loss ledger tripped day is not a string")
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError as exc:
            raise DailyLossLedgerUnreadable(
                f"daily-loss ledger has invalid tripped UTC day: {day!r}"
            ) from exc
        if day > today:
            raise DailyLossLedgerFuture(
                f"daily-loss ledger contains a future tripped day ({day}): {file_path}"
            )
        tripped.add(day)
    unresolved_raw = data.get("unresolved_result_day")
    if unresolved_raw is not None:
        if not isinstance(unresolved_raw, str):
            raise DailyLossLedgerUnreadable(
                "daily-loss ledger unresolved_result_day is not a string"
            )
        try:
            datetime.strptime(unresolved_raw, "%Y-%m-%d")
        except ValueError as exc:
            raise DailyLossLedgerUnreadable(
                f"daily-loss ledger has invalid unresolved_result_day: {unresolved_raw!r}"
            ) from exc
        if unresolved_raw > today:
            raise DailyLossLedgerFuture(
                f"daily-loss ledger unresolved_result_day is in the future: {file_path}"
            )
    # An older file may predate declared_incidents: absent is an empty set.
    incidents_raw = data.get("declared_incidents", [])
    if not isinstance(incidents_raw, list) or any(
        not isinstance(item, str) or not item for item in incidents_raw
    ):
        raise DailyLossLedgerUnreadable(
            "daily-loss ledger declared_incidents is not a list of strings"
        )
    session_open_raw = data.get("session_open")
    if not isinstance(session_open_raw, bool):
        raise DailyLossLedgerUnreadable(
            "daily-loss ledger session_open is not a boolean"
        )
    return {
        "days": parsed,
        "declared": declared,
        "tripped_days": tripped,
        "unresolved_result_day": unresolved_raw,
        "declared_incidents": set(incidents_raw),
        "session_open": session_open_raw,
        "updated_at_ts": float(updated_ts),
    }


class DailyLossLedger:
    """In-memory view + atomic persistence of one lane/account daily ledger."""

    def __init__(
        self,
        path: str | Path,
        *,
        lane: str,
        account: str,
        now_fn: Callable[[], float] = time.time,
        max_future_skew_s: float = FUTURE_SKEW_S,
    ) -> None:
        if lane not in _VALID_LANES:
            raise ValueError(f"unsupported daily-loss lane: {lane!r}")
        self.path = Path(path)
        self.lane = str(lane)
        self.account = str(account)
        self._now_fn = now_fn
        self._max_future_skew_s = float(max_future_skew_s)
        self._days: dict[str, float] = {}
        self._declared: dict[str, float] = {}
        self._declared_incidents: set[str] = set()
        self._tripped_days: set[str] = set()
        self._unresolved_result_day: Optional[str] = None
        self._session_open = False
        self.write_failed = False
        self._writer: Optional[threading.Thread] = None
        self._pending: Optional[dict] = None
        self._wake = threading.Condition()
        self._writer_stop = False
        self._lock = _ExclusiveFileLock(self.path.with_suffix(self.path.suffix + ".lock"))
        self._closed = False
        self._loaded_updated_at_ts: Optional[float] = None
        self._lock.acquire()
        try:
            self._load()
            today = datetime.fromtimestamp(
                float(self._now_fn()), tz=timezone.utc,
            ).strftime("%Y-%m-%d")
            if self._session_open:
                self._session_open = False
                self.mark_unresolved_result(today)
            elif (
                self._unresolved_result_day is not None
                and self._unresolved_result_day != today
            ):
                # A death mark from an earlier day still asks today: an armed
                # start after any death declares once (0 is a valid result).
                self.mark_unresolved_result(today)
        except Exception:
            self._lock.release()
            self._closed = True
            raise

    # ── context manager / lifecycle ──────────────────────────────────────────
    def begin_session(self) -> None:
        """Mark the file as in use, then persist off the caller's thread."""
        self._session_open = True
        try:
            self._write(self._payload())
        except Exception:
            self._session_open = False
            raise
        self._writer_stop = False
        self._writer = threading.Thread(
            target=self._write_loop, name="daily-loss-ledger", daemon=True,
        )
        self._writer.start()

    def _write_loop(self) -> None:
        while True:
            with self._wake:
                while self._pending is None and not self._writer_stop:
                    self._wake.wait()
                payload, self._pending = self._pending, None
            if payload is None:
                return
            try:
                self._write(payload)
            except Exception:
                self.write_failed = True
                _log.critical(
                    "[gate] could not persist the daily-loss ledger %s",
                    self.path, exc_info=True,
                )

    def _stop_writer(self, timeout_s: float = 10.0) -> bool:
        """Drain and stop the writer; False when the disk still holds it."""
        writer = self._writer
        if writer is None:
            return True
        with self._wake:
            self._writer_stop = True
            self._wake.notify()
        writer.join(timeout_s)
        if writer.is_alive():
            return False
        self._writer = None
        return True

    def close(self, *, clean: bool = True) -> None:
        """Release the ledger; ``clean`` says every result was booked."""
        if self._closed:
            return
        self._closed = True
        drained = False
        try:
            drained = self._stop_writer()
            if not drained:
                _log.critical(
                    "[gate] daily-loss ledger writer did not stop in time; "
                    "keeping the exclusive lock %s until the process ends",
                    self.path,
                )
                return
            if self._session_open:
                self._session_open = not clean
                self._write(self._payload())
        except Exception:
            _log.critical(
                "[gate] daily-loss ledger not closed in order: %s",
                self.path, exc_info=True,
            )
        finally:
            if drained:
                self._lock.release()

    def __enter__(self) -> "DailyLossLedger":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ── load / persist ───────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self.path.exists():
            self._days = {}
            self._declared = {}
            self._declared_incidents = set()
            self._tripped_days = set()
            self._unresolved_result_day = None
            self._loaded_updated_at_ts = None
            return
        data = load_ledger_data(
            self.path, lane=self.lane, account=self.account,
            now_fn=self._now_fn, max_future_skew_s=self._max_future_skew_s,
        )
        self._days = data["days"]
        self._declared = data["declared"]
        self._declared_incidents = data["declared_incidents"]
        self._tripped_days = data["tripped_days"]
        self._unresolved_result_day = data["unresolved_result_day"]
        self._session_open = data["session_open"]
        self._loaded_updated_at_ts = data["updated_at_ts"]

    def _persist(self) -> None:
        payload = self._payload()
        if self._writer is None:
            self._write(payload)
            return
        with self._wake:
            self._pending = payload
            self._wake.notify()

    def _payload(self) -> dict:
        all_days = sorted(set(self._days) | set(self._declared))
        return {
            "schema": SCHEMA_VERSION,
            "lane": self.lane,
            "account": self.account,
            "days": {
                day: {
                    "realized_pnl_usdt": round(float(self._days.get(day, 0.0)), 8),
                    "declared_pnl_usdt": round(float(self._declared.get(day, 0.0)), 8),
                }
                for day in all_days
            },
            "tripped_days": sorted(self._tripped_days),
            "declared_incidents": sorted(self._declared_incidents),
            "unresolved_result_day": self._unresolved_result_day,
            "session_open": self._session_open,
            "updated_at_ts": float(self._now_fn()),
        }

    def _write(self, payload: dict) -> None:
        target = os.path.realpath(str(self.path))
        directory = os.path.dirname(target)
        os.makedirs(directory, exist_ok=True)
        tmp_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                delete=False,
                dir=directory,
                prefix=f".{os.path.basename(target)}.",
                suffix=".tmp",
            ) as fh:
                tmp_path = fh.name
                json.dump(payload, fh, indent=2, allow_nan=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except FileNotFoundError:
                    pass

    # ── runtime API ──────────────────────────────────────────────────────────
    def utc_day_for_ts(self, exchange_ts_ns: Optional[int]) -> str:
        return utc_day_for_ts_ns(exchange_ts_ns, now_fn=self._now_fn)

    def realized_for_day(self, day: str) -> float:
        return float(self._days.get(day, 0.0))

    def record_realized(self, pnl_usdt: float, exchange_ts_ns: Optional[int]) -> None:
        """Book one realized result (already net of fees/funding) to its UTC day."""
        if isinstance(pnl_usdt, bool):
            raise ValueError("realized pnl must be numeric")
        value = float(pnl_usdt)
        if not math.isfinite(value):
            raise ValueError("realized pnl must be finite")
        day = self.utc_day_for_ts(exchange_ts_ns)
        if day > self.utc_day_for_ts(None):
            # Exchange timestamp ahead of the local clock day: keep it on the
            # exchange day (the spec says exchange UTC day), but a future-day
            # file will be refused at the next arm as a safety signal.
            pass
        self._days[day] = self._days.get(day, 0.0) + value
        self._persist()

    def used_loss(self, day: str, open_loss_usdt: float = 0.0) -> float:
        """Used daily loss for ``day``: realized net result + open loss.

        Profitable realized results offset losses; an open position only adds
        its loss (open profit is never counted as extra budget). Constant cost,
        no disk access. While an unresolved-result mark is pending the whole
        day is fail-closed (returns infinity), so no entry can pass.
        """
        if self._unresolved_result_day is not None:
            return float("inf")
        try:
            open_loss = float(open_loss_usdt)
        except (TypeError, ValueError):
            open_loss = float("nan")
        if not math.isfinite(open_loss) or open_loss < 0.0:
            # Fail closed: an invalid open-loss input is treated as a breach
            # by the gate's caller (returns a huge number rather than 0).
            return float("inf")
        realized = float(self._days.get(day, 0.0))
        declared = min(0.0, float(self._declared.get(day, 0.0)))
        signed = realized + declared - open_loss
        return max(0.0, -signed)

    def remaining(self, day: str, max_loss_usdt: float, open_loss_usdt: float = 0.0) -> float:
        try:
            cap = float(max_loss_usdt)
        except (TypeError, ValueError):
            return 0.0
        if not math.isfinite(cap) or cap < 0.0:
            return 0.0
        used = self.used_loss(day, open_loss_usdt)
        if not math.isfinite(used):
            return 0.0
        return max(0.0, cap - used)

    # ── operator declarations / kill-switch day state ───────────────────────
    def declare_result(
        self, pnl_usdt: float, exchange_ts_ns: Optional[int] = None, *,
        vanished_position: bool = False, incident_key: Optional[str] = None,
    ) -> float:
        """Record an operator-declared realized result for the UTC day.

        Booked at most once per incident: only while an unresolved-result mark
        exists for the day or for a vanished-position reconciliation, and the
        mark is cleared in the same atomic write. The declaration is clamped
        to <= 0: it can only lower or keep the remaining budget, never increase
        it. Returns the effective value (0.0 when nothing was booked).
        """
        if isinstance(pnl_usdt, bool):
            raise ValueError("declared pnl must be numeric")
        value = float(pnl_usdt)
        if not math.isfinite(value):
            raise ValueError("declared pnl must be finite")
        effective = min(0.0, value)
        day = self.utc_day_for_ts(exchange_ts_ns)
        has_mark = self._unresolved_result_day == day
        key = incident_key
        if key is None and vanished_position:
            key = f"vanished:{day}:{effective:.8f}"
        if key is not None and key in self._declared_incidents:
            if has_mark:
                # The vanished incident was already booked, so never count it
                # again; keep the mark because it may stand for another loss.
                # Release the already-used key so the next declaration books
                # that separate loss against the mark (clearing it) once.
                self._declared_incidents.discard(key)
                self._persist()
                _log.warning(
                    "[gate] declared result for already-booked incident %s was "
                    "not booked again; the unresolved-result mark for %s is kept "
                    "because it may stand for another real loss. Declare that "
                    "loss separately to clear the mark.",
                    key, self._unresolved_result_day,
                )
            return 0.0
        if has_mark:
            # The present mark is a new incident: resolve it and book once,
            # atomically, whatever its value (0 included).
            self._declared[day] = self._declared.get(day, 0.0) + effective
            self._unresolved_result_day = None
            if key is not None:
                self._declared_incidents.add(key)
            self._persist()
            return effective
        if not vanished_position:
            return 0.0
        if key is not None and key in self._declared_incidents:
            return 0.0
        if key is not None:
            self._declared_incidents.add(key)
        self._declared[day] = self._declared.get(day, 0.0) + effective
        self._persist()
        return effective

    def declared_for_day(self, day: str) -> float:
        return min(0.0, float(self._declared.get(day, 0.0)))

    def mark_tripped(self, exchange_ts_ns: Optional[int] = None) -> str:
        """Record the UTC day in which the kill switch tripped."""
        day = self.utc_day_for_ts(exchange_ts_ns)
        self._tripped_days.add(day)
        self._persist()
        return day

    def tripped_on(self, day: str) -> bool:
        return day in self._tripped_days

    def mark_unresolved_result(self, day: Optional[str] = None) -> str:
        """Record the UTC day refused for an unknown result.

        A mark whose day is not today also marks today, so an armed start after
        any death asks once for the declaration (0 is valid).
        """
        resolved = day or self.utc_day_for_ts(None)
        try:
            datetime.strptime(resolved, "%Y-%m-%d")
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid UTC day: {resolved!r}") from exc
        today = self.utc_day_for_ts(None)
        if resolved != today:
            resolved = today
        self._unresolved_result_day = resolved
        self._persist()
        return resolved

    @property
    def unresolved_result_day(self) -> Optional[str]:
        return self._unresolved_result_day

    def snapshot(self) -> dict:
        all_days = sorted(set(self._days) | set(self._declared))
        return {
            "schema": SCHEMA_VERSION,
            "lane": self.lane,
            "account": self.account,
            "days": {
                day: {
                    "realized_pnl_usdt": float(self._days.get(day, 0.0)),
                    "declared_pnl_usdt": self.declared_for_day(day),
                }
                for day in all_days
            },
            "tripped_days": sorted(self._tripped_days),
            "unresolved_result_day": self._unresolved_result_day,
        }
