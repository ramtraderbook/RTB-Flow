"""
ResponseParser — RTB-Flow v1.0 LLM Designer

Extrae el YAML de estrategia desde la respuesta del LLM.

Formato principal: YAML directo (sin JSON wrapper).
  El LLM responde con YAML puro comenzando con `name:`.

Formatos legacy soportados (compatibilidad backward):
  1. JSON estructurado v2: {"audit": {...}, "strategy_yaml": "<YAML>"}
  2. JSON con campo 'yaml' / 'strategy_yaml' / 'yaml_content'
  3. YAML dentro de bloques ```yaml ... ```
  4. YAML directo empezando con 'name:' o '---'

El campo `audit` del JSON estructurado se expone via `ParseResult.audit_blob`
para persistencia separada.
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
    """Texto de razonamiento previo al YAML (formato legacy). Vacío si se usó contrato JSON."""

    audit_blob: str = ""
    """JSON serializado del campo 'audit' del contrato estructurado.
    Formato: {"hypothesis": "...", "why_changed": "...",
              "expected_frequency": "...", "main_risk": "..."}.
    Vacío si la respuesta vino en formato legacy."""

    error: str = ""
    """Mensaje de error si success=False."""


# ─── ResponseParser ───────────────────────────────────────────────────────────


class ResponseParser:
    """Parsea la respuesta del LLM y extrae el YAML de estrategia.

    Orden de extracción (YAML-first):
    1. YAML directo (comienza con 'name:' o '---')
    2. Bloque ```yaml ... ``` explícito
    3. Bloque ``` ... ``` sin tipo
    4. JSON estructurado v2 {audit, strategy_yaml} (compat backward)
    5. JSON legacy con campo 'yaml' o 'strategy_yaml'
    6. Último intento: parsear todo el texto como YAML

    El formato preferido es YAML directo porque:
    - Elimina el overhead del wrapper JSON (~200-400 tokens)
    - Evita truncamientos cuando el LLM ignora max_tokens
    - El parser puede extraer YAML válido incluso de respuestas largas
    """

    # Expresiones regulares para extraer bloques de código
    _YAML_BLOCK_RE = re.compile(r"```ya?ml\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
    _CODE_BLOCK_RE = re.compile(r"```\s*\n(.*?)```", re.DOTALL)
    _NAME_START_RE = re.compile(r"^name\s*:", re.MULTILINE)

    # Campos requeridos del audit en el contrato v2
    _AUDIT_FIELDS = frozenset({"hypothesis", "why_changed", "expected_frequency", "main_risk"})

    def parse(self, response_content: str) -> ParseResult:
        """Convert parser failures into rejected responses, not worker crashes."""
        try:
            return self._parse(response_content)
        except Exception as exc:
            return ParseResult(success=False, error=f"Respuesta inválida: {exc}")

    def _parse(self, response_content: str) -> ParseResult:
        """Parsea el contenido de la respuesta del LLM.

        Orden de extracción (YAML-first):
        1. YAML directo (comienza con 'name:' o '---')
        2. Bloque ```yaml ... ```
        3. Bloque ``` ... ``` sin tipo
        4. JSON estructurado v2 {audit, strategy_yaml} (compat backward)
        5. JSON legacy con campo 'yaml' / 'strategy_yaml'
        6. Último intento: parsear todo el texto como YAML

        Args:
            response_content: Texto de la respuesta completa del LLM.

        Returns:
            ParseResult con el YAML extraído, audit_blob (si v2), o error.
        """
        if not response_content or not response_content.strip():
            return ParseResult(success=False, error="Respuesta vacía del LLM")

        content = response_content.strip()

        # ── Estrategia 1: YAML directo (comienza con 'name:' o '---') ────────
        direct = self._try_direct_yaml(content)
        if direct:
            return self._finalize_yaml(direct, reasoning="", audit_blob="")

        # ── Estrategia 2: Bloque ```yaml ... ``` ─────────────────────────────
        yaml_block = self._try_yaml_block(content)
        if yaml_block:
            return self._finalize_yaml(yaml_block, reasoning="", audit_blob="")

        # ── Estrategia 3: Bloque ``` ... ``` sin tipo ────────────────────────
        code_block = self._try_code_block(content)
        if code_block:
            return self._finalize_yaml(code_block, reasoning="", audit_blob="")

        # ── Estrategia 4: JSON estructurado v2 (compat backward) ─────────────
        json_result = self._try_structured_json(content)
        if json_result is not None:
            yaml_candidate, audit_blob = json_result
            return self._finalize_yaml(yaml_candidate, reasoning="", audit_blob=audit_blob)

        # Si la respuesta empieza como JSON pero no es v2 válido, intentar legacy:
        if content.lstrip().startswith("{"):
            yaml_legacy = self._try_json_legacy(content)
            if yaml_legacy:
                return self._finalize_yaml(yaml_legacy, reasoning="", audit_blob="")

        # ── Estrategia 5: Último intento — parsear todo como YAML ────────────
        full_yaml = self._try_full_text(content)
        if full_yaml:
            return self._finalize_yaml(full_yaml, reasoning="", audit_blob="")

        return ParseResult(
            success=False,
            error="No se encontró YAML válido en la respuesta del LLM",
        )

    # ── Extracción v2 (contrato JSON estructurado) ────────────────────────────

    def _try_structured_json(self, content: str) -> tuple[str, str] | None:
        """Intenta extraer YAML y audit del contrato JSON estructurado v2.

        Formato esperado:
            {"audit": {<4 campos>}, "strategy_yaml": "<yaml string>"}

        Devuelve (yaml_string, audit_blob_json) si tiene éxito, None si no.

        Es tolerante con:
        - Espacios/newlines al inicio antes del '{' (prefill accidental)
        - JSON seguido de texto extra (lo ignora)

        Rechaza silenciosamente (retorna None, se cae a legacy) si:
        - No parece JSON (no empieza con '{')
        - Falta el campo 'strategy_yaml'
        - El 'strategy_yaml' está vacío o es solo '---'
        """
        # Buscar el primer '{' en los primeros 200 chars para tolerar prefill mínimo
        trimmed = content.lstrip()
        if not trimmed.startswith("{"):
            return None

        # Intentar parsear el JSON (puede haber texto después — usar decoder raw)
        try:
            decoder = json.JSONDecoder()
            data, idx = decoder.raw_decode(trimmed)
        except (json.JSONDecodeError, ValueError):
            return None

        if not isinstance(data, dict):
            return None

        # Extraer strategy_yaml
        strategy_yaml = data.get("strategy_yaml")
        if not isinstance(strategy_yaml, str) or not strategy_yaml.strip():
            return None

        # Rechazar si solo es el placeholder de error
        if strategy_yaml.strip() == "---":
            logger.warning(
                "[ResponseParser] Contrato v2: strategy_yaml='---' (placeholder de error del LLM). "
                "Se trata como FAIL_PARSE."
            )
            return None

        # Validar y serializar audit
        audit_raw = data.get("audit")
        audit_blob = self._normalize_audit(audit_raw)

        # Rechazar texto después del JSON: el contrato exige un único objeto limpio.
        if idx < len(trimmed) and trimmed[idx:].strip():
            extra = trimmed[idx:].strip()[:80]
            logger.warning(
                "[ResponseParser] Contrato v2 inválido: texto adicional después del JSON: %r",
                extra,
            )
            return None

        logger.debug(
            "[ResponseParser] Contrato v2 detectado. audit_fields=%s yaml_len=%d",
            list(audit_raw.keys()) if isinstance(audit_raw, dict) else "missing",
            len(strategy_yaml),
        )
        return strategy_yaml.strip(), audit_blob

    def _normalize_audit(self, audit_raw: object) -> str:
        """Normaliza y serializa el campo audit a JSON string.

        Si audit_raw es un dict con los campos esperados, lo serializa.
        Si faltan campos o el tipo es incorrecto, rellena con strings vacíos.
        Trunca cada campo a 200 chars para evitar que el modelo inyecte
        reasoning largo disfrazado de audit.

        Args:
            audit_raw: Valor del campo 'audit' en el JSON del LLM.

        Returns:
            JSON string con los 4 campos del audit normalizados.
        """
        MAX_FIELD_CHARS = 120

        if not isinstance(audit_raw, dict):
            logger.debug(
                "[ResponseParser] Campo 'audit' ausente o inválido (tipo=%s) — "
                "se genera audit vacío.",
                type(audit_raw).__name__ if audit_raw is not None else "None",
            )
            return json.dumps(
                {"hypothesis": "", "why_changed": "", "expected_frequency": "", "main_risk": ""},
                ensure_ascii=False,
            )

        normalized: dict[str, str] = {}
        for field in ("hypothesis", "why_changed", "expected_frequency", "main_risk"):
            val = audit_raw.get(field, "")
            if not isinstance(val, str):
                val = str(val) if val is not None else ""
            normalized[field] = val[:MAX_FIELD_CHARS]

        # Loguear si hubo campos inesperados extra (puede indicar reasoning disfrazado)
        unexpected = set(audit_raw.keys()) - self._AUDIT_FIELDS
        if unexpected:
            logger.debug(
                "[ResponseParser] Contrato v2: campos inesperados en audit ignorados: %s",
                unexpected,
            )

        return json.dumps(normalized, ensure_ascii=False)

    # ── Finalización común ────────────────────────────────────────────────────

    def _finalize_yaml(self, yaml_raw: str, reasoning: str, audit_blob: str) -> ParseResult:
        """Parsea y normaliza el YAML extraído, retorna ParseResult final.

        Común tanto para el contrato v2 como para los formatos legacy.

        Args:
            yaml_raw:   YAML crudo (string, puede tener operadores bare).
            reasoning:  Texto de razonamiento previo (solo en legacy, vacío en v2).
            audit_blob: JSON del campo 'audit' (solo en v2, vacío en legacy).

        Returns:
            ParseResult con success=True si el YAML se parseó correctamente.
        """
        # Normalizar operadores bare ANTES de parsear.
        yaml_raw = _normalize_bare_operators(yaml_raw)

        # Tolerar respuestas con múltiples documentos YAML: tomar el primer dict.
        try:
            yaml_docs = list(yaml.safe_load_all(yaml_raw))
            yaml_dict = next((doc for doc in yaml_docs if isinstance(doc, dict)), None)
        except yaml.YAMLError as exc:
            return ParseResult(
                success=False,
                yaml_raw=yaml_raw,
                reasoning=reasoning,
                audit_blob=audit_blob,
                error=f"YAML inválido: {exc}",
            )

        if not isinstance(yaml_dict, dict):
            return ParseResult(
                success=False,
                yaml_raw=yaml_raw,
                reasoning=reasoning,
                audit_blob=audit_blob,
                error=f"El YAML no es un dict — tipo obtenido: {type(yaml_dict).__name__}",
            )

        if len(yaml_docs) > 1:
            logger.warning(
                "[ResponseParser] Se detectaron %d documentos YAML; se usa el primero válido.",
                len(yaml_docs),
            )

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
            audit_blob=audit_blob,
        )

    # ── Estrategias de extracción legacy ─────────────────────────────────────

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

    def _try_json_legacy(self, content: str) -> str | None:
        """Intenta parsear como JSON y busca campo yaml/strategy_yaml (legacy)."""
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
