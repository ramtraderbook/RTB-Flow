"""Portable checks for the B12 engineering fixture. Never reads or writes repo data."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
_GENERATOR = ROOT / "backend_nautilus" / "tests" / "fixtures" / "campaign_engineering" / "generate_fixture.py"


def _generator():
    spec = importlib.util.spec_from_file_location("campaign_engineering_generate_fixture", _GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_synthetic(root: Path, fixture) -> None:
    start = datetime.fromisoformat(fixture.WINDOW_START).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(fixture.WINDOW_END).replace(tzinfo=timezone.utc)
    day = start
    index = 0
    while day <= end:
        rows = []
        for minute in range(24 * 60):
            moment = day + timedelta(minutes=minute)
            price = 50000 if index == 0 else 50000 + index * 2000 + minute
            high = low = float(price)
            if index != 0 and minute in (5, 6 * 60 + 5, 12 * 60 + 5, 18 * 60 + 5):
                entry = float(50000 + index * 2000 + minute - 1)
                if minute != 12 * 60 + 5:
                    high = entry * (1 + (fixture.TP_PCT + 0.2) / 100)
                    low = entry * 0.999
                else:
                    high = entry * 1.001
                    low = entry * (1 - (fixture.SL_PCT + 0.1) / 100)
            rows.append({
                "open_time": int(moment.timestamp() * 1000),
                "high": high,
                "low": low,
                "close": float(price),
            })
        out = root / "data" / "btcusdt" / "klines_1m" / f"{day.date().isoformat()}.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_parquet(out, index=False)
        day += timedelta(days=1)
        index += 1


def test_examples_use_official_utc_day_windows():
    from backend_nautilus.campaign.semantic_inputs import load_semantic_inputs

    fixture = _generator()
    stamp = int(datetime(2026, 7, 26, 12, 5, tzinfo=timezone.utc).timestamp() * 1000)
    picks = [("2026-07-26", stamp, 64000.0, "win", stamp + 300000)]
    digest = hashlib.sha256(b"fixture").hexdigest()
    raw = fixture._examples(picks, digest)

    class ISOnlyStore:
        def assert_window_is_in_sample(self, *, campaign_id, window_from, window_to):
            assert campaign_id == "fixture"
            assert fixture.WINDOW_START <= window_from <= window_to <= fixture.WINDOW_END

    inputs = load_semantic_inputs(ISOnlyStore(), campaign_id="fixture", path="examples.json",
                                  expected_yaml_sha256=digest, read_bytes=lambda _: raw)
    assert [(w.example_id, w.date_from, w.date_to) for w in inputs.day_windows] == [
        ("smoke-signal-day", "2026-07-26", "2026-07-26"),
        ("smoke-no-signal-gap", "2026-07-25", "2026-07-25"),
    ]
    examples = json.loads(raw)["examples"]
    assert [e["expectation"] for e in examples] == ["signal_emitted", "no_signal"]
    assert examples[0]["side"] == "long"


def test_fixture_contract_stays_inside_temp(tmp_path):
    fixture = _generator()
    _write_synthetic(tmp_path, fixture)
    summary = fixture.generate(tmp_path)
    yaml_path = Path(summary["yaml"]).resolve()
    assert yaml_path.is_relative_to(tmp_path.resolve())
    assert not yaml_path.is_relative_to((ROOT / "results").resolve())
    checked = fixture.check_fixture(tmp_path)
    assert checked["take_profit_pct"] > checked["cost"]["clearance_pct"]
    assert checked["axis_values"] == [-3, -2, -1]
    assert all(ratio >= threshold for ratio in (0.0, 1.0) for threshold in checked["axis_values"])
    assert "count_min" not in checked["examples"][0]
    assert "count_max" not in checked["examples"][0]
    assert checked["min_fold_count"] >= 10
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert fixture.generate(tmp_path) == summary
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


def test_generate_preserves_previous_input_bytes(tmp_path):
    fixture = _generator()
    _write_synthetic(tmp_path, fixture)
    inputs = tmp_path / fixture.INPUTS_RELATIVE
    inputs.mkdir(parents=True)
    previous = b"previous-fixture\n"
    (inputs / f"{fixture.NAME}.yaml").write_bytes(previous)
    fixture.generate(tmp_path)
    saved = list((tmp_path / "results" / "b12-engineering" / "revisions").glob(f"*/{fixture.NAME}.yaml"))
    assert [item.read_bytes() for item in saved] == [previous]
