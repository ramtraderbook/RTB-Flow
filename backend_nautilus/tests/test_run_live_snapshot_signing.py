import json
import logging
import threading
from types import SimpleNamespace


def test_final_snapshot_signed(tmp_path, monkeypatch):
    from scripts.run_live_nautilus import _PublisherThread, _init_snapshot_signing
    from backend_nautilus.campaign.evidence_signing import verify_snapshot
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'key'))
    class Fake:
        _SNAPSHOT_FILE = str(tmp_path / 'snapshot.json')
        _log = logging.getLogger('test')
        _signing_key = _init_snapshot_signing(SimpleNamespace(mainnet_exec=False), _log)
        def _build_snapshot(self):
            return {'trade_history': []}
    _PublisherThread.write_final_snapshot(Fake())
    assert verify_snapshot(tmp_path / 'snapshot.json') == (True, None)
    block = json.loads((tmp_path / 'snapshot.json').read_text())['evidence_signing']
    assert block == {'enabled': True, 'key_id': Fake._signing_key[0], 'last_error': None}


def test_signing_error_does_not_interrupt_final_snapshot(tmp_path, monkeypatch, caplog):
    from scripts.run_live_nautilus import _PublisherThread, _init_snapshot_signing
    from backend_nautilus.campaign import evidence_signing
    def fail(*args, **kwargs):
        raise OSError('sign failed')
    monkeypatch.setattr(evidence_signing, 'load_or_create_key', fail)
    class Fake:
        _SNAPSHOT_FILE = str(tmp_path / 'snapshot.json')
        _log = logging.getLogger('test')
        _signing_key = _init_snapshot_signing(SimpleNamespace(mainnet_exec=False), _log)
        def _build_snapshot(self):
            return {'trade_history': []}
    _PublisherThread.write_final_snapshot(Fake())
    assert (tmp_path / 'snapshot.json').is_file()
    assert 'sign failed' in caplog.text
    assert json.loads((tmp_path / 'snapshot.json').read_text())['evidence_signing'] == {
        'enabled': True, 'key_id': None, 'last_error': 'sign failed'}


def test_mainnet_does_not_load_key(monkeypatch):
    from scripts.run_live_nautilus import _init_snapshot_signing
    from backend_nautilus.campaign import evidence_signing
    def fail():
        raise AssertionError('must not load key')
    monkeypatch.setattr(evidence_signing, 'load_or_create_key', fail)
    assert _init_snapshot_signing(SimpleNamespace(mainnet_exec=True), logging.getLogger('test')) is None


def test_callback_uses_cached_key_and_signs_published_bytes(tmp_path, monkeypatch):
    from scripts import run_live_nautilus as live
    from backend_nautilus.campaign import evidence_signing
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'key'))
    key = live._init_snapshot_signing(SimpleNamespace(mainnet_exec=False), logging.getLogger('test'))
    original = live._atomic_write_json
    path = tmp_path / 'snapshot.json'
    def write_then_replace(*args, **kwargs):
        payload = original(*args, **kwargs)
        path.write_text('{"foreign":true}')
        return payload
    monkeypatch.setattr(live, '_atomic_write_json', write_then_replace)
    def forbidden(*args, **kwargs):
        raise AssertionError('callback performed key I/O')
    monkeypatch.setattr(evidence_signing, 'load_or_create_key', forbidden)
    live._write_signed_session_snapshot(str(path), {'status': 'offline'}, logging.getLogger('test'), key)
    monkeypatch.undo()
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'key'))
    assert evidence_signing.verify_snapshot(path) == (False, 'payload_hash_mismatch')


def test_snapshot_fsync_on_mainnet_and_shutdown(tmp_path, monkeypatch):
    from scripts import run_live_nautilus as live
    from backend_nautilus.campaign.evidence_signing import load_or_create_key
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'key'))
    key = load_or_create_key()
    syncs = []
    monkeypatch.setattr(live.os, 'fsync', lambda fd: syncs.append(fd))
    log = logging.getLogger('test')
    live._write_signed_session_snapshot(str(tmp_path / 'mainnet.json'), {}, log, None)
    assert len(syncs) == 1
    assert json.loads((tmp_path / 'mainnet.json').read_text())['evidence_signing'] == {
        'enabled': False, 'key_id': None, 'last_error': None}
    class Fake:
        _SNAPSHOT_FILE = str(tmp_path / 'snapshot.json')
        _log = log
        _signing_key = key
        def _build_snapshot(self):
            return {'trade_history': []}
    live._PublisherThread.write_final_snapshot(Fake())
    assert len(syncs) == 2  # snapshot fsync only, not the sidecar


def test_signing_failure_is_reported_in_next_signed_snapshot(tmp_path, monkeypatch, caplog):
    from scripts import run_live_nautilus as live
    from backend_nautilus.campaign import evidence_signing
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'key'))
    key = live._init_snapshot_signing(SimpleNamespace(mainnet_exec=False), logging.getLogger('test'))
    original = evidence_signing.sign_bytes
    def fail(*args):
        raise OSError('sidecar failed')
    monkeypatch.setattr(evidence_signing, 'sign_bytes', fail)
    path = tmp_path / 'snapshot.json'
    for _ in range(2):
        live._write_signed_session_snapshot(str(path), {}, logging.getLogger('test'), key)
    assert caplog.text.count('sidecar failed') == 1
    import hashlib
    error_path = tmp_path / 'snapshot.json.signing_error.json'
    assert json.loads(error_path.read_text()) == {'schema': 'rtb-signing-error-v1', 'snapshot_sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'error': 'sidecar failed', 'key_id': key[0]}
    monkeypatch.setattr(evidence_signing, 'sign_bytes', original)
    live._write_signed_session_snapshot(str(path), {}, logging.getLogger('test'), key)
    assert evidence_signing.verify_snapshot(path) == (True, None)
    assert not error_path.exists()
    assert json.loads(path.read_text())['evidence_signing'] == {
        'enabled': True, 'key_id': key[0], 'last_error': 'sidecar failed'}


def test_concurrent_writers_publish_matching_pair(tmp_path, monkeypatch):
    from scripts import run_live_nautilus as live
    from backend_nautilus.campaign import evidence_signing
    monkeypatch.setenv('RTB_EVIDENCE_KEY_PATH', str(tmp_path / 'key'))
    key = evidence_signing.load_or_create_key()
    path = tmp_path / 'snapshot.json'
    entered = threading.Event()
    release = threading.Event()
    second_done = threading.Event()
    original = evidence_signing.sign_bytes
    def interleave(p, payload, signing_key):
        if b'first' in payload:
            entered.set()
            assert release.wait(5)
        return original(p, payload, signing_key)
    monkeypatch.setattr(evidence_signing, 'sign_bytes', interleave)
    errors = []
    def publish(value, done=None):
        try:
            live._write_signed_session_snapshot(str(path), {'value': value}, logging.getLogger('test'), key)
        except Exception as exc:
            errors.append(exc)
        finally:
            if done:
                done.set()
    first = threading.Thread(target=publish, args=('first',))
    second = threading.Thread(target=publish, args=('second', second_done))
    first.start()
    assert entered.wait(5)
    second.start()
    second_done.wait(0.3)
    release.set()
    first.join(5)
    second.join(5)
    assert not first.is_alive() and not second.is_alive() and not errors
    assert evidence_signing.verify_snapshot(path) == (True, None)
    assert b'second' in path.read_bytes()
