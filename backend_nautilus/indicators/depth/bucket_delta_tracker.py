"""BucketDeltaTracker — componente standalone de deltas de qty por bucket.

Versión reducida de `BookTracker` (legacy `backend/indicators/depth/
book_tracker.py`): solo mantiene los diccionarios prev/curr de qty por
bucket_price y lado, emitiendo `qty_delta > 0` en orden de precio ascendente.

NO trae buffer de trades, NO produce `BookChange`, NO clasifica
EXECUTION/PULLING/STACKING — esas responsabilidades quedan fuera de alcance
(design ADR-2), reservadas a las 3 keys `refreshing_*` que StackingActor
publica como `None` (no hay `TradeTick` para correlacionar).

Determinístico porque `update()` es función pura de
`(estado_previo, snapshot_actual)`: el tracker NO guarda timestamps propios
— el caller (StackingActor) es quien estampa `ts_event` sim-time sobre cada
delta emitido.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BucketDelta:
    """Delta positivo de qty en un bucket_price/side entre dos snapshots."""

    bucket_price: float
    side: str
    qty_delta: float
    curr_qty: float


class BucketDeltaTracker:
    """Emite deltas positivos de qty por bucket entre snapshots consecutivos.

    Primer `update()` solo siembra el baseline (`_initialized = False -> True`)
    y devuelve `[]` — mirror del idiom `BookTracker._initialized` legacy.
    """

    def __init__(self) -> None:
        self._prev_bid: dict[float, float] = {}
        self._prev_ask: dict[float, float] = {}
        self._initialized: bool = False

    def update(
        self, bid: dict[float, float], ask: dict[float, float]
    ) -> list[BucketDelta]:
        if not self._initialized:
            self._prev_bid = dict(bid)
            self._prev_ask = dict(ask)
            self._initialized = True
            return []

        deltas: list[BucketDelta] = []
        deltas.extend(self._diff_side(self._prev_bid, bid, "bid"))
        deltas.extend(self._diff_side(self._prev_ask, ask, "ask"))

        self._prev_bid = dict(bid)
        self._prev_ask = dict(ask)

        return deltas

    @staticmethod
    def _diff_side(
        prev: dict[float, float], curr: dict[float, float], side: str
    ) -> list[BucketDelta]:
        out: list[BucketDelta] = []
        for price in sorted(curr.keys()):
            curr_qty = curr[price]
            prev_qty = prev.get(price, 0.0)
            qty_delta = curr_qty - prev_qty
            if qty_delta > 0:
                out.append(
                    BucketDelta(
                        bucket_price=price,
                        side=side,
                        qty_delta=qty_delta,
                        curr_qty=curr_qty,
                    )
                )
        return out
