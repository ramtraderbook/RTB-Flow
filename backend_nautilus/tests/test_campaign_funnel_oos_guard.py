import sqlite3

import pytest

from backend_nautilus.campaign.funnel import FunnelStore
from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

from backend_nautilus.campaign.errors import OosRevealNotEligibleError
from backend_nautilus.tests.test_campaign_funnel_driver import (
    _setup, _screen_all, _NOW_MS,
)


def test_non_winner_cannot_reserve_oos(tmp_path):
    db, store, funnel = _setup(tmp_path)
    try:
        _screen_all(tmp_path, store, funnel)
        digest = store.get_candidate_full('c')['yaml_sha256']
        with pytest.raises(OosRevealNotEligibleError):
            store.reveal_oos_window(campaign_id='camp1', candidate_id='c', yaml_sha256=digest, ts_ms=_NOW_MS)
        assert store.get_oos_status('camp1') == (False, False)
        # Persist a winner as if selected by Replay; selection is tested elsewhere.
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE campaign_funnels SET status='WINNER', winner_candidate_id='a' WHERE campaign_id='camp1'")
        digest = store.get_candidate_full('a')['yaml_sha256']
        assert len(store.reveal_oos_window(campaign_id='camp1', candidate_id='a', yaml_sha256=digest, ts_ms=_NOW_MS)) == 2
    finally:
        store.close()


def test_legacy_multi_candidate_without_funnel_is_refused(tmp_path):
    db, store = _make_store(tmp_path)
    try:
        _seed_campaign(db, 'camp1')
        for cid in ('a', 'b'):
            _seed_candidate_at(db, 'camp1', cid, 'MINTED')
        digest = store.get_candidate_full('a')['yaml_sha256']
        with pytest.raises(OosRevealNotEligibleError):
            store.reveal_oos_window(campaign_id='camp1', candidate_id='a', yaml_sha256=digest, ts_ms=_NOW_MS)
        assert store.get_oos_status('camp1') == (False, False)
    finally:
        store.close()


def test_preexisting_reservation_cannot_be_consumed_without_winner(tmp_path):
    db, store = _make_store(tmp_path)
    try:
        _seed_campaign(db, 'camp1')
        _seed_candidate_at(db, 'camp1', 'a', 'MINTED')
        digest = store.get_candidate_full('a')['yaml_sha256']
        store.reveal_oos_window(campaign_id='camp1', candidate_id='a', yaml_sha256=digest, ts_ms=_NOW_MS)
        # Model an old reservation written before the funnel guard existed.
        FunnelStore(db)
        with sqlite3.connect(db) as conn:
            conn.execute("INSERT INTO campaign_funnels VALUES ('camp1', 'funnel-v1', 2, 'OPEN', NULL, NULL, 1)")
        with pytest.raises(OosRevealNotEligibleError):
            store.bind_oos_verdict(campaign_id='camp1', candidate_id='a', verdict='PASS', gate_result_id=None)
        assert store.get_oos_status('camp1') == (True, False)
    finally:
        store.close()
