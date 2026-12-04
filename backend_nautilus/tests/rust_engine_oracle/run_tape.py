"""Run one synthetic tape through the canonical cache builder."""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from backend_nautilus.tests.rust_engine_oracle.golden_format import compare_golden, to_v2
from backend_nautilus.tests.rust_engine_oracle.recorder import Recorder
from backend_nautilus.tests.rust_engine_oracle.tapes import CASES, generate_tape


def run(case, *, joint=False):
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER
    import backend_nautilus.backtest.engine_runner as runner
    import backend_nautilus.backtest.state_checkpoint as checkpoint
    from scripts import build_cache_nautilus as builder

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        days = generate_tape(root / "input", case)
        recorder = Recorder(joint=joint)
        original_build = runner.build_raw_actors_and_strategy
        original_restore = checkpoint.restore_state
        old_argv = sys.argv
        def build(*args, **kwargs):
            actors, strategy = original_build(*args, **kwargs)
            if [runner._canonical_actor_name(actor) for actor in actors] != list(FULL_ACTOR_ORDER):
                raise RuntimeError("actual actor plan is not the full canonical plan")
            recorder.instrument_actors(actors)
            return actors, strategy
        def restore(*args, **kwargs):
            with recorder.callback("restore", "restore", 0):
                return original_restore(*args, **kwargs)
        try:
            recorder.install_registry()
            runner.build_raw_actors_and_strategy = build
            checkpoint.restore_state = restore
            sys.argv = ["build_cache_nautilus.py", "--from", days[0], "--to", days[-1],
                        "--data-dir", str(root / "input"), "--cache-dir", str(root / "cache"),
                        "--workers", "1", "--chunk-days", str(len(days)), "--warmup-days", "0", "--no-checkpoint"]
            builder.main()
            result = {"case": case, "days": days, "actors": recorder.results(FULL_ACTOR_ORDER),
                      "coverage": recorder.coverage(FULL_ACTOR_ORDER), "global_registry": recorder.global_results()}
            if joint:
                result["joint"] = recorder.joint_results()
            return result
        finally:
            sys.argv = old_argv
            runner.build_raw_actors_and_strategy = original_build
            checkpoint.restore_state = original_restore
            recorder.close()


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or sys.argv[1] not in CASES or (len(sys.argv) == 3 and sys.argv[2] != "--check"):
        raise SystemExit("usage: run_tape.py {" + ",".join(CASES) + "} [--check]")
    case = sys.argv[1]
    check = len(sys.argv) == 3
    result = run(case)
    target = ROOT / "backend_nautilus" / "tests" / "rust_engine_oracle" / "golden" / f"tape_{case}.json"
    if check:
        expected = json.loads(target.read_text(encoding="utf-8"))
        error = compare_golden(result, expected)
        if error:
            raise SystemExit(f"oracle differs for {case}: {error}")
        print(f"matched {target}")
    else:
        if target.exists():
            raise SystemExit(f"refusing to overwrite {target}")
        target.write_text(json.dumps(to_v2(result), indent=2) + "\n", encoding="utf-8")
        print(f"wrote {target}")
