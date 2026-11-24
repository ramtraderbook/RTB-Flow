import json
import os

import pytest


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'key'))
    path = tmp_path / 'snapshot.json'
    path.write_bytes(b'{"status":"offline"}')
    return path


def test_roundtrip_and_tampering(snapshot, monkeypatch, tmp_path):
    from backend_nautilus.campaign.evidence_signing import sign_snapshot, verify_snapshot
    assert verify_snapshot(snapshot) == (False, 'unsigned')
    sign_snapshot(snapshot)
    assert verify_snapshot(snapshot) == (True, None)
    sig = snapshot.with_name(snapshot.name + '.sig')
    original = json.loads(sig.read_text())
    for field, value, reason in [('schema', 'bad', 'malformed_signature'), ('key_id', '0' * 16, 'key_mismatch'), ('payload_sha256', '0' * 64, 'payload_hash_mismatch'), ('mac', '0' * 64, 'bad_mac')]:
        altered = dict(original, **{field: value})
        sig.write_text(json.dumps(altered))
        assert verify_snapshot(snapshot) == (False, reason)
    sig.write_text(json.dumps(original))
    snapshot.write_bytes(b'tampered')
    assert verify_snapshot(snapshot) == (False, 'payload_hash_mismatch')


def test_missing_key_verification_does_not_create(snapshot, monkeypatch, tmp_path):
    from backend_nautilus.campaign.evidence_signing import sign_snapshot, verify_snapshot
    sign_snapshot(snapshot)
    missing = tmp_path / 'absent' / 'key'
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(missing))
    assert verify_snapshot(snapshot) == (False, 'key_missing')
    assert not missing.parent.exists()


def test_creation_logs_key_id(snapshot, caplog):
    from backend_nautilus.campaign.evidence_signing import load_or_create_key
    key_id, _ = load_or_create_key()
    assert any(record.levelname == 'WARNING' and key_id in record.message for record in caplog.records)
    caplog.clear()
    load_or_create_key()
    assert not any(key_id in record.message for record in caplog.records)


def test_key_roundtrip(snapshot):
    from backend_nautilus.campaign.evidence_signing import load_or_create_key
    first = load_or_create_key()
    assert load_or_create_key() == first
    if os.name != 'nt':
        assert os.stat(os.environ['RTB_EVIDENCE_KEY_PATH']).st_mode & 0o777 == 0o600


def test_override_logs_warning(snapshot, caplog):
    from backend_nautilus.campaign.evidence_signing import load_or_create_key
    load_or_create_key()
    assert 'RTB_EVIDENCE_KEY_PATH' in caplog.text


@pytest.mark.skipif(os.name == 'nt', reason='POSIX ownership and mode')
@pytest.mark.parametrize('mode', [0o400, 0o640, 0o666])
def test_posix_rejects_non_0600_before_read(snapshot, mode):
    from backend_nautilus.campaign.evidence_signing import load_or_create_key
    load_or_create_key()
    os.chmod(os.environ['RTB_EVIDENCE_KEY_PATH'], mode)
    with pytest.raises(PermissionError):
        load_or_create_key()


@pytest.mark.skipif(os.name != 'nt', reason='Windows DPAPI only')
def test_dpapi_roundtrip(snapshot):
    from backend_nautilus.campaign.evidence_signing import load_or_create_key
    key_id, key = load_or_create_key()
    assert key not in __import__('pathlib').Path(os.environ['RTB_EVIDENCE_KEY_PATH']).read_bytes()
    assert load_or_create_key() == (key_id, key)
