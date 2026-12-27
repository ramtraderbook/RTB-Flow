"""S20/S24: incomplete identity cannot silently change filled quantity."""
from itertools import permutations
import pytest
from backend_nautilus.live import episode_ledger as ledger


def trade(tid, ts, side, qty=.05):
    oid = '101' if side == 'BUY' else '102'
    return dict(trade_id=tid, ts=1700000000000000000 + ts * 10**6,
                order_id=oid, cid='cid-'+oid, side=side, qty=qty,
                price=50000., commission=qty*25, commission_currency='USDT')


@pytest.mark.parametrize('case', ['two_distinct', 'three_distinct', 'cancelled_partial', 'partial_aggregate_overlap'])
def test_quantity_and_fee_in_every_delivery_order(case):
    if case == 'two_distinct':
        leg, proof, truth = [('11', .05), ('generated-1', .05)], None, .10
    elif case == 'three_distinct':
        leg, proof, truth = [('11', .05), ('12', .05), ('generated-1', .05)], None, .15
    elif case == 'cancelled_partial':
        # .20 submitted, .10 executed and the remainder cancelled. One
        # recovered slice overlaps the authentic report; the other is new.
        leg, proof, truth = [('11', .05), ('generated-1', .05), ('generated-2', .05)], .10, .10
    else:
        # The lookup repaired .10 as one slice. Only one of the two .05
        # authentic execution reports has come back at this point.
        leg, proof, truth = [('11', .05), ('generated-1', .10)], .10, .10
    entry = [trade(tid, 100+i*100, 'BUY', qty) for i,(tid,qty) in enumerate(leg)]
    exit_ = [trade('2'+tid, 1000+i*100, 'SELL', qty) for i,(tid,qty) in enumerate(leg)]
    failures=[]
    for incoming in permutations(entry+exit_):
        kwargs = {'order_filled_qty': {'101': proof, '102': proof}} if proof else {}
        # A baseline without the proof argument sees the same reports, but
        # cannot ingest cumulative order-fill evidence.
        import inspect
        if 'order_filled_qty' not in inspect.signature(ledger.build_ledger).parameters:
            kwargs = {}
        result = ledger.build_ledger(incoming, [], venue_net=0., fee_rate=.0005, **kwargs)
        facts = [(x['entry_qty'], x['exit_qty']) for x in result['episodes']]
        if len(facts) != 1 or facts[0] != pytest.approx((truth, truth)) or result['result_total'] != pytest.approx(-truth * 50):
            failures.append((facts, result['result_total'], result['incomplete_reason']))
    print(case, 'failed', len(failures), 'of', len(list(permutations(entry+exit_))), 'sample:', failures[:1])
    assert not failures, failures[:1]
