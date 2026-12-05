from decimal import Decimal as D
import pytest
from candlefeed_book_state import Book


def book():
    return Book({D('100'): D('1'), D('250'): D('2')}, {D('400'): D('3'), D('599'): D('4')}, 10, 100)


def test_bridge_buffer_and_repeat():
    b = book()
    assert b.sample(100) is None
    assert b.apply(1, 9, 0, 10, []) is None
    b.apply(9, 10, 8, 20, [('bid', D('250'), D('2'))])
    assert b.sample(99) is None
    r = b.sample(100)
    assert r.bids == ((200, D('2')), (100, D('1')))
    assert r.asks == ((400, D('3')),)
    assert b.sample(100) == r


def test_adjacent_delete_and_continuity():
    b = book(); b.apply(11, 11, 10, 101, [])
    b.apply(12, 12, 11, 102, [('bid', D('250'), D('0'))])
    assert b.sample(102).bids == ((100, D('1')),)
    with pytest.raises(ValueError): b.apply(13, 13, 9, 103, [])
    with pytest.raises(ValueError): b.sample(104)


def test_invalid_clock_conflicts_cross_and_empty():
    for event in [(12, 12, 11, 99, []), (12, 12, 11, 102, [('bid', D('250'), D('1')), ('bid', D('250'), D('3'))]), (12, 12, 11, 102, [('bid', D('500'), D('1'))]), (12, 12, 11, 102, [('ask', D('400'), D('0')), ('ask', D('599'), D('0'))])]:
        b = book(); b.apply(11, 11, 10, 101, [])
        with pytest.raises(ValueError): b.apply(*event)
        with pytest.raises(ValueError): b.sample(102)


def test_bounds_and_twenty():
    bids = {D(i * 100): D('0.1') for i in range(1, 26)}
    asks = {D(i * 100): D('0.2') for i in range(30, 56)}
    b = Book(bids, asks, 1, 0); b.apply(1, 1, 0, 0, [('bid', D('50'), D('100')), ('ask', D('5600'), D('100'))])
    r = b.sample(0)
    assert len(r.bids) == len(r.asks) == 20
    assert r.bids[0] == (2500, D('0.1')) and r.bids[-1][0] == 600
    assert r.asks[0] == (3000, D('0.2')) and r.asks[-1][0] == 4900


def test_no_complete_bucket_fails():
    b = Book({D('101'): D('1')}, {D('299'): D('1')}, 1, 0)
    b.apply(1, 1, 0, 0, [])
    with pytest.raises(ValueError): b.sample(0)
