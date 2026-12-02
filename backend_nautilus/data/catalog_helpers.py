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

    WARNING (fee mismatch): when called with no args (both fees None), the
    no-arg fallback below returns `TestInstrumentProvider.btcusdt_perp_binance()`
    whose taker fee (0.018%) differs from the CLI's own default of 0.055%
    (`--fees-pct`, see `docs/NAUTILUS_BACKTESTER_USAGE.md`). ANY fee-consuming
    caller MUST pass explicit `taker_fee`/`maker_fee` — do not rely on this
    fallback for PnL/fee accounting. Current no-arg callers
    (`min_notional_usdt`, `bucketed_depth_from_df`) are fee-irrelevant (they
    only read `min_notional`/instrument identity, never `taker_fee`/
    `maker_fee`), so the mismatch is harmless there — but it is NOT safe to
    add a new no-arg call site that touches fees.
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
        # Owner-confirmed (2026-07): 100 USDT is the conservative Binance USDT-M
        # BTCUSDT MIN_NOTIONAL for the backtest canonical instrument (live/testnet
        # fetch the real value via BinanceInstrumentProviderConfig; paper reuses
        # THIS instrument). 100 is never OPTIMISTIC vs reality, so the backtest can
        # no longer book sub-notional entries the venue would reject.
        #
        # FOLLOW-UP (audit/entry-execution-fidelity): a fixed USD floor is only an
        # approximation — the TRUE, price-independent constraint is the minimum
        # QUANTITY (min_quantity = 0.001 BTC, the LOT_SIZE filter), which we already
        # enforce via _safe_native_quantity/make_qty + the round-to-zero reject. At
        # today's BTC price (>100k), the 0.001 BTC min lot already clears 100 USDT
        # by itself — the static 100 USD floor is REDUNDANT right now and only
        # matters again if BTC falls below ~100k. Deferred: replace this fixed USD
        # number with a min_quantity-driven guard (0.001 BTC, price-independent)
        # once multi-symbol support lands, so it stays correct at any price/symbol
        # without needing a per-symbol USD constant. Not blocking — min_quantity
        # is already enforced; this only tightens the secondary notional floor.
        min_notional=Money(100.00, USDT),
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


# Canonical Binance USDT-M BTCUSDT MIN_NOTIONAL floor (USDT), owner-confirmed
# (2026-07): ~100. The Nautilus test instrument declares a 10 USDT placeholder,
# so `min_notional_usdt` floors at this value for the backtest/compat guard.
CANONICAL_BTCUSDT_MIN_NOTIONAL_USDT: float = 100.0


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
    declared = 0.0
    if mn is not None:
        try:
            declared = float(mn.as_double())
        except Exception:
            try:
                declared = float(str(mn).split()[0])
            except Exception:
                declared = 0.0
    # BTCUSDT-PERP floor: Nautilus' TestInstrumentProvider.btcusdt_perp_binance()
    # (the canonical backtest instrument) declares a placeholder min_notional of
    # 10 USDT, but Binance USDT-M BTCUSDT enforces ~100 USDT (owner-confirmed).
    # Floor the guard at the canonical value so the backtest can't book sub-notional
    # entries the venue rejects. A genuinely-live instrument whose real min_notional
    # is >= the floor passes through unchanged. FOLLOW-UP (multi-symbol): drive off
    # min_quantity (0.001 BTC), which is price-independent, instead of this USD floor.
    return max(declared, CANONICAL_BTCUSDT_MIN_NOTIONAL_USDT)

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
    bid/ask, so a zero-spread quote at the trade price is the only feasible
    choice for trigger evaluation from this data source — but it is an
    OPTIMISTIC assumption, not a "faithful, assumption-free" one: a real book
    always has some spread/queue depth in front of a resting order. The
    economic cost of that optimism is covered separately by the always-on
    execution haircut (see `BacktestMetrics.execution_haircut` /
    `metrics["execution_haircut"]`), not by this quote construction itself.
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



class BoundBarAccumulator:
    """One open source-derived bucket per bound timeframe, without batch replay.

    Experimental L2 trailing segment-end bars are deferred to anchor-driven advancement.
    """
    def __init__(self, *, start_ms: int, end_ms: int, timeframes: tuple[str, ...] = tuple(BAR_SPECS)) -> None:
        if not isinstance(start_ms, int) or not isinstance(end_ms, int) or start_ms > end_ms:
            raise ValueError("bound bar range is invalid")
        self.start_ms, self.end_ms = start_ms, end_ms
        self._durations = {name: BAR_SPECS[name][0] for name in timeframes}
        self._open: dict[str, dict] = {}
        self.discarded_buckets = 0

    @property
    def retained_buckets(self) -> int:
        return len(self._open)

    def push(self, trade: dict) -> list[dict]:
        timestamp = int(trade["timestamp"])
        if not self.start_ms <= timestamp <= self.end_ms:
            raise ValueError("bound aggTrade is outside segment")
        emitted: list[dict] = []
        for timeframe, duration in self._durations.items():
            start = timestamp // duration * duration
            current = self._open.get(timeframe)
            if current is not None and start > current["start"]:
                end = current["start"] + duration
                if self.start_ms <= current["start"] and end <= self.end_ms:
                    emitted.append({"kind": "bar", "timeframe": timeframe, "timestamp": end,
                                    "open": current["open"], "high": current["high"], "low": current["low"],
                                    "close": current["close"], "quantity": current["quantity"],
                                    "source_order": trade.get("source_order"), "row_order": trade.get("row_order")})
                for gap_start in range(current["start"] + duration, start, duration):
                    end = gap_start + duration
                    if self.start_ms <= gap_start and end <= self.end_ms:
                        close = current["close"]
                        emitted.append({"kind": "bar", "timeframe": timeframe, "timestamp": end,
                                        "open": close, "high": close, "low": close, "close": close,
                                        "quantity": 0.0, "source_order": trade.get("source_order"),
                                        "row_order": trade.get("row_order")})
                current = None
            if current is None:
                self._open[timeframe] = {"start": start, "open": float(trade["price"]), "high": float(trade["price"]),
                                         "low": float(trade["price"]), "close": float(trade["price"]), "quantity": float(trade["quantity"])}
            else:
                current["high"] = max(current["high"], float(trade["price"])); current["low"] = min(current["low"], float(trade["price"])); current["close"] = float(trade["price"]); current["quantity"] += float(trade["quantity"])
        return emitted

    def discard(self) -> None:
        self.discarded_buckets += len(self._open)
        self._open.clear()

    def finish(self) -> list[dict]:
        """Never emit an open bucket: no source trade proved it complete."""
        return []

class BarCarry:
    """Last completed source bucket and close for consecutive aligned chunks."""

    def __init__(self) -> None:
        self.last: dict[str, tuple[int, float]] = {}
        self.pending: dict[str, tuple[int, dict[str, float]]] = {}


def bars_from_df(df, instrument, *, carry: BarCarry | None = None, window_end_ms: int | None = None) -> list[Bar]:
    """Use deterministic exchange-time buckets; live arrival latency can cross a timer.

    Nautilus fills empty OHLC from previous close (aggregation.pyx:256-260)
    after initialization (aggregation.pyx:1729-1731). Live timer ordering is
    arrival-dependent rather than reproducible from exchange timestamps.
    """
    bars = []
    src = df[["timestamp", "price", "quantity"]].copy()
    next_carry = dict(carry.last) if carry is not None else {}
    next_pending = dict(carry.pending) if carry is not None else {}
    for tf, (dur_ms, step, agg) in BAR_SPECS.items():
        work = src.copy()
        work["period_start"] = (work["timestamp"] // dur_ms) * dur_ms
        grouped = work.groupby("period_start", sort=True).agg(
            open=("price", "first"),
            high=("price", "max"),
            low=("price", "min"),
            close=("price", "last"),
            volume=("quantity", "sum"),
        )
        pending = next_pending.pop(tf, None)
        if pending is not None:
            pending_start, pending_values = pending
            if pending_start in grouped.index:
                current = grouped.loc[pending_start]
                pending_values = {"open": pending_values["open"], "high": max(pending_values["high"], current.high),
                                  "low": min(pending_values["low"], current.low), "close": current.close,
                                  "volume": pending_values["volume"] + current.volume}
                grouped = grouped.drop(index=pending_start)
            grouped = pd.concat([pd.DataFrame([pending_values], index=[pending_start]), grouped]).sort_index()
        if window_end_ms is not None and not grouped.empty:
            if int(src["timestamp"].max()) >= window_end_ms if not src.empty else False:
                raise ValueError("trade timestamp is at or beyond window end")
            incomplete = grouped[grouped.index + dur_ms > window_end_ms]
            if len(incomplete) > 1:
                raise ValueError(f"multiple incomplete {tf} buckets")
            if not incomplete.empty:
                row = incomplete.iloc[0]
                next_pending[tf] = (int(incomplete.index[0]), {key: float(row[key]) for key in ("open", "high", "low", "close", "volume")})
                grouped = grouped.drop(index=incomplete.index)
        prior = next_carry.get(tf)
        if grouped.empty and prior is not None and window_end_ms is not None:
            prior_start, prior_close = prior
            starts = range(prior_start + dur_ms, (window_end_ms // dur_ms) * dur_ms, dur_ms)
            grouped = pd.DataFrame({"open": prior_close, "high": prior_close, "low": prior_close,
                                    "close": prior_close, "volume": 0.0}, index=starts)
        if not grouped.empty:
            first = int(grouped.index[0])
            if prior is not None:
                prior_start, prior_close = prior
                if first <= prior_start:
                    raise ValueError(f"overlapping bar chunks for {tf}")
                gap = range(prior_start + dur_ms, first, dur_ms)
                if gap:
                    prefix = pd.DataFrame({"open": prior_close, "high": prior_close, "low": prior_close,
                                           "close": prior_close, "volume": 0.0}, index=gap)
                    grouped = pd.concat([prefix, grouped])
            last = int(grouped.index[-1])
            if window_end_ms is not None:
                last = (window_end_ms // dur_ms) * dur_ms - dur_ms
            grouped = grouped.reindex(range(int(grouped.index[0]), last + dur_ms, dur_ms))
            previous_close = grouped["close"].ffill()
            for column in ("open", "high", "low", "close"):
                grouped[column] = grouped[column].fillna(previous_close)
            grouped["volume"] = grouped["volume"].fillna(0.0)
            next_carry[tf] = (int(grouped.index[-1]), float(grouped["close"].iloc[-1]))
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
                    # aggTrades have millisecond precision and buckets are
                    # half-open. Dispatch the completed bar just before any
                    # tick at its close, regardless of add_data tie order.
                    ts_init=ts_ns - 1,
                )
            )
    if carry is not None:
        carry.last = next_carry
        carry.pending = next_pending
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
