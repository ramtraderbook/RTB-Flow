"""Decision source validation: once, staleness, status, history consistency."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest


def _ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


NOW = _ms("2026-12-26T13:00:00Z")


def test_valid_decision_is_usable(tmp_path):
    from backend_nautilus.model_bot.decisions import read_decision_source, validate_decision
    from backend_nautilus.tests.model_bot.conftest import write_decision_source

    write_decision_source(tmp_path)
    check = validate_decision(read_decision_source(tmp_path), NOW)
    assert check["usable"] is True
    assert check["reason"] is None
    assert check["decision_ts_ms"] == _ms("2026-12-26T12:00:00Z")
    assert check["target_exposure"] == pytest.approx(0.25)


def test_staleness_60_minutes_inclusive_and_above_rejected(tmp_path):
    from backend_nautilus.model_bot.decisions import read_decision_source, validate_decision
    from backend_nautilus.tests.model_bot.conftest import write_decision_source

    # generated exactly 60 minutes after decision -> usable
    write_decision_source(
        tmp_path,
        decision_ts="2026-12-26T12:00:00Z",
        generated_at="2026-12-26T13:00:00Z",
    )
    assert validate_decision(read_decision_source(tmp_path), NOW)["usable"] is True

    # 60 minutes + 1 ms -> stale
    tmp2 = tmp_path / "stale"
    ts_plus = int(_ms("2026-12-26T13:00:00Z")) + 1
    generated = datetime.fromtimestamp(ts_plus / 1000, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%f"
    )[:-3] + "Z"
    write_decision_source(
        tmp2,
        decision_ts="2026-12-26T12:00:00Z",
        generated_at=generated,
    )
    check = validate_decision(read_decision_source(tmp2), NOW + 1000)
    assert check["usable"] is False
    assert check["reason"] == "stale_publication"


def test_held_status_and_future_decision_rejected(tmp_path):
    from backend_nautilus.model_bot.decisions import read_decision_source, validate_decision
    from backend_nautilus.tests.model_bot.conftest import write_decision_source

    write_decision_source(tmp_path / "held", decision_status="held_no_data")
    held = validate_decision(read_decision_source(tmp_path / "held"), NOW)
    assert held["usable"] is False
    assert held["reason"] == "status_not_applied"

    write_decision_source(
        tmp_path / "future",
        decision_ts="2026-12-26T13:10:00Z",
        generated_at="2026-12-26T13:12:00Z",
    )
    future = validate_decision(read_decision_source(tmp_path / "future"), NOW)
    assert future["usable"] is False
    assert future["reason"] == "future_decision"


def test_history_consistency_missing_mismatch_and_recalculated(tmp_path):
    from backend_nautilus.model_bot.decisions import read_decision_source, validate_decision
    from backend_nautilus.tests.model_bot.conftest import write_decision_source

    write_decision_source(tmp_path / "nohist", history=False)
    nohist = validate_decision(read_decision_source(tmp_path / "nohist"), NOW)
    assert nohist["usable"] is False
    assert nohist["reason"] == "history_missing"

    write_decision_source(
        tmp_path / "mismatch",
        extra_history={"target_exposure": 0.9},
    )
    mismatch = validate_decision(read_decision_source(tmp_path / "mismatch"), NOW)
    assert mismatch["usable"] is False
    assert mismatch["reason"] == "history_inconsistent"

    write_decision_source(
        tmp_path / "recalc",
        extra_history={"source": "recalculated"},
    )
    recalc = validate_decision(read_decision_source(tmp_path / "recalc"), NOW)
    assert recalc["usable"] is False
    assert recalc["reason"] == "recalculated_record"


def test_missing_corrupt_and_bad_target(tmp_path):
    from backend_nautilus.model_bot.decisions import read_decision_source, validate_decision
    from backend_nautilus.tests.model_bot.conftest import write_decision_source

    missing = validate_decision(read_decision_source(tmp_path / "nope"), NOW)
    assert missing["usable"] is False
    assert missing["reason"] in ("missing", "missing_score")

    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    (corrupt_dir / "score.json").write_text("{not json", encoding="utf-8")
    corrupt = validate_decision(read_decision_source(corrupt_dir), NOW)
    assert corrupt["usable"] is False
    assert corrupt["reason"] in ("error", "invalid_json")

    write_decision_source(tmp_path / "bad_target", target_exposure=1.5)
    bad = validate_decision(read_decision_source(tmp_path / "bad_target"), NOW)
    assert bad["usable"] is False
    assert bad["reason"] == "invalid_target"


def test_history_scan_records_decisions_between_offline_window(tmp_path):
    from backend_nautilus.model_bot.decisions import load_history_records, decisions_between

    path = tmp_path / "history.jsonl"
    rows = [
        {"decision_ts": "2026-12-26T00:00:00Z", "target_exposure": 0.1,
         "decision_status": "applied"},
        {"decision_ts": "2026-12-26T04:00:00Z", "target_exposure": 0.2,
         "decision_status": "applied"},
        {"decision_ts": "2026-12-26T08:00:00Z", "target_exposure": 0.3,
         "decision_status": "held_no_data"},
        "bad json",
    ]
    path.write_text("\n".join(json.dumps(r) if isinstance(r, dict) else r for r in rows) + "\n", encoding="utf-8")
    records = load_history_records(path)
    assert len(records) == 3
    found = decisions_between(records, _ms("2026-12-26T00:00:00Z"), _ms("2026-12-26T09:00:00Z"))
    assert [r["decision_ts"] for r in found] == [
        "2026-12-26T00:00:00Z", "2026-12-26T04:00:00Z", "2026-12-26T08:00:00Z",
    ]
