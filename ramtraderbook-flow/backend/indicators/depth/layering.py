"""LayeringDetector — detecta layering estático y dinámico en el orderbook."""
from __future__ import annotations
import time
import statistics
from collections import deque
from typing import Optional

from backend.indicators.depth.book_tracker import BookChange

LAYERING_MIN_LEVELS = 3
LAYERING_QTY_MULTIPLIER = 2.0
DYNAMIC_WINDOW = 120.0   # 2 minutos
DYNAMIC_MIN_MOVES = 3
PRICE_LEVEL_TOLERANCE = 1  # ±1 nivel de precio
QTY_TOLERANCE = 0.30       # ±30% de qty


class LayeringBlock:
    """Representa un bloque de layering detectado."""

    def __init__(self, side: str, levels: list[float], qty: float, timestamp: float):
        self.side = side
        self.levels = levels
        self.qty = qty
        self.timestamp = timestamp
        self.center_price = sum(levels) / len(levels) if levels else 0.0


class LayeringDetector:
    """Detecta layering estático (bloque fijo) y dinámico (bloque que sigue al precio)."""

    def __init__(self) -> None:
        self._block_history: deque[LayeringBlock] = deque(maxlen=200)
        self._current_bids: dict[float, float] = {}
        self._current_asks: dict[float, float] = {}
        self._indicators: dict = {}

    def on_book_changes(self, changes: list[BookChange], bids: dict, asks: dict) -> None:
        self._current_bids = bids
        self._current_asks = asks
        now = time.time()
        self._calculate_indicators(now)

    def _detect_static_layering(self, book: dict, side: str) -> tuple[bool, list[float], float]:
        """Detecta layering estático: ≥3 niveles consecutivos con qty > avg*2."""
        if len(book) < LAYERING_MIN_LEVELS:
            return False, [], 0.0

        qtys = list(book.values())
        avg_qty = statistics.mean(qtys) if qtys else 0.0
        threshold = avg_qty * LAYERING_QTY_MULTIPLIER

        sorted_prices = sorted(book.keys(), reverse=(side == "bid"))

        # Find consecutive levels above threshold
        best_run: list[float] = []
        current_run: list[float] = []

        for price in sorted_prices:
            if book[price] >= threshold:
                current_run.append(price)
                if len(current_run) > len(best_run):
                    best_run = list(current_run)
            else:
                current_run = []

        if len(best_run) >= LAYERING_MIN_LEVELS:
            total_qty = sum(book.get(p, 0) for p in best_run)
            return True, best_run, total_qty

        return False, [], 0.0

    def _detect_dynamic_layering(self, now: float) -> tuple[bool, str, str, int]:
        """Detecta si un bloque se mueve siguiendo al precio."""
        cutoff = now - DYNAMIC_WINDOW
        recent_blocks = [b for b in self._block_history if b.timestamp >= cutoff]

        if len(recent_blocks) < DYNAMIC_MIN_MOVES:
            return False, "NONE", "NONE", 0

        # Agrupar por lado
        for side in ("bid", "ask"):
            side_blocks = [b for b in recent_blocks if b.side == side]
            if len(side_blocks) < DYNAMIC_MIN_MOVES:
                continue

            # Verificar si el mismo bloque (qty ±30%) se desplazó ≥3 veces
            moves = self._count_block_moves(side_blocks)
            if moves >= DYNAMIC_MIN_MOVES:
                # Determinar dirección
                prices = [b.center_price for b in side_blocks]
                if prices[-1] > prices[0]:
                    direction = "DRIVING_UP"
                else:
                    direction = "DRIVING_DOWN"
                return True, side, direction, moves

        return False, "NONE", "NONE", 0

    def _count_block_moves(self, blocks: list[LayeringBlock]) -> int:
        """Cuenta cuántas veces se desplazó el mismo bloque."""
        if not blocks:
            return 0

        moves = 0
        prev = blocks[0]
        for curr in blocks[1:]:
            price_moved = abs(curr.center_price - prev.center_price) > 50  # >$50 diferente
            qty_similar = abs(curr.qty - prev.qty) / max(prev.qty, 0.001) <= QTY_TOLERANCE
            if price_moved and qty_similar:
                moves += 1
            prev = curr

        return moves

    def _calculate_indicators(self, now: float) -> None:
        # Static layering
        static_bid, bid_levels, bid_qty = self._detect_static_layering(self._current_bids, "bid")
        static_ask, ask_levels, ask_qty = self._detect_static_layering(self._current_asks, "ask")

        # Record blocks for dynamic detection
        if static_bid and bid_levels:
            self._block_history.append(LayeringBlock("bid", bid_levels, bid_qty, now))
        if static_ask and ask_levels:
            self._block_history.append(LayeringBlock("ask", ask_levels, ask_qty, now))

        # Dynamic layering
        dyn_active, dyn_side, dyn_direction, dyn_moves = self._detect_dynamic_layering(now)

        # Signal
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
        elif static_bid and static_ask:
            signal = "NONE"
        else:
            signal = "NONE"

        self._indicators = {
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

    def get_indicators(self) -> dict:
        return dict(self._indicators)
