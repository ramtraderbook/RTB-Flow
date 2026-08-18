"""
verify_catalog.py — Valida que el catálogo de indicadores sea runtime-only.

Tests:
  1. indicator_catalog.py no exporta FULL_CATALOG ni build_allowed_catalog
  2. build_allowed_catalog_from_registry() retorna indicadores reales post-warm-up
  3. Las claves del catálogo existen en get_all_indicators() del módulo
  4. Indicadores ricos (post-period-close) están presentes: delta_accum_24bars, imbalance_stacked
  5. Ninguna clave de historial (_history, _recent_list) expuesta
  6. serialize_catalog_for_prompt() no crashea y no tiene placeholders {tf}
  7. Con registry=None, build_allowed_catalog_from_registry() lanza ValueError
  8. PromptBuilder sin registry lanza RuntimeError

Uso:
    python scripts/verify_catalog.py
"""
from __future__ import annotations

import asyncio
import importlib
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS = "[PASS]"
FAIL = "[FAIL]"
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    status = PASS if ok else FAIL
    results.append((name, ok, detail))
    print(f"  {status} {name}" + (f": {detail}" if detail else ""))


# ─── TEST 1: No hay FULL_CATALOG ni build_allowed_catalog en el módulo ─────────
print("\n[TEST 1] indicator_catalog.py es runtime-only (sin hardcoded inventory)")

import backend.generator.llm_designer.indicator_catalog as _cat_mod

has_full_catalog = hasattr(_cat_mod, "FULL_CATALOG")
has_build_static = hasattr(_cat_mod, "build_allowed_catalog")

check("FULL_CATALOG no existe en el módulo", not has_full_catalog,
      "FULL_CATALOG todavía presente — eliminarla" if has_full_catalog else "")
check("build_allowed_catalog() no existe en el módulo", not has_build_static,
      "build_allowed_catalog() todavía presente — eliminarla" if has_build_static else "")

# Verificar que tampoco hay helpers internos _expand / _expand_mid / _exact
has_expand = hasattr(_cat_mod, "_expand")
has_expand_mid = hasattr(_cat_mod, "_expand_mid")
has_exact = hasattr(_cat_mod, "_exact")
has_all = hasattr(_cat_mod, "_ALL")
check("Helper _expand() no existe", not has_expand, "todavía presente" if has_expand else "")
check("Helper _expand_mid() no existe", not has_expand_mid, "todavía presente" if has_expand_mid else "")
check("Helper _exact() no existe", not has_exact, "todavía presente" if has_exact else "")
check("Variable _ALL no existe", not has_all, "todavía presente" if has_all else "")


# ─── TEST 2: ValueError con registry=None ─────────────────────────────────────
print("\n[TEST 2] build_allowed_catalog_from_registry(None) lanza ValueError")

from backend.generator.llm_designer.indicator_catalog import build_allowed_catalog_from_registry

try:
    build_allowed_catalog_from_registry(None, ["orderflow"])  # type: ignore[arg-type]
    check("ValueError lanzado con registry=None", False, "no lanzó excepción")
except ValueError as e:
    check("ValueError lanzado con registry=None", True, str(e)[:80])
except Exception as e:
    check("ValueError lanzado con registry=None", False, f"lanzó {type(e).__name__}: {e}")


# ─── TEST 3-7: Con módulos reales ─────────────────────────────────────────────
print("\n[TEST 3-7] build_allowed_catalog_from_registry() con módulos reales")


async def test_registry() -> None:
    from backend.indicators.base import IndicatorRegistry
    from backend.indicators.orderflow.module import OrderFlowModule
    from backend.generator.llm_designer.indicator_catalog import (
        build_allowed_catalog_from_registry,
        serialize_catalog_for_prompt,
        get_allowed_names_set,
    )

    registry = IndicatorRegistry()
    of_module = OrderFlowModule(registry=registry)
    registry.register_module(of_module)
    await of_module.initialize_for_backtest()

    cat = build_allowed_catalog_from_registry(
        registry=registry,
        modules=["orderflow"],
        backtest_mode="precise",
    )

    of_entries = cat.get("orderflow", [])
    of_names = {e["name"] for e in of_entries}

    # TEST 3: retorna indicadores
    check("[3] build_from_registry retorna indicadores de orderflow", len(of_entries) > 0,
          f"{len(of_entries)} indicadores")

    # TEST 4: claves existen en get_all_indicators() (0 inventadas)
    real_keys = set(of_module.get_all_indicators().keys())
    invented = [n for n in of_names if n not in real_keys]
    check("[4] 0 nombres inventados vs get_all_indicators()", len(invented) == 0,
          f"inventados: {invented}" if invented else "")

    # TEST 5: indicadores ricos (solo disponibles post-warm-up / post-period-close)
    rich_indicators = [
        "delta_accum_24bars_5m",
        "delta_ratio_24bars_5m",
        "delta_dominance_5m",
        "cvd_direction_5m",
        "cvd_divergence_5m",
        "imbalance_stacked_buy_5m",
        "imbalance_stacked_sell_5m",
        "trapped_longs_active_4h",
        "trapped_shorts_count_5m",
    ]
    missing_rich = [n for n in rich_indicators if n not in of_names]
    check("[5] Indicadores ricos (post-warm-up) presentes en catálogo", len(missing_rich) == 0,
          f"faltantes: {missing_rich}" if missing_rich else "")

    # TEST 6: sin claves de historial expuestas
    history_keys = [n for n in of_names if "_history" in n or n.endswith("_recent_list")]
    check("[6] Ningún _history ni _recent_list expuesto", len(history_keys) == 0,
          f"encontrados: {history_keys}" if history_keys else "")

    # TEST 7: serialización sin placeholders
    try:
        text = serialize_catalog_for_prompt(cat)
        has_placeholder = "{tf}" in text or "{" in text
        check("[7] serialize_catalog_for_prompt: sin placeholders {tf}", not has_placeholder,
              f"{len(text)} chars")
    except Exception as e:
        check("[7] serialize_catalog_for_prompt no crashea", False, str(e))


asyncio.run(test_registry())


# ─── TEST 8: PromptBuilder sin registry lanza RuntimeError ────────────────────
print("\n[TEST 8] PromptBuilder(indicator_registry=None) lanza RuntimeError")

from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.models import LLMRunConfig
from backend.generator.llm_designer.prompt_builder import PromptBuilder

run_cfg = LLMRunConfig(
    run_id="test-verify",
    strategy_brief="Verify catalog-backed prompt construction.",
    direction="long",
    trigger_timeframes=["5m"],
    context_timeframes=["1h"],
    backtest_mode="precise",
    date_from="2025-01-01",
    date_to="2025-01-07",
)
designer_cfg = DesignerConfig()

try:
    pb = PromptBuilder(run_cfg, designer_cfg, indicator_registry=None)
    check("PromptBuilder sin registry lanza RuntimeError", False,
          "no lanzó excepción — falta la guardia")
except RuntimeError as e:
    check("PromptBuilder sin registry lanza RuntimeError", True, str(e)[:80])
except Exception as e:
    check("PromptBuilder sin registry lanza RuntimeError", False,
          f"lanzó {type(e).__name__}: {e}")


# ─── Resumen ──────────────────────────────────────────────────────────────────
print("\n" + "-" * 60)
passed = sum(1 for _, ok, _ in results if ok)
failed = sum(1 for _, ok, _ in results if not ok)
print(f"RESULTADO: {passed} pasaron, {failed} fallaron")
if failed > 0:
    print("\nFALLOS:")
    for name, ok, detail in results:
        if not ok:
            print(f"  {FAIL} {name}: {detail}")
    sys.exit(1)
else:
    print(f"\n{PASS} Todos los tests pasaron. El catálogo es 100% runtime-only.")
