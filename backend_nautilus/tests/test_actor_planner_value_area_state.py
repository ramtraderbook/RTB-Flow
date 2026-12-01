import pytest

from backend_nautilus.backtest.actor_planner import IndicatorRef, _actors_for_ref


def test_value_area_state_plans_publisher():
    assert _actors_for_ref(IndicatorRef('general', 'value_area_state', '4h')) == {'VolumeProfileActor'}


@pytest.mark.parametrize('tf', ['4h', '1D', '1W', '1M', '6M', '1Y'])
def test_published_value_area_timeframes_plan_vp(tf):
    assert _actors_for_ref(IndicatorRef('general', 'value_area_state', tf)) == {'VolumeProfileActor'}


@pytest.mark.parametrize('tf', ['5m', '15m', '1h'])
def test_unpublished_value_area_timeframes_do_not_plan_vp(tf):
    assert _actors_for_ref(IndicatorRef('general', 'value_area_state', tf)) == set()


def test_existing_vpoc_mapping_is_preserved():
    assert _actors_for_ref(IndicatorRef('general', 'vpoc', '4h')) == {'VolumeProfileActor'}
