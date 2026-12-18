from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from backend_nautilus.campaign.authoring import (
    AcceptanceExample, AcceptanceExamplesFile, ReproducedOutcome,
)
from backend_nautilus.campaign.errors import AcceptanceExamplesInvalid
from backend_nautilus.campaign.maker_replay import maker_replay_argv
from backend_nautilus.campaign.semantic_inputs import (
    ReplayDayWindow, SemanticInputs, _replay_day_window,
)

from .bridge import read_verified_staged_yaml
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


def _bind_day_windows(
    inputs: SemanticInputs, yaml_sha256: str,
) -> dict[str, tuple[AcceptanceExample, ReplayDayWindow]]:
    """Liga el plan completo a sus ejemplos y YAML, sin conceder autoridad."""
    if not isinstance(inputs, SemanticInputs) or not isinstance(inputs.examples_file, AcceptanceExamplesFile):
        raise UnsafeArtifact("prepared semantic inputs are malformed")
    bound_sha = inputs.examples_file.strategy_yaml_sha256
    # JD-A-107: examples authored for the base version are valid for an optimized
    # winner only through the lineage proven by load_semantic_inputs (promotion audit).
    lineage_ok = (getattr(inputs, 'examples_bound_to', None) == 'base'
                  and getattr(inputs, 'promoted_from', None) == bound_sha
                  and getattr(inputs, 'promoted_to', None) == yaml_sha256)
    if bound_sha != yaml_sha256 and not lineage_ok:
        raise UnsafeArtifact("prepared semantic inputs are not bound to YAML")
    examples, windows = inputs.examples_file.examples, inputs.day_windows
    if not isinstance(examples, tuple) or not isinstance(windows, tuple) or not examples or len(examples) != len(windows):
        raise UnsafeArtifact("prepared semantic inputs have inconsistent example windows")
    bound = {}
    for example, window in zip(examples, windows):
        if (not isinstance(example, AcceptanceExample)
                or not isinstance(example.example_id, str) or not example.example_id.strip()
                or not isinstance(window, ReplayDayWindow) or example.example_id in bound):
            raise UnsafeArtifact("prepared semantic inputs have inconsistent example windows")
        try:
            expected = _replay_day_window(example, path="prepared semantic inputs")
        except AcceptanceExamplesInvalid as exc:
            raise UnsafeArtifact("prepared semantic inputs contain invalid day windows") from exc
        if window != expected:
            raise UnsafeArtifact("prepared semantic inputs have inconsistent example windows")
        bound[example.example_id] = (example, window)
    return bound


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
        semantic_inputs: SemanticInputs | None = None,
    ) -> None:
        self.project_root = Path(project_root).resolve()
        self.staged_yaml = Path(staged_yaml).resolve()
        self.strategy_name = strategy_name
        self.output_root = Path(output_root).resolve()
        self.python = str(python)
        self._run_process = run_process or subprocess.run
        self.yaml_sha256 = sha256_bytes(self.staged_yaml.read_bytes())
        self._day_windows = (
            _bind_day_windows(semantic_inputs, self.yaml_sha256)
            if semantic_inputs is not None else None
        )

    def __call__(self, example: AcceptanceExample) -> ReproducedOutcome:
        yaml_bytes = read_verified_staged_yaml(self.staged_yaml, self.yaml_sha256)
        window_from, window_to = example.window_from, example.window_to
        if self._day_windows is None:
            output = self.output_root / example.example_id
        else:
            if not isinstance(example.example_id, str):
                raise UnsafeArtifact("example does not match prepared semantic inputs")
            bound = self._day_windows.get(example.example_id)
            if bound is None or example != bound[0]:
                raise UnsafeArtifact("example does not match prepared semantic inputs")
            window_from, window_to = bound[1].date_from, bound[1].date_to
            self.output_root.mkdir(parents=True, exist_ok=True)
            output = Path(tempfile.mkdtemp(prefix="semantic-", dir=self.output_root))
        completed = self._run_process(
            [
                self.python,
                str(self.project_root / "scripts" / "run_backtest_nautilus.py"),
                "--strategy",
                self.strategy_name,
                "--strategies-dir",
                str(self.staged_yaml.parent),
                "--from",
                window_from,
                "--to",
                window_to,
                *maker_replay_argv(yaml_bytes),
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
            {"from": window_from, "to": window_to},
        )
        sides = observed["sides"]
        return ReproducedOutcome(
            example_id=example.example_id,
            actual="signal_emitted" if observed["count"] else "no_signal",
            side=sides[0].lower() if len(sides) == 1 else None,
            count=observed["count"],
        )
