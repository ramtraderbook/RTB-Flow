"""LayeringActor — Nautilus port of legacy LAYERING detector (Módulo 3.2,
raw-L2 depth feed pilot, Phase 5).

Single-stream actor: consumes `RawL2Snapshot` directly (full per-price book,
no bucket aggregation — same D1 rationale as design.md: legacy
`_detect_static_layering` computes `avg_qty` over ALL quantities of the
book, so a bucketed/capped input would corrupt the threshold, not just lose
depth).

Re-authored from `backend/indicators/depth/layering.py` (`LayeringDetector`)
onto sim-time: the legacy `now = time.time()` (layering.py:41) is
EXTERMINATED here — `now_s = data.ts_event / 1e9` is the only time source
(fidelity CORE rule, CLAUDE.md — "Prohibido time.monotonic() o
datetime.now()/time.time() en código que afecte la salida del pipeline").
Static/dynamic detection THRESHOLDS/CONSTANTS are ported verbatim (same
`LAYERING_MIN_LEVELS`, ratios, 11 published keys) — but the DETECTION
CADENCE is NOT verbatim: this port additionally gates `on_data()` behind
`DEPTH_INDICATOR_THROTTLE_S` (0.5s sim-time), a throttle legacy's per-tick
`LayeringDetector` never had (legacy runs off the raw trade stream with no
0.5s gate). See "ACCEPTED SCREENING-tier deviation" below.

ACCEPTED SCREENING-tier deviation (ADR-6, G10 — same disclosure
`StackingActor` documents for its own throttle, `stacking_actor.py:24-35`):
the throttle `return` in `on_data()` fires BEFORE any book/state update, so
a snapshot arriving inside the 0.5s throttle window is skipped in full —
static layering is never (re)computed for it, and no new dynamic block is
appended from it. Static detection therefore only "sees" post-throttle
snapshots, coarser than legacy's per-tick (~100ms cadence) resolution.
Dynamic layering keeps evaluating against the *previously trusted* block
history (unaffected by a throttled-out snapshot), so the 120s window
naturally decays instead of resetting. This is a deliberate tradeoff
(Cribado, not VALIDATED/paper/real) — not a bug to silently patch.

The throttle is configurable per strategy via `evaluation.l2_update_ms`
(100, 200, 300, 400 or 500 ms; only in `interval`/`on_change` modes). The
default remains 500 ms (`DEPTH_INDICATOR_THROTTLE_S`) and keeps the existing
float sim-time comparison byte-identical; configured values use exact
integer milliseconds so every 100 ms raw-L2 sample is published when 100 is
selected.

Degrade contract (design D1 / spec "no seed checkpoint is distinguishable
from a mid-stream gap"): a snapshot with `gap=True` or `no_data=True` is a
SUSPECT book — the actor NEVER computes static layering from it. It is fed
as an EMPTY book to `_detect_static_layering`, which structurally returns
`False, [], 0.0` for any book under `LAYERING_MIN_LEVELS` — this is the
"never compute on a suspect book" guarantee, without a second code path.
Dynamic layering keeps evaluating against the *previously trusted* block
history (unaffected by a suspect snapshot, since no new block is appended
when static detection yields nothing), so the 120s window naturally decays
instead of being silently reset.

Symmetric bid/ask (spec "output parity"): `_detect_static_layering` runs
identically for both sides (only the sort direction flips), so there is a
single code path for both — no bid-only/ask-only special-casing.

Trust tier: SCREENING-only (Cribado). Not valid for VALIDATED/paper/testnet/
real promotion (inherits the DepthSnapshotActor/WallActor/StackingActor/
ExhaustionActor precedent — additive `DEPTH_ACTORS` extension,
`actor_planner.py`).
"""
from __future__ import annotations

import logging
import math
import statistics
import sys
from collections import deque
from dataclasses import dataclass
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import DataType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.depth_data import RawL2Snapshot, record_depth_publication
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

# Sim-time publish throttle (seconds) — same constant/idiom as
# stacking_actor.py/exhaustion_actor.py/wall_actor.py.
DEPTH_INDICATOR_THROTTLE_S: float = 0.5
DEFAULT_L2_UPDATE_MS: int = 500
_VALID_L2_UPDATE_MS: frozenset[int] = frozenset({100, 200, 300, 400, 500})
_L2_UPDATE_MS_ATTR: str = "_rtb_layering_l2_update_ms"


def configure_layering_update_ms(registry: Any, l2_update_ms: int | None) -> None:
    """Configure the per-run Layering throttle on the shared registry.

    Called from unhashed strategy code so Replay and live read the same
    strategy-owned value without touching hashed actor-builder files.
    """
    value = DEFAULT_L2_UPDATE_MS if l2_update_ms is None else l2_update_ms
    if type(value) is not int or value not in _VALID_L2_UPDATE_MS:
        raise ValueError(
            f"l2_update_ms={value!r} inválido; esperado uno de "
            f"{sorted(_VALID_L2_UPDATE_MS)}"
        )
    setattr(registry, _L2_UPDATE_MS_ATTR, value)

# Verbatim legacy constants (backend/indicators/depth/layering.py) — kept
# unchanged by design (D1: the full per-price book keeps these thresholds
# exact, no bucket-size re-tuning needed). `PRICE_LEVEL_TOLERANCE` from the
# legacy module is dropped here — it was declared but never referenced
# anywhere in `layering.py`, dead code in the original too.
LAYERING_MIN_LEVELS: int = 3
LAYERING_QTY_MULTIPLIER: float = 2.0
DYNAMIC_WINDOW: float = 120.0  # 2 minutos, sim-time seconds
DYNAMIC_MIN_MOVES: int = 3
QTY_TOLERANCE: float = 0.30  # ±30% de qty
_PRICE_MOVE_THRESHOLD: float = 50.0  # >$50 diferente (legacy magic number, layering.py:108)

# Legacy `deque(maxlen=200)` count cap (NOT time-evicted) —
# `_detect_dynamic_layering` re-filters `_block_history` by `DYNAMIC_WINDOW`
# on every call instead; the maxlen only bounds memory growth. Ported
# verbatim (not switched to StackingActor's time-eviction idiom) — this is a
# straight port of the legacy windowing semantics, not a redesign.
_BLOCK_HISTORY_MAXLEN: int = 200


@dataclass(frozen=True)
class LayeringBlock:
    """Bloque de layering detectado — `timestamp` en sim-time SECONDS
    (`data.ts_event / 1e9`), nunca wall-clock."""

    side: str
    levels: list[float]
    qty: float
    timestamp: float

    @property
    def center_price(self) -> float:
        return sum(self.levels) / len(self.levels) if self.levels else 0.0


def _build_book(prices: list[float], qtys: list[float]) -> dict[float, float]:
    """Reconstruye dict price->qty desde los arrays paralelos del
    `RawL2Snapshot`, saltando padding price<=0/qty<=0 (mismo criterio que
    `exhaustion_actor._build_levels`). Suma qtys si el mismo precio aparece
    más de una vez (defensivo — no debería pasar en un book real)."""
    # Real books are plain lists of unique positive finite floats with both
    # arrays the same length.  Validate that exact shape with C-level passes
    # and build the dict in one shot; any duplicate, invalid entry, non-float
    # type or mismatched length falls back to the exact scalar loop below.
    try:
        if (
            type(prices) is list
            and type(qtys) is list
            and len(prices) == len(qtys)
        ):
            n = len(prices)
            if n == 0:
                return {}
            if (
                set(map(type, prices)) == {float}
                and set(map(type, qtys)) == {float}
                and min(prices) > 0.0
                and min(qtys) > 0.0
                and math.isfinite(sum(prices))
                and math.isfinite(sum(qtys))
            ):
                book = dict(zip(prices, qtys))
                if len(book) == n:
                    return book
    except (TypeError, ValueError, OverflowError):
        pass

    book: dict[float, float] = {}
    get = book.get
    for price, qty in zip(prices, qtys):
        if price is None or qty is None:
            continue
        if price <= 0 or qty <= 0:
            continue
        book[price] = get(price, 0.0) + qty
    return book


# Relative decision band for the fast mean estimate.  `math.fsum` followed by
# `/ n` and `* 2.0` differs from the correctly rounded exact rational mean
# (`statistics.mean`) by at most a few ulps (~1e-15 relative when all operands
# and the estimate are normal); 1e-12 is a conservative bound well above that.
# Any level within this band falls back to the exact `statistics.mean`.
_FAST_MEAN_RELATIVE_ERROR_BOUND: float = 1e-12


def _detect_static_layering(book: dict[float, float], side: str) -> tuple[bool, list[float], float]:
    """Puerto verbatim de `LayeringDetector._detect_static_layering` (legacy).

    Detecta layering estático: >=3 niveles CONSECUTIVOS (en el orden
    ordenado del book) con qty >= avg_qty*2, donde avg_qty es el promedio de
    TODAS las cantidades del book (design D1 — por eso el book debe venir
    completo, no bucketizado ni top-N truncado)."""
    if len(book) < LAYERING_MIN_LEVELS:
        return False, [], 0.0

    # `avg_qty` is only used to decide the `>= threshold` comparisons; it is
    # never published or stored (published `total_qty` sums the selected
    # book values in run order, unchanged).  Estimate it first; if every level
    # is provably clear of the threshold by more than the error band, the
    # decisions are identical.  Otherwise fall back to exact statistics.mean.
    sorted_prices: list[float] | None = None
    try:
        total = math.fsum(book.values())
    except (TypeError, ValueError, OverflowError):
        total = None
    if total is not None and math.isfinite(total):
        avg_est = total / len(book)
        threshold_est = avg_est * LAYERING_QTY_MULTIPLIER
        if (
            math.isfinite(threshold_est)
            and abs(threshold_est) >= sys.float_info.min
        ):
            margin = abs(threshold_est) * _FAST_MEAN_RELATIVE_ERROR_BOUND
            sorted_prices = sorted(book.keys(), reverse=(side == "bid"))
            best_run: list[float] = []
            current_run: list[float] = []
            undecided = False
            for price in sorted_prices:
                qty = book[price]
                # Non-float values (ints, subclasses, ...) can round
                # differently in `statistics._sum`; use the exact path.
                if type(qty) is not float:
                    undecided = True
                    break
                if abs(qty - threshold_est) <= margin:
                    undecided = True
                    break
                if qty >= threshold_est:
                    current_run.append(price)
                    if len(current_run) > len(best_run):
                        best_run = list(current_run)
                else:
                    current_run = []
            if not undecided:
                if len(best_run) >= LAYERING_MIN_LEVELS:
                    total_qty = sum(book.get(p, 0.0) for p in best_run)
                    return True, best_run, total_qty
                return False, [], 0.0

    qtys = list(book.values())
    avg_qty = statistics.mean(qtys) if qtys else 0.0
    threshold = avg_qty * LAYERING_QTY_MULTIPLIER
    if sorted_prices is None:
        sorted_prices = sorted(book.keys(), reverse=(side == "bid"))

    best_run = []
    current_run = []
    for price in sorted_prices:
        if book[price] >= threshold:
            current_run.append(price)
            if len(current_run) > len(best_run):
                best_run = list(current_run)
        else:
            current_run = []

    if len(best_run) >= LAYERING_MIN_LEVELS:
        total_qty = sum(book.get(p, 0.0) for p in best_run)
        return True, best_run, total_qty
    return False, [], 0.0


def _count_block_moves(blocks: list[LayeringBlock]) -> int:
    """Puerto verbatim de `LayeringDetector._count_block_moves` (legacy)."""
    if not blocks:
        return 0
    moves = 0
    prev = blocks[0]
    for curr in blocks[1:]:
        price_moved = abs(curr.center_price - prev.center_price) > _PRICE_MOVE_THRESHOLD
        qty_similar = abs(curr.qty - prev.qty) / max(prev.qty, 0.001) <= QTY_TOLERANCE
        if price_moved and qty_similar:
            moves += 1
        prev = curr
    return moves


def _detect_dynamic_layering(
    now_s: float, block_history: "deque[LayeringBlock]"
) -> tuple[bool, str, str, int]:
    """Puerto verbatim de `LayeringDetector._detect_dynamic_layering`
    (legacy) — `now` reemplazado por `now_s` (sim-time seconds,
    `data.ts_event / 1e9`), nunca wall-clock."""
    cutoff = now_s - DYNAMIC_WINDOW
    recent_blocks = [b for b in block_history if b.timestamp >= cutoff]

    if len(recent_blocks) < DYNAMIC_MIN_MOVES:
        return False, "NONE", "NONE", 0

    for side in ("bid", "ask"):
        side_blocks = [b for b in recent_blocks if b.side == side]
        if len(side_blocks) < DYNAMIC_MIN_MOVES:
            continue
        moves = _count_block_moves(side_blocks)
        if moves >= DYNAMIC_MIN_MOVES:
            prices = [b.center_price for b in side_blocks]
            direction = "DRIVING_UP" if prices[-1] > prices[0] else "DRIVING_DOWN"
            return True, side, direction, moves

    return False, "NONE", "NONE", 0


class LayeringActor(Actor):
    """Actor single-stream: consume `RawL2Snapshot`, publica layering
    estático/dinámico (11 keys, mismo contrato que `layering.py`).

    Extiende `Actor` directamente (mismo patrón que `StackingActor`/
    `ExhaustionActor`). Throttle de publicación por sim-time
    (`data.ts_event`), nunca wall-clock. STATEFUL: mantiene
    `_block_history` (bloques estáticos detectados) para la detección
    dinámica de 2 minutos — mismo patrón stateful que `StackingActor`, a
    diferencia del stateless `ExhaustionActor`.
    """

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId | None = None) -> None:
        super().__init__()
        self._registry = registry
        self._instrument_id = instrument_id
        self._last_publish_s: float = float("-inf")
        self._last_publish_ms: int | None = None
        self._block_history: deque[LayeringBlock] = deque(maxlen=_BLOCK_HISTORY_MAXLEN)

    def _l2_update_ms(self) -> int:
        configured = getattr(self._registry, _L2_UPDATE_MS_ATTR, None)
        if type(configured) is int and configured in _VALID_L2_UPDATE_MS:
            return configured
        return DEFAULT_L2_UPDATE_MS

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        # `instrument_id` MUST be passed through (see depth_actor.py's
        # on_start docstring for the full explanation — same fix, same root
        # cause, PR1).
        self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)

    # ------------------------------------------------------------------
    # Data handler
    # ------------------------------------------------------------------

    def on_data(self, data: Any) -> None:
        if not isinstance(data, RawL2Snapshot):
            return

        # Una frontera nunca se oculta por el throttle ni conserva bloques viejos.
        now_s = data.ts_event / 1e9
        if data.reseed is not False:
            self._block_history.clear()
            self._last_publish_s = float('-inf')
            self._last_publish_ms = None
            self._calculate_and_publish(now_s, {}, {})
            return

        # Sim-time throttle — nunca wall-clock (fidelity CORE, CLAUDE.md).
        throttle_ms = self._l2_update_ms()
        if throttle_ms == DEFAULT_L2_UPDATE_MS:
            # Default path: keep the historical float-seconds comparison so
            # results remain byte-identical.
            if now_s - self._last_publish_s < DEPTH_INDICATOR_THROTTLE_S:
                return
            self._last_publish_s = now_s
            self._last_publish_ms = int(data.ts_event // 1_000_000)
        else:
            now_ms = int(data.ts_event // 1_000_000)
            last_ms = self._last_publish_ms
            # Exchange 100 ms sample timestamps jitter by ~1 ms per sample
            # (99/100/101 ms); allow that accumulated rounding so a configured
            # cadence does not silently skip every other real sample.
            jitter_ms = throttle_ms // 100
            if last_ms is not None and now_ms - last_ms < throttle_ms - jitter_ms:
                return
            self._last_publish_s = now_s
            self._last_publish_ms = now_ms

        # Degrade contract (design D1/spec) — nunca computar static layering
        # sobre un book sospechoso (gap=True) o sin semilla (no_data=True):
        # se alimenta un book VACÍO a `_detect_static_layering`, que
        # estructuralmente retorna False/[]/0.0 para cualquier book bajo
        # LAYERING_MIN_LEVELS. La detección dinámica sigue evaluando contra
        # el historial YA confiable (no se agrega ningún bloque nuevo cuando
        # la detección estática se saltea), así la ventana de 120s decae
        # naturalmente en vez de resetearse en silencio.
        flagged = bool(data.gap or data.no_data)
        if flagged:
            bids: dict[float, float] = {}
            asks: dict[float, float] = {}
        else:
            bids = _build_book(data.bid_prices, data.bid_qtys)
            asks = _build_book(data.ask_prices, data.ask_qtys)

        self._calculate_and_publish(now_s, bids, asks)
        if not flagged:
            record_depth_publication(self._registry, "LayeringActor")

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _calculate_and_publish(
        self, now_s: float, bids: dict[float, float], asks: dict[float, float]
    ) -> None:
        static_bid, bid_levels, bid_qty = _detect_static_layering(bids, "bid")
        static_ask, ask_levels, ask_qty = _detect_static_layering(asks, "ask")

        if static_bid and bid_levels:
            self._block_history.append(LayeringBlock("bid", bid_levels, bid_qty, now_s))
        if static_ask and ask_levels:
            self._block_history.append(LayeringBlock("ask", ask_levels, ask_qty, now_s))

        dyn_active, dyn_side, dyn_direction, dyn_moves = _detect_dynamic_layering(
            now_s, self._block_history
        )

        if dyn_active:
            if dyn_direction == "DRIVING_UP":
                signal = "BULLISH"
            elif dyn_direction == "DRIVING_DOWN":
                signal = "BEARISH"
            else:
                signal = "NONE"
        elif static_bid and not static_ask:
            signal = "BULLISH"
        elif static_ask and not static_bid:
            signal = "BEARISH"
        else:
            # Both-True and both-False both fold to NONE (verbatim legacy
            # `_calculate_indicators` — layering.py:142-145).
            signal = "NONE"

        self._publish(
            static_bid, static_ask, bid_levels, ask_levels, bid_qty, ask_qty,
            dyn_active, dyn_side, dyn_direction, dyn_moves, signal,
        )

    def _publish(
        self,
        static_bid: bool,
        static_ask: bool,
        bid_levels: list[float],
        ask_levels: list[float],
        bid_qty: float,
        ask_qty: float,
        dyn_active: bool,
        dyn_side: str,
        dyn_direction: str,
        dyn_moves: int,
        signal: str,
    ) -> None:
        aggregate: dict[str, Any] = {
            "layering_static_bid": static_bid,
            "layering_static_ask": static_ask,
            "layering_static_bid_levels": bid_levels,
            "layering_static_ask_levels": ask_levels,
            "layering_static_bid_qty": bid_qty,
            "layering_static_ask_qty": ask_qty,
            "layering_dynamic_active": dyn_active,
            "layering_dynamic_side": dyn_side,
            "layering_dynamic_direction": dyn_direction,
            "layering_dynamic_moves": dyn_moves,
            "layering_signal": signal,
        }
        for key, value in aggregate.items():
            self._registry.set(key, value)
