from count_trade_dispatch import summarize_pair_order


def test_pair_order_and_interposed_callback():
    report = summarize_pair_order([
        ['other', 'extras', 'velocity'],
        ['extras', 'interposed', 'velocity'],
        ['unrelated'],
    ])
    assert report == {
        'observed_ticks': 2,
        'consecutive_occurrences': 1,
        'counterexample': ['extras', 'interposed', 'velocity'],
    }
