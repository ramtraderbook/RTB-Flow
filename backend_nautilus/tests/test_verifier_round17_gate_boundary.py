"""S24: a decimal loss at the configured daily limit in a small account."""
from decimal import Decimal
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R


def test_exact_venue_loss_at_cap_after_flat_restart(tmp_path):
    start = 1000.0
    s, v = R._make(tmp_path, 'LONG', cool=10**7, eo='market', entry=[(5,.1)], lat=20,ack=20)
    s.reconcile_flat_restart(persisted_capital=start)
    D.enter(s, v)
    R._run(s, v, 3_000)
    assert v.pos == .1
    cap = Decimal('34.985')
    gate = ExecutionGate(enabled=True, dry_run=False, max_position_usdt=100000.,
                         max_daily_loss_usdt=float(cap), session_start_equity=start)
    s._config.execution_gate = gate
    R._run(s,v,4_500,49_700.)
    net = sum((1 if o['S'] == 'SELL' else -1) * Decimal(str(q)) * Decimal(str(px))
              - Decimal(str(q)) * Decimal(str(px)) * Decimal('0.0005')
              for _, _, o, q, px in v.trades)
    assert v.pos == 0 and -net == cap
    print('SMALL_GATE',net,'equity',s._native_current_equity,'loss',start-s._native_current_equity,'trip',gate._tripped)
    assert gate._tripped
