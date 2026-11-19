"""AIAnalysisModule — Orquestador principal del Motor de Análisis IA."""

from __future__ import annotations

import asyncio
import logging
import pathlib
import time
from collections import deque
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from backend.ai_analysis.claude_client import (
    AnalysisError,
    AnalysisInProgressError,
    LLMAnalysisClient,
)
from backend.ai_analysis.collector import MarketDataCollector
from backend.ai_analysis.dom_processor import DOMProcessor, compute_noise_band
from backend.ai_analysis.prompt_builder import AnalysisPromptBuilder
from backend.ai_analysis.response_parser import AnalysisResponseParser
from backend.ai_analysis.routes import DataInputsUnavailable

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry
    from backend.storage.database import Database

logger = logging.getLogger(__name__)

HISTORY_MAX = 10  # Máximo de análisis almacenados en memoria

# ── Bounds de los settings del horizonte swing ────────────────────────────────
# Los settings salen de `.env` y nadie los valida ahí. El endpoint REST del mismo
# analyzer (`GET /api/depth/persistent-walls`) SÍ acota sus parámetros
# (`hours` ge=1 le=168, `range_pct` ge=0.5 le=10.0); replicamos esos bounds acá
# para que el módulo AI no pueda emitir una query que el contrato REST rechazaría.
_PERSISTENT_WALLS_HOURS_MIN = 1
_PERSISTENT_WALLS_HOURS_MAX = 168
_PERSISTENT_WALLS_RANGE_PCT_MIN = 0.5
_PERSISTENT_WALLS_RANGE_PCT_MAX = 10.0

# Techo de la memoria narrativa y del scorecard. NO es estético: el scorecard
# verifica el recorrido con klines de 15m y `limit=1000` (≈250h). Binance, con
# startTime+endTime+limit, devuelve las 1000 velas MÁS VIEJAS desde startTime —
# no las más recientes. Con una ventana mayor a 250h el high/low se calcularía
# sobre un período truncado que NO llega hasta "ahora", produciendo un veredicto
# ACIERTO/FALLO falso y silencioso. 240h deja margen sobre las 250h teóricas.
_MEMORY_MAX_AGE_CEILING_H = 240.0


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))

# Patrones podados a lo que `MarketDataCollector.collect()` puede REALMENTE
# registrar en `data_gaps` — ver
# backend/tests/test_ai_module_confidence_metadata.py::test_domain_patterns_all_reachable,
# que corre collect() contra un registry all-None y falla si un patrón
# sobreviviente no matchea ningún gap real. Vive a nivel de módulo (no local a
# `_build_confidence_metadata`) exactamente para que ese test pueda importarlo
# sin duplicar la lista. `ohlcv_*` nunca se pide (collector no tiene bloque
# OHLCV); `absorption_consecutive_*` tampoco existe; `imbalance_stacked_*_4h`/
# `imbalance_ratio_*`/`oi_squeeze_1h`/`oi_alignment_1h`/`liq_dominant_4h` no
# tienen llamada correspondiente en collector.py; `absorption_buy_strength_1h`/
# `absorption_sell_strength_1h` solo se piden cuando el cluster respectivo es
# truthy — con un blackout total nunca se disparan.
_CONFIDENCE_DOMAIN_PATTERNS: dict[str, tuple[str, ...]] = {
    "macro_1D": (
        "volume_1D",
        "trades_1D",
        "delta_1D",
        "cvd_1D",
        "vwap_session",
        "vwap_weekly",
        "vwap_monthly",
        "vpoc_1D",
        "vpoc_1W",
        "vpoc_1M",
        "vah_1D",
        "vah_1W",
        "vah_1M",
        "val_1D",
        "val_1W",
        "val_1M",
        "naked_vpocs_",
        "oi_",
        "net_",
        "funding_rate",
        "price_high_weekly",
        "price_low_weekly",
        "price_high_monthly",
        "price_low_monthly",
    ),
    "tactical_4H": (
        "volume_4h",
        "trades_4h",
        "delta_4h",
        "cvd_4h",
        # AbsorptionDetector publica absorption_active_{tf}/
        # absorption_buy_{tf}/absorption_sell_{tf} — NUNCA
        # absorption_detected_{tf}/absorption_type_{tf}/
        # absorption_signal_{tf} (fantasma, ver collector.py).
        # absorption_strength solo existe para 1h (no 4h) — no aplica acá.
        "absorption_active_4h",
        "absorption_buy_4h",
        "absorption_sell_4h",
        "oi_squeeze_4h",
        "oi_alignment_4h",
        # LiquidationTracker publica el sufijo "_volume_", no "_vol_".
        "liq_long_volume_4h",
        "liq_short_volume_4h",
        "vpoc_4h",
        "vah_4h",
        "val_4h",
    ),
    "contextual_1H": (
        "volume_1h",
        "trades_1h",
        "delta_1h",
        "cvd_1h",
        "absorption_active_1h",
        "absorption_buy_1h",
        "absorption_sell_1h",
        "absorption_buy_cluster_1h",
        "absorption_sell_cluster_1h",
        "imbalance_stacked_buy_1h",
        "imbalance_stacked_sell_1h",
        "liq_long_volume_1h",
        "liq_short_volume_1h",
        "liq_dominant_1h",
        # Cascada: GLOBAL (ventana 60s), sin variante por TF — se renderiza
        # en el bloque 1H/contextual del prompt (ver prompt_builder.py), así
        # que su gap cuenta acá.
        "liq_cascade_active",
        "liq_cascade_direction",
        "liq_cascade_volume",
        "price_high_daily",
        "price_low_daily",
    ),
}


class AIAnalysisModule:
    """Orquestador del análisis IA.

    Coordina: recopilación de datos → análisis DOM → construcción de prompt
    → llamada a Claude → parseo de respuesta → resultado estructurado.

    Uso:
        module = AIAnalysisModule(registry, dom_store, state)
        result = await module.generate_analysis(user_context="...")
    """

    def __init__(
        self,
        registry: "IndicatorRegistry",
        dom_store: Any,
        state: Any = None,
        db: "Database | None" = None,
        rest_client: Any = None,
    ) -> None:
        """
        Args:
            registry: IndicatorRegistry con todos los módulos activos.
            dom_store: Instancia del DOMProcessor del Módulo 3.2
                       (depth_module.dom). Expone get_indicators() con dom_levels.
            state: AppState opcional — fallback para precio y funding.
            db: Instancia de Database para persistir historial en SQLite.
            rest_client: BinanceRESTClient opcional — para el scorecard de aciertos
                         (fetch de klines del recorrido de precio). Si es None, el
                         scorecard degrada a comparación de puntos discretos.
        """
        self.registry = registry
        self.dom_store = dom_store
        self.state = state
        self._db = db
        self._rest_client = rest_client

        self.collector = MarketDataCollector(registry, state)
        self.dom_processor = DOMProcessor()
        self.prompt_builder = AnalysisPromptBuilder()
        self._claude_client = None
        self.response_parser = AnalysisResponseParser()

        self._last_analysis: dict | None = None
        self._analysis_history: deque[dict] = deque(maxlen=HISTORY_MAX)
        self._analysis_in_progress: bool = False
        self._start_time: datetime = datetime.now(timezone.utc)
        # Generation token: incremented on each generate call; reset_in_progress()
        # invalidates the active token so stale provider responses are discarded.
        self._generation_token: int = 0
        self._active_token: int | None = None
        # Throttle: timestamp of last successfully started analysis
        self._last_generated_at: datetime | None = None

    @property
    def claude_client(self):
        if self._claude_client is None:
            self._claude_client = LLMAnalysisClient()
        return self._claude_client

    @claude_client.setter
    def claude_client(self, client):
        self._claude_client = client

    def has_llm_credentials(self) -> bool:
        if self._claude_client is not None:
            return True
        from backend.config import settings
        return bool(settings.ai_analysis_zen_api_key)

    @staticmethod
    def _persistence_status(persistent_walls: dict | None) -> str:
        """Traduce el resultado del WallPersistenceAnalyzer a un status de dominio.

        La persistencia es la fuente PRIMARIA de niveles DOM del horizonte swing.
        Si cae, el informe degrada de verdad — y eso tiene que verse en la
        metadata de confianza, no solo en el texto del prompt. Sin esto, un
        recorder caído produce `passive_depth: READY` (calculado solo sobre el
        snapshot live) mientras el bloque primario está vacío: exactamente el
        tipo de afirmación que el owner no puede refutar mirando el frontend.
        """
        if not persistent_walls:
            return "MISSING"
        quality = persistent_walls.get("analysis_quality")
        snapshots = persistent_walls.get("total_snapshots") or 0
        if snapshots <= 0 or quality == "INSUFFICIENT":
            return "MISSING"
        return {"HIGH": "READY", "MEDIUM": "PARTIAL", "LOW": "LIMITED"}.get(quality, "LIMITED")

    def _build_confidence_metadata(
        self, snapshot: dict, dom_analysis: dict, persistent_walls: dict | None = None
    ) -> dict:
        """Construye la metadata de confianza por dominio."""
        uptime_h = float(snapshot.get("system_uptime_hours") or 0.0)
        gaps = snapshot.get("data_gaps", []) or []

        # Ver _CONFIDENCE_DOMAIN_PATTERNS a nivel de módulo (arriba de la
        # clase) — vive ahí para que el test de reachability pueda
        # importarlo sin duplicar la lista.
        domain_patterns = _CONFIDENCE_DOMAIN_PATTERNS

        def count_gaps(patterns: tuple[str, ...]) -> int:
            return sum(1 for gap in gaps if any(pattern in gap for pattern in patterns))

        def status(uptime: float, gap_count: int, ready_h: float, partial_h: float, limited_h: float) -> str:
            if uptime >= ready_h:
                return "READY" if gap_count == 0 else "PARTIAL" if gap_count <= 2 else "LIMITED"
            if uptime >= partial_h:
                return "PARTIAL" if gap_count <= 2 else "LIMITED"
            if uptime >= limited_h:
                return "LIMITED" if gap_count <= 4 else "MISSING"
            return "MISSING"

        macro_gaps = count_gaps(domain_patterns["macro_1D"])
        tactical_gaps = count_gaps(domain_patterns["tactical_4H"])
        contextual_gaps = count_gaps(domain_patterns["contextual_1H"])
        passive_gaps = 0 if dom_analysis and (dom_analysis.get("bid_walls") or dom_analysis.get("ask_walls") or dom_analysis.get("total_bid_btc") or dom_analysis.get("total_ask_btc")) else 1

        if uptime_h >= 168:
            overall = "ALTA"
        elif uptime_h >= 72:
            overall = "MEDIA"
        elif uptime_h >= 24:
            overall = "LIMITADA"
        else:
            overall = "MUY LIMITADA"

        return {
            "macro_1D": {
                "status": status(uptime_h, macro_gaps, 168, 72, 24),
                "uptime_h": round(uptime_h, 2),
                "gaps": macro_gaps,
            },
            "tactical_4H": {
                "status": status(uptime_h, tactical_gaps, 72, 24, 6),
                "uptime_h": round(uptime_h, 2),
                "gaps": tactical_gaps,
            },
            "contextual_1H": {
                "status": status(uptime_h, contextual_gaps, 24, 6, 1),
                "uptime_h": round(uptime_h, 2),
                "gaps": contextual_gaps,
            },
            "passive_depth": {
                "status": status(uptime_h, passive_gaps, 12, 1, 0.25),
                "uptime_h": round(uptime_h, 2),
                "gaps": passive_gaps,
            },
            # Dominio propio: la persistencia no depende del uptime del proceso
            # sino del historial ACUMULADO en SQLite, que sobrevive reinicios.
            # Por eso no pasa por `status()` — un proceso recién arrancado puede
            # tener 7 días de historial grabado.
            "persistent_depth": {
                "status": self._persistence_status(persistent_walls),
                "quality": (persistent_walls or {}).get("analysis_quality"),
                "snapshots": (persistent_walls or {}).get("total_snapshots") or 0,
                "window_hours": (persistent_walls or {}).get("analysis_period_hours"),
            },
            "overall": overall,
        }

    def _process_dom(self, snapshot: dict) -> dict:
        """Procesa el DOM live aplicando los pisos de distancia y peso.

        La banda de ruido se ancla al rango diario real (`price_range_daily`),
        no a un $ fijo: con BTC a 60k un nivel a $14 es ruido, con BTC a 6k no
        lo sería. Ver `dom_processor.compute_noise_band`.
        """
        from backend.config import settings

        dom_indicators = self.dom_store.get_indicators() if self.dom_store else {}
        dom_levels = dom_indicators.get("dom_levels", [])
        current_price = snapshot.get("price_last") or 0
        noise_band = compute_noise_band(current_price, snapshot.get("price_range_daily"))
        return self.dom_processor.process(
            dom_levels,
            current_price,
            min_distance_usd=noise_band,
            min_wall_btc=settings.ai_analysis_dom_min_wall_btc,
        )

    @staticmethod
    def _memory_max_age_hours() -> float:
        """Edad máxima aceptada para memoria narrativa y scorecard, acotada.

        Ver `_MEMORY_MAX_AGE_CEILING_H`: por encima de ese techo el scorecard
        evaluaría contra una ventana de klines truncada y emitiría un veredicto
        falso sin avisar. Se acota antes que confiar en el `.env`.
        """
        from backend.config import settings

        raw = float(settings.ai_analysis_memory_max_age_hours)
        capped = _clamp(raw, 1.0, _MEMORY_MAX_AGE_CEILING_H)
        if capped != raw:
            logger.warning(
                "Memoria AI: max_age %.1fh excede el techo verificable por klines, "
                "acotada a %.1fh",
                raw, capped,
            )
        return capped

    def _get_wall_persistence_analyzer(self) -> Any:
        """Obtiene el WallPersistenceAnalyzer del Módulo 3.2, o None.

        Se resuelve en cada llamada (no se cachea) porque `DepthModule` lo asigna
        recién cuando el DepthRecorder está listo — cachear un None de arranque
        dejaría el bloque de persistencia apagado para toda la vida del proceso.
        """
        try:
            depth_module = self.registry.get_module("depth") if self.registry else None
        except Exception:
            return None
        return getattr(depth_module, "wall_persistence", None) if depth_module else None

    async def _fetch_persistent_walls(self, current_price: Any) -> dict | None:
        """Analiza muros persistentes en el historial del DepthRecorder.

        Devuelve None si no hay analyzer, precio o el análisis falla/timeoutea —
        el prompt degrada a "sin historial" en vez de romper el análisis entero.
        """
        from backend.config import settings

        analyzer = self._get_wall_persistence_analyzer()
        if analyzer is None:
            logger.info("Muros persistentes: WallPersistenceAnalyzer no disponible")
            return None

        try:
            price = float(current_price) if current_price is not None else 0.0
        except (TypeError, ValueError):
            price = 0.0
        if price <= 0:
            logger.info("Muros persistentes: sin precio de referencia, se omite")
            return None

        hours = int(_clamp(
            settings.ai_analysis_persistent_walls_hours,
            _PERSISTENT_WALLS_HOURS_MIN, _PERSISTENT_WALLS_HOURS_MAX,
        ))
        range_pct = _clamp(
            settings.ai_analysis_persistent_walls_range_pct,
            _PERSISTENT_WALLS_RANGE_PCT_MIN, _PERSISTENT_WALLS_RANGE_PCT_MAX,
        )
        if hours != settings.ai_analysis_persistent_walls_hours:
            logger.warning(
                "Muros persistentes: ventana %sh fuera de rango, acotada a %dh",
                settings.ai_analysis_persistent_walls_hours, hours,
            )

        try:
            t0 = time.monotonic()
            result = await asyncio.wait_for(
                analyzer.analyze(
                    hours_back=hours,
                    current_price=price,
                    price_range_pct=range_pct,
                ),
                timeout=20.0,
            )
            logger.info(
                "Muros persistentes: %dh, calidad=%s, %d bid / %d ask en %.1fs",
                hours,
                result.get("analysis_quality"),
                len(result.get("persistent_bid_walls") or []),
                len(result.get("persistent_ask_walls") or []),
                time.monotonic() - t0,
            )
            return result
        except asyncio.TimeoutError:
            logger.warning("Muros persistentes: timeout (20s), se omite el bloque")
            return None
        except Exception as _e:
            logger.warning("Muros persistentes: fallo del análisis: %s", _e)
            return None

    async def _gather_market_inputs(self) -> tuple[dict, dict, dict | None]:
        # 1. Recopilar snapshot de indicadores
        snapshot = self.collector.collect()
        snapshot["system_uptime_hours"] = self._get_uptime()
        logger.info(
            "Snapshot recopilado — %d indicadores, %d gaps",
            len(snapshot),
            len(snapshot.get("data_gaps", [])),
        )

        # 2. Procesar DOM (con pisos de distancia y peso — horizonte swing)
        dom_analysis = self._process_dom(snapshot)

        # 2.2 Muros persistentes del historial (DepthRecorder 30s/SQLite).
        # Es la sección PRIMARIA del bloque DOM: un muro que lleva horas o días
        # en el libro es un nivel estructural; el snapshot live solo dice qué
        # hay en este instante. Fail-soft: si el recorder no está o la query
        # falla, el análisis sigue con el snapshot live.
        persistent_walls = await self._fetch_persistent_walls(
            snapshot.get("price_last")
        )
        return snapshot, dom_analysis, persistent_walls

    async def generate_analysis(self, user_context: str = "", model: str | None = None, temperature: float | None = None, use_memory: bool = True) -> dict:
        """Genera el análisis completo llamando al LLM.

        Args:
            user_context: Texto adicional del trader (eventos macro, noticias, etc.).
            model: Model ID del catálogo AI_ANALYSIS_MODELS. None = default de settings.
            temperature: Temperatura 0.0-1.0. None = temp_recommended del modelo.
            use_memory: Si True, incluye el resumen ejecutivo del análisis anterior en el prompt.

        Returns:
            Dict estructurado con sections, tweets, executive, raw y metadata.

        Raises:
            AnalysisInProgressError: Si ya hay un análisis en progreso.
            AnalysisError: Si falla la API del proveedor.
        """
        if self._analysis_in_progress:
            raise AnalysisInProgressError("Análisis ya en progreso. Espere que termine.")

        # A missing key must not start a generation or activate its throttle.
        client = self.claude_client

        # Issue a new generation token for stale-result rejection
        self._generation_token += 1
        my_token = self._generation_token
        self._active_token = my_token

        previous_generated_at = self._last_generated_at
        model_called = False
        try:
            self._analysis_in_progress = True
            self._last_generated_at = datetime.now(timezone.utc)
            logger.info("Iniciando análisis IA (uptime: %.1fh, token: %d)", self._get_uptime(), my_token)

            snapshot, dom_analysis, persistent_walls = await self._gather_market_inputs()

            # 2.5 Scorecard: evaluar si el call anterior se cumplió (antes de construir
            # el prompt, para que el modelo pueda autoevaluarse con el veredicto real).
            prev_scorecard = None
            if use_memory:
                try:
                    prev_scorecard = await asyncio.wait_for(
                        self._evaluate_prev_scorecard(snapshot.get("price_last")),
                        timeout=15.0,
                    )
                except DataInputsUnavailable:
                    raise
                except asyncio.TimeoutError:
                    logger.warning("Scorecard: timeout, se omite el veredicto del call anterior")
                except Exception as _e:
                    logger.warning("No se pudo evaluar el scorecard del análisis previo: %s", _e)

            # Stale check post-scorecard: si reset_in_progress() fue llamado mientras
            # esperábamos el scorecard, descartar antes de construir prompts.
            if self._active_token != my_token:
                raise AnalysisError("Análisis cancelado — el estado fue reseteado durante la ejecución.")

            # 3. Construir prompts
            prev_summary = self._extract_prev_summary() if use_memory else None
            if prev_summary is not None and prev_scorecard is not None:
                prev_summary["outcome_verdict"] = prev_scorecard.get("verdict", "")
                prev_summary["outcome_detail"] = prev_scorecard.get("detail", "")
            system_prompt, user_prompt = self.prompt_builder.build(
                snapshot,
                dom_analysis,
                user_context,
                prev_summary=prev_summary,
                persistent_walls=persistent_walls,
            )

            # 4. Llamar al LLM (OpenCode Zen)
            logger.info("Llamando a OpenCode Zen API (model=%s)...", model or "default")
            model_called = True
            analysis_result = await client.analyze(
                system_prompt, user_prompt, model_id=model, temperature=temperature
            )
            raw_response = analysis_result.text
            logger.info(
                "Respuesta recibida (%d chars) model=%s input=%d output=%d cost=$%.4f latency=%.0fms",
                len(raw_response), analysis_result.model,
                analysis_result.input_tokens, analysis_result.output_tokens,
                analysis_result.estimated_cost_usd, analysis_result.latency_ms,
            )

            # Stale check: if reset_in_progress() was called while we awaited the
            # provider, discard this result — do not save to history or DB.
            if self._active_token != my_token:
                logger.warning(
                    "Análisis descartado: token %d stale (activo: %s). "
                    "El usuario canceló o reseteó el estado.",
                    my_token, self._active_token,
                )
                raise AnalysisError("Análisis cancelado — el estado fue reseteado durante la ejecución.")

            # Debug: volcar raw al disco SOLO si AI_ANALYSIS_DUMP_RAW=true
            try:
                from backend.config import settings
                if settings.ai_analysis_dump_raw:
                    _debug_dir = pathlib.Path("logs")
                    _debug_dir.mkdir(exist_ok=True)
                    _debug_file = _debug_dir / "ai_last_raw.txt"
                    loop = asyncio.get_running_loop()
                    await loop.run_in_executor(
                        None,
                        lambda: _debug_file.write_text(raw_response, encoding="utf-8"),
                    )
                    logger.debug("Raw volcado a logs/ai_last_raw.txt (%d chars)", len(raw_response))
            except Exception as _e:
                logger.warning("No se pudo volcar raw: %s", _e)

            # 5. Parsear respuesta (Fase 4: pasamos snapshot para evidence_blocks)
            parsed = self.response_parser.parse(raw_response, snapshot=snapshot)
            confidence_metadata = self._build_confidence_metadata(
                snapshot, dom_analysis, persistent_walls
            )

            # Debug: loguear qué secciones se parsearon y longitud de tweets
            _secs = parsed.get("sections", {})
            _twts = parsed.get("tweets", {})
            logger.info(
                "Secciones parseadas — step1:%d step2:%d step3:%d step4:%d step5:%d summary:%d",
                len(_secs.get("step1", "")), len(_secs.get("step2", "")),
                len(_secs.get("step3", "")), len(_secs.get("step4", "")),
                len(_secs.get("step5", "")), len(_secs.get("summary", "")),
            )
            logger.info(
                "Tweets parseados — a:%d b:%d c:%d d:%d",
                len(_twts.get("a", "")), len(_twts.get("b", "")),
                len(_twts.get("c", "")), len(_twts.get("d", "")),
            )

            # 6. Enriquecer con metadata
            parsed["snapshot"] = snapshot
            parsed["dom_analysis"] = dom_analysis
            parsed["persistent_walls"] = persistent_walls
            # Anclaje del scorecard — sobrevive al reinicio del backend.
            # `snapshot` NO se persiste (pesa ~750 indicadores), así que tras un
            # restart el análisis recargado desde SQLite perdía `price_last` y el
            # scorecard devolvía SIN_DATOS en vez de un veredicto. Con la ventana
            # de 168h del horizonte swing eso pasa casi siempre: un call de una
            # semana atraviesa reinicios. Se persiste solo el dato mínimo que el
            # scorecard necesita — el precio de referencia — no la foto entera.
            parsed["scorecard_anchor"] = {
                "price_last": snapshot.get("price_last"),
                "collected_at": snapshot.get("collected_at"),
            }
            parsed["used_indicators"] = snapshot.get("used_indicators", [])
            parsed["omitted_indicators"] = snapshot.get("omitted_indicators", [])
            parsed["confidence_metadata"] = confidence_metadata
            parsed["prev_scorecard"] = prev_scorecard  # veredicto del call anterior (o None)
            parsed["generated_at"] = datetime.now(timezone.utc).isoformat()
            # Metadata de uso LLM (modelo, tokens, costo, latencia)
            parsed["llm_usage"] = {
                "model": analysis_result.model,
                "provider": analysis_result.provider,
                "input_tokens": analysis_result.input_tokens,
                "output_tokens": analysis_result.output_tokens,
                "total_tokens": analysis_result.total_tokens,
                "estimated_cost_usd": analysis_result.estimated_cost_usd,
                "latency_ms": analysis_result.latency_ms,
                "temperature": analysis_result.temperature,
            }

            # Second stale check before persisting — provider may have returned
            # but user cancelled between parse and save
            if self._active_token != my_token:
                logger.warning(
                    "Análisis descartado pre-persist: token %d stale (activo: %s).",
                    my_token, self._active_token,
                )
                raise AnalysisError("Análisis cancelado — el estado fue reseteado durante la ejecución.")

            # Persistir en SQLite si hay DB disponible (antes de actualizar estado en memoria)
            _saved_row_id: int | None = None
            if self._db is not None:
                try:
                    _saved_row_id = await self._db.save_ai_analysis(parsed)
                except Exception as _e:
                    logger.warning("No se pudo persistir análisis en SQLite: %s", _e, exc_info=True)

            # Post-persist stale check: reset_in_progress() may have invalidated
            # _active_token while save_ai_analysis() was awaiting. If stale, roll
            # back the DB row (best-effort) and do NOT update in-memory state.
            if self._active_token != my_token:
                logger.warning(
                    "Análisis descartado post-persist: token %d stale (activo: %s). "
                    "Rollback de fila DB id=%s.",
                    my_token, self._active_token, _saved_row_id,
                )
                if _saved_row_id is not None and self._db is not None:
                    try:
                        await self._db.delete_ai_analysis_by_id(_saved_row_id)
                    except Exception as _e:
                        logger.warning(
                            "No se pudo eliminar fila stale (id=%s) de SQLite: %s",
                            _saved_row_id, _e, exc_info=True,
                        )
                raise AnalysisError("Análisis cancelado — el estado fue reseteado durante la ejecución.")

            # Token accepted — prune history now that we know the row is valid.
            # Prune AFTER the stale check so a rollback never deletes a valid old row.
            if self._db is not None:
                try:
                    await self._db.prune_ai_analysis_history(limit=HISTORY_MAX)
                except Exception as _e:
                    logger.warning("No se pudo recortar historial AI en SQLite: %s", _e, exc_info=True)

            self._last_analysis = parsed
            self._analysis_history.appendleft(parsed)

            return parsed

        except DataInputsUnavailable:
            if (not model_called and self._active_token == my_token
                    and self._rollback_data_inputs_throttle()):
                self._last_generated_at = previous_generated_at
            raise
        finally:
            # Only clear in_progress if our token is still active (not cancelled)
            if self._active_token == my_token:
                self._analysis_in_progress = False
                self._active_token = None

    def _rollback_data_inputs_throttle(self) -> bool:
        return False

    def get_last_analysis(self) -> dict | None:
        """Retorna el último análisis generado sin llamar a Claude."""
        return self._last_analysis

    def get_analysis_history(self) -> list[dict]:
        """Retorna el historial de análisis (máx HISTORY_MAX) del más reciente al más antiguo.

        Cada entrada incluye todos los campos del análisis completo.
        El snapshot de indicadores se excluye para reducir el tamaño de la respuesta.
        """
        result = []
        for entry in self._analysis_history:
            # Excluir snapshot (pesado), dom_analysis y persistent_walls del
            # listado — se incluyen solo al cargar el análisis completo via /last
            # o al generarlo. `persistent_walls` trae las listas completas de
            # muros del historial: mismo criterio de peso que los otros dos.
            slim = {
                k: v for k, v in entry.items()
                if k not in ("snapshot", "dom_analysis", "persistent_walls")
            }
            result.append(slim)
        return result

    def get_full_history_item(self, index: int) -> dict | None:
        """Retorna un análisis completo del historial (con snapshot) por índice.

        El índice 0 es el más reciente. Retorna None si el índice está fuera de rango.
        """
        full = list(self._analysis_history)
        if index < 0 or index >= len(full):
            return None
        return full[index]

    def is_analysis_in_progress(self) -> bool:
        """Retorna True si hay un análisis en curso."""
        return self._analysis_in_progress

    def reset_in_progress(self) -> None:
        """Fuerza el reset del flag in_progress e invalida el token activo.

        Si un análisis está corriendo en el provider, su resultado será descartado
        al retornar (stale-token rejection). Usar cuando la UI muestra 'en progreso'
        pero el usuario quiere liberar el estado.
        """
        if self._analysis_in_progress:
            logger.warning(
                "reset_in_progress: invalidando token %d y reseteando flag",
                self._active_token,
            )
            self._active_token = None
            self._analysis_in_progress = False

    def get_last_generated_at(self) -> datetime | None:
        """Retorna el timestamp UTC del último análisis iniciado exitosamente."""
        return self._last_generated_at

    def get_throttle_remaining(self) -> float:
        """Segundos restantes del throttle. 0 si no hay throttle activo."""
        from backend.config import settings
        if self._last_generated_at is None:
            return 0.0
        elapsed = (datetime.now(timezone.utc) - self._last_generated_at).total_seconds()
        remaining = settings.ai_analysis_throttle_seconds - elapsed
        return max(0.0, remaining)

    async def get_snapshot_only(self, include_persistence: bool = False) -> dict:
        """Recopila y retorna solo el snapshot de datos (sin llamar a Claude).

        Útil para debug y verificación de disponibilidad de indicadores.

        Args:
            include_persistence: si True, agrega los muros persistentes para ver
                EXACTAMENTE el material que recibe el modelo. **Default False a
                propósito**: ese bloque dispara una agregación SQLite sobre toda
                la ventana (168h ≈ 20.000 snapshots) y este endpoint, a diferencia
                de `/generate`, NO tiene throttle. Dejarlo siempre activo convierte
                una lectura en memoria de sub-milisegundo en una query pesada
                repetible sin límite desde cualquier refresh automático.
        """
        snapshot = self.collector.collect()
        snapshot["system_uptime_hours"] = self._get_uptime()

        dom_analysis = self._process_dom(snapshot)
        persistent_walls = (
            await self._fetch_persistent_walls(snapshot.get("price_last"))
            if include_persistence else None
        )
        confidence_metadata = self._build_confidence_metadata(
                snapshot, dom_analysis, persistent_walls
            )
        if not include_persistence:
            # Honestidad: no consultamos la persistencia, así que no podemos
            # afirmar que falta. "MISSING" sería una lectura falsa del estado real.
            confidence_metadata["persistent_depth"]["status"] = "NOT_QUERIED"

        return {
            "snapshot": snapshot,
            "dom_analysis": dom_analysis,
            "persistent_walls": persistent_walls,
            "used_indicators": snapshot.get("used_indicators", []),
            "omitted_indicators": snapshot.get("omitted_indicators", []),
            "confidence_metadata": confidence_metadata,
        }

    def _get_uptime(self) -> float:
        """Retorna el uptime del módulo en horas."""
        delta = datetime.now(timezone.utc) - self._start_time
        return delta.total_seconds() / 3600

    def _extract_prev_summary(self, max_age_hours: float | None = None) -> dict | None:
        """Extrae el resumen ejecutivo del análisis anterior para memoria contextual.

        Devuelve un dict con los campos clave del último análisis, o None si no hay
        análisis previo o si el análisis es más antiguo que max_age_hours (default:
        `settings.ai_analysis_memory_max_age_hours`, 168h = 7 días).

        HORIZONTE SWING: el límite era 48h, coherente con un call intradía. Un
        escenario planteado a días/semanas sigue vigente mucho después de 48h —
        cortarlo ahí borraba la continuidad narrativa justo cuando más valía.
        El techo son 7 días porque es la ventana que el scorecard puede verificar
        con klines 15m (límite 1000 velas ≈ 250h).

        Campos incluidos (compactos, ~300-400 tokens adicionales en el prompt):
        - generated_at: timestamp del análisis anterior
        - direction: LARGOS / CORTOS / ESPERAR
        - trade_signal: señal textual (ej: "🔍 Búsqueda de LARGOS en corrección")
        - sesgo_corto: sesgo corto plazo del resumen ejecutivo
        - sesgo_largo: sesgo largo plazo del resumen ejecutivo
        - invalidation: condición de invalidación del escenario anterior
        - entry: nivel de entrada sugerido
        - stop_loss: stop loss del análisis anterior
        """
        if not self._last_analysis:
            return None
        if max_age_hours is None:
            max_age_hours = self._memory_max_age_hours()
        executive = self._last_analysis.get("executive") or {}
        generated_at = self._last_analysis.get("generated_at", "")

        # Verificar antigüedad — no usar memoria si el análisis es más antiguo que max_age_hours
        if generated_at:
            try:
                ts = datetime.fromisoformat(generated_at)
                # Guard UTC: un timestamp naive (esquema viejo de DB) restado contra
                # un aware lanza TypeError y bypassaría el guard de antigüedad.
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                age_hours = (datetime.now(timezone.utc) - ts).total_seconds() / 3600
                if age_hours > max_age_hours:
                    logger.info(
                        "_extract_prev_summary: análisis anterior descartado (%.1fh > %.1fh)",
                        age_hours, max_age_hours,
                    )
                    return None
            except Exception:
                # Fail-closed (simétrico con _evaluate_prev_scorecard): un timestamp
                # presente pero no parseable no permite verificar antigüedad → no
                # inyectar un análisis de edad desconocida al prompt.
                logger.info("_extract_prev_summary: timestamp no parseable, descartado")
                return None

        # Solo incluir si tiene al menos dirección (parseo mínimo exitoso)
        if not executive.get("direction"):
            return None

        # Caps de longitud para evitar inflar tokens en ciclos largos
        def _cap(s: str, n: int) -> str:
            return s[:n] if s else s

        return {
            "generated_at": generated_at,
            "direction": executive.get("direction", ""),
            "trade_signal": _cap(executive.get("trade_signal", ""), 200),
            "sesgo_corto": _cap(executive.get("sesgo_corto", ""), 150),
            "sesgo_largo": _cap(executive.get("sesgo_largo", ""), 150),
            "invalidation": _cap(executive.get("invalidation", ""), 300),
            "entry": _cap(executive.get("entry", ""), 100),
            "stop_loss": _cap(executive.get("stop_loss", ""), 100),
        }

    async def _evaluate_prev_scorecard(self, current_price: float | None) -> dict | None:
        """Evalúa si el escenario del análisis anterior se cumplió.

        Compara la tesis del último análisis (dirección, entrada, SL, invalidación)
        contra el recorrido REAL del precio desde entonces. Usa klines para el
        high/low del período; si el rest_client no está disponible o falla, degrada
        a comparación de puntos discretos (precio entonces vs ahora).

        Returns:
            Dict del veredicto (ver scorecard.evaluate_scenario) enriquecido con el
            timestamp del análisis evaluado, o None si no hay análisis previo válido.
        """
        from backend.ai_analysis.scorecard import evaluate_scenario

        if not self._last_analysis:
            return None
        executive = self._last_analysis.get("executive") or {}
        direction = executive.get("direction", "")
        if not direction:
            return None

        generated_at = self._last_analysis.get("generated_at", "")

        # Parsear el timestamp con guard de UTC (un timestamp naive aplicaría el
        # offset local y desplazaría la ventana de klines).
        ts_dt: datetime | None = None
        if generated_at:
            try:
                ts_dt = datetime.fromisoformat(generated_at)
                if ts_dt.tzinfo is None:
                    ts_dt = ts_dt.replace(tzinfo=timezone.utc)
            except Exception:
                ts_dt = None

        def _observed_at() -> datetime | None:
            """Momento en que se OBSERVÓ el precio de referencia.

            `generated_at` se estampa DESPUÉS de la llamada al LLM (25-60s), pero
            el precio se leyó ANTES de construir el prompt. La ventana de klines
            debe arrancar cuando se observó el precio, no cuando terminó de
            escribirse el informe — si no, el primer minuto del recorrido queda
            fuera del high/low y un toque de SL temprano se vuelve invisible.
            """
            raw = None
            for key in ("scorecard_anchor", "snapshot"):
                block = self._last_analysis.get(key)
                if isinstance(block, dict) and block.get("collected_at"):
                    raw = block["collected_at"]
                    break
            if not raw:
                return None
            try:
                dt = datetime.fromisoformat(str(raw))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except Exception:
                return None

        # Guard de antigüedad (mismo límite que _extract_prev_summary, 168h por
        # default): un análisis más viejo no se inyecta al prompt, así que tampoco
        # mostramos su scorecard. El techo de 168h NO es arbitrario — garantiza que
        # la ventana de klines 15m (límite 1000 velas ≈ 250h) cubra todo el período
        # evaluado; con una ventana mayor el high/low del scorecard quedaría
        # truncado y el veredicto sería falso.
        # Fail-closed: si hay timestamp pero no se pudo parsear, no se puede verificar
        # la antigüedad → no mostrar scorecard (no bypassear el guard).
        max_age_hours = self._memory_max_age_hours()

        if generated_at and ts_dt is None:
            logger.info("Scorecard: timestamp del análisis previo no parseable, descartado")
            return None
        if ts_dt is not None:
            age_hours = (datetime.now(timezone.utc) - ts_dt).total_seconds() / 3600
            if age_hours > max_age_hours:
                logger.info(
                    "Scorecard: análisis previo descartado (%.1fh > %.1fh)",
                    age_hours, max_age_hours,
                )
                return None

        # Precio de referencia del análisis anterior. Se busca en dos lugares por
        # orden de preferencia:
        #   1. `snapshot.price_last` — la fuente original, presente mientras el
        #      análisis siga en memoria (no cambia el comportamiento existente).
        #   2. `scorecard_anchor.price_last` — el anclaje mínimo que SÍ se
        #      persiste en SQLite. Es el único que sobrevive a un reinicio del
        #      backend, porque `snapshot` se excluye del JSON por tamaño.
        # Los análisis guardados ANTES de que existiera el anclaje no lo tienen:
        # en ese caso price_then queda None y `evaluate_scenario` devuelve
        # SIN_DATOS. Sin precio del momento no se inventa un proxy — antes un
        # veredicto vacío que uno falseado contra el nivel de entrada.
        prev_snapshot = self._last_analysis.get("snapshot")
        anchor = self._last_analysis.get("scorecard_anchor")
        # Defensivo con el TIPO, no solo con el valor: estos dicts vuelven de
        # `json.loads` de una fila persistida. Una fila corrupta o de un esquema
        # futuro puede traer un string donde esperamos un dict, y `.get()` sobre
        # un string es un AttributeError.
        prev_snapshot = prev_snapshot if isinstance(prev_snapshot, dict) else {}
        anchor = anchor if isinstance(anchor, dict) else {}

        price_then = prev_snapshot.get("price_last")
        if price_then is None:
            price_then = anchor.get("price_last")
            if price_then is not None:
                logger.info("Scorecard: precio de referencia tomado del anclaje persistido")

        # `json.dumps(..., default=str)` convierte a string cualquier numérico no
        # nativo (Decimal, numpy.float64). Un string pasa el guard `is None` de
        # `evaluate_scenario` y revienta recién al comparar. Se coacciona acá.
        if price_then is not None:
            try:
                price_then = float(price_then)
            except (TypeError, ValueError):
                logger.warning(
                    "Scorecard: precio de referencia no numérico (%r), se descarta", price_then
                )
                price_then = None

        # ── Recorrido real del precio vía klines ──────────────────────────
        period_high: float | None = None
        period_low: float | None = None
        if self._rest_client is not None and ts_dt is not None:
            try:
                # Arrancar la ventana en la OBSERVACIÓN del precio, no en la
                # generación del informe (ver `_observed_at`). Si no hay dato de
                # observación se cae a `generated_at`, el comportamiento previo.
                window_start = _observed_at() or ts_dt
                start_ms = int(window_start.timestamp() * 1000)
                now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
                # Velas de 15m cubren bien horizontes de horas a pocos días (límite 1000)
                t0 = time.monotonic()
                klines = await self._rest_client.get_klines(
                    interval="15m", limit=1000, start_ms=start_ms, end_ms=now_ms,
                )
                _elapsed = time.monotonic() - t0
                if _elapsed > 5.0:
                    logger.warning("Scorecard: klines traídas en %.1fs", _elapsed)
                else:
                    logger.info("Scorecard: klines traídas en %.1fs", _elapsed)
                highs: list[float] = []
                for _k in klines:
                    if len(_k) > 3:
                        try:
                            highs.append(float(_k[2]))
                        except (ValueError, TypeError):
                            pass
                lows: list[float] = []
                for _k in klines:
                    if len(_k) > 3:
                        try:
                            lows.append(float(_k[3]))
                        except (ValueError, TypeError):
                            pass
                if highs and lows:
                    period_high = max(highs)
                    period_low = min(lows)
            except DataInputsUnavailable:
                raise
            except Exception as _e:
                logger.warning("Scorecard: fallo al traer klines, degradando a discreto: %s", _e)

        verdict = evaluate_scenario(
            direction=direction,
            entry=executive.get("entry", ""),
            stop_loss=executive.get("stop_loss", ""),
            invalidation=executive.get("invalidation", ""),
            price_then=price_then,
            price_now=current_price,
            period_high=period_high,
            period_low=period_low,
        )
        verdict["evaluated_at"] = generated_at
        verdict["evaluated_direction"] = direction
        return verdict

    async def initialize(self) -> None:
        """Carga el historial de análisis desde SQLite al arrancar.

        Debe llamarse después de que la DB esté conectada (en el lifespan).
        """
        if self._db is None:
            return
        try:
            rows = await self._db.load_ai_analysis_history()
            for row in reversed(rows):  # reversed: los más antiguos primero → appendleft deja más reciente al frente
                full = row.get("analysis") or {}
                if full:
                    self._analysis_history.appendleft(full)
            if rows:
                self._last_analysis = (rows[0].get("analysis") or None)
            logger.info("AIAnalysisModule: %d análisis cargados desde SQLite", len(rows))
        except Exception as _e:
            logger.warning("No se pudo cargar historial AI desde SQLite: %s", _e)
