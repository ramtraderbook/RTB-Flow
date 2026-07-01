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

        # NOTE: there is no per-iteration WS progress bridge for LLM runs.
        # StrategyIterator exposes only register_activity_callback (granular step
        # events), not a per-iteration callback. LLM per-iteration progress is
        # observed by polling the DB (/llm/runs/{id}/status + /iterations). The
        # final GeneratorProgress is still emitted at the end of this method.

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
