"""Lab AI consumer of Data's market snapshot; no market connection of its own."""

import asyncio
import json
import math
import os
from contextlib import asynccontextmanager

import httpx
from backend.ai_analysis.module import AIAnalysisModule
from backend.ai_analysis.routes import DataInputsUnavailable, set_ai_module
from backend.api.lab_generator import resolve_lab_db_path
from backend.storage.database import Database


def lab_ai_data_port():
    raw = os.environ.get("RTB_LAB_AI_DATA_PORT", "")
    if not raw.isascii() or not raw.isdecimal():
        raise ValueError("RTB_LAB_AI_DATA_PORT must be a decimal port")
    port = int(raw)
    lab_port = int(os.environ.get("RTB_LAB_PORT") or "8001")
    if not 1 <= port <= 65535 or port == lab_port:
        raise ValueError("RTB_LAB_AI_DATA_PORT must be a valid non-Lab port")
    return port


async def _get_data_json(url, params=None, *, timeout=5.0):
    async def request():
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client:
            async with client.stream('GET', url, params=params, headers={'Accept-Encoding': 'identity'}) as response:
                response.raise_for_status()
                if response.headers.get('content-encoding', 'identity').strip().lower() != 'identity':
                    raise ValueError('encoded response')
                body = bytearray()
                async for chunk in response.aiter_raw():
                    body.extend(chunk)
                    if len(body) > 2 * 1024 * 1024:
                        raise ValueError('response too large')
        return json.loads(body)
    return await asyncio.wait_for(request(), timeout=timeout)


class DataSnapshotClient:
    def __init__(self, port):
        self.port = port

    async def fetch(self):
        try:
            # Data's persistent-wall analysis has a 20 second budget.
            payload = await _get_data_json(f'http://127.0.0.1:{self.port}/api/analysis/snapshot?include_persistence=true', timeout=25.0)
            snapshot = payload.get('snapshot') if isinstance(payload, dict) else None
            price = snapshot.get('price_last') if isinstance(snapshot, dict) else None
            if (not snapshot or type(price) not in (int, float) or not math.isfinite(price) or price <= 0
                    or not isinstance(payload.get('dom_analysis'), dict)
                    or 'persistent_walls' not in payload
                    or (payload['persistent_walls'] is not None and not isinstance(payload['persistent_walls'], dict))):
                raise ValueError('invalid snapshot')
            return payload
        except Exception as exc:
            raise DataInputsUnavailable() from exc


class DataKlinesClient:
    def __init__(self, port):
        self.port = port

    async def get_klines(self, interval, limit, start_ms, end_ms):
        try:
            payload = await _get_data_json(f'http://127.0.0.1:{self.port}/api/data/v1/ai/klines',
                                           params={'interval': interval, 'limit': limit, 'start_ms': start_ms, 'end_ms': end_ms})
            if not isinstance(payload, list) or not payload:
                raise ValueError('invalid klines')
            for row in payload:
                if not isinstance(row, list) or len(row) < 4:
                    raise ValueError('invalid kline row')
                for value in row[2:4]:
                    if type(value) not in (str, int, float) or not math.isfinite(float(value)):
                        raise ValueError('invalid kline high/low')
            return payload
        except Exception as exc:
            raise DataInputsUnavailable() from exc


class LabAIAnalysisModule(AIAnalysisModule):
    def __init__(self, db, client, klines_client=None):
        super().__init__(registry=None, dom_store=None, state=None, db=db, rest_client=klines_client)
        self.client = client

    def _rollback_data_inputs_throttle(self):
        return True

    async def _gather_market_inputs(self):
        payload = await self.client.fetch()
        return payload["snapshot"], payload["dom_analysis"], payload["persistent_walls"]


@asynccontextmanager
async def ai_lifespan(app):
    db = getattr(app.state, "generator_db", None)
    owned = db is None
    if owned:
        db = Database(resolve_lab_db_path())
    try:
        if owned:
            await db.connect_existing()
        port = lab_ai_data_port()
        module = LabAIAnalysisModule(db, DataSnapshotClient(port), DataKlinesClient(port))
        await module.initialize()
        set_ai_module(module)
        yield
    finally:
        set_ai_module(None)
        if owned:
            await db.close()
