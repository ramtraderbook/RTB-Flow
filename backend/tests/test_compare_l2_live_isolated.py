"""Synthetic only: never invoke the live CLI with a valid destination."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import compare_l2_live_isolated as probe


def wire(tmp_path, name, *, offset=0, ids=(10, 11, 12), changed='2.000', span=600_000_000_000):
    path = tmp_path / name
    bid = [[str(i), '1.000'] for i in range(1, 21)]
    ask = [[str(i), '1'] for i in range(21, 41)]
    rows = []

    def row(kind, ns, **kw):
        rows.append(dict(kind=kind, connection=1, utc_ns=ns + 500,
                         monotonic_ns=ns + offset, **kw))

    def update(u, pu, ns, bids):
        fields = dict(U=pu, u=u, pu=pu, E=u, T=u)
        row('ws_message', ns, **fields,
            raw=json.dumps(dict(e='depthUpdate', s='BTCUSDT', b=bids, a=[], **fields)))

    row('ws_open', 1, url=probe.WS_URL)
    update(ids[0], ids[0]-1, 2, [])
    row('rest_request', 3, url=probe.REST_URL)
    row('rest_response', 4, status=200, lastUpdateId=ids[0],
        raw=json.dumps(dict(lastUpdateId=ids[0], bids=bid, asks=ask)))
    update(ids[1], ids[0], 5, [['20', changed]])
    update(ids[2], ids[1], span+5, [['19', '0']])
    row('ws_close', span+10, reason='duration_elapsed')
    path.write_text(''.join(json.dumps(r)+'\n' for r in rows), encoding='ascii')
    return path


def test_exact_ids_decimal_and_no_interior_matching(tmp_path):
    a = probe.replay_wire(wire(tmp_path, 'a', ids=(10, 11, 13)), strict_post_seed=True)
    b = probe.replay_wire(wire(tmp_path, 'b', ids=(10, 12, 13), changed='2.001'), strict_post_seed=True)
    result = probe.compare(a, b, 0, 10**12)
    assert result['shared'] == result['mismatches'] == 1
    assert result['rtb_only'] == result['witness_only'] == 1
    assert result['matched'] == 0
    assert result['details'][0]['u'] == 13
    assert result['details'][0]['rtb']['bids'][0] == ('20', '2.000')


def test_no_overlap_never_counts_as_match(tmp_path):
    a = probe.replay_wire(wire(tmp_path, 'a'), strict_post_seed=True)
    b = probe.replay_wire(wire(tmp_path, 'b'), strict_post_seed=True)
    result = probe.compare(a, b, 100, 99)
    assert result == dict(shared=0, matched=0, mismatches=0, insufficient_depth=0,
                          rtb_only=0, witness_only=0, details=[], matched_span_seconds=0.0,
                          interior_missing_final_ids=0, first_shared_u=None, last_shared_u=None)


def parquet_fixture(base, checkpoint_qty):
    import pyarrow as pa
    import pyarrow.parquet as pq
    dates = '1970-01-01'
    bid = list(range(20, 0, -1))
    ask = list(range(21, 41))

    def book(ts, qty):
        return dict(timestamp=ts, bid_prices=bid, bid_qtys=[qty]+[1.]*19,
                    ask_prices=ask, ask_qtys=[1.]*20, last_u=ts)

    def write(kind, rows):
        target = base / kind / dates / 'shard.parquet'
        target.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pylist(rows), target)

    write('checkpoint', [book(10, 1.), book(11, checkpoint_qty)])
    write('diff', [dict(timestamp=11, U=10, u=11, pu=10, bid_prices=[20], bid_qtys=[2.],
                        ask_prices=[], ask_qtys=[]),
                   dict(timestamp=12, U=11, u=12, pu=11, bid_prices=[19], bid_qtys=[0.],
                        ask_prices=[], ask_qtys=[])])


def test_segment_cannot_hide_checkpoint_drift(tmp_path):
    raw = probe.inspect_wire(wire(tmp_path, 'rtb'), strict_post_seed=False)
    base = tmp_path / 'recording'
    parquet_fixture(base, 2.001)
    audit = dict(checkpoint_checks=0, checkpoint_mismatches=0, checkpoint_details=[])
    assert [state.u for state in probe.replay_parquet(base, raw, audit)] == [10, 11, 12]
    assert audit['checkpoint_checks'] == audit['checkpoint_mismatches'] == 1
    assert audit['checkpoint_details'][0]['u'] == 11


def test_mocked_transport_runs_actual_rtb_recorder(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, 'SECONDS', 0.4)
    monkeypatch.setattr(probe, 'disk_guard', lambda *_: None)
    rest_seen = asyncio.Event()
    bids = [[str(i), '1'] for i in range(1, 21)]
    asks = [[str(i), '1'] for i in range(21, 41)]

    async def rest(journal):
        journal.write('rest_request', url=probe.REST_URL)
        journal.write('rest_response', raw=json.dumps(dict(lastUpdateId=10, bids=bids, asks=asks)),
                      lastUpdateId=10, status=200)
        rest_seen.set()
        return 10, dict((float(p), float(q)) for p, q in bids), dict((float(p), float(q)) for p, q in asks)

    class Stream:
        async def __aenter__(self):
            self.index = 0
            return self

        async def __aexit__(self, *_):
            pass

        async def recv(self):
            self.index += 1
            if self.index == 2:
                await rest_seen.wait()
            if self.index > 3:
                await asyncio.Future()
            i = self.index
            return json.dumps(dict(e='depthUpdate', s='BTCUSDT', U=8+i, u=9+i,
                                   pu=8+i, T=i*5001, E=i*5001,
                                   b=[['20', f'1.0000{i}']], a=[]))

    monkeypatch.setattr(probe, 'ws_connect', Stream)
    monkeypatch.setattr(probe, 'rest_seed', rest)
    journal = tmp_path / 'rtb-wire.jsonl'
    with journal.open('xb', buffering=0) as f:
        meta = asyncio.run(probe.capture_rtb(tmp_path, probe.WireWriter(journal, f)))
    assert set(meta) == {'aligned_at', 'bridge', 'snapshot', 'last_u', 'ws_messages', 'diffs', 'checkpoints'}
    assert {k: v for k, v in meta.items() if k != 'aligned_at'} == dict(
        bridge=10, snapshot=10, last_u=12, ws_messages=3, diffs=2, checkpoints=3)
    raw = probe.inspect_wire(journal, strict_post_seed=False)
    audit = dict(checkpoint_checks=0, checkpoint_mismatches=0, checkpoint_details=[])
    assert [s.u for s in probe.replay_parquet(tmp_path / probe.BASE, raw, audit)] == [10, 11, 12]
    assert audit == dict(checkpoint_checks=2, checkpoint_mismatches=0, checkpoint_details=[], diffs=2, checkpoints=3)
    assert not (tmp_path / probe.BASE / '.writer_lock').exists()


def test_read_only_recheck_and_same_size_tamper(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(probe, 'SECONDS', 1)
    monkeypatch.setattr(probe, 'MIN_OVERLAP', 0.9)
    monkeypatch.setattr(probe, 'session_path', lambda _: tmp_path)
    monkeypatch.setattr(probe, 'run_pair', lambda _: pytest.fail('offline must not start capture'))
    wire(tmp_path, 'rtb-wire.jsonl', span=10**9)
    witness = tmp_path / 'witness'
    witness.mkdir()
    journal = wire(witness, 'capture.jsonl', span=10**9)
    meta = dict(schema=1, status='complete', symbol='BTCUSDT', requested_seconds=1,
                ws_url=probe.WS_URL, rest_url=probe.REST_URL, last_u=12, snapshot_last_update_id=10,
                bridge_final_u=11, ws_messages=3, file=dict(path=journal.name, **probe.digest(journal)))
    (witness / 'manifest.json').write_text(json.dumps(meta))
    (tmp_path / 'rtb.json').write_text(json.dumps(dict(snapshot=10, bridge=10, last_u=12, ws_messages=3,
                                                     diffs=2, checkpoints=2, aligned_at=[4, 504])))
    parquet_fixture(tmp_path / probe.BASE, 2.)
    seal = dict(schema=1, artifacts=probe.artifacts(tmp_path), sources={
        'scripts/capture_l2_witness.py': dict(sha256=probe.WITNESS_HASH)})
    (tmp_path / 'seal.json').write_text(json.dumps(seal))
    args = ['recheck', '--session', str(tmp_path)]
    assert probe.main(args) == 0
    out = capsys.readouterr()
    report = json.loads(out.out)
    assert out.err == '' and report['status'] == 'pass' and report['failures'] == []
    assert report['aligned_overlap_seconds'] == 1
    assert report['comparison']['shared'] == report['comparison']['matched'] == 2
    assert report['parquet']['checkpoint_checks'] == 1
    assert not (tmp_path / 'report.json').exists()
    assert probe.artifacts(tmp_path) == seal['artifacts']
    journal.write_bytes(journal.read_bytes().replace(b'2.000', b'2.001'))
    assert probe.main(args) == 1
    out = capsys.readouterr()
    assert out.out == ''
    assert out.err == 'Comparison incomplete: ValueError: artifact hash/inventory or source pin mismatch\n'


@pytest.mark.parametrize('args, message', [([], 'a subcommand is required'),
    (['live', '--session', 'D:/Temp/rtb-l2-not-run'], '--capture-live is required')])
def test_explicit_opt_in(args, message):
    path = Path(probe.__file__)
    done = subprocess.run([sys.executable, '-B', str(path), *args], capture_output=True, text=True)
    assert done.returncode == 2
    assert done.stdout == ''
    assert message in done.stderr
