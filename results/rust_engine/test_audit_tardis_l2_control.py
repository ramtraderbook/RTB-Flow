import gzip
import hashlib
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).with_name('audit_tardis_l2_control.py')


def run(tmp_path, rows, digest=None):
    path = tmp_path / 'control.gz'
    path.write_bytes(gzip.compress(('\n'.join(rows) + '\n').encode(), mtime=0))
    sha = digest or hashlib.sha256(path.read_bytes()).hexdigest()
    return subprocess.run([sys.executable, '-B', str(SCRIPT), str(path), '--sha256', sha], capture_output=True, text=True)


def row(n, stream, data, **extra):
    return f'2026-03-01T00:00:0{n}.0000001Z ' + json.dumps({'stream': 'btcusdt@' + stream, 'data': data, **extra})


def delta(n, u, final, prev):
    return row(n, 'depth@0ms', {'U': u, 'u': final, 'pu': prev, 'E': 1, 'T': 1, 'b': [['1', '2']], 'a': []})


def snapshot(n, anchor=10):
    return row(n, 'depthSnapshot', {'lastUpdateId': anchor, 'E': 1, 'T': 1, 'bids': [['1', '2']], 'asks': [['2', '3']]}, generated=True)


def test_buffered_bridge_and_mark(tmp_path):
    p = run(tmp_path, [delta(1, 9, 10, 8), delta(2, 11, 12, 10), snapshot(3), row(4, 'markPrice@1s', {'E': 1, 'p': '2'})])
    assert p.returncode == 0, p.stderr
    report = json.loads(p.stdout)
    assert report['anchored_updates'] == 2
    assert report['anchors'][0]['bridge_buffered'] is True
    assert report['anchors'][0]['eligible_from'] == '2026-03-01T00:00:03.0000001Z'
    assert report['mark_rows'] == 1 and report['gaps'] == []
    assert p.stderr == ''


def test_digest_failure(tmp_path):
    p = run(tmp_path, [snapshot(1)], '0' * 64)
    assert p.returncode != 0 and p.stdout == '' and 'sha256' in p.stderr.lower()


def test_gap_and_unseeded_fail_closed(tmp_path):
    p = run(tmp_path, [snapshot(1), delta(2, 10, 11, 9), delta(3, 12, 13, 7)])
    assert p.returncode != 0 and json.loads(p.stdout)['gaps']
    p = run(tmp_path, [delta(1, 1, 2, 0)])
    assert p.returncode != 0 and json.loads(p.stdout)['anchored_updates'] == 0


def test_disconnect_requires_authentic_reseed(tmp_path):
    p = run(tmp_path, [snapshot(1), delta(2, 10, 11, 9), '', delta(3, 12, 13, 11)])
    assert p.returncode != 0 and json.loads(p.stdout)['anchored_updates'] == 1
    p = run(tmp_path, [snapshot(1), delta(2, 10, 11, 9), '', delta(3, 19, 20, 18), snapshot(4, 20)])
    assert p.returncode == 1 and p.stderr == 'incomplete sequence coverage\n'
    report = json.loads(p.stdout)
    assert len(report['anchors']) == 2 and report['anchored_updates'] == 2
    assert report['disconnects'] == 1 and not report['complete']


def test_delayed_bridge_and_unbridged_anchor_readiness(tmp_path):
    p = run(tmp_path, [snapshot(1), row(2, 'markPrice@1s', {'E': 1, 'p': '2'}), delta(3, 10, 11, 9)])
    assert p.returncode == 0 and p.stderr == ''
    report = json.loads(p.stdout)
    assert report['anchors'][0]['eligible_from'] == '2026-03-01T00:00:03.0000001Z'
    assert not report['anchors'][0]['bridge_buffered'] and report['mark_rows'] == 1
    p = run(tmp_path, [snapshot(1), row(2, 'markPrice@1s', {'E': 1, 'p': '2'})])
    assert p.returncode == 1 and p.stderr == 'incomplete sequence coverage\n'
    report = json.loads(p.stdout)
    assert report['anchors'][0]['eligible_from'] is None and report['anchored_updates'] == 0
    assert report['mark_rows'] == 1 and not report['complete']


def test_nonadvancing_chain_and_reseed(tmp_path):
    for final in (10, 11):
        p = run(tmp_path, [snapshot(1), delta(2, 10, 11, 9), delta(3, final, final, 11),
                           delta(4, 19, 20, final), snapshot(5, 20)])
        assert p.returncode == 1 and p.stderr == 'incomplete sequence coverage\n'
        report = json.loads(p.stdout)
        assert report['anchored_updates'] == 2 and len(report['anchors']) == 2
        assert report['gaps'][0]['kind'] == 'non_advancing_u'
        assert report['gaps'][0]['expected_greater_than'] == 11
        assert report['gaps'][0]['actual'] == final and not report['complete']


def test_invalid_stream_and_arrival_order(tmp_path):
    p = run(tmp_path, [row(1, 'markPrice@1s', {'E': 1, 'p': 'nan'})])
    assert p.returncode != 0
    p = run(tmp_path, [snapshot(2), delta(1, 10, 11, 9)])
    assert p.returncode != 0
