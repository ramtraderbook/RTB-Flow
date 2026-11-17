"""Generator-only JSON draft adapter; it never repairs trading semantics."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
import yaml

from backend.generator.llm_designer.response_parser import ParseResult

from backend.generator.llm_designer.hypothesis import HypothesisCard
from backend.generator.llm_designer.structured_contract import (
    EmbeddedDraftV1, StrategyDraftV1, draft_to_existing_yaml_dict, dump_canonical_yaml, validate_round_trip,
)


@dataclass
class StructuredResult:
    success: bool
    kind: str = ''
    error: str = ''
    draft: StrategyDraftV1 | None = None
    yaml_dict: dict | None = None
    yaml_content: str = ''
    card: HypothesisCard | None = None


class GeneratorStructuredAdapter:
    def __init__(self, allowed_catalog: dict[str, list[dict[str, Any]]], embedded: bool = False):
        self.allowed_catalog = allowed_catalog
        # embedded (planner_mode=embedded): la respuesta trae {hypothesis_card, strategy}.
        self.embedded = embedded

    def instructions(self) -> str:
        schema = (EmbeddedDraftV1 if self.embedded else StrategyDraftV1).model_json_schema()
        lead = ('Return only one JSON object with a hypothesis_card (your causal thesis; provenance may be {}) '
                'and the strategy draft that implements it, matching this schema; do not return YAML or code. '
                if self.embedded else
                'Return only one JSON object matching this schema; do not return YAML or code. ')
        return (
            lead + 'Use only the run-allowed catalog below. Existing run policies remain authoritative.\n'
            + json.dumps(schema, ensure_ascii=False)
            + '\nRun-allowed catalog: '
            + json.dumps(self.allowed_catalog, ensure_ascii=False)
        )

    def to_parse_result(self, content: str) -> ParseResult:
        structured = self.parse(content)
        result = ParseResult(
            success=structured.success,
            yaml_raw=structured.yaml_content,
            yaml_content=structured.yaml_content,
            yaml_dict=yaml.safe_load(structured.yaml_content) if structured.success else None,
            error=f'{structured.kind}: {structured.error}' if not structured.success else '',
            audit_blob=json.dumps(structured.draft.audit, ensure_ascii=False) if structured.draft and structured.draft.audit else '',
        )
        result.structured_failure_class = structured.kind
        result.structured_draft = structured.draft
        if self.embedded:
            result.embedded_card = structured.card
        return result

    def parse(self, content: str) -> StructuredResult:
        text = content.strip()
        match = re.fullmatch(r'```json\s*\n(.*?)\n```', text, re.DOTALL | re.IGNORECASE)
        if match:
            text = match.group(1)
        try:
            json.loads(text, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
        except (ValueError, TypeError) as exc:
            return StructuredResult(False, 'parse_error', f'Invalid JSON: {exc}')
        card = None
        try:
            if self.embedded:
                wrapper = EmbeddedDraftV1.model_validate_json(text)
                draft, card = wrapper.strategy, wrapper.hypothesis_card
            else:
                draft = StrategyDraftV1.model_validate_json(text)
        except ValidationError as exc:
            errors = exc.errors(include_url=False, include_input=False)
            messages = ['.'.join(str(part) for part in item['loc']) + ': ' + item['msg'] for item in errors]
            # Ficha embedded ausente o inválida: es un rechazo del planner, no del draft.
            if self.embedded and any(item['loc'][:1] == ('hypothesis_card',) for item in errors):
                return StructuredResult(False, 'card_error', '; '.join(messages))
            return StructuredResult(False, 'schema_error', '; '.join(messages))
        allowed = {entry.get('name') if isinstance(entry, dict) else entry
                   for entries in self.allowed_catalog.values() for entry in entries}
        for condition in (*draft.required_conditions, *draft.optional_conditions):
            if condition.indicator not in allowed:
                return StructuredResult(False, 'schema_error', f'indicator_not_allowed: {condition.indicator}')
        yaml_dict = draft_to_existing_yaml_dict(draft)
        try:
            validate_round_trip(yaml_dict)
        except (ValueError, TypeError, KeyError) as exc:
            return StructuredResult(False, 'schema_error', str(exc))
        return StructuredResult(True, draft=draft, yaml_dict=yaml_dict,
                                yaml_content=dump_canonical_yaml(yaml_dict), card=card)
