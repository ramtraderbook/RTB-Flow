"""ClaudeAnalysisClient — Llama a la API de Anthropic para generar el análisis."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class AnalysisError(Exception):
    """Excepción personalizada del módulo AI Analysis."""


class ClaudeAnalysisClient:
    """Cliente async para la API de Anthropic (claude-sonnet-4-6).

    Uso:
        client = ClaudeAnalysisClient()
        raw_text = await client.analyze(system_prompt, user_prompt)
    """

    MODEL = "claude-sonnet-4-6"
    MAX_TOKENS = 8000  # claude-sonnet-4-6 soporta hasta 8192 output tokens.
    # 4096 era insuficiente — el análisis completo (5 pasos + tweets + resumen)
    # consume ~5000-7000 tokens con datos ricos. Subir a 8000 asegura que
    # Claude pueda completar siempre los 4 tweets y el resumen ejecutivo.

    def __init__(self) -> None:
        from backend.config import settings
        api_key = settings.anthropic_api_key
        if not api_key:
            raise ValueError(
                "ANTHROPIC_API_KEY no encontrada en las variables de entorno. "
                "Agrégala al archivo .env como ANTHROPIC_API_KEY=sk-ant-..."
            )
        self._api_key = api_key
        self._client = None  # lazy init para evitar import en tiempo de carga

    def _get_client(self):
        """Lazy init del cliente Anthropic."""
        if self._client is None:
            try:
                import anthropic
                self._client = anthropic.AsyncAnthropic(api_key=self._api_key)
            except ImportError as exc:
                raise AnalysisError(
                    "Librería 'anthropic' no instalada. "
                    "Ejecuta: pip install anthropic>=0.40.0"
                ) from exc
        return self._client

    async def analyze(self, system_prompt: str, user_prompt: str) -> str:
        """Llama a Claude y retorna el texto completo del análisis.

        Args:
            system_prompt: Prompt del sistema con el protocolo de trading.
            user_prompt: Prompt del usuario con los datos del mercado.

        Returns:
            Texto completo de la respuesta de Claude.

        Raises:
            AnalysisError: Si ocurre un error de API o autenticación.
        """
        import anthropic

        client = self._get_client()

        try:
            response = await client.messages.create(
                model=self.MODEL,
                max_tokens=self.MAX_TOKENS,
                system=system_prompt,
                messages=[{"role": "user", "content": user_prompt}],
            )
            stop_reason = response.stop_reason
            if stop_reason == "max_tokens":
                logger.warning(
                    "Claude alcanzó el límite de tokens (%d). "
                    "La respuesta está truncada — tweets y resumen pueden estar incompletos.",
                    self.MAX_TOKENS,
                )
            else:
                logger.info("Claude terminó normalmente (stop_reason=%s)", stop_reason)
            return response.content[0].text

        except anthropic.AuthenticationError as exc:
            logger.error("Error de autenticación con Anthropic API: %s", exc)
            raise AnalysisError(
                "API key de Anthropic inválida. Verifica ANTHROPIC_API_KEY en .env."
            ) from exc

        except anthropic.RateLimitError as exc:
            logger.error("Rate limit de Anthropic alcanzado: %s", exc)
            raise AnalysisError(
                "Rate limit de la API alcanzado. Espera unos minutos antes de reintentar."
            ) from exc

        except anthropic.APIStatusError as exc:
            logger.error("Error de API Anthropic (status %s): %s", exc.status_code, exc)
            raise AnalysisError(
                f"Error de la API de Anthropic (código {exc.status_code}): {exc.message}"
            ) from exc

        except anthropic.APIConnectionError as exc:
            logger.error("Error de conexión con Anthropic: %s", exc)
            raise AnalysisError(
                "No se pudo conectar con la API de Anthropic. Verifica la conexión a internet."
            ) from exc

        except Exception as exc:
            logger.error("Error inesperado llamando a Claude: %s", exc)
            raise AnalysisError(f"Error inesperado en el análisis: {exc}") from exc
