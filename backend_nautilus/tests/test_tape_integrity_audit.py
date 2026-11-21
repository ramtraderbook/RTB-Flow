import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from scripts.audit_backtest_inputs import main

DAY = '2026-03-10'
START = 1773100800000


def save(root, kind, rows, sharded=False):
    base = root / 'btcusdt' / ('aggTrades' if kind == 'agg_trade' else f'depth_l2_raw/{kind}')
    path = base / DAY / 'part.parquet' if sharded else base / f'{DAY}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path, index=False)
    return path


def trades(ids=(1, 2, 3), timestamps=None, quantities=None):
    timestamps = timestamps or [START + i for i in range(len(ids))]
    quantities = quantities or [1.0] * len(ids)
    return [dict(timestamp=t, price=100.0, quantity=q, is_buyer_maker=False, agg_trade_id=i)
            for t, q, i in zip(timestamps, quantities, ids)]


def run(root, out, l2=False):
    args = ['--data-dir', str(root), '--from', DAY, '--to', DAY, '--output', str(out)]
    if l2:
        args.append('--l2')
    code = main(args)
    quality = json.loads((out / 'data_quality.json').read_text())
    return code, quality


def level():
    return dict(bid_prices=[100.0], bid_qtys=[1.0], ask_prices=[101.0], ask_qtys=[1.0])


def checkpoint(t, u):
    return dict(timestamp=START+t, last_u=u, **level())


def diff(t, u, pu):
    return dict(timestamp=START+t, U=u, u=u, pu=pu, **level())


@pytest.mark.parametrize('ids,timestamps,quantities,code,ties', [
    ((1, 2, 3), None, None, 0, 0),
    ((1, 2, 3), [START, START, START+1], None, 0, 1),
    ((1, 1, 2), None, None, 1, 0),
    ((1, 2, 3), None, [1.0, -1.0, 1.0], 1, 0),
])
def test_trade_integrity(tmp_path, ids, timestamps, quantities, code, ties):
    path = save(tmp_path / 'data', 'agg_trade', trades(ids, timestamps, quantities))
    before = hashlib.sha256(path.read_bytes()).digest()
    actual, report = run(tmp_path / 'data', tmp_path / 'out')
    assert actual == code
    assert report['status'] == ('PASS' if code == 0 else 'FAIL')
    assert report['days'][0]['timestamp_ties'] == ties
    assert hashlib.sha256(path.read_bytes()).digest() == before


def test_recorder_checkpoints_do_not_reset_healthy_sequence(tmp_path):
    root = tmp_path / 'data'
    save(root, 'agg_trade', trades())
    save(root, 'checkpoint', [checkpoint(10, 10), checkpoint(17, 15)])
    save(root, 'diff', [diff(15, 11, 10), diff(20, 12, 11), diff(25, 13, 12)])
    code, report = run(root, tmp_path / 'out', True)
    assert code == 0 and report['l2']['diffs_applied'] == 3


def test_l2_source_order_across_shards(tmp_path):
    root = tmp_path / 'data'
    save(root, 'agg_trade', trades())
    save(root, 'checkpoint', [checkpoint(1, 10)])
    path = save(root, 'diff', [diff(20, 12, 11)], True)
    pd.DataFrame([diff(15, 11, 10)]).to_parquet(path.with_name('z.parquet'), index=False)
    code, report = run(root, tmp_path / 'out', True)
    assert code == 1 and report['l2']['issues']


def test_l2_gap_before_snapshot_and_recovery(tmp_path):
    root = tmp_path / 'data'
    paths = [save(root, 'agg_trade', trades()),
             save(root, 'checkpoint', [checkpoint(10, 10), checkpoint(30, 30)], True),
             save(root, 'diff', [diff(5, 9, 8), diff(15, 11, 10), diff(20, 20, 19), diff(25, 21, 20), diff(35, 31, 30)])]
    before = [p.read_bytes() for p in paths]
    code, report = run(root, tmp_path / 'out', True)
    assert code == 1
    segments = report['l2']['segments']
    assert segments[0]['reason'] == 'before_snapshot'
    assert any(s['status'] == 'INVALID_GAP' and s['reason'] == 'pu_discontinuity' for s in segments)
    assert segments[-1]['status'] == 'NO_DATA' and segments[-2]['status'] == 'VALID'
    assert report['l2']['diffs_applied'] == 2
    assert [p.read_bytes() for p in paths] == before


def test_tie_with_decreasing_id_fails(tmp_path):
    save(tmp_path / 'data', 'agg_trade', trades((2, 1, 3), [START, START, START + 1]))
    code, report = run(tmp_path / 'data', tmp_path / 'out')
    assert code == 1 and report['status'] == 'FAIL'
    assert report['days'][0]['ties_id_nondecreasing'] is False


def test_nan_price_and_missing_column_fail(tmp_path):
    rows = trades()
    rows[1]['price'] = float('nan')
    save(tmp_path / 'a', 'agg_trade', rows)
    code, report = run(tmp_path / 'a', tmp_path / 'out_a')
    assert code == 1 and report['days'][0]['price_nan'] == 1
    rows = [{k: v for k, v in r.items() if k != 'is_buyer_maker'} for r in trades()]
    save(tmp_path / 'b', 'agg_trade', rows)
    code, report = run(tmp_path / 'b', tmp_path / 'out_b')
    assert code == 1 and report['days'][0]['missing_columns'] == ['is_buyer_maker']


def test_before_snapshot_alone_is_declared_not_failed(tmp_path):
    root = tmp_path / 'data'
    save(root, 'agg_trade', trades())
    save(root, 'checkpoint', [checkpoint(10, 10)], True)
    save(root, 'diff', [diff(15, 11, 10), diff(20, 12, 11)])
    code, report = run(root, tmp_path / 'out', True)
    assert code == 0 and report['status'] == 'PASS'
    segments = report['l2']['segments']
    assert segments[0]['status'] == 'INVALID_GAP' and segments[0]['reason'] == 'before_snapshot'
    assert segments[-1]['status'] == 'NO_DATA' and segments[-2]['status'] == 'VALID' and report['l2']['gaps'] == 0


def test_cross_day_id_continuity_reported(tmp_path):
    root = tmp_path / 'data'
    base = root / 'btcusdt' / 'aggTrades'
    base.mkdir(parents=True)
    pd.DataFrame(trades((1, 2, 3))).to_parquet(base / '2026-03-10.parquet', index=False)
    nxt = [dict(r, timestamp=r['timestamp'] + 86_400_000) for r in trades((7, 8, 9))]
    pd.DataFrame(nxt).to_parquet(base / '2026-03-11.parquet', index=False)
    code = main(['--data-dir', str(root), '--from', '2026-03-10', '--to', '2026-03-11',
                 '--output', str(tmp_path / 'out')])
    report = json.loads((tmp_path / 'out' / 'data_quality.json').read_text())
    assert code == 1
    assert report['cross_day_id_continuity'] == [{
        'previous_day': '2026-03-10', 'day': '2026-03-11', 'previous_last_id': 3,
        'first_id': 7, 'continuous': False}]


def test_unavailable_and_determinism(tmp_path):
    root = tmp_path / 'data'
    path = save(root, 'agg_trade', trades())
    before = path.read_bytes()
    code, report = run(root, tmp_path / 'out1', True)
    assert code == 0 and report['l2']['status'] == 'UNAVAILABLE'
    assert run(root, tmp_path / 'out2', True)[0] == 0
    for name in ('data_quality.json', 'source_manifest.json'):
        assert (tmp_path / 'out1' / name).read_bytes() == (tmp_path / 'out2' / name).read_bytes()
    assert path.read_bytes() == before


def test_missing_day(tmp_path):
    (tmp_path / 'data').mkdir()
    code, report = run(tmp_path / 'data', tmp_path / 'out')
    assert code == 3 and report['status'] == 'UNKNOWN'


def test_committed_fixture(tmp_path):
    root = Path(__file__).parent / 'fixtures' / 'data'
    code, report = run(root, tmp_path / 'out')
    assert code in (0, 1)
    assert report['quote_source'] == 'synthetic_from_aggTrades'
    assert report['spread_observed'] is False


@pytest.mark.parametrize('change', ['zero', 'empty', 'missing_id', 'fractional_id', 'nan_id', 'jump', 'decrease', 'outside', 'day_end', 'seconds', 'fractional_ts', 'maker'])
def test_invalid_trade_cases(tmp_path, change):
    rows = trades()
    if change == 'zero': rows[0]['quantity'] = 0
    if change == 'missing_id':
        for row in rows: del row['agg_trade_id']
    if change == 'fractional_id': rows[1]['agg_trade_id'] = 1.5
    if change == 'nan_id': rows[1]['agg_trade_id'] = float('nan')
    if change == 'jump': rows[1]['agg_trade_id'] = 5
    if change == 'decrease': rows[1]['agg_trade_id'] = 0
    if change == 'outside': rows[0]['timestamp'] -= 1
    if change == 'day_end': rows[0]['timestamp'] = START + 86400000
    if change == 'seconds': rows[0]['timestamp'] = START // 1000
    if change == 'fractional_ts': rows[0]['timestamp'] += 0.5
    if change == 'maker': rows[0]['is_buyer_maker'] = 'false'
    root = tmp_path / 'data'
    if change == 'empty':
        path = save(root, 'agg_trade', rows)
        pd.DataFrame(rows).iloc[:0].to_parquet(path, index=False)
    elif change == 'maker':
        for row in rows: row['is_buyer_maker'] = 'false'
        save(root, 'agg_trade', rows)
    else: save(root, 'agg_trade', rows)
    code, report = run(root, tmp_path / 'out')
    assert code == (3 if change == 'missing_id' else 1)


@pytest.mark.parametrize('change', ['stale_pu', 'levels', 'length', 'sequence', 'float_sequence', 'order'])
def test_invalid_l2_cases(tmp_path, change):
    root = tmp_path / 'data'
    save(root, 'agg_trade', trades())
    cp = checkpoint(10, 10)
    rows = [diff(15, 11, 10), diff(20, 12, 11)]
    if change == 'stale_pu': rows[0].update(U=9, u=9, pu=8)
    if change == 'levels': cp['bid_qtys'] = [float('nan')]
    if change == 'length': cp['bid_qtys'] = []
    if change == 'sequence': rows[0]['U'] = 12
    if change == 'float_sequence':
        for row in rows: row['U'] = float(row['U'])
    if change == 'order': rows.reverse()
    save(root, 'checkpoint', [cp])
    save(root, 'diff', rows)
    code, report = run(root, tmp_path / 'out', True)
    assert code == 1
    assert report['l2']['gaps'] or report['l2']['issues']


def test_usdm_futures_u_jump_with_continuous_pu_passes_and_flags_replay_lane(tmp_path):
    """Real recorder pattern: Binance USD-M futures chains pu == previous u while
    U jumps past previous u + 1, plus periodic checkpoints whose last_u is
    already ahead. Continuous per Binance -> PASS, but the raw-L2 replay lane's
    Spot-style U == previous_u + 1 rule was dropped from the replay lanes, which
    now share the auditor's state machine, so no replay-lane rejection exists."""
    root = tmp_path / 'data'
    save(root, 'agg_trade', trades())
    jump = [dict(diff(11, 20, 10), U=15), dict(diff(12, 30, 20), U=25), dict(diff(14, 31, 30), U=31)]
    save(root, 'checkpoint', [checkpoint(10, 10), checkpoint(13, 30)], True)
    save(root, 'diff', jump)
    code, report = run(root, tmp_path / 'out', True)
    l2 = report['l2']
    assert code == 0 and report['status'] == 'PASS'
    assert l2['gaps'] == 0 and l2['diffs_applied'] == 3
    assert 'replay_lane_rejects' not in l2
    assert l2['continuity_rule'] == 'binance_usdm_futures_pu_equals_previous_u'


def test_diffs_folded_into_snapshot_are_dropped_not_gaps(tmp_path):
    """Binance local-book procedure: events with u <= snapshot lastUpdateId are
    already in the snapshot and are dropped; continuity (pu == previous u)
    starts with the first later event. Real recorder checkpoints show this
    pattern every ~5 s."""
    root = tmp_path / 'data'
    save(root, 'agg_trade', trades())
    save(root, 'checkpoint', [checkpoint(10, 20)], True)
    save(root, 'diff', [diff(10, 19, 18), diff(10, 20, 19), diff(11, 21, 20), diff(12, 22, 21)])
    code, report = run(root, tmp_path / 'out', True)
    l2 = report['l2']
    assert code == 0 and report['status'] == 'PASS'
    assert l2['diffs_stale'] == 2 and l2['diffs_applied'] == 2 and l2['gaps'] == 0
