"""S6/S7/S8: no silent loss of persisted configuration associations."""
import sqlite3
from fastapi.testclient import TestClient
from backend_nautilus.tests.test_campaign_read_api import context, public_state, inventory


def test_indexes_refuse_orphan_configuration_link(context):
    ctx = context
    with sqlite3.connect(str(ctx['db'])) as writer:
        writer.execute('UPDATE campaign_strategy_links SET config_id = ?', ('f' * 64,))
    before = public_state(ctx), inventory(ctx)
    with TestClient(ctx['app']) as client:
        responses = [client.get('/api/campaigns/' + name)
                     for name in ('library', 'executions', 'results')]
    assert (public_state(ctx), inventory(ctx)) == before
    assert [(r.status_code, r.json()) for r in responses] == [
        (409, {'detail': 'invalid library integrity'})
    ] * 3
