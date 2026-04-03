"""AIAnalysisModule — Orquestador principal del Motor de Análisis IA."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from backend.ai_analysis.claude_client import AnalysisError, ClaudeAnalysisClient
from backend.ai_analysis.collector import MarketDataCollector
from backend.ai_analysis.dom_processor import DOMProcessor
from backend.ai_analysis.prompt_builder import AnalysisPromptBuilder
from backend.ai_analysis.response_parser import AnalysisResponseParser

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry

logger = logging.getLogger(__name__)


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
    ) -> None:
        """
        Args:
            registry: IndicatorRegistry con todos los módulos activos.
            dom_store: Instancia del DOMProcessor del Módulo 3.2
                       (depth_module.dom). Expone get_indicators() con dom_levels.
            state: AppState opcional — fallback para precio y funding.
        """
        self.registry = registry
        self.dom_store = dom_store
        self.state = state

        self.collector = MarketDataCollector(registry, state)
        self.dom_processor = DOMProcessor()
        self.prompt_builder = AnalysisPromptBuilder()
        self.claude_client = ClaudeAnalysisClient()
        self.response_parser = AnalysisResponseParser()

        self._last_analysis: dict | None = None
        self._analysis_in_progress: bool = False
        self._start_time: datetime = datetime.now(timezone.utc)

    async def generate_analysis(self, user_context: str = "") -> dict:
        """Genera el análisis completo llamando a Claude.

        Args:
            user_context: Texto adicional del trader (eventos macro, noticias, etc.).

        Returns:
            Dict estructurado con sections, tweets, executive, raw y metadata.

        Raises:
            AnalysisError: Si ya hay un análisis en progreso o falla la API.
        """
        if self._analysis_in_progress:
            raise AnalysisError("Análisis ya en progreso. Espere que termine.")

        try:
            self._analysis_in_progress = True
            logger.info("Iniciando análisis IA (uptime: %.1fh)", self._get_uptime())

            # 1. Recopilar snapshot de indicadores
            snapshot = self.collector.collect()
            snapshot["system_uptime_hours"] = self._get_uptime()
            logger.info(
                "Snapshot recopilado — %d indicadores, %d gaps",
                len(snapshot),
                len(snapshot.get("data_gaps", [])),
            )

            # 2. Procesar DOM
            dom_indicators = self.dom_store.get_indicators() if self.dom_store else {}
            dom_levels = dom_indicators.get("dom_levels", [])
            current_price = snapshot.get("price_last") or 0
            dom_analysis = self.dom_processor.process(dom_levels, current_price)

            # 3. Construir prompts
            system_prompt, user_prompt = self.prompt_builder.build(
                snapshot, dom_analysis, user_context
            )

            # 4. Llamar a Claude
            logger.info("Llamando a Claude API...")
            raw_response = await self.claude_client.analyze(system_prompt, user_prompt)
            logger.info("Respuesta de Claude recibida (%d chars)", len(raw_response))

            # 5. Parsear respuesta
            parsed = self.response_parser.parse(raw_response)

            # 6. Enriquecer con metadata
            parsed["snapshot"] = snapshot
            parsed["dom_analysis"] = dom_analysis
            parsed["generated_at"] = datetime.now(timezone.utc).isoformat()

            self._last_analysis = parsed
            return parsed

        finally:
            self._analysis_in_progress = False

    def get_last_analysis(self) -> dict | None:
        """Retorna el último análisis generado sin llamar a Claude."""
        return self._last_analysis

    def is_analysis_in_progress(self) -> bool:
        """Retorna True si hay un análisis en curso."""
        return self._analysis_in_progress

    def get_snapshot_only(self) -> dict:
        """Recopila y retorna solo el snapshot de datos (sin llamar a Claude).

        Útil para debug y verificación de disponibilidad de indicadores.
        """
        snapshot = self.collector.collect()
        snapshot["system_uptime_hours"] = self._get_uptime()

        dom_indicators = self.dom_store.get_indicators() if self.dom_store else {}
        dom_levels = dom_indicators.get("dom_levels", [])
        current_price = snapshot.get("price_last") or 0
        dom_analysis = self.dom_processor.process(dom_levels, current_price)

        return {
            "snapshot": snapshot,
            "dom_analysis": dom_analysis,
        }

    def _get_uptime(self) -> float:
        """Retorna el uptime del módulo en horas."""
        delta = datetime.now(timezone.utc) - self._start_time
        return delta.total_seconds() / 3600
