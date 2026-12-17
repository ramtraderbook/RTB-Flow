"""Read the CryptoHFTData converter's per-day gap declarations (L21)."""

from bisect import bisect_left, bisect_right
from datetime import date
import json
from pathlib import Path

_DAY_MS = 86_400_000
_EPOCH_DAY = date(1970, 1, 1)


class DeclaredDepthCuts:
    """Index open gaps and cold-start floors, independently of Parquet lookback."""

    def __init__(self, base_dir: str, days: list[str], checkpoints: list[int]) -> None:
        intervals: list[tuple[int, int]] = []
        self._cold: list[int] = []
        report_dir = Path(base_dir) / "reports"
        for day in days:
            path = report_dir / day / "_done.json"
            try:
                with path.open(encoding="utf-8") as file:
                    report = json.load(file)
            except FileNotFoundError:
                continue  # Native recordings have no conversion report.
            except (OSError, ValueError) as exc:
                raise ValueError(f"Invalid depth L2 report {path}: {exc}") from exc
            midnight = (date.fromisoformat(day) - _EPOCH_DAY).days * _DAY_MS
            try:
                spans, cold = _read_intervals(report, day, midnight)
            except ValueError as exc:
                raise ValueError(f"Invalid depth L2 report {path}: {exc}") from exc
            intervals.extend(spans)
            if cold:
                self._cold.append(midnight)

        merged: list[tuple[int, int]] = []
        for start, end in sorted(intervals):
            if merged and start < merged[-1][1]:
                left, right = merged[-1]
                merged[-1] = (left, max(right, end))
            else:
                merged.append((start, end))

        # Open endpoints: first unavailable millisecond is start + 1. A
        # same-ms reseed is still a reference cut, even with no gap interior.
        self._starts = [start + (start != end) for start, end in merged]
        self._ends = [end for _, end in merged]
        boundaries = set(self._starts)
        boundaries.update(ts for ts in self._cold if not self.gap_at(ts, ts))
        for end in self._ends:
            index = bisect_left(checkpoints, end)
            if index < len(checkpoints):
                restart = checkpoints[index]
                if not self.gap_at(restart, restart):
                    boundaries.add(restart)
        self._boundaries = sorted(boundaries)

    def __bool__(self) -> bool:
        return bool(self._starts or self._cold)

    def cold_at(self, ts: int, checkpoint_ts: int) -> bool:
        """A refused carry makes the prior day's checkpoint ineligible."""
        index = bisect_right(self._cold, ts) - 1
        return index >= 0 and checkpoint_ts < self._cold[index]

    def gap_at(self, ts: int, checkpoint_ts: int) -> bool:
        index = bisect_right(self._starts, ts) - 1
        if index < 0:
            return False
        end = self._ends[index]
        # Inside the declaration no book is valid, including a midnight
        # carry. Beyond it, do not replay diffs on a pre-cut checkpoint.
        return ts < end or 0 <= checkpoint_ts < end

    def crosses_boundary(self, start: int, end: int) -> bool:
        index = bisect_right(self._boundaries, start)
        return index < len(self._boundaries) and self._boundaries[index] <= end


def _read_intervals(report: object, day: str, midnight: int) -> tuple[list[tuple[int, int]], bool]:
    if not isinstance(report, dict) or report.get("day") != day or not isinstance(report.get("gaps"), list):
        raise ValueError("expected a matching day and a gaps list")
    seed = report.get("seed_source")
    if "seed_source" in report and seed not in ("none", "prev_day_snapshot"):
        raise ValueError("invalid seed_source")

    spans: list[tuple[int, int]] = []
    aliases: list[tuple[int, int]] = []
    day_end = midnight + _DAY_MS
    for gap in report["gaps"]:
        if (not isinstance(gap, dict) or gap.get("day") != day
                or not isinstance(gap.get("reason"), str) or not gap["reason"]
                or type(gap.get("start")) is not int or "end" not in gap):
            raise ValueError("invalid gap entry")
        start, end = gap["start"], gap["end"]
        # Null describes no restart in the reporting day, not a veto on
        # independent snapshots in subsequent days. The cut still applies
        # at/after midnight to any old checkpoint in lookback.
        end = day_end if end is None else end
        if type(end) is not int or not midnight - _DAY_MS <= start <= end <= day_end:
            raise ValueError("invalid gap endpoints")
        part = gap.get("seam_part")
        if part == "audit_transition":
            source_start = gap.get("source_start")
            if (start != midnight or gap.get("seam_ts") != midnight
                    or type(source_start) is not int or source_start >= start):
                raise ValueError("invalid audit transition")
            aliases.append((source_start, end))
        elif part in (None, "previous_day"):
            spans.append((start, end))
        else:
            raise ValueError("invalid gap seam_part")
    if any(alias not in spans for alias in aliases):
        raise ValueError("audit transition without its ordinary gap")
    return spans, seed == "none"
