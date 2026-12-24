"""Hourly flow service: live refresh, closed-hour rebuild, API app, loopback guard."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import hashlib
import ipaddress
import os
import threading
import time

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from .config import (
    BANDS, CORS_ORIGINS, DAY_MS, DEFAULT_HOST, DEFAULT_PORT, FINALIZE_GRACE_MS,
    HOUR_MS, STALE_AFTER_MS, SYMBOL,
)
from .depth import compute_depth_hour
from .hour import assemble_row, build_hour
from .positioning import sync_positioning
from .store import HourlyFlowStore, missing_row, normalize_row, row_to_api
from .trades import compute_trade_hour_result

TRADE_REFRESH_INTERVAL_MS = 10_000
POSITIONING_INTERVAL_MS = 60_000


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
                 finalize_grace_ms: int = FINALIZE_GRACE_MS):
        self.data_root = Path(data_root)
        self.state_root = Path(state_root)
        self.clock = clock if clock is not None else (lambda: int(time.time() * 1000))
        self.rebuild_hours = int(rebuild_hours)
        self.depth_provider = depth_provider
        self.positioning_enabled = bool(positioning_enabled)
        self.positioning_client_factory = positioning_client_factory
        self.positioning_backfill_days = int(positioning_backfill_days)
        self.finalize_grace_ms = int(finalize_grace_ms)
        self.store = HourlyFlowStore(self.state_root)
        self._trade_cache: dict = {}
        self.current_ts: int | None = None
        self.current_row: dict | None = None
        self._current_trade = None
        self._trade_refresh_ms: int | None = None
        self._depth_sig: str | None = None
        self._depth_sig_cache: dict = {}
        self._skipped_closed: set[int] = set()
        self._ephemeral: dict[int, dict] = {}
        self._stored_ts: set[int] = self.store.stored_ts()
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
        start = current_hour - self.rebuild_hours * HOUR_MS
        to_write: list[dict] = []
        for h in range(start, current_hour, HOUR_MS):
            if h in self._stored_ts or h in self._skipped_closed:
                continue
            if now_ms < h + HOUR_MS + self.finalize_grace_ms:
                continue
            row = build_hour(self.data_root, h, closed=True, now_ms=h + HOUR_MS,
                             provider=self.depth_provider, trade_cache=self._trade_cache)
            if not self._recorded_in_hour(row, h):
                self._skipped_closed.add(h)
                continue
            to_write.append(row)
        if to_write:
            self.store.append_closed_hours(to_write)
            for r in to_write:
                ts = int(r["ts"])
                self._stored_ts.add(ts)
                self._ephemeral.pop(ts, None)
            self.store.write_cursor({"last_closed_ts": max(int(r["ts"]) for r in to_write)})

    # ── public service methods ───────────────────────────────────────────

    def refresh(self, now_ms: int | None = None) -> None:
        now = int(now_ms if now_ms is not None else self.clock())
        current_hour = (now // HOUR_MS) * HOUR_MS
        self.last_error = None
        try:
            if self.current_ts != current_hour:
                if self.current_row is not None and self.current_ts is not None:
                    old = dict(self.current_row)
                    old["closed"] = True
                    self._ephemeral[self.current_ts] = normalize_row(old)
                self.current_ts = current_hour
                self.current_row = None
                self._current_trade = None
                self._trade_refresh_ms = None
                self._depth_sig = None
            self._refresh_live(now, current_hour)
            self._finalize_closed(now, current_hour)
            self._sync_positioning(now)
            self.last_refresh_ms = now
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
        for ts, r in self._ephemeral.items():
            if ts not in rows:
                rows[ts] = r
        if self.current_row is not None and self.current_ts == anchor:
            rows[anchor] = self.current_row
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

    def health(self) -> dict:
        latest = None
        if self.current_row is not None:
            latest = self.current_row.get("ts")
        if latest is None and self._stored_ts:
            latest = max(self._stored_ts)
        current_depth_as_of = None
        if self.current_row is not None:
            current_depth_as_of = self.current_row.get("depth_as_of")
        degraded = (self.last_error is not None or self._positioning_status.get("status") == "error")
        return {
            "status": "degraded" if degraded else "ok",
            "latest_hour_ts": int(latest) if latest is not None else None,
            "depth_as_of": int(current_depth_as_of) if current_depth_as_of is not None else None,
            "last_refresh_ms": int(self.last_refresh_ms) if self.last_refresh_ms is not None else None,
            "positioning": self._positioning_status,
            "error": self.last_error,
        }


def create_app(service: HourlyFlowService) -> FastAPI:
    app = FastAPI(title="RTB-Flow hourly flow indicator", docs_url=None, redoc_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(CORS_ORIGINS),
        allow_methods=["GET"],
        allow_headers=["*"],
    )

    @app.get("/api/hourly-flow")
    async def get_hourly_flow(hours: int = Query(default=48, ge=1, le=1000)):
        return service.get_hours(hours)

    @app.get("/api/hourly-flow/health")
    async def get_hourly_flow_health():
        return service.health()

    return app
