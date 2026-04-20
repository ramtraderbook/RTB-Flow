"""BacktestReplay — Motor de replay histórico para backtesting RTB-Flow v1.0."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional, TYPE_CHECKING

from backend.config import TIMEFRAMES
from backend.indicators.base import IndicatorRegistry
from backend.indicators.general.module import GeneralModule
from backend.indicators.orderflow.module import OrderFlowModule
from backend.indicators.depth.module import DepthModule
from backend.signals.engine import SignalEngine
from backend.backtest.config import BacktestConfig
from backend.backtest.simulator import TradeSimulator, SimulatedTrade
from backend.backtest.metrics import BacktestMetrics
from backend.backtest.report import ReportGenerator
from backend.backtest.data_loader import DataLoader

if TYPE_CHECKING:
    from backend.storage.database import Database

logger = logging.getLogger("backtest.replay")


def _period_start_ms(timestamp_ms: int, duration_seconds: int) -> int:
    """Calcula el timestamp UTC de inicio del periodo que contiene al timestamp."""
    ts_sec = timestamp_ms // 1000
    return (ts_sec // duration_seconds) * duration_seconds * 1000


class _BacktestRESTStub:
    """Stub mínimo de REST client para módulos que lo requieren en backtest."""
    async def get_klines(self, interval: str = "1d", limit: int = 365) -> list:
        """En backtest los klines no se necesitan vía REST."""
        return []


class BacktestReplay:
    """Reproduce datos históricos a través del motor de indicadores y señales.

    Soporta tres modos:
    - "fast"   : klines 1m  (~0.5 MB/día) — simulación rápida, menor precisión
    - "precise": aggTrades  (~300 MB/día) — tick-by-tick, máxima precisión
    - "full"   : aggTrades + depth snapshots 1s — máxima precisión + Módulo 3.2
                 Requiere datos grabados con DepthHFRecorder.
    """

    def __init__(self) -> None:
        self.logger = logging.getLogger("backtest.replay")

    async def run(
        self,
        config: BacktestConfig,
        strategies_dir: str,
        db: Optional["Database"] = None,
        data_cache: Optional[dict] = None,
    ) -> dict:
        """Ejecuta un backtest completo.

        Args:
            config: Configuración del backtest.
            strategies_dir: Directorio con los archivos YAML de estrategias.
            db: Instancia de Database para persistir resultados (opcional).
            data_cache: DataFrame precargado para evitar I/O repetido. Formato:
                {"klines": df, "agg_trades": df, "oi_lookup": dict}.
                Si se provee, se salta la carga de disco (sólo para modos fast/precise).

        Returns:
            Dict con keys: metrics, trades, equity_curve, report_dir, run_id.
        """
        # 1. Verificar disponibilidad de datos
        loader = DataLoader(config.data_dir)
        avail = loader.check_data_availability(
            config.date_from, config.date_to, config.mode, config.symbol
        )
        if avail["available_count"] == 0:
            if config.mode == "full":
                depth_ranges = loader.get_available_ranges(config.symbol)
                depth_info = depth_ranges.get("depth", {})
                if depth_info.get("days", 0) == 0:
                    raise RuntimeError(
                        f"Sin datos de profundidad para modo 'full'. "
                        f"Graba datos con el DepthHFRecorder (CLI: python scripts/depth_recorder_cli.py start) "
                        f"o usa --mode precise (sin Módulo 3.2)."
                    )
                raise RuntimeError(
                    f"Sin datos para {config.symbol} [{config.date_from} → {config.date_to}] "
                    f"modo=full. Datos de depth disponibles: "
                    f"{depth_info.get('from', '?')} → {depth_info.get('to', '?')} "
                    f"({depth_info.get('days', 0)} días). Ajusta el rango de fechas."
                )
            raise RuntimeError(
                f"Sin datos para {config.symbol} [{config.date_from} → {config.date_to}] "
                f"modo={config.mode}. Descarga primero con scripts/download_history.py"
            )
        if not avail["complete"]:
            self.logger.warning(
                "Datos incompletos: %d/%d días disponibles. Días faltantes: %s",
                avail["available_count"],
                avail["total_count"],
                avail["missing_days"][:5],
            )

        # 1.5. Ajuste dinámico del intervalo de evaluación según modo
        # - fast: 60s (coincide con resolución de klines 1m)
        # - precise/full: 5s (fidelidad scalping real)
        if config.mode == "fast":
            config.indicator_update_interval = 60
        else:
            config.indicator_update_interval = 5
        self.logger.info(
            "indicator_update_interval configurado: %ds (modo=%s)",
            config.indicator_update_interval,
            config.mode,
        )

        # 2. Configurar módulos de indicadores para backtest
        if config.mode == "full":
            registry, general_mod, orderflow_mod, depth_mod = await self._setup_modules_full()
        else:
            registry, general_mod, orderflow_mod = self._setup_modules()
            depth_mod = None

        # 3. SignalEngine
        signal_engine = SignalEngine(registry)
        signal_engine._backtest_mode = True  # condiciones de módulos faltantes → True
        signal_engine.trigger_evaluator._backtest_mode = True   # propagar a trigger layer
        signal_engine.trigger_evaluator._freshness_tracker = None  # sin frescura en backtest
        signal_engine.exit_manager._freshness_tracker = None       # sin frescura en backtest (fix: SL/TP gate)
        signal_engine.load_strategies_from_dir(strategies_dir)
        strategy_name = config.strategy_name or self._get_strategy_name(signal_engine)
        self.logger.info(
            "Estrategia(s): %s", list(signal_engine.strategies.keys())
        )

        # 4. TradeSimulator
        sim = TradeSimulator(config)

        # Guard para evitar double-close: cuando el loop de segmentos cierra
        # via on_exit_signal(), _process_exit() dispara callbacks con CLOSE_*.
        # Este flag evita que el callback re-cierre en el simulador.
        self._exit_guard = False

        # Registrar callback de señales → simulador
        # Entradas (LONG/SHORT): siempre procesadas por sim.on_signal().
        # Cierres (CLOSE_*): dos caminos posibles:
        #   a) Loop de segmentos → on_exit_signal() directo (usa _exit_guard)
        #   b) evaluate() → ExitManager/YAML → callback → sim.on_signal()
        #      Caso (b) es redundante para ExitManager (loop ya lo cubre),
        #      pero necesario para exit_conditions YAML.
        async def _on_signal(signal) -> None:
            if self._exit_guard:
                return  # Caso (a): exit ya manejado por on_exit_signal en el loop
            signal_type = signal.type.value if hasattr(signal.type, 'value') else str(signal.type)
            if signal_type in ("LONG", "SHORT"):
                price = signal.price or sim.current_price
                if price and price > 0:
                    sim.on_signal(signal, price, signal.timestamp)
            elif signal_type in ("CLOSE_LONG", "CLOSE_SHORT"):
                # Caso (b): cierre por YAML exit_conditions o ExitManager residual
                price = signal.price or sim.current_price
                if price and price > 0:
                    sim.on_signal(signal, price, signal.timestamp)

        signal_engine.register_signal_callback(_on_signal)
        self._last_timestamp = 0

        # 5. Replay según modo
        self.logger.info(
            "Iniciando replay [%s] %s → %s | modo=%s",
            config.symbol, config.date_from, config.date_to, config.mode,
        )

        if config.mode == "fast":
            await self._replay_fast(
                config, loader, registry, signal_engine, sim, data_cache=data_cache
            )
        elif config.mode == "full":
            await self._replay_full(
                config, loader, registry, signal_engine, sim
            )
        else:
            await self._replay_precise(
                config, loader, registry, signal_engine, sim, data_cache=data_cache
            )

        # 6. Cerrar posición abierta al final
        if sim.position_open and sim.current_price > 0:
            sim.force_close_all(sim.current_price, getattr(self, '_last_timestamp', 0))

        # 7. Calcular métricas
        metrics = BacktestMetrics.calculate(
            sim.trade_history, config.initial_capital, sim.equity_curve
        )

        self.logger.info(
            "Backtest completado: %d trades | WR %.1f%% | PnL $%.2f (%.1f%%)",
            metrics["total_trades"],
            metrics["win_rate"],
            metrics["total_pnl"],
            metrics["total_pnl_pct"],
        )

        # 8. Generar reporte
        reporter = ReportGenerator(config)
        report_dir = reporter.generate(
            metrics, sim.trade_history, sim.equity_curve, strategy_name
        )

        # 9. Persistir en DB
        run_id = None
        if db:
            try:
                run_id = await db.insert_backtest_run(config, metrics, report_dir)
                await db.insert_backtest_trades(run_id, sim.trade_history)
                self.logger.info("Guardado en DB: run_id=%d", run_id)
            except Exception as exc:
                self.logger.error("Error guardando en DB: %s", exc)

        return {
            "metrics": metrics,
            "trades": [t.to_dict() for t in sim.trade_history],
            "equity_curve": sim.equity_curve,
            "report_dir": report_dir,
            "run_id": run_id,
            "strategy_name": strategy_name,
            "config": {
                "date_from": config.date_from,
                "date_to": config.date_to,
                "mode": config.mode,
                "initial_capital": config.initial_capital,
                "leverage": config.leverage,
                "symbol": config.symbol,
            },
        }

    # ── Setup ────────────────────────────────────────────────────────────

    def _setup_modules(self):
        """Crea registry con módulos General y OrderFlow para backtest."""
        stub = _BacktestRESTStub()
        registry = IndicatorRegistry()
        general_mod = GeneralModule(stub)
        orderflow_mod = OrderFlowModule(registry=registry)
        registry.register_module(general_mod)
        registry.register_module(orderflow_mod)
        return registry, general_mod, orderflow_mod

    async def _setup_modules_full(self):
        """Crea registry con General + OrderFlow + DepthModule para modo full."""
        stub = _BacktestRESTStub()
        registry = IndicatorRegistry()
        general_mod = GeneralModule(stub)
        orderflow_mod = OrderFlowModule(registry=registry)
        depth_mod = DepthModule(registry=registry, rest_client=stub)
        registry.register_module(general_mod)
        registry.register_module(orderflow_mod)
        registry.register_module(depth_mod)
        await general_mod.initialize_for_backtest()
        await orderflow_mod.initialize_for_backtest()
        await depth_mod.initialize_for_backtest()
        return registry, general_mod, orderflow_mod, depth_mod

    # ── Exit check helper (usado por los 3 modos de replay) ─────────

    async def _check_exit_at_price(
        self,
        signal_engine: SignalEngine,
        sim: TradeSimulator,
        price: float,
        timestamp: float,
    ) -> bool:
        """Chequea ExitManager y procesa cierre si hay señal.

        Llamar después de sim.on_price_update() con el mismo precio.
        Maneja cierres totales y parciales (TP1).

        Args:
            signal_engine: Motor de señales con ExitManager y posición abierta.
            sim: Simulador de trades.
            price: Precio a evaluar (low, high, o close del segmento).
            timestamp: Timestamp en ms.

        Returns:
            True si la posición se cerró completamente (no chequear más precios
            en este segmento). False si sigue abierta o se cerró parcialmente.
        """
        pos = signal_engine._current_position
        if pos is None:
            return False

        pos.update_extremes(price)
        exit_sig = signal_engine.exit_manager.check_exit(
            position=pos,
            current_price=price,
            context=signal_engine._context,
            now_ms=float(timestamp),
        )
        if exit_sig is None:
            return False

        # Activar guard para que el callback de _process_exit no re-cierre
        self._exit_guard = True
        sim.on_exit_signal(exit_sig, price, timestamp)
        await signal_engine._process_exit(exit_sig, price, float(timestamp))
        self._exit_guard = False

        return exit_sig.close_pct >= 100.0

    # ── Replay fast (klines 1m) ──────────────────────────────────────────

    async def _replay_fast(
        self,
        config: BacktestConfig,
        loader: DataLoader,
        registry: IndicatorRegistry,
        signal_engine: SignalEngine,
        sim: TradeSimulator,
        data_cache: Optional[dict] = None,
    ) -> None:
        """Replay usando klines de 1 minuto."""
        # Inicializar módulos
        general = registry.get_module("general")
        orderflow = registry.get_module("orderflow")
        await general.initialize_for_backtest()
        await orderflow.initialize_for_backtest()

        # Usar caché si está disponible (evita I/O repetido en el LLM generator loop)
        if data_cache is not None and "klines" in data_cache:
            df = data_cache["klines"]
            self.logger.info("Usando klines desde caché en memoria (%d filas).", len(df))
        else:
            df = loader.load_klines_1m(config.date_from, config.date_to, config.symbol)
        if df.empty:
            self.logger.warning("DataFrame de klines vacío.")
            return

        total = len(df)
        self.logger.info("Procesando %d klines...", total)

        # Tracking de periodos por timeframe
        period_starts: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}
        period_trades: dict[str, list] = {tf: [] for tf in TIMEFRAMES}
        period_buy_vol: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}
        period_sell_vol: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}

        self._last_timestamp = 0
        last_eval_ts = 0
        ts_ms = 0  # guard: definido antes del loop por si df es degenerado

        for idx, row in enumerate(df.itertuples(index=False), start=1):
            ts_ms = int(row.close_time)
            self._last_timestamp = ts_ms
            price_close = float(row.close)
            price_open = float(row.open)
            volume = float(row.volume)
            taker_buy = float(row.taker_buy_volume) if hasattr(row, 'taker_buy_volume') else volume * 0.5
            taker_sell = max(0.0, volume - taker_buy)

            # -- Detectar cierres de periodos ANTES de agregar trades --
            for tf, dur in TIMEFRAMES.items():
                new_ps = _period_start_ms(ts_ms, dur)
                if period_starts[tf] == 0:
                    period_starts[tf] = _period_start_ms(
                        int(df['open_time'].iloc[0]), dur
                    )
                    await self._open_footprint_period(registry, tf, period_starts[tf])
                if new_ps > period_starts[tf]:
                    # Cerrar periodo previo si tiene trades
                    if period_trades[tf]:
                        await self._close_period(
                            registry, tf,
                            period_starts[tf], period_trades[tf],
                            period_buy_vol[tf], period_sell_vol[tf],
                    )
                    period_starts[tf] = new_ps
                    period_trades[tf] = []
                    period_buy_vol[tf] = 0.0
                    period_sell_vol[tf] = 0.0
                    await self._open_footprint_period(registry, tf, period_starts[tf])

            # -- Crear trades sintéticos (buy + sell) --
            if taker_buy > 0:
                trade_buy = {
                    "price": price_close,
                    "quantity": taker_buy,
                    "is_buyer_maker": False,
                    "timestamp": ts_ms,
                }
                await registry.process_trade(trade_buy)
                sim.on_price_update(price_close, ts_ms)
                for tf in TIMEFRAMES:
                    period_trades[tf].append(trade_buy)
                    period_buy_vol[tf] += taker_buy

            if taker_sell > 0:
                trade_sell = {
                    "price": price_close,
                    "quantity": taker_sell,
                    "is_buyer_maker": True,
                    "timestamp": ts_ms,
                }
                await registry.process_trade(trade_sell)
                sim.on_price_update(price_close, ts_ms)
                for tf in TIMEFRAMES:
                    period_trades[tf].append(trade_sell)
                    period_sell_vol[tf] += taker_sell

            # -- ExitManager: chequear SL/TP/trailing/context con high/low/close --
            if signal_engine._current_position is not None:
                price_high = float(row.high)
                price_low = float(row.low)
                # Orden: low primero (captura SL de longs), high (SL de shorts), close
                for check_price in (price_low, price_high, price_close):
                    sim.on_price_update(check_price, ts_ms)
                    fully_closed = await self._check_exit_at_price(
                        signal_engine, sim, check_price, ts_ms,
                    )
                    if fully_closed:
                        break

            # -- Evaluar señales según intervalo configurado --
            elapsed_since_eval = (ts_ms - last_eval_ts) / 1000
            if elapsed_since_eval >= config.indicator_update_interval:
                await signal_engine.evaluate(float(ts_ms))
                last_eval_ts = ts_ms

            # -- Reinicio diario a medianoche UTC --
            if hasattr(row, 'open_time'):
                open_ts = int(row.open_time)
                open_sec = open_ts // 1000
                if open_sec % 86400 < 60:  # primera kline del día
                    await registry.reset_daily()
                    signal_engine.reset_daily()

            if idx % 5000 == 0:
                self.logger.info(
                    "  Progreso: %d/%d klines (%.1f%%) | Capital: $%.2f | Trades: %d",
                    idx, total, idx / total * 100, sim.capital, len(sim.trade_history)
                )

            # Ceder al event loop cada 1000 klines para no starve /api/health y WS pings.
            # Los modos precise/full ya hacen esto al final de cada segmento.
            # Fast mode itera 100k+ klines con awaits que no yieldean → starvation.
            if idx % 1000 == 0:
                await asyncio.sleep(0)

        # Cerrar periodos abiertos al final
        for tf, dur in TIMEFRAMES.items():
            if period_trades[tf]:
                await self._close_period(
                    registry, tf,
                    period_starts[tf], period_trades[tf],
                    period_buy_vol[tf], period_sell_vol[tf],
                )

        # Evaluación final
        # Evaluación final — ts_ms inicializado a 0 antes del loop como guard
        if ts_ms:
            await signal_engine.evaluate(float(ts_ms))

    # ── Replay precise (aggTrades vectorizado) ───────────────────────────

    async def _replay_precise(
        self,
        config: BacktestConfig,
        loader: DataLoader,
        registry: IndicatorRegistry,
        signal_engine: SignalEngine,
        sim: TradeSimulator,
        data_cache: Optional[dict] = None,
    ) -> None:
        """Replay aggTrades vectorizado con numpy.

        En vez de iterar trade-by-trade (155M iteraciones Python), agrupa los trades
        en segmentos de 5m usando operaciones numpy y solo llama on_period_close()
        en cada cierre de periodo. Speedup estimado: 500-2000x.
        """
        import os
        import numpy as np
        import pandas as pd

        general = registry.get_module("general")
        orderflow = registry.get_module("orderflow")
        await general.initialize_for_backtest()
        await orderflow.initialize_for_backtest()

        # Usar caché si está disponible
        if data_cache is not None and "agg_trades" in data_cache:
            df = data_cache["agg_trades"]
            self.logger.info("Usando aggTrades desde caché en memoria (%d filas).", len(df))
        else:
            df = loader.load_agg_trades(config.date_from, config.date_to, config.symbol)
        if df.empty:
            self.logger.warning("DataFrame de aggTrades vacío.")
            return

        total = len(df)
        self.logger.info("Procesando %d aggTrades (modo vectorizado)...", total)

        # Cargar OI history para inyectarlo en on_period_close (detección de squeeze)
        # Usar caché si está disponible
        if data_cache is not None and "oi_lookup" in data_cache:
            oi_lookup: dict[int, float] = data_cache["oi_lookup"]
            self.logger.info("Usando oi_lookup desde caché (%d puntos).", len(oi_lookup))
        else:
            oi_lookup = {}
            oi_dir = os.path.join(config.data_dir, config.symbol.lower(), "oi_history")
            if os.path.isdir(oi_dir):
                for fname in sorted(os.listdir(oi_dir)):
                    if fname.endswith(".parquet"):
                        try:
                            df_oi = pd.read_parquet(os.path.join(oi_dir, fname))
                            for row in df_oi.itertuples(index=False):
                                oi_lookup[int(row.timestamp)] = float(row.sum_open_interest)
                        except Exception:
                            pass
                self.logger.info("OI history cargado: %d puntos de datos", len(oi_lookup))

        # Convertir a arrays numpy para acceso O(1)
        ts_arr    = df["timestamp"].values.astype(np.int64)
        price_arr = df["price"].values.astype(np.float64)
        qty_arr   = df["quantity"].values.astype(np.float64)
        ibm_arr   = df["is_buyer_maker"].values.astype(bool)
        del df  # liberar memoria del DataFrame original

        # Segmentar en ventanas de 5m (menor timeframe disponible)
        BASE_MS = 300_000  # 5 minutos en ms
        seg_ids = (ts_arr // BASE_MS) * BASE_MS
        changes = np.where(np.diff(seg_ids) != 0)[0] + 1
        seg_s = np.concatenate([[0], changes])
        seg_e = np.concatenate([changes, [total]])
        n_segs = len(seg_s)

        # Estado por timeframe
        tf_ps: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}  # period_start

        def _new_acc() -> dict:
            return {
                "buy_vol": 0.0, "sell_vol": 0.0, "pv_sum": 0.0,
                "count": 0, "open": 0.0, "high": -1e18, "low": 1e18,
            }

        tf_acc: dict[str, dict] = {tf: _new_acc() for tf in TIMEFRAMES}

        last_eval_ts = 0
        prev_day     = -1
        last_price   = 0.0
        ts_last      = 0  # guard: definido antes del loop por si n_segs es 0

        for seg_i in range(n_segs):
            s = int(seg_s[seg_i])
            e = int(seg_e[seg_i])

            price_sl = price_arr[s:e]
            qty_sl   = qty_arr[s:e]
            ibm_sl   = ibm_arr[s:e]
            ts_first = int(ts_arr[s])
            ts_last  = int(ts_arr[e - 1])

            # Agregados del segmento con numpy (muy rápido)
            buy_mask = ~ibm_sl
            buy_vol  = float(qty_sl[buy_mask].sum())
            sell_vol = float(qty_sl[ibm_sl].sum())
            pv_sum   = float((price_sl * qty_sl).sum())
            seg_high = float(price_sl.max())
            seg_low  = float(price_sl.min())
            seg_open = float(price_sl[0])
            seg_close= float(price_sl[-1])

            # MAE/MFE + ExitManager: chequear con low/high/close del segmento
            if sim.position_open:
                for check_price, check_ts in [
                    (seg_low, ts_first), (seg_high, ts_last), (seg_close, ts_last),
                ]:
                    sim.on_price_update(check_price, check_ts)
                    if signal_engine._current_position is not None:
                        fully_closed = await self._check_exit_at_price(
                            signal_engine, sim, check_price, check_ts,
                        )
                        if fully_closed:
                            break

            # Cierres de periodos por timeframe
            for tf, dur_s in TIMEFRAMES.items():
                dur_ms = dur_s * 1000
                new_ps = (ts_first // dur_ms) * dur_ms

                if tf_ps[tf] == 0:
                    tf_ps[tf] = new_ps
                    await self._open_footprint_period(registry, tf, tf_ps[tf])

                if new_ps > tf_ps[tf]:
                    # Flushar acumulador del periodo cerrado (sin el segmento actual)
                    acc = tf_acc[tf]
                    if acc["count"] > 0:
                        p_total = acc["buy_vol"] + acc["sell_vol"]
                        p_vwap  = acc["pv_sum"] / p_total if p_total > 0 else last_price
                        p_delta = acc["buy_vol"] - acc["sell_vol"]
                        data = {
                            "timeframe":         tf,
                            "period_start":      tf_ps[tf],
                            "delta":             p_delta,
                            "delta_cumulative":  p_delta,
                            "vwap":              p_vwap,
                            "buy_volume":        acc["buy_vol"],
                            "sell_volume":       acc["sell_vol"],
                            "trade_count":       acc["count"],
                            "open":              acc["open"],
                            "high":              acc["high"],
                            "low":               acc["low"],
                            "close":             last_price,
                            "is_current":        False,
                            **self._get_oi_for_period(tf_ps[tf], oi_lookup),
                        }
                        try:
                            await registry.on_period_close(tf, data, float(tf_ps[tf]))
                        except Exception as exc:
                            self.logger.debug("Error en on_period_close [%s]: %s", tf, exc)

                    # Nuevo periodo — acumulador arranca con el segmento actual
                    tf_ps[tf]  = new_ps
                    await self._open_footprint_period(registry, tf, tf_ps[tf])
                    tf_acc[tf] = {
                        "buy_vol":  buy_vol,  "sell_vol": sell_vol,
                        "pv_sum":   pv_sum,   "count":    e - s,
                        "open":     seg_open, "high":     seg_high, "low": seg_low,
                    }
                else:
                    # Mismo periodo — acumular
                    acc = tf_acc[tf]
                    if acc["count"] == 0:
                        acc["open"] = seg_open
                        acc["high"] = seg_high
                        acc["low"]  = seg_low
                    else:
                        if seg_high > acc["high"]:
                            acc["high"] = seg_high
                        if seg_low < acc["low"]:
                            acc["low"] = seg_low
                    acc["buy_vol"]  += buy_vol
                    acc["sell_vol"] += sell_vol
                    acc["pv_sum"]   += pv_sum
                    acc["count"]    += e - s

            # Reinicio diario
            day = ts_last // 86_400_000
            if day != prev_day and prev_day != -1:
                await registry.reset_daily()
                signal_engine.reset_daily()
            prev_day = day

            # Evaluar señales según intervalo configurado
            elapsed = (ts_last - last_eval_ts) / 1000
            if elapsed >= config.indicator_update_interval:
                await signal_engine.evaluate(float(ts_last))
                last_eval_ts = ts_last

            sim.on_price_update(seg_close, ts_last)
            last_price = seg_close
            self._last_timestamp = ts_last

            # Ceder event loop cada 500 segmentos para no bloquear WebSocket
            if seg_i % 500 == 0:
                await asyncio.sleep(0)

            if seg_i % 2000 == 0 and seg_i > 0:
                self.logger.info(
                    "  Progreso: %d/%d segs (%.1f%%) | Capital: $%.2f | Ops: %d",
                    seg_i, n_segs, seg_i / n_segs * 100,
                    sim.capital, len(sim.trade_history),
                )

        # Flushar periodos abiertos al final
        for tf in TIMEFRAMES:
            acc = tf_acc[tf]
            if acc["count"] > 0:
                p_total = acc["buy_vol"] + acc["sell_vol"]
                p_vwap  = acc["pv_sum"] / p_total if p_total > 0 else last_price
                p_delta = acc["buy_vol"] - acc["sell_vol"]
                data = {
                    "timeframe":        tf,
                    "period_start":     tf_ps[tf],
                    "delta":            p_delta,
                    "delta_cumulative": p_delta,
                    "vwap":             p_vwap,
                    "buy_volume":       acc["buy_vol"],
                    "sell_volume":      acc["sell_vol"],
                    "trade_count":      acc["count"],
                    "open":             acc["open"],
                    "high":             acc["high"],
                    "low":              acc["low"],
                    "close":            last_price,
                    "is_current":       False,
                    **self._get_oi_for_period(tf_ps[tf], oi_lookup),
                }
                try:
                    await registry.on_period_close(tf, data, float(tf_ps[tf]))
                except Exception as exc:
                    self.logger.debug("Error en on_period_close [%s]: %s", tf, exc)

        # Evaluación final — ts_last inicializado a 0 antes del loop como guard
        if ts_last:
            await signal_engine.evaluate(float(ts_last))

    # ── Replay full (aggTrades + depth snapshots 1s) ─────────────────────

    async def _replay_full(
        self,
        config: BacktestConfig,
        loader: DataLoader,
        registry: IndicatorRegistry,
        signal_engine: SignalEngine,
        sim: TradeSimulator,
    ) -> None:
        """Replay entrelazando aggTrades y depth snapshots 1s.

        Para cada snapshot de depth:
          - Reconstruye dict {bids: [[p,q],...], asks: [[p,q],...], timestamp: ms}
          - Llama registry.process_depth() → activa BookTracker + Módulo 3.2

        Para cada aggTrade (ya en modo vectorizado por segmentos 5m):
          - Igual que _replay_precise
        """
        import numpy as np
        import pandas as pd
        import os

        self.logger.info("Cargando aggTrades para modo full...")
        df_trades = loader.load_agg_trades(config.date_from, config.date_to, config.symbol)
        if df_trades.empty:
            self.logger.warning("DataFrame de aggTrades vacío.")
            return

        self.logger.info("Cargando depth snapshots para modo full...")
        df_depth = loader.load_depth_snapshots(config.date_from, config.date_to, config.symbol)
        if df_depth.empty:
            self.logger.warning(
                "Sin depth snapshots para el rango. El Módulo 3.2 no se activará en este backtest."
            )

        total_trades = len(df_trades)
        total_depth = len(df_depth) if not df_depth.empty else 0
        self.logger.info(
            "Procesando %d aggTrades + %d depth snapshots (modo full)...",
            total_trades,
            total_depth,
        )

        # Cargar OI history
        oi_lookup: dict[int, float] = {}
        oi_dir = os.path.join(config.data_dir, config.symbol.lower(), "oi_history")
        if os.path.isdir(oi_dir):
            for fname in sorted(os.listdir(oi_dir)):
                if fname.endswith(".parquet"):
                    try:
                        df_oi = pd.read_parquet(os.path.join(oi_dir, fname))
                        for row in df_oi.itertuples(index=False):
                            oi_lookup[int(row.timestamp)] = float(row.sum_open_interest)
                    except Exception:
                        pass

        # Arrays numpy para trades
        ts_arr    = df_trades["timestamp"].values.astype(np.int64)
        price_arr = df_trades["price"].values.astype(np.float64)
        qty_arr   = df_trades["quantity"].values.astype(np.float64)
        ibm_arr   = df_trades["is_buyer_maker"].values.astype(bool)
        del df_trades

        # Array numpy para depth timestamps (para merge por timestamp)
        if not df_depth.empty:
            depth_ts_arr = df_depth["timestamp"].values.astype(np.int64)
            depth_rows = df_depth
        else:
            depth_ts_arr = np.array([], dtype=np.int64)
            depth_rows = None

        # Segmentar trades en ventanas 5m
        BASE_MS = 300_000
        seg_ids = (ts_arr // BASE_MS) * BASE_MS
        changes = np.where(np.diff(seg_ids) != 0)[0] + 1
        seg_s = np.concatenate([[0], changes])
        seg_e = np.concatenate([changes, [total_trades]])
        n_segs = len(seg_s)

        tf_ps: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}

        def _new_acc() -> dict:
            return {"buy_vol": 0.0, "sell_vol": 0.0, "pv_sum": 0.0,
                    "count": 0, "open": 0.0, "high": -1e18, "low": 1e18}

        tf_acc: dict[str, dict] = {tf: _new_acc() for tf in TIMEFRAMES}

        last_eval_ts = 0
        prev_day = -1
        last_price = 0.0
        depth_idx = 0  # índice en depth_ts_arr
        self._last_timestamp = 0
        ts_last = 0  # guard: definido antes del loop por si n_segs es 0

        for seg_i in range(n_segs):
            s = int(seg_s[seg_i])
            e = int(seg_e[seg_i])

            price_sl = price_arr[s:e]
            qty_sl   = qty_arr[s:e]
            ibm_sl   = ibm_arr[s:e]
            ts_first = int(ts_arr[s])
            ts_last  = int(ts_arr[e - 1])

            # ── Inyectar depth snapshots que caen ANTES de este segmento ──
            if depth_rows is not None:
                while depth_idx < len(depth_ts_arr) and depth_ts_arr[depth_idx] <= ts_last:
                    row = depth_rows.iloc[depth_idx]
                    depth_dict = {
                        "timestamp": int(row["timestamp"]),
                        "bids": [
                            [row[f"bid_price_{i}"], row[f"bid_qty_{i}"]]
                            for i in range(20)
                            if row[f"bid_qty_{i}"] > 0
                        ],
                        "asks": [
                            [row[f"ask_price_{i}"], row[f"ask_qty_{i}"]]
                            for i in range(20)
                            if row[f"ask_qty_{i}"] > 0
                        ],
                    }
                    try:
                        await registry.process_depth(depth_dict)
                    except Exception as exc:
                        self.logger.debug("Error process_depth: %s", exc)
                    depth_idx += 1

            buy_mask = ~ibm_sl
            buy_vol  = float(qty_sl[buy_mask].sum())
            sell_vol = float(qty_sl[ibm_sl].sum())
            pv_sum   = float((price_sl * qty_sl).sum())
            seg_high = float(price_sl.max())
            seg_low  = float(price_sl.min())
            seg_open = float(price_sl[0])
            seg_close= float(price_sl[-1])

            # MAE/MFE + ExitManager: chequear con low/high/close del segmento
            if sim.position_open:
                for check_price, check_ts in [
                    (seg_low, ts_first), (seg_high, ts_last), (seg_close, ts_last),
                ]:
                    sim.on_price_update(check_price, check_ts)
                    if signal_engine._current_position is not None:
                        fully_closed = await self._check_exit_at_price(
                            signal_engine, sim, check_price, check_ts,
                        )
                        if fully_closed:
                            break

            for tf, dur_s in TIMEFRAMES.items():
                dur_ms = dur_s * 1000
                new_ps = (ts_first // dur_ms) * dur_ms
                if tf_ps[tf] == 0:
                    tf_ps[tf] = new_ps
                if new_ps > tf_ps[tf]:
                    acc = tf_acc[tf]
                    if acc["count"] > 0:
                        p_total = acc["buy_vol"] + acc["sell_vol"]
                        p_vwap  = acc["pv_sum"] / p_total if p_total > 0 else last_price
                        p_delta = acc["buy_vol"] - acc["sell_vol"]
                        data = {
                            "timeframe": tf, "period_start": tf_ps[tf],
                            "delta": p_delta, "delta_cumulative": p_delta,
                            "vwap": p_vwap, "buy_volume": acc["buy_vol"],
                            "sell_volume": acc["sell_vol"], "trade_count": acc["count"],
                            "open": acc["open"], "high": acc["high"],
                            "low": acc["low"], "close": last_price, "is_current": False,
                            **self._get_oi_for_period(tf_ps[tf], oi_lookup),
                        }
                        try:
                            await registry.on_period_close(tf, data, float(tf_ps[tf]))
                        except Exception as exc:
                            self.logger.debug("Error on_period_close [%s]: %s", tf, exc)
                    tf_ps[tf] = new_ps
                    tf_acc[tf] = {
                        "buy_vol": buy_vol, "sell_vol": sell_vol, "pv_sum": pv_sum,
                        "count": e - s, "open": seg_open, "high": seg_high, "low": seg_low,
                    }
                else:
                    acc = tf_acc[tf]
                    if acc["count"] == 0:
                        acc["open"] = seg_open
                        acc["high"] = seg_high
                        acc["low"]  = seg_low
                    else:
                        if seg_high > acc["high"]: acc["high"] = seg_high
                        if seg_low  < acc["low"]:  acc["low"]  = seg_low
                    acc["buy_vol"]  += buy_vol
                    acc["sell_vol"] += sell_vol
                    acc["pv_sum"]   += pv_sum
                    acc["count"]    += e - s

            day = ts_last // 86_400_000
            if day != prev_day and prev_day != -1:
                await registry.reset_daily()
                signal_engine.reset_daily()
            prev_day = day

            elapsed = (ts_last - last_eval_ts) / 1000
            if elapsed >= config.indicator_update_interval:
                await signal_engine.evaluate(float(ts_last))
                last_eval_ts = ts_last

            sim.on_price_update(seg_close, ts_last)
            last_price = seg_close
            self._last_timestamp = ts_last

            if seg_i % 500 == 0:
                await asyncio.sleep(0)

            if seg_i % 2000 == 0 and seg_i > 0:
                self.logger.info(
                    "  Progreso: %d/%d segs (%.1f%%) | Capital: $%.2f | Ops: %d | Depth: %d/%d",
                    seg_i, n_segs, seg_i / n_segs * 100,
                    sim.capital, len(sim.trade_history),
                    depth_idx, total_depth,
                )

        # Flushar periodos abiertos al final
        for tf in TIMEFRAMES:
            acc = tf_acc[tf]
            if acc["count"] > 0:
                p_total = acc["buy_vol"] + acc["sell_vol"]
                p_vwap  = acc["pv_sum"] / p_total if p_total > 0 else last_price
                p_delta = acc["buy_vol"] - acc["sell_vol"]
                data = {
                    "timeframe": tf, "period_start": tf_ps[tf],
                    "delta": p_delta, "delta_cumulative": p_delta,
                    "vwap": p_vwap, "buy_volume": acc["buy_vol"],
                    "sell_volume": acc["sell_vol"], "trade_count": acc["count"],
                    "open": acc["open"], "high": acc["high"],
                    "low": acc["low"], "close": last_price, "is_current": False,
                    **self._get_oi_for_period(tf_ps[tf], oi_lookup),
                }
                try:
                    await registry.on_period_close(tf, data, float(tf_ps[tf]))
                except Exception as exc:
                    self.logger.debug("Error on_period_close final [%s]: %s", tf, exc)

        # Evaluación final — ambos guards inicializados a 0 antes del loop
        _final_ts = self._last_timestamp or ts_last
        if _final_ts:
            await signal_engine.evaluate(float(_final_ts))

    # ── Cierre de periodo ────────────────────────────────────────────────

    async def _close_period(
        self,
        registry: IndicatorRegistry,
        timeframe: str,
        period_start: int,
        trades: list,
        buy_vol: float,
        sell_vol: float,
    ) -> None:
        """Cierra un periodo, calcula VWAP/delta y notifica a los módulos."""
        if not trades:
            return

        # Calcular VWAP del periodo
        total_vol = buy_vol + sell_vol
        if total_vol > 0:
            vwap = sum(t["price"] * t["quantity"] for t in trades) / total_vol
        else:
            vwap = trades[-1]["price"]

        # Calcular delta
        delta = sum(
            t["quantity"] if not t["is_buyer_maker"] else -t["quantity"]
            for t in trades
        )

        data = {
            "timeframe": timeframe,
            "period_start": period_start,
            "delta": delta,
            "delta_cumulative": delta,  # los módulos lo acumulan internamente
            "vwap": vwap,
            "buy_volume": buy_vol,
            "sell_volume": sell_vol,
            "trade_count": len(trades),
            "is_current": False,
        }

        try:
            await registry.on_period_close(timeframe, data, float(period_start))
        except Exception as exc:
            self.logger.debug("Error en on_period_close [%s]: %s", timeframe, exc)

    async def _open_footprint_period(
        self,
        registry: IndicatorRegistry,
        timeframe: str,
        period_start: int,
    ) -> None:
        """Abre explícitamente el footprint del periodo en replay fast."""
        orderflow = registry.get_module("orderflow")
        if orderflow is None or not hasattr(orderflow, "on_period_open"):
            return

        try:
            await orderflow.on_period_open(timeframe, float(period_start))
        except Exception as exc:
            self.logger.debug("Error en on_period_open [%s]: %s", timeframe, exc)

    # ── Helpers ─────────────────────────────────────────────────────────

    @staticmethod
    def _get_oi_for_period(period_start_ms: int, oi_lookup: dict) -> dict:
        """Retorna {oi} para un periodo dado buscando en el OI lookup."""
        if not oi_lookup:
            return {"oi": 0.0}
        # Buscar OI en el boundary 5m más cercano al inicio del periodo
        snap_ms = (period_start_ms // 300_000) * 300_000
        oi_current = oi_lookup.get(snap_ms, 0.0)
        return {"oi": oi_current}

    def _get_strategy_name(self, signal_engine: SignalEngine) -> str:
        """Obtiene nombre representativo de las estrategias cargadas."""
        names = list(signal_engine.strategies.keys())
        if not names:
            return "unknown"
        if len(names) == 1:
            return names[0]
        return f"multi_{len(names)}_strategies"
