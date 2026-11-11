"""GeneralModule: módulo 3.0 de indicadores generales."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from backend.config import TIMEFRAMES
from backend.indicators.base import BaseIndicatorModule
from backend.indicators.general.bar_stats import BarStatsCalculator
from backend.indicators.general.funding import FundingTracker
from backend.indicators.general.volume_analyzer import VolumeAnalyzer
from backend.indicators.general.trade_activity import TradeActivityAnalyzer
from backend.indicators.general.ohlcv import OHLCVCalculator
from backend.indicators.general.open_interest import OITracker
from backend.indicators.general.net_positions import NetPositionTracker
from backend.indicators.general.price_levels import PriceLevelTracker
from backend.indicators.general.volume_profile import VolumeProfileCalculator
from backend.indicators.general.vwap import VWAPMultiPeriod
from backend.indicators.general.vwap_multiperiod import MultiPeriodVWAPCalculator

if TYPE_CHECKING:
    from backend.binance.rest_client import BinanceRESTClient
TRADE_PUBLISH_THROTTLE_S = 0.25
period_profile_logger = logging.getLogger("indicators.general.period_profile")


class GeneralModule(BaseIndicatorModule):
    """Módulo 3.0 — Indicadores generales de mercado."""

    def __init__(self, rest_client: BinanceRESTClient) -> None:
        super().__init__("general")
        self._rest = rest_client
        self._on_update: Any | None = None
        self._db: Any | None = None  # Database, inyectada opcionalmente via set_database()
        # Reloj de referencia para el throttle de publicación.
        # En LIVE: time.monotonic() (wall-clock).
        # En BACKTEST: trade["timestamp"]/1000 (sim-time). Garantiza
        # determinismo + fidelity (en live wall ≡ sim, comportamiento idéntico).
        self._last_trade_publish_ref: float = 0.0
        self._last_trade_ts_s: float = 0.0
        self._runtime_loop: asyncio.AbstractEventLoop | None = None
        self._signal_engine: Any | None = None  # Inyectado via set_signal_engine()

        # Caché de klines para VP
        self._cached_klines_1d: list[dict] = []

        # Sub-calculadores
        self.funding = FundingTracker()
        self.ohlcv = OHLCVCalculator()
        self.price_levels = PriceLevelTracker()
        self.vwap = VWAPMultiPeriod()
        self.oi = OITracker(rest_client)
        self.net_positions = NetPositionTracker(rest_client)
        self.bar_stats = BarStatsCalculator()
        self.volume_analyzer = VolumeAnalyzer()
        self.trade_activity = TradeActivityAnalyzer()
        self.volume_profile = VolumeProfileCalculator()
        self.vwap_multiperiod = MultiPeriodVWAPCalculator()

        self._tasks: list[asyncio.Task] = []
        self._fast_required_indicators: set[str] | None = None

        # En modo backtest los logs de ciclo/reset se bajan a DEBUG para evitar spam
        self._backtest_mode: bool = False

        # ── [MODULE30-TIMING] sub-instrumentation ──────────────────────────
        # Accumulate elapsed ms per sub-calculator; log top-3 every ~60 cycles.
        _TIMING_CALCS = [
            "ohlcv", "price_levels", "vwap", "vwap_multiperiod",
            "bar_stats", "volume_profile", "volume_analyzer",
            "trade_activity", "funding",
        ]
        self._m30_sum_ms: dict[str, float] = {k: 0.0 for k in _TIMING_CALCS}
        self._m30_cycles: int = 0
        self._M30_LOG_INTERVAL = 60  # log every ~60 cycles (sobrescrito en backtest)
        # Flag de diagnóstico: cuando True fuerza el log [MODULE30-TIMING] a INFO
        # aunque estemos en backtest_mode. Se activa via env var
        # RTB_GENERAL_TIMING_INFO=1 para campañas de profiling sin recompilar.
        self._timing_log_force_info: bool = bool(os.environ.get("RTB_GENERAL_TIMING_INFO"))

    def set_update_callback(self, callback: Any) -> None:
        """Registra callback para notificar al frontend."""
        self._on_update = callback

    def set_database(self, db: Any) -> None:
        """Inyecta la instancia de Database para persistencia."""
        self._db = db

    def set_runtime_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Registra el loop principal para follow-ups async desde threads."""
        self._runtime_loop = loop

    def set_signal_engine(self, signal_engine: Any) -> None:
        """Inyecta SignalEngine para emitir touch_source de fuentes REST (top_traders)."""
        self._signal_engine = signal_engine

    async def initialize(self) -> None:
        """Carga datos históricos y arranca polling tasks."""
        self.logger.info("Inicializando GeneralModule...")

        # Cargar klines históricos para VWAP y PriceLevels
        # También alimenta a VP con klines 1D (para 6M y 1Y)
        await self._load_klines_history()

        # Cargar klines 1h para VP mensual (1M)
        await self._load_vp_klines_1h()

        # Inicializar VWAP multiperiodo de largo plazo
        await self.vwap_multiperiod.initialize(self._rest)

        # Restaurar Volume Profile desde SQLite
        if self._db:
            await self._load_vp_history()

        # Pre-cargar VP trade-based desde klines (4h/1D/1W)
        await self._seed_vp_trade_based()

        # Pre-cargar Volume Analyzer y Trade Activity desde klines históricas
        await self._seed_volume_trade_analyzers()

        # Iniciar polling OI
        self.oi.set_update_callback(self._on_oi_update)
        self._tasks.append(self.oi.start_polling())

        # Iniciar polling Net Positions
        self.net_positions.set_update_callback(self._on_net_update)
        self._tasks.append(self.net_positions.start_polling())

        self.logger.info("GeneralModule inicializado")

    async def initialize_for_backtest(self) -> None:
        """Inicialización para backtest — sin requests REST ni polling tasks.

        Los módulos se inicializan en estado vacío. Los datos de OI
        llegan intercalados por timestamp durante el replay.
        """
        self._backtest_mode = True
        # Cuando profiling está activo, agrandar la ventana de timing para
        # promediar mejor y evitar spam (60 cycles → 50k cycles ≈ una vez por
        # cada ~50k trades procesados).
        if self._timing_log_force_info:
            self._M30_LOG_INTERVAL = 50_000
        self.logger.info("GeneralModule inicializado para backtest (sin REST)")
        # No cargar klines históricos, no iniciar polling
        # Los indicadores se calculan desde los datos del replay

    def configure_fast_backtest(self, required_indicators: set[str] | None = None) -> None:
        """Activa fast-path selectivo para backtest fast."""
        self._fast_required_indicators = set(required_indicators or [])

    def _needs_any(self, *prefixes: str) -> bool:
        if self._fast_required_indicators is None:
            return True
        return any(
            indicator.startswith(prefix)
            for indicator in self._fast_required_indicators
            for prefix in prefixes
        )

    def _needs_exact(self, *names: str) -> bool:
        if self._fast_required_indicators is None:
            return True
        required = self._fast_required_indicators
        return any(name in required for name in names)

    async def _load_vp_history(self) -> None:
        """Restaura naked VPOCs del Volume Profile desde SQLite."""
        try:
            bar_profiles = await self._db.load_vp_bar_profiles()
            naked_vpocs = await self._db.load_vp_naked_vpocs()
            self.volume_profile.load_history(bar_profiles, naked_vpocs)
            # Limpiar barras antiguas que ya no necesitamos
            await self._db.cleanup_vp_bars()
            # Limpiar naked VPOCs con TFs obsoletos (1h) de la DB
            await self._cleanup_obsolete_naked_vpocs()
        except Exception as exc:
            self.logger.warning("Error al restaurar VP history: %s", exc)

    async def _cleanup_obsolete_naked_vpocs(self) -> None:
        """Elimina naked VPOCs con timeframes obsoletos (1h) de la base de datos."""
        try:
            await self._db._conn.execute(
                "DELETE FROM vp_naked_vpocs WHERE timeframe NOT IN ('4h','1D','1W','1M','6M','1Y')"
            )
            await self._db._conn.commit()
        except Exception as exc:
            self.logger.warning("Error limpiando naked VPOCs obsoletos: %s", exc)

    async def _load_klines_history(self) -> None:
        """Carga klines diarios desde la API (365 días) y los distribuye a los sub-calculadores.

        Si la API falla, intenta restaurar desde la caché SQLite.
        Siempre guarda en SQLite los klines obtenidos de la API.

        Los klines 1D se usan para:
        - VWAP y PriceLevels (módulo)
        - VP 6M y 1Y (vía update_from_klines_1d)
        """
        try:
            # Issue #269: 1000 días para cubrir el año calendario anterior completo
            # en PriceLevels. El resto de consumidores sigue recibiendo los
            # mismos últimos 365 de siempre.
            klines_raw = await self._rest.get_klines(interval="1d", limit=1000)
            klines_all = self._parse_klines(klines_raw)
            klines = klines_all[-365:]

            if klines:
                # Guardar en caché para reuse en _load_vp_klines_1h si falla
                self._cached_klines_1d = klines

                self.vwap.initialize_from_klines(klines)
                # Sólo días CERRADOS: Binance devuelve la vela del día en formación al final.
                self.price_levels.seed_from_daily_klines(klines_all[:-1])

                # Alimentar VP con klines 1D CERRADAS (perfiles 6M y 1Y; sin la vela en formación)
                self.volume_profile.update_from_klines_1d(klines_all[:-1])

                self.logger.info("Klines históricos cargados desde API: %d barras", len(klines))

                # Guardar en SQLite para uso futuro (fallback y on_daily_close)
                if self._db:
                    db_klines = [
                        {
                            "timestamp_ms": k["timestamp"],
                            "open": k["open"], "high": k["high"],
                            "low": k["low"],   "close": k["close"],
                            "volume": k["volume"],
                        }
                        for k in klines
                    ]
                    await self._db.save_vwap_klines(db_klines)
                    await self._db.cleanup_vwap_klines()

        except Exception as exc:
            self.logger.warning("Error al cargar klines desde API: %s — intentando desde caché", exc)
            await self._init_vwap_from_cache()

    async def _load_vp_klines_1h(self) -> None:
        """Carga klines 1h (720 = ~30 días) para el perfil VP mensual (1M).

        Se llama una vez al inicio. También se re-invoca al cierre de cada
        vela 1D para mantener el perfil 1M actualizado.
        """
        try:
            # 720 velas 1h CERRADAS (+1 = la vela en formación, que se descarta)
            klines_raw = await self._rest.get_klines(interval="1h", limit=721)
            klines = self._parse_klines_1h(klines_raw)[:-1]
            if klines:
                self.volume_profile.update_from_klines_1h(klines)
                self.logger.info("VP 1M inicializado con %d klines 1h", len(klines))
        except Exception as exc:
            self.logger.warning("Error al cargar klines 1h para VP 1M: %s", exc)

    async def _seed_vp_trade_based(self) -> None:
        """Pre-carga perfiles VP trade-based (4h, 1D, 1W) desde klines históricos.

        Issue #270: cada TF se siembra SÓLO con klines cerradas de su barra
        calendario actual (4h, día UTC, semana desde el lunes 00:00) — nunca una
        ventana móvil ni la vela en formación. La referencia es la vela en
        formación que devuelve Binance al final (sin reloj de pared).
        """
        try:
            # 4h y 1D desde klines 5m (288 = un día completo + la vela en formación)
            raw_5m = await self._rest.get_klines(interval="5m", limit=289)
            if raw_5m:
                k5m = self._parse_klines_1h(raw_5m)
                ref = k5m[-1]["timestamp"]  # vela 5m en formación
                closed = k5m[:-1]
                for tf, period_ms in (("4h", 4 * 3_600_000), ("1D", 86_400_000)):
                    start = ref - ref % period_ms
                    self.volume_profile.seed_current_bar(tf, start, [k for k in closed if k["timestamp"] >= start])

            # 1W desde klines 1h (168 = una semana completa + la vela en formación)
            raw_1h = await self._rest.get_klines(interval="1h", limit=169)
            if raw_1h:
                k1h = self._parse_klines_1h(raw_1h)
                ref = k1h[-1]["timestamp"]
                week_ms = 7 * 86_400_000
                start = ((ref - 4 * 86_400_000) // week_ms) * week_ms + 4 * 86_400_000  # lunes 00:00 UTC
                self.volume_profile.seed_current_bar("1W", start, [k for k in k1h[:-1] if k["timestamp"] >= start])

            self.logger.info("VP trade-based pre-cargados desde klines (4h/1D/1W)")
        except Exception as exc:
            self.logger.warning("Error al pre-cargar VP trade-based: %s", exc)

    async def _seed_volume_trade_analyzers(self) -> None:
        """Pre-carga VolumeAnalyzer y TradeActivityAnalyzer desde klines históricas.

        Descarga klines de cada intervalo desde la REST API de Binance y alimenta
        los analyzers para que al arrancar ya tengan datos estadísticos disponibles.

        Klines Binance format: [ts, open, high, low, close, volume, close_time,
                                quote_vol, num_trades, taker_buy_base_vol, ...]
        - Índice 5 = volume (base asset)
        - Índice 8 = number of trades
        """
        # Mapeo: TF → (intervalo Binance, cantidad de klines a pedir)
        # Binance limit max = 1500. Pedimos suficiente para cubrir LOOKBACK.
        tf_kline_map = {
            "5m":  ("5m",  900),   # 900 × 5m = 3.1 días (cubre LOOKBACK=864)
            "15m": ("15m", 1500),  # 1500 × 15m = 15.6 días (cubre LOOKBACK=1440)
            "1h":  ("1h",  400),   # 400 × 1h = 16.6 días (cubre LOOKBACK=360)
            "4h":  ("4h",  200),   # 200 × 4h = 33 días (cubre LOOKBACK=180)
            "1D":  ("1d",  100),   # 100 × 1D = 100 días (cubre LOOKBACK=90)
        }

        for tf, (interval, limit) in tf_kline_map.items():
            try:
                raw = await self._rest.get_klines(interval=interval, limit=limit)
                if not raw:
                    continue

                # Parsear klines para ambos analyzers
                vol_klines = []
                trade_klines = []
                for k in raw[:-1]:  # Excluir última kline (barra en formación)
                    try:
                        vol = float(k[5])    # volume (base asset, BTC)
                        num = int(k[8])      # number of trades
                        vol_klines.append({"volume": vol})
                        trade_klines.append({"num_trades": num})
                    except (IndexError, ValueError, TypeError):
                        continue

                # Seed VolumeAnalyzer
                if vol_klines:
                    vol_result = self.volume_analyzer.seed_from_klines(tf, vol_klines)
                    for name, value in vol_result.items():
                        self._set(name, value)

                # Seed TradeActivityAnalyzer (necesita volume_percentile)
                if trade_klines:
                    vol_pct = vol_result.get(f"volume_{tf}_percentile") if vol_klines else None
                    trade_result = self.trade_activity.seed_from_klines(
                        tf, trade_klines, volume_percentile=vol_pct
                    )
                    for name, value in trade_result.items():
                        self._set(name, value)

                self.logger.info(
                    "Volume/Trade analyzers seeded para %s: %d barras", tf, len(vol_klines)
                )
            except Exception as exc:
                self.logger.warning(
                    "Error al pre-cargar Volume/Trade analyzers para %s: %s", tf, exc
                )

    async def _init_vwap_from_cache(self) -> None:
        """Fallback: inicializa VWAPs desde caché SQLite cuando la API no está disponible."""
        if not self._db:
            self.logger.warning("Sin DB ni API: VWAPs no inicializados")
            return
        try:
            cached = await self._db.load_vwap_klines(365)
            if not cached:
                self.logger.warning("Caché SQLite vacía: VWAPs no inicializados")
                return

            self.vwap.initialize_from_klines(cached[-365:])
            # Issue #269: la última kline cacheada puede ser un día parcial; se descarta.
            # Con sólo 365 días el año anterior suele quedar "no disponible" (correcto).
            self.price_levels.seed_from_daily_klines(cached[:-1])

            if len(cached) >= 365:
                self.vwap_multiperiod.load_from_cached_klines(cached)

            # Alimentar VP con klines 1D desde caché
            self._cached_klines_1d = cached
            self.volume_profile.update_from_klines_1d(cached)

            self.logger.info(
                "VWAPs inicializados desde caché SQLite (%d klines)", len(cached)
            )
        except Exception as exc:
            self.logger.warning("Error restaurando VWAPs desde caché: %s", exc)

    @staticmethod
    def _parse_klines(raw: list) -> list[dict]:
        """Parsea klines crudas de Binance (1D) al formato interno."""
        result = []
        for k in raw:
            try:
                result.append({
                    "open": float(k[1]),
                    "high": float(k[2]),
                    "low": float(k[3]),
                    "close": float(k[4]),
                    "volume": float(k[5]),
                    "timestamp": int(k[0]),
                })
            except (IndexError, ValueError, TypeError):
                continue
        return result

    @staticmethod
    def _parse_klines_1h(raw: list) -> list[dict]:
        """Parsea klines crudas de Binance (1h) al formato interno para VP.

        Args:
            raw: Lista de klines crudos de Binance [timestamp, open, high, low, close, volume, ...].
        Returns:
            Lista de dicts con high, low, close, volume, timestamp.
        """
        result = []
        for k in raw:
            try:
                result.append({
                    "high": float(k[2]),
                    "low": float(k[3]),
                    "close": float(k[4]),
                    "volume": float(k[5]),
                    "timestamp": int(k[0]),
                })
            except (IndexError, ValueError, TypeError):
                continue
        return result

    async def process_trade(self, trade: dict) -> None:
        """Actualiza todos los sub-calculadores con el trade."""
        self.process_trade_sync(trade)

    def process_trade_sync(self, trade: dict) -> None:
        """Versión síncrona de process_trade para uso desde el scheduler."""
        _t0 = time.perf_counter()
        ohlcv_data = self.ohlcv.update(trade)
        _t1 = time.perf_counter()

        price_data = self.price_levels.update(trade["price"], trade["timestamp"])
        breakout_data = self.price_levels.get_breakout_indicators(trade["timestamp"])
        _t2 = time.perf_counter()

        self.vwap.update_trade(trade)
        _t3 = time.perf_counter()

        self.vwap_multiperiod.update_with_trade(
            trade["price"], trade["quantity"], trade.get("timestamp", 0)
        )
        _t4 = time.perf_counter()

        bs_data = self.bar_stats.update_trade(trade)
        _t5 = time.perf_counter()

        vp_result = self.volume_profile.update_trade(trade)
        _t6 = time.perf_counter()

        self.oi.update_price(trade["price"])
        self.net_positions.update_price(trade["price"])

        if self._db:
            self._schedule_vp_persist(vp_result)

        # ── [MODULE30-TIMING] accumulate per-calc ms ───────────────────────
        _ms = 1000.0
        self._m30_sum_ms["ohlcv"]           += (_t1 - _t0) * _ms
        self._m30_sum_ms["price_levels"]    += (_t2 - _t1) * _ms
        self._m30_sum_ms["vwap"]            += (_t3 - _t2) * _ms
        self._m30_sum_ms["vwap_multiperiod"]+= (_t4 - _t3) * _ms
        self._m30_sum_ms["bar_stats"]       += (_t5 - _t4) * _ms
        self._m30_sum_ms["volume_profile"]  += (_t6 - _t5) * _ms
        self._m30_cycles += 1
        if self._m30_cycles % self._M30_LOG_INTERVAL == 0:
            self._log_m30_timing()
        # ──────────────────────────────────────────────────────────────────

        # En backtest, throttle por sim-time (timestamp del trade) para
        # determinismo. En live, wall-clock como siempre.
        ts_ms = float(trade.get("timestamp", 0) or 0.0)
        self._last_trade_ts_s = ts_ms / 1000.0 if ts_ms else 0.0
        now = self._last_trade_ts_s if self._backtest_mode else time.monotonic()
        if now - self._last_trade_publish_ref < TRADE_PUBLISH_THROTTLE_S:
            return
        self._last_trade_publish_ref = now

        for tf_data in ohlcv_data.values():
            for name, value in tf_data.items():
                self._set(name, value)

        for name, value in price_data.items():
            self._set(name, value)

        for name, value in breakout_data.items():
            self._set(name, value)

        for name, value in self.vwap.get_indicators().items():
            self._set(name, value)

        for name, value in self.vwap_multiperiod.get_indicators().items():
            self._set(name, value)

        for tf_data in bs_data.values():
            for name, value in tf_data.items():
                self._set(name, value)
        self._set("bar_stats_4h_history", self.bar_stats.get_history("4h"))

        for tf in TIMEFRAMES:
            current_bar = self.bar_stats._current.get(tf)
            if current_bar:
                self.volume_analyzer.update_current(
                    tf, current_bar.buy_volume, current_bar.sell_volume
                )

        vp_data = self.volume_profile.get_indicators()
        for name, value in vp_data.items():
            self._set(name, value)

    def _log_m30_timing(self) -> None:
        """Logs top-3 slowest sub-calculators averaged over the last window."""
        cycles = max(self._m30_cycles, 1)
        avg = {k: v / cycles for k, v in self._m30_sum_ms.items()}
        total = sum(avg.values())
        # Imprimir TODOS los sub-calcs en backtest profiling para diagnóstico
        # completo, ordenados de más caro a menos. En modo normal sigue top-3.
        if self._timing_log_force_info:
            all_sorted = sorted(avg.items(), key=lambda x: x[1], reverse=True)
            detail_str = " | ".join(f"{k}:{v*1000:.1f}us" for k, v in all_sorted)
            self.logger.info(
                "[MODULE30-TIMING] cycles=%d total=%.1fus/trade | %s",
                self._m30_cycles, total * 1000, detail_str,
            )
        else:
            top3 = sorted(avg.items(), key=lambda x: x[1], reverse=True)[:3]
            top3_str = ", ".join(f"{k}:{v:.1f}ms" for k, v in top3)
            _timing_log = self.logger.debug if self._backtest_mode else self.logger.info
            _timing_log(
                "[MODULE30-TIMING] cycle=%d | top3=[%s] | total=%.1fms",
                self._m30_cycles, top3_str, total,
            )
        # Reset accumulators y cycles juntos: el log es por ventana, así que
        # el divisor debe ser la cantidad de cycles DE ESTA ventana, no el
        # acumulado del run. Sin resetear cycles, el avg se divide por más
        # cada ventana y el número impreso baja artificialmente con el tiempo.
        for k in self._m30_sum_ms:
            self._m30_sum_ms[k] = 0.0
        self._m30_cycles = 0

    def _log_future_exception(self, future: Any, name: str) -> None:
        """Done-callback: loggea la excepción de un fire-and-forget disparado
        via create_task() o asyncio.run_coroutine_threadsafe().

        Sin este callback, una excepción de un follow-up async (ej.
        MissingSimTimeError fail-loud dentro de get_indicators()/
        _calc_age_days()) queda silenciada por completo hasta que el GC del
        Future emite el warning genérico "exception was never retrieved" —
        eso derrota el propósito de hacer el chequeo fail-loud en primer
        lugar. Esto NO cambia la naturaleza fire-and-forget (no bloquea al
        caller); solo hace la falla observable.
        """
        try:
            exc = future.exception()
        except BaseException:
            # Future/Task cancelado o la excepción no pudo recuperarse — no hay
            # nada útil que loggear. `except BaseException` cubre AMBOS tipos de
            # cancelación que pueden llegar acá: un asyncio.Task (via create_task)
            # lanza asyncio.CancelledError (subclase de BaseException desde 3.8),
            # y un concurrent.futures.Future (via run_coroutine_threadsafe) lanza
            # concurrent.futures.CancelledError (subclase de Exception).
            return
        if exc is not None:
            self.logger.error(
                "[FOLLOWUP-ERROR] %s falló de forma fire-and-forget: %s",
                name, exc, exc_info=exc,
            )

    def _schedule_vp_persist(self, vp_result: dict) -> None:
        """Lanza tasks async para persistir barras cerradas y naked VPOCs."""
        closed_bars = vp_result.get("closed_bars", [])
        new_naked = vp_result.get("new_naked_vpocs", [])
        removed = vp_result.get("naked_vpocs_removed", [])

        if closed_bars or new_naked or removed:
            coroutine = self._persist_vp(closed_bars, new_naked, removed)
            try:
                task = asyncio.get_running_loop().create_task(coroutine, name="vp-persist")
                task.add_done_callback(
                    lambda t: self._log_future_exception(t, "vp-persist")
                )
            except RuntimeError:
                if self._runtime_loop and not self._runtime_loop.is_closed():
                    future = asyncio.run_coroutine_threadsafe(coroutine, self._runtime_loop)
                    future.add_done_callback(
                        lambda f: self._log_future_exception(f, "vp-persist")
                    )

    async def _persist_vp(
        self,
        closed_bars: list[dict],
        new_naked: list[dict],
        removed: list[dict],
    ) -> None:
        """Persiste en SQLite los cambios del Volume Profile."""
        try:
            for bar in closed_bars:
                await self._db.save_vp_bar(bar)
            for vpoc in new_naked:
                await self._db.save_vp_naked_vpoc(vpoc)
            if removed:
                await self._db.delete_vp_naked_vpocs(removed)
        except Exception as exc:
            self.logger.warning("Error persistiendo VP: %s", exc)

    async def process_mark_price(self, data: dict) -> None:
        """Actualiza funding rate."""
        self.process_mark_price_sync(data)

    def process_mark_price_sync(self, data: dict) -> None:
        """Versión síncrona de process_mark_price para el scheduler."""
        funding_data = self.funding.update(data)
        for name, value in funding_data.items():
            self._set(name, value)

    async def on_period_close(self, timeframe: str, data: dict, period_start: float) -> None:
        """Actualiza bar_stats con datos de cierre de período del aggregator."""
        if timeframe == "1D":
            await self._run_daily_close_followups(data, period_start)
        self.on_period_close_sync(timeframe, data, period_start)

    def on_period_close_sync(self, timeframe: str, data: dict, period_start: float) -> None:
        """Versión síncrona del cierre de período para el scheduler."""
        prof: dict[str, float] = {}

        def _mark(name: str, t0: float) -> None:
            prof[name] = (time.perf_counter() - t0) * 1000.0

        need_bar_stats = self._needs_exact("bar_stats_4h_history")
        need_volume = self._needs_any("volume_")
        need_trade_activity = self._needs_any("trades_")
        need_price_levels = self._needs_any("price_")
        need_ohlcv = self._needs_any("ohlcv_")
        need_vwap = self._needs_any("vwap_") or self._needs_exact("price_above_vwap_session")

        if timeframe == "1D":
            if self._runtime_loop and not self._runtime_loop.is_closed():
                future = asyncio.run_coroutine_threadsafe(
                    self._run_daily_close_followups(data, period_start),
                    self._runtime_loop,
                )
                future.add_done_callback(
                    lambda f: self._log_future_exception(f, "daily-close-followups")
                )

        if need_bar_stats:
            _t0 = time.perf_counter()
            oi_current = self.oi.get_current()
            self.bar_stats.update_oi(oi_current.get("oi_current", 0.0))
            # En backtest vectorizado, process_trade() no se llama → history vacío.
            # push_period_bar() construye el bar desde los datos OHLCV del periodo.
            self.bar_stats.push_period_bar(timeframe, data)
            self._set("bar_stats_4h_history", self.bar_stats.get_history("4h"))
            _mark("bar_stats.push_period_bar", _t0)

        # ── Volume Analyzer: registrar barra cerrada ────────────────────
        total_vol = float(data.get("buy_volume", 0) or 0) + float(data.get("sell_volume", 0) or 0)
        if total_vol <= 0:
            total_vol = float(data.get("volume", 0) or 0)

        vol_indicators = {}
        vol_percentile = None
        if need_volume or need_trade_activity:
            _tva0 = time.perf_counter()
            vol_indicators = self.volume_analyzer.update_bar(timeframe, total_vol)
            _tva1 = time.perf_counter()
            _mark("volume_analyzer.update_bar", _tva0)
            vol_percentile = vol_indicators.get(f"volume_{timeframe}_percentile")
            if need_volume:
                for name, value in vol_indicators.items():
                    self._set(name, value)

        # ── Trade Activity: registrar barra cerrada ─────────────────────
        if need_trade_activity:
            trade_count = int(data.get("trade_count", 0) or 0)
            _tta0 = time.perf_counter()
            trade_indicators = self.trade_activity.update_bar(
                timeframe, trade_count, volume_percentile=vol_percentile
            )
            prof["trade_activity.update_bar"] = (time.perf_counter() - _tta0) * 1000.0
            for name, value in trade_indicators.items():
                self._set(name, value)

        # Accumulate bar-close timings into same window
        _ms = 1000.0
        if need_volume or need_trade_activity:
            self._m30_sum_ms["volume_analyzer"] += (_tva1 - _tva0) * _ms
        if need_trade_activity:
            self._m30_sum_ms["trade_activity"]  += prof.get("trade_activity.update_bar", 0.0)

        # ── Price Level Breakout: confirmar/rechazar breakouts ──────────
        # Obtener OHLCV de la barra cerrada desde el calculator
        ohlcv_bar = None
        if need_ohlcv or need_price_levels:
            _t0 = time.perf_counter()
            ohlcv_bar = self.ohlcv.on_period_close(timeframe)
            prof["ohlcv.on_period_close"] = (time.perf_counter() - _t0) * 1000.0
            if need_price_levels and ohlcv_bar:
                _t0 = time.perf_counter()
                breakout_indicators = self.price_levels.on_bar_close(
                    timeframe,
                    ohlcv_bar["close"],
                    ohlcv_bar["high"],
                    ohlcv_bar["low"],
                    ohlcv_bar.get("timestamp", 0) or period_start,
                )
                _mark("price_levels.on_bar_close", _t0)
                for name, value in breakout_indicators.items():
                    self._set(name, value)

        # Actualizar indicadores OHLCV y VWAP desde los datos del periodo.
        # Necesario en modo backtest vectorizado donde process_trade() no se llama.
        if need_ohlcv or need_vwap:
            _t0 = time.perf_counter()
            close = data.get("close")
            if close is not None and close > 0:
                if need_ohlcv:
                    self._set("ohlcv_close", close)
                    self._set(f"ohlcv_{timeframe}_close", close)
                    if data.get("open"):
                        self._set(f"ohlcv_{timeframe}_open", data["open"])
                    if data.get("high"):
                        self._set(f"ohlcv_{timeframe}_high", data["high"])
                    if data.get("low"):
                        self._set(f"ohlcv_{timeframe}_low", data["low"])

                vwap = data.get("vwap", 0.0)
                if need_vwap and vwap > 0:
                    self._set("vwap_session", vwap)
                    self._set(f"vwap_{timeframe}", vwap)
                    self._set("price_above_vwap_session", close > vwap)
                    self._set("vwap_session_position", "ABOVE" if close > vwap else "BELOW")
            _mark("publish_ohlcv_vwap", _t0)

        total_ms = sum(prof.values())
        if total_ms >= 10.0:
            details = ", ".join(f"{name}={ms:.2f}ms" for name, ms in sorted(prof.items(), key=lambda x: x[1], reverse=True))
            period_profile_logger.info(
                "[GENERAL-PERIOD-PROFILE] tf=%s start=%.0f total=%.2fms | %s",
                timeframe,
                period_start,
                total_ms,
                details,
            )

    async def _run_daily_close_followups(self, data: dict, period_start: float) -> None:
        """Ejecuta follow-ups async del cierre diario fuera del hot path."""
        await self.vwap_multiperiod.update_daily(self._rest)
        for name, value in self.vwap_multiperiod.get_indicators().items():
            self._set(name, value)

        volume = data.get("volume") or (
            data.get("buy_volume", 0.0) + data.get("sell_volume", 0.0)
        )
        if data.get("close") and data.get("high") and data.get("low") and volume > 0:
            kline = {
                "open": data.get("open", data["close"]),
                "high": data["high"],
                "low": data["low"],
                "close": data["close"],
                "volume": volume,
            }
            self.vwap.on_daily_close(kline)
            for name, value in self.vwap.get_indicators().items():
                self._set(name, value)

            if self._db:
                await self._db.save_vwap_kline({
                    "timestamp_ms": int(period_start),
                    **kline,
                })

        await self._load_vp_klines_1h()
        await self._refresh_vp_klines_1d()
        for name, value in self.volume_profile.get_indicators().items():
            self._set(name, value)

    async def _refresh_vp_klines_1d(self) -> None:
        """Refresca VP 6M/1Y al cierre diario con klines 1D CERRADAS (#270 audit:
        mismo cadencia que el motor Nautilus; antes sólo se cargaban al arrancar)."""
        try:
            raw = await self._rest.get_klines(interval="1d", limit=366)
            klines = self._parse_klines(raw)[:-1]  # sin la vela del día en formación
            if klines:
                self.volume_profile.update_from_klines_1d(klines)
        except Exception as exc:
            self.logger.warning("Error al refrescar VP 6M/1Y: %s", exc)

    async def reset_daily(self) -> None:
        """Reinicia indicadores de sesión."""
        _daily_log = self.logger.debug if self._backtest_mode else self.logger.info
        _daily_log("Reset diario GeneralModule")
        # VWAP sesión se reinicia automáticamente en update_trade por fecha

    async def _on_oi_update(self, oi_data: dict) -> None:
        """Callback de OITracker."""
        for name, value in oi_data.items():
            self._set(name, value)
        self.bar_stats.update_oi(oi_data.get("oi_current", 0.0))
        if self._on_update:
            await self._on_update({"source": "oi", "indicators": oi_data})

    async def _on_net_update(self, net_data: dict) -> None:
        """Callback de NetPositionTracker."""
        for name, value in net_data.items():
            self._set(name, value)
        # Freshness: el poller corre cada 5min; sin este touch, condiciones
        # `net_*` quedan stale permanentes y fallan silenciosamente.
        if self._signal_engine is not None:
            ts_ms = net_data.get("timestamp")
            if ts_ms is None:
                # B6 fix: pin to the last processed trade's sim-time
                # (`_last_trade_ts_s`, seconds -> ms) instead of wall-clock
                # `time.time()`. This is VALUE-affecting: it feeds
                # `touch_source()`'s freshness timestamp for the
                # `top_traders` source, which staleness-gates `net_*`
                # conditions. `_last_trade_ts_s` is set from real trade
                # timestamps in BOTH backtest (sim-time replay) and live
                # (Binance WS) — using wall-clock here in backtest would
                # touch freshness at the WALL time the backtest happens to
                # run, not the sim-time being replayed (CLAUDE.md Fidelity:
                # single source of time = sim-time of the exchange).
                if self._last_trade_ts_s == 0:
                    # Cold-start guard: the REST net-positions poller can
                    # land BEFORE the first trade is processed (no sim-time
                    # established yet). Calling touch_source() with epoch-0
                    # here would register "top_traders" as MAXIMALLY stale
                    # (worse than skipping the touch entirely) — the source
                    # gets a correct touch on the very next poll cycle once
                    # _last_trade_ts_s is valid, so skipping is safe.
                    self.logger.debug(
                        "[NET-POSITIONS] cold-start: skipping touch_source "
                        "'top_traders' — no sim-time yet (_last_trade_ts_s == 0)"
                    )
                    ts_ms = None
                else:
                    ts_ms = self._last_trade_ts_s * 1000
            if ts_ms is not None:
                self._signal_engine.touch_source("top_traders", ts_ms)
        if self._on_update:
            await self._on_update({"source": "net_positions", "indicators": net_data})

    def get_metadata(self) -> dict[str, dict]:
        return {
            # Funding
            "funding_rate_current": {"type": "float", "desc": "Funding rate (%)"},
            # VWAP sesión
            "vwap_session": {"type": "float", "desc": "VWAP sesión intradiaria"},
            "vwap_session_position": {"type": "str", "desc": "ABOVE/BELOW VWAP sesión"},
            "vwap_session_1sd_upper": {"type": "float", "desc": "VWAP sesión +1σ"},
            "vwap_session_1sd_lower": {"type": "float", "desc": "VWAP sesión -1σ"},
            "vwap_session_2sd_upper": {"type": "float", "desc": "VWAP sesión +2σ"},
            "vwap_session_2sd_lower": {"type": "float", "desc": "VWAP sesión -2σ"},
            # VWAP multiperiodo
            "vwap_weekly": {"type": "float", "desc": "VWAP semanal (trade-based)"},
            "vwap_weekly_position": {"type": "str", "desc": "ABOVE/BELOW VWAP semanal"},
            "vwap_monthly": {"type": "float", "desc": "VWAP mensual (trade-based)"},
            "vwap_monthly_position": {"type": "str", "desc": "ABOVE/BELOW VWAP mensual"},
            "vwap_semiannual": {"type": "float", "desc": "VWAP semestral (kline 1D)"},
            "vwap_semiannual_position": {"type": "str", "desc": "ABOVE/BELOW VWAP semestral"},
            "vwap_annual": {"type": "float", "desc": "VWAP anual (kline 1D)"},
            "vwap_annual_position": {"type": "str", "desc": "ABOVE/BELOW VWAP anual"},
            # VWAP legacy (klines 1D)
            "vwap_1m": {"type": "float", "desc": "VWAP rolling 30 días"},
            "vwap_6m": {"type": "float", "desc": "VWAP rolling 180 días"},
            "vwap_1y": {"type": "float", "desc": "VWAP rolling 365 días"},
            # Open Interest
            "oi_current": {"type": "float", "desc": "Open Interest actual (BTC)"},
            "oi_trend_1h": {"type": "str", "desc": "Tendencia OI 1h: rising/falling/flat"},
            "oi_trend_4h": {"type": "str", "desc": "Tendencia OI 4h: rising/falling/flat"},
            "oi_change_1h_pct": {"type": "float", "desc": "Cambio OI % últimas 1h"},
            "oi_change_4h_pct": {"type": "float", "desc": "Cambio OI % últimas 4h"},
            "oi_change_day_pct": {"type": "float", "desc": "Cambio OI % últimas 24h"},
            "oi_high_24h": {"type": "float", "desc": "OI máximo 24h"},
            "oi_low_24h": {"type": "float", "desc": "OI mínimo 24h"},
            "oi_percentile_24h": {"type": "float", "desc": "Percentil OI 24h (0-100)"},
            "oi_percentile_week": {"type": "float", "desc": "Percentil OI 7d (0-100)"},
            "oi_divergence": {"type": "dict", "desc": "Divergencia OI vs Precio"},
            "oi_flush": {"type": "dict", "desc": "Detección de flush/liquidación"},
            # Net Positions (Top Trader Long/Short Ratio)
            "net_ls_ratio": {"type": "float", "desc": "Ratio L/S Top Traders"},
            "net_long_pct": {"type": "float", "desc": "Porcentaje Long Top Traders"},
            "net_short_pct": {"type": "float", "desc": "Porcentaje Short Top Traders"},
            "net_trend_1h": {"type": "str", "desc": "Tendencia Net Positions 1h"},
            "net_trend_4h": {"type": "str", "desc": "Tendencia Net Positions 4h"},
            "net_percentile_7d": {"type": "float", "desc": "Percentil Net Positions 7d"},
            "net_divergence": {"type": "dict", "desc": "Divergencia Net Positions vs Precio"},
            # Volume Profile — Trade-based (4h, 1D, 1W)
            "vpoc_4h": {"type": "float", "desc": "VPOC últimas 4h"},
            "vah_4h": {"type": "float", "desc": "VAH últimas 4h"},
            "val_4h": {"type": "float", "desc": "VAL últimas 4h"},
            "vpoc_4h_position": {"type": "str", "desc": "Precio vs VPOC 4h"},
            "vpoc_4h_tap": {"type": "bool", "desc": "Precio tocó VPOC 4h recientemente"},
            "vpoc_1D": {"type": "float", "desc": "VPOC diario"},
            "vah_1D": {"type": "float", "desc": "VAH diario"},
            "val_1D": {"type": "float", "desc": "VAL diario"},
            "vpoc_1D_position": {"type": "str", "desc": "Precio vs VPOC 1D"},
            "vpoc_1D_tap": {"type": "bool", "desc": "Precio tocó VPOC 1D recientemente"},
            "vpoc_1W": {"type": "float", "desc": "VPOC semanal"},
            "vah_1W": {"type": "float", "desc": "VAH semanal"},
            "val_1W": {"type": "float", "desc": "VAL semanal"},
            "vpoc_1W_position": {"type": "str", "desc": "Precio vs VPOC 1W"},
            "vpoc_1W_tap": {"type": "bool", "desc": "Precio tocó VPOC 1W recientemente"},
            # Volume Profile — Kline-based (1M, 6M, 1Y)
            "vpoc_1M": {"type": "float", "desc": "VPOC mensual (klines 1h)"},
            "vah_1M": {"type": "float", "desc": "VAH mensual"},
            "val_1M": {"type": "float", "desc": "VAL mensual"},
            "vpoc_1M_position": {"type": "str", "desc": "Precio vs VPOC 1M"},
            "vpoc_1M_tap": {"type": "bool", "desc": "Precio tocó VPOC 1M recientemente"},
            "vpoc_6M": {"type": "float", "desc": "VPOC semestral (klines 1D)"},
            "vah_6M": {"type": "float", "desc": "VAH semestral"},
            "val_6M": {"type": "float", "desc": "VAL semestral"},
            "vpoc_6M_position": {"type": "str", "desc": "Precio vs VPOC 6M"},
            "vpoc_6M_tap": {"type": "bool", "desc": "Precio tocó VPOC 6M recientemente"},
            "vpoc_1Y": {"type": "float", "desc": "VPOC anual (klines 1D)"},
            "vah_1Y": {"type": "float", "desc": "VAH anual"},
            "val_1Y": {"type": "float", "desc": "VAL anual"},
            "vpoc_1Y_position": {"type": "str", "desc": "Precio vs VPOC 1Y"},
            "vpoc_1Y_tap": {"type": "bool", "desc": "Precio tocó VPOC 1Y recientemente"},
            # Naked VPOCs
            "naked_vpocs_daily": {"type": "list", "desc": "VPOCs diarios no tocados"},
            "naked_vpocs_weekly": {"type": "list", "desc": "VPOCs semanales no tocados"},
            "naked_vpocs_monthly": {"type": "list", "desc": "VPOCs mensuales no tocados"},
            "naked_vpoc_daily_tap": {"type": "bool", "desc": "Precio tocó algún naked VPOC daily"},
            "naked_vpoc_weekly_tap": {"type": "bool", "desc": "Precio tocó algún naked VPOC weekly"},
            "naked_vpoc_monthly_tap": {"type": "bool", "desc": "Precio tocó algún naked VPOC monthly"},
            "naked_vpoc_nearest": {"type": "dict", "desc": "Naked VPOC más cercano al precio"},

            # Volume Analyzer (por TF — 5m como ejemplo, el resto dinámico)
            "volume_5m": {"type": "float", "desc": "Volumen última barra 5m (BTC)"},
            "volume_5m_avg": {"type": "float", "desc": "Volumen promedio rolling 5m"},
            "volume_5m_zscore": {"type": "float", "desc": "Z-score volumen 5m"},
            "volume_5m_percentile": {"type": "int", "desc": "Percentil volumen 5m (0-100)"},
            "volume_5m_unusual": {"type": "bool", "desc": "Volumen inusual 5m (z>2 o p99)"},
            "volume_5m_increasing": {"type": "str", "desc": "Tendencia volumen 5m: SURGE/RISING/NORMAL/DECLINING/DRY"},
            "volume_5m_regime": {"type": "str", "desc": "Régimen volumen 5m: EXPLOSIVE/HIGH/NORMAL/LOW/DEAD"},
            "volume_5m_atr": {"type": "float", "desc": "ATR de volumen 5m"},
            # Trade Activity (por TF — 5m como ejemplo, el resto dinámico)
            "trades_5m": {"type": "int", "desc": "Trades última barra 5m"},
            "trades_5m_avg": {"type": "float", "desc": "Trades promedio rolling 5m"},
            "trades_5m_zscore": {"type": "float", "desc": "Z-score trades 5m"},
            "trades_5m_percentile": {"type": "int", "desc": "Percentil trades 5m (0-100)"},
            "trades_5m_unusual": {"type": "bool", "desc": "Trades inusual 5m"},
            "trades_5m_increasing": {"type": "str", "desc": "Tendencia trades 5m"},
            "trades_5m_regime": {"type": "str", "desc": "Régimen trades 5m: FRENZY/ACTIVE/NORMAL/QUIET/DEAD"},
            "trades_5m_vol_divergence": {"type": "str", "desc": "Divergencia vol/trades 5m: WHALE/RETAIL/NEUTRAL"},

            # Price Levels (previous period high/low — referencia breakout)
            "price_prev_high_daily": {"type": "float", "desc": "Máximo daily anterior"},
            "price_prev_low_daily": {"type": "float", "desc": "Mínimo daily anterior"},
            "price_prev_high_weekly": {"type": "float", "desc": "Máximo weekly anterior"},
            "price_prev_low_weekly": {"type": "float", "desc": "Mínimo weekly anterior"},
            "price_prev_high_monthly": {"type": "float", "desc": "Máximo monthly anterior"},
            "price_prev_low_monthly": {"type": "float", "desc": "Mínimo monthly anterior"},
            "price_prev_high_quarterly": {"type": "float", "desc": "Máximo quarterly anterior"},
            "price_prev_low_quarterly": {"type": "float", "desc": "Mínimo quarterly anterior"},
            "price_prev_high_semiannual": {"type": "float", "desc": "Máximo semiannual anterior"},
            "price_prev_low_semiannual": {"type": "float", "desc": "Mínimo semiannual anterior"},
            "price_prev_high_annual": {"type": "float", "desc": "Máximo annual anterior"},
            "price_prev_low_annual": {"type": "float", "desc": "Mínimo annual anterior"},

            # Price Level Tap (bool — activo dentro de cooldown 300s)
            "price_high_daily_tap": {"type": "bool", "desc": "Precio tocó máximo daily anterior"},
            "price_low_daily_tap": {"type": "bool", "desc": "Precio tocó mínimo daily anterior"},
            "price_high_weekly_tap": {"type": "bool", "desc": "Precio tocó máximo weekly anterior"},
            "price_low_weekly_tap": {"type": "bool", "desc": "Precio tocó mínimo weekly anterior"},
            "price_high_monthly_tap": {"type": "bool", "desc": "Precio tocó máximo monthly anterior"},
            "price_low_monthly_tap": {"type": "bool", "desc": "Precio tocó mínimo monthly anterior"},
            "price_high_quarterly_tap": {"type": "bool", "desc": "Precio tocó máximo quarterly anterior"},
            "price_low_quarterly_tap": {"type": "bool", "desc": "Precio tocó mínimo quarterly anterior"},
            "price_high_semiannual_tap": {"type": "bool", "desc": "Precio tocó máximo semiannual anterior"},
            "price_low_semiannual_tap": {"type": "bool", "desc": "Precio tocó mínimo semiannual anterior"},
            "price_high_annual_tap": {"type": "bool", "desc": "Precio tocó máximo annual anterior"},
            "price_low_annual_tap": {"type": "bool", "desc": "Precio tocó mínimo annual anterior"},

            # Price Level Breakout (bool — confirmado con barra siguiente)
            "price_high_daily_breakout": {"type": "bool", "desc": "Breakout confirmado sobre máximo daily anterior"},
            "price_low_daily_breakout": {"type": "bool", "desc": "Breakout confirmado bajo mínimo daily anterior"},
            "price_high_weekly_breakout": {"type": "bool", "desc": "Breakout confirmado sobre máximo weekly anterior"},
            "price_low_weekly_breakout": {"type": "bool", "desc": "Breakout confirmado bajo mínimo weekly anterior"},
            "price_high_monthly_breakout": {"type": "bool", "desc": "Breakout confirmado sobre máximo monthly anterior"},
            "price_low_monthly_breakout": {"type": "bool", "desc": "Breakout confirmado bajo mínimo monthly anterior"},
            "price_high_quarterly_breakout": {"type": "bool", "desc": "Breakout confirmado sobre máximo quarterly anterior"},
            "price_low_quarterly_breakout": {"type": "bool", "desc": "Breakout confirmado bajo mínimo quarterly anterior"},
            "price_high_semiannual_breakout": {"type": "bool", "desc": "Breakout confirmado sobre máximo semiannual anterior"},
            "price_low_semiannual_breakout": {"type": "bool", "desc": "Breakout confirmado bajo mínimo semiannual anterior"},
            "price_high_annual_breakout": {"type": "bool", "desc": "Breakout confirmado sobre máximo annual anterior"},
            "price_low_annual_breakout": {"type": "bool", "desc": "Breakout confirmado bajo mínimo annual anterior"},

            # Price Level False Breakout (bool — rechazado con barra siguiente)
            "price_high_daily_breakout_false": {"type": "bool", "desc": "False breakout máximo daily anterior"},
            "price_low_daily_breakout_false": {"type": "bool", "desc": "False breakout mínimo daily anterior"},
            "price_high_weekly_breakout_false": {"type": "bool", "desc": "False breakout máximo weekly anterior"},
            "price_low_weekly_breakout_false": {"type": "bool", "desc": "False breakout mínimo weekly anterior"},
            "price_high_monthly_breakout_false": {"type": "bool", "desc": "False breakout máximo monthly anterior"},
            "price_low_monthly_breakout_false": {"type": "bool", "desc": "False breakout mínimo monthly anterior"},
            "price_high_quarterly_breakout_false": {"type": "bool", "desc": "False breakout máximo quarterly anterior"},
            "price_low_quarterly_breakout_false": {"type": "bool", "desc": "False breakout mínimo quarterly anterior"},
            "price_high_semiannual_breakout_false": {"type": "bool", "desc": "False breakout máximo semiannual anterior"},
            "price_low_semiannual_breakout_false": {"type": "bool", "desc": "False breakout mínimo semiannual anterior"},
            "price_high_annual_breakout_false": {"type": "bool", "desc": "False breakout máximo annual anterior"},
            "price_low_annual_breakout_false": {"type": "bool", "desc": "False breakout mínimo annual anterior"},
        }

    async def stop(self) -> None:
        """Detiene todos los polling tasks."""
        for task in self._tasks:
            if not task.done():
                task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
