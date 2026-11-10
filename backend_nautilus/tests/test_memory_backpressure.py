"""Spec: odd/tasks/cache-state-checkpoint.md — S4.

Memory backpressure runs BEFORE the next day's parquet is read: when
available RAM < --memory-pause-gib the builder waits (polling) until it is
>= --memory-resume-gib, printing one pause line and one resume line; if the
wait exceeds --memory-pause-max-s the chunk aborts with a clear error.
Defaults (0) disable the policy entirely.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT in sys.path:
    sys.path.remove(_PROJECT_ROOT)
sys.path.insert(0, _PROJECT_ROOT)

for _mod_name in list(sys.modules):
    if _mod_name == "scripts" or _mod_name.startswith("scripts."):
        del sys.modules[_mod_name]

from scripts.build_cache_nautilus import MemoryPauseExceeded, _wait_for_memory  # noqa: E402

GIB = 1024 ** 3


def _args(pause=6.0, resume=10.0, poll=15.0, max_s=3600.0) -> argparse.Namespace:
    return argparse.Namespace(
        memory_pause_gib=pause, memory_resume_gib=resume, memory_poll_s=poll, memory_pause_max_s=max_s,
    )


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.now += s


def test_disabled_by_default_never_probes(capsys) -> None:
    probed = []
    _wait_for_memory(argparse.Namespace(), "2026-03-10", probe=lambda: probed.append(1) or 99 * GIB)
    _wait_for_memory(_args(pause=0.0, resume=0.0), "2026-03-10", probe=lambda: probed.append(1) or 99 * GIB)
    assert probed == []
    assert capsys.readouterr().out == ""


def test_enough_memory_passes_silently(capsys) -> None:
    clock = _Clock()
    _wait_for_memory(_args(), "2026-03-10", probe=lambda: 12 * GIB, sleep=clock.sleep, monotonic=clock.monotonic)
    assert clock.sleeps == []
    assert capsys.readouterr().out == ""


def test_pause_then_resume_with_hysteresis(capsys) -> None:
    clock = _Clock()
    readings = iter([5 * GIB, 7 * GIB, 9 * GIB, 11 * GIB])  # below pause; between (still waiting); ok
    _wait_for_memory(_args(), "2026-03-11", probe=lambda: next(readings), sleep=clock.sleep, monotonic=clock.monotonic)
    assert clock.sleeps == [15.0, 15.0, 15.0], "waits until available >= resume threshold, not just >= pause"
    out = capsys.readouterr().out
    assert out == (
        "  [memory] PAUSED before 2026-03-11: available 5.00 GiB < pause 6.00 GiB "
        "(resume at >= 10.00 GiB, poll 15s, max 3600s)\n"
        "  [memory] RESUMED before 2026-03-11: available 11.00 GiB after 45s\n"
    )


def test_exceeding_max_wait_aborts_with_clear_error(capsys) -> None:
    clock = _Clock()
    with pytest.raises(MemoryPauseExceeded) as info:
        _wait_for_memory(_args(max_s=40.0), "2026-03-11", probe=lambda: 3 * GIB, sleep=clock.sleep, monotonic=clock.monotonic)
    assert str(info.value) == (
        "[2026-03-11] memory pause exceeded 40s: available 3.00 GiB still < resume 10.00 GiB "
        "— chunk aborted BEFORE loading the day; the last checkpoint on disk is complete."
    )
    assert clock.sleeps == [15.0, 15.0, 15.0]  # 45s elapsed > 40s max → abort at next check
    out = capsys.readouterr().out
    assert out.startswith("  [memory] PAUSED before 2026-03-11: available 3.00 GiB < pause 6.00 GiB")
    assert "RESUMED" not in out


def test_resume_below_pause_is_rejected_at_parse() -> None:
    from scripts.build_cache_nautilus import _validate_memory_args

    with pytest.raises(SystemExit):
        _validate_memory_args(_args(pause=8.0, resume=6.0))
    _validate_memory_args(_args(pause=8.0, resume=8.0))  # equal is allowed


nautilus_trader = pytest.importorskip("nautilus_trader")


def test_builder_probes_memory_before_reading_parquet(tmp_path: Path, monkeypatch) -> None:
    """The probe must run BEFORE pd.read_parquet for every replayed day."""
    import pandas as pd

    import scripts.build_cache_nautilus as cli
    from backend_nautilus.tests.test_state_checkpoint_roundtrip import _days, _write_synthetic_day

    data_dir = tmp_path / "data"
    chunk = _days("2026-03-10", 2)
    for i, (day, ms) in enumerate(chunk):
        _write_synthetic_day(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet", ms, seed=50 + i, ticks=150)
    events: list[str] = []
    real_read = pd.read_parquet
    monkeypatch.setattr(pd, "read_parquet", lambda *a, **k: (events.append("read"), real_read(*a, **k))[1])
    monkeypatch.setattr(cli, "_wait_for_memory", lambda args, day, **kw: events.append(f"probe:{day}"))
    args = argparse.Namespace(
        date_from=chunk[0][0], date_to=chunk[-1][0], strategy=None, symbol="btcusdt",
        data_dir=str(data_dir),
        strategies_dir=str(Path(_PROJECT_ROOT) / "backend" / "signals" / "strategies"),
        cache_dir=str(tmp_path / "cache"), chunk_days=2, warmup_days=1, workers=1, verbose=False,
        dry_run=False, force=False, imbalance_warmup_days=0, no_checkpoint=True,
    )
    result = cli._build_chunk(chunk, chunk[1][0], args)
    assert result.errors == []
    assert [e for e in events if e.startswith("probe") or e == "read"][:4] == [
        "probe:2026-03-10", "read", "probe:2026-03-11", "read",
    ]
