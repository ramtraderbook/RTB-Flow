"""Deterministic, non-financial SCREENING eligibility and priority."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Iterable

import yaml


def _canonical_hash(payload: Any) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def canonical_yaml_sha256(yaml_content: str) -> str:
    payload = yaml.safe_load(yaml_content)
    if not isinstance(payload, dict):
        raise ValueError("strategy YAML must contain a mapping")
    return _canonical_hash(payload)


def diversity_fingerprint(yaml_content: str) -> str:
    payload = yaml.safe_load(yaml_content)
    if not isinstance(payload, dict):
        raise ValueError("strategy YAML must contain a mapping")
    hypothesis = {
        key: payload.get(key)
        for key in (
            "direction",
            "timeframe",
            "timeframes",
            "entry",
            "entries",
            "trigger",
            "signals",
            "conditions",
            "indicators",
        )
        if key in payload
    }
    return _canonical_hash(hypothesis)


def _condition_signature(condition: Any) -> Any:
    if not isinstance(condition, dict):
        return _canonical_hash(condition)
    return [condition.get(key) for key in ("module", "indicator", "operator", "timeframe")]


def thesis_fingerprint(yaml_content: str) -> str:
    """Entry hypothesis of a YAML v2.0 strategy for cross-run "same thesis".

    Direction, primary timeframe and the set of (module, indicator, operator,
    timeframe) of required and optional conditions. Names, thresholds, order,
    sizing and exits are ignored: a re-tuned strategy keeps its thesis, a
    different indicator or timeframe does not.
    """
    payload = yaml.safe_load(yaml_content)
    if not isinstance(payload, dict):
        raise ValueError("strategy YAML must contain a mapping")
    required = payload.get("required_conditions") or []
    optional = payload.get("optional_conditions") or {}
    optional_list = optional.get("conditions") if isinstance(optional, dict) else optional
    def _signatures(items: Any) -> list[str]:
        if not isinstance(items, list):
            return [_canonical_hash(items)]
        return sorted(_canonical_hash(_condition_signature(item)) for item in items)
    hypothesis = {
        "direction": payload.get("direction"),
        "primary_timeframe": payload.get("primary_timeframe", payload.get("timeframe")),
        "required": _signatures(required),
        "optional": _signatures(optional_list or []),
    }
    return _canonical_hash(hypothesis)


def build_screening_evidence(
    metrics: dict[str, Any], *, semantic_valid: bool, indicators_supported: bool
) -> dict[str, Any]:
    observed = max(0, int(metrics.get("coverage_observed") or metrics.get("evaluated_ticks") or 0))
    expected = max(0, int(metrics.get("coverage_expected") or metrics.get("expected_ticks") or 0))
    coverage_ppm = 0 if expected <= 0 else min(1_000_000, observed * 1_000_000 // expected)
    signal_count = max(0, int(metrics.get("entry_signal_count") or metrics.get("total_trades") or 0))
    result_class = str(metrics.get("result_class") or "SCREENING")
    eval_clean = metrics.get("eval_clean") is True
    eligible = (
        semantic_valid
        and indicators_supported
        and result_class == "SCREENING"
        and eval_clean
        and coverage_ppm > 0
        and signal_count > 0
    )
    result = {
        "schema_version": "1.0",
        "result_class": result_class,
        "semantic_valid": bool(semantic_valid),
        "indicators_supported": bool(indicators_supported),
        "eval_clean": eval_clean,
        "coverage_ppm": coverage_ppm,
        "entry_signal_count": signal_count,
        "eligible": eligible,
    }
    ledger = metrics.get("entry_signal_observations")
    if isinstance(ledger, dict):
        observations = ledger.get("observations")
        yaml_sha = ledger.get("strategy_yaml_sha256")
        explicit_hash = ledger.get("ledger_sha256")
        # The worker receipt (signal_observations.serialize_entry_signals) carries no
        # ledger_sha256; fresh_window hashes the ledger itself when it is absent.
        if (
            ledger.get("count") == signal_count
            and isinstance(observations, list)
            and len(observations) == signal_count
            and isinstance(yaml_sha, str) and len(yaml_sha) == 64
            and (explicit_hash is None or isinstance(explicit_hash, str))
        ):
            result["signal_ledger"] = ledger
    return result


@dataclass(frozen=True)
class RankedScreeningCandidate:
    rank: int
    strategy_id: int
    yaml_sha256: str
    diversity_key: str
    evidence: dict[str, Any]
    priority_key: tuple[int, int, str]


def rank_screening_candidates(
    candidates: Iterable[dict[str, Any]], *, limit: int | None = None
) -> list[RankedScreeningCandidate]:
    """Rank eligible evidence without reading any financial field."""

    prepared: list[tuple[tuple[int, int, str], int, str, str, dict[str, Any]]] = []
    for candidate in candidates:
        evidence = dict(candidate.get("screening_evidence") or {})
        if not (
            evidence.get("eligible") is True
            and evidence.get("semantic_valid") is True
            and evidence.get("indicators_supported") is True
            and evidence.get("eval_clean") is True
            and evidence.get("result_class") == "SCREENING"
            and int(evidence.get("coverage_ppm") or 0) > 0
            and int(evidence.get("entry_signal_count") or 0) > 0
        ):
            continue
        strategy_id = int(candidate["strategy_id"])
        identity = str(candidate.get("yaml_sha256") or "")
        if not identity:
            raise ValueError("eligible candidate is missing yaml_sha256")
        priority = (
            -int(evidence.get("coverage_ppm") or 0),
            -int(evidence.get("entry_signal_count") or 0),
            f"{strategy_id:020d}:{identity}",
        )
        prepared.append(
            (
                priority,
                strategy_id,
                identity,
                str(candidate.get("diversity_key") or identity),
                evidence,
            )
        )
    prepared.sort(key=lambda item: item[0])

    diverse: list[tuple] = []
    repeated: list[tuple] = []
    seen: set[str] = set()
    for item in prepared:
        diversity_key = item[3]
        if diversity_key in seen:
            repeated.append(item)
        else:
            seen.add(diversity_key)
            diverse.append(item)
    ordered = diverse + repeated
    if limit is not None:
        ordered = ordered[: max(0, limit)]
    return [
        RankedScreeningCandidate(
            rank=index,
            strategy_id=item[1],
            yaml_sha256=item[2],
            diversity_key=item[3],
            evidence=item[4],
            priority_key=item[0],
        )
        for index, item in enumerate(ordered, start=1)
    ]
