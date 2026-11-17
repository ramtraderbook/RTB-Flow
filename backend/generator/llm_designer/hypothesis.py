"""Typed, non-authoritative hypothesis cards and deterministic identities."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict


class HypothesisCard(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    schema_version: Literal[1] = 1
    thesis_id: str
    title: str
    mechanism: str
    market_condition: str
    expected_behavior: str
    falsification_condition: str
    direction: Literal['LONG', 'SHORT']
    horizon: Literal['scalping', 'intraday']
    archetype: str
    indicator_requirements: list[str]
    novelty_rationale: str
    risks: list[str]
    provenance: dict[str, str]


class Issue(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    code: str
    severity: Literal['error', 'warning', 'info']
    field: str
    message: str


def _hash(value: object) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def read_hypothesis_card(llm_audit_json: str) -> dict | None:
    """Read card metadata from an audit row; old or malformed rows are unknown."""
    try:
        audit = json.loads(llm_audit_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(audit, dict):
        return None
    card = audit.get('hypothesis_card')
    return card if isinstance(card, dict) else None


def card_sha256(card: HypothesisCard) -> str:
    return _hash(card.model_dump(mode='json'))


def fingerprint_card(card: HypothesisCard, catalog: dict | None = None) -> str:
    """Identify a causal card, independent of names and numeric tuning."""
    catalog = catalog or {}
    families = sorted({str(catalog.get(key, {}).get('family') or key).strip().lower() for key in card.indicator_requirements})
    mechanism = ' '.join(re.sub(r'\d+', '', card.mechanism.lower()).split())
    return _hash({'direction': card.direction.strip().lower(), 'archetype': card.archetype.strip().lower(), 'families': families, 'mechanism': mechanism})
