from backend.api.generator_routes import _full_replay_window


def test_full_replay_window_includes_holdout():
    assert _full_replay_window({'date_from': '2026-03-01', 'date_to': '2026-03-24',
        'holdout_window': {'date_from': '2026-03-25', 'date_to': '2026-03-31'}}) == ('2026-03-01', '2026-03-31')
    assert _full_replay_window({'date_from': 'a', 'date_to': 'b'}) == ('a', 'b')
    assert _full_replay_window({'date_from': 'a', 'date_to': 'b', 'holdout_window': {}}) == ('a', None)
