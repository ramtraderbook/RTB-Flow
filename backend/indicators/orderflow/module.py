"""OrderFlowModule — Módulo 3.1 Order Flow."""
from __future__ import annotations
import asyncio
import logging
import os
import time
from typing import Any, TYPE_CHECKING

from backend.config import TIMEFRAMES, DELTA_ACCUM_BARS_BY_TF
from backend.indicators.base import BaseIndicatorModule
from backend.indicators.orderflow.cvd import CVD_HISTORY_BARS

if TYPE_CHECKING:
    from backend.binance.rest_client import BinanceRESTClient
from backend.indicators.orderflow.delta import DeltaCalculator
from backend.indicators.orderflow.cvd import CVDCalculator, CONFLUENCE_TFS, divergence_confluence
from backend.indicators.orderflow.flow_confluence import flow_confluence_score
from backend.indicators.orderflow.imbalance import ImbalanceCalculator
from backend.indicators.orderflow.absorption import AbsorptionDetector
from backend.indicators.orderflow.aggressive import AggressiveOrderTracker
from backend.indicators.orderflow.liquidations import LiquidationTracker
from backend.indicators.orderflow.trapped import TrappedTraderDetector
from backend.indicators.orderflow.oi_signals import OISignalDetector
from backend.indicators.orderflow.sweep import SweepDetector
from backend.indicators.orderflow.footprint import FootprintCalculator
from backend.indicators.orderflow.level_rejection import LevelRejectionCalculator

FOOTPRINT_LIVE_TFS = ("1h", "4h", "1D")
FOOTPRINT_LIVE_PUBLISH_THROTTLE_S = 0.25
TRADE_PUBLISH_THROTTLE_S = 0.25
period_profile_logger = logging.getLogger("indicators.orderflow.period_profile")


class OrderFlowModule(BaseIndicatorModule):
    """Módulo 3.1 — Order Flow: delta, CVD, imbalance, absorción, etc."""

    def __init__(self, registry: Any, config: Any = None) -> None:
        super().__init__("orderflow")
        self.registry = registry
        self.config = config

        # Sub-calculadores
        self.delta = DeltaCalculator()
        self.cvd = CVDCalculator()
        self.imbalance = ImbalanceCalculator()
        self.absorption = AbsorptionDetector()
        self.aggressive = AggressiveOrderTracker()
        self.liquidations = LiquidationTracker()
        self.trapped = TrappedTraderDetector()
        self.oi_signals = OISignalDetector()
        self.sweep = SweepDetector()
        self.footprint = FootprintCalculator()
        self.level_rejection = LevelRejectionCalculator()

        # Estado del último trade (timestamp y precio del exchange, no time.time())
        self._last_trade_ts_s: float = 0.0
        self._last_trade_price: float = 0.0
        # Reloj de referencia para el throttle de publicación.
        # En LIVE: time.monotonic() (wall-clock).
        # En BACKTEST: trade["timestamp"]/1000 (sim-time). Esto garantiza
        # determinismo (mismas decisiones de throttle para los mismos datos
        # independiente de la velocidad de la máquina) Y fidelity (en live
        # wall ≡ sim, así que el comportamiento es idéntico).
        self._last_trade_publish_ref: float = 0.0
        self._backtest_mode: bool = False

        # Callback para alertas P1
        self._on_alert: Any | None = None
        self._footprint_live_last_publish_trade_ts: dict[str, float] = {tf: 0.0 for tf in FOOTPRINT_LIVE_TFS}
        self._runtime_loop: asyncio.AbstractEventLoop | None = None
        self._fast_required_indicators: set[str] | None = None

        # ── [MODULE31-TIMING] instrumentación per-sub-calculador ──────────
        # Mide tiempo en process_trade_sync. Activado por RTB_ORDERFLOW_TIMING_INFO=1
        # para profiling de backtests sin recompilar.
        _TIMING_CALCS = [
            "delta", "cvd", "imbalance", "absorption", "trapped",
            "footprint", "aggressive", "sweep", "level_rejection",
            "update_delta_current", "update_realtime",
        ]
        self._m31_sum_ms: dict[str, float] = {k: 0.0 for k in _TIMING_CALCS}
        self._m31_cycles: int = 0
        self._m31_log_interval: int = 60
        self._timing_log_force_info: bool = bool(os.environ.get("RTB_ORDERFLOW_TIMING_INFO"))

    def set_alert_callback(self, callback: Any) -> None:
        """Registra callback para alertas P1 inmediatas."""
        self._on_alert = callback

    def set_runtime_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Registra el loop principal para despachar alertas desde threads."""
        self._runtime_loop = loop

    def get_metadata(self) -> dict[str, dict]:
        """Metadata de indicadores disponibles."""
        return {
            "delta": {"type": "float", "description": "Delta por timeframe"},
            "cvd": {"type": "float", "description": "Cumulative Volume Delta"},
            "absorption": {"type": "bool", "description": "Detección de absorción"},
            "aggressive": {"type": "dict", "description": "Órdenes agresivas"},
            "liquidations": {"type": "dict", "description": "Liquidaciones"},
            "trapped": {"type": "dict", "description": "Traders atrapados"},
            "oi_signals": {"type": "dict", "description": "Señales OI"},
            "sweep": {"type": "dict", "description": "Sweeps detectados"},
            "footprint": {"type": "dict", "description": "Footprint por barra (vivo + cerrado)"},
            "level_rejection": {"type": "dict", "description": "Rechazo de precio en niveles clave"},
        }

    async def initialize(self, rest_client: "BinanceRESTClient | None" = None) -> None:
        """Inicializa el módulo y pre-carga historial de delta, CVD y absorción desde klines REST.

        Args:
            rest_client: Cliente REST de Binance. Si se provee, se hace seed
                         histórico de DeltaCalculator, CVDCalculator y AbsorptionDetector
                         para que estén disponibles desde el arranque.
        """
        self.logger.info("OrderFlowModule inicializado")
        # Registrar indicadores iniciales vacíos
        self._update_all_realtime_indicators()

        # Seed histórico si tenemos REST client
        if rest_client is not None:
            await self._seed_delta_from_klines(rest_client)
            await self._seed_cvd_from_klines(rest_client)
            await self._seed_absorption_from_klines(rest_client)
            await self._seed_footprint_from_klines(rest_client)

    async def _set_backtest_timing_window(self) -> None:
        """Hook interno — agrandar ventana de timing en backtest para mejor avg."""
        if self._timing_log_force_info:
            self._m31_log_interval = 50_000

    async def initialize_for_backtest(
        self, has_liquidation_data: bool = False
    ) -> None:
        """Inicialización para backtest — igual que initialize() pero sin logging de polling.

        En modo vectorizado (precise/fast), process_trade() nunca se llama, por lo que
        indicadores que requieren datos tick-a-tick (absorption cluster, sweep, burst)
        nunca se actualizan. Se inicializan como None para que el TriggerEvaluator
        los trate como "no computables" (modo permisivo en backtest).

        Las liquidaciones son distintas: si `has_liquidation_data=True`, el replay
        inyectará eventos via process_liquidation() y los indicadores liq_* se
        computarán normalmente. Solo se ponen a None si no hay datos de liquidaciones.

        Args:
            has_liquidation_data: True si el DataLoader encontró archivos de
                liquidaciones grabados por LiquidationRecorder para el rango
                del backtest. Determina si liq_* quedan None o se dejan computar.
        """
        self.logger.info(
            "OrderFlowModule inicializado para backtest (has_liquidation_data=%s)",
            has_liquidation_data,
        )
        self._backtest_vectorized = True
        self._backtest_has_liquidations = has_liquidation_data
        self._backtest_mode = True
        await self._set_backtest_timing_window()
        self._update_all_realtime_indicators()

        # Indicadores que requieren process_trade() (tick-a-tick):
        # siempre None en backtest vectorizado.
        self._set("sweep_detected", None)
        self._set("aggressive_burst_detected", None)
        for tf in TIMEFRAMES:
            self._set(f"absorption_sell_cluster_{tf}", None, timeframe=tf)
            self._set(f"absorption_buy_cluster_{tf}", None, timeframe=tf)

        # Indicadores de liquidaciones: solo None si NO hay datos grabados.
        # Si hay datos, process_liquidation() los actualizará durante el replay.
        if not has_liquidation_data:
            for tf in TIMEFRAMES:
                for key in (
                    f"liq_long_volume_{tf}",
                    f"liq_short_volume_{tf}",
                    f"liq_total_volume_{tf}",
                    f"liq_long_count_{tf}",
                    f"liq_short_count_{tf}",
                    f"liq_total_count_{tf}",
                    f"liq_long_value_usd_{tf}",
                    f"liq_short_value_usd_{tf}",
                    f"liq_total_value_usd_{tf}",
                    f"liq_imbalance_pct_{tf}",
                    f"liq_readiness_{tf}",
                    f"liq_confidence_score_{tf}",
                    f"liq_raw_dominant_{tf}",
                    f"liq_raw_signal_{tf}",
                    f"liq_raw_context_{tf}",
                    f"liq_dominant_{tf}",
                    f"liq_signal_{tf}",
                    f"liq_severity_{tf}",
                    f"liq_context_{tf}",
                    f"liq_price_direction_{tf}",
                    f"liq_bar_range_pct_{tf}",
                    f"liq_events_per_min_{tf}",
                    f"liq_above_avg_{tf}",
                    f"liq_history_bars_{tf}",
                    f"liq_window_label_{tf}",
                    f"liq_percentile_ready_{tf}",
                    f"liq_value_percentile_{tf}",
                    f"liq_count_percentile_{tf}",
                ):
                    self._set(key, None)
            self._set("liq_cascade_active", None)
            self._set("liq_cascade_direction", None)
            self._set("liq_cascade_volume", None)
            self._set("liq_cascade_count", None)
            self._set("liq_recent_list", [])

    def configure_fast_backtest(self, required_indicators: set[str] | None = None) -> None:
        """Activa fast-path selectivo para backtest fast.

        Si `required_indicators` se provee, solo se publican familias realmente
        referenciadas por las estrategias cargadas (más dependencias internas del
        market mode añadidas por SignalEngine).
        """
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

    async def process_trade(self, trade: dict) -> None:
        """Cada trade del aggTrade stream."""
        self.process_trade_sync(trade)

    def process_trade_sync(self, trade: dict) -> None:
        """Versión síncrona de process_trade para el scheduler."""
        if self._timing_log_force_info:
            self._process_trade_sync_timed(trade)
            return

        self.delta.add_trade(trade)
        self.cvd.add_trade(trade)
        self.imbalance.add_trade(trade)
        self.absorption.add_trade(trade)
        self.trapped.add_trade(trade)
        self.footprint.add_trade(trade)

        # Aggressive order tracking (solo si supera el threshold)
        self.aggressive.add_trade(trade)

        # Sweep detection (retorna sweep si detecta)
        sweep = self.sweep.add_trade(trade)
        if sweep and self._on_alert:
            self._dispatch_alert_sync({
                "type": "orderflow_sweep",
                "data": sweep,
            })

        # Level rejection — acumula micro-delta si hay ventana activa
        self.level_rejection.add_trade(trade)

        # Guardar estado del trade para _update_realtime_indicators()
        # Usar timestamp del exchange (correcto en backtest, no usa time.time())
        ts_ms = float(trade.get("timestamp", 0) or 0.0)
        self._last_trade_ts_s = ts_ms / 1000 if ts_ms else 0.0
        self._last_trade_price = float(trade.get("price", 0.0) or 0.0)

        # Publicar solo el delta corriente en la ruta caliente; el resto de
        # indicadores se refresca con throttle para no frenar el event loop.
        # En backtest, el throttle usa sim-time (timestamp del trade) para
        # garantizar determinismo independiente de la velocidad de la máquina.
        self._update_delta_current()
        now = self._last_trade_ts_s if self._backtest_mode else time.monotonic()
        if now - self._last_trade_publish_ref >= TRADE_PUBLISH_THROTTLE_S:
            self._last_trade_publish_ref = now
            self._update_realtime_indicators()

    def _process_trade_sync_timed(self, trade: dict) -> None:
        """Variante instrumentada de process_trade_sync. Mide cada sub-calc.

        Activada por RTB_ORDERFLOW_TIMING_INFO=1. NO modificar lógica:
        es un wrapper de medición que loguea acumulados periódicamente.
        """
        pc = time.perf_counter
        t0 = pc()
        self.delta.add_trade(trade); t1 = pc()
        self.cvd.add_trade(trade); t2 = pc()
        self.imbalance.add_trade(trade); t3 = pc()
        self.absorption.add_trade(trade); t4 = pc()
        self.trapped.add_trade(trade); t5 = pc()
        self.footprint.add_trade(trade); t6 = pc()
        self.aggressive.add_trade(trade); t7 = pc()
        sweep = self.sweep.add_trade(trade); t8 = pc()
        if sweep and self._on_alert:
            self._dispatch_alert_sync({"type": "orderflow_sweep", "data": sweep})
        self.level_rejection.add_trade(trade); t9 = pc()

        ts_ms = float(trade.get("timestamp", 0) or 0.0)
        self._last_trade_ts_s = ts_ms / 1000 if ts_ms else 0.0
        self._last_trade_price = float(trade.get("price", 0.0) or 0.0)

        self._update_delta_current(); t10 = pc()
        now = self._last_trade_ts_s if self._backtest_mode else time.monotonic()
        if now - self._last_trade_publish_ref >= TRADE_PUBLISH_THROTTLE_S:
            self._last_trade_publish_ref = now
            self._update_realtime_indicators()
        t11 = pc()

        ms = 1000.0
        s = self._m31_sum_ms
        s["delta"]           += (t1 - t0) * ms
        s["cvd"]             += (t2 - t1) * ms
        s["imbalance"]       += (t3 - t2) * ms
        s["absorption"]      += (t4 - t3) * ms
        s["trapped"]         += (t5 - t4) * ms
        s["footprint"]       += (t6 - t5) * ms
        s["aggressive"]      += (t7 - t6) * ms
        s["sweep"]           += (t8 - t7) * ms
        s["level_rejection"] += (t9 - t8) * ms
        s["update_delta_current"] += (t10 - t9) * ms
        s["update_realtime"] += (t11 - t10) * ms
        self._m31_cycles += 1
        if self._m31_cycles % self._m31_log_interval == 0:
            cycles = max(self._m31_cycles, 1)
            avg = {k: v / cycles for k, v in s.items()}
            total = sum(avg.values())
            all_sorted = sorted(avg.items(), key=lambda x: x[1], reverse=True)
            detail = " | ".join(f"{k}:{v*1000:.1f}us" for k, v in all_sorted)
            self.logger.info(
                "[MODULE31-TIMING] cycles=%d total=%.1fus/trade | %s",
                self._m31_cycles, total * 1000, detail,
            )
            # Reset window — el avg debe dividirse por cycles de ESTA ventana
            for k in s:
                s[k] = 0.0
            self._m31_cycles = 0

    def _dispatch_alert_sync(self, payload: dict[str, Any]) -> None:
        """Despacha una alerta async sobre el loop principal desde código sync."""
        if not self._on_alert or not self._runtime_loop or self._runtime_loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self._on_alert(payload), self._runtime_loop)

    async def process_liquidation(self, data: dict) -> None:
        """Cada liquidación del forceOrder stream."""
        self.liquidations.add_liquidation(data)

        # Verificar cascada
        cascade = self.liquidations.detect_cascade()
        if cascade["active"] and self._on_alert:
            await self._on_alert({
                "type": "orderflow_cascade",
                "data": cascade,
            })

        # Actualizar indicadores de liquidaciones
        liq_indicators = self.liquidations.get_all_indicators()
        for k, v in liq_indicators.items():
            self._set(k, v)

    async def on_period_close(self, timeframe: str, data: dict, period_start: float) -> None:
        """Al cerrar un periodo, calcular métricas finales."""
        self.on_period_close_sync(timeframe, data, period_start)

    def on_period_close_sync(self, timeframe: str, data: dict, period_start: float) -> None:
        """Versión síncrona del cierre de periodo para el scheduler."""
        prof: dict[str, float] = {}

        def _mark(name: str, t0: float) -> None:
            prof[name] = (time.perf_counter() - t0) * 1000.0

        # Extraer datos pre-calculados del data dict ANTES de close_period
        # (en backtest vectorizado, process_trade() nunca se llama, por lo que
        # los sub-calculadores tienen datos vacíos. Hay que inyectar los valores
        # reales antes de que close_period() registre sus entradas en el historial.)
        precomputed_delta = data.get("delta", 0.0)
        precomputed_buy = data.get("buy_volume", 0.0) or 0.0
        precomputed_sell = data.get("sell_volume", 0.0) or 0.0

        if getattr(self, "_backtest_vectorized", False) and precomputed_delta != 0.0:
            _t0 = time.perf_counter()
            # CVD: acumular delta de la barra antes de close_period
            # para que el historial registre el valor correcto (no 0.0)
            self.cvd._cvd[timeframe] += precomputed_delta
            close_price = float(data.get("close") or data.get("vwap") or 0.0)
            if close_price > 0:
                self.cvd._current_price = close_price

            # Absorption: inyectar volumen de la barra antes de close_period
            # para que compute absorción con datos reales (no 0.0)
            abs_buf = self.absorption._current[timeframe]
            abs_buf["buy_vol"] = precomputed_buy
            abs_buf["sell_vol"] = precomputed_sell
            abs_buf["open"] = float(data.get("open") or close_price)
            abs_buf["close"] = close_price
            abs_buf["initialized"] = True
            _mark("vectorized_prep", _t0)

        # Cerrar todos los sub-calculadores
        _t0 = time.perf_counter()
        delta_bar = self.delta.close_period(timeframe, period_start)
        _mark("delta.close_period", _t0)
        _t0 = time.perf_counter()
        self.cvd.close_period(timeframe, period_start)
        _mark("cvd.close_period", _t0)
        _t0 = time.perf_counter()
        self.imbalance.close_period(timeframe)
        _mark("imbalance.close_period", _t0)
        _t0 = time.perf_counter()
        absorption_bar = self.absorption.close_period(timeframe)
        _mark("absorption.close_period", _t0)
        _t0 = time.perf_counter()
        self.liquidations.close_period(timeframe, data)
        _mark("liquidations.close_period", _t0)
        _t0 = time.perf_counter()
        self.trapped.close_period(timeframe)
        _mark("trapped.close_period", _t0)
        _t0 = time.perf_counter()
        self.footprint.close_period(timeframe, period_start)
        _mark("footprint.close_period", _t0)
        if timeframe in FOOTPRINT_LIVE_TFS:
            _t0 = time.perf_counter()
            self._update_footprint_live_indicators(timeframe, force=True)
            _mark("footprint_live_update", _t0)

        # Guardar snapshots para percentiles — aggressive orders y sweep detector
        # Solo para TFs que tienen historial de snapshots (5m, 15m, 1h)
        if timeframe in ("5m", "15m", "1h"):
            _t0 = time.perf_counter()
            now_ts_s = self._last_trade_ts_s or None
            # D2(b) fix (ported from Nautilus AggressiveActor.on_bar, self-
            # exclusion, consistency with cvd/vpin percentile ranking): rank
            # THIS bar's own activity against the PRIOR history BEFORE
            # appending its own snapshot. snapshot_rolling_window() appends
            # this window's own counts and rebuilds the sorted cache that
            # get_percentile_stats() ranks against; calling it first (old
            # order) made a bar rank against a history set that already
            # contained an entry identical to itself, inflating the ranking
            # denominator by one slot. Get the indicator snapshot FIRST
            # (ranks vs prior-only history), THEN append/rebuild for future
            # bars' ranking — publish the freshly self-excluded values right
            # away so this bar-close moment reflects the correct percentile.
            agg_indicators = self.aggressive.get_all_indicators(now_ts_s=now_ts_s)
            for k, v in agg_indicators.items():
                self._set(k, v)
            self.aggressive.snapshot_rolling_window(timeframe, now_ts_s=now_ts_s)
            self.sweep.snapshot_window(timeframe, now_ts_s=now_ts_s)
            self.trapped.snapshot_window(timeframe, now_ts_s=now_ts_s)
            _mark("snapshot_windows", _t0)

        # En modo backtest VECTORIZADO, corregir delta_history con datos pre-calculados
        # (delta.close_period() registró 0.0 porque process_trade() nunca se llamó).
        # En modo TRADE-AWARE (_backtest_vectorized=False), process_trade_sync() ya
        # acumuló los datos reales — no sobrescribir con los precomputed del data dict.
        if (
            getattr(self, "_backtest_vectorized", False)
            and precomputed_delta != 0.0
            and self.delta._history[timeframe]
        ):
            self.delta._history[timeframe][-1] = {
                "timestamp": period_start,
                "delta": precomputed_delta,
                "buy_volume": precomputed_buy,
                "sell_volume": precomputed_sell,
                "total_volume": precomputed_buy + precomputed_sell,
            }
            delta_bar = self.delta._history[timeframe][-1]

        # OI signals
        _t0 = time.perf_counter()
        oi_results = self.oi_signals.on_period_close(
            timeframe, data,
            delta_bar["delta"],
            data.get("open", data.get("vwap", 0.0)),
            data.get("close", data.get("vwap", 0.0)),
        )
        _mark("oi_signals.on_period_close", _t0)

        # Actualizar todos los indicadores del periodo
        # (delta_accum_24bars_{tf} ya usa el historial corregido)
        close_price = data.get("close") or data.get("vwap") or 0.0
        _t0 = time.perf_counter()
        # period_start y TIMEFRAMES están en ms y segundos respectivamente.
        # El cierre avanza aunque no haya llegado otro trade.
        close_ts_s = (period_start + TIMEFRAMES[timeframe] * 1000) / 1000.0 if period_start else None
        self._update_period_indicators(timeframe, current_price=float(close_price), now_ts_s=close_ts_s)
        _mark("_update_period_indicators", _t0)

        # Actualizar niveles de referencia para level_rejection con los datos más frescos
        # Solo timeframes relevantes para scalping (1h y 4h)
        if timeframe in ("1h", "4h"):
            _t0 = time.perf_counter()
            self._update_level_rejection_levels(timeframe)
            _mark("_update_level_rejection_levels", _t0)

        # Verificar alertas P1
        if self._on_alert:
            _t0 = time.perf_counter()
            cluster = self.absorption.detect_cluster(timeframe)
            if cluster["buy_cluster"] or cluster["sell_cluster"]:
                direction = "BUY" if cluster["buy_cluster"] else "SELL"
                self._dispatch_alert_sync({
                    "type": "orderflow_absorption",
                    "data": {
                        "direction": direction,
                        "timeframe": timeframe,
                        "count": cluster["buy_count"] if direction == "BUY" else cluster["sell_count"],
                    },
                })

            squeeze = oi_results.get(f"oi_squeeze_{timeframe}", False)
            if squeeze and self._on_alert:
                self._dispatch_alert_sync({
                    "type": "orderflow_squeeze",
                    "data": {
                        "timeframe": timeframe,
                        "bars": oi_results.get(f"oi_squeeze_{timeframe}_bars", 0),
                    },
                })
            _mark("alert_checks", _t0)

        total_ms = sum(prof.values())
        if total_ms >= 10.0:
            details = ", ".join(f"{name}={ms:.2f}ms" for name, ms in sorted(prof.items(), key=lambda x: x[1], reverse=True)[:8])
            period_profile_logger.info(
                "[ORDERFLOW-PERIOD-PROFILE] tf=%s start=%.0f total=%.2fms | %s",
                timeframe,
                period_start,
                total_ms,
                details,
            )

    async def on_period_open(self, timeframe: str, period_start: float) -> None:
        """Abre explícitamente el footprint vivo del periodo siguiente."""
        self.footprint.open_period(timeframe, int(period_start))
        if timeframe in FOOTPRINT_LIVE_TFS:
            self._update_footprint_live_indicators(timeframe, force=True)

    async def reset_daily(self) -> None:
        self.delta.reset_daily()
        self.cvd.reset_daily()

    async def reset_weekly(self) -> None:
        """Resetea indicadores de ciclo semanal (CVD 1h)."""
        self.cvd.reset_weekly()

    async def reset_quarterly(self) -> None:
        """Resetea indicadores de ciclo largo (CVD 4h, 1D)."""
        self.cvd.reset_quarterly()

    def _update_delta_current(self) -> None:
        """Publica el delta en curso, que es el indicador más sensible al trade."""
        for tf in TIMEFRAMES:
            current = self.delta.get_current(tf)
            self._set(f"delta_current_{tf}", current["delta"], timeframe=tf)

    def _update_realtime_indicators(self) -> None:
        """Actualiza indicadores que cambian con cada trade."""
        # Imbalance live (barra en curso)
        for tf in TIMEFRAMES:
            imb_live = self.imbalance.get_current_indicators(tf)
            for k, v in imb_live.items():
                self._set(k, v, timeframe=tf)

        # Absorción live (barra en curso)
        for tf in TIMEFRAMES:
            abs_live = self.absorption.get_current_absorption(tf)
            for k, v in abs_live.items():
                self._set(k, v, timeframe=tf)

        # Footprint VPOC live (barra en curso)
        for tf in TIMEFRAMES:
            fp_live = self.footprint.get_current_vpoc(tf)
            for k, v in fp_live.items():
                self._set(k, v, timeframe=tf)

        for tf in FOOTPRINT_LIVE_TFS:
            self._update_footprint_live_indicators(tf)

        # Expirar cascadas también cuando avanzan trades sin liquidaciones.
        # Sin feed de liquidaciones en backtest se conserva el contrato None.
        if self.liquidations._last_event_ts_s and self._last_trade_ts_s:
            cascade = self.liquidations.detect_cascade(self._last_trade_ts_s)
            for name in ("active", "direction", "volume", "count"):
                self._set(f"liq_cascade_{name}", cascade[name])

        # Sweep (usa timestamp del exchange para sweep_detected activo/expirado)
        now_ts_ms = self._last_trade_ts_s * 1000 if self._last_trade_ts_s > 0 else None
        sweep_indicators = self.sweep.get_all_indicators(now_ts_ms=now_ts_ms)
        for k, v in sweep_indicators.items():
            self._set(k, v)

        # Aggressive orders (usa timestamp del exchange para ventanas rolling y burst)
        agg_indicators = self.aggressive.get_all_indicators(now_ts_s=self._last_trade_ts_s or None)
        for k, v in agg_indicators.items():
            self._set(k, v)

        # Level rejection — evalúa ventana activa con timestamp del exchange
        if self._last_trade_price > 0 and self._last_trade_ts_s > 0:
            passive_abs = bool(self.registry.get("depth", "passive_absorption_active") or False)
            self.level_rejection.update(
                self._last_trade_price,
                self._last_trade_ts_s,
                passive_abs,
            )
            self._publish_level_rejection_indicators(self.level_rejection.get_indicators())

    def _publish_level_rejection_indicators(self, indicators: dict[str, object]) -> None:
        for k, v in indicators.items():
            self._set(k, v)
            for tf in TIMEFRAMES:
                self._set(f"{k}_{tf}", v, timeframe=tf)

    def _update_level_rejection_levels(self, timeframe: str) -> None:
        """Construye y actualiza los niveles de referencia del LevelRejectionCalculator.

        Llamar después de _update_period_indicators() para que los naked VPOCs
        ya estén publicados en el registry.

        Args:
            timeframe: timeframe que acaba de cerrar ("1h" o "4h").
        """
        fp = self.footprint.get_all_indicators(timeframe)
        levels: list[dict] = []

        for level_type, key in (
            ("VPOC", f"footprint_vpoc_{timeframe}"),
            ("VAH", f"footprint_vah_{timeframe}"),
            ("VAL", f"footprint_val_{timeframe}"),
        ):
            price = fp.get(key, 0.0)
            if price and price > 0:
                levels.append({"price": float(price), "type": level_type})

        # Naked VPOCs publicados en el registry por _update_period_indicators()
        for side in ("above", "below"):
            price = self.registry.get("orderflow", f"naked_vpoc_nearest_{side}_{timeframe}")
            if price and price > 0:
                levels.append({"price": float(price), "type": "NAKED_VPOC"})

        if levels:
            self.level_rejection.set_reference_levels(levels)

        # VWAP de sesión — leído del registry del módulo general (publicado en cada trade)
        vwap = self.registry.get("general", "vwap_session")
        if vwap and vwap > 0:
            self.level_rejection.set_vwap(float(vwap))

    def _update_period_indicators(self, timeframe: str, current_price: float = 0.0,
                                  now_ts_s: float | None = None) -> None:
        """Actualiza indicadores al cerrar un periodo."""
        need_delta = self._needs_any("delta_") or self._needs_exact("delta_cumulative_session")
        need_cvd = self._needs_any("cvd_")
        need_imbalance = self._needs_any("imbalance_")
        need_absorption = self._needs_any("absorption_")
        need_trapped = self._needs_any("trapped_")
        need_footprint = self._needs_any("footprint_")
        need_naked_vpoc = self._needs_any("naked_vpoc_")
        need_oi_signals = self._needs_any("oi_")
        need_liquidations = self._needs_any("liq_")

        # Delta
        delta_indicators = self.delta.get_all_indicators(timeframe) if (need_delta or need_oi_signals) else {}
        if need_delta:
            for k, v in delta_indicators.items():
                self._set(k, v, timeframe=timeframe)
        # En backtest vectorizado, close_period() resetea el delta current a 0.
        # Sobrescribir con el delta de la barra cerrada como proxy para el trigger
        # delta_current_{tf} > 0 / < 0.
        if need_delta and getattr(self, "_backtest_vectorized", False):
            closed_delta = delta_indicators.get(f"delta_{timeframe}", 0.0)
            self._set(f"delta_current_{timeframe}", closed_delta, timeframe=timeframe)

        # Session delta (global)
        if self._needs_exact("delta_cumulative_session"):
            self._set("delta_cumulative_session", self.delta._session_delta)

        # CVD
        if need_cvd:
            cvd_indicators = self.cvd.get_all_indicators(timeframe)
            for k, v in cvd_indicators.items():
                self._set(k, v, timeframe=timeframe)

            # Confluencia multi-TF de divergencia CVD — lee del registry los
            # valores YA publicados para cada TF de CONFLUENCE_TFS (el único
            # lugar donde coexisten los 3 TFs dentro de un mismo ciclo; ver
            # precedente level_rejection ~L614-625). Global scalar, no
            # timeframe= kwarg.
            regular = {
                t: self.registry.get("orderflow", f"cvd_divergence_{t}")
                for t in CONFLUENCE_TFS
            }
            hidden = {
                t: self.registry.get("orderflow", f"cvd_divergence_hidden_{t}")
                for t in CONFLUENCE_TFS
            }
            bullish_confluence, bearish_confluence = divergence_confluence(regular, hidden)
            self._set("cvd_divergence_bullish_confluence", bullish_confluence)
            self._set("cvd_divergence_bearish_confluence", bearish_confluence)

        # Imbalance
        if need_imbalance:
            imb_indicators = self.imbalance.get_all_indicators(timeframe)
            for k, v in imb_indicators.items():
                self._set(k, v, timeframe=timeframe)

        # Absorption
        if need_absorption:
            abs_indicators = self.absorption.get_all_indicators(timeframe)
            for k, v in abs_indicators.items():
                # En backtest vectorizado, los indicadores "cluster" requieren process_trade()
                # y siempre serían False (sin datos tick-a-tick). Dejarlos como None para
                # que el TriggerEvaluator use modo permisivo.
                if getattr(self, "_backtest_vectorized", False) and "cluster" in k:
                    continue
                self._set(k, v, timeframe=timeframe)

        # Trapped traders
        if need_trapped:
            trapped_indicators = self.trapped.get_all_indicators(timeframe)
            for k, v in trapped_indicators.items():
                self._set(k, v)

        # Footprint
        if need_footprint:
            fp_indicators = self.footprint.get_all_indicators(timeframe)
            for k, v in fp_indicators.items():
                self._set(k, v, timeframe=timeframe)

        # Naked VPOCs cross-period
        if need_naked_vpoc and current_price > 0:
            tracker = self.footprint.naked_vpoc_tracker
            summary = tracker.get_summary(current_price)
            for tf in TIMEFRAMES:
                tf_sum = summary.get(tf, {})
                naked = tracker.get_naked_vpocs(tf, max_distance_pct=5.0, current_price=current_price)
                above = tf_sum.get("nearest_above")
                below = tf_sum.get("nearest_below")
                self._set(f"naked_vpoc_count_{tf}", len(naked))
                self._set(f"naked_vpoc_nearest_above_{tf}", above["price"] if above else None)
                self._set(f"naked_vpoc_nearest_below_{tf}", below["price"] if below else None)
                self._set(f"naked_vpoc_nearest_above_dist_{tf}", above["distance_pct"] if above else None)
                self._set(f"naked_vpoc_nearest_below_dist_{tf}", below["distance_pct"] if below else None)
                self._set(f"naked_vpoc_nearest_above_bars_{tf}", above["bars_ago"] if above else None)
                self._set(f"naked_vpoc_nearest_below_bars_{tf}", below["bars_ago"] if below else None)

        # OI signals
        if need_oi_signals:
            oi_indicators = self.oi_signals.get_all_indicators(timeframe)
            for k, v in oi_indicators.items():
                self._set(k, v, timeframe=timeframe)

        # Liquidaciones
        if need_liquidations:
            liq_indicators = self.liquidations.get_all_indicators(now_ts_s=now_ts_s if now_ts_s is not None else (self._last_trade_ts_s or None))
            for k, v in liq_indicators.items():
                # En backtest vectorizado sin datos de liquidaciones grabados,
                # el forceOrder stream no está disponible. Los liq_* deben quedar
                # None (permisivo) para no bloquear estrategias que los usan.
                # Si has_liquidation_data=True, process_liquidation() ya los actualizó
                # durante el replay, así que publicamos normalmente.
                if (
                    getattr(self, "_backtest_vectorized", False)
                    and not getattr(self, "_backtest_has_liquidations", False)
                    and k.startswith("liq_")
                ):
                    continue
                self._set(k, v)

        # Flow confluence — composite read-only cross-read (mirrors the
        # LevelRejection cross-read guarantee: GeneralModule publishes
        # value_area_state_4h / vwap_session_position / volume_15m_unusual
        # before OrderFlowModule's period-close tail runs in the same cycle).
        # Gated: only computed when a strategy actually references
        # flow_confluence_* keys.
        if self._needs_any("flow_confluence_"):
            def _get(k: str):
                if k in ("value_area_state_4h", "vwap_session_position", "volume_15m_unusual"):
                    return self.registry.get("general", k)
                return self.registry.get("orderflow", k)

            long, short, sig = flow_confluence_score(_get)
            self._set("flow_confluence_long", long)
            self._set("flow_confluence_short", short)
            self._set("flow_confluence_signal", sig)

    def _update_all_realtime_indicators(self) -> None:
        """Inicialización inicial de todos los indicadores."""
        for tf in TIMEFRAMES:
            self._set(f"delta_{tf}", 0.0, timeframe=tf)
            self._set(f"delta_current_{tf}", 0.0, timeframe=tf)
            self._set(f"cvd_{tf}", 0.0, timeframe=tf)
        self._set("delta_cumulative_session", 0.0)
        for tf in TIMEFRAMES:
            self._set(f"absorption_active_{tf}", False, timeframe=tf)
        self._set("sweep_detected", False)
        self._set("liq_cascade_active", False)
        for tf in TIMEFRAMES:
            self._set(f"trapped_longs_active_{tf}", False, timeframe=tf)
            self._set(f"trapped_shorts_active_{tf}", False, timeframe=tf)
        self._set("level_rejection_long", False)
        self._set("level_rejection_short", False)
        self._set("level_rejection_level", None)
        self._set("level_rejection_type", None)
        self._set("level_rejection_watching", False)
        self._set("level_rejection_watch_type", None)
        for tf in TIMEFRAMES:
            self._set(f"level_rejection_long_{tf}", False, timeframe=tf)
            self._set(f"level_rejection_short_{tf}", False, timeframe=tf)
            self._set(f"level_rejection_level_{tf}", None, timeframe=tf)
            self._set(f"level_rejection_type_{tf}", None, timeframe=tf)
            self._set(f"level_rejection_watching_{tf}", False, timeframe=tf)
            self._set(f"level_rejection_watch_type_{tf}", None, timeframe=tf)

        for tf in TIMEFRAMES:
            self._set(f"footprint_vpoc_live_{tf}", 0.0, timeframe=tf)
            self._set(f"footprint_poc_delta_live_{tf}", 0.0, timeframe=tf)

        for tf in FOOTPRINT_LIVE_TFS:
            self._set(f"footprint_live_profile_{tf}", [], timeframe=tf)
            self._set(f"footprint_live_vpoc_{tf}", 0.0, timeframe=tf)
            self._set(f"footprint_live_poc_delta_{tf}", 0.0, timeframe=tf)
            self._set(f"footprint_live_state_{tf}", "AWAITING_TRADES", timeframe=tf)
            self._set(f"footprint_live_start_ts_{tf}", None, timeframe=tf)
            self._set(f"footprint_live_end_ts_{tf}", None, timeframe=tf)
            self._set(f"footprint_live_elapsed_s_{tf}", 0.0, timeframe=tf)
            self._set(f"footprint_live_remaining_s_{tf}", 0.0, timeframe=tf)
            self._set(f"footprint_live_progress_pct_{tf}", 0.0, timeframe=tf)
            self._set(f"footprint_live_duration_s_{tf}", 0.0, timeframe=tf)
            self._set(f"footprint_live_trade_count_{tf}", 0, timeframe=tf)
            self._set(f"footprint_live_total_buy_{tf}", 0.0, timeframe=tf)
            self._set(f"footprint_live_total_sell_{tf}", 0.0, timeframe=tf)
            self._set(f"footprint_live_total_vol_{tf}", 0.0, timeframe=tf)
            self._set(f"footprint_live_last_trade_ts_{tf}", None, timeframe=tf)
            self._set(f"footprint_live_levels_{tf}", 0, timeframe=tf)
            self._set(f"footprint_live_seeded_{tf}", False, timeframe=tf)

    def _update_footprint_live_indicators(self, timeframe: str, force: bool = False) -> None:
        """Publica el footprint vivo para el timeframe indicado."""
        if timeframe not in FOOTPRINT_LIVE_TFS:
            return
        trade_ts_s = self._last_trade_ts_s
        last_publish_s = self._footprint_live_last_publish_trade_ts.get(timeframe, 0.0)
        if not force and trade_ts_s > 0 and last_publish_s > 0 and (trade_ts_s - last_publish_s) < FOOTPRINT_LIVE_PUBLISH_THROTTLE_S:
            return
        fp_live = self.footprint.get_live_indicators(timeframe)
        for k, v in fp_live.items():
            self._set(k, v, timeframe=timeframe)
        if trade_ts_s > 0:
            self._footprint_live_last_publish_trade_ts[timeframe] = trade_ts_s

    async def _seed_delta_from_klines(self, rest_client: "BinanceRESTClient") -> None:
        """Pre-carga el historial del DeltaCalculator desde klines REST de Binance.

        Binance klines format (aggTrades aggregados por intervalo):
          k[0]  = open_time (ms)
          k[4]  = close price
          k[5]  = volume (base asset, BTC) — total
          k[9]  = taker_buy_base_asset_volume — volumen comprador (takers)

        El volumen vendedor = total - taker_buy. Esto da una aproximación
        fiel al delta real porque los takers son los agresores del mercado.

        Klines pedidas = ventana del TF + margen del 10% para asegurar cobertura.
        Se excluye siempre la última kline (barra en formación).
        """
        # Mapeo: TF → (intervalo Binance, límite de klines a pedir)
        # Pedimos ventana + 10% de margen para asegurar que el historial quede completo
        tf_kline_map: dict[str, tuple[str, int]] = {
            "5m":  ("5m",  min(1500, int(DELTA_ACCUM_BARS_BY_TF["5m"]  * 1.1) + 5)),
            "15m": ("15m", min(1500, int(DELTA_ACCUM_BARS_BY_TF["15m"] * 1.1) + 5)),
            "1h":  ("1h",  min(1500, int(DELTA_ACCUM_BARS_BY_TF["1h"]  * 1.1) + 5)),
            "4h":  ("4h",  min(1500, int(DELTA_ACCUM_BARS_BY_TF["4h"]  * 1.1) + 5)),
            "1D":  ("1d",  min(1500, int(DELTA_ACCUM_BARS_BY_TF["1D"]  * 1.1) + 5)),
        }

        for tf, (interval, limit) in tf_kline_map.items():
            try:
                raw = await rest_client.get_klines(interval=interval, limit=limit)
                if not raw:
                    self.logger.warning("Delta seed: sin klines para %s", tf)
                    continue

                klines = []
                for k in raw[:-1]:  # Excluir la última (barra en formación)
                    try:
                        vol_total = float(k[5])
                        buy_vol   = float(k[9])   # taker_buy_base_asset_volume
                        klines.append({
                            # Issue #268: MILLISECONDS, same unit as the live
                            # close (scheduler passes period_start in ms).
                            "timestamp": float(k[0]),
                            "volume": vol_total,
                            "taker_buy_base_vol": buy_vol,
                        })
                    except (IndexError, ValueError, TypeError):
                        continue

                if klines:
                    self.delta.seed_from_klines(tf, klines)
                    # Publicar indicadores iniciales con el historial recién cargado
                    delta_indicators = self.delta.get_all_indicators(tf)
                    for k_name, v in delta_indicators.items():
                        self._set(k_name, v, timeframe=tf)

                    self.logger.info(
                        "Delta seed %s: %d barras (ventana=%d, horizonte=%s)",
                        tf, len(klines),
                        DELTA_ACCUM_BARS_BY_TF[tf],
                        delta_indicators.get(f"delta_accum_horizon_{tf}", "?"),
                    )

            except Exception as exc:
                self.logger.warning("Error en delta seed para %s: %s", tf, exc)

    async def _seed_cvd_from_klines(self, rest_client: "BinanceRESTClient") -> None:
        """Pre-carga CVD e historial desde klines REST."""
        tf_kline_map = {
            "5m":  ("5m",  min(1500, CVD_HISTORY_BARS["5m"]  + 10)),
            "15m": ("15m", min(1500, CVD_HISTORY_BARS["15m"] + 10)),
            "1h":  ("1h",  min(1500, CVD_HISTORY_BARS["1h"]  + 10)),
            "4h":  ("4h",  min(1500, CVD_HISTORY_BARS["4h"]  + 10)),
            "1D":  ("1d",  min(1500, CVD_HISTORY_BARS["1D"]  + 10)),
        }

        for tf, (interval, limit) in tf_kline_map.items():
            try:
                raw = await rest_client.get_klines(interval=interval, limit=limit)
                if not raw:
                    self.logger.warning("CVD seed: sin klines para %s", tf)
                    continue

                klines = []
                for k in raw[:-1]:  # Excluir última (barra en formación)
                    try:
                        klines.append({
                            # Issue #268: MILLISECONDS, same unit as the live close.
                            "timestamp": float(k[0]),
                            "volume": float(k[5]),
                            "taker_buy_base_vol": float(k[9]),
                            "close": float(k[4]),
                        })
                    except (IndexError, ValueError, TypeError):
                        continue

                if klines:
                    self.cvd.seed_from_klines(tf, klines)
                    # Publicar indicadores iniciales
                    cvd_indicators = self.cvd.get_all_indicators(tf)
                    for k_name, v in cvd_indicators.items():
                        self._set(k_name, v, timeframe=tf)

                    self.logger.info(
                        "CVD seed %s: %d barras (CVD actual=%.1f)",
                        tf, len(klines), self.cvd._cvd[tf],
                    )

            except Exception as exc:
                self.logger.warning("Error en CVD seed para %s: %s", tf, exc)

    async def _seed_absorption_from_klines(self, rest_client: "BinanceRESTClient") -> None:
        """Pre-carga historial de absorción desde klines REST."""
        tf_kline_map = {
            "5m":  ("5m",  min(1500, CVD_HISTORY_BARS["5m"]  + 10)),
            "15m": ("15m", min(1500, CVD_HISTORY_BARS["15m"] + 10)),
            "1h":  ("1h",  min(1500, CVD_HISTORY_BARS["1h"]  + 10)),
            "4h":  ("4h",  min(1500, CVD_HISTORY_BARS["4h"]  + 10)),
            "1D":  ("1d",  min(1500, CVD_HISTORY_BARS["1D"]  + 10)),
        }

        for tf, (interval, limit) in tf_kline_map.items():
            try:
                raw = await rest_client.get_klines(interval=interval, limit=limit)
                if not raw:
                    self.logger.warning("Absorption seed: sin klines para %s", tf)
                    continue

                klines = []
                for k in raw[:-1]:
                    try:
                        klines.append({
                            "timestamp": float(k[0]) / 1000.0,
                            "volume": float(k[5]),
                            "taker_buy_base_vol": float(k[9]),
                            "open": float(k[1]),
                            "close": float(k[4]),
                        })
                    except (IndexError, ValueError, TypeError):
                        continue

                if klines:
                    self.absorption.seed_from_klines(tf, klines)
                    # Publicar indicadores iniciales con el historial recién cargado
                    abs_indicators = self.absorption.get_all_indicators(tf)
                    for k_name, v in abs_indicators.items():
                        self._set(k_name, v, timeframe=tf)

                    self.logger.info(
                        "Absorption seed %s: %d barras (historial listo para Z-score)",
                        tf, len(klines),
                    )

            except Exception as exc:
                self.logger.warning("Error en absorption seed para %s: %s", tf, exc)

    async def _seed_footprint_from_klines(self, rest_client: "BinanceRESTClient") -> None:
        """Siembra el bucket vivo del footprint para 1h, 4h y 1D usando klines 1m
        del periodo actual de cada TF.

        Una sola fetch de klines 1m con limit=1500 (≈25h) cubre los 3 TFs.
        Por TF: filtra klines cuyo open_time cae dentro del periodo activo,
        asegura que open_period() esté llamado, y delega en
        footprint.seed_live_bar_from_klines().

        Best-effort: cualquier excepción se loguea como warning y se sigue.
        """
        try:
            now_ms = int(time.time() * 1000)
            raw = await rest_client.get_klines(interval="1m", limit=1500)
            if not raw:
                self.logger.warning("Footprint seed: sin klines 1m disponibles")
                return

            # Parsear klines (excluir la última, que está en formación)
            klines: list[dict] = []
            for k in raw[:-1]:
                try:
                    klines.append({
                        "open_time_ms": int(k[0]),
                        "high": float(k[2]),
                        "low": float(k[3]),
                        "volume": float(k[5]),
                        "taker_buy_base_vol": float(k[9]),
                    })
                except (IndexError, ValueError, TypeError):
                    continue

            if not klines:
                self.logger.warning("Footprint seed: klines 1m vacías tras parseo")
                return

            for tf in FOOTPRINT_LIVE_TFS:
                try:
                    duration_s = TIMEFRAMES[tf]
                    period_start_ms = (now_ms // (duration_s * 1000)) * (duration_s * 1000)
                    period_end_ms = period_start_ms + duration_s * 1000

                    # Asegurar que la barra viva esté abierta para este periodo
                    self.footprint.open_period(tf, period_start_ms)

                    bucket = [
                        k for k in klines
                        if period_start_ms <= k["open_time_ms"] < period_end_ms
                    ]
                    if not bucket:
                        self.logger.info(
                            "Footprint seed %s: sin klines en el periodo %d-%d",
                            tf, period_start_ms, period_end_ms,
                        )
                        continue

                    applied = self.footprint.seed_live_bar_from_klines(tf, bucket)
                    self._update_footprint_live_indicators(tf, force=True)
                    self.logger.info(
                        "Footprint seed %s: %d klines aplicadas (periodo %d-%d)",
                        tf, applied, period_start_ms, period_end_ms,
                    )
                except Exception as exc:
                    self.logger.warning("Footprint seed falló para %s: %s", tf, exc)

        except Exception as exc:
            self.logger.warning("Footprint seed falló: %s", exc)
