"""Versioned, synthetic generator evaluation cases and deterministic manifest."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class GeneratorEvalCase:
    case_id: str
    split: str
    brief: str
    direction: str
    synthetic_window: dict[str, str]
    allowed_indicators: list[str]
    archetype: str
    exit_constraints: dict[str, Any]
    scripted_responses: list[str]
    expected: dict[str, Any]


_CASES = Path(__file__).resolve().parents[3] / 'backend/tests/generator/fixtures/generator_evals/cases'


def _digest(value: Any) -> str:
    data = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(data).hexdigest()


def load_cases() -> list[GeneratorEvalCase]:
    """Load only checked-in synthetic cases, ordered by stable case ID."""
    cases = [GeneratorEvalCase(**json.loads(path.read_text(encoding='utf-8')))
             for path in _CASES.glob('*.json')]
    cases.sort(key=lambda case: case.case_id)
    ids = [case.case_id for case in cases]
    if not cases or len(ids) != len(set(ids)):
        raise ValueError('Evaluation cases must exist and have unique case IDs')
    return cases


def manifest() -> dict[str, Any]:
    """Hash canonical case objects and their ordered manifest entries."""
    entries = [{'case_id': case.case_id, 'split': case.split, 'sha256': _digest(asdict(case))}
               for case in load_cases()]
    return {'schema_version': 1, 'cases': entries, 'dataset_sha256': _digest(entries)}
