#!/usr/bin/env python3
"""Record one cold full-plan cache-build day into a compact oracle JSON."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage: record_oracle.py YYYY-MM-DD OUT.json")
    day, output_name = sys.argv[1:]
    output = Path(output_name).resolve()
    root = (ROOT / "results" / "rust_engine").resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    if not output.is_relative_to(root) and not output.is_relative_to(temp_root):
        raise SystemExit("output must be under results/rust_engine or the system temp directory")
    if output.exists():
        raise SystemExit("output already exists")
    index = 0
    scratch_root = output.parent if output.is_relative_to(temp_root) else root
    scratch = scratch_root / (output.stem + "_cache")
    while scratch.exists():
        index += 1
        scratch = scratch_root / (output.stem + f"_cache_{index}")
    from backend_nautilus.tests.rust_engine_oracle.recorder import Recorder
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER
    import backend_nautilus.backtest.engine_runner as runner
    import backend_nautilus.backtest.state_checkpoint as checkpoint
    from scripts import build_cache_nautilus as builder

    recorder = Recorder()
    recorder.install_registry()
    original_build = runner.build_raw_actors_and_strategy
    def build(*args, **kwargs):
        actors, strategy = original_build(*args, **kwargs)
        if [runner._canonical_actor_name(a) for a in actors] != list(FULL_ACTOR_ORDER):
            raise RuntimeError("actual actor plan is not the full canonical plan")
        recorder.instrument_actors(actors)
        return actors, strategy
    runner.build_raw_actors_and_strategy = build
    original_restore = checkpoint.restore_state
    def restore(*args, **kwargs):
        with recorder.callback("restore", "restore", 0):
            return original_restore(*args, **kwargs)
    checkpoint.restore_state = restore
    sys.argv = ["build_cache_nautilus.py", "--from", day, "--to", day,
                "--data-dir", str(root / "pilot_input"), "--cache-dir", str(scratch),
                "--workers", "1", "--chunk-days", "1", "--warmup-days", "0", "--no-checkpoint"]
    try:
        builder.main()
        payload = {"day": day, "actors": recorder.results(FULL_ACTOR_ORDER),
                   "coverage": recorder.coverage(FULL_ACTOR_ORDER),
                   "global_registry": recorder.global_results()}
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    finally:
        runner.build_raw_actors_and_strategy = original_build
        checkpoint.restore_state = original_restore
        recorder.close()


if __name__ == "__main__":
    main()
