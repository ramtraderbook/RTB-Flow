import asyncio
import json
import os
import signal
import sys

import pytest

from backend_nautilus.api import _subprocess_job
from backend_nautilus.campaign import driver as driver_module
from backend_nautilus.campaign.driver import CampaignDriver
from backend_nautilus.campaign.process_identity import ProcessIdentity, SystemProcessProbe
from backend_nautilus.tests.test_campaign_driver import (
    _make_store, _seed_campaign, _seed_candidate_at, _MINTED_HASH, _NOW_MS,
)


def test_default_manager_cancel_does_not_confirm_tree_cleanup(tmp_path, monkeypatch):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    pidfile = tmp_path / 'grandchild.pid'
    script = tmp_path / 'parent.py'
    script.write_text(
        'import pathlib, subprocess, sys, time\n'
        'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])\n'
        f'pathlib.Path({str(pidfile)!r}).write_text(str(p.pid))\n'
        'time.sleep(120)\n', encoding='utf-8')
    monkeypatch.setattr(driver_module, '_BACKTEST_CLI', script)
    monkeypatch.setattr(_subprocess_job, 'resolve_nautilus_python', lambda: sys.executable)
    driver = CampaignDriver(store, campaign_id='camp1', candidate_id='cand1',
                            strategy_name='fixture', strategies_dir=str(tmp_path),
                            results_root=str(tmp_path / 'results'), logs_dir=str(tmp_path / 'logs'))
    grandchild = None

    async def exercise():
        nonlocal grandchild
        task = asyncio.create_task(driver.advance(now_ms=_NOW_MS, poll_interval_s=0.01))
        for _ in range(1000):
            if pidfile.exists():
                grandchild = int(pidfile.read_text())
                break
            if task.done():
                await task
                pytest.fail('parent exited before spawning grandchild')
            await asyncio.sleep(0.01)
        assert grandchild is not None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.1)

    try:
        asyncio.run(exercise())
        assert SystemProcessProbe().identity(grandchild).alive
        row = driver._stage_runs.list_runs('cand1')[0]
        assert row['status'] == 'RUNNING'
        assert json.loads(row['recovery_proof_json'])['cleanup_unconfirmed'] is True
        class DeadOwnerProbe:
            def identity(self, pid):
                return ProcessIdentity(False, None)
        driver._stage_runs.probe = DeadOwnerProbe()
        claim = driver._stage_runs.claim('camp1', 'cand1', 'cribado', 'other',
                                         _MINTED_HASH, 'next', 100)
        assert not claim.acquired and claim.reason == 'cleanup_unconfirmed'
        assert len(driver._stage_runs.list_runs('cand1')) == 1
    finally:
        if grandchild is not None:
            os.kill(grandchild, signal.SIGTERM)
        store.close()
