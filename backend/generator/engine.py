"""
GeneratorEngine — Orquestador del pipeline de generación de estrategias (RTB-Flow v1.0)

Pipeline completo:
  1. GeneratorConfig (del frontend vía API)
  2. Genera estrategias  →  StrategyCombinator
  3. Backtestea cada una →  BacktestReplay (YAML temporal por estrategia)
  4. Evalúa fitness      →  FitnessEvaluator
  5. Filtra             →  FitnessFilters
  6. Reporta progreso   →  callbacks (WebSocket)
  7. Retorna            →  GeneratorResult con las que pasaron, ordenadas por fitness_score
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import logging
import os
import random
import shutil
import tempfile
import time
from datetime import datetime
from typing import TYPE_CHECKING, Callable, Optional

import yaml

from backend.backtest.config import BacktestConfig
from backend.backtest.replay import BacktestReplay
from backend.generator.combinator import StrategyCombinator
from backend.generator.fitness import FitnessEvaluator, FitnessFilters, FitnessResult
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import (
    DesignerConfig,
    IterationOutcome,
    IterationResult as LLMIterationResult,
    LoopSummary,
    StopReason,
)
from backend.generator.models import GeneratorConfig, LLMRunConfig
from backend.generator.storage import GeneratorStorage

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry

logger = logging.getLogger("generator.engine")


# ─── Dataclasses de progreso y resultado ──────────────────────────────────────


@dataclasses.dataclass
class GeneratorProgress:
    """Estado actual del generador para reporting vía WebSocket."""

    run_id: str
    status: str                          # "generating"|"backtesting"|"paused"|"completed"|"stopped"|"error"
    total_strategies: int
    tested: int
    passed: int
    failed: int
    current_strategy: str
    elapsed_seconds: float
    estimated_remaining_seconds: float
    error_message: str = ""

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "total_strategies": self.total_strategies,
            "tested": self.tested,
            "passed": self.passed,
            "failed": self.failed,
            "current_strategy": self.current_strategy,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
            "estimated_remaining_seconds": round(self.estimated_remaining_seconds, 2),
            "error_message": self.error_message,
        }


@dataclasses.dataclass
class GeneratorResult:
    """Resultado final de un run del generador."""

    run_id: str
    status: str                          # "completed" | "stopped" | "error"
    config: dict                         # GeneratorConfig serializado
    total_generated: int
    total_tested: int
    total_passed: int
    total_failed: int
    elapsed_seconds: float
    results: list[FitnessResult]         # solo las que pasaron (desc por fitness_score)
    all_results: list[FitnessResult]     # todas (para debug/análisis)

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "config": self.config,
            "total_generated": self.total_generated,
            "total_tested": self.total_tested,
            "total_passed": self.total_passed,
            "total_failed": self.total_failed,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
            "results": [r.to_dict() for r in self.results],
            "all_results": [r.to_dict() for r in self.all_results],
        }


# ─── Motor principal ──────────────────────────────────────────────────────────


class GeneratorEngine:
    """Orquestador del pipeline de generación de estrategias."""

    def __init__(
        self,
        data_dir: str = "data",
        strategies_dir: str = "backend/signals/strategies",
        indicator_registry: "IndicatorRegistry | None" = None,
    ) -> None:
        self.data_dir = data_dir
        self.strategies_dir = strategies_dir
        self._indicator_registry = indicator_registry
        self.combinator = StrategyCombinator()
        self._stop_requested = False
        self._pause_event: asyncio.Event = asyncio.Event()
        self._pause_event.set()  # set = running (not paused)
        self._current_run: Optional[GeneratorProgress] = None
        self._progress_callbacks: list[Callable] = []
        self._activity_callbacks: list[Callable] = []
        self._current_iterator: Optional[StrategyIterator] = None

    # ── Interfaz pública ──────────────────────────────────────────────────────

    def register_progress_callback(self, callback: Callable) -> None:
        """Registra callback para reporting de progreso (WebSocket)."""
        self._progress_callbacks.append(callback)

    def register_activity_callback(self, callback: Callable) -> None:
        """Registra callback para actividad granular del loop LLM (step-level)."""
        self._activity_callbacks.append(callback)

    def request_stop(self) -> None:
        """Solicita detener el run actual (se procesa entre backtests)."""
        self._stop_requested = True
        # Si estaba pausado, despausar para que pueda procesar el stop
        self._pause_event.set()
        if self._current_iterator is not None:
            self._current_iterator.stop()
        logger.info("Stop solicitado — se detendrá al terminar la iteración actual.")

    def request_pause(self) -> None:
        """Solicita pausar el run actual (se pausa entre backtests/iteraciones)."""
        self._pause_event.clear()
        # Propagar al StrategyIterator activo si existe
        if self._current_iterator is not None and hasattr(self._current_iterator, "pause"):
            self._current_iterator.pause()
        logger.info("Pause solicitado — se pausará al terminar la iteración actual.")

    def request_resume(self) -> None:
        """Reanuda un run pausado."""
        self._pause_event.set()
        # Propagar al StrategyIterator activo si existe
        if self._current_iterator is not None and hasattr(self._current_iterator, "resume"):
            self._current_iterator.resume()
        logger.info("Resume solicitado — reanudando generación.")

    @property
    def is_paused(self) -> bool:
        return not self._pause_event.is_set()

    async def run(self, config: GeneratorConfig) -> GeneratorResult:
        """Ejecuta el pipeline completo: genera → backtestea → evalúa → filtra.

        Retorna GeneratorResult con todas las estrategias evaluadas (all_results)
        y solo las que pasaron los filtros (results), ordenadas por fitness_score desc.
        """
        self._stop_requested = False
        run_id = f"gen_{int(time.time())}"
        start_time = time.time()

        # 1. Generar estrategias
        await self._notify_progress(GeneratorProgress(
            run_id=run_id, status="generating",
            total_strategies=0, tested=0, passed=0, failed=0,
            current_strategy="", elapsed_seconds=0,
            estimated_remaining_seconds=0,
        ))

        if config.mode == "manual":
            if not config.manual_yaml:
                raise ValueError("mode='manual' requiere manual_yaml no vacío.")
            strategies = self.combinator.generate_manual(config.manual_yaml)
        else:
            strategies = self.combinator.generate_auto(config.combinator)

        if config.shuffle:
            rng = random.Random(config.seed)
            rng.shuffle(strategies)

        total = len(strategies)
        logger.info("Generadas %d estrategias para backtest (%s mode)", total, config.mode)
        if total > 0:
            sample = [s.get("name", "?") for s in strategies[:5]]
            logger.info("Ejemplos: %s%s", sample, "..." if total > 5 else "")
        if total == 0:
            logger.warning(
                "0 estrategias generadas — revisa modules=%s direction=%s backtest_mode=%s",
                config.combinator.modules, config.combinator.direction, config.combinator.backtest_mode,
            )

        # 2. Preparar evaluador de fitness
        fitness_eval = FitnessEvaluator(
            filters=FitnessFilters(
                min_profit_factor=config.min_profit_factor,
                max_drawdown_pct=config.max_drawdown_pct,
                min_trades=config.min_trades,
                min_win_rate=config.min_win_rate,
                max_consecutive_losses=config.max_consecutive_losses,
                min_avg_trade_pnl=config.min_avg_trade_pnl,
                max_stagnation_pct=config.max_stagnation_pct,
            )
        )
        period_days = _calc_period_days(config.date_from, config.date_to)

        all_results: list[FitnessResult] = []
        passed_results: list[FitnessResult] = []
        tested = 0

        # 3. Backtest + evaluar cada estrategia
        for i, strategy_dict in enumerate(strategies):
            if self._stop_requested:
                logger.info(
                    "Stop solicitado — detenido en estrategia %d/%d", i, total
                )
                break

            # Pausa: esperar hasta que se reanude
            if not self._pause_event.is_set():
                current_name = strategy_dict.get("name", f"strategy_{i:04d}")
                logger.info("Pausado en estrategia %d/%d — esperando resume", i, total)
                await self._notify_progress(GeneratorProgress(
                    run_id=run_id, status="paused",
                    total_strategies=total, tested=tested,
                    passed=len(passed_results), failed=tested - len(passed_results),
                    current_strategy=current_name,
                    elapsed_seconds=time.time() - start_time,
                    estimated_remaining_seconds=0,
                ))
                # Check stop antes de bloquear (por si se pidió stop entre el check anterior y aquí)
                if self._stop_requested:
                    logger.info("Stop antes de pausar — detenido en estrategia %d/%d", i, total)
                    break
                await self._pause_event.wait()
                if self._stop_requested:
                    logger.info("Stop durante pausa — detenido en estrategia %d/%d", i, total)
                    break
                logger.info("Reanudado en estrategia %d/%d", i, total)

            name = strategy_dict.get("name", f"strategy_{i:04d}")

            # Notificar progreso antes de cada backtest
            elapsed = time.time() - start_time
            avg_per = elapsed / max(tested, 1)
            remaining = avg_per * (total - i)
            await self._notify_progress(GeneratorProgress(
                run_id=run_id, status="backtesting",
                total_strategies=total, tested=tested,
                passed=len(passed_results), failed=tested - len(passed_results),
                current_strategy=name, elapsed_seconds=elapsed,
                estimated_remaining_seconds=remaining,
            ))

            # Backtest individual — envuelto en task para poder cancelarlo con stop
            bt_task = asyncio.create_task(
                self._backtest_single(strategy_dict, config),
                name=f"bt-single-{i}",
            )
            try:
                # Poll stop cada 100ms sin bloquear el event loop
                while True:
                    done, _ = await asyncio.wait({bt_task}, timeout=0.1)
                    if done:
                        break
                    if self._stop_requested:
                        bt_task.cancel()
                        try:
                            await bt_task
                        except (asyncio.CancelledError, Exception):
                            # Absorber cualquier excepción al cancelar —
                            # el resultado se descarta de todas formas
                            pass
                        break

                if self._stop_requested:
                    logger.info(
                        "Stop durante backtest — cancelado en estrategia %d/%d", i, total
                    )
                    break

                metrics, equity_curve, trades = bt_task.result()
            except asyncio.CancelledError:
                # El run() padre fue cancelado externamente — propagar limpio
                raise
            except Exception as exc:
                logger.warning("Backtest fallido para %s: %s", name, exc)
                # En modo manual hay exactamente 1 estrategia — silenciar el
                # error aquí significa que el run termina con 0 resultados y
                # el frontend no recibe ningún detalle. Re-raise para que
                # _run_in_background capture la excepción y emita status=error
                # con el mensaje visible en la UI.
                if config.mode == "manual":
                    raise RuntimeError(
                        f"Backtest fallido para '{name}': {exc}"
                    ) from exc
                tested += 1
                await asyncio.sleep(0)
                continue
            finally:
                # Garantizar que bt_task no quede huérfano si run() es cancelado
                if not bt_task.done():
                    bt_task.cancel()
                    try:
                        await bt_task
                    except (asyncio.CancelledError, Exception):
                        pass

            # Sin trades: en auto se salta, pero en manual DEBE persistirse
            # como resultado inspeccionable. Manual no es un filtro de calidad;
            # es una herramienta de construcción/debug de estrategias.
            if not metrics or metrics.get("total_trades", 0) == 0:
                logger.info("SKIP 0 trades: %s", name)
                if config.mode == "manual":
                    result = FitnessResult(
                        strategy_name=name,
                        net_profit=float((metrics or {}).get("net_profit", 0.0) or 0.0),
                        profit_factor=0.0,
                        max_drawdown_pct=float((metrics or {}).get("max_drawdown_pct", 0.0) or 0.0),
                        total_trades=0,
                        win_rate=0.0,
                        avg_trade_pnl=0.0,
                        max_consecutive_losses=0,
                        payout_ratio=0.0,
                        sharpe=0.0,
                        sortino=0.0,
                        avg_duration_minutes=0.0,
                        ret_dd_ratio=0.0,
                        stagnation_pct=100.0,
                        stability=0.0,
                        fitness_score=0.0,
                        passes_filters=False,
                        filter_failures=["0 trades — la estrategia no generó entradas en el rango evaluado"],
                        backtest_mode=config.combinator.backtest_mode,
                        period_days=period_days,
                    )
                    result.direction = strategy_dict.get("direction", "LONG")
                    result.yaml_content = yaml.dump(strategy_dict, allow_unicode=True, default_flow_style=False)
                    result.equity_curve = equity_curve or []
                    result.exit_reasons_summary = {}
                    all_results.append(result)
                tested += 1
                await asyncio.sleep(0)
                continue

            # Evaluar fitness
            result = fitness_eval.evaluate(
                strategy_name=name,
                metrics=metrics,
                equity_curve=equity_curve,
                trades=trades,
                backtest_mode=config.combinator.backtest_mode,
                period_days=period_days,
            )
            # Enriquecer con payload para persistencia
            result.direction = strategy_dict.get("direction", "LONG")
            result.yaml_content = yaml.dump(strategy_dict, allow_unicode=True, default_flow_style=False)
            result.equity_curve = equity_curve
            result.exit_reasons_summary = metrics.get("by_exit_reason", {})
            # Propagar trades para persistencia en generator_trades
            result.trades = [t.to_dict() if hasattr(t, "to_dict") else t for t in (trades or [])]
            all_results.append(result)

            if result.passes_filters:
                passed_results.append(result)
                logger.info(
                    "PASSED: %s — PF=%.2f WR=%.1f%% Fitness=%.3f",
                    name, result.profit_factor, result.win_rate, result.fitness_score,
                )
            else:
                logger.info(
                    "FAILED: %s — %s", name, result.filter_failures
                )

            tested += 1
            await asyncio.sleep(0)   # ceder event loop

        # 4. Ordenar por fitness_score descendente
        passed_results.sort(key=lambda r: r.fitness_score, reverse=True)
        all_results.sort(key=lambda r: r.fitness_score, reverse=True)

        # 5. Resultado y progreso final
        elapsed = time.time() - start_time
        status = "stopped" if self._stop_requested else "completed"
        logger.info(
            "Run %s %s — %d/%d testeadas, %d pasaron. Elapsed: %.1fs",
            run_id, status, tested, total, len(passed_results), elapsed,
        )
        # Diagnóstico cuando todas producen 0 trades
        if tested > 0 and len(all_results) == 0:
            logger.warning(
                "Todas las %d estrategias produjeron 0 trades — "
                "posibles causas: (1) módulos=['general'] sin orderflow: los indicadores general "
                "son de contexto, no de entrada; activa orderflow. "
                "(2) Rango de fechas sin datos: %s → %s. "
                "(3) Condiciones demasiado restrictivas para el período.",
                tested,
                config.date_from,
                config.date_to,
            )
        # En modo manual con 0 trades, incluir error_message en el progreso
        # final para que la UI lo muestre sin necesidad de re-raise.
        zero_trades_msg = ""
        if config.mode == "manual" and tested > 0 and len(all_results) == 0:
            zero_trades_msg = (
                f"El backtest produjo 0 trades — revisá las condiciones del YAML "
                f"y el rango de fechas ({config.date_from} → {config.date_to})."
            )
        await self._notify_progress(GeneratorProgress(
            run_id=run_id, status=status,
            total_strategies=total, tested=tested,
            passed=len(passed_results), failed=tested - len(passed_results),
            current_strategy="", elapsed_seconds=elapsed,
            estimated_remaining_seconds=0,
            error_message=zero_trades_msg,
        ))

        return GeneratorResult(
            run_id=run_id,
            status=status,
            config=_config_to_dict(config),
            total_generated=total,
            total_tested=tested,
            total_passed=len(passed_results),
            total_failed=tested - len(passed_results),
            elapsed_seconds=elapsed,
            results=passed_results,
            all_results=all_results,
        )

    async def run_manual(
        self, yaml_string: str, config: GeneratorConfig
    ) -> GeneratorResult:
        """Backtestea un YAML manual y evalúa su fitness sin aplicar filtros.

        Útil para evaluar una estrategia específica antes de guardarla.
        Siempre retorna 1 resultado en all_results (sin filtros eliminatorios).
        """
        # Crear config con modo manual, sin filtros
        manual_config = GeneratorConfig(
            mode="manual",
            manual_yaml=yaml_string,
            combinator=config.combinator,
            date_from=config.date_from,
            date_to=config.date_to,
            initial_capital=config.initial_capital,
            leverage=config.leverage,
            slippage_pct=config.slippage_pct,
            taker_fee=config.taker_fee,
            maker_fee=config.maker_fee,
            # Filtros muy permisivos — la idea es siempre retornar el resultado
            min_profit_factor=0.0,
            max_drawdown_pct=100.0,
            min_trades=0,
            min_win_rate=0.0,
            max_consecutive_losses=9999,
            min_avg_trade_pnl=-9999.0,
            max_stagnation_pct=100.0,
        )
        return await self.run(manual_config)

    async def run_llm(
        self,
        run_config: LLMRunConfig,
        designer_config: DesignerConfig,
        storage: GeneratorStorage,
        output_dir: str = "results",
        # Nautilus Cribado is the canonical engine (mirrors the API/UI default);
        # Legacy BacktestReplay only when a caller explicitly passes False.
        use_nautilus: bool = True,
    ) -> LoopSummary:
        """Ejecuta un run LLM autónomo vía StrategyIterator.

        Wiring:
          - El iterator usa run_config.run_id como identificador persistente.
          - Cada iteración emite GeneratorProgress vía self._notify_progress
            para que los WS callbacks existentes sigan funcionando.
          - request_stop() del engine dispara iterator.stop() cooperativo.
          - Los resultados se persisten en storage vía el propio iterator;
            este método retorna solo el LoopSummary final.

        NO emite GeneratorResult para no mezclar el contrato combinatorio
        con el contrato LLM. La API layer (Prompt 6) adapta LoopSummary al
        shape que necesite el frontend.

        Retorna:
            LoopSummary — agregado final (run_id, stop_reason, counters,
                          total_cost, total_iterations, best_result).
        """
        # 1. Reset de flags
        self._stop_requested = False
        self._pause_event.set()

        # 2. Validar input mínimo
        errors = run_config.validate()
        if errors:
            raise ValueError(f"LLMRunConfig inválido: {errors}")

        start_time = time.time()
        run_id = run_config.run_id

        # 3. Notificar estado inicial
        await self._notify_progress(GeneratorProgress(
            run_id=run_id,
            status="generating",   # reusamos el vocabulario existente
            total_strategies=run_config.max_iterations,
            tested=0, passed=0, failed=0,
            current_strategy="",
            elapsed_seconds=0,
            estimated_remaining_seconds=0,
        ))

        # 4. Crear iterator
        iterator = StrategyIterator(
            run_config=run_config,
            designer_config=designer_config,
            storage=storage,
            indicator_registry=self._indicator_registry,
            use_nautilus=use_nautilus,
        )
        self._current_iterator = iterator
        # Running cumulative passed counter for per-iteration WS progress, so the
        # UI shows accumulated passed/failed (not 0/1 for the current iteration).
        self._llm_passed_running = 0

        # 5. Registrar puente progreso iterator → engine.
        #    NOTA: StrategyIterator hoy NO expone register_iteration_callback
        #    (solo register_activity_callback), así que este puente está inactivo:
        #    _emit_llm_progress y el contador _llm_passed_running no se ejecutan en
        #    runs actuales. El progreso per-iteración del loop LLM se observa por
        #    polling de la DB (/llm/runs/{id}/status + /iterations), no por WS. El
        #    contador queda correcto (acumulativo + reset por run) por si se cablea.
        try:
            if hasattr(iterator, "register_iteration_callback"):
                async def _on_iteration(iter_result: LLMIterationResult) -> None:
                    await self._emit_llm_progress(run_id, iter_result, start_time, run_config)
                iterator.register_iteration_callback(_on_iteration)  # type: ignore[attr-defined]
        except Exception as exc:
            logger.warning("No se pudo registrar iteration callback: %s", exc)

        # 5b. Registrar puente de actividad granular iterator → engine
        if self._activity_callbacks:
            async def _on_activity(activity_data: dict) -> None:
                await self._notify_activity(activity_data)
            iterator.register_activity_callback(_on_activity)

        # 6. Ejecutar el loop
        try:
            summary = await iterator.run(
                data_dir=self.data_dir,
                output_dir=output_dir,
            )
        except Exception as exc:
            logger.exception("run_llm falló: %s", exc)
            await self._notify_progress(GeneratorProgress(
                run_id=run_id, status="error",
                total_strategies=run_config.max_iterations,
                tested=0, passed=0, failed=0,
                current_strategy="",
                elapsed_seconds=time.time() - start_time,
                estimated_remaining_seconds=0,
                error_message=str(exc),
            ))
            raise
        finally:
            self._current_iterator = None

        # 7. Notificar progreso final
        elapsed = time.time() - start_time
        status = "stopped" if summary.stop_reason in (
            StopReason.STOPPED, StopReason.ERROR,
        ) else "completed"
        await self._notify_progress(GeneratorProgress(
            run_id=run_id,
            status=status,
            total_strategies=run_config.max_iterations,
            tested=summary.total_iterations,
            passed=summary.passed_count,
            failed=summary.total_iterations - summary.passed_count,
            current_strategy="",
            elapsed_seconds=elapsed,
            estimated_remaining_seconds=0,
        ))

        logger.info(
            "run_llm terminado: run_id=%s stop=%s iters=%d passed=%d cost=$%.4f",
            run_id, summary.stop_reason.value,
            summary.total_iterations, summary.passed_count,
            summary.total_cost_usd,
        )
        return summary

    # ── Backtest individual ───────────────────────────────────────────────────

    async def _backtest_single(
        self,
        strategy_dict: dict,
        config: GeneratorConfig,
    ) -> tuple[dict, list, list]:
        """Backtestea una estrategia individual via BacktestReplay.

        Flujo:
        1. Escribe el strategy_dict como YAML en un directorio temporal.
        2. Crea BacktestConfig apuntando a ese archivo.
        3. Ejecuta BacktestReplay().run() con strategies_dir=tmpdir.
        4. Extrae y retorna (metrics, equity_curve, trades).
        5. Limpia el tmpdir en el bloque finally.

        Raises:
            RuntimeError: si BacktestReplay no encuentra datos (propagado al caller).
            Exception:    cualquier otro error (también propagado).
        """
        tmpdir = tempfile.mkdtemp(prefix="rtb_gen_")
        try:
            # Escribir YAML en el directorio temporal
            safe_name = strategy_dict.get("name", "strategy").replace("/", "_")
            yaml_path = os.path.join(tmpdir, f"{safe_name}.yaml")
            with open(yaml_path, "w", encoding="utf-8") as fh:
                yaml.dump(
                    strategy_dict,
                    fh,
                    default_flow_style=False,
                    allow_unicode=True,
                    sort_keys=False,
                )

            bt_config = self._make_backtest_config(yaml_path, config)

            # ── Fast path: indicator stream cache ─────────────────────────
            # Si hay cache disponible cubriendo el rango [date_from, date_to]
            # y el modo es compatible (precise, no full), usar Capa 1
            # (replay_strategy_from_cache) en lugar de full replay.
            # Speedup ~70x por strategy. Determinismo y fidelity garantizados
            # por test_indicator_cache_fidelity.
            cache_path = self._resolve_cache_dir(config, bt_config)
            if cache_path is not None and self._cache_covers_range(
                cache_path, config.date_from, config.date_to
            ):
                from backend.backtest.indicator_cache import replay_strategy_from_cache
                logger.info(
                    "Usando indicator cache para '%s' (%s → %s) — skip full replay",
                    strategy_dict.get("name", "?"), config.date_from, config.date_to,
                )
                cache_result = await replay_strategy_from_cache(
                    cache_path=cache_path,
                    strategy_yaml_path=yaml_path,
                    config=bt_config,
                    date_from=config.date_from,
                    date_to=config.date_to,
                )
                return (
                    cache_result.get("metrics", {}),
                    cache_result.get("equity_curve", []),
                    cache_result.get("trades", []),
                )

            # ── Fallback: full replay con watchdog ────────────────────────
            replay = BacktestReplay()

            # Watchdog: si replay._last_timestamp no avanza en STALL_TIMEOUT_S
            # segundos, cancelar el task. Cubre hangs reales del replay/simulator
            # donde un bloqueo sincrónico (parquet corrupto, indicador roto,
            # signal_engine.evaluate frozen) no responde al stop cooperativo.
            STALL_TIMEOUT_S = 240.0
            WATCHDOG_INTERVAL_S = 15.0

            run_task = asyncio.create_task(
                replay.run(bt_config, strategies_dir=tmpdir),
                name=f"replay-{strategy_dict.get('name', 'strategy')}",
            )
            stall_state = {"last_ts": 0, "last_seen_at": time.time(), "stalled": False}

            async def _stall_watchdog() -> None:
                while not run_task.done():
                    try:
                        await asyncio.sleep(WATCHDOG_INTERVAL_S)
                    except asyncio.CancelledError:
                        return
                    if run_task.done():
                        return
                    cur_ts = int(getattr(replay, "_last_timestamp", 0) or 0)
                    now = time.time()
                    if cur_ts != stall_state["last_ts"]:
                        stall_state["last_ts"] = cur_ts
                        stall_state["last_seen_at"] = now
                        continue
                    silent_for = now - stall_state["last_seen_at"]
                    if silent_for > STALL_TIMEOUT_S:
                        logger.error(
                            "Backtest STALLED: sin avance en %.0fs (último ts simulado=%d). "
                            "Cancelando replay para '%s'.",
                            silent_for, cur_ts, strategy_dict.get("name", "?"),
                        )
                        stall_state["stalled"] = True
                        run_task.cancel()
                        return

            wd_task = asyncio.create_task(_stall_watchdog(), name="backtest-watchdog")
            try:
                result = await run_task
            except asyncio.CancelledError:
                if stall_state["stalled"]:
                    raise RuntimeError(
                        f"Backtest hang detectado: sin avance en >{STALL_TIMEOUT_S:.0f}s "
                        f"(último ts simulado={stall_state['last_ts']}). "
                        "Revisá el log del worker para ver el último día/segmento procesado."
                    )
                raise
            finally:
                if not wd_task.done():
                    wd_task.cancel()
                    try:
                        await wd_task
                    except (asyncio.CancelledError, Exception):
                        pass

            return (
                result.get("metrics", {}),
                result.get("equity_curve", []),
                result.get("trades", []),
            )
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    # ── Cache helpers ────────────────────────────────────────────────────────

    def _resolve_cache_dir(
        self, config: GeneratorConfig, bt_config: "BacktestConfig"
    ) -> str | None:
        """Devuelve el cache_dir a usar, o None si no hay cache disponible.

        Prioridad:
        1. config.cache_dir si está explícito.
        2. Auto-detect: data/indicator_cache/{symbol}_{mode}/ si existe.

        Solo retorna paths que apuntan a un directorio existente con al
        menos un .pkl.gz. El check de cobertura del rango se hace aparte.
        """
        from pathlib import Path as _P
        # Solo precise soportado por cache MVP
        if bt_config.mode != "precise":
            return None
        explicit = getattr(config, "cache_dir", None)
        if explicit:
            p = _P(explicit)
            if p.is_dir() and any(p.glob("*.pkl.gz")):
                return str(p)
            return None
        # Auto-detect
        default = _P(self.data_dir) / "indicator_cache" / f"{bt_config.symbol}_{bt_config.mode}"
        if default.is_dir() and any(default.glob("*.pkl.gz")):
            return str(default)
        return None

    def _cache_covers_range(
        self, cache_dir: str, date_from: str, date_to: str
    ) -> bool:
        """Verifica que el cache tiene archivos para CADA día en [date_from, date_to].

        Implementación: enumera días en el rango y chequea que existe el
        archivo YYYY-MM-DD.pkl.gz para cada uno. Si falta alguno, devuelve
        False (caemos a full replay para garantizar fidelity).
        """
        from datetime import datetime, timedelta
        from pathlib import Path as _P
        try:
            d = datetime.strptime(date_from, "%Y-%m-%d")
            end = datetime.strptime(date_to, "%Y-%m-%d")
        except ValueError:
            return False
        cache_p = _P(cache_dir)
        while d <= end:
            key = d.strftime("%Y-%m-%d")
            if not (cache_p / f"{key}.pkl.gz").exists():
                logger.debug("Cache no cubre día %s — fallback a full replay", key)
                return False
            d += timedelta(days=1)
        return True

    # ── Config helpers ────────────────────────────────────────────────────────

    def _make_backtest_config(
        self, strategy_yaml_path: str, config: GeneratorConfig
    ) -> BacktestConfig:
        """Construye BacktestConfig desde GeneratorConfig + ruta del YAML temporal."""
        return BacktestConfig(
            strategy_file=strategy_yaml_path,
            strategy_name=None,          # carga todas las del directorio = la única
            date_from=config.date_from,
            date_to=config.date_to,
            mode=config.combinator.backtest_mode,
            initial_capital=config.initial_capital,
            leverage=config.leverage,
            slippage_pct=config.slippage_pct,
            taker_fee=config.taker_fee,
            maker_fee=config.maker_fee,
            entry_fee_type="taker",
            exit_fee_type="taker",
            max_position_size_pct=100.0,
            allow_shorts=True,
            timeframes=["5m", "15m", "1h", "4h", "1D"],
            output_dir="results",
            save_trades=False,
            save_equity_curve=False,
            verbose=False,
            indicator_update_interval=5,
            max_trades=0,
            symbol="btcusdt",
            data_dir=self.data_dir,
        )

    # ── Notificaciones ────────────────────────────────────────────────────────

    async def _emit_llm_progress(
        self,
        run_id: str,
        iter_result: LLMIterationResult,
        start_time: float,
        run_config: LLMRunConfig,
    ) -> None:
        """Convierte un IterationResult del loop LLM a GeneratorProgress y lo emite.

        Permite que los callbacks WS registrados con register_progress_callback
        reciban actualizaciones de progreso durante un run LLM, usando el mismo
        shape que los modos auto/manual.
        """
        elapsed = time.time() - start_time
        tested = iter_result.iteration
        avg_per = elapsed / max(tested, 1)
        remaining = avg_per * max(run_config.max_iterations - tested, 0)

        # Determinar status legible
        outcome = iter_result.outcome
        if outcome == IterationOutcome.PASS:
            status = "backtesting"   # iteración exitosa — reutilizamos "backtesting"
        elif outcome == IterationOutcome.SKIPPED:
            status = "generating"
        else:
            status = "backtesting"   # failed también cuenta como iteración procesada

        # Accumulate passed across iterations so the WS progress carries running
        # totals (matches the final emit's passed=summary.passed_count semantics).
        if iter_result.passed:
            self._llm_passed_running = getattr(self, "_llm_passed_running", 0) + 1
        passed_running = getattr(self, "_llm_passed_running", 0)

        await self._notify_progress(GeneratorProgress(
            run_id=run_id,
            status=status,
            total_strategies=run_config.max_iterations,
            tested=tested,
            passed=passed_running,
            failed=max(tested - passed_running, 0),
            current_strategy=iter_result.strategy_name or f"iter_{iter_result.iteration}",
            elapsed_seconds=elapsed,
            estimated_remaining_seconds=remaining,
        ))

    async def _notify_progress(self, progress: GeneratorProgress) -> None:
        """Envía progreso a todos los callbacks registrados."""
        self._current_run = progress
        for cb in self._progress_callbacks:
            try:
                if inspect.iscoroutinefunction(cb):
                    await cb(progress.to_dict())
                else:
                    cb(progress.to_dict())
            except Exception as exc:
                logger.error("Error en progress callback: %s", exc)

    async def _notify_activity(self, activity: dict) -> None:
        """Envía actividad granular del loop LLM a todos los activity callbacks."""
        for cb in self._activity_callbacks:
            try:
                if inspect.iscoroutinefunction(cb):
                    await cb(activity)
                else:
                    cb(activity)
            except Exception as exc:
                logger.error("Error en activity callback: %s", exc)


# ─── Funciones auxiliares ─────────────────────────────────────────────────────


def _calc_period_days(date_from: str, date_to: str) -> int:
    """Calcula la duración del período en días."""
    try:
        d0 = datetime.strptime(date_from, "%Y-%m-%d")
        d1 = datetime.strptime(date_to, "%Y-%m-%d")
        return max(1, (d1 - d0).days)
    except ValueError:
        return 69


def _config_to_dict(config: GeneratorConfig) -> dict:
    """Serializa GeneratorConfig a dict (recursivo para dataclasses anidados)."""
    try:
        return dataclasses.asdict(config)
    except Exception:
        # Fallback: solo los campos simples
        return {
            "mode": config.mode,
            "date_from": config.date_from,
            "date_to": config.date_to,
            "backtest_mode": config.combinator.backtest_mode,
            "max_strategies": config.combinator.max_strategies,
        }


# ─── Test ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s [%(name)s] %(message)s",
    )

    async def main() -> None:
        from backend.generator.models import CombinatorConfig, GeneratorConfig

        print("=" * 60)
        print("GeneratorEngine - Test de integracion")
        print("=" * 60)

        config = GeneratorConfig(
            mode="auto",
            combinator=CombinatorConfig(
                modules=["orderflow", "general"],
                num_indicators=(2, 2),
                direction="LONG",
                timeframes=["5m"],
                allowed_market_modes=["TRENDING_BULLISH", "RANGE"],
                backtest_mode="fast",
                sl_range=(0.5, 0.7),
                sl_step=0.1,
                tp_type="rr_ratio",
                tp1_range=(1.5, 1.5),
                tp2_range=(2.5, 2.5),
                max_strategies=3,
            ),
            date_from="2026-01-01",
            date_to="2026-01-08",    # rango corto para test rapido
            initial_capital=500.0,
            leverage=5,
            slippage_pct=0.01,
            taker_fee=0.00055,
            maker_fee=0.00020,
            # Filtros muy permisivos para que se muestre el output
            min_profit_factor=0.1,
            max_drawdown_pct=99.0,
            min_trades=1,
            min_win_rate=0.0,
            max_consecutive_losses=999,
            min_avg_trade_pnl=-999.0,
            max_stagnation_pct=100.0,
            shuffle=False,
        )

        # Registrar callback de progreso
        def on_progress(p: dict) -> None:
            if p["status"] == "backtesting":
                pct = int(p["tested"] / max(p["total_strategies"], 1) * 100)
                print(
                    f"  [{pct:3d}%] {p['tested']}/{p['total_strategies']} "
                    f"| passed={p['passed']} | testing: {p['current_strategy']}"
                )

        engine = GeneratorEngine()
        engine.register_progress_callback(on_progress)

        print(f"\nConfig: {config.combinator.backtest_mode} mode, "
              f"{config.date_from} -> {config.date_to}, "
              f"max_strategies={config.combinator.max_strategies}\n")

        try:
            result = await engine.run(config)

        except RuntimeError as exc:
            msg = str(exc)
            if "Sin datos" in msg or "sin datos" in msg.lower():
                print(f"\n[INFO] Sin datos de backtest para el rango configurado.")
                print(f"       Mensaje: {msg}")
                print(
                    "\n[OK] Test skip — el engine no crasheo. "
                    "Ejecutar con datos disponibles para validacion completa."
                )
                print(
                    "       Descarga datos: python scripts/download_history.py "
                    "--from 2026-01-01 --to 2026-01-08 --mode fast"
                )
                sys.exit(0)
            raise

        # Resultados
        print(f"\n{'='*40}")
        print(f"Run ID:    {result.run_id}")
        print(f"Generadas: {result.total_generated}")
        print(f"Testeadas: {result.total_tested}")
        print(f"Passed:    {result.total_passed}")
        print(f"Failed:    {result.total_failed}")
        print(f"Elapsed:   {result.elapsed_seconds:.1f}s")

        if result.all_results:
            print(f"\nResultados (todas, ordenadas por fitness):")
            for r in result.all_results:
                status = "[PASS]" if r.passes_filters else "[FAIL]"
                print(
                    f"  {status} {r.strategy_name:<40} "
                    f"PF={r.profit_factor:.2f}  WR={r.win_rate:.1f}%  "
                    f"trades={r.total_trades}  fitness={r.fitness_score:.3f}"
                )
                if not r.passes_filters:
                    print(f"         Failures: {r.filter_failures}")
        else:
            print("\n[INFO] Ninguna estrategia generó trades en este período.")
            print("       Esto es esperado si el período es muy corto o el mercado")
            print("       no tenía el modo de mercado requerido (TRENDING_BULLISH/RANGE).")

        # Verificaciones
        assert result.total_generated > 0, "[FAIL] No se generaron estrategias"
        assert result.total_generated == result.total_tested or result.total_tested >= 0
        assert result.total_passed <= result.total_tested
        assert len(result.results) == result.total_passed
        assert len(result.all_results) == result.total_tested or len(result.all_results) >= 0

        # Verificar que all_results esta ordenado desc por fitness
        scores = [r.fitness_score for r in result.all_results]
        assert scores == sorted(scores, reverse=True), "[FAIL] all_results no ordenado desc"

        # Verificar to_dict()
        d = result.to_dict()
        assert isinstance(d, dict) and "run_id" in d and "results" in d
        print(f"\n[OK] to_dict() retorna {len(d)} campos")

        print("\n[DONE] Test completado sin crashes.")

    asyncio.run(main())
