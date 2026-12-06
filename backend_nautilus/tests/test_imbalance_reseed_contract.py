import pytest
from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor
from backend_nautilus.registry.adapter import RegistryAdapter


@pytest.fixture(params=['python', 'native'])
def imbalance_reseed(request, tmp_path):
    if request.param == 'native':
        mod = pytest.importorskip('backend_nautilus.indicators.native_engine_actor')
        actor = mod.NativeEngineActor(RegistryAdapter(), data_dir=tmp_path, slot='imbalance')
    else:
        actor = ImbalanceActor(RegistryAdapter(), data_dir=tmp_path)

    def seed(price):
        return actor.seed_from_aggtrades(
            [dict(timestamp=1, price=price, quantity=1., is_buyer_maker=False)],
            replay_start_ms=300_000, timeframes=('5m',),
        ).calculator

    return seed


def test_imbalance_reseed_does_not_change_previous_result(imbalance_reseed):
    first = imbalance_reseed(95_000.)
    second = imbalance_reseed(95_010.)
    assert first.get_all_indicators('5m')['imbalance_buy_zones_5m'][0]['price'] == 95_000.
    assert second.get_all_indicators('5m')['imbalance_buy_zones_5m'][0]['price'] == 95_010.


def test_imbalance_reseed_calculator_exposes_current_indicators(imbalance_reseed):
    result = imbalance_reseed(95_000.)
    for i in range(5):
        result.add_trade(dict(price=95_000.+10*i, quantity=1., is_buyer_maker=False))
    assert result.get_current_indicators('5m')['imbalance_dominant_live_5m'] == 'BUY'
