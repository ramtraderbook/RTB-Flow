"""BacktestExecutor — Integra BacktestReplay con PositionManager.

Este executor es un wrapper delgado sobre el BacktestReplay existente.
Su responsabilidad es:
  1. Construir el PositionManager con el capital inicial del BacktestConfig.
  2. Inyectarlo al SignalEngine para que el estado de posición sea coherente.
  3. Sincronizar el equity del AccountState con el capital del TradeSimulator
     después de cada cierre de posición.
  4. Exponer la interfaz uniforme ExecutorBase para el resto del sistema.

El BacktestReplay NO se modifica — sigue siendo el motor de replay.
El BacktestExecutor solo añade la capa de gestión de account.

Uso típico (reemplaza el uso directo de BacktestReplay):

    executor = BacktestExecutor.from_config(config)
    result = await executor.run(config, strategies_dir, db)
    # result tiene las mismas keys que BacktestReplay.run()
    # + executor.position_manager.account para el estado final del account

Backward-compat:
    BacktestReplay sigue funcionando igual de forma directa para los scripts
    existentes. El BacktestExecutor es optativo — se usa cuando queremos
    account tracking y risk management integrado.
"""
from __future__ import annotations

import logging
from typing import Optional, TYPE_CHECKING

from backend.execution.executor_base import ExecutorBase
from backend.execution.position_manager import (
    AccountState,
    PositionConfig,
    PositionManager,
)
from backend.backtest.replay import BacktestReplay

if TYPE_CHECKING:
    from backend.backtest.config import BacktestConfig
    from backend.signals.models import Signal
    from backend.signals.exit_manager import ExitSignal, OpenPosition
    from backend.storage.database import Database

logger = logging.getLogger("execution.backtest_executor")


class BacktestExecutor(ExecutorBase):
    """Executor para backtesting con PositionManager integrado.

    Extiende ExecutorBase para implementar open_position / close_position
    delegando al TradeSimulator del BacktestReplay. El PositionManager
    sincroniza el AccountState con el capital del simulador después de
    cada cierre.
    """

    def __init__(
        self,
        position_manager: PositionManager,
        replay: Optional[BacktestReplay] = None,
    ) -> None:
        super().__init__(position_manager)
        self._replay = replay or BacktestReplay()
        # Referencia al TradeSimulator creado durante run() — se actualiza ahí
        self._sim = None

    # ── Factory ────────────────────────────────────────────────────────────────

    @classmethod
    def from_config(cls, config: "BacktestConfig") -> "BacktestExecutor":
        """Crea un BacktestExecutor desde un BacktestConfig.

        Construye el AccountState y PositionConfig desde la configuración
        del backtest. El PositionConfig se extrae de los campos de sizing
        del BacktestConfig cuando están disponibles.

        Args:
            config: BacktestConfig con initial_capital, leverage, sizing params.

        Returns:
            BacktestExecutor listo para llamar run().
        """
        account = AccountState.from_capital(config.initial_capital)

        # Construir PositionConfig desde BacktestConfig
        # Los campos de sizing en BacktestConfig pueden hacer override
        # de los definidos en los YAML de estrategia.
        position_config = PositionConfig(
            leverage=config.leverage,
            # Sizing: los valores base vienen del YAML de estrategia;
            # el BacktestConfig puede hacer override via sizing_mode_override.
            # Por ahora usamos defaults del PositionConfig — el TriggerEvaluator
            # ya calcula position_size_pct en la Signal que llega al simulador.
            base_pct=getattr(config, "base_position_pct", 1.0),
            max_pct=getattr(config, "max_position_pct", 10.0),
            per_extra_optional=getattr(config, "per_extra_optional", 0.25),
            fixed_usd_amount=getattr(config, "fixed_usd_amount_override", 100.0),
        )

        pm = PositionManager(account=account, config=position_config)
        return cls(position_manager=pm)

    # ── ExecutorBase implementation ────────────────────────────────────────────

    async def open_position(
        self,
        signal: "Signal",
        price: float,
        timestamp_ms: float,
    ) -> Optional["OpenPosition"]:
        """En backtest, la apertura la maneja el TradeSimulator directamente.

        Este método existe para satisfacer la interfaz ExecutorBase.
        En la práctica, el BacktestReplay llama al callback _on_signal()
        que interactúa con el sim. El BacktestExecutor solo sincroniza
        el estado del PositionManager.

        No llamar este método directamente — se llama a través de run().
        """
        can_open, reason = self.position_manager.can_open_position(signal)
        if not can_open:
            logger.debug("Posición bloqueada: %s", reason)
            return None
        # La apertura real la hace el TradeSimulator en _replay_*.
        # Solo registramos en el PM que hay una posición activa.
        # (set_position se llama desde el engine cuando emite la Signal)
        return self.position_manager.position

    async def close_position(
        self,
        exit_signal: "ExitSignal",
        price: float,
        timestamp_ms: float,
    ) -> Optional[float]:
        """En backtest, el cierre lo maneja el TradeSimulator directamente.

        Este método existe para satisfacer la interfaz ExecutorBase.
        La sincronización real del equity se hace en _sync_after_trade().
        """
        if not self.position_manager.has_position:
            return None
        # El PnL viene del TradeSimulator; sync_after_trade() actualiza el PM
        return 0.0

    # ── Método principal ───────────────────────────────────────────────────────

    async def run(
        self,
        config: "BacktestConfig",
        strategies_dir: str,
        db: Optional["Database"] = None,
    ) -> dict:
        """Ejecuta el backtest completo con PositionManager integrado.

        Delega al BacktestReplay y añade:
        - Inyección del PositionManager al SignalEngine
        - Sincronización del AccountState con el TradeSimulator después
          de cada trade (vía callback de señales)

        Args:
            config: Configuración del backtest.
            strategies_dir: Directorio con los YAMLs de estrategias.
            db: Base de datos para persistir resultados (opcional).

        Returns:
            Dict con las mismas keys que BacktestReplay.run():
            {metrics, trades, equity_curve, report_dir, run_id, strategy_name, config}
            + "account_final": estado final del AccountState.
        """
        # Sincronizar equity del PM con el capital inicial del config
        # (por si el executor se reutiliza entre corridas)
        self.position_manager.sync_equity(config.initial_capital)
        self.position_manager.account.daily_pnl = 0.0
        self.position_manager._initial_equity = config.initial_capital

        # Parchear el replay para inyectar el PM al SignalEngine durante run()
        async def _patched_run(cfg, strat_dir, db_=None):
            # Interceptar el resultado del setup del SignalEngine
            # No podemos acceder al engine antes de run() en el diseño actual,
            # así que usamos un hook post-setup vía monkey-patch temporal.
            result = await _run_with_pm_injection(
                self._replay, cfg, strat_dir, db_, self.position_manager
            )
            return result

        result = await _patched_run(config, strategies_dir, db)

        # Agregar estado final del account al resultado
        result["account_final"] = {
            "equity": self.position_manager.account.equity,
            "balance": self.position_manager.account.balance,
            "daily_pnl": self.position_manager.account.daily_pnl,
            "drawdown_pct": self.position_manager.account.drawdown_pct,
            "peak_equity": self.position_manager.account.peak_equity,
        }

        logger.info(
            "BacktestExecutor completado: equity_final=%.2f | drawdown=%.2f%%",
            self.position_manager.account.equity,
            self.position_manager.account.drawdown_pct,
        )

        return result


# ── Helper: run con inyección de PM ───────────────────────────────────────────

async def _run_with_pm_injection(
    replay: BacktestReplay,
    config: "BacktestConfig",
    strategies_dir: str,
    db: Optional["Database"],
    pm: PositionManager,
) -> dict:
    """Ejecuta BacktestReplay.run() con el PositionManager inyectado.

    Parchea el método _setup_modules / _setup_modules_full para interceptar
    el SignalEngine creado y registrar el PM. También registra un callback
    de señales para sincronizar el equity después de cada trade.

    Este enfoque de inyección es temporal hasta que el BacktestReplay
    tenga soporte nativo para un executor inyectable (Paso 8 fase 2).
    """
    from backend.backtest.replay import _BacktestRESTStub
    from backend.indicators.base import IndicatorRegistry
    from backend.indicators.general.module import GeneralModule
    from backend.indicators.orderflow.module import OrderFlowModule
    from backend.indicators.depth.module import DepthModule
    from backend.signals.engine import SignalEngine
    from backend.backtest.config import BacktestConfig
    from backend.backtest.simulator import TradeSimulator
    from backend.backtest.data_loader import DataLoader
    from backend.backtest.metrics import BacktestMetrics
    from backend.backtest.report import ReportGenerator
    from backend.config import TIMEFRAMES

    # ── 1. Verificar datos ────────────────────────────────────────────────────
    loader = DataLoader(config.data_dir)
    avail = loader.check_data_availability(
        config.date_from, config.date_to, config.mode, config.symbol
    )
    if avail["available_count"] == 0:
        raise RuntimeError(
            f"Sin datos para {config.symbol} [{config.date_from} → {config.date_to}] "
            f"modo={config.mode}. Descarga primero con scripts/download_history.py"
        )

    # Verificar completitud de datos (mismo check que BacktestReplay.run())
    if not avail.get("complete", True):
        msg = (
            f"Atención: datos incompletos para {config.symbol} "
            f"[{config.date_from} → {config.date_to}] modo={config.mode}. "
            f"Some data files may be missing or corrupted."
        )
        logger.warning(msg)
        if config.mode == "full":
            raise RuntimeError(
                f"Modo 'full' requiere datos completos de depth. "
                f"Datos incompletos detectados. NOTA: el modo 'full' está "
                f"RETIRADO (fail-loud, ver BacktestReplay._setup_modules_full) "
                f"— grabar datos con DepthHFRecorder no lo habilita. Usa "
                f"--mode precise o el motor Nautilus (Cribado/Replay Nautilus)."
            )

    # ── 2. Ajuste de intervalo ─────────────────────────────────────────────────
    if config.mode == "fast":
        config.indicator_update_interval = 60
    else:
        config.indicator_update_interval = 5

    # ── 3. Setup módulos ───────────────────────────────────────────────────────
    if config.mode == "full":
        registry, general_mod, orderflow_mod, depth_mod = await replay._setup_modules_full()
    else:
        registry, general_mod, orderflow_mod = replay._setup_modules()
        depth_mod = None

    # ── 4. SignalEngine + inyección del PositionManager ────────────────────────
    signal_engine = SignalEngine(registry)
    signal_engine._backtest_mode = True
    signal_engine.trigger_evaluator._backtest_mode = True
    signal_engine.context_evaluator._backtest_mode = True   # suprimir spam de logs por ciclo
    signal_engine.trigger_evaluator._freshness_tracker = None
    signal_engine.exit_manager._freshness_tracker = None
    signal_engine.load_strategies_from_dir(strategies_dir)
    strategy_name = config.strategy_name or replay._get_strategy_name(signal_engine)

    # INYECTAR el PositionManager al engine
    signal_engine.set_position_manager(pm)
    logger.info("PositionManager inyectado al SignalEngine")

    # ── 5. TradeSimulator ──────────────────────────────────────────────────────
    sim = TradeSimulator(config)
    replay._exit_guard = False

    # ── 6. Callbacks: señales → simulador + sync PM ────────────────────────────
    async def _on_signal(signal) -> None:
        signal_type = signal.type.value if hasattr(signal.type, "value") else str(signal.type)
        
        if signal_type in ("LONG", "SHORT"):
            if replay._exit_guard:
                return
            price = signal.price or sim.current_price
            if price and price > 0:
                sim.on_signal(signal, price, signal.timestamp)
                # Sincronizar equity en apertura (capital usado)
                pm.sync_equity(sim.capital)
                
        elif signal_type in ("CLOSE_LONG", "CLOSE_SHORT"):
            price = signal.price or sim.current_price
            if price and price > 0:
                if not replay._exit_guard:
                    sim.on_signal(signal, price, signal.timestamp)
                
                # Compute pnl_delta before sync so daily_pnl reflects real PnL
                pnl_delta = sim.capital - pm.account.equity
                
                if signal_engine._current_position is not None:
                    # Partial close (engine still has position open)
                    pm.account.equity += pnl_delta
                    pm.account.daily_pnl += pnl_delta
                    pm.account.update_peak()
                    pm.sync_equity(sim.capital)
                else:
                    # Full close (engine already cleared its current_position)
                    pm.clear_position(pnl_net=pnl_delta, margin_closed=pm.account.margin_used)
                    pm.sync_equity(sim.capital)

    signal_engine.register_signal_callback(_on_signal)
    replay._last_timestamp = 0

    # ── 7. Replay según modo ───────────────────────────────────────────────────
    logger.info(
        "BacktestExecutor: iniciando replay [%s] %s → %s | modo=%s",
        config.symbol, config.date_from, config.date_to, config.mode,
    )

    if config.mode == "fast":
        await replay._replay_fast(config, loader, registry, signal_engine, sim)
    elif config.mode == "full":
        await replay._replay_full(config, loader, registry, signal_engine, sim)
    else:
        await replay._replay_precise(config, loader, registry, signal_engine, sim)

    # ── 8. Cerrar posición abierta al final ────────────────────────────────────
    had_open_position = sim.position_open
    if had_open_position and sim.current_price > 0:
        sim.force_close_all(sim.current_price, getattr(replay, "_last_timestamp", 0))
        # pm._position is still alive here — use clear_position to properly release it
        if had_open_position:
            pnl_delta = sim.capital - pm.account.equity
            pm.clear_position(pnl_net=pnl_delta, margin_closed=pm.account.margin_used)

    # Sync final del equity
    pm.sync_equity(sim.capital)

    # ── 9. Métricas y reporte ──────────────────────────────────────────────────
    metrics = BacktestMetrics.calculate(sim.trade_history, config.initial_capital, sim.equity_curve)

    logger.info(
        "BacktestExecutor replay completado: %d trades | WR %.1f%% | PnL $%.2f (%.1f%%)",
        metrics["total_trades"],
        metrics["win_rate"],
        metrics["total_pnl"],
        metrics["total_pnl_pct"],
    )

    reporter = ReportGenerator(config)
    report_dir = reporter.generate(metrics, sim.trade_history, sim.equity_curve, strategy_name)

    run_id = None
    if db:
        try:
            run_id = await db.insert_backtest_run(config, metrics, report_dir)
            await db.insert_backtest_trades(run_id, sim.trade_history)
        except Exception as exc:
            logger.error("Error guardando en DB: %s", exc)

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
