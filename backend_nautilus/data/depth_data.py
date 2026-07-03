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
