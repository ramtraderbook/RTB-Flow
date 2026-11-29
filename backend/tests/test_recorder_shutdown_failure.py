import asyncio

import pytest

from backend.recorder.depth_hf_recorder import DepthHFRecorder
from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder


@pytest.mark.parametrize('kind,running', [('hf', True), ('hf', False), ('l2', True), ('l2', False)])
def test_shutdown_surfaces_final_flush_failure_and_preserves_buffer(tmp_path, kind, running):
    async def exercise():
        cls = DepthHFRecorder if kind == 'hf' else DepthL2RawRecorder
        recorder = cls(data_dir=str(tmp_path), symbol='btcusdt')
        recorder._running = running
        buffer = recorder._buffer if kind == 'hf' else recorder._diff_buffer
        buffer.append({'snapshot': 1})
        async def denied(*args):
            raise PermissionError('Parquet write denied')
        recorder._run_write_parquet_in_executor = denied
        with pytest.raises((OSError, RuntimeError)):
            await recorder.shutdown()
        pending = recorder._buffer if kind == 'hf' else recorder._diff_buffer
        assert list(pending) == [{'snapshot': 1}]
    asyncio.run(exercise())
