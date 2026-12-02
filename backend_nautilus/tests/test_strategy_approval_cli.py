from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from backend_nautilus.approval.contracts import UnsafeArtifact, sha256_bytes
from backend_nautilus.approval.service import ApprovalService
from backend_nautilus.approval.evidence_classifier import EvidenceClass
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.approval.terminal_verdict import TerminalVerdict, TerminalVerdictStore
from scripts.run_codex_strategy_approval import main
from backend_nautilus.tests.test_strategy_approval_bundle import seed_candidate


def _commit_terminal(db_path, *, verdict="PRODUCT_REJECTED", rejecting_gate_id="wfo"):
    approval = ApprovalStore(db_path)
    operation = approval.start("key", "candidate-1", "a" * 64)
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE campaigns (campaign_id TEXT PRIMARY KEY, status TEXT)")
        db.execute("CREATE TABLE campaign_candidates (candidate_id TEXT PRIMARY KEY, campaign_id TEXT, state TEXT, updated_at_ms INTEGER)")
        db.execute("INSERT INTO campaigns VALUES ('campaign-1', 'active')")
        db.execute("INSERT INTO campaign_candidates VALUES ('candidate-1', 'campaign-1', 'REPLAY_PASSED', 0)")
    return operation, TerminalVerdictStore(db_path).commit(TerminalVerdict(
        operation.operation_id, "candidate-1", verdict, rejecting_gate_id, None,
        "b" * 64, "a" * 64, "c" * 64, "d" * 64, "e" * 64,
        "bounded_demo", "bounded_stability_smoke", "run_wfo_nautilus.py", "none",
        False, EvidenceClass.PRODUCTIVE, 10,
    ))


def _cli(tmp_path, *args):
    script = Path(__file__).resolve().parents[2] / "scripts" / "run_codex_strategy_approval.py"
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH") if key in os.environ}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), TEMP=str(tmp_path), TMP=str(tmp_path), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-B", str(script), "--db", str(tmp_path / "approval.db"),
                           "--results-root", str(tmp_path / "staging"), *args],
                          cwd=tmp_path, env=env, text=True, capture_output=True)


def _start_args(source, name, digest, key="key"):
    return ["start", "--idempotency-key", key, "--candidate-id", "candidate",
            "--strategy-name", name, "--yaml-path", str(source), "--yaml-sha256", digest]


def test_rejected_candidate_does_not_initialize_store(tmp_path):
    source = tmp_path / 'source.yaml'
    source.write_bytes(b'name: alpha\n')
    db = tmp_path / 'approval.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE marker (value INTEGER)')
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    result = _cli(tmp_path, *_start_args(source, 'alpha', sha256_bytes(source.read_bytes())))
    assert (result.returncode, result.stdout, result.stderr) == (2, '', 'campaign candidate missing or YAML hash mismatch\n')
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before
    assert not (tmp_path / 'staging').exists()


def test_approval_store_closes_connections(tmp_path, monkeypatch):
    original = sqlite3.connect
    opened = []
    class TrackingConnection(sqlite3.Connection):
        closed = False
        def close(self):
            self.closed = True
            return super().close()
    def connect(*args, **kwargs):
        connection = original(*args, factory=TrackingConnection, **kwargs)
        opened.append(connection)
        return connection
    monkeypatch.setattr(sqlite3, 'connect', connect)
    store = ApprovalStore(tmp_path / 'approval.db')
    store.start('key', 'candidate', 'a' * 64)
    assert opened and all(conn.closed for conn in opened)


def test_missing_database_start_does_not_create_file(tmp_path):
    source = tmp_path / 'source.yaml'
    source.write_bytes(b'name: alpha\n')
    result = _cli(tmp_path, *_start_args(source, 'alpha', sha256_bytes(source.read_bytes())))
    assert (result.returncode, result.stdout, result.stderr) == (2, '', 'campaign candidate missing or YAML hash mismatch\n')
    assert not (tmp_path / 'approval.db').exists()
    assert not (tmp_path / 'staging').exists()


def test_invalid_hash_rejected_before_service_and_cli_persist(tmp_path):
    source = tmp_path / "source.yaml"
    source.write_bytes(b"name: alpha\n")
    result = _cli(tmp_path, *_start_args(source, "alpha", "0" * 64))
    assert (result.returncode, result.stdout, result.stderr) == (2, "", "YAML hash does not match staged candidate\n")
    assert not (tmp_path / "approval.db").exists()
    assert not (tmp_path / "staging").exists()
    store = ApprovalStore(tmp_path / "approval.db")
    operation = store.start("existing", "candidate", "a" * 64)
    store.record_receipt(operation.operation_id, "bridge", "b" * 64, {"ok": True})
    receipts = store.receipts(operation.operation_id)
    with pytest.raises(UnsafeArtifact, match="YAML hash does not match staged candidate"):
        ApprovalService(store, tmp_path / "staging").start("bad", "candidate", "alpha", source.read_bytes(), "0" * 64)
    result = _cli(tmp_path, *_start_args(source, "alpha", "0" * 64, "bad"))
    assert (result.returncode, result.stdout, result.stderr) == (2, "", "YAML hash does not match staged candidate\n")
    assert not (tmp_path / "staging").exists()
    assert store.get(operation.operation_id) == operation
    assert store.receipts(operation.operation_id) == receipts
    assert store.start("bad", "different", "b" * 64).validated_candidate_id == "different"


def test_subprocess_rejects_name_and_preserves_existing_public_state(tmp_path):
    source = tmp_path / "source.yaml"
    source.write_bytes(b"name: alpha\n")
    digest = sha256_bytes(source.read_bytes())
    outside = tmp_path / "escape.yaml"
    outside.write_bytes(b"untouched")
    fresh = _cli(tmp_path, *_start_args(source, "../escape", digest))
    assert (fresh.returncode, fresh.stdout, fresh.stderr) == (2, "", "unsafe strategy artifact\n")
    assert not (tmp_path / "approval.db").exists()
    store = ApprovalStore(tmp_path / "approval.db")
    operation = store.start("existing", "candidate", digest)
    before = store.receipts(operation.operation_id)
    rejected = _cli(tmp_path, *_start_args(source, "../escape", digest, "bad"))
    assert (rejected.returncode, rejected.stdout, rejected.stderr) == (2, "", "unsafe strategy artifact\n")
    assert outside.read_bytes() == b"untouched" and not (tmp_path / "staging").exists()
    assert store.get(operation.operation_id) == operation and store.receipts(operation.operation_id) == before
    assert store.start("bad", "different", "b" * 64).validated_candidate_id == "different"


def test_subprocess_start_approve_status_resume_and_idempotency(tmp_path):
    source = tmp_path / "source.yaml"
    source.write_bytes(b"name: alpha\nparameters: {length: 14}\n")
    seed_candidate(tmp_path / "approval.db", "candidate", sha256_bytes(source.read_bytes()))
    args = _start_args(source, "alpha", sha256_bytes(source.read_bytes()))
    first = _cli(tmp_path, *args)
    assert (first.returncode, first.stderr) == (0, "")
    response = json.loads(first.stdout)
    assert response["status"] == "AWAITING_OWNER"
    again = _cli(tmp_path, *args)
    assert (again.returncode, again.stdout, again.stderr) == (0, first.stdout, "")
    operation = response["operation_id"]
    for command in ("status", "resume"):
        result = _cli(tmp_path, command, "--operation-id", operation)
        assert (result.returncode, result.stderr) == (0, "")
        assert json.loads(result.stdout)["status"] == "AWAITING_OWNER"
    checkpoint = response["checkpoint"]
    approved = _cli(tmp_path, "approve", "--operation-id", operation, "--checkpoint-id", checkpoint["checkpoint_id"], "--subject-sha256", checkpoint["subject_sha256"])
    assert (approved.returncode, approved.stderr) == (0, "")
    assert json.loads(approved.stdout)["status"] == "READY"
    assert (tmp_path / "staging" / "alpha.yaml").read_bytes() == source.read_bytes()
    before = (tmp_path / "approval.db").read_bytes()
    repeated = _cli(tmp_path, "approve", "--operation-id", operation, "--checkpoint-id", checkpoint["checkpoint_id"], "--subject-sha256", checkpoint["subject_sha256"])
    assert (repeated.returncode, repeated.stdout, repeated.stderr) == (0, approved.stdout, "")
    assert (tmp_path / "approval.db").read_bytes() == before


@pytest.mark.parametrize("name,digest,error", [
    (r"\\host\share\escape", None, "unsafe strategy artifact\n"),
    (r"\\?\C:\escape", None, "unsafe strategy artifact\n"),
    ("alpha", "0" * 64, "YAML hash does not match staged candidate\n"),
])
def test_rejected_subprocess_preserves_bytes_and_public_state(tmp_path, name, digest, error):
    source = tmp_path / "source.yaml"
    source.write_bytes(b"name: alpha\n")
    good = sha256_bytes(source.read_bytes())
    seed_candidate(tmp_path / "approval.db", "candidate", good)
    seeded = _cli(tmp_path, *_start_args(source, "alpha", good))
    assert seeded.returncode == 0 and seeded.stderr == ""
    value = json.loads(seeded.stdout)
    store = ApprovalStore(tmp_path / "approval.db")
    service = ApprovalService(store, tmp_path / "staging")
    operation_id = value["operation_id"]
    checkpoint_id = value["checkpoint"]["checkpoint_id"]

    def public_state():
        return service.status(operation_id), store.receipts(operation_id), store.checkpoint(checkpoint_id)

    def file_hashes():
        return {str(path.relative_to(tmp_path)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in tmp_path.rglob("*") if path.is_file()}

    before_public, before_bytes = public_state(), file_hashes()
    rejected = _cli(tmp_path, *_start_args(source, name, digest or good, "rejected"))
    assert (rejected.returncode, rejected.stdout, rejected.stderr) == (2, "", error)
    assert public_state() == before_public
    assert file_hashes() == before_bytes


def test_start_rejects_traversal_without_creating_state(tmp_path, capsys):
    yaml_path = tmp_path / "source.yaml"
    yaml_path.write_bytes(b"name: alpha\n")
    db = tmp_path / "approval.db"
    root = tmp_path / "staging"
    outside = tmp_path / "escape.yaml"
    outside.write_bytes(b"untouched")
    result = main(["--db", str(db), "--results-root", str(root), "start",
                   "--idempotency-key", "key", "--candidate-id", "candidate",
                   "--strategy-name", "../escape", "--yaml-path", str(yaml_path),
                   "--yaml-sha256", sha256_bytes(yaml_path.read_bytes())])
    captured = capsys.readouterr()
    assert (result, captured.out, captured.err) == (2, "", "unsafe strategy artifact\n")
    assert outside.read_bytes() == b"untouched"
    assert not db.exists() and not root.exists()


def test_rejection_preserves_existing_operation_and_service_state(tmp_path, capsys):
    db = tmp_path / "approval.db"
    store = ApprovalStore(db)
    operation = store.start("existing", "candidate", "a" * 64)
    before_bytes = db.read_bytes()
    service = ApprovalService(store, tmp_path / "staging")
    with pytest.raises(UnsafeArtifact):
        service.start("new", "candidate", "../escape", b"name: alpha\n", sha256_bytes(b"name: alpha\n"))
    yaml_path = tmp_path / "source.yaml"
    yaml_path.write_bytes(b"name: alpha\n")
    assert main(["--db", str(db), "--results-root", str(tmp_path / "staging"), "start",
                 "--idempotency-key", "new", "--candidate-id", "candidate",
                 "--strategy-name", "../escape", "--yaml-path", str(yaml_path),
                 "--yaml-sha256", sha256_bytes(yaml_path.read_bytes())]) == 2
    assert capsys.readouterr() == ("", "unsafe strategy artifact\n")
    assert store.get(operation.operation_id) == operation
    assert db.read_bytes() == before_bytes


def test_start_valid_name_preserves_output(tmp_path, capsys):
    yaml_path = tmp_path / "source.yaml"
    yaml_path.write_bytes(b"name: alpha\nparameters: {length: 14}\n")
    root = tmp_path / "staging"
    seed_candidate(tmp_path / "approval.db", "candidate", sha256_bytes(yaml_path.read_bytes()))
    assert main(["--db", str(tmp_path / "approval.db"), "--results-root", str(root), "start",
                 "--idempotency-key", "key", "--candidate-id", "candidate",
                 "--strategy-name", "alpha", "--yaml-path", str(yaml_path),
                 "--yaml-sha256", sha256_bytes(yaml_path.read_bytes())]) == 0
    captured = capsys.readouterr()
    response = json.loads(captured.out)
    assert captured.err == "" and response["status"] == "AWAITING_OWNER"
    assert response["checkpoint"]["payload"]["parameters"] == {"length": 14}
    assert (root / "alpha.yaml").read_bytes() == yaml_path.read_bytes()


@pytest.mark.parametrize("command", ["status", "resume"])
def test_unknown_operation_is_cleanly_refused(tmp_path, command):
    ApprovalStore(tmp_path / "approval.db")
    before = (tmp_path / "approval.db").read_bytes()
    result = _cli(tmp_path, command, "--operation-id", "missing")
    assert (result.returncode, result.stdout, result.stderr) == (2, "", "unknown operation: missing\n")
    assert (tmp_path / "approval.db").read_bytes() == before


@pytest.mark.parametrize('real_runner', [False, True])
def test_accepted_resume_runs_one_library_step(tmp_path, capsys, monkeypatch, real_runner):
    from backend_nautilus.tests.test_campaign_library_execution import inputs as fixture
    from scripts import run_campaign
    data = fixture.__wrapped__(tmp_path)
    with sqlite3.connect(data['db_path']) as db:
        version = db.execute('SELECT version_id FROM campaign_strategy_configs WHERE config_id=?', (data['config_id'],)).fetchone()[0]
        yaml_bytes = db.execute('SELECT yaml_bytes FROM campaign_strategy_versions WHERE version_id=?', (version,)).fetchone()[0]
        db.execute("UPDATE campaign_candidates SET state='MINTED', yaml_sha256=? WHERE candidate_id='d'", (version,))
    service = ApprovalService(ApprovalStore(data['db_path']), data['staging_root'])
    started = service.start('key', 'd', 'test', yaml_bytes, version)
    cp = started['checkpoint']
    service.approve(started['operation_id'], cp['checkpoint_id'], cp['subject_sha256'])
    calls = []
    def run(args):
        calls.append(args)
        return {'status': 'BUSY', 'stage': 'cribado'}
    if real_runner:
        from backend_nautilus.approval import library_execution
        async def execute(**kwargs):
            calls.append(kwargs)
            return {'status': 'BUSY', 'stage': 'cribado'}
        monkeypatch.setattr(library_execution, 'execute_library', execute)
    else:
        monkeypatch.setattr(run_campaign, 'run_candidate', run)
    code = main(['--db', str(data['db_path']), '--results-root', str(data['results_root']), 'resume',
                 '--operation-id', started['operation_id'], '--staging-root', str(data['staging_root']),
                 '--examples', str(data['examples_path']), '--smoke-from', data['smoke_from'],
                 '--smoke-to', data['smoke_to'], '--actor', 'test', '--ts-ms', '0',
                 '--run-timeout-s', '1', '--cleanup-timeout-s', '1'])
    assert code == 3 and json.loads(capsys.readouterr().out)['status'] == 'BUSY'
    assert len(calls) == 1
    if real_runner:
        assert calls[0]['max_steps'] == 1 and calls[0]['candidate_id'] == 'd'
        assert calls[0]['config_id'] == data['config_id'] and calls[0]['campaign_id'] == 'c'
        assert calls[0]['allow_real_approval_evidence'] is False
    else:
        assert calls[0].max_steps == 1 and calls[0].candidate_id == 'd'
        assert calls[0].config_id == data['config_id'] and calls[0].campaign_id == 'c'


def test_terminal_resume_returns_committed_receipt_without_second_advance(tmp_path, capsys):
    db_path = tmp_path / "approval.db"
    operation, receipt = _commit_terminal(db_path)

    assert main(["--db", str(db_path), "--results-root", str(tmp_path), "resume", "--operation-id", operation.operation_id]) == 0
    assert json.loads(capsys.readouterr().out) == receipt
    assert ApprovalStore(db_path).get(operation.operation_id).version == 1
    assert TerminalVerdictStore(db_path).get(operation.operation_id) == receipt


def test_approved_resume_returns_committed_receipt_without_launch_or_advance(tmp_path, capsys):
    """Spec twin: Approved resume launches nothing."""
    db_path = tmp_path / "approval.db"
    operation, receipt = _commit_terminal(
        db_path, verdict="APPROVED_FOR_PAPER", rejecting_gate_id=None,
    )
    assert receipt["verdict"] == "APPROVED_FOR_PAPER"
    assert receipt["downstream_calls"] == 0

    assert main(["--db", str(db_path), "--results-root", str(tmp_path), "resume", "--operation-id", operation.operation_id]) == 0
    assert json.loads(capsys.readouterr().out) == receipt
    assert ApprovalStore(db_path).get(operation.operation_id).version == 1
    assert TerminalVerdictStore(db_path).get(operation.operation_id) == receipt
