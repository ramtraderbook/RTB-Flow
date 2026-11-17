"""Proposed by independent verifier mwl77x51-3l-6oqj: stop precedence over a child that already exited."""
import asyncio
import subprocess
import sys

import pytest

from backend.generator.llm_designer.cribado_control import (
    CribadoStopped,
    wait_for_cribado,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", [False, True])
async def test_confirmed_child_exit_stop_precedence(tmp_path, stopped):
    proc = subprocess.Popen(
        [sys.executable, "-c", "raise SystemExit(7)"],
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert await asyncio.to_thread(proc.wait, timeout=5) == 7
        flag = asyncio.Event()
        if stopped:
            flag.set()
            with pytest.raises(CribadoStopped):
                await wait_for_cribado(proc, flag)
        else:
            assert await wait_for_cribado(proc, flag) == 7
        assert proc.wait(timeout=0) == 7
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
