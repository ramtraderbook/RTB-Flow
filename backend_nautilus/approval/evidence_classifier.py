"""Content-bound classification of Campaign evidence.

Classification is deliberately independent from the gate verdict.  It answers
whether an artifact may be used as product evidence, not whether the strategy
passed.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from .contracts import sha256_json


class EvidenceClass(str, Enum):
    PRODUCTIVE = "PRODUCTIVE"
    INJECTED = "INJECTED"
    INFRASTRUCTURE_ERROR = "INFRASTRUCTURE_ERROR"


_PRODUCTIVE_PRODUCERS = frozenset(
    {
        "run_backtest_nautilus.py",
        "run_wfo.py",
        "run_wfo_nautilus.py",
        "run_robustness.py",
        "run_scenarios_nautilus.py",
        "run_latency_nautilus.py",
    }
)


@dataclass(frozen=True)
class EvidenceBinding:
    producer_id: str
    argv: tuple[str, ...]
    strategy_sha256: str
    window_sha256: str
    economics_sha256: str
    cache_mode: str
    evidence_scope: str
    artifact_path: Path
    artifact_sha256: str
    coverage_verified: bool
    independently_verified: bool
    returncode: int | None
    injected: bool = False
    fixture: bool = False
    mock: bool = False
    dry_run: bool = False

    @property
    def binding_sha256(self) -> str:
        return sha256_json(
            {
                "producer_id": self.producer_id,
                "argv": list(self.argv),
                "strategy_sha256": self.strategy_sha256,
                "window_sha256": self.window_sha256,
                "economics_sha256": self.economics_sha256,
                "cache_mode": self.cache_mode,
                "evidence_scope": self.evidence_scope,
                "artifact_path": str(self.artifact_path),
                "artifact_sha256": self.artifact_sha256,
                "coverage_verified": self.coverage_verified,
                "independently_verified": self.independently_verified,
                "returncode": self.returncode,
            }
        )

    def with_computed_artifact_sha256(self) -> "EvidenceBinding":
        return replace(
            self,
            artifact_sha256=hashlib.sha256(self.artifact_path.read_bytes()).hexdigest(),
        )


@dataclass(frozen=True)
class ClassifiedEvidence:
    evidence_class: EvidenceClass
    reason: str
    binding_sha256: str


class EvidenceClassifier:
    def classify(self, evidence: EvidenceBinding) -> ClassifiedEvidence:
        if evidence.injected or evidence.fixture or evidence.mock or evidence.dry_run:
            return self._result(evidence, EvidenceClass.INJECTED, "nonproductive evidence marker")
        producer = Path(evidence.producer_id).name
        if producer not in _PRODUCTIVE_PRODUCERS or Path(evidence.producer_id).suffix != ".py":
            return self._result(evidence, EvidenceClass.INFRASTRUCTURE_ERROR, "producer is not allowlisted")
        failures: list[str] = []
        if evidence.returncode != 0:
            failures.append("producer returncode")
        if not evidence.artifact_path.is_file():
            failures.append("artifact missing")
        elif hashlib.sha256(evidence.artifact_path.read_bytes()).hexdigest() != evidence.artifact_sha256:
            failures.append("artifact hash mismatch")
        if not evidence.coverage_verified:
            failures.append("coverage not verified")
        if not evidence.independently_verified:
            failures.append("independent verifier failed")
        if failures:
            return self._result(evidence, EvidenceClass.INFRASTRUCTURE_ERROR, "; ".join(failures))
        return self._result(evidence, EvidenceClass.PRODUCTIVE, "verified real producer")

    @staticmethod
    def _result(evidence: EvidenceBinding, value: EvidenceClass, reason: str) -> ClassifiedEvidence:
        return ClassifiedEvidence(value, reason, evidence.binding_sha256)
