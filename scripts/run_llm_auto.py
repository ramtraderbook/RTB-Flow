import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import asyncio
import logging
from datetime import datetime, timezone
import time

from backend.generator.engine import GeneratorEngine
from backend.generator.models import LLMRunConfig
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from backend.indicators.base import IndicatorRegistry
from backend.indicators.general.module import GeneralModule
from backend.indicators.orderflow.module import OrderFlowModule

async def main():
    logging.basicConfig(level=logging.INFO)
    db = Database("rtbflow.db")
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()

    registry = IndicatorRegistry()
    registry.register_module(GeneralModule(rest_client=None))
    registry.register_module(OrderFlowModule(registry=registry))
    
    run_id = f"llm_auto_{int(time.time())}"
    run_config = LLMRunConfig(
        run_id=run_id,
        strategy_brief="Generate a robust order-flow strategy for the configured run.",
        date_from="2026-01-15",
        date_to="2026-02-15",
        backtest_mode="fast",
        initial_capital=1000.0,
        leverage=5,
        max_iterations=5,
        direction="SHORT",
        trigger_timeframes=["5m", "15m"],
        context_timeframes=["1h", "4h"],
        sizing_mode="convergence",
        sizing_params={"base_pct": 1.0, "per_extra": 0.5, "max_pct": 2.5},
        exit_constraints={"max_hold_range": [7200, 21600], "sl_types": ["fixed_pct"], "sl_range": [0.3, 0.6], "tp_types": ["rr_ratio"], "tp1_range": [2.0, 3.0]},
        fitness_targets={"min_pf": 1.0, "min_trades": 20, "max_stagnation": 95.0, "min_win_rate": 35.0, "min_avg_pnl": -999.0},
        use_memory=False,  # arrancamos sin memoria para validar cold start
        indicator_filters={"modules": ["general", "orderflow"]},
        label="Auto Verification Run",
        created_at=datetime.now(timezone.utc).isoformat(),
        updated_at=datetime.now(timezone.utc).isoformat(),
        catalog_snapshot={}
    )
    designer_config = DesignerConfig(
        provider="opencode_zen",
        model="qwen3.6-plus",
        temperature=0.7,
        max_tokens=4000,
        target_passed=1,
        max_failures=5,
        patience=5,
        max_budget_usd=1.0,
        dry_run=False
    )
    
    engine = GeneratorEngine(indicator_registry=registry)
    # Nautilus Cribado is the canonical engine; the verification script must
    # exercise it, not the Legacy BacktestReplay default.
    summary = await engine.run_llm(run_config, designer_config, storage, use_nautilus=True)
    print(f"Summary: {summary}")
    await db.close()

if __name__ == "__main__":
    asyncio.run(main())
