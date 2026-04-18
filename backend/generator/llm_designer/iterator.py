"""
StrategyIterator — RTB-Flow v1.0 LLM Designer

Loop autónomo de generación de estrategias. Orquesta:
  1. LLM → genera YAML
  2. Parser → extrae y valida YAML
  3. BacktestReplay → ejecuta backtest
  4. FitnessEvaluator → evalúa fitness
  5. Storage → persiste cada iteración
  6. ContextManager → gestiona el historial del LLM
  7. Criterios de parada → target_passed, max_budget, max_failures, patience
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
import time
from datetime import datetime, timezone
from typing import Any

import yaml

from backend.backtest.config import BacktestConfig
from backend.backtest.replay import BacktestReplay
from backend.generator.fitness import FitnessEvaluator, FitnessFilters
from backend.generator.llm_designer.context_manager import ContextManager
from backend.generator.llm_designer.models import (
    DesignerConfig,
    IterationOutcome,
    IterationResult,
    LoopSummary,
    StopReason,
)
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.llm_designer.response_parser import ResponseParser
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.llm.base import LLMProvider
from backend.llm.factory import get_provider
from backend.signals.strategy_validator import validate_strategy_dict

logger = logging.getLogger(__name__)

# ─── Helpers internos ─────────────────────────────────────────────────────────


def _make_fitness_filters(run_config: LLMRunConfig) -> FitnessFilters:
    """Convierte fitness_targets dict → FitnessFilters."""
    t = run_config.fitness_targets
    return FitnessFilters(
        min_profit_factor=float(t.get("min_pf", 1.0)),
        max_drawdown_pct=float(t.get("max_dd", 15.0)),
        min_trades=int(t.get("min_trades", 10)),
        min_win_rate=float(t.get("min_win_rate", 40.0)),
        max_consecutive_losses=int(t.get("max_consec_loss", 15)),
        min_avg_trade_pnl=float(t.get("min_avg_pnl", 0.0)),
        max_stagnation_pct=float(t.get("max_stagnation", 30.0)),
    )


def _calc_period_days(date_from: str, date_to: str) -> int:
    try:
        from datetime import datetime as dt
        d0 = dt.strptime(date_from, "%Y-%m-%d")
        d1 = dt.strptime(date_to, "%Y-%m-%d")
        return max(1, (d1 - d0).days)
    except ValueError:
        return 69


def _apply_position_size_override(yaml_data: dict, run_config: LLMRunConfig) -> dict:
    """Inyecta position_size desde run_config, sobreescribiendo lo que ponga el LLM."""
    sp = run_config.sizing_params
    sizing_mode = run_config.sizing_mode

    if sizing_mode == "fixed_usd":
        ps = {
            "sizing_mode": "fixed_usd",
            "fixed_usd_amount": float(sp.get("fixed_usd", 100.0)),
        }
    elif sizing_mode == "pct_capital":
        pct = float(sp.get("position_pct", sp.get("base_pct", 5.0)))
        ps = {
            "sizing_mode": "convergence",
            "base_pct": pct,
            "per_extra_optional": 0.0,
            "max_pct": pct,
        }
    else:  # convergence
        ps = {
            "sizing_mode": "convergence",
            "base_pct": float(sp.get("base_pct", 1.0)),
            "per_extra_optional": float(sp.get("per_extra", sp.get("per_extra_optional", 0.25))),
            "max_pct": float(sp.get("max_pct", 2.5)),
        }

    yaml_data = dict(yaml_data)
    yaml_data["position_size"] = ps
    return yaml_data


def _summarize_metrics_for_feedback(metrics: dict[str, Any]) -> dict[str, Any]:
    """Extrae las métricas más relevantes para el feedback al LLM."""
    keys = [
        "total_trades", "total_pnl", "profit_factor", "win_rate",
        "max_drawdown_pct", "avg_trade", "sharpe_ratio", "sortino_ratio",
        "avg_duration_seconds", "max_consecutive_losses",
    ]
    return {k: metrics[k] for k in keys if k in metrics}


# ─── StrategyIterator ─────────────────────────────────────────────────────────


class StrategyIterator:
    """Loop autónomo de generación y evaluación de estrategias LLM.

    Uso típico:
        iterator = StrategyIterator(run_config, designer_config, storage)
        summary = await iterator.run(data_dir="data", output_dir="results")

    Para detener externamente:
        iterator.stop()  # el loop termina al final de la iteración en curso
    """

    def __init__(
        self,
        run_config: LLMRunConfig,
        designer_config: DesignerConfig,
        storage: GeneratorStorage,
        provider: LLMProvider | None = None,
    ) -> None:
        self._run = run_config
        self._cfg = designer_config
        self._storage = storage

        # Proveedor LLM
        self._provider: LLMProvider = provider or get_provider(
            designer_config.provider,
            model=designer_config.model,
        )

        # Componentes del loop
        self._parser = ResponseParser()
        self._prompt_builder = PromptBuilder(run_config, designer_config)
        self._ctx_manager = ContextManager(self._provider, designer_config)
        self._fitness_eval = FitnessEvaluator(filters=_make_fitness_filters(run_config))

        # Estado del loop
        self._stop_flag = asyncio.Event()
        self._total_cost: float = 0.0

    # ── Control externo ───────────────────────────────────────────────────────

    def stop(self) -> None:
        """Solicita detención cooperative del loop al final de la iteración en curso."""
        self._stop_flag.set()
        logger.info("[StrategyIterator] Detención solicitada externamente.")

    # ── Loop principal ────────────────────────────────────────────────────────

    async def run(
        self,
        data_dir: str = "data",
        output_dir: str = "results",
    ) -> LoopSummary:
        """Ejecuta el loop autónomo y retorna el resumen final.

        Args:
            data_dir:   Directorio de datos históricos para el backtester.
            output_dir: Directorio de salida para reportes del backtester.
        """
        run_id = self._run.run_id
        max_iter = self._run.max_iterations
        start_time = time.time()

        summary = LoopSummary(run_id=run_id, stop_reason=StopReason.ERROR)

        # Contadores de parada
        consecutive_failures = 0
        no_improvement_count = 0
        best_fitness_seen = 0.0
        last_result: IterationResult | None = None

        # Contadores acumulados accesibles desde el except (para mark_run_completed en fallo)
        self._best_fitness = 0.0
        self._passed_count = 0
        self._failed_count = 0

        logger.info(
            "[StrategyIterator] Iniciando loop run_id=%s max_iter=%d target_passed=%d budget=$%.4f",
            run_id, max_iter, self._cfg.target_passed, self._cfg.max_budget_usd,
        )

        try:
            for iteration in range(1, max_iter + 1):

                # ── Check criterios de parada ANTES de la iteración ──────────────
                stop = self._check_stop_criteria(
                    iteration, summary, consecutive_failures, no_improvement_count
                )
                if stop:
                    summary.stop_reason = stop
                    break

                # ── Check de detención externa ────────────────────────────────────
                if self._stop_flag.is_set():
                    summary.stop_reason = StopReason.STOPPED
                    logger.info("[StrategyIterator] Loop detenido externamente en iteración %d", iteration)
                    break

                # ── Ejecutar iteración ────────────────────────────────────────────
                logger.info("[StrategyIterator] Iteración %d/%d", iteration, max_iter)
                iter_result = await self._run_iteration(
                    iteration=iteration,
                    last_result=last_result,
                    data_dir=data_dir,
                    output_dir=output_dir,
                )

                # ── Actualizar contadores ──────────────────────────────────────────
                summary.iterations.append(iter_result)
                summary.total_iterations = iteration
                summary.total_cost_usd += iter_result.cost_usd
                summary.total_prompt_tokens += iter_result.prompt_tokens
                summary.total_completion_tokens += iter_result.completion_tokens
                summary.total_latency_ms += iter_result.latency_ms
                self._total_cost = summary.total_cost_usd

                if iter_result.passed:
                    summary.passed_count += 1
                    consecutive_failures = 0
                    if iter_result.fitness_score > summary.best_fitness:
                        summary.best_fitness = iter_result.fitness_score
                        summary.best_strategy_name = iter_result.strategy_name
                elif iter_result.outcome not in (IterationOutcome.SKIPPED,):
                    summary.failed_count += 1
                    consecutive_failures += 1

                # Paciencia: mejora del fitness
                if iter_result.fitness_score > best_fitness_seen:
                    best_fitness_seen = iter_result.fitness_score
                    no_improvement_count = 0
                else:
                    no_improvement_count += 1

                # Sincronizar contadores de instancia (usados en el except)
                self._best_fitness = summary.best_fitness
                self._passed_count = summary.passed_count
                self._failed_count = summary.failed_count

                # Actualizar best en storage
                if iter_result.fitness_score > 0:
                    try:
                        await self._storage.update_run_stats(
                            run_id=run_id,
                            best_fitness=summary.best_fitness,
                            passed_count=summary.passed_count,
                            failed_count=summary.failed_count,
                        )
                    except Exception as exc:
                        logger.warning("[StrategyIterator] No se pudo actualizar run stats: %s", exc)

                last_result = iter_result

                # ── Log progreso ──────────────────────────────────────────────────
                status = "PASS" if iter_result.passed else iter_result.outcome.value
                logger.info(
                    "[StrategyIterator] iter=%d status=%s fitness=%.4f cost_total=$%.4f "
                    "passed=%d failed=%d",
                    iteration, status, iter_result.fitness_score,
                    summary.total_cost_usd, summary.passed_count, summary.failed_count,
                )

            else:
                # Loop terminó por max_iterations
                summary.stop_reason = StopReason.MAX_ITERATIONS
                summary.total_iterations = max_iter

        except Exception as exc:
            logger.exception(
                "[StrategyIterator] Loop LLM abortado por excepción no manejada en run %s",
                run_id,
            )
            try:
                await self._storage.mark_run_completed(
                    run_id=run_id,
                    final_status="failed",
                    best_fitness=self._best_fitness if self._best_fitness else None,
                    passed_count=self._passed_count,
                    failed_count=self._failed_count,
                )
            except Exception as storage_exc:
                logger.warning(
                    "[StrategyIterator] No se pudo marcar run como failed tras excepción: %s",
                    storage_exc,
                )
            raise
        finally:
            pass  # placeholder para cleanup futuro (ej: cerrar conexiones externas)

        summary.elapsed_seconds = time.time() - start_time

        # Marcar run como completado en storage
        stop_reason_met = summary.stop_reason in (
            StopReason.TARGET_REACHED, StopReason.MAX_ITERATIONS,
            StopReason.BUDGET_EXCEEDED, StopReason.PATIENCE_REACHED,
            StopReason.MAX_FAILURES, StopReason.STOPPED,
        )
        if stop_reason_met:
            try:
                await self._storage.mark_run_completed(
                    run_id=run_id,
                    final_status="completed",
                    best_fitness=summary.best_fitness,
                    passed_count=summary.passed_count,
                    failed_count=summary.failed_count,
                )
            except Exception as exc:
                logger.warning("[StrategyIterator] No se pudo marcar run como completado: %s", exc)

        logger.info(
            "[StrategyIterator] Loop terminado. stop_reason=%s passed=%d failed=%d "
            "best_fitness=%.4f total_cost=$%.6f elapsed=%.1fs",
            summary.stop_reason.value, summary.passed_count, summary.failed_count,
            summary.best_fitness, summary.total_cost_usd, summary.elapsed_seconds,
        )

        return summary

    # ── Ejecución de una iteración ────────────────────────────────────────────

    async def _run_iteration(
        self,
        iteration: int,
        last_result: IterationResult | None,
        data_dir: str,
        output_dir: str,
    ) -> IterationResult:
        """Ejecuta una iteración completa: LLM → parse → validate → backtest → fitness → persist."""

        result = IterationResult(iteration=iteration, outcome=IterationOutcome.FAIL_PARSE)
        t0 = time.time()

        # ── 1. Construir request para el LLM ─────────────────────────────────
        history = self._ctx_manager.get_history_for_request()
        request = self._prompt_builder.build_request(
            iteration=iteration,
            history=history,
            last_result=last_result,
        )

        # ── 2. Llamar al LLM ─────────────────────────────────────────────────
        try:
            response = await self._provider.generate(request)
        except Exception as exc:
            result.error_msg = f"LLM error: {exc}"
            result.outcome = IterationOutcome.FAIL_PARSE
            result.latency_ms = (time.time() - t0) * 1000
            logger.error("[StrategyIterator] LLM request fallido en iter=%d: %s", iteration, exc)
            return result

        result.prompt_tokens = response.usage.prompt_tokens
        result.completion_tokens = response.usage.completion_tokens
        result.cost_usd = response.usage.estimated_cost_usd
        result.latency_ms = response.latency_ms

        # Añadir el prompt del usuario al historial
        # (el último mensaje USER del request, que es el nuevo turno)
        user_msg = request.messages[-1] if request.messages else None
        if user_msg:
            self._ctx_manager.add_message(user_msg)
        # Añadir la respuesta del asistente al historial.
        # Para YAML_STRATEGY con prefill, el contenido devuelto por la API
        # es la continuación posterior al prefill "---". Guardamos el mensaje
        # completo (prefill + contenido) para que el historial sea coherente y
        # el LLM en la siguiente iteración vea una respuesta YAML válida, no
        # un fragmento que empieza a mitad del documento.
        from backend.llm.base import ResponseFormat
        if request.response_format == ResponseFormat.YAML_STRATEGY and not response.content.startswith("---"):
            self._ctx_manager.add_assistant("---\n" + response.content)
        else:
            self._ctx_manager.add_assistant(response.content)

        # ── 3. Parsear la respuesta ───────────────────────────────────────────
        parse_result = self._parser.parse(response.content)
        result.llm_reasoning = parse_result.reasoning
        result.yaml_raw = parse_result.yaml_raw

        if not parse_result.success:
            result.error_msg = parse_result.error
            result.outcome = IterationOutcome.FAIL_PARSE
            logger.warning(
                "[StrategyIterator] FAIL_PARSE iter=%d: %s", iteration, parse_result.error
            )
            await self._persist_iteration(result, iteration)
            return result

        yaml_dict = parse_result.yaml_dict
        result.yaml_content = parse_result.yaml_content
        result.strategy_name = str(yaml_dict.get("name", f"strategy_iter_{iteration}"))

        # ── 4. Dry-run: saltar backtest ───────────────────────────────────────
        if self._cfg.dry_run:
            result.outcome = IterationOutcome.SKIPPED
            result.yaml_content = parse_result.yaml_content
            logger.info(
                "[StrategyIterator] dry_run=True — iter=%d YAML generado: %s",
                iteration, result.strategy_name,
            )
            await self._persist_iteration(result, iteration)
            return result

        # ── 5. Validar estructura del YAML ────────────────────────────────────
        try:
            validate_errors = validate_strategy_dict(yaml_dict)
            if validate_errors:
                result.error_msg = "; ".join(validate_errors)
                result.outcome = IterationOutcome.FAIL_VALIDATE
                logger.warning(
                    "[StrategyIterator] FAIL_VALIDATE iter=%d: %s", iteration, result.error_msg
                )
                await self._persist_iteration(result, iteration)
                return result
        except Exception as exc:
            result.error_msg = f"Error en validate_strategy_dict: {exc}"
            result.outcome = IterationOutcome.FAIL_VALIDATE
            await self._persist_iteration(result, iteration)
            return result

        # ── 6/7/8. Compute pesado en thread (yaml.dump + backtest + fitness) ──
        # Se empaca en una función sync que corre en asyncio.to_thread para
        # liberar 100% el main event loop durante todo el ciclo CPU-bound.
        # El yaml.dump y el fitness eval (numpy sobre N trades + equity curve)
        # eran responsables de los warnings residuales de 500-600ms.
        period_days = _calc_period_days(self._run.date_from, self._run.date_to)

        def _compute_heavy_sync() -> tuple[dict, list, list, str | None, str, Any]:
            yaml_dict_local = _apply_position_size_override(yaml_dict, self._run)
            yaml_content_local = yaml.dump(
                yaml_dict_local,
                allow_unicode=True,
                default_flow_style=False,
                sort_keys=False,
                width=120,
            )

            # Backtest sincrónico dentro del mismo thread (vía asyncio.run sobre
            # la coroutine de replay). Evita el costo de hop a otro thread.
            metrics_l: dict = {}
            equity_l: list = []
            trades_l: list = []
            err_l: str | None = None

            safe_name = "".join(
                c if c.isalnum() or c in "-_" else "_" for c in result.strategy_name
            )
            tmpdir = tempfile.mkdtemp(prefix="rtb_designer_")
            try:
                yaml_path = os.path.join(tmpdir, f"{safe_name}.yaml")
                with open(yaml_path, "w", encoding="utf-8") as fh:
                    yaml.dump(
                        yaml_dict_local, fh, default_flow_style=False,
                        allow_unicode=True, sort_keys=False,
                    )
                bt_config = BacktestConfig(
                    strategy_file=yaml_path,
                    strategy_name=None,
                    date_from=self._run.date_from,
                    date_to=self._run.date_to,
                    mode=self._run.backtest_mode,
                    initial_capital=self._run.initial_capital,
                    leverage=self._run.leverage,
                    slippage_pct=self._run.slippage_pct,
                    taker_fee=self._run.taker_fee,
                    maker_fee=self._run.maker_fee,
                    entry_fee_type="taker",
                    exit_fee_type="taker",
                    max_position_size_pct=100.0,
                    allow_shorts=True,
                    timeframes=["5m", "15m", "1h", "4h", "1D"],
                    output_dir=output_dir,
                    save_trades=False,
                    save_equity_curve=False,
                    verbose=False,
                    indicator_update_interval=5,
                    max_trades=0,
                    symbol="btcusdt",
                    data_dir=data_dir,
                )
                replay = BacktestReplay()
                try:
                    bt_result = asyncio.run(
                        replay.run(bt_config, strategies_dir=tmpdir)
                    )
                    metrics_l = bt_result.get("metrics", {})
                    equity_l = bt_result.get("equity_curve", [])
                    trades_l = bt_result.get("trades", [])
                except Exception as exc:
                    err_l = str(exc)
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)

            if err_l:
                return metrics_l, equity_l, trades_l, err_l, yaml_content_local, None

            fitness_l = self._fitness_eval.evaluate(
                strategy_name=result.strategy_name,
                metrics=metrics_l,
                equity_curve=equity_l,
                trades=trades_l,
                backtest_mode=self._run.backtest_mode,
                period_days=period_days,
            )
            return metrics_l, equity_l, trades_l, None, yaml_content_local, fitness_l

        metrics, equity_curve, trades, bt_error, yaml_content_dump, fitness_result = (
            await asyncio.to_thread(_compute_heavy_sync)
        )
        result.yaml_content = yaml_content_dump

        if bt_error:
            result.error_msg = bt_error
            result.outcome = IterationOutcome.FAIL_BACKTEST
            logger.warning(
                "[StrategyIterator] FAIL_BACKTEST iter=%d: %s", iteration, bt_error
            )
            await self._persist_iteration(result, iteration)
            return result

        result.backtest_metrics = _summarize_metrics_for_feedback(metrics)
        result.fitness_score = fitness_result.fitness_score
        result.passed = fitness_result.passes_filters
        result.filter_failures = fitness_result.filter_failures
        result.outcome = (
            IterationOutcome.PASS if result.passed else IterationOutcome.FAIL_FITNESS
        )

        # ── 9. Persistir ──────────────────────────────────────────────────────
        await self._persist_iteration(
            result=result,
            iteration_number=iteration,
            metrics=metrics,
            equity_curve=equity_curve,
            trades=trades,
            fitness_result=fitness_result,
        )

        return result

    # ── Backtest ──────────────────────────────────────────────────────────────

    async def _run_backtest(
        self,
        yaml_dict: dict,
        strategy_name: str,
        data_dir: str,
        output_dir: str,
    ) -> tuple[dict, list, list, str | None]:
        """Ejecuta el backtest. Retorna (metrics, equity_curve, trades, error_msg)."""
        safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in strategy_name)
        tmpdir = tempfile.mkdtemp(prefix="rtb_designer_")
        try:
            yaml_path = os.path.join(tmpdir, f"{safe_name}.yaml")
            with open(yaml_path, "w", encoding="utf-8") as fh:
                yaml.dump(
                    yaml_dict, fh, default_flow_style=False,
                    allow_unicode=True, sort_keys=False
                )

            bt_config = BacktestConfig(
                strategy_file=yaml_path,
                strategy_name=None,
                date_from=self._run.date_from,
                date_to=self._run.date_to,
                mode=self._run.backtest_mode,
                initial_capital=self._run.initial_capital,
                leverage=self._run.leverage,
                slippage_pct=self._run.slippage_pct,
                taker_fee=self._run.taker_fee,
                maker_fee=self._run.maker_fee,
                entry_fee_type="taker",
                exit_fee_type="taker",
                max_position_size_pct=100.0,
                allow_shorts=True,
                timeframes=["5m", "15m", "1h", "4h", "1D"],
                output_dir=output_dir,
                save_trades=False,
                save_equity_curve=False,
                verbose=False,
                indicator_update_interval=5,
                max_trades=0,
                symbol="btcusdt",
                data_dir=data_dir,
            )

            replay = BacktestReplay()
            try:
                # El backtest es CPU-bound puro (pandas/numpy + módulos de indicadores
                # + signal engine). Aunque replay.run() es una coroutine con yields
                # cooperativos (await asyncio.sleep(0) cada 1000 klines), entre yields
                # corren 2-7 segundos de trabajo sincrónico que bloquean el main event
                # loop y tiran abajo /api/health, WS broadcasts y el IndicatorScheduler.
                #
                # Solución: ejecutar replay.run en un thread worker con su propio
                # event loop vía asyncio.run. El main loop queda 100% libre mientras
                # el backtest ejecuta. Los yields internos se vuelven no-ops dentro
                # del loop del thread, lo cual es correcto.
                def _run_replay_in_thread() -> dict:
                    return asyncio.run(replay.run(bt_config, strategies_dir=tmpdir))

                bt_result = await asyncio.to_thread(_run_replay_in_thread)
            except (RuntimeError, Exception) as exc:
                return {}, [], [], str(exc)

            return (
                bt_result.get("metrics", {}),
                bt_result.get("equity_curve", []),
                bt_result.get("trades", []),
                None,
            )

        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    # ── Persistencia ──────────────────────────────────────────────────────────

    async def _persist_iteration(
        self,
        result: IterationResult,
        iteration_number: int,
        metrics: dict | None = None,
        equity_curve: list | None = None,
        trades: list | None = None,
        fitness_result: Any = None,
    ) -> None:
        """Persiste la iteración en storage. Silencia errores para no interrumpir el loop."""
        try:
            backtest_payload: dict = {
                "strategy_name": result.strategy_name,
                "metrics": metrics or {},
                "equity_curve": equity_curve or [],
                "trades": trades or [],
                "outcome": result.outcome.value,
                "error": result.error_msg,
            }

            fitness_payload: dict = {
                "passed": result.passed,
                "score": result.fitness_score,
                "failures": result.filter_failures,
            }
            if fitness_result is not None:
                fitness_payload.update(fitness_result.to_dict())

            await self._storage.save_llm_iteration(
                run_id=self._run.run_id,
                iteration_number=iteration_number,
                strategy_yaml=result.yaml_content,
                yaml_content=result.yaml_content,
                backtest_result=backtest_payload,
                fitness_result=fitness_payload,
                source="auto",
                llm_provider=self._cfg.provider,
                llm_model=self._cfg.model or "",
                llm_reasoning=result.llm_reasoning,
            )
        except Exception as exc:
            # Resumen de datos intentados (truncado, sin campos sensibles)
            iteration_data_summary = {
                "run_id": self._run.run_id,
                "iteration_number": iteration_number,
                "strategy_name": result.strategy_name,
                "outcome": result.outcome.value,
                "fitness_score": result.fitness_score,
                "passed": result.passed,
                "yaml_len": len(result.yaml_content or "") if result.yaml_content else 0,
                "reasoning_preview": (result.llm_reasoning or "")[:200],
            }
            logger.exception(
                "[StrategyIterator] save_llm_iteration falló en iter %d del run %s. "
                "Datos que se intentaban guardar: %s. "
                "Tipo de error: %s",
                iteration_number, self._run.run_id, iteration_data_summary, type(exc).__name__,
            )

    # ── Criterios de parada ───────────────────────────────────────────────────

    def _check_stop_criteria(
        self,
        iteration: int,
        summary: LoopSummary,
        consecutive_failures: int,
        no_improvement_count: int,
    ) -> StopReason | None:
        """Verifica criterios de parada. Retorna StopReason si debe parar, None si continúa."""

        # Target de estrategias aprobadas
        if summary.passed_count >= self._cfg.target_passed:
            logger.info(
                "[StrategyIterator] Target alcanzado: %d/%d estrategias aprobadas",
                summary.passed_count, self._cfg.target_passed,
            )
            return StopReason.TARGET_REACHED

        # Presupuesto excedido
        if summary.total_cost_usd >= self._cfg.max_budget_usd:
            logger.warning(
                "[StrategyIterator] Presupuesto excedido: $%.4f >= $%.4f",
                summary.total_cost_usd, self._cfg.max_budget_usd,
            )
            return StopReason.BUDGET_EXCEEDED

        # Fallos consecutivos
        if iteration > 1 and consecutive_failures >= self._cfg.max_failures:
            logger.warning(
                "[StrategyIterator] max_failures alcanzado: %d consecutivos",
                consecutive_failures,
            )
            return StopReason.MAX_FAILURES

        # Paciencia: sin mejora
        if iteration > self._cfg.patience and no_improvement_count >= self._cfg.patience:
            logger.warning(
                "[StrategyIterator] Paciencia agotada: %d iteraciones sin mejora",
                no_improvement_count,
            )
            return StopReason.PATIENCE_REACHED

        return None
