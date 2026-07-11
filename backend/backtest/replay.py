"""BacktestReplay — Motor de replay histórico para backtesting RTB-Flow v1.0."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional, TYPE_CHECKING

from backend.config import TIMEFRAMES
from backend.indicators.base import IndicatorRegistry
from backend.indicators.general.module import GeneralModule
from backend.indicators.orderflow.module import OrderFlowModule
from backend.signals.engine import SignalEngine
from backend.backtest.config import BacktestConfig
from backend.backtest.simulator import TradeSimulator, SimulatedTrade
from backend.backtest.metrics import BacktestMetrics
from backend.backtest.report import ReportGenerator
from backend.backtest.data_loader import DataLoader
from backend.backtest.indicator_availability import check_indicators_available
from backend.signals.models import BacktestInvalidStrategyError

if TYPE_CHECKING:
    from backend.storage.database import Database

logger = logging.getLogger("backtest.replay")
fast_profile_logger = logging.getLogger("backtest.fast_profile")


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
    - "full"   : RETIRADO — fail-loud (ver `_setup_modules_full`). Instanciaba
                 DepthModule (Módulo 3.2 legacy), que corre en wall-clock y
                 produce salida no determinística. Para Depth en backtest usar
                 el motor Nautilus (Cribado/Replay Nautilus).
    """

    def __init__(self) -> None:
        self.logger = logging.getLogger("backtest.replay")

    async def run(
        self,
        config: BacktestConfig,
        strategies_dir: str,
        db: Optional["Database"] = None,
        data_cache: Optional[dict] = None,
        cache_builder: Any = None,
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
                        f"Sin datos de profundidad para modo 'full'. NOTA: el modo "
                        f"'full' está RETIRADO (fail-loud, ver _setup_modules_full) "
                        f"— grabar más datos con DepthHFRecorder no lo habilita. "
                        f"Usá --mode precise (sin Módulo 3.2) o el motor Nautilus "
                        f"(Cribado/Replay Nautilus) para señales de Depth."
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
        # - fast: 300s (5m). En fast no existen indicadores nativos de 1m; el
        #         timeframe mínimo del sistema es 5m, así que evaluar cada 60s
        #         solo repite trabajo 5 veces sin cambiar señales/indicadores.
        # - precise/full: 5s (fidelidad scalping real)
        if config.mode == "fast":
            config.indicator_update_interval = 300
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
        signal_engine.set_backtest_mode(True, mode_str=config.mode)
        signal_engine.trigger_evaluator._freshness_tracker = None  # sin frescura en backtest
        signal_engine.exit_manager._freshness_tracker = None       # sin frescura en backtest (fix: SL/TP gate)
        signal_engine.load_strategies_from_dir(strategies_dir)
        if config.force_enabled:
            for s in signal_engine.strategies.values():
                s.enabled = True

        # Gate estricto: abortar si alguna estrategia referencia indicadores
        # que no son computables en el modo de backtest elegido.
        # - fast: vectorizado puro → sin process_trade() → muchos indicadores bloqueados.
        # - precise/full: trade-aware → process_trade() tick por tick → casi todo desbloqueado.
        # Si se ejecuta una estrategia específica, el gate solo la audita a ella.
        # Las demás estrategias cargadas (no activas) no deben bloquear el backtest.
        _gate_strategy_names: set[str] | None = None
        if config.strategy_name and config.strategy_name in signal_engine.strategies:
            _gate_strategy_names = {config.strategy_name}
        refs = signal_engine.get_referenced_indicators_by_module(
            strategy_names=_gate_strategy_names,
        )
        # Calculamos has_liqs aquí para el gate; se recalcula luego para el replay.
        _has_liqs_for_gate = loader.has_liquidations(
            config.date_from, config.date_to, config.symbol
        )
        # precise y full son trade-aware: llaman process_trade() en el replay
        _trade_aware_mode = config.mode in ("precise", "full")
        unavailable = check_indicators_available(
            refs,
            has_liquidation_data=_has_liqs_for_gate,
            trade_aware=_trade_aware_mode,
        )
        if unavailable:
            offender_list = "\n".join(f"  - {k}" for k in unavailable)
            mode_desc = (
                "trade-aware (precise/full llaman process_trade() tick por tick)"
                if _trade_aware_mode
                else "vectorizado (fast usa klines, sin process_trade())"
            )
            raise BacktestInvalidStrategyError(
                f"La estrategia referencia indicadores no computables en modo {config.mode} "
                f"({mode_desc}):\n"
                f"{offender_list}\n"
                "Quitá esas condiciones de la estrategia o usá un modo compatible."
            )

        if config.mode == "fast":
            general_mod = registry.get_module("general")
            orderflow_mod = registry.get_module("orderflow")
            # refs ya calculado arriba — reutilizar
            if general_mod is not None and hasattr(general_mod, "configure_fast_backtest"):
                general_mod.configure_fast_backtest(refs.get("general", set()))
            if orderflow_mod is not None and hasattr(orderflow_mod, "configure_fast_backtest"):
                orderflow_mod.configure_fast_backtest(refs.get("orderflow", set()))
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

        # 5. Verificar disponibilidad de liquidaciones (independiente del modo)
        # Reutilizamos el resultado del gate de indicadores calculado arriba.
        has_liqs = _has_liqs_for_gate
        if has_liqs:
            self.logger.info(
                "Liquidaciones disponibles para el rango — los indicadores liq_* se computarán."
            )
        else:
            self.logger.warning(
                "Sin datos de liquidaciones para %s [%s → %s]. "
                "Los indicadores liq_* quedarán None. "
                "Iniciá el backend en live y grabá con LiquidationRecorder para acumular datos.",
                config.symbol, config.date_from, config.date_to,
            )

        # 5b. Replay según modo
        self.logger.info(
            "Iniciando replay [%s] %s → %s | modo=%s",
            config.symbol, config.date_from, config.date_to, config.mode,
        )

        if config.mode == "fast":
            await self._replay_fast(
                config, loader, registry, signal_engine, sim,
                data_cache=data_cache, has_liquidations=has_liqs,
            )
        elif config.mode == "full":
            await self._replay_full(
                config, loader, registry, signal_engine, sim,
                has_liquidations=has_liqs,
            )
        else:
            await self._replay_precise(
                config, loader, registry, signal_engine, sim,
                data_cache=data_cache, has_liquidations=has_liqs,
                cache_builder=cache_builder,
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
        """Crea registry con módulos General y OrderFlow para backtest.

        Nota: _backtest_vectorized se aplica SOLO en modo fast.
        En precise/full se activa el replay trade-aware que llama process_trade()
        tick por tick, por lo que _backtest_vectorized queda False.
        """
        stub = _BacktestRESTStub()
        registry = IndicatorRegistry()
        general_mod = GeneralModule(stub)
        general_mod._backtest_mode = True  # suprimir spam de logs por ciclo
        orderflow_mod = OrderFlowModule(registry=registry)
        registry.register_module(general_mod)
        registry.register_module(orderflow_mod)
        return registry, general_mod, orderflow_mod

    async def _setup_modules_full(self):
        """Crea registry con General + OrderFlow + DepthModule para modo full.

        RETIRADO — fail-loud. El modo 'full' instancia DepthModule (Módulo 3.2
        legacy), que corre en wall-clock: backend/indicators/depth/module.py
        usa time.monotonic()/time.time() sin guard _backtest_mode en ~13
        detectores. Eso produce una salida NO determinística e INFIEL al
        contrato de fidelidad del proyecto (mismo código+datos+config debe dar
        métricas bit-exact — ver CLAUDE.md § "Fidelity Backtester ↔
        Live/Paper/Real"). El Módulo 3.2 legacy sigue vivo solo para live/AI
        Analysis Engine, nunca para backtest.

        Para señales de Depth en backtest/live usar el motor Nautilus
        (canónico): Cribado (cache) o Replay Nautilus, con los actores
        DOM/WALLS/STACKING/EXHAUSTION (SCREENING-only) vía
        scripts/run_backtest_nautilus.py. Ver docs/BACKTEST_INDICATOR_TIERS.md
        y docs/NAUTILUS_STATUS.md.
        """
        raise RuntimeError(
            "Modo 'full' del backtester legacy RETIRADO: instancia DepthModule "
            "(Módulo 3.2), que corre en wall-clock (time.monotonic()/time.time() "
            "sin guard _backtest_mode) y produce una salida NO determinística e "
            "INFIEL — viola el contrato de fidelidad del proyecto (ver CLAUDE.md "
            "§ 'Fidelity Backtester ↔ Live/Paper/Real'). Para señales de Depth en "
            "backtest usá el motor Nautilus (Cribado o Replay Nautilus, actores "
            "DOM/WALLS/STACKING/EXHAUSTION SCREENING-only) vía "
            "scripts/run_backtest_nautilus.py. Ver docs/BACKTEST_INDICATOR_TIERS.md."
        )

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
        has_liquidations: bool = False,
    ) -> None:
        """Replay usando klines de 1 minuto.

        Estrategia vectorizada: NO llama process_trade() por cada kline (era el
        cuello de botella). En su lugar acumula buy_vol/sell_vol/pv_sum/ohlc por
        timeframe y solo llama on_period_close() al cerrar cada barra, igual que
        _replay_precise pero con klines en vez de aggTrades.
        """
        import numpy as np

        # Inicializar módulos
        general = registry.get_module("general")
        orderflow = registry.get_module("orderflow")
        await general.initialize_for_backtest()
        await orderflow.initialize_for_backtest(has_liquidation_data=has_liquidations)

        # Usar caché si está disponible (evita I/O repetido en el LLM generator loop)
        if data_cache is not None and "klines" in data_cache:
            df = data_cache["klines"]
            self.logger.info("Usando klines desde caché en memoria (%d filas).", len(df))
        else:
            df = loader.load_klines_1m(config.date_from, config.date_to, config.symbol)
        if df.empty:
            self.logger.warning("DataFrame de klines vacío.")
            return

        # Cargar liquidaciones si están disponibles
        liq_arr_ts: "np.ndarray | None" = None
        liq_arr_price: "np.ndarray | None" = None
        liq_arr_qty: "np.ndarray | None" = None
        liq_arr_side: "list[str] | None" = None
        liq_idx: int = 0
        if has_liquidations:
            df_liq = loader.load_liquidations(config.date_from, config.date_to, config.symbol)
            if not df_liq.empty:
                liq_arr_ts = df_liq["timestamp"].values.astype(np.int64)
                liq_arr_price = df_liq["price"].values.astype(np.float64)
                liq_arr_qty = df_liq["quantity"].values.astype(np.float64)
                liq_arr_side = df_liq["side"].tolist()
                self.logger.info(
                    "Liquidaciones cargadas para modo fast: %d eventos", len(liq_arr_ts)
                )
            else:
                self.logger.warning(
                    "Archivos de liquidaciones existen pero están vacíos para el rango %s → %s",
                    config.date_from, config.date_to,
                )

        total = len(df)
        self.logger.info("Procesando %d klines (modo vectorizado)...", total)

        # Convertir a numpy para acceso O(1)
        open_time_arr  = df["open_time"].values.astype(np.int64)
        close_time_arr = df["close_time"].values.astype(np.int64)
        open_arr   = df["open"].values.astype(np.float64)
        high_arr   = df["high"].values.astype(np.float64)
        low_arr    = df["low"].values.astype(np.float64)
        close_arr  = df["close"].values.astype(np.float64)
        vol_arr    = df["volume"].values.astype(np.float64)
        if "taker_buy_volume" in df.columns:
            tbv_arr = df["taker_buy_volume"].values.astype(np.float64)
        else:
            tbv_arr = vol_arr * 0.5
        del df

        # Acumuladores por timeframe
        def _new_acc() -> dict:
            return {
                "buy_vol": 0.0, "sell_vol": 0.0, "pv_sum": 0.0,
                "count": 0, "open": 0.0, "high": -1e18, "low": 1e18,
            }

        tf_ps: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}
        tf_acc: dict[str, dict] = {tf: _new_acc() for tf in TIMEFRAMES}

        self._last_timestamp = 0
        last_eval_ts = 0
        last_price = 0.0
        prev_day = -1
        ts_ms = 0  # guard

        # Profiling fino del modo fast: medir en qué bloque se va el tiempo real.
        prof = {
            "period_close": 0.0,
            "exit_checks": 0.0,
            "signal_eval": 0.0,
            "daily_reset": 0.0,
        }
        prof_counts = {
            "period_close_calls": 0,
            "signal_eval_calls": 0,
            "daily_reset_calls": 0,
        }

        for idx in range(total):
            ts_open  = int(open_time_arr[idx])
            ts_ms    = int(close_time_arr[idx])
            self._last_timestamp = ts_ms

            price_open  = float(open_arr[idx])
            price_high  = float(high_arr[idx])
            price_low   = float(low_arr[idx])
            price_close = float(close_arr[idx])
            volume      = float(vol_arr[idx])
            buy_vol     = float(tbv_arr[idx])
            sell_vol    = max(0.0, volume - buy_vol)
            pv_sum      = price_close * volume  # aproximación con close

            # -- Inyectar liquidaciones que caen ANTES o EN este kline --
            if liq_arr_ts is not None:
                while liq_idx < len(liq_arr_ts) and liq_arr_ts[liq_idx] <= ts_ms:
                    liq_event = {
                        "timestamp": int(liq_arr_ts[liq_idx]),
                        "price": float(liq_arr_price[liq_idx]),
                        "quantity": float(liq_arr_qty[liq_idx]),
                        "side": liq_arr_side[liq_idx],
                    }
                    try:
                        await registry.process_liquidation(liq_event)
                    except Exception as exc:
                        self.logger.debug("Error process_liquidation (fast): %s", exc)
                    liq_idx += 1

            # -- Detectar cierres de periodos --
            _t_period = time.perf_counter()
            for tf, dur_s in TIMEFRAMES.items():
                dur_ms = dur_s * 1000
                new_ps = (ts_open // dur_ms) * dur_ms

                if tf_ps[tf] == 0:
                    tf_ps[tf] = new_ps

                if new_ps > tf_ps[tf]:
                    # Flush acumulador del periodo que cierra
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
                            "oi":               0.0,
                        }
                        prof_counts["period_close_calls"] += 1
                        try:
                            await registry.on_period_close(tf, data, float(tf_ps[tf]))
                        except Exception as exc:
                            self.logger.debug("Error on_period_close [%s]: %s", tf, exc)

                    # Nuevo periodo — iniciar acumulador
                    tf_ps[tf] = new_ps
                    tf_acc[tf] = {
                        "buy_vol": buy_vol, "sell_vol": sell_vol, "pv_sum": pv_sum,
                        "count": 1, "open": price_open, "high": price_high, "low": price_low,
                    }
                else:
                    # Mismo periodo — acumular
                    acc = tf_acc[tf]
                    if acc["count"] == 0:
                        acc["open"]  = price_open
                        acc["high"]  = price_high
                        acc["low"]   = price_low
                    else:
                        if price_high > acc["high"]: acc["high"] = price_high
                        if price_low  < acc["low"]:  acc["low"]  = price_low
                    acc["buy_vol"]  += buy_vol
                    acc["sell_vol"] += sell_vol
                    acc["pv_sum"]   += pv_sum
                    acc["count"]    += 1
            prof["period_close"] += (time.perf_counter() - _t_period) * 1000.0

            # -- ExitManager: chequear SL/TP/trailing con low/high/close --
            _t_exit = time.perf_counter()
            if signal_engine._current_position is not None:
                for check_price in (price_low, price_high, price_close):
                    sim.on_price_update(check_price, ts_ms)
                    fully_closed = await self._check_exit_at_price(
                        signal_engine, sim, check_price, ts_ms,
                    )
                    if fully_closed:
                        break
            else:
                sim.on_price_update(price_close, ts_ms)
            prof["exit_checks"] += (time.perf_counter() - _t_exit) * 1000.0

            # -- Reinicio diario a medianoche UTC --
            _t_reset = time.perf_counter()
            day = ts_open // 86_400_000
            if day != prev_day and prev_day != -1:
                await registry.reset_daily()
                signal_engine.reset_daily()
                prof_counts["daily_reset_calls"] += 1
            prev_day = day
            prof["daily_reset"] += (time.perf_counter() - _t_reset) * 1000.0

            # -- Evaluar señales según intervalo configurado --
            elapsed_since_eval = (ts_ms - last_eval_ts) / 1000
            if elapsed_since_eval >= config.indicator_update_interval:
                _t_eval = time.perf_counter()
                await signal_engine.evaluate(float(ts_ms))
                last_eval_ts = ts_ms
                prof["signal_eval"] += (time.perf_counter() - _t_eval) * 1000.0
                prof_counts["signal_eval_calls"] += 1

            last_price = price_close

            if idx % 5000 == 0 and idx > 0:
                self.logger.info(
                    "  Progreso: %d/%d klines (%.1f%%) | Capital: $%.2f | Trades: %d",
                    idx, total, idx / total * 100, sim.capital, len(sim.trade_history)
                )

            # Ceder al event loop cada 1000 klines
            if idx % 1000 == 0:
                await asyncio.sleep(0)

        # Cerrar periodos abiertos al final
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
                    "oi":               0.0,
                }
                prof_counts["period_close_calls"] += 1
                try:
                    await registry.on_period_close(tf, data, float(tf_ps[tf]))
                except Exception as exc:
                    self.logger.debug("Error on_period_close final [%s]: %s", tf, exc)

        # Evaluación final — ts_ms inicializado a 0 antes del loop como guard
        if ts_ms:
            _t_eval = time.perf_counter()
            await signal_engine.evaluate(float(ts_ms))
            prof["signal_eval"] += (time.perf_counter() - _t_eval) * 1000.0
            prof_counts["signal_eval_calls"] += 1

        total_profile_ms = sum(prof.values())
        fast_profile_logger.info(
            "[FAST-PROFILE] total=%.2fms | period_close=%.2fms (%d calls) | "
            "signal_eval=%.2fms (%d calls) | exit_checks=%.2fms | daily_reset=%.2fms (%d calls)",
            total_profile_ms,
            prof["period_close"], prof_counts["period_close_calls"],
            prof["signal_eval"], prof_counts["signal_eval_calls"],
            prof["exit_checks"],
            prof["daily_reset"], prof_counts["daily_reset_calls"],
        )

    # ── Replay precise (aggTrades vectorizado) ───────────────────────────

    async def _replay_precise(
        self,
        config: BacktestConfig,
        loader: DataLoader,
        registry: IndicatorRegistry,
        signal_engine: SignalEngine,
        sim: TradeSimulator,
        data_cache: Optional[dict] = None,
        has_liquidations: bool = False,
        cache_builder: Any = None,
    ) -> None:
        """Replay aggTrades trade-aware: llama process_trade_sync() tick por tick.

        Estrategia híbrida: las estadísticas de segmento (buy_vol/sell_vol/vwap/etc.)
        se siguen calculando con numpy para on_period_close(). Los trades individuales
        se envían a process_trade_sync() para alimentar los calculadores que necesitan
        datos tick-by-tick (footprint, trapped, sweep, imbalance, absorption, VP 4h/1D/1W).

        La iteración usa slices numpy directamente para minimizar overhead Python:
        ~72k trades/s → ~2 min para 7 días de aggTrades.

        Doble conteo evitado: los módulos NO tienen _backtest_vectorized=True, por lo
        que on_period_close_sync() no inyecta precomputed_delta en los buffers —
        esos ya tienen datos reales acumulados por process_trade_sync().
        """
        import os
        import numpy as np
        import pandas as pd

        general = registry.get_module("general")
        orderflow = registry.get_module("orderflow")
        await general.initialize_for_backtest()
        await orderflow.initialize_for_backtest(has_liquidation_data=has_liquidations)

        # TRADE-AWARE: desactivar el flag que inyecta datos vectorizados pre-close.
        # Con process_trade_sync() activo, los sub-calculadores tienen datos reales.
        # on_period_close_sync() no debe sobrescribirlos con precomputed_delta.
        if hasattr(orderflow, "_backtest_vectorized"):
            orderflow._backtest_vectorized = False
        # Reactivar sweep/burst/absorption_cluster que initialize_for_backtest setea a None:
        # en modo trade-aware process_trade_sync() los alimenta normalmente.
        # No es necesario quitarlos del registro — se sobreescribirán en el primer trade.

        # Cargar OI history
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

        BASE_MS = 300_000  # 5 minutos en ms

        # Estado por timeframe — persiste entre días
        tf_ps: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}

        def _new_acc() -> dict:
            return {
                "buy_vol": 0.0, "sell_vol": 0.0, "pv_sum": 0.0,
                "count": 0, "open": 0.0, "high": -1e18, "low": 1e18,
            }

        tf_acc: dict[str, dict] = {tf: _new_acc() for tf in TIMEFRAMES}

        last_eval_ts = 0
        prev_day     = -1
        last_price   = 0.0
        ts_last      = 0
        seg_global   = 0  # contador global de segmentos para logs y asyncio.sleep

        # Cargar liquidaciones para el modo precise (todo el rango en numpy)
        liq_arr_ts_p: "np.ndarray | None" = None
        liq_arr_price_p: "np.ndarray | None" = None
        liq_arr_qty_p: "np.ndarray | None" = None
        liq_arr_side_p: "list[str] | None" = None
        liq_idx_p: int = 0
        if has_liquidations:
            df_liq_p = loader.load_liquidations(config.date_from, config.date_to, config.symbol)
            if not df_liq_p.empty:
                liq_arr_ts_p = df_liq_p["timestamp"].values.astype(np.int64)
                liq_arr_price_p = df_liq_p["price"].values.astype(np.float64)
                liq_arr_qty_p = df_liq_p["quantity"].values.astype(np.float64)
                liq_arr_side_p = df_liq_p["side"].tolist()
                self.logger.info(
                    "Liquidaciones cargadas para modo precise: %d eventos", len(liq_arr_ts_p)
                )

        # Decidir fuente de datos: caché (rango corto, LLM generator) o streaming día a día
        if data_cache is not None and "agg_trades" in data_cache:
            df_cached = data_cache["agg_trades"]
            self.logger.info("Usando aggTrades desde caché en memoria (%d filas).", len(df_cached))
            days_iter = [("cached", df_cached)]
        else:
            days_iter = loader.iter_agg_trades_by_day(
                config.date_from, config.date_to, config.symbol
            )

        for day_label, df in days_iter:
            if df.empty:
                continue

            total_day = len(df)
            self.logger.info("Procesando %s — %d aggTrades...", day_label, total_day)

            ts_arr    = df["timestamp"].values.astype(np.int64)
            price_arr = df["price"].values.astype(np.float64)
            qty_arr   = df["quantity"].values.astype(np.float64)
            ibm_arr   = df["is_buyer_maker"].values.astype(bool)
            del df  # liberar RAM del día anterior antes de procesar el siguiente

            seg_ids = (ts_arr // BASE_MS) * BASE_MS
            changes = np.where(np.diff(seg_ids) != 0)[0] + 1
            seg_s = np.concatenate([[0], changes])
            seg_e = np.concatenate([changes, [total_day]])
            n_segs = len(seg_s)

            for seg_i in range(n_segs):
                s = int(seg_s[seg_i])
                e = int(seg_e[seg_i])

                price_sl = price_arr[s:e]
                qty_sl   = qty_arr[s:e]
                ibm_sl   = ibm_arr[s:e]
                ts_first = int(ts_arr[s])
                ts_last  = int(ts_arr[e - 1])

                buy_mask = ~ibm_sl
                buy_vol  = float(qty_sl[buy_mask].sum())
                sell_vol = float(qty_sl[ibm_sl].sum())
                pv_sum   = float((price_sl * qty_sl).sum())
                seg_high = float(price_sl.max())
                seg_low  = float(price_sl.min())
                seg_open = float(price_sl[0])
                seg_close= float(price_sl[-1])

                # -- Inyectar liquidaciones que caen ANTES o EN este segmento --
                if liq_arr_ts_p is not None:
                    while liq_idx_p < len(liq_arr_ts_p) and liq_arr_ts_p[liq_idx_p] <= ts_last:
                        liq_event = {
                            "timestamp": int(liq_arr_ts_p[liq_idx_p]),
                            "price": float(liq_arr_price_p[liq_idx_p]),
                            "quantity": float(liq_arr_qty_p[liq_idx_p]),
                            "side": liq_arr_side_p[liq_idx_p],
                        }
                        try:
                            await registry.process_liquidation(liq_event)
                        except Exception as exc:
                            self.logger.debug("Error process_liquidation (precise): %s", exc)
                        liq_idx_p += 1

                # MAE/MFE + ExitManager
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

                        tf_ps[tf]  = new_ps
                        await self._open_footprint_period(registry, tf, tf_ps[tf])
                        tf_acc[tf] = {
                            "buy_vol":  buy_vol,  "sell_vol": sell_vol,
                            "pv_sum":   pv_sum,   "count":    e - s,
                            "open":     seg_open, "high":     seg_high, "low": seg_low,
                        }
                    else:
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

                # ── Replay trade-aware: procesar trades del segmento tick por tick ──
                # Los períodos ya están abiertos (open_footprint_period fue llamado
                # en el bloque de cierres de período de arriba). Iterar el slice
                # numpy directamente para minimizar overhead Python.
                if general is not None and orderflow is not None:
                    ts_sl = ts_arr[s:e]
                    for i in range(e - s):
                        trade_event = {
                            "timestamp": int(ts_sl[i]),
                            "price":     float(price_sl[i]),
                            "quantity":  float(qty_sl[i]),
                            "is_buyer_maker": bool(ibm_sl[i]),
                        }
                        general.process_trade_sync(trade_event)
                        orderflow.process_trade_sync(trade_event)

                # Hook: registrar segmento en cache (OHLC para exit checks en
                # cache replay). Va ANTES de daily_reset/evaluate para que el
                # orden cronológico de eventos sea correcto.
                if cache_builder is not None:
                    cache_builder.record_segment(
                        ts_first=ts_first,
                        ts_last=ts_last,
                        seg_high=seg_high,
                        seg_low=seg_low,
                        seg_close=seg_close,
                    )

                # Reinicio diario
                day = ts_last // 86_400_000
                if day != prev_day and prev_day != -1:
                    await registry.reset_daily()
                    signal_engine.reset_daily()
                    if cache_builder is not None:
                        cache_builder.record_daily_reset()
                prev_day = day

                # Evaluar señales según intervalo configurado
                elapsed = (ts_last - last_eval_ts) / 1000
                if elapsed >= config.indicator_update_interval:
                    await signal_engine.evaluate(float(ts_last))
                    last_eval_ts = ts_last
                    if cache_builder is not None:
                        # Snapshot del registry post-evaluate (los indicators
                        # ya tienen el estado que el signal_engine acaba de ver).
                        cache_builder.record_evaluate(
                            ts=ts_last,
                            snapshot=registry.get_snapshot(),
                        )

                sim.on_price_update(seg_close, ts_last)
                last_price = seg_close
                self._last_timestamp = ts_last
                seg_global += 1

                if seg_global % 500 == 0:
                    await asyncio.sleep(0)

                if seg_global % 2000 == 0 and seg_global > 0:
                    self.logger.info(
                        "  [%s] seg=%d | Capital: $%.2f | Ops: %d",
                        day_label, seg_global, sim.capital, len(sim.trade_history),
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
        has_liquidations: bool = False,
    ) -> None:
        """Replay trade-aware entrelazando aggTrades, depth snapshots 1s y liquidaciones.

        Para cada snapshot de depth:
          - Reconstruye dict {bids: [[p,q],...], asks: [[p,q],...], timestamp: ms}
          - Llama registry.process_depth() → activa BookTracker + Módulo 3.2

        Para cada liquidación:
          - Llama registry.process_liquidation() → activa LiquidationTracker

        Para cada aggTrade:
          - Llama process_trade_sync() tick por tick (trade-aware, igual que precise).
          - También acumula estadísticas del segmento (numpy) para on_period_close().
        """
        import numpy as np
        import pandas as pd
        import os

        # TRADE-AWARE (full): desactivar inyección vectorizada pre-close en orderflow.
        # _setup_modules_full() ya llamó initialize_for_backtest() que setea
        # _backtest_vectorized=True. Lo revertimos para que process_trade_sync()
        # acumule datos reales y on_period_close_sync() no los sobrescriba.
        orderflow_mod_full = registry.get_module("orderflow")
        if orderflow_mod_full is not None and hasattr(orderflow_mod_full, "_backtest_vectorized"):
            orderflow_mod_full._backtest_vectorized = False
        general_mod_full = registry.get_module("general")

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

        # Cargar liquidaciones para modo full
        liq_arr_ts_f: "np.ndarray | None" = None
        liq_arr_price_f: "np.ndarray | None" = None
        liq_arr_qty_f: "np.ndarray | None" = None
        liq_arr_side_f: "list[str] | None" = None
        liq_idx_f: int = 0
        if has_liquidations:
            df_liq_f = loader.load_liquidations(config.date_from, config.date_to, config.symbol)
            if not df_liq_f.empty:
                liq_arr_ts_f = df_liq_f["timestamp"].values.astype(np.int64)
                liq_arr_price_f = df_liq_f["price"].values.astype(np.float64)
                liq_arr_qty_f = df_liq_f["quantity"].values.astype(np.float64)
                liq_arr_side_f = df_liq_f["side"].tolist()
                self.logger.info(
                    "Liquidaciones cargadas para modo full: %d eventos", len(liq_arr_ts_f)
                )
            else:
                self.logger.warning(
                    "Archivos de liquidaciones existen pero están vacíos para el rango %s → %s",
                    config.date_from, config.date_to,
                )

        total_trades = len(df_trades)
        total_depth = len(df_depth) if not df_depth.empty else 0
        total_liqs = len(liq_arr_ts_f) if liq_arr_ts_f is not None else 0
        self.logger.info(
            "Procesando %d aggTrades + %d depth snapshots + %d liquidaciones (modo full)...",
            total_trades,
            total_depth,
            total_liqs,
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

            # ── Inyectar liquidaciones que caen ANTES o EN este segmento ──
            if liq_arr_ts_f is not None:
                while liq_idx_f < len(liq_arr_ts_f) and liq_arr_ts_f[liq_idx_f] <= ts_last:
                    liq_event = {
                        "timestamp": int(liq_arr_ts_f[liq_idx_f]),
                        "price": float(liq_arr_price_f[liq_idx_f]),
                        "quantity": float(liq_arr_qty_f[liq_idx_f]),
                        "side": liq_arr_side_f[liq_idx_f],
                    }
                    try:
                        await registry.process_liquidation(liq_event)
                    except Exception as exc:
                        self.logger.debug("Error process_liquidation (full): %s", exc)
                    liq_idx_f += 1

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
                    await self._open_footprint_period(registry, tf, tf_ps[tf])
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
                    await self._open_footprint_period(registry, tf, tf_ps[tf])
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

            # ── Replay trade-aware (full): procesar trades del segmento tick por tick ──
            if general_mod_full is not None and orderflow_mod_full is not None:
                ts_sl_f = ts_arr[s:e]
                for i in range(e - s):
                    trade_event_f = {
                        "timestamp": int(ts_sl_f[i]),
                        "price":     float(price_sl[i]),
                        "quantity":  float(qty_sl[i]),
                        "is_buyer_maker": bool(ibm_sl[i]),
                    }
                    general_mod_full.process_trade_sync(trade_event_f)
                    orderflow_mod_full.process_trade_sync(trade_event_f)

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
