"""
ResponseParser — RTB-Flow v1.0 LLM Designer

Extrae el YAML de estrategia desde la respuesta del LLM.
Soporta dos formatos:
  1. YAML directo en el contenido (formato preferido para YAML_STRATEGY)
  2. JSON con campo 'yaml' o 'strategy_yaml'
  3. YAML dentro de bloques ```yaml ... ```

También extrae el reasoning del LLM si está presente (texto previo al YAML).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

import yaml

logger = logging.getLogger(__name__)

# ─── Operator normalization ────────────────────────────────────────────────────

# Operadores que el LLM emite como bare YAML scalars y que PyYAML interpreta mal.
# Ej: `operator: >` → PyYAML lo trata como block scalar y el valor queda vacío.
# La solución es reemplazar el bare token por la forma quoted ANTES de parsear.
_BARE_OPERATOR_RE = re.compile(
    r"^(\s*operator\s*:\s*)([><=!]+)\s*$",
    re.MULTILINE,
)
_VALID_OPERATORS = frozenset({">", "<", ">=", "<=", "==", "!="})


def _normalize_bare_operators(yaml_text: str) -> str:
    """Normaliza operadores bare en líneas `operator: <token>`.

    El LLM a veces emite `operator: >` sin comillas.  PyYAML interpreta `>`
    como inicio de un block scalar (folded) y el valor resulta en cadena vacía
    o multi-línea, causando rechazo del validador con operator=''.

    Esta función solo actúa sobre líneas cuyo patrón es:
        <whitespace> operator : <bare_op_token> <fin_de_línea>

    Reemplaza el token bare por la versión quoted:
        `operator: >` → `operator: ">"`
        `operator: <` → `operator: "<"`
        etc.

    Operadores que no están en _VALID_OPERATORS se dejan intactos para que
    el validador pueda rechazarlos con un error legible.

    Args:
        yaml_text: YAML crudo extraído del LLM.

    Returns:
        YAML con operadores bare normalizados.
    """
    def _replace(m: re.Match) -> str:
        prefix = m.group(1)   # "  operator: "
        token = m.group(2)    # ">", "<", etc.
        if token in _VALID_OPERATORS:
            return f'{prefix}"{token}"'
        # Operador no reconocido — lo dejamos para que el validador lo rechace
        logger.debug(
            "[ResponseParser] operator token '%s' no reconocido — se deja sin normalizar",
            token,
        )
        return m.group(0)

    normalized = _BARE_OPERATOR_RE.sub(_replace, yaml_text)
    if normalized != yaml_text:
        # Contar cuántas líneas se normalizaron para trazabilidad
        original_lines = [m.group(2) for m in _BARE_OPERATOR_RE.finditer(yaml_text)
                          if m.group(2) in _VALID_OPERATORS]
        logger.warning(
            "[ResponseParser] Se normalizaron %d operador(es) bare: %s",
            len(original_lines),
            original_lines,
        )
    return normalized


# ─── ParseResult ──────────────────────────────────────────────────────────────


@dataclass
class ParseResult:
    """Resultado del parseo de la respuesta del LLM."""

    success: bool
    """True si se extrajo y parseó el YAML correctamente."""

    yaml_raw: str = ""
    """YAML crudo extraído (sin limpiar)."""

    yaml_content: str = ""
    """YAML limpio listo para persistir."""

    yaml_dict: dict | None = None
    """YAML parseado como dict Python."""

    reasoning: str = ""
    """Texto de razonamiento previo al YAML (si existe)."""

    error: str = ""
    """Mensaje de error si success=False."""


# ─── ResponseParser ───────────────────────────────────────────────────────────


class ResponseParser:
    """Parsea la respuesta del LLM y extrae el YAML de estrategia.

    El parser intenta múltiples estrategias en orden de preferencia:
    1. Bloque ```yaml ... ``` explícito
    2. Bloque ``` ... ``` sin tipo
    3. Detección de YAML directo (comienza con 'name:')
    4. JSON con campo 'yaml' o 'strategy_yaml'
    5. Último intento: parsear todo el texto como YAML
    """

    # Expresiones regulares para extraer bloques de código
    _YAML_BLOCK_RE = re.compile(r"```ya?ml\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
    _CODE_BLOCK_RE = re.compile(r"```\s*\n(.*?)```", re.DOTALL)
    _NAME_START_RE = re.compile(r"^name\s*:", re.MULTILINE)

    def parse(self, response_content: str) -> ParseResult:
        """Parsea el contenido de la respuesta del LLM.

        Args:
            response_content: Texto de la respuesta completa del LLM.

        Returns:
            ParseResult con el YAML extraído o error descriptivo.
        """
        if not response_content or not response_content.strip():
            return ParseResult(success=False, error="Respuesta vacía del LLM")

        content = response_content.strip()

        # Extraer reasoning (texto antes del YAML)
        reasoning = self._extract_reasoning(content)

        # Intentar cada estrategia de extracción
        yaml_raw = (
            self._try_yaml_block(content)
            or self._try_code_block(content)
            or self._try_direct_yaml(content)
            or self._try_json(content)
            or self._try_full_text(content)
        )

        if not yaml_raw:
            return ParseResult(
                success=False,
                reasoning=reasoning,
                error="No se encontró YAML válido en la respuesta del LLM",
            )

        # Normalizar operadores bare ANTES de parsear.
        # Previene que `operator: >` sea interpretado por PyYAML como block scalar.
        yaml_raw = _normalize_bare_operators(yaml_raw)

        # Intentar parsear el YAML extraído.
        # Tolerar respuestas con múltiples documentos YAML: tomar el primer dict.
        try:
            yaml_docs = list(yaml.safe_load_all(yaml_raw))
            yaml_dict = next((doc for doc in yaml_docs if isinstance(doc, dict)), None)
        except yaml.YAMLError as exc:
            return ParseResult(
                success=False,
                yaml_raw=yaml_raw,
                reasoning=reasoning,
                error=f"YAML inválido: {exc}",
            )

        if not isinstance(yaml_dict, dict):
            return ParseResult(
                success=False,
                yaml_raw=yaml_raw,
                reasoning=reasoning,
                error=f"El YAML no es un dict — tipo obtenido: {type(yaml_dict).__name__}",
            )

        if len(yaml_docs) > 1:
            logger.warning(
                "[ResponseParser] Se detectaron %d documentos YAML; se usa el primero válido.",
                len(yaml_docs),
            )

        # Normalizar el YAML limpio (re-serializar para formato consistente)
        yaml_content = yaml.dump(
            yaml_dict,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=False,
            width=120,
        )

        return ParseResult(
            success=True,
            yaml_raw=yaml_raw,
            yaml_content=yaml_content,
            yaml_dict=yaml_dict,
            reasoning=reasoning,
        )

    # ── Estrategias de extracción ─────────────────────────────────────────────

    def _try_yaml_block(self, content: str) -> str | None:
        """Busca bloques ```yaml ... ```."""
        match = self._YAML_BLOCK_RE.search(content)
        if match:
            return match.group(1).strip()
        return None

    def _try_code_block(self, content: str) -> str | None:
        """Busca bloques ``` ... ``` sin tipo."""
        matches = self._CODE_BLOCK_RE.findall(content)
        for candidate in matches:
            candidate = candidate.strip()
            if self._NAME_START_RE.search(candidate):
                return candidate
        return None

    def _try_direct_yaml(self, content: str) -> str | None:
        """Detecta YAML directo: busca 'name:' solo dentro de un bloque YAML delimitado.

        Estrategia:
        1. Si hay delimitador '---', extraer el bloque desde ahí y buscar 'name:' dentro.
        2. Si no hay delimitador, solo aceptar si 'name:' está al inicio del texto (sin prose previo).
        Esto evita capturar 'name:' mencionado en el razonamiento libre del LLM.
        """
        # Estrategia 1: bloque delimitado con '---'
        dash_pattern = re.compile(r"^---\s*$", re.MULTILINE)
        dash_match = dash_pattern.search(content)
        if dash_match:
            block = content[dash_match.start():].strip()
            if self._NAME_START_RE.search(block):
                # Si hay texto antes del '---', es una recovery path — loguear WARNING
                if dash_match.start() > 0:
                    preamble_preview = content[:dash_match.start()].strip()[:120]
                    logger.warning(
                        "[ResponseParser] Prefill recovery: se encontró texto antes del '---'. "
                        "El YAML se extrae desde el delimitador. Preámbulo (truncado): %r",
                        preamble_preview,
                    )
                return block
            return None

        # Estrategia 2: 'name:' al inicio absoluto del texto (sin prose previo)
        # Solo si el texto comienza (tras posible whitespace) con 'name:'
        stripped = content.lstrip()
        if stripped and self._NAME_START_RE.match(stripped):
            return stripped
        return None

    def _try_json(self, content: str) -> str | None:
        """Intenta parsear como JSON y busca campo yaml/strategy_yaml."""
        try:
            data = json.loads(content)
            if isinstance(data, dict):
                for key in ("yaml", "strategy_yaml", "yaml_content", "strategy"):
                    if key in data and isinstance(data[key], str):
                        return data[key].strip()
        except (json.JSONDecodeError, ValueError):
            pass
        return None

    def _try_full_text(self, content: str) -> str | None:
        """Último recurso: intentar parsear todo el texto como YAML."""
        try:
            candidate = yaml.safe_load(content)
            if isinstance(candidate, dict) and "name" in candidate:
                return content
        except yaml.YAMLError:
            pass
        return None

    # ── Extracción de reasoning ───────────────────────────────────────────────

    def _extract_reasoning(self, content: str) -> str:
        """Extrae texto de razonamiento previo al YAML.

        El reasoning es cualquier texto antes del primer bloque de código
        o antes del delimitador '---'. No busca 'name:' en texto libre para
        evitar capturar 'name:' mencionado en el razonamiento del LLM.
        """
        # Si hay bloque yaml explícito (```yaml), el reasoning es todo lo previo
        match = self._YAML_BLOCK_RE.search(content)
        if match and match.start() > 0:
            return content[:match.start()].strip()

        # Si hay bloque de código genérico
        code_match = self._CODE_BLOCK_RE.search(content)
        if code_match and code_match.start() > 0:
            return content[:code_match.start()].strip()

        # Si hay delimitador '---', el reasoning es lo previo al delimitador
        dash_pattern = re.compile(r"^---\s*$", re.MULTILINE)
        dash_match = dash_pattern.search(content)
        if dash_match and dash_match.start() > 0:
            return content[:dash_match.start()].strip()

        # Si el texto empieza directamente con 'name:' (sin prose), no hay reasoning
        stripped = content.lstrip()
        if stripped and self._NAME_START_RE.match(stripped):
            return ""

        return ""
