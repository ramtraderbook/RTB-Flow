"""Compare a continuous weekend build with a genuinely resumed four-day chunk."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from backend_nautilus.tests.rust_engine_oracle.recorder import Recorder, canonical
from backend_nautilus.tests.rust_engine_oracle.tapes import generate_tape


class DayRecorder(Recorder):
    def __init__(self):
        super().__init__()
        self.day = None
        self.daily = {}

    def write(self, channel, key, value):
        super().write(channel, key, value)
        actor, kind, timestamp = self.active
        bucket = "restore" if actor == "restore" else self.day or "outside_replay"
        payload = json.dumps([timestamp, kind, channel, canonical(key), canonical(value)], ensure_ascii=True, separators=(",", ":"))
        self.daily.setdefault(bucket, {}).setdefault(actor, []).append([key, payload])


class Interrupted(BaseException):
    pass


def worker(root, mode):
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER
    import backend_nautilus.backtest.engine_runner as runner
    import backend_nautilus.backtest.state_checkpoint as checkpoint
    from scripts import build_cache_nautilus as builder

    days = ["2026-03-06", "2026-03-07", "2026-03-08", "2026-03-09"]
    recorder = DayRecorder()
    original_build = runner.build_raw_actors_and_strategy
    original_restore = checkpoint.restore_state
    original_write = checkpoint.write_checkpoint
    original_replay = builder.replay_one_day
    replayed = []
    snapshots = {}
    restored_funding = {}

    def build(*args, **kwargs):
        actors, strategy = original_build(*args, **kwargs)
        if [runner._canonical_actor_name(actor) for actor in actors] != list(FULL_ACTOR_ORDER):
            raise RuntimeError("actual actor plan is not the full canonical plan")
        recorder.instrument_actors(actors)
        return actors, strategy

    def restore(*args, **kwargs):
        with recorder.callback("restore", "restore", 0):
            result = original_restore(*args, **kwargs)
        store = args[2]._store
        key = "funding_rate_current"
        restored_funding.update({"present": key in store, "value": canonical(store[key]) if key in store else "<missing>"})
        return result

    def replay(*args, **kwargs):
        end = kwargs["window_end_ms"]
        recorder.day = datetime.fromtimestamp((end - 1) / 1000, tz=timezone.utc).date().isoformat()
        replayed.append(recorder.day)
        try:
            outcome = original_replay(*args, **kwargs)
            snapshots[recorder.day] = [canonical(snapshot) for snapshot in kwargs["snapper"].snapshots]
            return outcome
        finally:
            recorder.day = None

    def write(*args, **kwargs):
        original_write(*args, **kwargs)
        if mode == "interrupt" and kwargs["next_day_index"] == 2:
            raise Interrupted()

    recorder.install_registry()
    runner.build_raw_actors_and_strategy = build
    checkpoint.restore_state = restore
    checkpoint.write_checkpoint = write
    builder.replay_one_day = replay
    sys.argv = ["build_cache_nautilus.py", "--from", days[0], "--to", days[-1],
                "--data-dir", str(root / "input"), "--cache-dir", str(root / ("reference" if mode == "continuous" else "split")),
                "--checkpoint-dir", str(root / "checkpoints"), "--workers", "1", "--chunk-days", "4", "--warmup-days", "0"]
    if mode == "continuous":
        sys.argv.append("--no-checkpoint")
    try:
        try:
            builder.main()
        except Interrupted:
            if mode != "interrupt":
                raise
        else:
            if mode == "interrupt":
                raise RuntimeError("checkpoint interruption did not occur")
        if mode == "interrupt" and replayed != days[:2]:
            raise RuntimeError(f"incorrect interrupted days: {replayed}")
        if mode == "resume" and (replayed != days[2:] or "restore" not in recorder.daily):
            raise RuntimeError(f"resume not proven: days={replayed}, buckets={list(recorder.daily)}")
        (root / f"{mode}.json").write_text(json.dumps({"daily": recorder.daily, "replayed": replayed, "snapshots": snapshots, "restored_funding": restored_funding}), encoding="utf-8")
    finally:
        runner.build_raw_actors_and_strategy = original_build
        checkpoint.restore_state = original_restore
        checkpoint.write_checkpoint = original_write
        builder.replay_one_day = original_replay
        recorder.close()


def digest(entries):
    result = bytes(32)
    for _, payload in entries:
        raw = payload.encode("utf-8")
        result = hashlib.sha256(result + len(raw).to_bytes(8, "big") + raw).digest()
    return result.hex()


def compare_records(continuous, resumed, days, actors):
    report = {"actors": {}, "snapshots": {}}
    for day in days:
        left = continuous["daily"].get(day, {})
        right = resumed["daily"].get(day, {})
        report["actors"][day] = {}
        for actor in sorted(set(actors) | set(left) | set(right)):
            a, b = left.get(actor, []), right.get(actor, [])
            result = {"status": "EQUAL" if digest(a) == digest(b) and len(a) == len(b) else "DIFFERENT", "continuous_count": len(a), "resumed_count": len(b)}
            if result["status"] == "DIFFERENT":
                for i in range(max(len(a), len(b))):
                    if i >= len(a) or i >= len(b) or a[i] != b[i]:
                        x = json.loads(a[i][1]) if i < len(a) else None
                        y = json.loads(b[i][1]) if i < len(b) else None
                        result["first"] = {"index": i, "key": (a[i] if i < len(a) else b[i])[0], "continuous": x[4] if x else "<missing>", "resumed": y[4] if y else "<missing>"}
                        break
            report["actors"][day][actor] = result
        a, b = continuous["snapshots"].get(day, []), resumed["snapshots"].get(day, [])
        mismatches = [i for i in range(max(len(a), len(b))) if i >= len(a) or i >= len(b) or a[i] != b[i]]
        report["snapshots"][day] = {"continuous_count": len(a), "resumed_count": len(b), "different": len(mismatches), "indices": mismatches}
    return report


def compare(root):
    days = generate_tape(root / "input", "weekend")
    for mode in ("continuous", "interrupt", "resume"):
        proc = subprocess.run([sys.executable, "-B", str(Path(__file__)), "--worker", str(root), mode], capture_output=True, text=True, timeout=240)
        if proc.returncode:
            raise RuntimeError(f"{mode} failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
        if mode == "resume" and "[checkpoint] RESUME" not in proc.stdout:
            raise RuntimeError(f"resume log missing:\n{proc.stdout}\n{proc.stderr}")
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER
    continuous = json.loads((root / "continuous.json").read_text(encoding="utf-8"))
    resumed = json.loads((root / "resume.json").read_text(encoding="utf-8"))
    report = compare_records(continuous, resumed, days[2:], FULL_ACTOR_ORDER)
    report["restored_funding"] = resumed["restored_funding"]
    print(json.dumps(report, sort_keys=True))
    return int(any(item["status"] != "EQUAL" for day in report["actors"].values() for item in day.values()) or any(item["different"] for item in report["snapshots"].values()))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        worker(Path(sys.argv[2]), sys.argv[3])
    else:
        with tempfile.TemporaryDirectory() as temp:
            sys.exit(compare(Path(temp)))
