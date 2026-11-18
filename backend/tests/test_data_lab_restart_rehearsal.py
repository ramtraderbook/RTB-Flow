"""Synthetic loopback continuity only; not a browser or production rehearsal."""
import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pandas as pd
import pytest
from websockets.legacy.client import connect


SOURCE_ROOT = Path(__file__).resolve().parents[2]
SHARD = re.compile(r'^\d{13}-\d{13}\.\d+(?:-\d+)?\.parquet$')


def require_isolated_archive(tmp_path):
    if os.environ.get('RTB_SYNTHETIC_REHEARSAL') != '1':
        pytest.skip('opt in with RTB_SYNTHETIC_REHEARSAL=1 in an isolated source archive')
    for path in (SOURCE_ROOT, tmp_path.resolve()):
        assert not any(os.path.lexists(parent / '.git') for parent in (path, *path.parents)), (
            f'refusing git checkout/worktree execution or scratch: {path}'
        )


@asynccontextmanager
async def server(role, tmp_path, gate=None):
    port_file = tmp_path / f'{role}-{time.monotonic_ns()}.port'
    env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP') if key in os.environ}
    env.update({'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONNOUSERSITE': '1'})
    executable = sys.executable
    if sys.platform == 'win32' and sys.prefix != sys.base_prefix:
        # Bypass the venv redirector so Popen owns the real server PID.
        executable = getattr(sys, '_base_executable', None)
        if not executable:
            raise RuntimeError('Cannot launch a rehearsal server with stable PID ownership')
        env['__PYVENV_LAUNCHER__'] = sys.executable
    args = [executable, '-B', '-m', 'backend.tests.fixtures.data_lab_rehearsal_app',
            role, str(port_file), str(tmp_path / 'recording')]
    if gate is not None:
        args += ['--gate', str(gate)]
    with subprocess.Popen(args, cwd=SOURCE_ROOT, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            yield process, port_file
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    await asyncio.to_thread(process.wait, timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    await asyncio.to_thread(process.wait, timeout=10)


async def wait_file(path, process):
    deadline = time.monotonic() + 30
    while not path.exists():
        assert process.poll() is None, f'child exited: {process.returncode}'
        assert time.monotonic() < deadline, f'child did not publish {path.name}'
        await asyncio.sleep(0.05)
    return path.read_text(encoding='ascii')


async def wait_health(client, url, pid=None):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            response = await client.get(url, timeout=1)
            if response.status_code == 200:
                if pid is not None:
                    assert response.headers.get('X-Rehearsal-Pid') == str(pid)
                return response.json()
        except httpx.TransportError:
            pass
        await asyncio.sleep(0.05)
    raise AssertionError(f'health deadline: {url}')


async def wait_count(received, count, producer):
    deadline = time.monotonic() + 10
    while len(received) < count:
        if producer.done():
            await producer
            raise AssertionError('synthetic stream ended')
        assert time.monotonic() < deadline, 'synthetic stream stalled'
        await asyncio.sleep(0.01)


def shards(diff_dir):
    return [p for p in diff_dir.rglob('*.parquet') if SHARD.fullmatch(p.name)]


def test_lab_restart_preserves_synthetic_stream_and_recorder(tmp_path):
    require_isolated_archive(tmp_path)

    async def exercise():
        received = []
        async with server('data', tmp_path) as (data, data_file), server('lab', tmp_path) as (lab, lab_file):
            data_port = int(await wait_file(data_file, data))
            lab_port = int(await wait_file(lab_file, lab))
            data_url = f'http://127.0.0.1:{data_port}'
            lab_url = f'http://127.0.0.1:{lab_port}'
            async with httpx.AsyncClient(trust_env=False) as client:
                identity = await wait_health(client, data_url + '/health')
                assert identity == {'pid': data.pid, 'recorder': True}
                assert (await wait_health(client, lab_url + '/api/lab/health', lab.pid))['service'] == 'rtb-flow-lab'
                # A pre-connected loopback socket bypasses proxy settings even on websockets 12.
                sock = await asyncio.to_thread(socket.create_connection, ('127.0.0.1', data_port), 10)
                async with connect(f'ws://127.0.0.1:{data_port}/synthetic', sock=sock, open_timeout=10) as ws:
                    stopping = asyncio.Event()

                    async def feed():
                        while not stopping.is_set():
                            await ws.send('next')
                            message = await asyncio.wait_for(ws.recv(), timeout=10)
                            received.append(json.loads(message)['sequence'])
                            await asyncio.sleep(0.02)

                    producer = asyncio.create_task(feed())
                    try:
                        await wait_count(received, 3, producer)
                        deadline = time.monotonic() + 10
                        diff_dir = tmp_path / 'recording' / 'btcusdt' / 'depth_l2_raw' / 'diff'
                        while not shards(diff_dir):
                            assert time.monotonic() < deadline, 'no final-named pre-restart shard'
                            await asyncio.sleep(0.05)
                        before = pd.read_parquet(shards(diff_dir)[0])
                        assert not before.empty and int(before.iloc[0]['u']) in received
                        # This is an abrupt owned-process kill, not a graceful shutdown test.
                        lab.kill()
                        await asyncio.to_thread(lab.wait, timeout=10)
                        with pytest.raises(ConnectionRefusedError):
                            await asyncio.wait_for(asyncio.open_connection('127.0.0.1', lab_port), timeout=3)
                        before_downtime = len(received)
                        await wait_count(received, before_downtime + 3, producer)
                        assert data.poll() is None
                        gate = tmp_path / 'replacement.release'
                        async with server('lab', tmp_path, gate) as (replacement, replacement_file):
                            assert replacement.pid != lab.pid
                            assert int(await wait_file(gate.with_suffix('.ready'), replacement)) == replacement.pid
                            assert not replacement_file.exists()
                            during_start = len(received)
                            await wait_count(received, during_start + 3, producer)
                            assert replacement.poll() is None and not replacement_file.exists()
                            gate.write_text('release', encoding='ascii')
                            replacement_port = int(await wait_file(replacement_file, replacement))
                            replacement_url = f'http://127.0.0.1:{replacement_port}/api/lab/health'
                            assert (await wait_health(client, replacement_url, replacement.pid))['service'] == 'rtb-flow-lab'
                            after_restart = len(received)
                            await wait_count(received, after_restart + 3, producer)
                            assert await wait_health(client, data_url + '/health') == identity
                        stopping.set()
                        await asyncio.wait_for(producer, timeout=10)
                        result = (await client.post(data_url + '/finish', timeout=20)).json()
                        assert result['status'] == 'stopped'
                        assert result['session_diffs'] == len(received)
                        rows = pd.concat([pd.read_parquet(path) for path in shards(diff_dir)], ignore_index=True).sort_values('u')
                        expected = list(range(1, len(received) + 1))
                        assert received == expected
                        assert rows['U'].tolist() == expected
                        assert rows['u'].tolist() == expected
                        assert rows['pu'].tolist() == [n - 1 for n in expected]
                    finally:
                        producer.cancel()
                        try:
                            await producer
                        except asyncio.CancelledError:
                            pass
    asyncio.run(exercise())
