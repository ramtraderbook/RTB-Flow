"""Barrera de no-promocion para la base descartable de ingenieria B12."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests._campaign_engineering_db import (
    ENGINEERING_LOGIC_LABEL,
    EngineeringDbRefused,
    engineering_campaign_id,
    engineering_candidate_id,
    expected_guard_definitions,
    label_engineering_brief,
    paper_and_later_states,
    provision_engineering_database,
    verify_engineering_guards,
)

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run_campaign.py"
_YAML = b"# exact\r\nname: engfix\r\nparameters: {}\r\n"
_RAW_BRIEF = {
    "symbol": "BTCUSDT", "timeframe": "5m", "directions": "both", "reference_capital": 1000,
    "sizing": {}, "execution": {}, "is_from": "2026-01-01", "is_to": "2026-02-01",
    "oos_from": "2026-02-02", "oos_to": "2026-03-01", "parameters": {}, "logic": "fade the wall",
}

_TABLES = (
    "campaigns", "campaign_candidates", "campaign_transitions",
    "campaign_gate_results", "campaign_events", "campaign_wfo_policy_seals",
)


def _root(tmp_path):
    root = tmp_path / "iso"
    root.mkdir()
    return root


def _dest(root, name="fixture.db"):
    return root / "results" / "b12-engineering" / "db" / name


def _counts(path):
    conn = sqlite3.connect(path)
    try:
        return {name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in _TABLES}
    finally:
        conn.close()


def _rows(path, table):
    conn = sqlite3.connect(path)
    try:
        return [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]
    finally:
        conn.close()


def _brief():
    return label_engineering_brief('{"symbol":"BTCUSDT","logic":"fade the wall"}')


def _create(store, suffix="walk"):
    store.create_campaign(
        campaign_id=engineering_campaign_id(suffix), candidate_id=engineering_candidate_id(suffix),
        created_at_ms=1, symbol="BTCUSDT", brief_json=_brief(), is_from="2026-01-01",
        is_to="2026-04-30", oos_from="2026-05-01", oos_to="2026-05-31",
    )


def _link(link, target):
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except OSError:
        pass
    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True,
    )
    if completed.returncode != 0:
        pytest.fail(completed.stderr or completed.stdout or "link creation failed")


def test_provision_refuses_existing_escape_and_outside_link(tmp_path):
    root = _root(tmp_path)
    other = tmp_path / "rtbflow.db"
    other.write_bytes(b"prod")
    dest = _dest(root)
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"keep")
    with pytest.raises(EngineeringDbRefused, match="existing destination"):
        provision_engineering_database(dest, isolated_root=root)
    assert dest.read_bytes() == b"keep"
    assert other.read_bytes() == b"prod"
    escaped = dest.parent / ".." / ".." / ".." / ".." / "outside.db"
    with pytest.raises(EngineeringDbRefused):
        provision_engineering_database(escaped, isolated_root=root)
    assert not (tmp_path / "outside.db").exists()
    linked_root = tmp_path / "linked" / "iso"
    linked_root.mkdir(parents=True)
    outside = tmp_path / "outside-dir"
    outside.mkdir()
    _link(_dest(linked_root).parent, outside)
    with pytest.raises(EngineeringDbRefused, match="link or junction"):
        provision_engineering_database(_dest(linked_root), isolated_root=linked_root)
    assert list(outside.iterdir()) == []
    assert other.read_bytes() == b"prod"


def test_labels_rejected_without_persisting_and_ordinary_path_matches(tmp_path):
    root = _root(tmp_path)
    guarded = provision_engineering_database(_dest(root), isolated_root=root)
    plain = tmp_path / "ordinary.db"
    with CampaignStore(str(plain)) as store:
        store.ensure_schema()
        _create(store, "plain")
        store.compare_and_swap_transition(
            campaign_id=engineering_campaign_id("plain"), candidate_id=engineering_candidate_id("plain"),
            from_state="IDEA", to_state="GENERATED", ts_ms=2, actor="test",
        )
        store.record_gate_evidence_only(
            campaign_id=engineering_campaign_id("plain"), candidate_id=engineering_candidate_id("plain"),
            gate_id="approved_for_paper", verdict="PASS", artifact_path=None, artifact_sha256=None,
            details_json="{}", produced_at_ms=3,
        )
    with CampaignStore(str(guarded)) as store:
        before = _counts(guarded)
        with pytest.raises(sqlite3.IntegrityError, match="unlabeled campaign"):
            store.create_campaign(
                campaign_id=engineering_campaign_id("bad"), candidate_id=engineering_candidate_id("bad"),
                created_at_ms=1, symbol="BTCUSDT", brief_json="{}", is_from="2026-01-01",
                is_to="2026-04-30", oos_from="2026-05-01", oos_to="2026-05-31",
            )
        assert _counts(guarded) == before
        _create(store, "walk")
        store.compare_and_swap_transition(
            campaign_id=engineering_campaign_id("walk"), candidate_id=engineering_candidate_id("walk"),
            from_state="IDEA", to_state="GENERATED", ts_ms=2, actor="test",
        )
        store.record_gate_evidence_only(
            campaign_id=engineering_campaign_id("walk"), candidate_id=engineering_candidate_id("walk"),
            gate_id="approved_for_paper", verdict="PASS", artifact_path=None, artifact_sha256=None,
            details_json="{}", produced_at_ms=3,
        )
        assert store.get_candidate(engineering_candidate_id("walk"))["state"] == "GENERATED"
    assert [tuple(row)[3:] for row in _rows(guarded, "campaign_transitions")] == [
        tuple(row)[3:] for row in _rows(plain, "campaign_transitions")
    ]
    assert [tuple(row)[3:] for row in _rows(guarded, "campaign_gate_results")] == [
        tuple(row)[3:] for row in _rows(plain, "campaign_gate_results")
    ]
    assert json_labels(guarded)
    brief_before = _rows(guarded, "campaigns")
    conn = sqlite3.connect(guarded)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="unlabeled candidate"):
            conn.execute(
                "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, created_at_ms, updated_at_ms) "
                "VALUES ('other', ?, 'IDEA', 1, 1)", (engineering_campaign_id("walk"),),
            )
        with pytest.raises(sqlite3.IntegrityError, match="unlabeled campaign"):
            conn.execute("UPDATE campaigns SET brief_json='{}'")
        conn.commit()
    finally:
        conn.close()
    assert _rows(guarded, "campaigns") == brief_before
    assert _counts(guarded)["campaign_candidates"] == 1


def json_labels(path):
    conn = sqlite3.connect(path)
    try:
        brief = conn.execute("SELECT brief_json FROM campaigns").fetchone()[0]
        candidate = conn.execute("SELECT candidate_id FROM campaign_candidates").fetchone()[0]
    finally:
        conn.close()
    logic = json.loads(brief)["logic"]
    original = logic[len(ENGINEERING_LOGIC_LABEL):]
    return logic.startswith(ENGINEERING_LOGIC_LABEL) and bool(original.strip()) and candidate.startswith("b12-engfix-")


@pytest.mark.parametrize("state", paper_and_later_states())
def test_paper_advancement_rejected_and_guards_survive_schema_reopen(tmp_path, state):
    root = _root(tmp_path)
    path = provision_engineering_database(_dest(root, f"{state}.db"), isolated_root=root)
    campaign = engineering_campaign_id("walk")
    candidate = engineering_candidate_id("walk")
    with CampaignStore(str(path)) as store:
        _create(store)
        store._conn.execute("UPDATE campaign_candidates SET state='OOS_PASSED' WHERE candidate_id=?", (candidate,))
    before = {table: _rows(path, table) for table in _TABLES}
    with CampaignStore(str(path)) as store:
        with pytest.raises(sqlite3.IntegrityError, match="paper-or-later"):
            store.apply_gate_evidence_and_transition(
                campaign_id=campaign, candidate_id=candidate, gate_id="approved_for_paper", verdict="PASS",
                artifact_path=None, artifact_sha256=None, details_json="{}", produced_at_ms=4,
                from_state="OOS_PASSED", to_state=state, ts_ms=4, actor="test",
            )
        with pytest.raises(sqlite3.IntegrityError, match="paper-or-later"):
            store.compare_and_swap_transition(
                campaign_id=campaign, candidate_id=candidate, from_state="OOS_PASSED",
                to_state=state, ts_ms=5, actor="test",
            )
    conn = sqlite3.connect(path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="paper-or-later"):
            conn.execute(
                "INSERT OR REPLACE INTO campaign_candidates (candidate_id, campaign_id, state, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, ?, 1, 9)", (candidate, campaign, state),
            )
        with pytest.raises(sqlite3.IntegrityError, match="paper-or-later"):
            conn.execute(
                "INSERT INTO campaign_transitions (campaign_id, candidate_id, from_state, to_state, ts_ms, actor) "
                "VALUES (?, ?, 'OOS_PASSED', ?, 6, 'raw')", (campaign, candidate, state),
            )
        conn.execute(
            "INSERT INTO campaign_transitions (campaign_id, candidate_id, from_state, to_state, ts_ms, actor) "
            "VALUES (?, ?, 'OOS_PASSED', 'CANDIDATE_REJECTED', 7, 'raw')", (campaign, candidate),
        )
        with pytest.raises(sqlite3.IntegrityError, match="paper-or-later"):
            conn.execute("UPDATE campaign_transitions SET to_state=? WHERE to_state='CANDIDATE_REJECTED'", (state,))
        conn.commit()
    finally:
        conn.close()
    kept = {table: _rows(path, table) for table in _TABLES}
    assert kept["campaign_candidates"] == before["campaign_candidates"]
    assert kept["campaign_gate_results"] == before["campaign_gate_results"]
    assert kept["campaigns"] == before["campaigns"]
    assert [row[4] for row in kept["campaign_transitions"]] == ["CANDIDATE_REJECTED"]
    with CampaignStore(str(path)) as store:
        store.ensure_schema()
    verify_engineering_guards(path, isolated_root=root)
    with CampaignStore(str(path)) as store:
        with pytest.raises(sqlite3.IntegrityError, match="paper-or-later"):
            store.compare_and_swap_transition(
                campaign_id=campaign, candidate_id=candidate, from_state="OOS_PASSED",
                to_state=CampaignState.APPROVED_FOR_PAPER.value, ts_ms=8, actor="reopen",
            )
    assert _rows(path, "campaign_candidates") == before["campaign_candidates"]
    assert CampaignState.OOS_PASSED.value not in paper_and_later_states()
    stored = _trigger_sql(path)
    assert stored == expected_guard_definitions()
    assert all(definition == stored[name] for name, definition in expected_guard_definitions().items())


def _trigger_sql(path):
    conn = sqlite3.connect(f"{Path(path).as_uri()}?mode=ro", uri=True)
    try:
        return dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND name LIKE 'b12_eng_%'"))
    finally:
        conn.close()


def _cli(*args):
    return subprocess.run([sys.executable, "-B", str(_SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=30)


def _import_create(db, brief, campaign, candidate, yaml=_YAML):
    folder = db.parent / f"cli-{candidate}"
    folder.mkdir()
    yaml_path = folder / "strategy.yaml"
    brief_path = folder / "brief.json"
    yaml_path.write_bytes(yaml)
    brief_path.write_text(brief if isinstance(brief, str) else json.dumps(brief), encoding="utf-8")
    imported = _cli(
        "import-yaml", "--yaml", yaml_path, "--expected-sha256", hashlib.sha256(yaml).hexdigest(),
        "--strategy-id", "engfix", "--brief", brief_path, "--db", db,
    )
    if imported.returncode != 0:
        return imported, None
    created = _cli(
        "create", "--config-id", json.loads(imported.stdout)["config_id"], "--campaign-id", campaign,
        "--candidate-id", candidate, "--ts-ms", "123", "--db", db,
    )
    return imported, created


def test_logic_label_roundtrips_and_cli_create_rejects_unlabeled(tmp_path):
    labeled = label_engineering_brief(json.dumps(_RAW_BRIEF))
    brief = StrategyBrief(**json.loads(labeled))
    assert brief.logic == ENGINEERING_LOGIC_LABEL + "fade the wall"
    assert StrategyBrief(**json.loads(brief.to_json())) == brief
    root = _root(tmp_path)
    guarded = provision_engineering_database(_dest(root, "cli.db"), isolated_root=root)
    baseline = tmp_path / "baseline.db"
    with CampaignStore(str(baseline)) as store:
        store.ensure_schema()
    campaign = engineering_campaign_id("cli")
    candidate = engineering_candidate_id("cli")
    base_import, base_create = _import_create(baseline, labeled, campaign, candidate)
    assert (base_import.returncode, base_import.stderr, base_create.returncode, base_create.stderr) == (0, "", 0, "")
    imported, created = _import_create(guarded, labeled, campaign, candidate)
    assert (imported.returncode, imported.stderr, created.returncode, created.stderr) == (0, "", 0, "")
    assert json.loads(created.stdout)["state"] == "IDEA"
    assert json.loads(created.stdout)["link_status"] == json.loads(base_create.stdout)["link_status"]
    before = {table: _rows(guarded, table) for table in ("campaigns", "campaign_candidates", "campaign_transitions")}
    wrong = (
        {**_RAW_BRIEF, "logic": "fade the wall"},
        {**_RAW_BRIEF, "logic": "[b12-engineering; PROMOTABLE] fade the wall"},
        {**_RAW_BRIEF, "logic": ENGINEERING_LOGIC_LABEL},
        {**_RAW_BRIEF, "logic": ENGINEERING_LOGIC_LABEL + "   "},
    )
    for index, payload in enumerate(wrong):
        yaml = _YAML + f"# {index}\n".encode()
        _, rejected = _import_create(guarded, payload, engineering_campaign_id(f"bad{index}"), engineering_candidate_id(f"bad{index}"), yaml)
        assert rejected.returncode == 2 and rejected.stdout == "" and "unlabeled campaign" in rejected.stderr
        assert {table: _rows(guarded, table) for table in before} == before
    with CampaignStore(str(guarded)) as store:
        store.ensure_schema()
    assert _trigger_sql(guarded) == expected_guard_definitions()
    verify_engineering_guards(guarded, isolated_root=root)
    _, again = _import_create(guarded, wrong[0], engineering_campaign_id("reopen"), engineering_candidate_id("reopen"), _YAML + b"# reopen\n")
    assert again.returncode == 2 and "unlabeled campaign" in again.stderr
    assert {table: _rows(guarded, table) for table in before} == before
    conn = sqlite3.connect(guarded)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="unlabeled candidate"):
            conn.execute(
                "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, created_at_ms, updated_at_ms) "
                "VALUES ('b12-engfix-bad!', ?, 'IDEA', 1, 1)", (campaign,),
            )
        conn.commit()
    finally:
        conn.close()
    assert _counts(guarded)["campaign_candidates"] == 1
