"""Contracts for opt-in Lab AI and Data's preserved snapshot."""
import os
import subprocess
import sys
import json


def _routes(**env):
    code = ("import json; from backend.lab_app import create_lab_app; "
            "print(json.dumps([r.path for r in create_lab_app().routes]))")
    result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True,
                            text=True, check=True, env={**os.environ, **env})
    return json.loads(result.stdout.splitlines()[-1])


def test_gather_market_inputs_matches_snapshot_only_inputs():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import patch

    from backend.ai_analysis.module import AIAnalysisModule

    with patch("backend.ai_analysis.module.LLMAnalysisClient"):
        module = AIAnalysisModule(registry=None, dom_store=SimpleNamespace(
            get_indicators=lambda: {"dom_levels": []},
        ))
    module.collector = SimpleNamespace(collect=lambda: {
        "price_last": 60000, "data_gaps": [], "used_indicators": ["price_last"],
        "omitted_indicators": [],
    })
    module._get_uptime = lambda: 42.0

    async def compare():
        snapshot, dom, walls = await module._gather_market_inputs()
        expected = await module.get_snapshot_only(include_persistence=True)
        assert snapshot == expected["snapshot"]
        assert dom == expected["dom_analysis"]
        assert walls == expected["persistent_walls"] is None
        assert snapshot["system_uptime_hours"] == 42.0

    asyncio.run(compare())


def test_data_and_lab_generate_equivalent_requests_and_history():
    import asyncio
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from unittest.mock import patch
    from backend.ai_analysis.module import AIAnalysisModule
    from backend.api.lab_ai import LabAIAnalysisModule

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 1, tzinfo=timezone.utc)

    from tempfile import TemporaryDirectory
    from pathlib import Path
    from backend.storage.database import Database

    class Provider:
        def __init__(self):
            self.calls = []
        async def analyze(self, system, user, model_id=None, temperature=None):
            self.calls.append((system, user, model_id, temperature))
            return SimpleNamespace(text='test', model='fake', provider='fake', input_tokens=1,
                output_tokens=1, total_tokens=2, estimated_cost_usd=0, latency_ms=0,
                temperature=temperature)

    async def run():
        with TemporaryDirectory() as directory:
            db1 = Database(str(Path(directory) / 'data.db'))
            db2 = Database(str(Path(directory) / 'lab.db'))
            try:
                await db1.connect()
                await db2.connect()
                data = AIAnalysisModule(None, SimpleNamespace(get_indicators=lambda: {'dom_levels': []}), db=db1)
                data.collector = SimpleNamespace(collect=lambda: {'price_last': 60000, 'data_gaps': [],
                    'used_indicators': ['price_last'], 'omitted_indicators': [], 'collected_at': '2026-01-01T00:00:00+00:00'})
                data._get_uptime = lambda: 42.0
                payload = await data.get_snapshot_only(include_persistence=True)
                class Client:
                    async def fetch(self):
                        return payload
                lab = LabAIAnalysisModule(db2, Client())
                data.claude_client, lab.claude_client = Provider(), Provider()
                await data.generate_analysis('context', model='fake', temperature=0.5)
                await lab.generate_analysis('context', model='fake', temperature=0.5)
                assert data.claude_client.calls == lab.claude_client.calls
                rows1 = await db1.load_ai_analysis_history()
                rows2 = await db2.load_ai_analysis_history()
                assert len(rows1) == len(rows2) == 1
                assert rows1 == rows2
            finally:
                await db1.close()
                await db2.close()

    with patch('backend.ai_analysis.module.datetime', Clock), patch('backend.ai_analysis.prompt_builder.datetime', Clock), patch('backend.ai_analysis.response_parser.datetime', Clock), patch('backend.ai_analysis.module.LLMAnalysisClient'):
        asyncio.run(run())


def test_lab_snapshot_transport_failures_return_503_no_store(monkeypatch):
    import asyncio
    import time
    import httpx
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.ai_analysis import routes
    from backend.api.lab_ai import DataSnapshotClient, LabAIAnalysisModule

    class ResponseStream(httpx.AsyncByteStream):
        def __init__(self, body, slow=False):
            self.body, self.slow = body, slow
        async def __aiter__(self):
            if self.slow:
                await asyncio.sleep(6)
            yield self.body

    cases = [
        (200, b'{}', False),
        (200, b'{"snapshot":{},"dom_analysis":{},"persistent_walls":null}', False),
        (200, b'{"snapshot":{"price_last":0},"dom_analysis":{},"persistent_walls":null}', False),
        (200, b'{"snapshot":{"price_last":-1},"dom_analysis":{},"persistent_walls":null}', False),
        (200, b'{"snapshot":{"price_last":NaN},"dom_analysis":{},"persistent_walls":null}', False),
        (200, b'{"snapshot":{"price_last":true},"dom_analysis":{},"persistent_walls":null}', False),
        (200, b'not json', False),
        (200, b'[]', False),
        (200, b'{"snapshot":[],"dom_analysis":{},"persistent_walls":null}', False),
        (200, b'{"snapshot":{"price_last":60000},"dom_analysis":[],"persistent_walls":null}', False),
        (200, b'{"snapshot":{"price_last":60000},"dom_analysis":{},"persistent_walls":[]}', False),
        (200, b'{"snapshot":{"price_last":60000},"dom_analysis":{}}', False),
        (200, b'x' * (2 * 1024 * 1024 + 1), False),
        (302, b'{}', False),
    ]
    original_client = httpx.AsyncClient
    monkeypatch.setattr('backend.ai_analysis.module.LLMAnalysisClient', lambda: None)
    for status, body, slow in cases:
        requests = []
        async def handle(request):
            requests.append(request)
            return httpx.Response(status, headers={'location': 'http://example.invalid/'},
                                  stream=ResponseStream(body, slow))
        def client_factory(**kwargs):
            assert kwargs == {'trust_env': False, 'follow_redirects': False, 'timeout': 25.0}
            return original_client(transport=httpx.MockTransport(handle), **kwargs)
        monkeypatch.setattr('backend.api.lab_ai.httpx.AsyncClient', client_factory)
        module = LabAIAnalysisModule(None, DataSnapshotClient(8000))
        routes.set_ai_module(module)
        app = FastAPI()
        app.include_router(routes.lab_router)
        try:
            start = time.monotonic()
            with TestClient(app) as client:
                response = client.post('/api/analysis/generate')
            elapsed = time.monotonic() - start
            assert response.status_code == 503
            assert response.content == b'{"detail":"Data market inputs unavailable"}'
            assert response.headers['cache-control'] == 'no-store'
            assert len(requests) == 1
            assert requests[0].headers['accept-encoding'] == 'identity'
            assert str(requests[0].url) == 'http://127.0.0.1:8000/api/analysis/snapshot?include_persistence=true'
            if slow:
                assert 4.8 <= elapsed < 6
        finally:
            routes.set_ai_module(None)


def test_lab_no_key_precedes_unavailable_data(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.ai_analysis import routes
    from backend.ai_analysis.routes import DataInputsUnavailable
    from backend.api.lab_ai import LabAIAnalysisModule
    from backend.config import settings

    class Unavailable:
        def __init__(self):
            self.calls = 0

        async def fetch(self):
            self.calls += 1
            raise DataInputsUnavailable()

    app = FastAPI()
    app.include_router(routes.lab_router)
    try:
        with TestClient(app) as client:
            for key, detail, expected_calls in (
                ('', 'Módulo AI no inicializado', 0),
                ('dummy', 'Data market inputs unavailable', 1),
            ):
                monkeypatch.setattr(settings, 'ai_analysis_zen_api_key', key)
                data = Unavailable()
                routes.set_ai_module(LabAIAnalysisModule(None, data))
                response = client.post('/api/analysis/generate')
                assert response.status_code == 503
                assert response.json() == {'detail': detail}
                assert data.calls == expected_calls
    finally:
        routes.set_ai_module(None)


def test_lab_data_failure_allows_immediate_retry():
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.ai_analysis import routes
    from backend.ai_analysis.routes import DataInputsUnavailable
    from backend.api.lab_ai import LabAIAnalysisModule

    class Data:
        calls = 0
        async def fetch(self):
            self.calls += 1
            if self.calls == 1:
                raise DataInputsUnavailable()
            return {'snapshot': {'price_last': 60000, 'data_gaps': []},
                    'dom_analysis': {}, 'persistent_walls': None}
    class Provider:
        calls = 0
        async def analyze(self, *args, **kwargs):
            self.calls += 1
            return SimpleNamespace(text='test', model='fake', provider='fake', input_tokens=1,
                output_tokens=1, total_tokens=2, estimated_cost_usd=0, latency_ms=0, temperature=None)
    data, provider = Data(), Provider()
    module = LabAIAnalysisModule(None, data)
    module.claude_client = provider
    app = FastAPI()
    app.include_router(routes.lab_router)
    routes.set_ai_module(module)
    try:
        with TestClient(app) as client:
            first = client.post('/api/analysis/generate')
            assert first.status_code == 503
            assert first.json() == {'detail': 'Data market inputs unavailable'}
            assert provider.calls == 0
            assert module.get_last_analysis() is None
            second = client.post('/api/analysis/generate')
            assert second.status_code == 200
            assert provider.calls == 1 and data.calls == 2
    finally:
        routes.set_ai_module(None)


def test_lab_scorecard_degrades_without_rest(monkeypatch):
    import asyncio
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from backend.api.lab_ai import LabAIAnalysisModule

    class Client:
        async def fetch(self):
            return {'snapshot': {'price_last': 60000, 'data_gaps': []},
                    'dom_analysis': {}, 'persistent_walls': None}
    class Provider:
        async def analyze(self, *args, **kwargs):
            return SimpleNamespace(text='test', model='fake', provider='fake', input_tokens=1,
                output_tokens=1, total_tokens=2, estimated_cost_usd=0, latency_ms=0, temperature=None)
    monkeypatch.setattr('backend.ai_analysis.module.LLMAnalysisClient', Provider)
    module = LabAIAnalysisModule(None, Client())
    assert module._rest_client is None
    async def run():
        first = await module.generate_analysis(use_memory=True)
        assert first['prev_scorecard'] is None
        module._last_analysis = {
            'generated_at': datetime.now(timezone.utc).isoformat(),
            'executive': {'direction': 'LARGOS', 'entry': '59000', 'stop_loss': '58000'},
            'scorecard_anchor': {'price_last': 59000},
        }
        second = await module.generate_analysis(use_memory=True)
        assert second['prev_scorecard']['mode'] == 'discrete'
    asyncio.run(run())


def test_data_generate_existing_error_responses_are_unchanged():
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from backend.ai_analysis import routes
    from backend.ai_analysis.claude_client import (
        AnalysisError, AnalysisInProgressError, AnalysisConfigError, AnalysisRateLimitError,
        AnalysisTimeoutError, AnalysisConnectionError,
    )

    class Module:
        def __init__(self, progress=False, throttle=0, error=None):
            self.progress, self.throttle, self.error = progress, throttle, error
        def is_analysis_in_progress(self):
            return self.progress
        def get_throttle_remaining(self):
            return self.throttle
        async def generate_analysis(self, **kwargs):
            raise self.error

    cases = [
        (Module(progress=True), 409, 'Análisis ya en progreso. Espere que termine antes de solicitar otro.'),
        (Module(throttle=12), 429, 'Throttle activo. Espera 12s antes de generar otro análisis.'),
        (Module(error=AnalysisInProgressError('busy')), 409, 'busy'),
        (Module(error=AnalysisConfigError('config')), 503, 'config'),
        (Module(error=AnalysisRateLimitError('rate')), 429, 'rate'),
        (Module(error=AnalysisTimeoutError('timeout')), 504, 'timeout'),
        (Module(error=AnalysisConnectionError('connection')), 502, 'connection'),
        (Module(error=AnalysisError('analysis')), 500, 'analysis'),
        (Module(error=ValueError('other')), 500, 'Error interno: other'),
        (Module(error=HTTPException(status_code=418, detail='teapot')), 500, 'Error interno: 418: teapot'),
    ]
    app = FastAPI()
    app.include_router(routes.router)
    try:
        with TestClient(app) as client:
            for module, status, detail in cases:
                routes.set_ai_module(module)
                response = client.post('/api/analysis/generate')
                assert response.status_code == status
                assert response.content == json.dumps({'detail': detail}, ensure_ascii=False, separators=(',', ':')).encode()
                if module.throttle:
                    assert response.headers['retry-after'] == '12'
    finally:
        routes.set_ai_module(None)


def test_ai_klines_private_route_contract(monkeypatch):
    import asyncio
    import httpx
    from types import SimpleNamespace
    from fastapi import FastAPI
    from backend.api.data_ai_inputs import mount_data_ai_inputs

    calls = []
    class Rest:
        async def get_klines(self, **kwargs):
            calls.append(kwargs)
            if kwargs['start_ms'] == 99:
                raise RuntimeError('upstream')
            return [[1, '2', '3', '4']]

    async def run():
        app = FastAPI()
        monkeypatch.delenv('RTB_DATA_AI_INPUTS', raising=False)
        mount_data_ai_inputs(app, SimpleNamespace(rest_client=Rest()))
        assert '/api/data/v1/ai/klines' not in [r.path for r in app.routes]
        monkeypatch.setenv('RTB_DATA_AI_INPUTS', '1')
        mount_data_ai_inputs(app, SimpleNamespace(rest_client=Rest()))
        assert '/api/data/v1/ai/klines' not in app.openapi()['paths']
        transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 1234))
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            path = '/api/data/v1/ai/klines'
            params = {'interval': '15m', 'limit': 1000, 'start_ms': 1, 'end_ms': 100}
            response = await client.get(path, params=params)
            assert response.status_code == 200 and response.json() == [[1, '2', '3', '4']]
            assert response.headers['cache-control'] == 'no-store'
            assert calls == [params]
            for patch in ({'interval': 'bad'}, {'limit': 0}, {'limit': 1001},
                          {'limit': '1.5'}, {'start_ms': 'x'}, {'start_ms': 101}):
                response = await client.get(path, params={**params, **patch})
                assert response.status_code == 422
                assert response.headers['cache-control'] == 'no-store'
            response = await client.get(path, params={**params, 'start_ms': 99})
            assert response.status_code == 503 and response.headers['cache-control'] == 'no-store'
        transport = httpx.ASGITransport(app=app, client=('192.0.2.1', 1234))
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            response = await client.get(path, params=params, headers={'X-Forwarded-For': '127.0.0.1'})
            assert response.status_code == 403 and response.headers['cache-control'] == 'no-store'
        assert len(calls) == 2
    asyncio.run(run())


def test_snapshot_raw_encoding_rejected(monkeypatch):
    import asyncio
    import httpx
    import pytest
    from backend.api.lab_ai import DataSnapshotClient, DataInputsUnavailable
    original = httpx.AsyncClient
    async def handle(request):
        assert request.headers['accept-encoding'] == 'identity'
        return httpx.Response(200, headers={'content-encoding': 'gzip'}, content=b'not gzip')
    monkeypatch.setattr('backend.api.lab_ai.httpx.AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handle), **kw))
    with pytest.raises(DataInputsUnavailable):
        asyncio.run(DataSnapshotClient(8000).fetch())


def test_klines_client_validates_transport_and_schema(monkeypatch):
    import asyncio
    import httpx
    import pytest
    from backend.api.lab_ai import DataInputsUnavailable, DataKlinesClient

    class Stream(httpx.AsyncByteStream):
        def __init__(self, body, slow): self.body, self.slow = body, slow
        async def __aiter__(self):
            if self.slow: await asyncio.sleep(6)
            yield self.body

    original = httpx.AsyncClient
    cases = [
        (200, b'[[1,"2","3","4"]]', {}, False, True),
        (200, b'{}', {}, False, False),
        (200, b'[1]', {}, False, False),
        (200, b'[]', {}, False, False),
        (200, b'[[1,2,3]]', {}, False, False),
        (200, b'[[1,2,"bad",4]]', {}, False, False),
        (200, b'[[1,2,3,"NaN"]]', {}, False, False),
        (200, b'[[1,2,true,4]]', {}, False, False),
        (200, b'not json', {}, False, False),
        (200, b'x' * (2 * 1024 * 1024 + 1), {}, False, False),
        (200, b'[]', {'content-encoding': 'gzip'}, False, False),
        (302, b'[]', {'location': 'http://example.invalid/'}, False, False),
        (200, b'[]', {}, True, False),
    ]
    async def run():
        for status, body, headers, slow, success in cases:
            calls = []
            async def handle(request):
                calls.append(request)
                return httpx.Response(status, headers=headers, stream=Stream(body, slow))
            def factory(**kw):
                assert kw == {'trust_env': False, 'follow_redirects': False, 'timeout': 5.0}
                return original(transport=httpx.MockTransport(handle), **kw)
            monkeypatch.setattr('backend.api.lab_ai.httpx.AsyncClient', factory)
            client = DataKlinesClient(8000)
            if success:
                assert await client.get_klines('15m', 1000, 1, 2) == [[1, '2', '3', '4']]
            else:
                with pytest.raises(DataInputsUnavailable):
                    await client.get_klines('15m', 1000, 1, 2)
            assert len(calls) == 1
            assert calls[0].headers['accept-encoding'] == 'identity'
            assert str(calls[0].url) == 'http://127.0.0.1:8000/api/data/v1/ai/klines?interval=15m&limit=1000&start_ms=1&end_ms=2'
    asyncio.run(run())


def test_data_clients_have_separate_deadlines(monkeypatch):
    import asyncio
    import httpx
    from backend.api.lab_ai import DataSnapshotClient, DataKlinesClient

    original_client = httpx.AsyncClient
    original_wait_for = asyncio.wait_for
    deadlines = []

    async def wait_for(awaitable, timeout):
        deadlines.append(timeout)
        return await original_wait_for(awaitable, timeout=timeout)

    class Stream(httpx.AsyncByteStream):
        def __init__(self, payload):
            self.payload = payload
        async def __aiter__(self):
            yield json.dumps(self.payload).encode()

    async def handle(request):
        payload = ({'snapshot': {'price_last': 1}, 'dom_analysis': {}, 'persistent_walls': None}
                   if request.url.path.endswith('snapshot') else [[1, '2', '3', '4']])
        return httpx.Response(200, stream=Stream(payload))

    monkeypatch.setattr('backend.api.lab_ai.asyncio.wait_for', wait_for)
    monkeypatch.setattr('backend.api.lab_ai.httpx.AsyncClient',
                        lambda **kw: original_client(transport=httpx.MockTransport(handle), **kw))

    async def run():
        await DataSnapshotClient(8000).fetch()
        await DataKlinesClient(8000).get_klines('15m', 1000, 1, 2)

    asyncio.run(run())
    assert deadlines == [25.0, 5.0]


def test_http_scorecard_and_persisted_parity(monkeypatch):
    import asyncio
    from datetime import datetime, timezone
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    import httpx
    from fastapi import FastAPI
    from backend.ai_analysis import routes
    from backend.ai_analysis.module import AIAnalysisModule
    from backend.api.data_ai_inputs import mount_data_ai_inputs
    from backend.api.lab_ai import DataSnapshotClient, DataKlinesClient, LabAIAnalysisModule
    from backend.storage.database import Database

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 1, tzinfo=timezone.utc)
    class Rest:
        def __init__(self): self.calls = []
        async def get_klines(self, **kw):
            self.calls.append(kw)
            return [[0, '59000', '61000', '57500', '60000']]
    class Provider:
        def __init__(self): self.calls = []
        async def analyze(self, system, user, model_id=None, temperature=None):
            self.calls.append((system, user, model_id, temperature))
            return SimpleNamespace(text='test', model='fake', provider='fake', input_tokens=1,
                output_tokens=1, total_tokens=2, estimated_cost_usd=0, latency_ms=0, temperature=temperature)
    monkeypatch.setenv('RTB_DATA_AI_INPUTS', '1')
    monkeypatch.setattr('backend.ai_analysis.module.datetime', Clock)
    monkeypatch.setattr('backend.ai_analysis.prompt_builder.datetime', Clock)
    monkeypatch.setattr('backend.ai_analysis.response_parser.datetime', Clock)
    monkeypatch.setattr('backend.ai_analysis.module.LLMAnalysisClient', Provider)
    async def run():
        with TemporaryDirectory() as directory:
            db1, db2 = Database(str(Path(directory) / 'data.db')), Database(str(Path(directory) / 'lab.db'))
            try:
                await db1.connect(); await db2.connect()
                rest = Rest()
                data = AIAnalysisModule(None, SimpleNamespace(get_indicators=lambda: {'dom_levels': []}), db=db1, rest_client=rest)
                data.collector = SimpleNamespace(collect=lambda: {'price_last': 60000, 'data_gaps': [], 'used_indicators': [],
                    'omitted_indicators': [], 'collected_at': '2026-01-01T00:00:00+00:00'})
                data._get_uptime = lambda: 42.0
                prior = {'generated_at': '2025-12-31T23:00:00+00:00', 'executive': {'direction': 'LARGOS',
                    'entry': '59000', 'stop_loss': '58000'}, 'scorecard_anchor': {'price_last': 59000}}
                data._last_analysis = prior
                app = FastAPI(); app.include_router(routes.snapshot_router)
                mount_data_ai_inputs(app, SimpleNamespace(rest_client=rest))
                routes.set_ai_module(data)
                original = httpx.AsyncClient
                transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 1234))
                monkeypatch.setattr('backend.api.lab_ai.httpx.AsyncClient', lambda **kw: original(transport=transport, **kw))
                lab = LabAIAnalysisModule(db2, DataSnapshotClient(8000), DataKlinesClient(8000))
                lab._last_analysis = prior
                data.claude_client, lab.claude_client = Provider(), Provider()
                result1 = await data.generate_analysis('context', model='fake', temperature=0.5)
                result2 = await lab.generate_analysis('context', model='fake', temperature=0.5)
                assert result1['prev_scorecard']['sl_hit'] is True
                assert result2['prev_scorecard']['sl_hit'] is True
                assert data.claude_client.calls == lab.claude_client.calls
                assert len(rest.calls) == 2 and rest.calls[0] == rest.calls[1]
                rows1, rows2 = await db1.load_ai_analysis_history(), await db2.load_ai_analysis_history()
                assert len(rows1) == len(rows2) == 1 and rows1 == rows2
            finally:
                routes.set_ai_module(None)
                await db1.close(); await db2.close()
    asyncio.run(run())


def test_lab_generate_fails_closed_when_data_klines_unavailable(monkeypatch):
    import asyncio
    from datetime import datetime, timezone
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    import httpx
    from fastapi import FastAPI
    from backend.ai_analysis import routes
    from backend.api.data_ai_inputs import mount_data_ai_inputs
    from backend.api.lab_ai import DataSnapshotClient, DataKlinesClient, LabAIAnalysisModule
    from backend.storage.database import Database

    class Rest:
        def __init__(self): self.calls = 0
        async def get_klines(self, **kwargs):
            self.calls += 1
            raise RuntimeError('offline')

    class Provider:
        def __init__(self): self.calls = 0
        async def analyze(self, *args, **kwargs):
            self.calls += 1
            return SimpleNamespace(text='test', model='fake', provider='fake', input_tokens=1,
                output_tokens=1, total_tokens=2, estimated_cost_usd=0, latency_ms=0, temperature=None)

    monkeypatch.setenv('RTB_DATA_AI_INPUTS', '1')
    monkeypatch.setattr('backend.ai_analysis.module.LLMAnalysisClient', Provider)
    async def run():
        with TemporaryDirectory() as directory:
            db = Database(str(Path(directory) / 'lab.db'))
            await db.connect()
            try:
                prior = {'generated_at': datetime.now(timezone.utc).isoformat(),
                    'executive': {'direction': 'LARGOS', 'entry': '59000', 'stop_loss': '58000'},
                    'scorecard_anchor': {'price_last': 59000}}
                await db.save_ai_analysis(prior)
                before = await db.load_ai_analysis_history()
                rest = Rest()
                data_app = FastAPI()
                @data_app.get('/api/analysis/snapshot')
                async def snapshot(include_persistence: bool = False):
                    assert include_persistence is True
                    return {'snapshot': {'price_last': 60000, 'data_gaps': []},
                            'dom_analysis': {}, 'persistent_walls': None}
                mount_data_ai_inputs(data_app, SimpleNamespace(rest_client=rest))
                original = httpx.AsyncClient
                transport = httpx.ASGITransport(app=data_app, client=('127.0.0.1', 1234))
                monkeypatch.setattr('backend.api.lab_ai.httpx.AsyncClient', lambda **kw: original(transport=transport, **kw))
                module = LabAIAnalysisModule(db, DataSnapshotClient(8000), DataKlinesClient(8000))
                module._last_analysis = prior
                routes.set_ai_module(module)
                lab_app = FastAPI(); lab_app.include_router(routes.lab_router)
                async with original(transport=httpx.ASGITransport(app=lab_app), base_url='http://lab') as client:
                    response = await client.post('/api/analysis/generate')
                assert response.status_code == 503
                assert response.content == b'{"detail":"Data market inputs unavailable"}'
                assert response.headers['cache-control'] == 'no-store'
                assert rest.calls == 1
                assert module.claude_client.calls == 0
                assert await db.load_ai_analysis_history() == before
                assert module._last_analysis == prior
            finally:
                routes.set_ai_module(None)
                await db.close()
    asyncio.run(run())


def test_all_in_one_rest_failure_still_degrades(monkeypatch):
    import asyncio
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from backend.ai_analysis.module import AIAnalysisModule

    class Rest:
        async def get_klines(self, **kwargs):
            raise RuntimeError('offline')
    class Provider:
        def __init__(self): self.calls = 0
        async def analyze(self, *args, **kwargs):
            self.calls += 1
            return SimpleNamespace(text='test', model='fake', provider='fake', input_tokens=1,
                output_tokens=1, total_tokens=2, estimated_cost_usd=0, latency_ms=0, temperature=None)
    monkeypatch.setattr('backend.ai_analysis.module.LLMAnalysisClient', Provider)
    module = AIAnalysisModule(None, SimpleNamespace(get_indicators=lambda: {'dom_levels': []}), rest_client=Rest())
    module.collector = SimpleNamespace(collect=lambda: {'price_last': 60000, 'data_gaps': []})
    module._last_analysis = {'generated_at': datetime.now(timezone.utc).isoformat(),
        'executive': {'direction': 'LARGOS', 'entry': '59000', 'stop_loss': '58000'},
        'scorecard_anchor': {'price_last': 59000}}
    async def run():
        result = await module.generate_analysis()
        assert result['prev_scorecard']['mode'] == 'discrete'
        assert module.claude_client.calls == 1
    asyncio.run(run())


def test_lab_ai_opt_in_routes():
    disabled = _routes(RTB_LAB_AI='0')
    assert '/api/analysis/generate' not in disabled
    enabled = _routes(RTB_LAB_AI='1', RTB_LAB_AI_DATA_PORT='8000')
    assert set(['/api/analysis/generate', '/api/analysis/last', '/api/analysis/status',
                '/api/analysis/history', '/api/analysis/history/{index}',
                '/api/analysis/reset', '/api/analysis/models']) <= set(enabled)
    assert '/api/analysis/snapshot' not in enabled


def test_lab_ai_rejects_invalid_or_self_referential_data_port():
    code = "from backend.lab_app import create_lab_app; create_lab_app()"
    for port in ('', '0', '65536', 'localhost:8000', '8001'):
        result = subprocess.run(
            [sys.executable, '-B', '-c', code], capture_output=True, text=True,
            env={**os.environ, 'RTB_LAB_AI': '1', 'RTB_LAB_AI_DATA_PORT': port,
                 'RTB_LAB_PORT': '8001'},
        )
        assert result.returncode != 0, port
