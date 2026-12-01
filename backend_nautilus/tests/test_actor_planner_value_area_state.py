from backend_nautilus.backtest.actor_planner import IndicatorRef, _actors_for_ref


def test_value_area_state_plans_publisher():
    assert _actors_for_ref(IndicatorRef('general', 'value_area_state', '4h')) == {'VolumeProfileActor'}


def test_existing_vpoc_mapping_is_preserved():
    assert _actors_for_ref(IndicatorRef('general', 'vpoc', '4h')) == {'VolumeProfileActor'}
