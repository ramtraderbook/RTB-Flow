from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .contracts import UnsafeArtifact
from .store import ApprovalStore

SAFE_ARG = re.compile(r"[A-Za-z0-9_./:\\=-]+\Z")


class FixedProcessRunner:
    """Runs only repository-owned Python producers with argument arrays."""

    def __init__(self, project_root: str | Path, producers: dict[str, str]):
        self.root = Path(project_root).resolve()
        self.producers = dict(producers)

    def run(self, producer: str, argv: list[str]) -> subprocess.CompletedProcess[str]:
        if producer not in self.producers:
            raise UnsafeArtifact("producer is not allowlisted")
        script = (self.root / self.producers[producer]).resolve()
        if self.root not in script.parents or script.suffix != ".py" or not script.is_file():
            raise UnsafeArtifact("producer path is not a repository Python script")
        if any(not SAFE_ARG.fullmatch(value) or ".." in Path(value).parts for value in argv):
            raise UnsafeArtifact("unsafe process argument")
        return subprocess.run([sys.executable, str(script), *argv], cwd=self.root, text=True, capture_output=True, check=False)


class PaperApprovalDriver:
    """Classifies bounded Campaign results and treats approval as terminal."""

    TARGET = "APPROVED_FOR_PAPER"

    @staticmethod
    def claim_post_mint_stage(
        store: ApprovalStore, operation_id: str, candidate_id: str, stage: str,
        plan_sha256: str, input_sha256: str, producer_id: str, artifact_path: str,
        *, now_ms: int, lease_ms: int,
    ):
        """Claim exactly one post-mint producer; peers observe its durable owner."""
        return store.claim_stage_run(
            operation_id, candidate_id, stage, plan_sha256, input_sha256,
            producer_id, artifact_path, now_ms=now_ms, lease_ms=lease_ms,
        )

    def classify(self, state: str, verdict: str) -> dict[str, Any]:
        if state == self.TARGET:
            return {"status": "TARGET_REACHED", "state": state, "downstream_calls": 0}
        if verdict in {"WARNING", "CAUTION"}:
            return {"status": "AWAITING_OWNER", "state": state, "subject": verdict}
        if verdict != "PASS":
            return {"status": "FAILED", "state": state, "verdict": verdict}
        return {"status": "READY", "state": state}
