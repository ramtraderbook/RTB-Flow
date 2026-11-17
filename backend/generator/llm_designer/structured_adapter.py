"""Generator-only JSON draft adapter; it never repairs trading semantics."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from backend.generator.llm_designer.structured_contract import (
    StrategyDraftV1, draft_to_existing_yaml_dict, dump_canonical_yaml,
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
        yaml_dict = draft_to_existing_yaml_dict(draft)
        return StructuredResult(True, draft=draft, yaml_dict=yaml_dict,
                                yaml_content=dump_canonical_yaml(yaml_dict))
