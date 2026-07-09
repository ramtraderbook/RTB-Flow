"""Shared helpers for aggTrades parquet -> Nautilus TradeTick/Bar conversion.

Used by both run_backtest_nautilus.py (live pandas path) and
convert_aggTrades_to_catalog.py (catalog pre-build). Single source of truth
for conversion to prevent fidelity drift.
"""

from __future__ import annotations

import logging
import math
from decimal import Decimal

import pandas as pd

from nautilus_trader.model.data import Bar, BarSpecification, BarType, QuoteTick, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TradeId, Symbol, Venue
from nautilus_trader.model.instruments import CryptoPerpetual
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.model.currencies import BTC, USDT
from nautilus_trader.test_kit.providers import TestInstrumentProvider

from backend_nautilus.data.depth_data import BucketedDepthSnapshot

logger = logging.getLogger(__name__)


# Canonical instrument — must match engine_runner.py
def make_instrument(taker_fee: float | Decimal | None = None, maker_fee: float | Decimal | None = None):
    """Return BTCUSDT perpetual instrument, optionally overriding fee rates.

    Nautilus' TestInstrumentProvider uses Binance defaults maker=0.000200 and
    taker=0.000180. RTB CLI/backtests often use configurable fees (e.g. 0.00055),
    so native execution must be able to construct the same instrument with the
    configured fee rate for PnL parity.
    """
    if taker_fee is None and maker_fee is None:
        return TestInstrumentProvider.btcusdt_perp_binance()

    taker = Decimal(str(taker_fee if taker_fee is not None else "0.000180"))
    maker = Decimal(str(maker_fee if maker_fee is not None else "0.000200"))
    return CryptoPerpetual(
        instrument_id=InstrumentId(
            symbol=Symbol("BTCUSDT-PERP"),
            venue=Venue("BINANCE"),
        ),
        raw_symbol=Symbol("BTCUSDT"),
        base_currency=BTC,
        quote_currency=USDT,
        settlement_currency=USDT,
        is_inverse=False,
        price_precision=1,
        price_increment=Price.from_str("0.1"),
        size_precision=3,
        size_increment=Quantity.from_str("0.001"),
        max_quantity=Quantity.from_str("1000.000"),
        min_quantity=Quantity.from_str("0.001"),
        max_notional=None,
        # TODO(owner-confirm / JD-005): Binance USDT-M futures BTCUSDT enforces a
        # MIN_NOTIONAL filter that is widely reported as 100 USDT, but this could
        # NOT be verified from any repo artifact (no recorded exchangeInfo /
        # instrument-metadata cache exists; testnet/mainnet fetch the real value
        # live via BinanceInstrumentProviderConfig, and paper reuses THIS canonical
        # instrument). If the real value is 100, the backtest/compat guard still
        # books 10–100 USDT entries the venue would reject (backtest↔real
        # divergence in that band). Left at 10.0 pending owner confirmation rather
        # than guessed — do NOT bump without a verified source (hitting the network
        # to confirm is out of scope for the fidelity fix).
        min_notional=Money(10.00, USDT),
        max_price=Price.from_str("809484.0"),
        min_price=Price.from_str("261.1"),
        margin_init=Decimal("0.0500"),
        margin_maint=Decimal("0.0250"),
        maker_fee=maker,
        taker_fee=taker,
        ts_event=1646199312128000000,
        ts_init=1646199342953849862,
    )


INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def min_notional_usdt(instrument=None) -> float:
    """Return the instrument's min_notional in USDT as a float (fail-closed).

    B1 helper — both entry lanes (native ``_submit_native_entry`` and the compat
    ``TradeSimulator._open_position``) validate that an order's notional
    (qty * price) meets Binance's min_notional before submitting, so a
    sub-min-notional order that the SimulatedExchange/Sandbox would happily fill
    (but testnet/mainnet REJECTS) can never create a backtest/paper vs real
    divergence.

    When ``instrument`` is None (no live cache yet — unit tests / pre-start) the
    canonical instrument's value is used, so the guard is NEVER silently
    disabled. Returns 0.0 only if the instrument genuinely exposes no
    min_notional (in which case the caller's ``>= min_notional`` check is a
    no-op, matching an instrument that declares no minimum).
    """
    if instrument is None:
        instrument = make_instrument()
    mn = getattr(instrument, "min_notional", None)
    if mn is None:
        return 0.0
    try:
        return float(mn.as_double())
    except Exception:
        try:
            return float(str(mn).split()[0])
        except Exception:
            return 0.0

BAR_SPECS: dict[str, tuple[int, int, BarAggregation]] = {
    "5m":  (300_000, 5, BarAggregation.MINUTE),
    "15m": (900_000, 15, BarAggregation.MINUTE),
    "1h":  (3_600_000, 1, BarAggregation.HOUR),
    "4h":  (14_400_000, 4, BarAggregation.HOUR),
    "1D":  (86_400_000, 1, BarAggregation.DAY),
}


def trade_ticks_from_df(df, instrument) -> list[TradeTick]:
    ticks = []
    for i, row in enumerate(df.itertuples(index=False)):
        ts_ms = int(row.timestamp)
        ts_ns = ts_ms * 1_000_000
        aggressor = AggressorSide.SELLER if bool(row.is_buyer_maker) else AggressorSide.BUYER
        ticks.append(
            TradeTick(
                instrument_id=instrument.id,
                price=instrument.make_price(float(row.price)),
                size=instrument.make_qty(float(row.quantity)),
                aggressor_side=aggressor,
                trade_id=TradeId(f"T{ts_ms}-{i}"),
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
        )
    return ticks


def quotes_from_trade_ticks(ticks: list[TradeTick], instrument) -> list[QuoteTick]:
    """Build synthetic QuoteTicks (bid=ask=last trade price) from a trade stream.

    Option A (native bracket exits) needs these: the SimulatedExchange evaluates
    STOP trigger conditions against book/quote state, which trade-only aggTrade
    data never populates — so native SL stops never fire from TradeTicks alone.
    Feeding one QuoteTick per trade (bid=ask=trade price, sharing the trade's
    timestamp) lets native stops trigger intrabar in true tick order.

    Used ONLY when `native_bracket_exits` is enabled — never for compat or Cribado.
    The quote is degenerate (zero spread) on purpose: aggTrades carry no real
    bid/ask, and a zero-spread quote at the trade price is the faithful,
    assumption-free choice for trigger evaluation.
    """
    quotes: list[QuoteTick] = []
    # FIX A3: use each tick's own size so TP LIMIT fills are not size-limited
    # for positions > 1 BTC (previously hardcoded to 1.0 BTC).
    for tick in ticks:
        quotes.append(
            QuoteTick(
                instrument_id=instrument.id,
                bid_price=tick.price,
                ask_price=tick.price,
                bid_size=tick.size,
                ask_size=tick.size,
                ts_event=tick.ts_event,
                ts_init=tick.ts_init,
            )
        )
    return quotes


def bar_types_for(instrument) -> list[BarType]:
    """The exact set of BarTypes that ``bars_from_df`` produces for ``instrument``.

    Single source of truth for the 5 (5m/15m/1h/4h/1D) LAST-price bar types.
    Consumers that must enumerate the instrument's bar types WITHOUT a
    (possibly empty) bar list — e.g. catalog pruning on re-conversion of a
    day whose source yielded zero rows — use this so the scope never
    collapses to the empty set. Kept in lockstep with ``bars_from_df`` via
    the shared ``BAR_SPECS`` table.

    Note: if a timeframe is ever REMOVED from ``BAR_SPECS``, this scope shrinks
    with it, so previously-converted catalogs will retain orphaned files for
    the retired bar type — a one-time catalog migration/prune of that bar type
    is required alongside such a change.
    """
    return [
        BarType(instrument.id, BarSpecification(step, agg, PriceType.LAST))
        for (_dur_ms, step, agg) in BAR_SPECS.values()
    ]


def bars_from_df(df, instrument) -> list[Bar]:
    bars = []
    src = df[["timestamp", "price", "quantity"]].copy()
    for _, (dur_ms, step, agg) in BAR_SPECS.items():
        work = src.copy()
        work["period_start"] = (work["timestamp"] // dur_ms) * dur_ms
        grouped = work.groupby("period_start", sort=True).agg(
            open=("price", "first"),
            high=("price", "max"),
            low=("price", "min"),
            close=("price", "last"),
            volume=("quantity", "sum"),
        )
        bar_type = BarType(
            instrument.id,
            BarSpecification(step, agg, PriceType.LAST),
        )
        for row in grouped.itertuples():
            period_start = row.Index
            ts_ns = int(period_start + dur_ms) * 1_000_000
            bars.append(
                Bar(
                    bar_type=bar_type,
                    open=instrument.make_price(float(row.open)),
                    high=instrument.make_price(float(row.high)),
                    low=instrument.make_price(float(row.low)),
                    close=instrument.make_price(float(row.close)),
                    volume=instrument.make_qty(float(row.volume)),
                    ts_event=ts_ns,
                    ts_init=ts_ns,
                )
            )
    return bars


# ---------------------------------------------------------------------------
# Depth (Modulo 3.2 port, slice 1) — depth_snapshots parquet -> BucketedDepthSnapshot
# ---------------------------------------------------------------------------
#
# El DepthRecorder graba hasta 20 buckets/lado (bid_price_0..19, bid_qty_0..19,
# ask_price_0..19, ask_qty_0..19) por snapshot. Esta data NO es L2 crudo: es
# DOM agregado bucketed en $100 (GROUP_SIZE=100, backend/indicators/depth/dom.py)
# — cada "nivel" grabado es un bucket de $100, no un rung crudo del order book
# (verificado empiricamente contra el parquet real: precios exactos multiplos
# de $100 con gaps; finding Engram #2300). Por eso la conversion NO usa
# el tipo nativo de Nautilus para 10 niveles crudos de order book (que asume
# rungs crudos con spread real de top-of-book) — usa `BucketedDepthSnapshot`,
# que carga los buckets tal cual, sin truncar (design D1).
#
# Buckets vacios/padding: el recorder rellena con price=0.0/qty=0.0 los
# indices que no tienen bucket real (menos de 20/lado esa fila). Esta
# conversion descarta esos buckets-padding en vez de propagarlos como
# niveles fantasma (spec "no dropping, no phantom padding").


def _valid_buckets(row, side: str) -> tuple[list[float], list[float]]:
    """Lee hasta 20 buckets/lado de una fila y descarta el padding price<=0/qty<=0.

    `side` es "bid" o "ask". No trunca ni reordena buckets reales — solo
    filtra el relleno que el recorder usa cuando una fila tiene menos de
    20 buckets reales de ese lado.
    """
    prices: list[float] = []
    qtys: list[float] = []
    for i in range(20):
        price = getattr(row, f"{side}_price_{i}")
        qty = getattr(row, f"{side}_qty_{i}")
        if price is None or qty is None or pd.isna(price) or pd.isna(qty):
            continue
        price_f = float(price)
        qty_f = float(qty)
        if price_f <= 0 or qty_f <= 0:
            continue
        prices.append(price_f)
        qtys.append(qty_f)
    return prices, qtys


# G8 (JD Round 3): cap de líneas de WARNING individuales por fila corrupta en
# UNA sola llamada a bucketed_depth_from_df() -- evita saturar el log si un
# día entero de depth_snapshots viene corrupto. El resumen agregado
# (cuántas se omitieron sobre el total) siempre se loguea, tenga o no cap.
_CORRUPT_ROW_LOG_CAP = 5


def _bucketed_depth_from_row(row, instrument) -> BucketedDepthSnapshot:
    bid_prices, bid_qtys = _valid_buckets(row, "bid")
    ask_prices, ask_qtys = _valid_buckets(row, "ask")

    ts_ms = int(row.timestamp)
    ts_ns = ts_ms * 1_000_000

    mark_price = float(row.mark_price)
    if not math.isfinite(mark_price):
        # G8: NaN/inf no lanzaba antes (float(nan) no raisea) -- se colaba
        # como snapshot "válido" con mark_price basura. Se trata como
        # corrupto explícitamente para que el caller (bucketed_depth_from_df)
        # lo pueda omitir de forma uniforme junto con los demás errores de
        # parseo (TypeError/ValueError de float()/int()).
        raise ValueError(f"mark_price no finito ({mark_price!r}) en timestamp={ts_ms}")

    return BucketedDepthSnapshot(
        instrument_id=instrument.id,
        bid_prices=bid_prices,
        bid_qtys=bid_qtys,
        ask_prices=ask_prices,
        ask_qtys=ask_qtys,
        mark_price=mark_price,
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def bucketed_depth_from_df(row_or_df, instrument=None):
    """Convierte fila(s) de depth_snapshots ($100-bucketed DOM) a BucketedDepthSnapshot.

    Acepta una fila (namedtuple de `df.itertuples()`) -> retorna un solo
    `BucketedDepthSnapshot` (o lanza si esa fila es corrupta -- sin fallback,
    el caller decide), o un DataFrame completo -> retorna
    `list[BucketedDepthSnapshot]` (orden preservado).

    Cada bucket real presente en la fila (hasta 20/lado) se lleva verbatim —
    sin truncar y sin propagar el relleno price=0.0/qty=0.0 del recorder como
    niveles fantasma (design D1).

    G8 fix: en el path DataFrame (un día completo), una fila individual
    corrupta o no-finita (mark_price ilegible, NaN/inf, timestamp inválido)
    ya NO aborta el día entero -- se omite con un WARNING (rate-limited) y
    se cuenta; el resto de las filas del día se cargan igual. El path de
    fila única (usado por consumidores live/tick, ver test_dom_parity.py)
    NO cambia: sigue lanzando de inmediato, sin fallback silencioso —
    el skip-with-warning es una política del batch (día completo), no de
    un evento individual en vivo. El skip es puramente determinístico sobre
    los mismos datos (misma fila, mismo motivo, siempre se omite) -- no
    depende de wall-clock ni de orden de ejecución.
    """
    if instrument is None:
        instrument = make_instrument()

    if isinstance(row_or_df, pd.DataFrame):
        snapshots: list[BucketedDepthSnapshot] = []
        skipped = 0
        total = len(row_or_df)
        for row in row_or_df.itertuples(index=False):
            try:
                snapshots.append(_bucketed_depth_from_row(row, instrument))
            # G8 fix (JD Round 3): AttributeError sacado del catch a propósito.
            # `_valid_buckets()` usa `getattr(row, f"{side}_price_{i}")` sin
            # default -- un df que directamente NO TIENE las columnas
            # esperadas (schema drift, tabla equivocada, typo de columna)
            # lanza AttributeError para TODAS las filas, no para una fila
            # puntual con datos basura. Eso es un bug ESTRUCTURAL, no un dato
            # corrupto genuino, y antes se tragaba silenciosamente como "0
            # snapshots este día" (skip-per-fila + retorno de `[]` sin
            # excepción) en un path fidelity-critical de carga de datos de
            # backtest. TypeError/ValueError (float()/int() sobre basura
            # real, mark_price no finito) SIGUEN cubiertos acá -- esos son
            # datos genuinamente corruptos por fila, comportamiento sin
            # cambios.
            except (TypeError, ValueError) as exc:
                skipped += 1
                if skipped <= _CORRUPT_ROW_LOG_CAP:
                    logger.warning(
                        "bucketed_depth_from_df: fila corrupta/no-finita omitida "
                        "(timestamp=%r): %s",
                        getattr(row, "timestamp", "?"), exc,
                    )
                continue
        if skipped:
            logger.warning(
                "bucketed_depth_from_df: %d/%d fila(s) omitida(s) por datos "
                "corruptos/no-finitos -- el resto del día se cargó normalmente",
                skipped, total,
            )
            # R4-3: un archivo PRESENTE (total > 0) donde TODAS las filas son
            # corruptas es una señal más fuerte que un día legítimamente
            # vacío/ausente -- probablemente indica corrupción sistemática
            # del archivo (no ruido puntual por fila), y merece ERROR para
            # que no se confunda con el caso benigno "no hubo snapshots".
            # El schema drift estructural (AttributeError) sigue propagando
            # sin cambios -- esto NO lo toca.
            if skipped == total:
                logger.error(
                    "bucketed_depth_from_df: TODAS las filas (%d/%d) del archivo "
                    "resultaron corruptas/no-finitas -- posible corrupción "
                    "sistemática del archivo, no ruido puntual por fila",
                    skipped, total,
                )
        return snapshots

    return _bucketed_depth_from_row(row_or_df, instrument)
