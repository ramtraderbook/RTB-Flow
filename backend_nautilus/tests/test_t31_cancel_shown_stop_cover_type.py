"""S6/S24: only an accepted reduce-only STOP_MARKET lets a shown stop be cancelled."""
from types import SimpleNamespace
import pytest
from backend_nautilus.tests import test_verifier_round8 as R8
from nautilus_trader.adapters.binance.futures.schemas.account import BinanceFuturesAlgoOrder

@pytest.mark.parametrize('kind,extra,covers', [
    ('TAKE_PROFIT_MARKET', dict(quantity='0.1', reduceOnly=True), False),
    ('STOP', dict(quantity='0.1', reduceOnly=True), False),
    ('STOP_MARKET', dict(quantity='0.1', reduceOnly=False), False),
    ('STOP_MARKET', dict(quantity='0.1', reduceOnly=True, algoStatus='CANCELED'), False),
    ('STOP_MARKET', dict(quantity='0.1', reduceOnly=True, side='BUY'), False),
    ('STOP_MARKET', dict(quantity='0.05', reduceOnly=True), False),
    ('STOP_MARKET', dict(quantity='0.1', reduceOnly=True), True),
    ('STOP_MARKET', dict(closePosition=True), True),
])
def test_rest_cancel_requires_an_actual_covering_stop(tmp_path, kind, extra, covers):
    s,v=R8._make(tmp_path,'LONG',cool=10**7)
    rec=s._live_mass_status_reconciler
    gone='late-stop'; rec._final_absence_cids.add(gone)
    late=BinanceFuturesAlgoOrder(1,gone,'CONDITIONAL','STOP_MARKET','BTCUSDT','SELL',quantity='0.1',reduceOnly=True,algoStatus='NEW')
    fields=dict(side='SELL',algoStatus='NEW'); fields.update(extra)
    other=BinanceFuturesAlgoOrder(2,'other-algo','CONDITIONAL',kind,'BTCUSDT',**fields)
    cancel=[]
    async def cancel_algo_order(**kwargs): cancel.append(kwargs['client_algo_id'])
    v.cancel_algo_order=cancel_algo_order
    rec._cancel_shown_after_absence([], [late,other], [SimpleNamespace(positionAmt='0.1')])
    v.pump()
    assert cancel == ([gone] if covers else [])
