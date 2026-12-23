"""Custom Nautilus data type for bucketed DOM depth snapshots (Modulo 3.2 port, slice 1).

`depth_snapshots` parquet NO es L2 crudo — es DOM agregado bucketed en $100
(GROUP_SIZE=100, `backend/indicators/depth/dom.py`), grabado por
`backend/recorder/depth_hf_recorder.py` desde `DOMProcessor`. Cada "nivel" es
un bucket de $100, no un rung crudo del order book (finding Engram #2300).

Por eso este tipo NO usa `OrderBookDepth10` de Nautilus (que exige <=10
niveles/lado y asume rungs crudos con spread real entre top-of-book) — usa un
`@customdataclass` propio que carga los buckets tal cual, sin truncar
(hasta 20/lado, per spec "Bucketed Depth Data Type and Conversion").

IMPORTANTE (PR1, fix real del feed de depth): la clase DEBE heredar de
`nautilus_trader.core.data.Data` explícitamente. `@customdataclass` (ver
`nautilus_trader/model/custom.py`) NO agrega `Data` como base — solo agrega
helpers de serialización/repr encima de la clase que decora. Sin la herencia
explícita, `BacktestEngine.add_data()` rechaza cada instancia con
`TypeError: 'data' collection contained an element with type other than
<class 'nautilus_trader.core.data.Data'>` (confirmado empíricamente: hasta
este fix, NINGÚN test había alimentado `BucketedDepthSnapshot` a un
`BacktestEngine` real — todos usaban un `engine` mockeado). Los ejemplos de
Nautilus (`GreeksData`, `PortfolioGreeks`, `BetfairSequenceCompleted`)
siguen el mismo patrón: `@customdataclass` + `class X(Data):`.
"""

from __future__ import annotations

import weakref

import pyarrow as pa

from nautilus_trader.core.data import Data
from nautilus_trader.model.custom import customdataclass
from nautilus_trader.model.identifiers import InstrumentId


@customdataclass
class BucketedDepthSnapshot(Data):
    """Snapshot de DOM bucketed ($100) — un bucket de $100 por índice, no un rung crudo.

    Campos:
        instrument_id: instrumento del snapshot.
        bid_prices/bid_qtys: precios/cantidades de buckets del lado bid, en el
            orden grabado por el recorder (mas cercano al mid primero).
        ask_prices/ask_qtys: idem para el lado ask.
        mark_price: mark price del exchange al momento del snapshot.

    `ts_event`/`ts_init` los provee el decorador `@customdataclass` — no se
    redeclaran acá.

    `_schema` se predefine manualmente (en vez de dejar que
    `@customdataclass` lo derive de las anotaciones) porque el derivador
    automático de Nautilus NO soporta anotaciones `list[float]` (solo
    InstrumentId/str/bool/float/int/bytes/ndarray/dict) — ver
    `nautilus_trader/model/custom.py::_arrow_schema_for_class`.
    """

    instrument_id: InstrumentId
    bid_prices: list[float]
    bid_qtys: list[float]
    ask_prices: list[float]
    ask_qtys: list[float]
    mark_price: float

    _schema = pa.schema(
        {
            "instrument_id": pa.string(),
            "bid_prices": pa.list_(pa.float64()),
            "bid_qtys": pa.list_(pa.float64()),
            "ask_prices": pa.list_(pa.float64()),
            "ask_qtys": pa.list_(pa.float64()),
            "mark_price": pa.float64(),
            "type": pa.string(),
            "ts_event": pa.int64(),
            "ts_init": pa.int64(),
        },
    )


@customdataclass
class RawL2Snapshot(Data):
    """Snapshot L2 crudo (full per-price book) — raw-L2 feed pilot (Paso 1).

    A diferencia de `BucketedDepthSnapshot` (buckets $100), este tipo carga
    el book COMPLETO por precio (todos los rungs reales, sin agrupar ni
    truncar). `layering._detect_static_layering` computa `avg_qty` sobre
    TODAS las cantidades del book para derivar su threshold — un cap top-N
    o un bucketing cambiaría ese promedio y corrompería la detección, no
    solo perdería profundidad (design D1). El full-depth también es lo que
    hace exacto el translation gate contra
    `DepthL2Reconstructor.reconstruct_book_at(T)` (un bucketing introduce
    error de redondeo de punto flotante en el floor-a-bucket).

    Campos:
        instrument_id: instrumento del snapshot.
        bid_prices/bid_qtys: precios/cantidades bid, orden descendente
            (mismo orden que devuelve `reconstruct_book_at`).
        ask_prices/ask_qtys: precios/cantidades ask, orden ascendente.
        gap: True si el book es reconstruido-pero-sospechoso — el
            reconstructor detectó un quiebre de secuencia (`pu != prev.u`)
            entre el checkpoint semilla y `ts_event`.
        no_data: True si no hubo checkpoint semilla disponible (nunca se
            fabrica un book vacío silencioso como si fuera "book real
            vacío"). DISTINTO de `gap` — spec "no seed checkpoint is
            distinguishable from a mid-stream gap".
        reseed: True si cambió la referencia del libro. Invalida comparaciones
            temporales aunque los IDs del stream sigan continuos. Default False
            para productores/diccionarios anteriores; no altera el parquet raw.

    `ts_event`/`ts_init` los provee el decorador `@customdataclass` — no se
    redeclaran acá (mismo patrón que `BucketedDepthSnapshot`).

    `_schema` se predefine manualmente por el mismo motivo que
    `BucketedDepthSnapshot`: el derivador automático de
    `@customdataclass` no soporta anotaciones `list[float]`.
    """

    instrument_id: InstrumentId
    bid_prices: list[float]
    bid_qtys: list[float]
    ask_prices: list[float]
    ask_qtys: list[float]
    gap: bool
    no_data: bool
    # Frontera de referencia, no una retirada de liquidez ni un gap de IDs.
    reseed: bool = False

    _schema = pa.schema(
        {
            "instrument_id": pa.string(),
            "bid_prices": pa.list_(pa.float64()),
            "bid_qtys": pa.list_(pa.float64()),
            "ask_prices": pa.list_(pa.float64()),
            "ask_qtys": pa.list_(pa.float64()),
            "gap": pa.bool_(),
            "no_data": pa.bool_(),
            "reseed": pa.bool_(),
            "type": pa.string(),
            "ts_event": pa.int64(),
            "ts_init": pa.int64(),
        },
    )


# ── Valid-book publication provenance (S21 extended) ────────────────────────
#
# Depth actors publish into a RegistryAdapter; the strategy needs to know when
# the specific actors feeding held keys have actually published from a valid
# (non-flagged) book, because throttled actors may skip the first valid snapshot
# after a gap and leave the cleared registry value in place. This is a
# read-only side channel keyed by the registry instance; it never adds registry
# keys and is deterministic (monotonic integer sequence, no wall clock).

_DEPTH_PUBLICATION_STATE: "weakref.WeakKeyDictionary[object, dict]" = weakref.WeakKeyDictionary()


def _depth_publication_state(registry) -> dict:
    state = _DEPTH_PUBLICATION_STATE.get(registry)
    if state is None:
        state = {"seq": 0, "last": {}}
        _DEPTH_PUBLICATION_STATE[registry] = state
    return state


def record_depth_publication(registry, actor_name: str) -> None:
    """Record that `actor_name` published from a valid (non-flagged) book."""
    state = _depth_publication_state(registry)
    state["seq"] += 1
    state["last"][actor_name] = state["seq"]


def depth_publication_checkpoint(registry) -> int:
    """Return the current publication sequence for `registry`."""
    state = _DEPTH_PUBLICATION_STATE.get(registry)
    return int(state["seq"]) if state is not None else 0


def depth_actor_publication_sequences(registry) -> dict[str, int]:
    """Return the latest valid-publication sequence per actor name."""
    state = _DEPTH_PUBLICATION_STATE.get(registry)
    if state is None:
        return {}
    return dict(state["last"])
