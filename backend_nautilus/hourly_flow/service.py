"""Hourly flow service: live refresh, closed-hour rebuild, API app, loopback guard."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import hashlib
import ipaddress
import logging
import os
import threading
import time

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from .config import (
    BANDS, CORS_ORIGIN_REGEX, CORS_ORIGINS, DAY_MS, DEFAULT_HOST, DEFAULT_PORT, FINALIZE_GRACE_MS,
    HOUR_MS, MODEL_HISTORY_MAX_HOURS, MODEL_HISTORY_RELATIVE_PATH,
    MODEL_POSITIONS_RELATIVE_PATH, MODEL_RESULTS_RELATIVE_PATH,
    MODEL_SCORE_RELATIVE_PATH, PAPER_BOT_ID_PATTERN, PAPER_EQUITY_MAX_HOURS,
    STALE_AFTER_MS, SYMBOL,
)
from .depth import compute_depth_hour
from .hour import assemble_row, build_hour
from .model_history import empty_model_history, empty_model_trades, load_model_history, load_model_trades
from .model_results import empty_model_results, load_model_results
from .model_score import empty_model_score, load_model_score
from .paper import load_paper_equity, load_paper_status, load_paper_trades
from .positioning import sync_positioning
from .store import HourlyFlowStore, missing_row, normalize_row, row_to_api
from .trades import compute_trade_hour_result

TRADE_REFRESH_INTERVAL_MS = 10_000
POSITIONING_INTERVAL_MS = 60_000
REBUILD_POLL_INTERVAL_S = 5.0
REBUILD_MAX_ATTEMPTS = 5
REBUILD_BACKOFF_BASE_S = 2.0
REBUILD_BACKOFF_MAX_S = 60.0
_REBUILD_ERROR_LIMIT = 50

logger = logging.getLogger(__name__)


def is_loopback_host(host: str) -> bool:
    if not isinstance(host, str):
        return False
    h = host.strip().lower()
    if h == "localhost":
        return True
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        return bool(ipaddress.ip_address(h).is_loopback)
    except ValueError:
        return False


def validate_bind(host: str, port: int) -> tuple[str, int]:
    if not is_loopback_host(host):
        raise ValueError(f"hourly-flow binds loopback only, refusing host={host!r}")
    try:
        p = int(port)
    except Exception:
        raise ValueError("port must be an integer") from None
    if not (1 <= p <= 65535):
        raise ValueError("port must be in 1..65535")
    return host, p


def _date_str(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def _depth_signature(data_root: Path, provider: str, hour_start: int, cache: dict | None = None) -> str:
    root = Path(data_root)
    if provider == "live":
        base = root / "data" / SYMBOL / "depth_l2_raw"
    elif provider == "cryptohftdata":
        base = root / "results" / "data-recovery" / "historical" / "cryptohftdata" / SYMBOL / "depth_l2_raw"
    else:
        base = root / "data" / SYMBOL / "depth_l2_raw"
    dates = {_date_str(hour_start)}
    # just after UTC midnight a new seed file may still land in the previous day dir
    if hour_start % DAY_MS < 600_000:
        dates.add(_date_str(hour_start - DAY_MS))
    h = hashlib.sha1()
    for kind in ("diff", "checkpoint"):
        for date_str in sorted(dates):
            day_dir = base / kind / date_str
            key = str(day_dir)
            try:
                dir_mtime = day_dir.stat().st_mtime_ns
            except OSError:
                if cache is not None:
                    cache.pop(key, None)
                h.update(f"{kind}|{date_str}|missing;".encode())
                continue
            part = cache.get(key) if cache is not None else None
            if part is not None and part[0] == dir_mtime:
                h.update(part[1].encode())
                continue
            ph = hashlib.sha1()
            try:
                names = sorted(n for n in os.listdir(day_dir) if n.endswith(".parquet"))
            except OSError:
                names = []
            for name in names:
                ph.update(f"{name};".encode())
                try:
                    st = (day_dir / name).stat()
                    ph.update(f"{st.st_size};".encode())
                except OSError:
                    continue
            part_hex = ph.hexdigest()
            if cache is not None:
                cache[key] = (dir_mtime, part_hex)
            h.update(f"{kind}|{date_str}|{part_hex};".encode())
    return h.hexdigest()


class HourlyFlowService:
    def __init__(self, data_root: str | Path, state_root: str | Path, *,
                 clock=None, rebuild_hours: int = 24,
                 depth_provider: str = "live", positioning_enabled: bool = True,
                 positioning_client_factory=None, positioning_backfill_days: int = 30,
                 finalize_grace_ms: int = FINALIZE_GRACE_MS,
                 model_score_file: str | Path | None = None,
                 model_history_file: str | Path | None = None,
                 model_positions_file: str | Path | None = None,
                 model_results_file: str | Path | None = None,
                 paper_root: str | Path | None = None,
                 background_rebuild: bool = True,
                 rebuild_max_attempts: int = REBUILD_MAX_ATTEMPTS,
                 rebuild_backoff_base_s: float = REBUILD_BACKOFF_BASE_S,
                 rebuild_backoff_max_s: float = REBUILD_BACKOFF_MAX_S):
        self.data_root = Path(data_root)
        self.state_root = Path(state_root)
        self.clock = clock if clock is not None else (lambda: int(time.time() * 1000))
        self.rebuild_hours = int(rebuild_hours)
        self.depth_provider = depth_provider
        self.positioning_enabled = bool(positioning_enabled)
        self.positioning_client_factory = positioning_client_factory
        self.positioning_backfill_days = int(positioning_backfill_days)
        self.finalize_grace_ms = int(finalize_grace_ms)
        self.model_score_file = (
            Path(model_score_file) if model_score_file is not None
            else self.data_root.joinpath(*MODEL_SCORE_RELATIVE_PATH)
        )
        self.model_history_file = (
            Path(model_history_file) if model_history_file is not None
            else self.data_root.joinpath(*MODEL_HISTORY_RELATIVE_PATH)
        )
        self.model_positions_file = (
            Path(model_positions_file) if model_positions_file is not None
            else self.data_root.joinpath(*MODEL_POSITIONS_RELATIVE_PATH)
        )
        self.model_results_file = (
            Path(model_results_file) if model_results_file is not None
            else self.data_root.joinpath(*MODEL_RESULTS_RELATIVE_PATH)
        )
        self.paper_root = (
            Path(paper_root) if paper_root is not None
            else self.data_root / "results" / "multi_signal" / "paper"
        )
        self.background_rebuild = bool(background_rebuild)
        self.rebuild_max_attempts = max(1, int(rebuild_max_attempts))
        self.rebuild_backoff_base_s = max(0.01, float(rebuild_backoff_base_s))
        self.rebuild_backoff_max_s = max(self.rebuild_backoff_base_s, float(rebuild_backoff_max_s))
        self.store = HourlyFlowStore(self.state_root)
        self._trade_cache: dict = {}
        self._rebuild_trade_cache: dict = {}
        self._state_lock = threading.RLock()
        self.current_ts: int | None = None
        self.current_row: dict | None = None
        self._current_trade = None
        self._trade_refresh_ms: int | None = None
        self._depth_sig: str | None = None
        self._depth_sig_cache: dict = {}
        self._skipped_closed: set[int] = set()
        self._ephemeral: dict[int, dict] = {}
        self._stored_ts: set[int] = self.store.stored_ts()
        self._builder_lock = threading.Lock()
        self._builder_thread: threading.Thread | None = None
        self._builder_wake = threading.Event()
        self._builder_stop = threading.Event()
        self._live_busy = threading.Event()
        self._builder_shutdown = False
        self._rebuild_attempts: dict[int, int] = {}
        self._rebuild_next_attempt: dict[int, float] = {}
        self._rebuild_failed: set[int] = set()
        self._rebuild_errors: list[str] = []
        self._current_build_ts: int | None = None
        self._last_built_ts: int | None = None
        self._positioning_status: dict = (
            {"status": "disabled"} if not self.positioning_enabled else {"status": "not_run"})
        self._positioning_last_ms: int | None = None
        self.last_refresh_ms: int | None = None
        self.last_error: str | None = None

    # ── internal helpers ─────────────────────────────────────────────────

    def _recorded_in_hour(self, row: dict, hour_start: int) -> bool:
        if row.get("source") not in (None, "none"):
            return True
        if row.get("depth_status") == "missing":
            return False
        as_of = row.get("depth_as_of")
        return as_of is not None and int(as_of) >= int(hour_start)

    def _sync_positioning(self, now_ms: int) -> None:
        if not self.positioning_enabled:
            self._positioning_status = {"status": "disabled"}
            return
        if self._positioning_last_ms is not None and now_ms - self._positioning_last_ms < POSITIONING_INTERVAL_MS:
            return
        try:
            client = self.positioning_client_factory() if self.positioning_client_factory is not None else None
            status = sync_positioning(
                self.state_root, client=client, now_ms=now_ms,
                backfill_days=self.positioning_backfill_days,
            )
            self._positioning_status = status
        except Exception as exc:
            self._positioning_status = {"status": "error", "errors": [f"{type(exc).__name__}: {exc}"]}
        self._positioning_last_ms = now_ms

    def _refresh_live(self, now_ms: int, current_hour: int) -> None:
        date_str = _date_str(current_hour)
        if self._current_trade is None or self._trade_refresh_ms is None or now_ms < self._trade_refresh_ms or now_ms - self._trade_refresh_ms >= TRADE_REFRESH_INTERVAL_MS:
            self._current_trade = compute_trade_hour_result(
                self.data_root, date_str, current_hour, cache=self._trade_cache)
            self._trade_refresh_ms = now_ms
        sig = _depth_signature(self.data_root, self.depth_provider, current_hour, self._depth_sig_cache)
        depth_result = None
        if self._depth_sig != sig or self.current_row is None:
            depth_result = compute_depth_hour(
                self.data_root, current_hour, now_ms=now_ms, closed=False,
                trade_activity=self._current_trade.activity,
                provider=self.depth_provider,
            )
            self._depth_sig = sig
        if self.current_row is None:
            if depth_result is None:
                depth_result = compute_depth_hour(
                    self.data_root, current_hour, now_ms=now_ms, closed=False,
                    trade_activity=self._current_trade.activity,
                    provider=self.depth_provider,
                )
            row = assemble_row(current_hour, closed=False,
                               trade_result=self._current_trade,
                               depth_result=depth_result,
                               provider=self.depth_provider)
        else:
            row = dict(self.current_row)
            for key in (
                "price_close", "buy_t0", "sell_t0", "buy_t1", "sell_t1",
                "buy_t2", "sell_t2", "buy_t3", "sell_t3",
                "large_net", "small_net", "total_net",
                "low20_buy", "low20_sell", "high20_buy", "high20_sell",
            ):
                row[key] = self._current_trade.fields.get(key)
            row["trades_complete"] = bool(self._current_trade.fields.get("trades_complete", False))
            row["source"] = self._current_trade.fields.get("source") or "none"
            if depth_result is not None:
                depth = depth_result["depth"]
                for p in BANDS:
                    row[f"depth_{p}_bid"] = depth[p]["bid"]
                    row[f"depth_{p}_ask"] = depth[p]["ask"]
                    row[f"depth_{p}_imbalance"] = depth[p]["imbalance"]
                row["depth_status"] = depth_result["depth_status"]
                row["depth_as_of"] = depth_result["depth_as_of"]
                row["depth_source"] = self.depth_provider
        self.current_row = normalize_row(row)

    def _finalize_closed(self, now_ms: int, current_hour: int) -> None:
        # Synchronous fallback (background rebuild disabled).
        with self._state_lock:
            pending = self._pending_closed_hours(now_ms)
        for h in pending:
            row = build_hour(self.data_root, h, closed=True, now_ms=h + HOUR_MS,
                             provider=self.depth_provider, trade_cache=self._trade_cache)
            if not self._recorded_in_hour(row, h):
                with self._state_lock:
                    self._skipped_closed.add(h)
                continue
            self._store_closed_row(h, row)

    def _pending_closed_hours(self, now_ms: int) -> list[int]:
        """Eligible missing closed hours, newest first. Caller holds state lock."""
        if self.rebuild_hours <= 0:
            return []
        current_hour = (int(now_ms) // HOUR_MS) * HOUR_MS
        start = current_hour - self.rebuild_hours * HOUR_MS
        out: list[int] = []
        for h in range(current_hour - HOUR_MS, start - 1, -HOUR_MS):
            if h in self._stored_ts or h in self._skipped_closed or h in self._rebuild_failed:
                continue
            if now_ms < h + HOUR_MS + self.finalize_grace_ms:
                continue
            out.append(h)
        return out

    def _store_closed_row(self, hour_ts: int, row: dict) -> None:
        self.store.append_closed_hours([row])
        with self._state_lock:
            self._stored_ts.add(int(hour_ts))
            self._ephemeral.pop(int(hour_ts), None)
            self._last_built_ts = int(hour_ts)
            cursor = max(self._stored_ts) if self._stored_ts else int(hour_ts)
        try:
            self.store.write_cursor({"last_closed_ts": int(cursor)})
        except Exception as exc:  # cursor is advisory; stored hour is durable
            logger.warning("hourly flow cursor write failed: %s", exc)

    def _rebuild_step(self) -> float:
        """Build one ready closed hour; returns seconds to wait when idle."""
        now_ms = int(self.clock())
        mono = time.monotonic()
        with self._state_lock:
            pending = self._pending_closed_hours(now_ms)
            ready = [h for h in pending if self._rebuild_next_attempt.get(h, 0.0) <= mono]
            if not ready:
                if pending:
                    wait = min(self._rebuild_next_attempt.get(h, 0.0) for h in pending) - mono
                    return min(max(wait, 0.01), REBUILD_POLL_INTERVAL_S)
                return REBUILD_POLL_INTERVAL_S
            h = ready[0]
            self._current_build_ts = h
        error: Exception | None = None
        try:
            row = build_hour(self.data_root, h, closed=True, now_ms=h + HOUR_MS,
                             provider=self.depth_provider, trade_cache=self._rebuild_trade_cache,
                             yield_callback=self._builder_yield)
            if not self._recorded_in_hour(row, h):
                with self._state_lock:
                    self._skipped_closed.add(h)
                    self._rebuild_attempts.pop(h, None)
                    self._rebuild_next_attempt.pop(h, None)
                    self._current_build_ts = None
                return 0.0
            self._store_closed_row(h, row)
        except Exception as exc:
            error = exc
        if error is None:
            with self._state_lock:
                self._rebuild_attempts.pop(h, None)
                self._rebuild_next_attempt.pop(h, None)
                self._rebuild_failed.discard(h)
                self._current_build_ts = None
            return 0.0
        now_mono = time.monotonic()
        with self._state_lock:
            attempts = self._rebuild_attempts.get(h, 0) + 1
            self._rebuild_attempts[h] = attempts
            if attempts >= self.rebuild_max_attempts:
                self._rebuild_failed.add(h)
                self._rebuild_next_attempt.pop(h, None)
            else:
                delay = min(
                    self.rebuild_backoff_max_s,
                    self.rebuild_backoff_base_s * (2 ** (attempts - 1)),
                )
                self._rebuild_next_attempt[h] = now_mono + delay
            msg = f"hour {h}: {type(error).__name__}: {error}"
            self._rebuild_errors.append(msg)
            if len(self._rebuild_errors) > _REBUILD_ERROR_LIMIT:
                self._rebuild_errors = self._rebuild_errors[-_REBUILD_ERROR_LIMIT:]
            self._current_build_ts = None
        if attempts >= self.rebuild_max_attempts:
            logger.error("hourly flow rebuild giving up on hour %s after %s attempts: %s",
                         h, attempts, error)
        else:
            logger.warning("hourly flow rebuild failed for hour %s (attempt %s/%s), retrying: %s",
                           h, attempts, self.rebuild_max_attempts, error)
        return 0.0

    def _builder_yield(self) -> None:
        """Pause background reconstruction while the live hour is recomputing."""
        while self._live_busy.is_set() and not self._builder_stop.is_set():
            time.sleep(0.01)
        time.sleep(0)

    def _builder_loop(self) -> None:
        while not self._builder_stop.is_set():
            self._builder_wake.clear()
            try:
                wait_s = self._rebuild_step()
            except Exception as exc:  # never let the background thread die silently
                logger.error("hourly flow rebuild loop error: %s", exc)
                wait_s = REBUILD_POLL_INTERVAL_S
            if self._builder_stop.is_set():
                break
            if wait_s and wait_s > 0:
                self._builder_wake.wait(timeout=wait_s)
        with self._state_lock:
            self._current_build_ts = None

    def _ensure_builder(self) -> None:
        if not self.background_rebuild or self.rebuild_hours <= 0:
            return
        with self._builder_lock:
            if self._builder_shutdown:
                return
            t = self._builder_thread
            if t is not None and t.is_alive():
                return
            t = threading.Thread(target=self._builder_loop,
                                 name="hourly-flow-rebuild", daemon=True)
            self._builder_thread = t
            t.start()

    def shutdown(self, timeout: float = 5.0) -> None:
        with self._builder_lock:
            self._builder_shutdown = True
            self._builder_stop.set()
            t = self._builder_thread
        self._builder_wake.set()
        if t is not None and t.is_alive():
            t.join(timeout=max(0.0, float(timeout)))

    close = shutdown

    # ── public service methods ───────────────────────────────────────────

    def refresh(self, now_ms: int | None = None) -> None:
        now = int(now_ms if now_ms is not None else self.clock())
        current_hour = (now // HOUR_MS) * HOUR_MS
        self.last_error = None
        try:
            if self.current_ts != current_hour:
                with self._state_lock:
                    if self.current_row is not None and self.current_ts is not None:
                        old = dict(self.current_row)
                        old["closed"] = True
                        self._ephemeral[self.current_ts] = normalize_row(old)
                    self.current_ts = current_hour
                    self.current_row = None
                    self._current_trade = None
                    self._trade_refresh_ms = None
                    self._depth_sig = None
            self._live_busy.set()
            try:
                self._refresh_live(now, current_hour)
            finally:
                self._live_busy.clear()
            self.last_refresh_ms = now
            if self.background_rebuild:
                self._ensure_builder()
                self._builder_wake.set()
            else:
                self._finalize_closed(now, current_hour)
            self._sync_positioning(now)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"

    def get_hours(self, hours: int, now_ms: int | None = None) -> dict:
        now = int(now_ms if now_ms is not None else self.clock())
        anchor = (now // HOUR_MS) * HOUR_MS
        start = anchor - (int(hours) - 1) * HOUR_MS
        rows: dict[int, dict] = {}
        dates_needed = set()
        h = start
        while h <= anchor:
            dates_needed.add(_date_str(h))
            h += HOUR_MS
        for date_str in sorted(dates_needed):
            for r in self.store.read_day(date_str):
                rows[int(r["ts"])] = r
        with self._state_lock:
            ephemeral_items = list(self._ephemeral.items())
            current = self.current_row
            current_ts = self.current_ts
        for ts, r in ephemeral_items:
            if ts not in rows:
                rows[ts] = r
        if current is not None and current_ts == anchor:
            rows[anchor] = current
        out = []
        for ts in range(start, anchor + HOUR_MS, HOUR_MS):
            row = rows.get(ts)
            closed = ts < anchor
            if row is None:
                row = missing_row(ts, closed=closed)
            else:
                row = dict(row)
                if ts == anchor:
                    row["closed"] = False
                elif closed:
                    row["closed"] = True
            out.append(row_to_api(row))
        return {"hours": out}

    def model_score(self, now_ms: int | None = None) -> dict:
        """Read-only reduced live model score; read per request, never raises."""
        now = int(now_ms if now_ms is not None else self.clock())
        try:
            return load_model_score(self.model_score_file, now)
        except Exception:
            return empty_model_score("error")

    def model_history(self, hours: int = 168, now_ms: int | None = None) -> dict:
        """Read-only hourly model history; read per request, never raises."""
        now = int(now_ms if now_ms is not None else self.clock())
        try:
            return load_model_history(self.model_history_file, now, int(hours),
                                      positions_path=self.model_positions_file)
        except ValueError:
            return empty_model_history("error", "invalid_hours", int(hours))
        except Exception:
            return empty_model_history("error", "read_error", int(hours))

    def model_trades(self, now_ms: int | None = None) -> dict:
        """Read-only virtual trades derived from position decisions; never raises."""
        now = int(now_ms if now_ms is not None else self.clock())
        try:
            return load_model_trades(self.model_positions_file, self.model_history_file, now)
        except Exception:
            return empty_model_trades("error", "read_error")

    def model_results(self, now_ms: int | None = None) -> dict:
        """Read-only exported results JSON; read per request, never raises."""
        now = int(now_ms if now_ms is not None else self.clock())
        try:
            return load_model_results(self.model_results_file, now)
        except Exception:
            return empty_model_results("error", "read_error")

    def paper_status(self, now_ms: int | None = None, bot_id: str | None = None) -> dict:
        """Read-only model paper status; never raises."""
        now = int(now_ms if now_ms is not None else self.clock())
        try:
            return load_paper_status(
                self.paper_root, now,
                bot_id=(bot_id or "btc_multi_signal_v1"),
            )
        except Exception:
            return {
                "status": "error",
                "reason": "read_error",
                "simulated": True,
                "approved_for_trading": False,
                "bot_id": bot_id or "btc_multi_signal_v1",
                "display_name": "MAREA" if (bot_id or "btc_multi_signal_v1") == "btc_multi_signal_v1" else (bot_id or "btc_multi_signal_v1"),
                "accounts": {},
                "generated_at_ms": now,
            }

    def paper_trades(self, account: str, now_ms: int | None = None,
                     bot_id: str | None = None) -> dict:
        """Read-only model paper fills/orders/decisions; never raises."""
        now = int(now_ms if now_ms is not None else self.clock())
        try:
            return load_paper_trades(
                self.paper_root, account, now,
                bot_id=(bot_id or "btc_multi_signal_v1"),
            )
        except Exception:
            return {
                "status": "error",
                "reason": "read_error",
                "account": account,
                "simulated": True,
                "approved_for_trading": False,
                "fills": [],
                "orders": [],
                "decisions": [],
                "truncated": False,
            }

    def paper_equity(self, account: str, hours: int, bot_id: str,
                     now_ms: int | None = None) -> dict:
        """Read-only model paper equity series; never raises."""
        now = int(now_ms if now_ms is not None else self.clock())
        try:
            return load_paper_equity(self.paper_root, account, now, hours=hours, bot_id=bot_id,
                                     history_path=self.model_history_file)
        except Exception:
            return {"status": "error", "reason": "read_error", "account": account,
                    "bot_id": bot_id, "simulated": True, "approved_for_trading": False,
                    "points": [], "downsampled": False, "truncated": False,
                    "model_status": "read_error", "model_points": []}

    def health(self) -> dict:
        now_ms = int(self.clock())
        with self._state_lock:
            current_row = self.current_row
            latest = None
            if current_row is not None:
                latest = current_row.get("ts")
            if latest is None and self._stored_ts:
                latest = max(self._stored_ts)
            current_depth_as_of = None
            if current_row is not None:
                current_depth_as_of = current_row.get("depth_as_of")
            pending = len(self._pending_closed_hours(now_ms))
            rebuild = {
                "enabled": bool(self.rebuild_hours > 0),
                "background": bool(self.background_rebuild),
                "pending": pending,
                "last_built_ts": int(self._last_built_ts) if self._last_built_ts is not None else None,
                "current_build_ts": int(self._current_build_ts) if self._current_build_ts is not None else None,
                "errors": list(self._rebuild_errors),
            }
            failed = bool(self._rebuild_failed)
            last_error = self.last_error
            last_refresh = self.last_refresh_ms
            positioning = self._positioning_status
        degraded = (last_error is not None or positioning.get("status") == "error" or failed)
        return {
            "status": "degraded" if degraded else "ok",
            "latest_hour_ts": int(latest) if latest is not None else None,
            "depth_as_of": int(current_depth_as_of) if current_depth_as_of is not None else None,
            "last_refresh_ms": int(last_refresh) if last_refresh is not None else None,
            "positioning": positioning,
            "error": last_error,
            "rebuild": rebuild,
        }


def create_app(service: HourlyFlowService) -> FastAPI:
    app = FastAPI(title="RTB-Flow hourly flow indicator", docs_url=None, redoc_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(CORS_ORIGINS),
        allow_origin_regex=CORS_ORIGIN_REGEX,
        allow_methods=["GET"],
        allow_headers=["*"],
    )

    @app.get("/api/hourly-flow")
    async def get_hourly_flow(hours: int = Query(default=48, ge=1, le=1000)):
        return service.get_hours(hours)

    @app.get("/api/hourly-flow/health")
    async def get_hourly_flow_health():
        return service.health()

    @app.get("/api/hourly-flow/model-score")
    async def get_hourly_flow_model_score():
        return service.model_score()

    @app.get("/api/hourly-flow/model-history")
    async def get_hourly_flow_model_history(
        hours: int = Query(default=168, ge=1, le=MODEL_HISTORY_MAX_HOURS),
    ):
        return service.model_history(hours)

    @app.get("/api/hourly-flow/model-trades")
    async def get_hourly_flow_model_trades():
        return service.model_trades()

    @app.get("/api/hourly-flow/model-results")
    async def get_hourly_flow_model_results():
        return service.model_results()

    @app.get("/api/hourly-flow/paper-status")
    async def get_hourly_flow_paper_status(
        bot_id: str = Query(default="btc_multi_signal_v1", pattern=PAPER_BOT_ID_PATTERN),
    ):
        return service.paper_status(bot_id=bot_id)

    @app.get("/api/hourly-flow/paper-trades")
    async def get_hourly_flow_paper_trades(
        account: str = Query(default="A", pattern="^(A|B)$"),
        bot_id: str = Query(default="btc_multi_signal_v1", pattern=PAPER_BOT_ID_PATTERN),
    ):
        return service.paper_trades(account, bot_id=bot_id)

    # Plain def: a long series is parsed in the threadpool, not on the event loop.
    @app.get("/api/hourly-flow/paper-equity")
    def get_hourly_flow_paper_equity(
        account: str = Query(default="A", pattern="^(A|B)$"),
        hours: int = Query(default=720, ge=1, le=PAPER_EQUITY_MAX_HOURS),
        bot_id: str = Query(default="btc_multi_signal_v1", pattern=PAPER_BOT_ID_PATTERN),
    ):
        return service.paper_equity(account, hours, bot_id)

    return app
