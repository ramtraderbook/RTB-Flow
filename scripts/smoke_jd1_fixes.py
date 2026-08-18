"""
Smoke test para los fixes de Judgment Day Round 1.

Verifica que:
  1. mark_run_completed(run_id) — compatibilidad sin kwargs nuevos
  2. mark_run_completed(run_id, final_status, best_fitness, passed_count, failed_count) — kwargs nuevos
  3. update_run_stats(run_id, best_fitness, passed_count, failed_count) — kwargs nuevos
  4. update_run_stats(run_id) — compatibilidad con recálculo
  5. save_llm_iteration — sin crash por BEGIN IMMEDIATE
"""

import asyncio
import os
import sys

# Asegurar que el path del backend esté disponible
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


async def main():
    from backend.generator.storage import GeneratorStorage
    from backend.generator.models import LLMRunConfig
    from backend.storage.database import Database
    from datetime import datetime, timezone

    # Usar DB temporal para tests
    db_path = "data/jd1_smoke.db"
    os.makedirs("data", exist_ok=True)

    # Limpiar si existe de un run previo
    if os.path.exists(db_path):
        os.remove(db_path)

    db = Database(db_path=db_path)
    await db.connect()

    storage = GeneratorStorage(db=db)
    await storage.initialize()

    # Test 1: save_llm_run + mark_run_completed sin kwargs (compat)
    cfg = LLMRunConfig(
        run_id="jd1_test_001",
        strategy_brief="Smoke-test JD1 fixes.",
        direction="LONG",
        trigger_timeframes=["5m"],
        backtest_mode="fast",
        date_from="2026-01-01",
        date_to="2026-01-08",
        indicator_filters={"modules": ["orderflow"]},
        created_at=datetime.now(timezone.utc).isoformat(),
        updated_at=datetime.now(timezone.utc).isoformat(),
    )
    await storage.save_llm_run(cfg)
    await storage.mark_run_completed(cfg.run_id)
    print("[OK] Test 1: mark_run_completed(run_id) compat")

    # Test 2: mark_run_completed con kwargs nuevos
    cfg2 = LLMRunConfig(
        run_id="jd1_test_002",
        strategy_brief="Smoke-test restored JD1 configuration.",
        direction="LONG",
        trigger_timeframes=["5m"],
        backtest_mode="fast",
        date_from="2026-01-01",
        date_to="2026-01-08",
        indicator_filters={"modules": ["orderflow"]},
        created_at=datetime.now(timezone.utc).isoformat(),
        updated_at=datetime.now(timezone.utc).isoformat(),
    )
    await storage.save_llm_run(cfg2)
    await storage.mark_run_completed(
        run_id=cfg2.run_id,
        final_status="completed",
        best_fitness=0.73,
        passed_count=3,
        failed_count=2,
    )
    loaded = await storage.get_llm_run_config(cfg2.run_id)
    assert loaded.best_fitness == 0.73, f"best_fitness={loaded.best_fitness}, expected 0.73"
    assert loaded.passed_count == 3, f"passed_count={loaded.passed_count}, expected 3"
    assert loaded.failed_count == 2, f"failed_count={loaded.failed_count}, expected 2"
    assert loaded.status == "completed", f"status={loaded.status}, expected completed"
    print("[OK] Test 2: mark_run_completed con kwargs persiste correcto")

    # Test 3: update_run_stats con kwargs
    await storage.update_run_stats(
        run_id=cfg2.run_id,
        best_fitness=0.85,
        passed_count=5,
        failed_count=1,
    )
    loaded = await storage.get_llm_run_config(cfg2.run_id)
    assert loaded.best_fitness == 0.85, f"best_fitness={loaded.best_fitness}, expected 0.85"
    assert loaded.passed_count == 5, f"passed_count={loaded.passed_count}, expected 5"
    print("[OK] Test 3: update_run_stats con kwargs persiste correcto")

    # Test 4: update_run_stats sin kwargs (recálculo) — debería ejecutar sin crash
    await storage.update_run_stats(run_id=cfg2.run_id)
    loaded = await storage.get_llm_run_config(cfg2.run_id)
    # Después de recalcular, best_fitness sigue 0.85 porque no hay strategies en DB
    # El recálculo con 0 strategies da best_fitness=0
    print(f"[OK] Test 4: update_run_stats(run_id) compat — recalculated, best_fitness={loaded.best_fitness}")

    # Test 5: save_llm_iteration sin crash (el fix del BEGIN IMMEDIATE)
    await storage.save_llm_iteration(
        run_id=cfg2.run_id,
        iteration_number=1,
        strategy_yaml="test.yaml",
        yaml_content="name: test\ndirection: LONG\n",
        backtest_result={"metrics": {"total_trades": 0}, "equity_curve": [], "trades": []},
        fitness_result={
            "strategy_name": "test_iter",
            "fitness_score": 0.5,
            "passes_filters": False,
            "filter_failures": ["min_trades"],
            "profit_factor": 1.0,
            "win_rate": 50.0,
            "max_drawdown_pct": -5.0,
            "total_trades": 0,
            "net_profit": 0,
        },
    )
    print("[OK] Test 5: save_llm_iteration sin BEGIN IMMEDIATE crash")

    # Cleanup
    await db.close()

    # Limpiar DB temporal
    if os.path.exists(db_path):
        os.remove(db_path)
    # También limpiar WAL/SHM si existen
    for ext in ("-wal", "-shm"):
        wal_path = db_path + ext
        if os.path.exists(wal_path):
            os.remove(wal_path)

    print("\n[DONE] 5/5 smoke tests JD1 pasaron.")


if __name__ == "__main__":
    asyncio.run(main())
