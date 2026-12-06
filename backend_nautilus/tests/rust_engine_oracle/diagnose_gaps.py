"""Measure pending expiry and bar dispatch on real or synthetic input."""
import collections
import json
import logging
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from backend_nautilus.tests.rust_engine_oracle.tapes import generate_tape


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.expired = []
        self.current = None

    def emit(self, record):
        if record.funcName != "_expire_pending":
            return
        match = re.search(r"Trade ts (\d+) .* \[(\w+)\] \((\d+)-(\d+)\)", record.getMessage())
        if match:
            self.expired.append({"trade": int(match[1]), "tf": match[2],
                                 "active_start": int(match[3]), "active_end": int(match[4]),
                                 "expiry_dispatch": self.current, "logger": record.name})


def main():
    from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor, _bar_type_to_tf
    from scripts import build_cache_nautilus as builder

    mode = sys.argv[1] if len(sys.argv) > 1 else "gaps"
    if mode not in ("gaps", "real"):
        raise SystemExit("usage: diagnose_gaps.py [gaps|real]")
    logger = logging.getLogger("backend_nautilus.indicators.orderflow.footprint")
    capture = Capture()
    logger.addHandler(capture)
    previous_level = logger.level
    logger.setLevel(logging.ERROR)
    original = FootprintActor.on_bar
    dispatches = []
    def on_bar(actor, bar):
        event = {"tf": _bar_type_to_tf(bar.bar_type), "bar_ts": int(bar.ts_event // 1_000_000),
                 "dispatch_ts": int(actor.clock.timestamp_ns() // 1_000_000)}
        dispatches.append(event)
        previous = capture.current
        capture.current = event
        try:
            return original(actor, bar)
        finally:
            capture.current = previous
    FootprintActor.on_bar = on_bar
    old_argv = sys.argv
    try:
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            if mode == "real":
                data = ROOT / "results" / "rust_engine" / "pilot_input"
                days = ["2026-08-01"]
            else:
                data = temp / "input"
                days = generate_tape(data, "gaps")
            sys.argv = ["build_cache_nautilus.py", "--from", days[0], "--to", days[-1],
                        "--data-dir", str(data), "--cache-dir", str(temp / "cache"),
                        "--workers", "1", "--chunk-days", "1", "--warmup-days", "0", "--no-checkpoint"]
            builder.main()
    finally:
        sys.argv = old_argv
        FootprintActor.on_bar = original
        logger.removeHandler(capture)
        logger.setLevel(previous_level)
    duration = {"5m": 300000, "15m": 900000, "1h": 3600000, "4h": 14400000, "1D": 86400000}
    first = []
    for item in capture.expired[:3]:
        span = duration[item["tf"]]
        start = item["trade"] // span * span
        closing = start + span
        matches = [event for event in dispatches if event["tf"] == item["tf"] and event["bar_ts"] == closing]
        first.append(item | {"covering_period_start": start, "covering_period_end": closing,
                             "covering_bar_dispatch": matches[0] if matches else None})
    counts = collections.Counter(item["tf"] for item in capture.expired)
    print("DIAGNOSTIC " + json.dumps({"mode": mode, "counts": dict(counts), "first": first}))


if __name__ == "__main__":
    main()
