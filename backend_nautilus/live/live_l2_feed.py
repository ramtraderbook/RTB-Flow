"""LiveL2BookReconstructor + LiveL2FeedThread — live WS L2 order-book
reconstruction (Phase 6, raw-L2 depth feed pilot).

Produces the SAME `RawL2Snapshot` contract the backtest rail's chunked
loader produces (`backend_nautilus/backtest/data_loader.py`), so
`LayeringActor.on_data()` runs the IDENTICAL detection code whether the
snapshot arrived via `BacktestEngine.add_data()` replay dispatch or via
the live runner's owning-loop callback dispatch. Shared detection code does
not establish empirical cross-stream live/replay ordering or parity.

Sim-time discipline (CRITICAL, CLAUDE.md fidelity CORE rule — no legacy
precedent to audit this against, "the highest-risk code in the whole
slice"): every `RawL2Snapshot.ts_event`/`ts_init` emitted by
`LiveL2BookReconstructor` comes EXCLUSIVELY from the caller-supplied
`ts_ms` parameter — the Binance WS message's OWN embedded timestamp
(`T`, transaction time, falling back to `E`, event time, if `T` is absent
— SAME precedent as `backend/binance/stream_parser.py::parse_depth`).
`LiveL2BookReconstructor` contains ZERO `time.time()`/`time.monotonic()`/
`datetime.now()` calls — it is a pure, network-free state machine.
`LiveL2FeedThread` (the network-facing orchestrator) uses wall-clock ONLY
for connection-retry backoff SCHEDULING (I/O timing, never the data path)
— the same carve-out `LiveTradeRecorder`/`DepthL2RawRecorder` document for
their own periodic-flush scheduling.

Delivery: this feed calls its registered callback on its producer thread.
The live runner MUST marshal actor work to TradingNode.get_event_loop()
via the bounded OwnerLoopSnapshotDispatcher; it never calls the actor or
publishes to its msgbus from this thread. Side-car recording remains here
and does not prove actor consumption. Overflow/callback failure disables
actor delivery and invalidates Layering values on the owner loop until
session restart. No other actor's threading model is changed.

Binance Futures L2 sync procedure (official docs), fully implemented in
`LiveL2BookReconstructor` (pure, unit-tested without any network):
  1. Buffer WS diff messages until a REST snapshot (`GET /fapi/v1/depth`)
     is fetched (`LiveL2FeedThread`'s job).
  2. Drop any buffered diff with `u <= snapshot.lastUpdateId` — already
     folded into the snapshot, not a gap.
  3. The FIRST diff applied after the snapshot MUST satisfy
     `U <= lastUpdateId + 1 <= u` — if not, the book is flagged `gap=True`
     (the snapshot does not cleanly bridge this diff) but the diff is
     still applied (best-effort, never silently dropped).
  4. Every subsequent diff must satisfy `pu == prev.u` — a break sets
     `gap=True` AND LATCHES a desynced state (`synced` flips back to
     False) — mirrors the backtest rail's `DepthL2Reconstructor.
     iter_reconstructed_grid` (`backend/recorder/depth_l2_reconstructor.py`
     :534-586), which keeps `gap=True` for every sample until the walk
     crosses into the NEXT checkpoint re-seed, never just for the one
     diff that broke the sequence. Here the "next checkpoint re-seed" is a
     fresh REST snapshot: once desynced, `LiveL2FeedThread` re-enters its
     pre-sync buffering branch (same code path as the initial connect) and
     every snapshot emitted while unsynced is honestly `no_data=True`
     (JD round1 fix #1) until `apply_snapshot()` re-seeds the book, which
     clears the latch.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from typing import Any, Callable, Optional

from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.data.depth_sampling import DepthGridSampler
from backend_nautilus.indicators.depth.book_view import (
    BUCKETED_STORAGE_SAFETY_LEVELS_PER_SIDE,
)

logger = logging.getLogger(__name__)

PUBLIC_WS_BASE = "wss://fstream.binance.com/public"
MARKET_WS_BASE = "wss://fstream.binance.com/market"
# Binance USD-M splits high-frequency public streams (/public: depth) from
# regular market streams (/market: markPrice/aggTrade/forceOrder). An unrouted
# or /public markPrice request silently delivers no markPriceUpdate frames.
DIFF_STREAM_URL_TEMPLATE = (
    PUBLIC_WS_BASE + "/stream?streams={symbol}@depth@100ms"
)
SNAPSHOT_URL_TEMPLATE = "https://fapi.binance.com/fapi/v1/depth?symbol={symbol_upper}&limit={limit}"
SEED_LEVELS_PER_SIDE = 1000
# Legacy bounded depth for callers that explicitly opt into a top-of-book cap
# (intrabar paper/testnet live runs). Bar_close live Layering keeps the
# unbounded ba7f557e book: max_levels_per_side=None means no pruning.
MAX_BOOK_LEVELS_PER_SIDE = 1000


def depth_stream_url(symbol: str, base: str | None = None) -> str:
    resolved = (base or PUBLIC_WS_BASE).rstrip("/")
    return f"{resolved}/stream?streams={symbol.lower()}@depth@100ms"


def mark_price_stream_url(symbol: str, base: str | None = None) -> str:
    resolved = (base or MARKET_WS_BASE).rstrip("/")
    return f"{resolved}/stream?streams={symbol.lower()}@markPrice@1s"

# Wall-clock I/O-scheduling constants ONLY (connection retry backoff /
# pre-sync buffer diagnostics) — never used to timestamp a `RawL2Snapshot`
# (see module docstring). JD round1 fix #6: exponential backoff w/ cap +
# full jitter, folding the old fixed-5s reconnect delay AND the REST
# snapshot-retry delay into the same shape.
RECONNECT_DELAY_BASE_S = 5.0
RECONNECT_DELAY_MAX_S = 60.0
SNAPSHOT_RETRY_BASE_S = 1.0
SNAPSHOT_RETRY_MAX_S = 30.0

# JD round1 fix #6: pre-sync buffer is bounded — a REST snapshot fetch that
# keeps failing must never grow this buffer unboundedly. At the ~100ms WS
# cadence, 5000 entries is ~8.3 minutes of buffered diffs — generous safety
# margin before drop-oldest kicks in (with a rate-limited warning).
_MAX_PRESYNC_BUFFER = 5000
_BUFFER_DROP_WARN_INTERVAL_S = 5.0


def _backoff_delay_s(attempt: int, base: float, cap: float) -> float:
    """Backoff exponencial con cap + full jitter — SOLO scheduling de I/O
    (reconexión WS / reintento de snapshot REST), nunca el data path (ver
    docstring del módulo). `attempt` es 0-based (primer reintento = 0)."""
    raw = min(cap, base * (2 ** max(0, attempt)))
    return random.uniform(0.0, raw)


def _monotonic_now() -> float:
    """Dedicated wall-clock getter for reconnect-backoff SCHEDULING only
    (JD round2 fix W1) — kept as a separate, easily-mockable indirection
    instead of calling `time.monotonic()` inline, because asyncio's own
    event loop relies on the global `time` module internally and must
    never be hijacked by a test monkeypatch. Still I/O-scheduling only,
    never the data path (see module docstring)."""
    return time.monotonic()


# JD round2 fix W1: a session that stayed healthy for at least this long
# before disconnecting is treated as "healthy enough" to reset the
# reconnect-attempt counter back to 0 before backing off for the NEW blip
# — an isolated disconnect after hours of clean streaming must back off
# from a low base again, not from wherever years of unrelated earlier
# blips happened to leave the counter. Reuses the reconnect cap itself as
# the healthy-session threshold (same order of magnitude, no new tunable).
RECONNECT_HEALTHY_SESSION_S = RECONNECT_DELAY_MAX_S


class LiveL2BookReconstructor:
    """Pure, network-free order-book state machine — Binance Futures L2 sync
    procedure. Zero wall-clock reads: every emitted `RawL2Snapshot.ts_event`/
    `ts_init` comes from the caller-supplied `ts_ms` (the diff message's own
    embedded exchange timestamp).

    When ``max_levels_per_side`` is an int, live book retention is bounded to
    the top ``max_levels_per_side`` prices per side (highest bids / lowest
    asks).  ``None`` (the default, used by bar_close live Layering) means no
    bound, preserving ba7f557e behaviour for the whole session.
    """

    def __init__(
        self, instrument_id: Any, *,
        max_levels_per_side: int | None = None,
        price_band_per_side_usd: float | None = None,
    ) -> None:
        if max_levels_per_side is not None and (
            type(max_levels_per_side) is not int
            or isinstance(max_levels_per_side, bool)
            or max_levels_per_side <= 0
        ):
            raise ValueError("max_levels_per_side must be a positive integer or None")
        if price_band_per_side_usd is not None:
            try:
                band = float(price_band_per_side_usd)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "price_band_per_side_usd must be a positive finite number or None"
                ) from exc
            if isinstance(price_band_per_side_usd, bool) or not (
                math.isfinite(band) and band > 0.0
            ):
                raise ValueError(
                    "price_band_per_side_usd must be a positive finite number or None"
                )
            price_band_per_side_usd = band
        self._instrument_id = instrument_id
        self._max_levels_per_side = max_levels_per_side
        self._price_band_per_side_usd = price_band_per_side_usd
        self._has_emitted = False
        self._pending_reseed = False
        self._bids: dict[float, float] = {}
        self._asks: dict[float, float] = {}
        # Per-side extreme touch anchors since the last seed.  Pruning must
        # never tighten on the side the price is leaving: when price rises,
        # the bid anchor stays at the lowest bid touch seen (so lower bids
        # needed on a return stay), and when price falls, the ask anchor stays
        # at the highest ask touch seen.  Anchors move only toward new price
        # extremes (expanding the retained band), never back inward.
        self._bid_anchor: Optional[float] = None
        self._ask_anchor: Optional[float] = None
        self._synced = False
        self._last_update_id = -1
        self._prev_u: Optional[int] = None
        # JD round1 fix #1: latched desync state — set True the instant a
        # sequence break is detected, cleared ONLY by `apply_snapshot()`
        # (a genuine re-seed). While latched, `_synced` is forced back to
        # False so the caller (`LiveL2FeedThread`) re-enters its pre-sync
        # buffering/REST-refetch branch instead of silently chaining
        # `gap=False` over a book that is still corrupted.
        self._desynced = False
        self._seed_bid_levels = 0
        self._seed_ask_levels = 0
        self._pruned_ever = False
        self._grid = DepthGridSampler()
        self._grid_gap_pending = False
        self._last_diff_ts_ms: int | None = None

    def _prune_book(self) -> None:
        band = self._price_band_per_side_usd
        if band is not None:
            # Price-band retention anchored to the per-side extreme touch
            # since the seed (never to the current touch alone): keeping the
            # extreme anchor ensures a normal move never discards levels on
            # the side the price is leaving that it may need when it returns.
            # A high safety cap trims only pathological growth.
            if self._bids:
                best_bid = max(self._bids)
                if self._bid_anchor is None or best_bid < self._bid_anchor:
                    self._bid_anchor = best_bid
                cutoff_bid = self._bid_anchor - band
                if min(self._bids) < cutoff_bid:
                    self._bids = {
                        price: qty for price, qty in self._bids.items()
                        if price >= cutoff_bid
                    }
                    self._pruned_ever = True
                if len(self._bids) > BUCKETED_STORAGE_SAFETY_LEVELS_PER_SIDE:
                    keep = sorted(self._bids, reverse=True)[
                        :BUCKETED_STORAGE_SAFETY_LEVELS_PER_SIDE
                    ]
                    self._bids = {price: self._bids[price] for price in keep}
                    self._pruned_ever = True
            if self._asks:
                best_ask = min(self._asks)
                if self._ask_anchor is None or best_ask > self._ask_anchor:
                    self._ask_anchor = best_ask
                cutoff_ask = self._ask_anchor + band
                if max(self._asks) > cutoff_ask:
                    self._asks = {
                        price: qty for price, qty in self._asks.items()
                        if price <= cutoff_ask
                    }
                    self._pruned_ever = True
                if len(self._asks) > BUCKETED_STORAGE_SAFETY_LEVELS_PER_SIDE:
                    keep = sorted(self._asks)[
                        :BUCKETED_STORAGE_SAFETY_LEVELS_PER_SIDE
                    ]
                    self._asks = {price: self._asks[price] for price in keep}
                    self._pruned_ever = True
            return
        limit = self._max_levels_per_side
        if limit is None:
            return
        if len(self._bids) > limit:
            keep = sorted(self._bids, reverse=True)[:limit]
            self._bids = {price: self._bids[price] for price in keep}
            self._pruned_ever = True
        if len(self._asks) > limit:
            keep = sorted(self._asks)[:limit]
            self._asks = {price: self._asks[price] for price in keep}
            self._pruned_ever = True

    def book_stats(self) -> dict[str, Any]:
        """Expose stored depth and seed coverage for the live status."""
        if self._price_band_per_side_usd is not None:
            storage_mode = "bucketed_price_band"
        elif self._max_levels_per_side is None:
            storage_mode = "unbounded"
        else:
            storage_mode = "raw_level_limit"
        return {
            "max_levels_per_side": self._max_levels_per_side,
            "price_band_per_side_usd": self._price_band_per_side_usd,
            "storage_mode": storage_mode,
            "seed_limit_per_side": SEED_LEVELS_PER_SIDE,
            "seed_bid_levels": self._seed_bid_levels,
            "seed_ask_levels": self._seed_ask_levels,
            "seed_may_be_truncated": (
                self._seed_bid_levels >= SEED_LEVELS_PER_SIDE
                or self._seed_ask_levels >= SEED_LEVELS_PER_SIDE
            ),
            "stored_bid_levels": len(self._bids),
            "stored_ask_levels": len(self._asks),
            "pruned_ever": self._pruned_ever,
        }

    @property
    def synced(self) -> bool:
        return self._synced

    def reset(self) -> None:
        """Discard all book state — forces the next `process_diff()` call to
        return None until `apply_snapshot()` re-seeds it. Called on every WS
        reconnect (a fresh REST snapshot is mandatory after any reconnect —
        diffs from a dropped connection can never be trusted to bridge)."""
        self._bids = {}
        self._asks = {}
        self._bid_anchor = None
        self._ask_anchor = None
        self._synced = False
        self._last_update_id = -1
        self._prev_u = None
        self._desynced = False
        self._seed_bid_levels = 0
        self._seed_ask_levels = 0
        self._pruned_ever = False
        self._grid.reset()
        self._grid_gap_pending = False
        self._last_diff_ts_ms = None

    def apply_snapshot(self, last_update_id: int, bids: dict[float, float], asks: dict[float, float]) -> None:
        """Seed the local book from a REST snapshot. Must be called before
        `process_diff()` can produce a real (non-dropped) book update.
        Clears the desync latch (fix #1) — a fresh snapshot is a genuine
        re-seed, exactly like crossing into the next checkpoint on the
        backtest rail."""
        self._pending_reseed = self._has_emitted
        self._bids = {float(p): float(q) for p, q in bids.items() if float(q) > 0}
        self._asks = {float(p): float(q) for p, q in asks.items() if float(q) > 0}
        self._bid_anchor = None
        self._ask_anchor = None
        self._seed_bid_levels = len(self._bids)
        self._seed_ask_levels = len(self._asks)
        self._prune_book()
        self._last_update_id = int(last_update_id)
        self._synced = True
        self._desynced = False
        # Force the NEXT diff to re-validate the U/u bridge against this
        # fresh snapshot (see `process_diff`'s `_prev_u is None` branch).
        self._prev_u = None
        self._grid.reset()
        self._grid_gap_pending = False
        self._last_diff_ts_ms = None

    def process_diff(
        self,
        *,
        first_update_id: int,
        final_update_id: int,
        prev_final_update_id: int,
        ts_ms: int,
        bids: list[tuple[float, float]],
        asks: list[tuple[float, float]],
    ) -> Optional[RawL2Snapshot]:
        """Apply one WS diff and return the resulting `RawL2Snapshot`, or
        None when the diff carries no new information to publish:

          - not yet synced to a REST snapshot (the caller/`LiveL2FeedThread`
            is responsible for buffering pre-sync diffs and emitting an
            honest `no_data_snapshot()` while waiting — that "no seed
            checkpoint" semantics lives one layer up, not here);
          - `final_update_id <= last_update_id` — already folded into the
            seed snapshot, a true no-op, NOT a gap.

        JD round1 fix #1: a sequence break latches `_desynced=True` and
        forces `_synced` back to False — the diff that DETECTED the break
        is still applied and returned with `gap=True` (best-effort, never
        silently dropped, same as before), but every diff AFTER it is
        refused (`None`, pre-sync semantics) until a fresh `apply_snapshot()`
        clears the latch. This is what makes the caller re-enter its
        pre-sync buffering/REST-refetch branch instead of chaining
        `gap=False` over a permanently corrupted book.
        """
        if not self._synced:
            return None
        if final_update_id <= self._last_update_id:
            return None

        gap = False
        if self._prev_u is None:
            # First diff applied after a (re)sync — must bridge the snapshot.
            if not (first_update_id <= self._last_update_id + 1 <= final_update_id):
                gap = True
        elif prev_final_update_id != -1 and prev_final_update_id != self._prev_u:
            gap = True

        if gap:
            self._desynced = True

        for price, qty in bids:
            if qty == 0:
                self._bids.pop(price, None)
            else:
                self._bids[price] = qty
        for price, qty in asks:
            if qty == 0:
                self._asks.pop(price, None)
            else:
                self._asks[price] = qty
        self._prune_book()
        self._prev_u = final_update_id

        if self._desynced:
            # Latch (fix #1): force the caller back into pre-sync semantics
            # for every diff AFTER this one, until `apply_snapshot()`
            # genuinely re-seeds the book. This diff itself is still
            # returned below with `gap=True` — never silently dropped.
            self._synced = False

        reseed = self._pending_reseed
        self._pending_reseed = False
        self._has_emitted = True
        return self._snapshot_at(ts_ms, gap=gap, reseed=reseed)

    def _snapshot_at(self, ts_ms: int, *, gap: bool = False,
                     reseed: bool = False) -> RawL2Snapshot:
        ts_ns = int(ts_ms) * 1_000_000
        bid_prices = sorted(self._bids.keys(), reverse=True)
        ask_prices = sorted(self._asks.keys())
        return RawL2Snapshot(
            instrument_id=self._instrument_id,
            bid_prices=bid_prices,
            bid_qtys=[self._bids[p] for p in bid_prices],
            ask_prices=ask_prices,
            ask_qtys=[self._asks[p] for p in ask_prices],
            gap=gap,
            no_data=False,
            reseed=reseed,
            ts_event=ts_ns,
            ts_init=ts_ns,
        )

    def _emit_grid_boundaries(self, boundaries: list[int]) -> list[RawL2Snapshot]:
        out: list[RawL2Snapshot] = []
        for ts in boundaries:
            gap = self._grid_gap_pending
            reseed = self._pending_reseed
            if reseed:
                self._pending_reseed = False
            self._has_emitted = True
            out.append(self._snapshot_at(ts, gap=gap, reseed=reseed))
        return out

    def process_diff_grid(
        self,
        *,
        first_update_id: int,
        final_update_id: int,
        prev_final_update_id: int,
        ts_ms: int,
        bids: list[tuple[float, float]],
        asks: list[tuple[float, float]],
    ) -> list[RawL2Snapshot]:
        """Apply one diff and return the Replay-grid snapshots it proves.

        Boundaries strictly before the diff's exchange time belong to the
        state before this diff; they are emitted now because this diff proves
        they are complete.  The diff itself then belongs to the boundary at or
        after ``ts_ms``, emitted later when a diff after that boundary (or an
        explicit flush) proves it complete.
        """
        if not self._synced:
            return []
        if final_update_id <= self._last_update_id:
            return []

        gap = False
        if self._prev_u is None:
            if not (first_update_id <= self._last_update_id + 1 <= final_update_id):
                gap = True
        elif prev_final_update_id != -1 and prev_final_update_id != self._prev_u:
            gap = True
        if gap:
            self._desynced = True
            # A broken predecessor proves nothing after the last good diff:
            # the elapsed boundaries are not proven either.
            self._grid_gap_pending = True

        due = self._grid.boundaries_before(ts_ms)
        out = self._emit_grid_boundaries(due)

        for price, qty in bids:
            if qty == 0:
                self._bids.pop(price, None)
            else:
                self._bids[price] = qty
        for price, qty in asks:
            if qty == 0:
                self._asks.pop(price, None)
            else:
                self._asks[price] = qty
        self._prune_book()
        self._prev_u = final_update_id
        self._last_diff_ts_ms = int(ts_ms)
        if self._desynced:
            self._synced = False
            # No later diff can complete this episode's pending boundary:
            # deliver it now with its flags before the caller re-seeds.
            out.extend(self._emit_grid_boundaries(
                self._grid.boundaries_through(ts_ms),
            ))
        return out

    def flush_grid(self) -> list[RawL2Snapshot]:
        """Deliver pending grid boundaries at stream end (no later diff)."""
        if self._last_diff_ts_ms is None:
            return []
        if not (self._has_emitted or self._pending_reseed or self._grid_gap_pending
                or self._grid.next_boundary_ms is not None):
            return []
        boundaries = self._grid.boundaries_through(self._last_diff_ts_ms)
        return self._emit_grid_boundaries(boundaries)

    @staticmethod
    def no_data_snapshot(instrument_id: Any, ts_ms: int) -> RawL2Snapshot:
        """A `no_data=True` snapshot for the pre-sync window — the live-rail
        counterpart of the backtest chunked loader's "no seed checkpoint"
        case (spec "no seed checkpoint is distinguishable from a mid-stream
        gap"). `ts_ms` MUST be the diff message's own embedded exchange
        timestamp, never wall-clock."""
        ts_ns = int(ts_ms) * 1_000_000
        return RawL2Snapshot(
            instrument_id=instrument_id,
            bid_prices=[], bid_qtys=[], ask_prices=[], ask_qtys=[],
            gap=False, no_data=True,
            ts_event=ts_ns, ts_init=ts_ns,
        )


def _parse_diff_message(raw: Any) -> Optional[dict]:
    """Parse one raw `@depth@100ms` WS text frame into a plain dict.

    `ts_ms` uses `T` (transaction time) falling back to `E` (event time) —
    same precedent as `backend/binance/stream_parser.py::parse_depth`. Both
    fields are exchange-embedded, never receipt/wall-clock time. Returns
    None for a non-`depthUpdate` frame or any parse failure (malformed data
    handled gracefully, never raises — CLAUDE.md "Manejar gracefully:
    desconexiones, datos malformados")."""
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if isinstance(data, dict) and "stream" in data and "data" in data:
        data = data.get("data")
    if not isinstance(data, dict) or data.get("e") != "depthUpdate":
        return None
    try:
        return {
            "U": int(data["U"]),
            "u": int(data["u"]),
            "pu": int(data.get("pu", -1)),
            "ts_ms": int(data.get("T", data.get("E", 0))),
            "bids": [(float(p), float(q)) for p, q in data.get("b", [])],
            "asks": [(float(p), float(q)) for p, q in data.get("a", [])],
        }
    except Exception:
        return None


def _parse_mark_price_message(raw: Any) -> Optional[dict]:
    """Parse one public markPrice@1s frame (raw or combined-stream envelope)."""
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if isinstance(data, dict) and "stream" in data and "data" in data:
        data = data.get("data")
    if not isinstance(data, dict) or data.get("e") != "markPriceUpdate":
        return None
    try:
        ts_ms = int(data.get("E", data.get("T", 0)))
        price = float(data["p"])
        if ts_ms <= 0 or not (price > 0.0 and price == price and price != float("inf")):
            return None
        return {"ts_ms": ts_ms, "price": price}
    except Exception:
        return None


class LiveL2FeedThread(threading.Thread):
    """Background daemon: owns the Binance `@depth@100ms` WS connection +
    the REST snapshot sync, calls `on_snapshot` on the producer thread.
    The runner marshals actor delivery onto the owning loop (see above).

    Mirrors `_OIPollerThread`'s lifecycle (`start()`/`stop()`, daemon
    thread, own retry/backoff) — owns its OWN asyncio event loop (created
    fresh in `run()`, never the TradingNode's loop) so a WS stall/reconnect
    here can never block the trading engine thread.
    """

    def __init__(
        self,
        instrument_id: Any,
        on_snapshot: Callable[[RawL2Snapshot], None],
        symbol: str = "btcusdt",
        testnet: bool = False,
        on_status: Optional[Callable[[str, str], None]] = None,
        public_ws_base: str | None = None,
        market_ws_base: str | None = None,
        max_levels_per_side: int | None = None,
        price_band_per_side_usd: float | None = None,
    ) -> None:
        super().__init__(daemon=True, name="LiveL2Feed")
        self._instrument_id = instrument_id
        self._on_snapshot = on_snapshot
        self._on_status = on_status
        self._mark_price: float = 0.0
        self._mark_price_ts_ms: int = -1
        self._symbol = symbol.lower()
        self._public_ws_base = (public_ws_base or PUBLIC_WS_BASE).rstrip("/")
        self._market_ws_base = (market_ws_base or MARKET_WS_BASE).rstrip("/")
        # Futures depth WS/REST are read-only public market data — same
        # rationale `_OIPollerThread` documents (G17) for always hitting
        # mainnet fapi regardless of the `--testnet` data lane: no account
        # isolation concern querying public depth, and Binance's public
        # testnet WS/REST depth endpoints are not reliably available.
        # `testnet` kept for call-site symmetry, intentionally unused here.
        self._testnet = testnet
        self._reconstructor = LiveL2BookReconstructor(
            instrument_id,
            max_levels_per_side=max_levels_per_side,
            price_band_per_side_usd=price_band_per_side_usd,
        )
        self._stop_event = threading.Event()
        self._log = logging.getLogger("live.l2_feed")
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._tasks: set[asyncio.Task] = set()
        self._last_buffer_drop_warn_wall: float = 0.0

    @property
    def mark_price(self) -> float:
        return float(self._mark_price)

    def book_stats(self) -> dict[str, Any]:
        return self._reconstructor.book_stats()

    @property
    def mark_price_ts_ms(self) -> int:
        """Exchange event time (ms) of the latest markPriceUpdate, or -1."""
        return int(self._mark_price_ts_ms)

    def _notify_status(self, kind: str, detail: str = "") -> None:
        callback = self._on_status
        if callback is None:
            return
        try:
            callback(kind, detail)
        except Exception as exc:
            self._log.warning("LiveL2FeedThread: on_status callback error: %s", exc)

    def _apply_mark_price_message(self, parsed: dict) -> None:
        ts_ms = int(parsed["ts_ms"])
        if ts_ms < self._mark_price_ts_ms:
            return
        self._mark_price_ts_ms = ts_ms
        self._mark_price = float(parsed["price"])

    def stop(self) -> None:
        self._stop_event.set()
        loop = self._loop
        if loop is not None and loop.is_running():
            def _cancel_tasks() -> None:
                for task in list(self._tasks):
                    task.cancel()

            try:
                loop.call_soon_threadsafe(_cancel_tasks)
            except RuntimeError:
                pass

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._main())
        except Exception as exc:
            # JD round1 fix #8: `stop()` schedules `loop.stop()` via
            # `call_soon_threadsafe`, which makes `run_until_complete`
            # raise "Event loop stopped before Future completed." on EVERY
            # graceful shutdown — that is expected control flow, not a
            # crash. Only log at ERROR (with traceback) when the stop was
            # NOT requested by us.
            if self._stop_event.is_set():
                self._log.info("LiveL2FeedThread stopped (graceful shutdown): %s", exc)
            else:
                self._log.error("LiveL2FeedThread crashed: %s", exc, exc_info=True)
        finally:
            try:
                loop.close()
            except Exception:
                pass

    async def _main(self) -> None:
        if self._stop_event.is_set():
            return
        try:
            import websockets
        except ImportError:
            self._log.error(
                "LiveL2FeedThread: 'websockets' package not installed — "
                "raw-L2 live feed disabled (LayeringActor will only see "
                "no_data snapshots)."
            )
            return

        depth_url = depth_stream_url(self._symbol, self._public_ws_base)
        mark_url = mark_price_stream_url(self._symbol, self._market_ws_base)
        # Two independent routed connections: depth (/public) and markPrice
        # (/market). A stall or reconnect in one must not interrupt the other.
        depth_task = asyncio.create_task(
            self._depth_loop(websockets, depth_url), name="live-l2-depth",
        )
        mark_task = asyncio.create_task(
            self._mark_loop(websockets, mark_url), name="live-l2-mark",
        )
        self._tasks = {depth_task, mark_task}
        try:
            done, _ = await asyncio.wait(
                {depth_task, mark_task}, return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                if not task.cancelled():
                    task.result()
        except asyncio.CancelledError:
            if not self._stop_event.is_set():
                raise
        finally:
            for task in (depth_task, mark_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(depth_task, mark_task, return_exceptions=True)
            self._tasks = set()

    async def _depth_loop(self, websockets_module: Any, diff_url: str) -> None:
        reconnect_attempt = 0
        while not self._stop_event.is_set():
            # JD round2 fix W1: capture the session start so a disconnect
            # AFTER a long, healthy streaming period can reset the backoff
            # instead of inheriting whatever attempt count earlier,
            # unrelated blips left behind.
            session_start = _monotonic_now()
            try:
                await self._run_session(websockets_module, diff_url)
                # Clean return (stop requested, or the remote closed the
                # session without raising) — not a failure, reset backoff.
                reconnect_attempt = 0
            except Exception as exc:
                self._notify_status("disconnected", f"{type(exc).__name__}: {exc}")
                session_duration = _monotonic_now() - session_start
                if session_duration >= RECONNECT_HEALTHY_SESSION_S:
                    reconnect_attempt = 0
                reconnect_attempt += 1
                delay = _backoff_delay_s(
                    reconnect_attempt - 1, RECONNECT_DELAY_BASE_S, RECONNECT_DELAY_MAX_S,
                )
                self._log.warning(
                    "LiveL2FeedThread session error (%s) — reconnecting in %.1fs (attempt %d)",
                    exc, delay, reconnect_attempt,
                )
                self._reconstructor.reset()
                if self._stop_event.is_set():
                    return
                await asyncio.sleep(delay)
                continue
            if not self._stop_event.is_set():
                self._notify_status("disconnected", "stream closed")
            self._reconstructor.reset()
            if self._stop_event.is_set():
                return
            await asyncio.sleep(RECONNECT_DELAY_BASE_S)

    async def _mark_loop(self, websockets_module: Any, mark_url: str) -> None:
        reconnect_attempt = 0
        loop = asyncio.get_running_loop()
        while not self._stop_event.is_set():
            session_start = loop.time()
            try:
                await self._run_mark_session(websockets_module, mark_url)
                reconnect_attempt = 0
            except Exception as exc:
                session_duration = loop.time() - session_start
                if session_duration >= RECONNECT_HEALTHY_SESSION_S:
                    reconnect_attempt = 0
                reconnect_attempt += 1
                delay = _backoff_delay_s(
                    reconnect_attempt - 1, RECONNECT_DELAY_BASE_S, RECONNECT_DELAY_MAX_S,
                )
                self._log.warning(
                    "LiveL2FeedThread markPrice session error (%s) — reconnecting in %.1fs (attempt %d)",
                    exc, delay, reconnect_attempt,
                )
                if self._stop_event.is_set():
                    return
                await asyncio.sleep(delay)
                continue
            if not self._stop_event.is_set():
                self._log.warning("LiveL2FeedThread markPrice stream closed — reconnecting")
            if self._stop_event.is_set():
                return
            await asyncio.sleep(RECONNECT_DELAY_BASE_S)

    async def _run_mark_session(self, websockets_module: Any, mark_url: str) -> None:
        async with websockets_module.connect(
            mark_url, ping_interval=20, ping_timeout=20,
        ) as ws:
            self._log.info("LiveL2FeedThread markPrice connected: %s", mark_url)
            async for raw in ws:
                if self._stop_event.is_set():
                    return
                mark = _parse_mark_price_message(raw)
                if mark is not None:
                    self._apply_mark_price_message(mark)

    async def _run_session(self, websockets_module: Any, diff_url: str) -> None:
        # JD round1 fix #6: bounded pre-sync buffer — deque(maxlen=...)
        # drop-oldest instead of unbounded growth while REST resync keeps
        # failing/retrying.
        buffer: "deque[dict]" = deque(maxlen=_MAX_PRESYNC_BUFFER)
        snapshot_fetch_inflight = False
        snapshot_fetch_failures = 0
        # JD round1 fix #2: emit the honest "no seed checkpoint yet"
        # no_data marker ONCE per desync episode (not once per buffered
        # msg) so ts_event stays monotonic non-decreasing once the buffer
        # is replayed as real snapshots after a successful resync — see
        # module docstring point 4 and this method's own detailed note
        # below.
        no_data_emitted_for_episode = False
        async with websockets_module.connect(diff_url, ping_interval=20, ping_timeout=20) as ws:
            self._log.info("LiveL2FeedThread connected: %s", diff_url)
            self._notify_status("connected", "")
            async for raw in ws:
                if self._stop_event.is_set():
                    return
                msg = _parse_diff_message(raw)
                if msg is None:
                    mark = _parse_mark_price_message(raw)
                    if mark is not None:
                        self._apply_mark_price_message(mark)
                    continue

                if not self._reconstructor.synced:
                    if len(buffer) == (buffer.maxlen or 0):
                        self._warn_buffer_drop_rate_limited()
                    buffer.append(msg)  # deque auto-drops oldest when full
                    if not no_data_emitted_for_episode:
                        # Exactly ONE no_data marker per desync episode.
                        #
                        # Why not one per buffered message (the old
                        # behavior): if the REST snapshot fetch has to
                        # retry (network hiccup), MULTIPLE messages queue
                        # up here before the fetch finally succeeds. Each
                        # one used to emit its own no_data(ts_i) in arrival
                        # order (ts1..tsN), and THEN, once synced, the
                        # buffered msgs (ts1..tsN again) were replayed as
                        # real snapshots — so ts_event went
                        # ts1,ts2,...,tsN, ts1,ts2,...,tsN: a hard backward
                        # jump on every multi-retry resync, which the
                        # LayeringActor's sim-time throttle (derives now_s
                        # solely from ts_event) silently drops, and which
                        # corrupts `_block_history` deque ordering.
                        #
                        # Emitting the marker only once (at ts of the FIRST
                        # buffered msg of this episode) and then replaying
                        # ALL buffered diffs (ts1..tsN, already ascending —
                        # WS delivers in arrival order) keeps the full
                        # sequence monotonic non-decreasing:
                        # no_data(ts1), real(ts1), real(ts2), ..., real(tsN).
                        #
                        # JD round2 fix C1: stamp the marker with the
                        # OLDEST ts currently sitting in `buffer`, NOT
                        # necessarily `msg`'s own ts. If a PRIOR mid-replay
                        # re-desync (below) carried OLDER leftover diffs
                        # forward into this same buffer, `msg` (the newest
                        # arrival) is no longer the oldest pending ts —
                        # stamping with `msg["ts_ms"]` alone would emit a
                        # marker NEWER than those leftovers, which then
                        # replay AFTER it (a backward ts_event jump
                        # delivered to LayeringActor: throttle drops them
                        # + corrupts `_block_history` deque ordering). This
                        # is a second, independent guard for the same
                        # invariant the "don't reset the flag" change
                        # below already protects.
                        marker_ts = min(m["ts_ms"] for m in buffer)
                        self._emit(
                            LiveL2BookReconstructor.no_data_snapshot(self._instrument_id, marker_ts)
                        )
                        no_data_emitted_for_episode = True
                    if not snapshot_fetch_inflight:
                        snapshot_fetch_inflight = True
                        snapshot = await self._fetch_snapshot()
                        snapshot_fetch_inflight = False
                        if snapshot is None:
                            snapshot_fetch_failures += 1
                            delay = _backoff_delay_s(
                                snapshot_fetch_failures - 1,
                                SNAPSHOT_RETRY_BASE_S, SNAPSHOT_RETRY_MAX_S,
                            )
                            await asyncio.sleep(delay)  # I/O backoff only
                            continue  # retry on the next incoming message
                        last_update_id, bids, asks = snapshot
                        replay = [m for m in buffer if m["u"] > last_update_id]
                        self._reconstructor.apply_snapshot(last_update_id, bids, asks)
                        buffer.clear()
                        # JD round2 fix C1: only clear the "marker owed"
                        # flag once this episode's pending diffs are FULLY
                        # drained (no mid-replay re-desync leftover carried
                        # forward, see below). A carried-forward leftover
                        # is OLDER than any newly-arriving message that
                        # will be appended to `buffer` next — suppressing
                        # a fresh marker for that next message (which
                        # would be stamped newer) prevents it from
                        # preceding the older leftover's eventual replay.
                        leftover_nonempty = False
                        redesynced = False
                        for i, m in enumerate(replay):
                            self._apply_and_emit(m, flush=False)
                            if not self._reconstructor.synced:
                                # Fix #1's latch fired AGAIN mid-replay (the
                                # fresh snapshot itself didn't cleanly
                                # bridge — a genuinely bad re-seed). Stop
                                # replaying immediately (the book is
                                # suspect again) and carry the REMAINING
                                # un-replayed buffered diffs into the NEXT
                                # episode's buffer instead of silently
                                # discarding them — same "never silently
                                # dropped" guarantee `process_diff` already
                                # honors for a single diff. The next loop
                                # iteration re-enters this same branch
                                # (`not self._reconstructor.synced`), which
                                # buffers them alongside newly-arriving
                                # messages and drives a fresh REST refetch.
                                redesynced = True
                                for leftover in replay[i + 1:]:
                                    buffer.append(leftover)
                                leftover_nonempty = bool(replay[i + 1:])
                                break
                        if not leftover_nonempty:
                            no_data_emitted_for_episode = False
                        if redesynced:
                            # JD round2 fix W2: a snapshot that succeeded
                            # at the network level but failed to bridge
                            # (mid-replay re-desync) must still count
                            # toward the REST backoff — otherwise a
                            # persistently-bad-reseed loop refetches on
                            # every ~100ms incoming message with ZERO
                            # backoff (429/418 risk against Binance REST).
                            snapshot_fetch_failures += 1
                            delay = _backoff_delay_s(
                                snapshot_fetch_failures - 1,
                                SNAPSHOT_RETRY_BASE_S, SNAPSHOT_RETRY_MAX_S,
                            )
                            await asyncio.sleep(delay)  # I/O backoff only
                        else:
                            snapshot_fetch_failures = 0
                    continue

                self._apply_and_emit(msg, flush=False)
                # `process_diff` may itself latch a desync mid-stream (fix
                # #1) — no extra handling needed here: the NEXT loop
                # iteration re-checks `self._reconstructor.synced` and
                # falls straight into the pre-sync buffering branch above,
                # starting a fresh episode with an empty buffer.
        # Stream closed cleanly: no later diff can complete the last pending
        # grid boundary, so deliver it with its accumulated state.
        for snapshot in self._reconstructor.flush_grid():
            self._emit(snapshot)

    def _warn_buffer_drop_rate_limited(self) -> None:
        now = time.monotonic()  # I/O-scheduling diagnostic only.
        if now - self._last_buffer_drop_warn_wall >= _BUFFER_DROP_WARN_INTERVAL_S:
            self._last_buffer_drop_warn_wall = now
            self._log.warning(
                "LiveL2FeedThread: pre-sync buffer full (maxlen=%d) — dropping oldest "
                "buffered diff(s) (rate-limited warning; REST resync is taking too "
                "long or failing repeatedly).",
                _MAX_PRESYNC_BUFFER,
            )

    def _apply_and_emit(self, msg: dict, *, flush: bool = True) -> None:
        snapshots = self._reconstructor.process_diff_grid(
            first_update_id=msg["U"],
            final_update_id=msg["u"],
            prev_final_update_id=msg["pu"],
            ts_ms=msg["ts_ms"],
            bids=msg["bids"],
            asks=msg["asks"],
        )
        if flush:
            snapshots.extend(self._reconstructor.flush_grid())
        for snapshot in snapshots:
            self._emit(snapshot)

    def _emit(self, snapshot: RawL2Snapshot) -> None:
        try:
            self._on_snapshot(snapshot)
        except Exception as exc:
            self._log.warning("LiveL2FeedThread: on_snapshot callback error: %s", exc)

    async def _fetch_snapshot(self) -> Optional[tuple]:
        url = SNAPSHOT_URL_TEMPLATE.format(
            symbol_upper=self._symbol.upper(), limit=SEED_LEVELS_PER_SIDE,
        )
        loop = asyncio.get_running_loop()

        def _do_fetch() -> dict:
            with urllib.request.urlopen(url, timeout=10) as resp:
                return json.loads(resp.read().decode())

        try:
            data = await loop.run_in_executor(None, _do_fetch)
        except (urllib.error.URLError, Exception) as exc:
            self._log.warning("LiveL2FeedThread: REST depth snapshot fetch failed: %s", exc)
            self._notify_status("rest_failure", f"{type(exc).__name__}: {exc}")
            return None
        try:
            last_update_id = int(data["lastUpdateId"])
            bids = {float(p): float(q) for p, q in data.get("bids", [])}
            asks = {float(p): float(q) for p, q in data.get("asks", [])}
        except Exception as exc:
            self._log.warning("LiveL2FeedThread: malformed REST depth snapshot payload: %s", exc)
            self._notify_status("rest_failure", f"malformed snapshot: {type(exc).__name__}")
            return None
        return last_update_id, bids, asks
