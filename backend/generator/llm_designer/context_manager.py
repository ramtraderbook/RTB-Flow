"""
ContextManager — RTB-Flow v1.0 LLM Designer

Gestiona el historial de conversación del loop autónomo, asegurando
que no se supere el context window del modelo.

Estrategia de trim:
  - Mantiene siempre el primer user message (prompt de la primera iteración)
  - Elimina pares (user, assistant) del medio cuando el historial es muy largo
  - Respeta max_context_turns y context_window_budget

Política compacta (compact_history=True, default):
  - Los mensajes ASSISTANT más antiguos que compact_keep_last_turns se
    reemplazan por un resumen de una línea antes de enviar al LLM.
  - Esto estabiliza los input tokens en runs largos (evita ~8k→46k+).
"""

from __future__ import annotations

import logging
import re

from backend.generator.llm_designer.models import DesignerConfig
from backend.llm.base import LLMMessage, LLMRole, LLMProvider

logger = logging.getLogger(__name__)

# Regex para extraer el nombre de la estrategia del YAML en el mensaje assistant
_RE_STRATEGY_NAME = re.compile(r"^\s*name\s*:\s*(.+)$", re.MULTILINE)
# Marcador usado en resúmenes compactados para que el LLM entienda el origen
_COMPACT_MARKER = "[COMPACT SUMMARY — full YAML omitted to save context]"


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

    def inject_error_feedback(
        self,
        outcome: str,
        errors: list[str],
    ) -> None:
        """Inyecta un mensaje USER sintético con los errores de la iteración anterior.

        Este mensaje se ancla al FINAL del historial para que el trim nunca lo descarte:
        el algoritmo de trim elimina pares del medio (índice 1+2), nunca los últimos mensajes.

        Args:
            outcome:  Identificador del tipo de error ('fail_validate', 'fail_parse', 'fail_backtest').
            errors:   Lista de strings con los errores detallados.
        """
        if not errors:
            return

        prefix_map = {
            "fail_validate": "VALIDATION ERRORS from previous attempt — fix these before generating new YAML",
            "fail_parse":    "PARSE ERROR from previous attempt — the YAML could not be parsed",
            "fail_backtest": "BACKTEST ERROR from previous attempt — the strategy crashed during backtest",
        }
        prefix = prefix_map.get(outcome.lower(), f"ERROR ({outcome}) from previous attempt")

        numbered = "\n".join(f"{i + 1}. {e}" for i, e in enumerate(errors))
        content = (
            f"{prefix}:\n"
            f"{numbered}\n\n"
            "Remember: use ONLY names from the ALLOWED INDICATORS list shown in the first message.\n"
            "Do not invent new indicator names. Do not use indicator names not present in that list."
        )

        # Siempre añadir (no deduplicar con el anterior ya que es feedback de error diferente)
        msg = LLMMessage(role=LLMRole.USER, content=content)
        self._history.append(msg)
        logger.info(
            "[ContextManager] Feedback de error inyectado (outcome=%s, %d errores).",
            outcome, len(errors),
        )

    def get_history_for_request(self, system_prompt: str = "") -> list[LLMMessage]:
        """Retorna el historial trimado listo para la próxima request.

        Aplica trim si es necesario antes de retornar.
        El system_prompt se pasa para estimar tokens totales.

        Con compact_history=True (default), los mensajes ASSISTANT más antiguos
        que los últimos compact_keep_last_turns se compactan a un resumen de una
        línea para estabilizar el crecimiento de tokens en runs largos.
        """
        self._trim_if_needed(system_prompt)

        if getattr(self._cfg, "compact_history", True):
            return self._apply_compact_policy(self._history)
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
        """Elimina pares del medio manteniendo el primero y los más recientes.

        Preserva siempre los últimos 2 mensajes (feedback de error anclado)
        además del primer mensaje.
        """
        if len(self._history) <= max_messages:
            return

        first = self._history[0]
        # Preservar los últimos max_messages-1 mensajes (incluye feedback anclado al final)
        tail = self._history[-(max_messages - 1):]
        self._history = [first] + tail

    def _trim_to_token_budget(self, budget: int, system_prompt: str) -> None:
        """Elimina pares del medio hasta estar dentro del presupuesto de tokens.

        Protege siempre los últimos 2 mensajes del historial además del primero,
        de forma que el mensaje de feedback de error inyectado al final nunca sea
        descartado por el trim.
        """
        # Necesitamos al menos: primer msg + último par protegido → mínimo 3
        if len(self._history) <= 3:
            return

        max_attempts = 10
        for _ in range(max_attempts):
            all_text = system_prompt
            for msg in self._history:
                all_text += f"\n{msg.content}"
            estimated = self._provider.count_tokens(all_text)

            if estimated <= budget:
                break

            # Necesitar al menos primero + 2 últimos para seguir trimando
            if len(self._history) <= 3:
                break

            # Eliminar par de mensajes más antiguo (después del primero),
            # preservando siempre los 2 últimos (feedback de error anclado).
            if len(self._history) >= 4:
                # self._history[0] = primer msg (anclado)
                # self._history[1], [2] = par candidato a eliminar
                # self._history[-2], [-1] = par más reciente (protegido)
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

    # ── Política compacta ─────────────────────────────────────────────────────

    def _apply_compact_policy(self, history: list[LLMMessage]) -> list[LLMMessage]:
        """Retorna una copia del historial con mensajes antiguos compactados.

        - ASSISTANT: los últimos `compact_keep_last_turns` se conservan íntegros,
          los anteriores se resumen a una línea.
        - USER (feedback): el primer USER siempre se conserva íntegro (contiene el
          catálogo completo). Los USER de feedback (iter 2+) más antiguos que los
          últimos `compact_keep_last_turns` se compactan a una línea de resumen.
          Esto evita que el historial de feedback crezca sin límite (~5k tokens/iter).

        Args:
            history: Historial actual (ya trimado por max_turns/budget).

        Returns:
            Nueva lista de mensajes con mensajes antiguos compactados.
        """
        keep_last = max(1, getattr(self._cfg, "compact_keep_last_turns", 2))
        max_chars = max(50, getattr(self._cfg, "compact_assistant_max_chars", 200))

        # Índices de ASSISTANT
        assistant_indices = [
            i for i, m in enumerate(history) if m.role == LLMRole.ASSISTANT
        ]
        # Índices de USER de feedback (todos excepto el primero)
        user_feedback_indices = [
            i for i, m in enumerate(history)
            if m.role == LLMRole.USER and i > 0
        ]

        if not assistant_indices and not user_feedback_indices:
            return list(history)

        # ASSISTANT: compactar los que excedan la ventana keep_last
        compact_assistant = (
            set(assistant_indices[:-keep_last])
            if len(assistant_indices) > keep_last else set()
        )
        # USER feedback: compactar los que excedan la ventana keep_last
        compact_user_feedback = (
            set(user_feedback_indices[:-keep_last])
            if len(user_feedback_indices) > keep_last else set()
        )

        compact_indices = compact_assistant | compact_user_feedback

        if not compact_indices:
            return list(history)

        result: list[LLMMessage] = []
        compacted_count = 0
        for i, msg in enumerate(history):
            if i in compact_indices:
                if msg.role == LLMRole.ASSISTANT:
                    compact_content = self._compact_assistant_message(msg.content, max_chars)
                else:
                    compact_content = self._compact_user_feedback_message(msg.content, max_chars)
                result.append(LLMMessage(role=msg.role, content=compact_content))
                compacted_count += 1
            else:
                result.append(msg)

        if compacted_count > 0:
            logger.debug(
                "[ContextManager] compact_history: %d mensaje(s) compactados "
                "(keep_last=%d, max_chars=%d).",
                compacted_count, keep_last, max_chars,
            )
        return result

    @staticmethod
    def _compact_assistant_message(content: str, max_chars: int) -> str:
        """Compacta el contenido de un mensaje ASSISTANT a una línea de resumen.

        Intenta extraer el nombre de la estrategia del YAML. Si no puede,
        usa los primeros caracteres del contenido. Siempre incluye el marcador
        _COMPACT_MARKER para que el LLM entienda que es un resumen.

        Args:
            content:   Contenido completo del mensaje ASSISTANT.
            max_chars: Límite de caracteres para el snippet del contenido.

        Returns:
            String compacto de una a dos líneas.
        """
        # Intentar extraer el nombre de la estrategia
        name_match = _RE_STRATEGY_NAME.search(content)
        name_part = name_match.group(1).strip() if name_match else ""

        snippet = content.strip()[:max_chars]
        if len(content.strip()) > max_chars:
            snippet += " [...]"

        if name_part:
            return f"{_COMPACT_MARKER}\nStrategy name: {name_part}\nSnippet: {snippet}"
        return f"{_COMPACT_MARKER}\nSnippet: {snippet}"

    @staticmethod
    def _compact_user_feedback_message(content: str, max_chars: int) -> str:
        """Compacta un mensaje USER de feedback iterativo a una línea de resumen.

        Extrae el outcome y el fitness si están presentes (formato estándar del
        iterate prompt). Elimina bloques de instrucciones largas que no aportan
        valor en iteraciones antiguas ya superadas.

        Args:
            content:   Contenido completo del mensaje USER de feedback.
            max_chars: Límite de caracteres para el snippet.

        Returns:
            String compacto de una a dos líneas con marcador _COMPACT_MARKER.
        """
        import re as _re
        # Intentar extraer outcome y fitness del header estándar
        outcome_match = _re.search(r"\*\*Outcome\*\*:\s*(\S+)", content)
        fitness_match = _re.search(r"\*\*Fitness score\*\*:\s*([\d.]+)", content)
        strategy_match = _re.search(r"\*\*Estrategia\*\*:\s*`([^`]+)`", content)

        parts: list[str] = [_COMPACT_MARKER]
        if strategy_match:
            parts.append(f"Feedback iter: strategy={strategy_match.group(1)}")
        if outcome_match:
            parts.append(f"outcome={outcome_match.group(1)}")
        if fitness_match:
            parts.append(f"fitness={fitness_match.group(1)}")

        if len(parts) == 1:
            snippet = content.strip()[:max_chars]
            if len(content.strip()) > max_chars:
                snippet += " [...]"
            parts.append(f"Snippet: {snippet}")

        return "\n".join(parts)
