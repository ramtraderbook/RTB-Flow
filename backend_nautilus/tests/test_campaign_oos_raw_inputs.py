"""Duplicate keys must not survive the raw Campaign approval boundaries."""
import asyncio
import hashlib
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from backend_nautilus.api import campaign_actions as actions
from backend_nautilus.campaign.intake import prepare
from backend_nautilus.tests.test_campaign_intake_cli import BRIEF, YAML

POLICY = {'version': 1, 'min_trades': 10, 'min_total_pnl_haircut_exclusive': 0}


def test_approval_raw_duplicate_keys_fail_before_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    calls = []
    monkeypatch.setattr(actions, '_ensure_exists', lambda **kwargs: None)
    monkeypatch.setattr(actions, '_db_path', lambda: tmp_path / 'unused.db')
    def checkpoint(db, config, campaign, candidate, path, digest, now):
        calls.append(json.loads(Path(path).read_text(encoding='utf-8')))
        return {'accepted': True}
    monkeypatch.setattr(actions, 'approve_checkpoint', checkpoint)
    app = FastAPI()
    app.include_router(actions.router)
    operation = app.openapi()['paths']['/api/campaigns/{campaign_id}/candidates/{candidate_id}/approve-parameters']['post']
    assert operation['requestBody']['required'] is True
    url = '/api/campaigns/c/candidates/d/approve-parameters'
    policy = json.dumps(POLICY)
    duplicate = '{"config_id":"cfg","params":{"campaign_oos_policy":null,"campaign_oos_policy":' + policy + '},"expected_yaml_sha256":"digest"}'
    valid = json.dumps({'config_id': 'cfg', 'params': {'campaign_oos_policy': POLICY}, 'expected_yaml_sha256': 'digest'})
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('127.0.0.1', 1234)), base_url='http://test') as client:
            headers = {'Host': 'localhost', 'X-RTB-Campaign-Action': '1', 'Content-Type': 'application/json'}
            denied = await client.post(url, content=duplicate, headers={**headers, 'X-RTB-Campaign-Action': '0'})
            rejected = await client.post(url, content=duplicate, headers=headers)
            accepted = await client.post(url, content=valid, headers=headers)
            return denied, rejected, accepted
    denied, rejected, accepted = asyncio.run(run())
    assert denied.status_code == 403
    assert rejected.status_code == 422 and 'duplicate' in rejected.text
    assert accepted.status_code == 200 and accepted.json() == {'accepted': True}
    assert calls == [{'campaign_oos_policy': POLICY}]


def test_duplicate_brief_policy_is_rejected():
    raw = json.dumps(BRIEF).replace('"parameters": {}', '"parameters": {"campaign_oos_policy": null, "campaign_oos_policy": ' + json.dumps(POLICY) + '}')
    with pytest.raises(ValueError, match='duplicate'):
        prepare('example', YAML, hashlib.sha256(YAML).hexdigest(), raw.encode())
