"""
ContextManager — RTB-Flow v1.0 LLM Designer

Gestiona el historial de conversación del loop autónomo, asegurando
que no se supere el context window del modelo.

Estrategia de trim:
  - Mantiene siempre el primer user message (prompt de la primera iteración)
  - Elimina pares (user, assistant) del medio cuando el historial es muy largo
  - Respeta max_context_turns y context_window_budget
"""

from __future__ import annotations

import logging

from backend.generator.llm_designer.models import DesignerConfig
from backend.llm.base import LLMMessage, LLMRole, LLMProvider

logger = logging.getLogger(__name__)


class ContextManager:
    """Gestiona el historial de conversación del loop LLM.

    Responsabilidades:
    - Mantener el historial de mensajes (user + assistant) entre iteraciones
    - Detectar cuándo el historial se acerca al límite del context window
    - Trimear el historial de forma inteligente (sin perder el primer mensaje)
    """

    def __init__(self, provider: LLMProvider, designer_config: DesignerConfig) -> None:
        self._provider = provider
        self._cfg = designer_config
        self._history: list[LLMMessage] = []

    # ── Interfaz pública ──────────────────────────────────────────────────────

    @property
    def history(self) -> list[LLMMessage]:
        """Historial actual de mensajes (inmutable externamente)."""
        return list(self._history)

    def add_user(self, content: str) -> None:
        """Añade un mensaje de usuario al historial. Omite duplicados consecutivos."""
        if self._history and self._history[-1].role == LLMRole.USER and self._history[-1].content == content:
            logger.warning("[ContextManager] Mensaje USER duplicado ignorado (mismo contenido consecutivo).")
            return
        self._history.append(LLMMessage(role=LLMRole.USER, content=content))

    def add_assistant(self, content: str) -> None:
        """Añade un mensaje de asistente al historial. Omite duplicados consecutivos."""
        if self._history and self._history[-1].role == LLMRole.ASSISTANT and self._history[-1].content == content:
            logger.warning("[ContextManager] Mensaje ASSISTANT duplicado ignorado (mismo contenido consecutivo).")
            return
        self._history.append(LLMMessage(role=LLMRole.ASSISTANT, content=content))

    def add_message(self, message: LLMMessage) -> None:
        """Añade un mensaje ya construido al historial. Omite duplicados consecutivos."""
        if (
            self._history
            and self._history[-1].role == message.role
            and self._history[-1].content == message.content
        ):
            logger.warning(
                "[ContextManager] Mensaje %s duplicado ignorado (mismo contenido consecutivo).",
                message.role,
            )
            return
        self._history.append(message)

    def get_history_for_request(self, system_prompt: str = "") -> list[LLMMessage]:
        """Retorna el historial trimado listo para la próxima request.

        Aplica trim si es necesario antes de retornar.
        El system_prompt se pasa para estimar tokens totales.
        """
        self._trim_if_needed(system_prompt)
        return list(self._history)

    def clear(self) -> None:
        """Limpia el historial completo."""
        self._history.clear()

    def estimate_tokens(self, extra_text: str = "") -> int:
        """Estima el número de tokens del historial actual + texto extra."""
        total_text = extra_text
        for msg in self._history:
            total_text += f"\n{msg.role}: {msg.content}"
        return self._provider.count_tokens(total_text)

    def would_overflow(self, next_user_message: str, system_prompt: str = "") -> bool:
        """Verifica si añadir el próximo mensaje causaría overflow.

        Retorna True si el total estimado supera context_window_budget
        del context window del modelo.
        """
        context_window = self._get_context_window()
        if context_window <= 0:
            return False  # Sin info, asumir que no overflow

        all_text = system_prompt + next_user_message
        for msg in self._history:
            all_text += f"\n{msg.content}"

        estimated = self._provider.count_tokens(all_text)
        budget = int(context_window * self._cfg.context_window_budget)
        return estimated > budget

    # ── Trim ──────────────────────────────────────────────────────────────────

    def _trim_if_needed(self, system_prompt: str = "") -> None:
        """Trimea el historial si es necesario por longitud o tokens."""
        # Trim por número máximo de turnos (cada turno = 1 user + 1 assistant)
        max_messages = self._cfg.max_context_turns * 2
        if len(self._history) > max_messages:
            self._trim_to_max_turns(max_messages)

        # Trim por tokens si tenemos info del context window
        context_window = self._get_context_window()
        if context_window > 0:
            budget = int(context_window * self._cfg.context_window_budget)
            self._trim_to_token_budget(budget, system_prompt)

    def _trim_to_max_turns(self, max_messages: int) -> None:
        """Elimina pares del medio manteniendo el primero y los más recientes."""
        if len(self._history) <= max_messages:
            return

        # Mantener el primer mensaje (el prompt inicial) + los últimos N-1
        first = self._history[0]
        tail = self._history[-(max_messages - 1):]
        self._history = [first] + tail

    def _trim_to_token_budget(self, budget: int, system_prompt: str) -> None:
        """Elimina pares del medio hasta estar dentro del presupuesto de tokens."""
        if len(self._history) <= 2:
            return  # Mínimo: mantener al menos 1 par

        max_attempts = 10
        for _ in range(max_attempts):
            all_text = system_prompt
            for msg in self._history:
                all_text += f"\n{msg.content}"
            estimated = self._provider.count_tokens(all_text)

            if estimated <= budget:
                break

            if len(self._history) <= 2:
                break

            # Eliminar par de mensajes más antiguo (después del primero)
            # Buscar el primer par user+assistant eliminable
            if len(self._history) >= 3:
                # Eliminar índice 1 y 2 (segundo par, preservando el primero)
                self._history = [self._history[0]] + self._history[3:]

    def _get_context_window(self) -> int:
        """Intenta obtener el context window del modelo activo."""
        try:
            from backend.llm.catalog import get_model_info
            model_id = self._provider.default_model
            model_info = get_model_info(model_id)
            return getattr(model_info, "context_window", 0) or 0
        except Exception:
            return 0
