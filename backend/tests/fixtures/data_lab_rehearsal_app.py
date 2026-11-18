"""Test-only loopback servers; not the Data application or production ingress."""
import argparse
import asyncio
import os
import socket
import time
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, WebSocket

from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder


def data_app(data_dir: str) -> FastAPI:
    recorder = DepthL2RawRecorder(data_dir=data_dir, max_gb=0, buffer_size=1)
    capturing = True

    @asynccontextmanager
    async def lifespan(_app):
        assert await recorder.start()
        yield
        await recorder.shutdown()

    app = FastAPI(lifespan=lifespan)

    @app.get('/health')
    async def health():
        return {'pid': os.getpid(), 'recorder': recorder.is_running}

    @app.post('/finish')
    async def finish():
        nonlocal capturing
        capturing = False
        return await recorder.stop()

    @app.websocket('/synthetic')
    async def synthetic(ws: WebSocket):
        await ws.accept()
        sequence = 0
        while capturing:
            # Each client acknowledgement requests another synthetic diff.
            await ws.receive_text()
            if not capturing:
                break
            sequence += 1
            diff = {'timestamp': 1768478400000 + sequence, 'first_update_id': sequence,
                    'final_update_id': sequence, 'prev_final_update_id': sequence - 1,
                    'bids': [[50000, 1]], 'asks': [[50001, 1]]}
            recorder.on_depth(diff)
            await ws.send_json({'sequence': sequence})

    return app


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('role', choices=['data', 'lab'])
    parser.add_argument('port_file')
    parser.add_argument('data_dir')
    parser.add_argument('--gate')
    args = parser.parse_args()
    if args.role == 'lab':
        from backend.lab_app import app

        @app.middleware('http')
        async def test_pid(request, call_next):
            response = await call_next(request)
            response.headers['X-Rehearsal-Pid'] = str(os.getpid())
            return response
    else:
        app = data_app(args.data_dir)
    if args.gate:
        gate = Path(args.gate)
        ready = gate.with_suffix('.ready')
        staging = gate.with_suffix('.ready.staging')
        staging.write_text(str(os.getpid()), encoding='ascii')
        os.replace(staging, ready)
        deadline = time.monotonic() + 30
        while not gate.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError('test bind gate was not released')
            time.sleep(0.02)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    sock.listen(128)
    port_file = Path(args.port_file)
    staging = port_file.with_suffix('.staging')
    staging.write_text(str(sock.getsockname()[1]), encoding='ascii')
    os.replace(staging, port_file)
    uvicorn.Server(uvicorn.Config(app, log_level='warning', lifespan='on')).run(sockets=[sock])
