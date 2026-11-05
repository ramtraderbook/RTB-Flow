"""El benchmark de memoria debe avanzar el reloj real del detector."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

@pytest.mark.skipif(sys.platform != "win32", reason="Profiler uses native Windows RSS counters")
def test_stacking_profile_uses_event_milliseconds_and_prunes(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "stacking_profile_probe", root / "scripts/profile_aggregator_stacking.py"
    )
    profile = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(profile)
    monkeypatch.setattr(profile, "TMP_DIR", tmp_path)
    monkeypatch.setattr(profile, "rss_mb", lambda: 0.0)
    timestamps = []
    original_change = profile.BookChange

    def observed_change(**kwargs):
        timestamps.append(kwargs["timestamp"])
        return original_change(**kwargs)

    monkeypatch.setattr(profile, "BookChange", observed_change)
    result = profile.benchmark_c(
        sim_hours=0.1, updates_per_sec=1, levels_per_update=2, max_wall_seconds=30
    )
    assert timestamps == [
        profile.DAY_START_MS + update * 1000
        for update in range(360) for _ in range(2)
    ]
    assert result["truncated_at_updates"] is None
    assert result["total_updates_planned"] == 360
    # La poda cada60s mantiene como máximo120s de keys, no todo el recorrido.
    assert result["rows"][-1]["exec_ts_keys"] < 120
    assert (tmp_path / "profile_h3_stacking.csv").is_file()
