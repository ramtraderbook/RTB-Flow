"""
verify_catalog.py — Verifica que el catálogo de indicadores sea consistente con el runtime.

Tests:
  1. Sin registry: catálogo estático tiene 0 placeholders {tf}
  2. Con registry: build_from_registry() retorna claves reales del módulo
  3. Con registry: toda clave del catálogo existe en get_all_indicators()
  4. Nombres conocidos reales aparecen en el catálogo estático
  5. No hay crash al serializar para prompt

Uso:
    python scripts/verify_catalog.py
"""
from __future__ import annotations

import asyncio
import sys
import os

# Asegurar que el root del proyecto esté en el path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.generator.llm_designer.indicator_catalog import (
    build_allowed_catalog,
    build_allowed_catalog_from_registry,
    serialize_catalog_for_prompt,
    get_allowed_names_set,
    FULL_CATALOG,
)

PASS = "✅"
FAIL = "❌"
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    status = PASS if ok else FAIL
    results.append((name, ok, detail))
    print(f"  {status} {name}" + (f": {detail}" if detail else ""))


# ─── TEST 1: Sin placeholders {tf} en catálogo estático ───────────────────────
print("\n[TEST 1] Catálogo estático — sin placeholders {tf}")
placeholders = [ind["name"] for ind in FULL_CATALOG if "{" in ind["name"] or "}" in ind["name"]]
check("0 placeholders en FULL_CATALOG", len(placeholders) == 0,
      f"encontrados: {placeholders}" if placeholders else "")


# ─── TEST 2: Nombres conocidos reales están en el catálogo estático ───────────
print("\n[TEST 2] Nombres conocidos reales en catálogo estático")
KNOWN_REAL = [
    "delta_5m", "delta_accum_24bars_5m", "delta_ratio_24bars_5m", "delta_dominance_5m",
    "cvd_5m", "cvd_direction_5m", "cvd_divergence_5m", "cvd_change_5m",
    "absorption_active_5m", "absorption_sell_cluster_5m", "absorption_buy_cluster_5m",
    "imbalance_stacked_buy_5m", "imbalance_stacked_sell_5m",
    "trapped_longs_active_4h", "trapped_shorts_active_5m",
    "sweep_detected", "liq_cascade_active",
    "vwap_session", "vpoc_4h", "oi_trend_1h", "net_ls_ratio",
    "volume_5m_regime", "trades_5m_vol_divergence",
    "price_high_daily_breakout", "price_low_weekly_tap",
]
static_names = {ind["name"] for ind in FULL_CATALOG}
missing_known = [n for n in KNOWN_REAL if n not in static_names]
check("Todos los nombres conocidos están en FULL_CATALOG", len(missing_known) == 0,
      f"faltantes: {missing_known}" if missing_known else "")


# ─── TEST 3: build_allowed_catalog() no crashea y filtra modos ────────────────
print("\n[TEST 3] build_allowed_catalog() funcional")
for mode in ["fast", "precise", "full"]:
    cat = build_allowed_catalog(modules=["orderflow", "general"], backtest_mode=mode)
    total = sum(len(v) for v in cat.values())
    check(f"mode={mode} retorna indicadores", total > 0, f"{total} indicadores")
    depth_cat = build_allowed_catalog(modules=["depth"], backtest_mode=mode)
    depth_count = sum(len(v) for v in depth_cat.values())
    if mode == "full":
        check(f"depth en mode=full tiene indicadores", depth_count > 0, f"{depth_count}")
    else:
        check(f"depth excluido en mode={mode}", depth_count == 0, f"{depth_count}")


# ─── TEST 4: Serialización sin crash ──────────────────────────────────────────
print("\n[TEST 4] serialize_catalog_for_prompt() funcional")
cat = build_allowed_catalog(modules=["orderflow", "general"], backtest_mode="precise")
try:
    text = serialize_catalog_for_prompt(cat)
    check("serialize_catalog_for_prompt no crashea", True, f"{len(text)} chars")
    check("texto tiene indicadores", "delta_5m" in text, "")
    check("sin placeholders en texto serializado", "{tf}" not in text, "")
except Exception as e:
    check("serialize_catalog_for_prompt no crashea", False, str(e))


# ─── TEST 5: build_from_registry() con módulos reales ────────────────────────
print("\n[TEST 5] build_allowed_catalog_from_registry() con módulos reales")

async def test_registry():
    from backend.indicators.base import IndicatorRegistry
    from backend.indicators.orderflow.module import OrderFlowModule
    from backend.indicators.general.module import GeneralModule

    registry = IndicatorRegistry()

    # Instanciar y registrar orderflow (sin REST — inicialización mínima)
    of_module = OrderFlowModule(registry=registry)
    registry.register_module(of_module)
    await of_module.initialize_for_backtest()

    # General module requiere más setup — solo testar con orderflow
    cat = build_allowed_catalog_from_registry(
        registry=registry,
        modules=["orderflow"],
        backtest_mode="precise",
    )

    of_entries = cat.get("orderflow", [])
    of_names = {e["name"] for e in of_entries}

    # Verificar que las claves del catálogo existen realmente en el módulo
    real_keys = set(of_module.get_all_indicators().keys())
    invented = [n for n in of_names if n not in real_keys]

    check("build_from_registry retorna indicadores de orderflow", len(of_entries) > 0,
          f"{len(of_entries)} indicadores")
    check("0 nombres inventados vs runtime", len(invented) == 0,
          f"inventados: {invented}" if invented else "")

    # Verificar nombres conocidos están presentes (solo los que existen post-init)
    # delta_accum_24bars y imbalance_stacked solo aparecen después del primer periodo cerrado
    must_have_post_init = [
        "delta_5m", "cvd_5m", "absorption_active_5m",
        "trapped_longs_active_4h",
    ]
    missing = [n for n in must_have_post_init if n not in of_names]
    check("Nombres post-init presentes en catálogo from_registry", len(missing) == 0,
          f"faltantes: {missing}" if missing else "")

    # Verificar que delta_history no está expuesto (es lista)
    history_keys = [n for n in of_names if "_history" in n]
    check("Ningún _history expuesto en catálogo", len(history_keys) == 0,
          f"encontrados: {history_keys}" if history_keys else "")

asyncio.run(test_registry())


# ─── Resumen ──────────────────────────────────────────────────────────────────
print("\n" + "─" * 60)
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
    print(f"\n{PASS} Todos los tests pasaron. El catálogo es consistente con el runtime.")
