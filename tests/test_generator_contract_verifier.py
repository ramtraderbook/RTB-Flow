import asyncio
import hashlib
import sqlite3
from unittest.mock import AsyncMock

import pytest
from backend.llm.exceptions import LLMTimeoutError
from backend.llm.retry import retry_llm, retry_timeout_observer
from backend.tests.generator.strategy_intent_test_helpers import request_payload
from backend.tests.generator.test_strategy_intent_api import route_client
from test_generator_feed_admission import storage


def test_guardless_timeout_with_observer(monkeypatch):
    class Timeout(LLMTimeoutError):
        @property
        def usage(self):
            pytest.fail('unguarded usage lookup')

    error = Timeout('original')
    seen = []
    monkeypatch.setattr('backend.llm.retry.asyncio.sleep', AsyncMock())

    @retry_llm(max_retries=2)
    async def generate():
        raise error

    token = retry_timeout_observer.set(lambda: seen.append('timeout'))
    try:
        with pytest.raises(Timeout) as caught:
            asyncio.run(generate())
        assert caught.value is error
        assert seen == ['timeout', 'timeout']
    finally:
        retry_timeout_observer.reset(token)


def test_empty_admission_conflict_does_not_write(storage, tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path))
    client, routes = route_client(storage)
    monkeypatch.setattr(routes, 'build_allowed_catalog_from_registry', lambda **kw: {})
    excluded = {}
    monkeypatch.setattr(routes, '_feed_exclusions', lambda *args: excluded.copy())
    body = {'strategy_request': request_payload(mode='staged', ambiguities=['pending'])}
    endpoint = '/api/generator/llm/runs'
    assert client.post(endpoint, json=body).status_code == 200
    db = tmp_path / 'runs.db'

    def digest():
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in (db, db.with_suffix('.db-wal')) if p.exists()}

    before = digest()
    excluded['oi'] = {'missing_count': 1, 'first_missing': '2025-12-01'}
    rejected = client.post(endpoint, json=body)
    assert rejected.status_code == 409
    assert rejected.json() == {'detail': 'idempotency_key is already bound to different executable configuration'}
    assert before and digest() == before


@pytest.mark.asyncio
async def test_unrelated_rejection_storage_still_fail_soft(storage, caplog):
    conn = storage._db._conn
    await conn.execute("CREATE TRIGGER reject_probe BEFORE INSERT ON llm_iterations "
                       "BEGIN SELECT RAISE(FAIL, 'probe-storage-failure'); END")
    args = ('probe', 1, 'test', '', 'parse', None, 'fail_parse')
    await storage.save_rejected_strategy(*args)
    assert 'probe-storage-failure' in caplog.text
    with pytest.raises(sqlite3.IntegrityError, match='^probe-storage-failure$'):
        await storage.save_rejected_strategy(*args, raise_on_error=True)
