import asyncio
import subprocess
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.cribado_control import CribadoStopped
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.models import LLMRunConfig


@pytest.mark.asyncio
async def test_adapter_reaps_child_before_micro_run_cleanup(tmp_path, monkeypatch):
    import backend

    monkeypatch.chdir(tmp_path)
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    events = []

    async def stage(**kwargs):
        assert kwargs["run_id"] == "independent__iter1"
        events.append("staged")

    async def delete(run_id):
        assert run_id == "independent__iter1"
        assert proc.poll() is not None
        assert proc.wait(timeout=0) == proc.returncode
        events.append("deleted_after_reap")

    def spawn(cmd, **kwargs):
        assert events == ["staged"]
        assert "backend_nautilus.generator.nautilus_batch_worker" in cmd
        assert "independent__iter1" in cmd
        return proc  # Never execute the real Nautilus worker.

    config = ModuleType("backend.config")
    config.NAUTILUS_VENV_PATH = sys.executable
    routes = ModuleType("backend.api.generator_routes")
    routes._nautilus_cache_dir = lambda: tmp_path / "unused-cache"
    monkeypatch.setitem(sys.modules, "backend.config", config)
    monkeypatch.setattr(backend, "config", config, raising=False)
    monkeypatch.setitem(sys.modules, "backend.api.generator_routes", routes)
    monkeypatch.setattr(subprocess, "Popen", spawn)

    iterator = StrategyIterator.__new__(StrategyIterator)
    iterator._run = LLMRunConfig(
        run_id="independent", strategy_brief="synthetic",
        date_from="2026-01-01", date_to="2026-01-10",
    )
    iterator._cfg = DesignerConfig(
        features=GeneratorFeatures(exploration_progress_v1=True)
    )
    iterator._stop_flag = asyncio.Event()
    iterator._stop_flag.set()
    iterator._storage = SimpleNamespace(
        _db=SimpleNamespace(_path=str(tmp_path / "unused.db")),
        save_manual_run_config=AsyncMock(side_effect=stage),
        delete_run=AsyncMock(side_effect=delete),
    )
    try:
        with pytest.raises(CribadoStopped):
            await iterator._eval_via_nautilus_subprocess(
                yaml_dict_local={"name": "synthetic"},
                strategy_name="synthetic",
                iteration=1,
                output_dir=str(tmp_path),
            )
        assert events == ["staged", "deleted_after_reap"]
        iterator._storage.delete_run.assert_awaited_once()
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
