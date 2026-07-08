"""SignalEngine — Orquestador principal del motor de señales."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, List, Optional, TYPE_CHECKING

from backend.signals.context_state import ContextState
from backend.signals.context_evaluator import ContextEvaluator
from backend.signals.trigger_evaluator import TriggerEvaluator
from backend.signals.models import (
    BacktestInvalidStrategyError,
    EvaluationResult,
    ExitConfig,
    Signal,
    SignalCondition,
    SignalType,
    Strategy,
)
from backend.signals.market_mode import MarketModeClassifier
from backend.signals.freshness import FreshnessTracker
from backend.signals.signal_logger import SignalLogger
from backend.signals.strategy_loader import load_strategies
from backend.signals.strategy_validator import validate_strategy
from backend.signals.exit_manager import ExitManager, ExitSignal, OpenPosition
from backend.utils.logger import get_logger
from backend.utils.write_queue import WriteQueue

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry
    from backend.execution.position_manager import PositionManager
    from backend.storage.database import Database

logger = get_logger("signals.engine")

# [SIGNAL-TIMING] — log per-phase breakdown every N evaluations (~2 min at 2s interval)
_SIGNAL_TIMING_LOG_INTERVAL = 60

_OPS = {
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}


class SignalEngine:
    """Motor de señales — cerebro del sistema de trading.

    AGNÓSTICO AL ORIGEN DE DATOS: funciona igual con datos live o backtest.
    """

    def __init__(self, registry: "IndicatorRegistry", write_queue: WriteQueue | None = None) -> None:
        self.registry = registry
        self.strategies: Dict[str, Strategy] = {}
        self.market_mode_classifier = MarketModeClassifier(registry)
        self.signal_logger = SignalLogger(write_queue=write_queue)

        self._backtest_mode: bool = False
        # ── Freshness Tracker ──────────────────────────────────────────
        self.freshness: FreshnessTracker = FreshnessTracker()
        self._freshness_was_stale: bool = False  # detecta cambios fresh↔stale

        # ── Capas de evaluación Context/Trigger ───────────────────────
        self.context_evaluator = ContextEvaluator(
            registry=registry,
            market_mode_classifier=self.market_mode_classifier,
        )
        self.trigger_evaluator = TriggerEvaluator(
            registry=registry,
            freshness_tracker=self.freshness,
        )
        # Estado de contexto cacheado. Empieza vacío/inválido —
        # se recalcula en la primera llamada a evaluate().
        self._context: ContextState = ContextState()

        self.current_market_mode: str = "UNKNOWN"

        self.active_signals: Dict[str, Signal] = {}
        self.last_signal_time: Dict[str, float] = {}
        self.daily_trade_count: Dict[str, int] = {}

        # ── PositionManager (opcional) ─────────────────────────────────
        # Si se inyecta un PositionManager externo (live / BacktestExecutor),
        # el engine lo usa para delegar el estado de posición.
        # Si no se inyecta (backtest clásico via BacktestReplay directo),
        # el engine mantiene el estado internamente con _current_position.
        self._position_manager: Optional["PositionManager"] = None

        # ── Exit Manager ───────────────────────────────────────────────
        self.exit_manager = ExitManager(self.registry, freshness_tracker=self.freshness)
        self._current_position: Optional[OpenPosition] = None

        self._signal_callbacks: List[Callable] = []
        self._context_callbacks: List[Callable] = []
        self._health_callbacks: List[Callable] = []
        self._last_evaluation: float = 0.0

        # Base de datos para persistencia de posición abierta (crash recovery)
        self._db: Optional["Database"] = None

        # ── [SIGNAL-TIMING] per-phase accumulators ─────────────────────────
        self._st_eval_count: int = 0          # total calls to evaluate()
        self._st_window_count: int = 0        # calls in current window
        self._st_sum: dict[str, float] = {
            "market_mode": 0.0,
            "context_eval": 0.0,
            "trigger_eval": 0.0,
            "signal_log": 0.0,
            "exit_eval": 0.0,
        }
        self._st_max: dict[str, float] = {k: 0.0 for k in self._st_sum}
        self._st_ctx_hits: int = 0
        self._st_ctx_misses: int = 0
        # Per-strategy timing (dict: name → cumulative ms)
        self._st_strategy_ms: dict[str, float] = {}

    # ── PositionManager integration ────────────────────────────────────

    def set_position_manager(self, pm: "PositionManager") -> None:
        """Inyecta un PositionManager externo.

        Llamado por BacktestExecutor o LiveExecutor para que el engine
        delegue el estado de posición al PositionManager compartido.
        Si no se llama, el engine gestiona el estado internamente.
        """
        self._position_manager = pm

    def set_backtest_mode(self, enabled: bool, mode_str: str | None = None) -> None:
        """Activa/desactiva modo backtest y propaga la bandera a subcomponentes.

        Args:
            enabled: True para activar modo backtest.
            mode_str: Nombre del modo ('fast', 'precise', 'full'). Opcional.
                      Usado en mensajes de error para indicar qué modo está activo.
        """
        self._backtest_mode = enabled
        self._backtest_mode_str: str | None = mode_str
        self.context_evaluator._backtest_mode = enabled
        self.trigger_evaluator._backtest_mode = enabled
        self.trigger_evaluator._backtest_mode_str = mode_str
        self.market_mode_classifier._backtest_mode = enabled
        self.exit_manager._backtest_mode = enabled
        self.signal_logger._backtest_mode = enabled

    def set_database(self, db: "Database") -> None:
        """Inyecta la base de datos para persistencia de posición abierta.

        Permite que el motor persista la posición activa en SQLite en cada
        apertura/cierre, garantizando recuperación ante crash del backend.
        """
        self._db = db

    # ── Backward-compat properties ─────────────────────────────────────

    @property
    def position_open(self) -> Optional[str]:
        """'LONG' | 'SHORT' | None — estado de la posición activa."""
        if self._position_manager is not None:
            return self._position_manager.position_open
        # Fallback: estado interno (backtest sin PositionManager inyectado)
        return self._current_position.direction if self._current_position is not None else None

    @position_open.setter
    def position_open(self, value: Optional[str]) -> None:
        """Backward-compat setter. Ignorado cuando hay PositionManager externo."""
        # Solo tiene efecto cuando no hay PM externo (backtest clásico)
        if self._position_manager is None and value is None:
            # Se usa para forzar el clear desde _check_exit_conditions / _process_exit
            # cuando no hay PM externo. Con PM, se llama clear_position() directamente.
            pass  # _current_position ya se pone a None en el flujo normal
        elif self._position_manager is not None:
            logger.warning(
                "Intentando setear position_open=%s pero hay PositionManager inyectado. "
                "Esta property es no-op con PM externo.", value
            )

    @property
    def position_strategy(self) -> Optional[str]:
        """Nombre de la estrategia activa, o None."""
        if self._position_manager is not None:
            return self._position_manager.position_strategy
        return self._current_position.strategy_name if self._current_position is not None else None

    @position_strategy.setter
    def position_strategy(self, value: Optional[str]) -> None:
        """Backward-compat setter. Ignorado cuando hay PositionManager externo."""
        logger.warning(
            "Intentando setear position_strategy=%s. Esta property es no-op. "
            "El nombre de estrategia va en OpenPosition, no en un campo separado.", value
        )

    # ── Configuración ──────────────────────────────────────────────────

    def load_strategies_from_dir(self, strategies_dir: str) -> None:
        """Carga todas las estrategias YAML de un directorio."""
        loaded = load_strategies(strategies_dir)
        for name, strategy in loaded.items():
            valid, warnings = validate_strategy(strategy, self.registry)
            for w in warnings:
                logger.warning("[%s] %s", name, w)
            if valid or warnings:
                # Cargar incluso con warnings (el indicador puede no existir aún)
                self.strategies[name] = strategy
        logger.info(
            "%d estrategias cargadas desde %s", len(self.strategies), strategies_dir
        )

    def add_strategy(self, strategy: Strategy) -> None:
        self.strategies[strategy.name] = strategy

    def get_referenced_indicators_by_module(
        self,
        strategy_names: set[str] | None = None,
    ) -> dict[str, set[str]]:
        """Retorna indicadores realmente referenciados por las estrategias cargadas.

        Normaliza `indicator + timeframe` a la clave real del registry para poder
        activar fast-paths selectivos en backtest fast sin romper fidelidad.

        Args:
            strategy_names: Si se provee, solo considera esas estrategias por nombre.
                Útil para el gate de indicadores cuando solo se corre una estrategia.
                Si es None, considera todas las estrategias cargadas.
        """
        refs: dict[str, set[str]] = {}

        def _add(module: str | None, indicator: str | None, timeframe: str | None) -> None:
            if not module or not indicator:
                return
            full = indicator.split('.', 1)[0]
            if timeframe and not full.endswith(f"_{timeframe}"):
                full = f"{full}_{timeframe}"
            refs.setdefault(module, set()).add(full)

        strategies = self.strategies.values()
        if strategy_names is not None:
            # Filtrar por nombres específicos — independiente del flag enabled.
            strategies = [s for s in strategies if s.name in strategy_names]
        else:
            # Sin filtro de nombre: solo auditar las habilitadas.
            # Las estrategias disabled no participan en el backtest, por lo que
            # sus indicadores no deben bloquear el gate.
            strategies = [s for s in strategies if s.enabled]

        for strategy in strategies:
            for cond in strategy.required_conditions:
                _add(cond.module, cond.indicator, cond.timeframe)

            if strategy.optional_conditions is not None:
                for cond in strategy.optional_conditions.conditions:
                    _add(cond.module, cond.indicator, cond.timeframe)

            for cond in strategy.exit_conditions:
                _add(cond.module, cond.indicator, cond.timeframe)

            for cfg in (strategy.stop_loss, strategy.take_profit, strategy.take_profit_2):
                if cfg is not None:
                    _add(getattr(cfg, 'module', None), getattr(cfg, 'indicator', None), None)

        # Dependencias internas del contexto/market-mode que el motor necesita aunque
        # el YAML no las mencione explícitamente.
        refs.setdefault("orderflow", set()).update({
            "cvd_divergence_4h",
            "oi_squeeze_4h",
        })
        # _get_current_price() siempre lee ohlcv_close. Sin esto, ninguna evaluación
        # llega al trigger porque engine.evaluate() retorna early con price=None.
        refs.setdefault("general", set()).update({
            "ohlcv_close",
            "ohlcv_4h_close",
        })

        # flow_confluence_* is a composite cross-read: flow_confluence_score()
        # reads producer keys published by OTHER calculators (CVD, Delta,
        # Absorption/GeneralAccumulators, VWAP, VolumeProfile). In backtest
        # fast-mode, GeneralModule/OrderFlowModule only compute the families
        # literally present in this ref set (`_needs_any()` gates) — a strategy
        # referencing ONLY flow_confluence_* keys would otherwise skip all its
        # producers and silently degrade the score to (0, 0, "NEUTRAL"). Mirrors
        # the Nautilus dependency map in
        # `backend_nautilus/backtest/actor_planner.py::_actors_for_ref`
        # (the `flow_confluence_` branch).
        if any(k.startswith("flow_confluence_") for k in refs.get("orderflow", set())):
            refs["orderflow"].update({
                "cvd_direction_1h",
                "cvd_direction_4h",
                "delta_dominance_15m",
                "absorption_active_15m",
            })
            refs.setdefault("general", set()).update({
                "value_area_state_4h",
                "vwap_session_position",
                "volume_15m_unusual",
            })

        return refs

    def touch_source(self, source: str, now_ms: float) -> None:
        """Registra llegada de datos frescos de una fuente de datos.

        Llamado desde los callbacks de main.py (aggTrade, depth, markPrice,
        open_interest, period_close). O(1) — solo actualiza un dict.

        Args:
            source: Nombre del source group (e.g. "aggTrade", "depth").
            now_ms: Timestamp del evento en epoch ms (del exchange, no time.time()).
        """
        self.freshness.touch(source, now_ms)

    def register_signal_callback(self, callback: Callable) -> None:
        self._signal_callbacks.append(callback)

    def register_context_callback(self, callback: Callable) -> None:
        """Registra un callback invocado cuando el contexto 4H se recalcula.

        El callback recibe un dict con el resumen del nuevo ContextState.
        """
        self._context_callbacks.append(callback)

    def register_health_callback(self, callback: Callable) -> None:
        """Registra un callback invocado cuando cambia el estado de frescura de un source.

        Solo se invoca en transiciones (fresh→stale o stale→fresh), no en cada tick.
        El callback recibe un dict: {source, status, age_seconds, max_age_seconds, impact}.
        """
        self._health_callbacks.append(callback)

    # ── Evaluación principal ───────────────────────────────────────────

    async def evaluate(self, timestamp_ms: Optional[float] = None) -> List[Signal]:
        """Ciclo principal de evaluación. Retorna lista de señales generadas.

        Flujo de tres capas:
          CAPA 1 (Context): Recalcula Market Mode solo si el contexto expiró
                            o lleva >4h sin recalcular.
          CAPA EXIT: Si hay posición abierta, evalúa SL/TP/trailing/contexto via
                     ExitManager. Si ExitManager no cierra, fallback a exit_conditions YAML.
          CAPA 2 (Trigger): Solo si NO hay posición abierta. Evalúa condiciones
                            de cada estrategia cada 5s.
        """
        signals: List[Signal] = []
        now_ms = timestamp_ms if timestamp_ms is not None else time.time() * 1000

        # ── [SIGNAL-TIMING] start ───────────────────────────────────────────
        _st_started = time.perf_counter()

        price = self._get_current_price()
        if not price or price <= 0:
            return signals

        # ── [SIGNAL-TIMING] Phase: freshness + market mode ──────────────────
        _st_p0 = time.perf_counter()

        # Freshness check — detectar si fuentes críticas (aggTrade/depth) están stale.
        # En _backtest_mode, touch_source() nunca se llama → omitir el check.
        _has_critical_stale, _critical_stale_sources = self.freshness.has_critical_stale(now_ms)
        if not self._backtest_mode and _has_critical_stale != self._freshness_was_stale:
            if _has_critical_stale:
                logger.warning(
                    "Freshness: sources críticos stale %s — modo HOLD activado",
                    _critical_stale_sources,
                )
            else:
                logger.info("Freshness: sources críticos recuperados — evaluación reanudada")
            self._freshness_was_stale = _has_critical_stale

        # Detectar transiciones de estado (fresh↔stale) y notificar via callbacks.
        # Solo en modo live y solo cuando hay callbacks registrados (no spam sin listeners).
        if not self._backtest_mode and self._health_callbacks:
            transitions = self.freshness.check_transitions(now_ms)
            for transition in transitions:
                for cb in self._health_callbacks:
                    try:
                        await cb(transition)
                    except Exception as exc:
                        logger.error("Error en health callback: %s", exc)

        _t_market_mode = (time.perf_counter() - _st_p0) * 1000.0

        # ── [SIGNAL-TIMING] Phase: context eval ─────────────────────────────
        _st_p1 = time.perf_counter()
        _ctx_was_valid = self._context.is_valid(now_ms) and not self._context.is_stale(now_ms)

        # CAPA 1: Recalcular contexto 4H si expiró o está stale
        if not _ctx_was_valid:
            await self._update_context(now_ms)
            self._st_ctx_misses += 1
        else:
            self._st_ctx_hits += 1

        _t_context = (time.perf_counter() - _st_p1) * 1000.0

        self._last_evaluation = now_ms

        # CAPA EXIT: evaluar salidas si hay posición abierta
        # (siempre corre aunque sources estén stale — proteger posición abierta)
        _st_p2 = time.perf_counter()
        if self._current_position is not None:
            self._current_position.update_extremes(price)

            exit_signal = self.exit_manager.check_exit(
                position=self._current_position,
                current_price=price,
                context=self._context,
                now_ms=now_ms,
            )
            if exit_signal is not None:
                close_sigs = await self._process_exit(exit_signal, price, now_ms)
                signals.extend(close_sigs)
                self._st_sum["exit_eval"] += (time.perf_counter() - _st_p2) * 1000.0
                if exit_signal.close_pct >= 100.0:
                    self._signal_timing_flush(now_ms)
                    return signals  # posición cerrada — no buscar nueva entrada este tick
                # Salida parcial (TP1): posición sigue abierta, no evaluar triggers
                self._signal_timing_flush(now_ms)
                return signals
            else:
                # ExitManager no cerró → exit_conditions YAML como complemento
                yaml_exits = await self._check_exit_conditions(price, now_ms)
                if yaml_exits:
                    signals.extend(yaml_exits)
                    self._st_sum["exit_eval"] += (time.perf_counter() - _st_p2) * 1000.0
                    self._signal_timing_flush(now_ms)
                    return signals  # posición cerrada por condición YAML

        _t_exit = (time.perf_counter() - _st_p2) * 1000.0
        self._st_sum["exit_eval"] += _t_exit
        if _t_exit > self._st_max["exit_eval"]:
            self._st_max["exit_eval"] = _t_exit

        # Si hay posición (parcial o sin salida este tick), no buscar nueva entrada
        if self._current_position is not None:
            self._signal_timing_flush(now_ms)
            return signals

        # Degradar a HOLD si fuentes críticas están stale — no abrir nuevas posiciones.
        if not self._backtest_mode and _has_critical_stale:
            self._signal_timing_flush(now_ms)
            return signals

        # CAPA 2: Triggers — solo si no hay posición abierta
        _t_trigger_total = 0.0
        _t_signal_log_total = 0.0
        for name, strategy in self.strategies.items():
            if self._current_position is not None:
                break  # una posición a la vez
            if not strategy.enabled:
                continue
            if not self._check_cooldown(name, strategy.cooldown_seconds, now_ms):
                continue
            if not self._check_daily_limit(name, strategy.max_daily_trades):
                continue

            # CAPA 2: Evaluar condiciones usando el contexto cacheado
            _st_strat = time.perf_counter()
            evaluation = self.trigger_evaluator.evaluate_strategy(
                strategy, self._context, now_ms
            )
            _strat_ms = (time.perf_counter() - _st_strat) * 1000.0
            _t_trigger_total += _strat_ms
            self._st_strategy_ms[name] = self._st_strategy_ms.get(name, 0.0) + _strat_ms

            if evaluation.signal != "HOLD":
                signal = self._create_signal(strategy, evaluation, price, now_ms)
                # Risk manager check FIRST — before any state mutation
                if signal.type in (SignalType.LONG, SignalType.SHORT) and self._position_manager is not None:
                    can_open, block_reason = self._position_manager.can_open_position(signal)
                    if not can_open:
                        (logger.debug if self._backtest_mode else logger.info)("[%s] Señal bloqueada por risk manager: %s", name, block_reason)
                        continue  # skip append, skip counter, skip everything
                # Only mutate state AFTER passing risk check
                signals.append(signal)
                self.last_signal_time[name] = now_ms
                self.daily_trade_count[name] = self.daily_trade_count.get(name, 0) + 1
                self.active_signals[name] = signal
                if signal.type in (SignalType.LONG, SignalType.SHORT):
                    exit_config = self._load_exit_config(strategy)
                    new_position = OpenPosition.from_signal(signal, exit_config)
                    self._current_position = new_position
                    if self._position_manager is not None:
                        self._position_manager.set_position(new_position)
                    # Persistir posición para sobrevivir crashes
                    await self._persist_position(new_position)
                _st_log = time.perf_counter()
                self.signal_logger.log_signal(signal)
                _t_signal_log_total += (time.perf_counter() - _st_log) * 1000.0
                for cb in self._signal_callbacks:
                    try:
                        await cb(signal)
                    except Exception as exc:
                        logger.error("Error en signal callback: %s", exc)

        self._st_sum["trigger_eval"] += _t_trigger_total
        if _t_trigger_total > self._st_max["trigger_eval"]:
            self._st_max["trigger_eval"] = _t_trigger_total
        self._st_sum["signal_log"] += _t_signal_log_total
        if _t_signal_log_total > self._st_max["signal_log"]:
            self._st_max["signal_log"] = _t_signal_log_total

        # Accumulate market_mode and context_eval sums/maxes
        self._st_sum["market_mode"] += _t_market_mode
        if _t_market_mode > self._st_max["market_mode"]:
            self._st_max["market_mode"] = _t_market_mode
        self._st_sum["context_eval"] += _t_context
        if _t_context > self._st_max["context_eval"]:
            self._st_max["context_eval"] = _t_context

        self._signal_timing_flush(now_ms)
        return signals

    def _signal_timing_flush(self, now_ms: float) -> None:
        """[SIGNAL-TIMING] Incrementa contadores y emite log cada N evaluaciones."""
        self._st_eval_count += 1
        self._st_window_count += 1
        if self._st_window_count < _SIGNAL_TIMING_LOG_INTERVAL:
            return

        n = self._st_window_count
        # Top-3 slowest strategies in the window
        sorted_strats = sorted(self._st_strategy_ms.items(), key=lambda x: x[1], reverse=True)
        top3 = sorted_strats[:3]
        top3_str = ", ".join(f"{nm}={round(ms/n, 2)}ms" for nm, ms in top3) if top3 else "none"

        _timing_log = logger.debug if self._backtest_mode else logger.info
        _timing_log(
            "[SIGNAL-TIMING] eval=%d n=%d ctx=hits:%d/misses:%d | "
            "mktmode=%.2fms(max %.2f) ctx_eval=%.2fms(max %.2f) "
            "trigger=%.2fms(max %.2f) exit=%.2fms(max %.2f) sig_log=%.2fms(max %.2f) | "
            "top3_strategies=[%s]",
            self._st_eval_count, n,
            self._st_ctx_hits, self._st_ctx_misses,
            self._st_sum["market_mode"] / n, self._st_max["market_mode"],
            self._st_sum["context_eval"] / n, self._st_max["context_eval"],
            self._st_sum["trigger_eval"] / n, self._st_max["trigger_eval"],
            self._st_sum["exit_eval"] / n, self._st_max["exit_eval"],
            self._st_sum["signal_log"] / n, self._st_max["signal_log"],
            top3_str,
        )

        # Reset window accumulators; keep lifetime maxes and hit/miss counters
        for k in self._st_sum:
            self._st_sum[k] = 0.0
        self._st_strategy_ms.clear()
        self._st_window_count = 0

    async def _update_context(self, now_ms: float) -> None:
        """Recalcula el contexto 4H y actualiza el estado cacheado.

        Llamado automáticamente desde evaluate() si el contexto expiró o está
        stale. También llamado explícitamente desde on_period_close() al cierre
        de vela 4H para que el contexto esté listo antes del siguiente ciclo.
        """
        next_close = ContextEvaluator.next_4h_close_ms(now_ms)
        self._context = await self.context_evaluator.evaluate(now_ms, next_close)

        # Sincronizar campo para backward compat con exit conditions / status
        self.current_market_mode = self._context.market_mode

        _ctx_log = logger.debug if self._backtest_mode else logger.info
        _ctx_log(
            "Contexto actualizado: Mode=%s",
            self._context.market_mode,
        )

        # Notificar a los callbacks registrados (ej: frontend via WS)
        if self._context_callbacks:
            seconds_until_refresh = max(
                0.0, (self._context.valid_until - now_ms) / 1000
            )
            summary = {
                "market_mode": self._context.market_mode,
                "long_ok": self._context.long_context_allowed,
                "short_ok": self._context.short_context_allowed,
                "next_refresh_s": int(seconds_until_refresh),
            }
            for cb in self._context_callbacks:
                try:
                    await cb(summary)
                except Exception as exc:
                    logger.error("Error en context callback: %s", exc)

    async def on_period_close(self, timeframe: str, now_ms: float) -> None:
        """Notificación de cierre de periodo desde el aggregator.

        Al cerrar la vela 4H, fuerza el recálculo del contexto inmediatamente
        para que el siguiente ciclo de 5s ya tenga el contexto actualizado.
        """
        if timeframe == "4h":
            (logger.debug if self._backtest_mode else logger.info)("Cierre de vela 4H — forzando recálculo de contexto.")
            await self._update_context(now_ms)

    # ── Evaluación de condición individual ────────────────────────────

    def _evaluate_condition(self, condition: SignalCondition) -> bool:
        # Si el módulo no existe y estamos en backtest → error estructural (abortar).
        # En live, el módulo debería existir siempre; por seguridad devuelve False.
        if self.registry.get_module(condition.module) is None:
            if self._backtest_mode:
                mode_label = getattr(self, "_backtest_mode_str", None)
                if mode_label:
                    raise BacktestInvalidStrategyError(
                        f"La estrategia usa el módulo '{condition.module}' que no está activo "
                        f"en modo backtest '{mode_label}'. "
                        f"Usá modo 'full' o quitá las condiciones de {condition.module}."
                    )
                raise BacktestInvalidStrategyError(
                    f"La estrategia usa el módulo '{condition.module}' que no está activo "
                    f"en este modo de backtest. "
                    f"Usá modo 'full' o quitá las condiciones de {condition.module}."
                )
            return False

        # Separar dot-notation: "oi_divergence.signal" → base="oi_divergence", subfield="signal"
        base_name = condition.indicator
        subfield = None
        if "." in base_name:
            base_name, subfield = base_name.split(".", 1)

        indicator_name = base_name
        if condition.timeframe:
            indicator_name = f"{indicator_name}_{condition.timeframe}"

        value = self.registry.get(condition.module, indicator_name)
        if value is None:
            # Indicador None = warmup o dato faltante → False, igual en backtest y live.
            return False

        # Extraer subfield si el valor es un dict
        if subfield:
            if isinstance(value, dict):
                value = value.get(subfield)
                if value is None:
                    return False
            else:
                return False

        op_func = _OPS.get(condition.operator)
        if op_func is None:
            return False

        try:
            return bool(op_func(value, condition.value))
        except (TypeError, ValueError):
            return False

    # ── Salida de posiciones ───────────────────────────────────────────

    async def _check_exit_conditions(
        self, price: float, timestamp: float
    ) -> List[Signal]:
        signals: List[Signal] = []
        if not self.position_open or not self.position_strategy:
            return signals

        strategy = self.strategies.get(self.position_strategy)
        if not strategy:
            return signals

        for exit_cond in strategy.exit_conditions:
            # Separar dot-notation: "oi_divergence.signal" → base="oi_divergence", subfield="signal"
            base_name = exit_cond.indicator
            subfield = None
            if "." in base_name:
                base_name, subfield = base_name.split(".", 1)

            indicator_name = base_name
            if exit_cond.timeframe:
                indicator_name = f"{indicator_name}_{exit_cond.timeframe}"

            value = self.registry.get(exit_cond.module, indicator_name)
            if value is None:
                continue

            # Extraer subfield si el valor es un dict
            if subfield:
                if isinstance(value, dict):
                    value = value.get(subfield)
                    if value is None:
                        continue
                else:
                    continue

            op_func = _OPS.get(exit_cond.operator)
            is_met = False
            if op_func:
                try:
                    is_met = bool(op_func(value, exit_cond.value))
                except (TypeError, ValueError):
                    pass

            if is_met:
                signal_type = (
                    SignalType.CLOSE_LONG
                    if self.position_open == "LONG"
                    else SignalType.CLOSE_SHORT
                )
                signal = Signal(
                    type=signal_type,
                    strategy_name=strategy.name,
                    timestamp=timestamp,
                    price=price,
                    convergence_score=0,
                    market_mode=self.current_market_mode,
                    evaluation=None,
                )
                signals.append(signal)
                # ORDEN CRÍTICO: primero DB, luego memoria (misma razón que _process_exit).
                await self._clear_persisted_position()
                self._current_position = None
                self.signal_logger.log_signal(signal)
                for cb in self._signal_callbacks:
                    try:
                        await cb(signal)
                    except Exception as exc:
                        logger.error("Error en exit callback: %s", exc)
                break

        return signals

    async def _process_exit(
        self, exit_signal: ExitSignal, price: float, now_ms: float
    ) -> List[Signal]:
        """Procesa una señal de salida generada por ExitManager.

        Maneja salidas parciales (TP1) y completas (SL, TP2, contexto, etc.).
        Emite Signal CLOSE_LONG/CLOSE_SHORT para callbacks y persistencia.
        """
        signals: List[Signal] = []
        position = self._current_position
        if position is None:
            return signals

        is_full = exit_signal.close_pct >= 100.0

        signal_type = (
            SignalType.CLOSE_LONG if position.direction == "LONG" else SignalType.CLOSE_SHORT
        )
        close_signal = Signal(
            type=signal_type,
            strategy_name=position.strategy_name,
            timestamp=now_ms,
            price=exit_signal.exit_price,
            convergence_score=position.convergence_score,
            market_mode=self._context.market_mode,
            evaluation=None,
        )
        signals.append(close_signal)

        if is_full:
            (logger.debug if self._backtest_mode else logger.info)(
                "[%s] Posición cerrada: reason=%s price=%.2f pnl=%.2f%%",
                position.strategy_name,
                exit_signal.reason,
                exit_signal.exit_price,
                exit_signal.pnl_pct,
            )
            # ORDEN CRÍTICO: primero borrar de DB, luego limpiar memoria.
            # Si crashea entre ambas líneas, la DB manda: posición cerrada
            # en DB → al reiniciar NO se restaura. Invertirlo causaría una
            # "posición fantasma" (cerrada en RAM, abierta en DB).
            await self._clear_persisted_position()
            self._current_position = None
            # El executor (BacktestExecutor) es el único responsable de
            # actualizar daily_pnl y margin_used cuando hay PM inyectado.
        else:
            position.remaining_pct = max(0.0, position.remaining_pct - exit_signal.close_pct)
            if exit_signal.reason == "take_profit_1":
                position.tp1_hit = True
            (logger.debug if self._backtest_mode else logger.info)(
                "[%s] Salida parcial: reason=%s closed=%.0f%% remaining=%.0f%%",
                position.strategy_name,
                exit_signal.reason,
                exit_signal.close_pct,
                position.remaining_pct,
            )
            # Persistir estado actualizado (tp1_hit, remaining_pct cambiaron)
            await self._persist_position(position)

        self.signal_logger.log_signal(close_signal)
        for cb in self._signal_callbacks:
            try:
                await cb(close_signal)
            except Exception as exc:
                logger.error("Error en exit callback: %s", exc)

        return signals

    def _load_exit_config(self, strategy: Strategy) -> ExitConfig:
        """Retorna la ExitConfig de la estrategia, o defaults si no tiene sección exit_config."""
        return strategy.exit_config if strategy.exit_config is not None else ExitConfig()

    # ── Helpers ───────────────────────────────────────────────────────

    def _get_current_price(self) -> Optional[float]:
        price = self.registry.get("general", "ohlcv_close")
        if price and isinstance(price, (int, float)) and price > 0:
            return float(price)
        price = self.registry.get("general", "ohlcv_4h_close")
        if price and isinstance(price, (int, float)) and price > 0:
            return float(price)
        return None

    def _check_cooldown(
        self, strategy_name: str, cooldown_s: int, now_ms: float
    ) -> bool:
        last = self.last_signal_time.get(strategy_name, 0)
        return (now_ms - last) >= cooldown_s * 1000

    def _check_daily_limit(self, strategy_name: str, max_trades: int) -> bool:
        return self.daily_trade_count.get(strategy_name, 0) < max_trades

    def _create_signal(
        self, strategy: Strategy, evaluation: EvaluationResult, price: float, timestamp: float
    ) -> Signal:
        """Crea un objeto Signal a partir de una evaluación."""
        signal_type_map = {
            "LONG": SignalType.LONG,
            "SHORT": SignalType.SHORT,
        }
        signal_type = signal_type_map.get(evaluation.signal, SignalType.HOLD)

        ps_config = strategy.position_size
        sizing_mode = getattr(ps_config, "sizing_mode", "convergence")
        fixed_usd = getattr(ps_config, "fixed_usd_amount", None) if sizing_mode == "fixed_usd" else None

        sig = Signal(
            type=signal_type,
            strategy_name=strategy.name,
            timestamp=timestamp,
            price=price,
            convergence_score=evaluation.convergence_score,
            market_mode=evaluation.market_mode if evaluation.market_mode else self.current_market_mode,
            evaluation=evaluation,
            entry_price=evaluation.entry_price,
            stop_loss=evaluation.stop_loss_price,
            take_profit=evaluation.take_profit_price,
            take_profit_2=evaluation.take_profit_2_price,
            position_size_pct=evaluation.position_size_pct,
            sizing_mode=sizing_mode,
            fixed_usd_amount=fixed_usd,
            risk_reward=evaluation.risk_reward_ratio,
        )
        return sig

    # ── Crash recovery ────────────────────────────────────────────────

    async def _persist_position(self, position) -> None:
        """Persiste la posición abierta en SQLite para sobrevivir crashes.

        Fire-and-forget: si falla, logueamos pero no interrumpimos el flujo
        de trading. La posición sigue en memoria y opera normalmente.
        """
        if self._db is None:
            return
        try:
            # HOT_PATH_WRITE: asegurar persistencia de la posición abierta para crash recovery.
            await self._db.save_open_position(position)
        except Exception as exc:
            logger.error("Error persistiendo posición abierta en DB: %s", exc)

    async def _clear_persisted_position(self) -> None:
        """Borra la posición persistida en SQLite al cerrarla."""
        if self._db is None:
            return
        try:
            await self._db.clear_open_position()
        except Exception as exc:
            logger.error("Error borrando posición persistida en DB: %s", exc)

    async def restore_position_from_db(self) -> bool:
        """Intenta restaurar una posición abierta desde SQLite al arrancar.

        Llamar desde el lifespan de main.py DESPUÉS de set_database().
        Retorna True si se restauró una posición, False si no había nada.

        En caso de restauración exitosa, logea un WARNING visible para que
        Ramiro sepa que hay una posición pre-existente y la verifique
        manualmente en Binance antes de continuar.
        """
        if self._db is None:
            return False
        try:
            data = await self._db.load_open_position()
        except Exception as exc:
            logger.error("Error cargando posición desde DB: %s", exc)
            return False

        if data is None:
            return False

        # Reconstruir OpenPosition desde el dict de la DB
        from backend.signals.exit_manager import OpenPosition
        from backend.signals.models import ExitConfig

        # Validar campos obligatorios antes de reconstruir.
        # Campos con defaults peligrosos se validan explícitamente:
        # position_size_pct=100% y remaining_pct=100% en un sistema de trading
        # son valores que pueden abrir posiciones de tamaño máximo si la DB
        # tiene corrupción parcial. Mejor fallar fuerte que fallar silencioso.
        _required = [
            "strategy_name", "direction", "entry_price", "entry_time_ms",
            "initial_sl", "current_sl", "tp1_price",
            "trailing_activated", "highest_price", "lowest_price",
            "tp1_hit", "position_size_pct", "remaining_pct",
            # tp2_price excluido: es nullable por diseño (no todos los trades tienen TP2)
        ]
        # Usar OR: rechazar si el campo no existe O si su valor es None (NULL en SQLite).
        # Con AND sería incorrecto: load_open_position() siempre devuelve un dict con
        # todas las columnas de la tabla, por lo que f not in data siempre sería False
        # y la condición nunca detectaría un NULL.
        _missing = [f for f in _required if f not in data or data[f] is None]
        if _missing:
            logger.error(
                "Posición en DB incompleta — campos faltantes: %s. "
                "No se restaura para evitar tamaños incorrectos. "
                "Verificar y limpiar manualmente si es necesario.",
                _missing,
            )
            return False

        exit_config = None
        if data.get("exit_config"):
            try:
                ec = data["exit_config"]
                exit_config = ExitConfig(**{k: v for k, v in ec.items() if k in ExitConfig.__dataclass_fields__})
            except Exception as exc:
                logger.warning(
                    "No se pudo reconstruir ExitConfig desde DB (%s) — "
                    "la posición se restaura sin exit_config (solo SL/TP fijos).",
                    exc,
                )
                exit_config = None

        pos = OpenPosition(
            strategy_name=data["strategy_name"],
            direction=data["direction"],
            entry_price=data["entry_price"],
            entry_time_ms=data["entry_time_ms"],
            initial_sl=data["initial_sl"],
            current_sl=data["current_sl"],
            tp1_price=data["tp1_price"],
            tp2_price=data.get("tp2_price"),
            position_size_pct=data["position_size_pct"],    # requerido — no default
            convergence_score=data.get("convergence_score", 0),
            trailing_activated=data["trailing_activated"],
            highest_price=data["highest_price"],
            lowest_price=data["lowest_price"],
            tp1_hit=data["tp1_hit"],
            remaining_pct=data["remaining_pct"],            # requerido — no default
            exit_config=exit_config,
        )

        self._current_position = pos
        self.current_market_mode = "UNKNOWN"  # se recalcula en el primer evaluate()

        logger.warning(
            "POSICION RECUPERADA TRAS CRASH: %s %s @ %.2f — "
            "SL=%.2f TP1=%.2f size=%.1f%% remaining=%.1f%% — "
            "VERIFICAR MANUALMENTE EN BINANCE antes de continuar.",
            pos.direction, pos.strategy_name, pos.entry_price,
            pos.current_sl, pos.tp1_price,
            pos.position_size_pct, pos.remaining_pct,
        )
        return True

    # ── Estado ───────────────────────────────────────────────────────

    def get_status(self) -> Dict[str, Any]:
        """Estado actual del motor para la API."""
        pos = self._current_position
        position_detail: Optional[Dict[str, Any]] = None
        if pos is not None:
            position_detail = {
                "direction": pos.direction,
                "entry_price": pos.entry_price,
                "current_sl": pos.current_sl,
                "tp1_price": pos.tp1_price,
                "tp2_price": pos.tp2_price,
                "remaining_pct": pos.remaining_pct,
                "tp1_hit": pos.tp1_hit,
                "trailing_activated": pos.trailing_activated,
            }
        now_ms = time.time() * 1000
        has_critical, critical_stale = self.freshness.has_critical_stale(now_ms)
        status = {
            "market_mode": self.current_market_mode,
            "mode_since": self.market_mode_classifier.mode_since,
            "strategies_active": sum(
                1 for s in self.strategies.values() if s.enabled
            ),
            "strategies_total": len(self.strategies),
            "position_open": self.position_open,
            "position_strategy": self.position_strategy,
            "position_detail": position_detail,
            "last_evaluation_time": self._last_evaluation,
            "daily_trades": dict(self.daily_trade_count),
            "freshness_ok": not has_critical,
            "freshness_stale_sources": critical_stale,
        }
        # Agregar info del PositionManager si está inyectado
        if self._position_manager is not None:
            pm_status = self._position_manager.get_status()
            status["account"] = {
                "equity": pm_status["equity"],
                "daily_pnl": pm_status["daily_pnl"],
                "drawdown_pct": pm_status["drawdown_pct"],
            }
        return status

    def get_strategies_summary(self) -> List[Dict[str, Any]]:
        """Resumen de todas las estrategias para la API."""
        result = []
        for name, s in self.strategies.items():
            last_signal = self.active_signals.get(name)
            result.append(
                {
                    "name": name,
                    "enabled": s.enabled,
                    "direction": s.direction,
                    "description": s.description,
                    "primary_timeframe": s.primary_timeframe,
                    "tags": s.tags,
                    "last_signal_type": (
                        last_signal.type.value if last_signal else None
                    ),
                    "last_signal_time": (
                        last_signal.timestamp if last_signal else None
                    ),
                    "trades_today": self.daily_trade_count.get(name, 0),
                }
            )
        return result

    def reset_daily(self) -> None:
        """Reinicio diario de contadores."""
        self.daily_trade_count.clear()
        if self._position_manager is not None:
            self._position_manager.reset_daily()
        _daily_log = logger.debug if self._backtest_mode else logger.info
        _daily_log("Contadores diarios reiniciados")
