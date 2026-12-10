"""True-WFO forward evidence safety."""
import hashlib
import json

from backend_nautilus.campaign import true_wfo


def _seal(value):
    raw = json.dumps(value).encode()
    return raw, hashlib.sha256(raw).hexdigest()


def test_open_forward_position_is_inconclusive():
    metrics, metrics_hash = _seal({'native_open_trades': 1})
    trades, trades_hash = _seal([])
    result = true_wfo.forward_trade_integrity(metrics, metrics_hash, trades, trades_hash, holding_bound_days=1)
    assert result == {'ok': False, 'reason': 'open position at forward window end (entry time not exported)'}


def test_forward_evidence_requires_verified_hashes_and_bounded_trades():
    metrics, mh = _seal({'native_open_trades': 0})
    trades, th = _seal([{'entry_time': 1704067200000, 'exit_time': 1704240000000}])
    assert not true_wfo.forward_trade_integrity(metrics, mh, trades, th, holding_bound_days=1)['ok']
    assert not true_wfo.forward_trade_integrity(metrics, '0' * 64, trades, th, holding_bound_days=3)['ok']
    assert true_wfo.forward_trade_integrity(metrics, mh, trades, th, holding_bound_days=3)['ok']
