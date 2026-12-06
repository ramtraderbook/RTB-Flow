"""Convert full oracle recordings and compare compact v2 golden files."""
import json
import sys
from pathlib import Path

INTERVAL = 1_000_000
FULL_INTERVAL = 10_000


def to_v2(recording):
    if recording.get("format_version") is not None:
        raise ValueError("expected a full, unversioned recording")
    result = {key: value for key, value in recording.items() if key != "actors"}
    result["format_version"] = 2
    result["actors"] = {}
    for name, actor in recording["actors"].items():
        checkpoints = actor["checkpoints"]
        expected = list(range(FULL_INTERVAL, actor["writes"] + 1, FULL_INTERVAL))
        if [item["write"] for item in checkpoints] != expected:
            raise ValueError(f"incomplete full checkpoints for {name}")
        result["actors"][name] = {**actor, "checkpoints": [
            item for item in checkpoints if item["write"] % INTERVAL == 0
        ]}
    return result


def compare_golden(actual, expected):
    """Return a diagnostic or None; coverage is required when the golden has it."""
    if expected.get("format_version") != 2:
        return "unsupported golden format (expected v2)"
    actual = to_v2(actual)
    if "global_registry" in actual and "global_registry" not in expected:
        return "golden lacks global_registry; re-record with Python reference"
    for key in expected.keys() - {"actors"}:
        if actual.get(key) != expected[key]:
            return f"oracle metadata differs: {key}"
    if actual["actors"].keys() != expected["actors"].keys():
        return "oracle actor set differs"
    for name, reference in expected["actors"].items():
        observed = actual["actors"][name]
        if observed == reference:
            continue
        left = {item["write"]: item["sha256"] for item in reference["checkpoints"]}
        right = {item["write"]: item["sha256"] for item in observed["checkpoints"]}
        first = next((point for point in sorted(left.keys() | right.keys())
                      if left.get(point) != right.get(point)), None)
        if first is None:
            last_shared = max((point for point in left.keys() & right.keys()
                               if left[point] == right[point]), default=0)
            start = last_shared + 1
            end = max(reference["writes"], observed["writes"], start)
        else:
            start, end = first - INTERVAL + 1, first
        return (f"oracle differs for {name}; first differing 1M window {start}-{end}; "
                "rerun record_oracle.py with full checkpoints to localize within "
                "results/rust_engine/golden_full/")
    return None


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: golden_format.py FULL.json GOLDEN.json")
    source, target = map(Path, sys.argv[1:])
    converted = to_v2(json.loads(source.read_text(encoding="utf-8")))
    target.write_text(json.dumps(converted, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
