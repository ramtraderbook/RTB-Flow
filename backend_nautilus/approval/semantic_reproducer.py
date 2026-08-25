from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from backend_nautilus.campaign.authoring import AcceptanceExample, ReproducedOutcome

from .bridge import verify_staged_yaml
from .contracts import UnsafeArtifact, sha256_bytes


def read_signal_receipt(
    path: str | Path, yaml_sha256: str, window: dict[str, str]
) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UnsafeArtifact("semantic signal receipt is missing or malformed") from exc
    receipt = value.get("entry_signal_observations", value)
    actual_window = value.get("window") or {
        "from": value.get("date_from"),
        "to": value.get("date_to"),
    }
    bound_hash = receipt.get("strategy_yaml_sha256", receipt.get("yaml_sha256"))
    if bound_hash != yaml_sha256 or actual_window != window:
        raise UnsafeArtifact("semantic receipt is not bound to YAML and window")
    observations = receipt.get("observations")
    if not isinstance(observations, list) or any(
        not isinstance(item, dict) or item.get("side") not in {"LONG", "SHORT"}
        for item in observations
    ):
        raise UnsafeArtifact("semantic observations are malformed")
    if receipt.get("count") != len(observations):
        raise UnsafeArtifact("semantic receipt count does not match observations")
    sides = sorted({item["side"] for item in observations})
    return {"count": len(observations), "sides": sides, "receipt": receipt}


class NautilusReproductionRunner:
    """Run each example through the canonical fresh Nautilus CLI."""

    def __init__(
        self,
        *,
        project_root: str | Path,
        staged_yaml: str | Path,
        strategy_name: str,
        output_root: str | Path,
        python: str | Path = sys.executable,
        run_process=None,
    ) -> None:
        self.project_root = Path(project_root).resolve()
        self.staged_yaml = Path(staged_yaml).resolve()
        self.strategy_name = strategy_name
        self.output_root = Path(output_root).resolve()
        self.python = str(python)
        self._run_process = run_process or subprocess.run
        self.yaml_sha256 = sha256_bytes(self.staged_yaml.read_bytes())

    def __call__(self, example: AcceptanceExample) -> ReproducedOutcome:
        verify_staged_yaml(self.staged_yaml, self.yaml_sha256)
        output = self.output_root / example.example_id
        completed = self._run_process(
            [
                self.python,
                str(self.project_root / "scripts" / "run_backtest_nautilus.py"),
                "--strategy",
                self.strategy_name,
                "--strategies-dir",
                str(self.staged_yaml.parent),
                "--from",
                example.window_from,
                "--to",
                example.window_to,
                "--output",
                str(output),
                "--yes",
            ],
            cwd=self.project_root,
            text=True,
            capture_output=True,
            check=False,
        )
        if completed.returncode != 0:
            raise UnsafeArtifact(
                f"fresh semantic reproduction failed: {completed.returncode}"
            )
        candidates = list(output.rglob("metrics.json"))
        if len(candidates) != 1:
            raise UnsafeArtifact(
                "fresh semantic reproduction produced no unique metrics receipt"
            )
        observed = read_signal_receipt(
            candidates[0],
            self.yaml_sha256,
            {"from": example.window_from, "to": example.window_to},
        )
        sides = observed["sides"]
        return ReproducedOutcome(
            example_id=example.example_id,
            actual="signal_emitted" if observed["count"] else "no_signal",
            side=sides[0].lower() if len(sides) == 1 else None,
            count=observed["count"],
        )
