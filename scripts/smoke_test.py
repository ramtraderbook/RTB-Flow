import sys
import asyncio
from pathlib import Path
from pprint import pprint

# Add backend to path
sys.path.append(str(Path(__file__).resolve().parent.parent))

from backend.generator.storage import GeneratorStorage
from backend.generator.models import LLMRunConfig
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.indicators.base import IndicatorRegistry
from backend.indicators.general import GeneralModule
from backend.indicators.orderflow import OrderFlowModule
from backend.generator.llm_designer.archetypes import validate_strategy_for_archetype
from backend.signals.semantic_validator import validate_strategy_semantics
import yaml

# the 28 indicators to check for
TARGET_INDICATORS = [
    "price_high_daily_tap", "price_low_daily_tap",
    "price_high_weekly_tap", "price_low_weekly_tap",
    "price_high_monthly_tap", "price_low_monthly_tap",
    "price_high_quarterly_tap", "price_low_quarterly_tap",
    "price_high_semiannual_tap", "price_low_semiannual_tap",
    "price_high_annual_tap", "price_low_annual_tap",
    
    "cvd_divergence_15m", "cvd_divergence_1h", "cvd_divergence_4h", "cvd_divergence_1d",
    
    "net_divergence",
    
    "oi_long_entering_1h", "oi_long_entering_4h", "oi_long_entering_1d",
    "oi_short_entering_1h", "oi_short_entering_4h", "oi_short_entering_1d",
    "oi_long_covering_1h", "oi_long_covering_4h", "oi_long_covering_1d",
    "oi_short_covering_1h", "oi_short_covering_4h", "oi_short_covering_1d",
]

async def run_smoke_test():
    storage = GeneratorStorage("sqlite:///rtbflow_test.db")
    await storage.init_db()

    registry = IndicatorRegistry()
    _ = GeneralModule(registry)
    _ = OrderFlowModule(registry)

    run_config = LLMRunConfig(
        run_id="smoke_test",
        strategy_brief="Smoke-test LLM strategy generation.",
        date_from="2025-01-01",
        date_to="2025-01-05",
        backtest_mode="fast",
        archetype="mean_reversion_rejection"
    )

    designer_config = DesignerConfig(
        provider="anthropic",
        model="claude-haiku-4-5-20251001",
        max_budget_usd=2.0,
        dry_run=True, # Skip actual backtest
        target_passed=1
    )

    iterator = StrategyIterator(
        run_config=run_config,
        designer_config=designer_config,
        storage=storage,
        indicator_registry=registry
    )

    for attempt in range(1, 4):
        print(f"=== ATTEMPT {attempt} ===")
        # Build request manually or let iterator do it. 
        # Actually it's easier to just call iterator._run_iteration manually or run the whole iterator but set max_iterations to 1 for the loop
        
        run_config.max_iterations = 1
        summary = await iterator.run(output_dir="results", data_dir="data")
        
        if not summary.iterations:
            print("No iterations run.")
            break
            
        last_result = summary.iterations[-1]
        raw_yaml = last_result.yaml_raw
        print(f"Raw YAML:\n{raw_yaml}\n")
        
        # Check if parsed
        parsed_yaml = None
        try:
            parsed_yaml = yaml.safe_load(raw_yaml.split("```yaml")[1].split("```")[0])
        except Exception:
            try:
                parsed_yaml = yaml.safe_load(raw_yaml)
            except Exception as e:
                print(f"Failed to parse YAML manually: {e}")
        
        if parsed_yaml:
            print("Parsed Strategy Available.")
            # Check requirements
            reqs = parsed_yaml.get("required_conditions", [])
            used_targets = []
            for r in reqs:
                ind = r.get("indicator")
                # Need to match exact or base name. The config uses base names.
                if ind in TARGET_INDICATORS:
                    used_targets.append(ind)
            
            print(f"Reclassified indicators in required: {used_targets}")
            
            # Semantic validation
            from backend.generator.llm_designer.archetypes import get_archetype
            from backend.signals.semantic_validator import load_semantic_catalog
            
            catalog = load_semantic_catalog()
            sem_res = validate_strategy_semantics(parsed_yaml, catalog)
            arch_res = validate_strategy_for_archetype(parsed_yaml, "mean_reversion_rejection", catalog)
            
            all_issues = sem_res.issues + arch_res.issues
            if not all_issues:
                print("Semantic Validation: PASSED")
            else:
                print("Semantic Validation: FAILED")
                r01_issues = [i for i in all_issues if i.rule_id == "R01"]
                ra01_issues = [i for i in all_issues if i.rule_id == "RA01"]
                print(f"Rejected by R01? {'YES' if r01_issues else 'NO'}")
                print(f"Rejected by RA01? {'YES' if ra01_issues else 'NO'}")
                for i in all_issues:
                    print(f"  - [{i.rule_id}] {i.message}")
            
            if used_targets:
                print("Found target indicators. Stopping loop.")
                break
        else:
            print("Could not extract parsed YAML.")
            
        print("------------------------------------------")

if __name__ == "__main__":
    asyncio.run(run_smoke_test())
