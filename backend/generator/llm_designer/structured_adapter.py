"""Generator-only JSON draft adapter; it never repairs trading semantics."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
import yaml

from backend.generator.llm_designer.response_parser import ParseResult

from backend.generator.llm_designer.structured_contract import (
    StrategyDraftV1, draft_to_existing_yaml_dict, dump_canonical_yaml, validate_round_trip,
)


@dataclass
class StructuredResult:
    success: bool
    kind: str = ''
    error: str = ''
    draft: StrategyDraftV1 | None = None
    yaml_dict: dict | None = None
    yaml_content: str = ''


class GeneratorStructuredAdapter:
    def __init__(self, allowed_catalog: dict[str, list[dict[str, Any]]]):
        self.allowed_catalog = allowed_catalog

    def instructions(self) -> str:
        return (
            'Return only one JSON object matching this schema; do not return YAML or code. '
            'Use only the run-allowed catalog below. Existing run policies remain authoritative.\n'
            + json.dumps(StrategyDraftV1.model_json_schema(), ensure_ascii=False)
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
        try:
            draft = StrategyDraftV1.model_validate_json(text)
        except ValidationError as exc:
            messages = ['.'.join(str(part) for part in item['loc']) + ': ' + item['msg']
                        for item in exc.errors(include_url=False, include_input=False)]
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
                                yaml_content=dump_canonical_yaml(yaml_dict))
