"""Private, opt-in Data market inputs for Lab AI."""

import ipaddress
import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

_INTERVALS = frozenset({'1m', '3m', '5m', '15m', '30m', '1h', '2h', '4h', '6h', '8h', '12h', '1d', '3d', '1w', '1M'})
_HEADERS = {'Cache-Control': 'no-store'}


def mount_data_ai_inputs(app: FastAPI, state) -> None:
    if os.environ.get('RTB_DATA_AI_INPUTS') != '1':
        return

    @app.get('/api/data/v1/ai/klines', include_in_schema=False)
    async def ai_klines(request: Request):
        try:
            peer = ipaddress.ip_address(request.client.host) if request.client else None
            if peer is not None and getattr(peer, 'ipv4_mapped', None):
                peer = peer.ipv4_mapped
            if peer is None or not peer.is_loopback:
                return JSONResponse({'detail': 'Direct loopback access required'}, status_code=403, headers=_HEADERS)
        except ValueError:
            return JSONResponse({'detail': 'Direct loopback access required'}, status_code=403, headers=_HEADERS)
        try:
            query = request.query_params
            interval = query['interval']
            values = [query[name] for name in ('limit', 'start_ms', 'end_ms')]
            if interval not in _INTERVALS or any(not value.isascii() or not value.isdecimal() for value in values):
                raise ValueError('invalid parameters')
            limit, start_ms, end_ms = map(int, values)
            if not 1 <= limit <= 1000 or start_ms > end_ms:
                raise ValueError('invalid parameters')
        except (KeyError, ValueError):
            return JSONResponse({'detail': 'Invalid klines parameters'}, status_code=422, headers=_HEADERS)
        try:
            if state.rest_client is None:
                raise RuntimeError('REST client unavailable')
            result = await state.rest_client.get_klines(interval=interval, limit=limit, start_ms=start_ms, end_ms=end_ms)
            return JSONResponse(result, headers=_HEADERS)
        except Exception:
            return JSONResponse({'detail': 'Data klines unavailable'}, status_code=503, headers=_HEADERS)
