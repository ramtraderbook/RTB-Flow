"""The Lab API and Generator worker use the same offline catalog."""

from backend.generator.llm_designer.indicator_catalog import build_allowed_catalog_from_registry
from backend.registry_bootstrap import build_backtest_registry


def catalog(registry):
    return build_allowed_catalog_from_registry(registry, ["general", "orderflow", "depth", "technical"])


def test_lab_catalog_and_module_lookup_match_worker():
    from backend.api.lab_generator import build_lab_generator_registry

    lab = build_lab_generator_registry()
    worker, _, _ = build_backtest_registry()
    assert catalog(lab) == catalog(worker)
    assert list(lab.get_all_modules()) == list(worker.get_all_modules())
    for name in ("general", "orderflow", "depth", "technical"):
        assert (lab.get_module(name) is None) == (worker.get_module(name) is None)


def test_data_live_publication_can_change_catalog():
    """Split API views may differ from a Data registry with live publications."""
    data, general, _ = build_backtest_registry()
    offline, _, _ = build_backtest_registry()
    general._set("vwap_session", 100.0)
    assert catalog(data) != catalog(offline)


def test_lifespan_catalog_matches_actual_worker_bootstrap(monkeypatch, tmp_path):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch

    from backend.api import generator_routes
    from backend.generator import worker
    from backend.lab_app import create_lab_app

    db_path = tmp_path / "shared.db"
    monkeypatch.setenv("RTB_LAB_GENERATOR", "1")
    monkeypatch.setenv("RTB_DB_PATH", str(db_path))
    monkeypatch.setattr(worker, "_silence_noisy_loggers", lambda: None)
    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.commit = AsyncMock()
    conn.close = AsyncMock()
    monkeypatch.setattr(worker, "_open_db", AsyncMock(return_value=conn))
    monkeypatch.setattr(worker, "_fetch_run_row", AsyncMock(return_value={
        "run_id": "parity", "run_type": "llm", "source": "web",
        "direction": "LONG", "backtest_mode": "precise",
        "date_from": "2026-01-01", "date_to": "2026-01-10",
        "max_iterations": 1, "initial_capital": 1000.0, "leverage": 2,
        "indicator_filters": '["general"]',
        "config_json": '{"use_nautilus": true}',
    }))

    async def compare():
        from backend.storage.database import Database
        db = Database(str(db_path))
        await db.connect()
        await db.close()
        app = create_lab_app()
        async with app.router.lifespan_context(app):
            lab_catalog = catalog(generator_routes._get_engine()._indicator_registry)
            assert lab_catalog["general"]
            with patch("backend.generator.engine.GeneratorEngine") as engine_cls:
                engine_cls.return_value.run_llm = AsyncMock(return_value=SimpleNamespace(
                    stop_reason=None, best_fitness=0.0, passed_count=0,
                    failed_count=0, total_cost_usd=0.0,
                ))
                await worker._run("parity", str(db_path), str(tmp_path))
                engine_cls.return_value.run_llm.assert_awaited_once()
                registry = engine_cls.call_args.kwargs["indicator_registry"]
            assert list(lab_catalog.items()) == list(catalog(registry).items())

    asyncio.run(compare())
