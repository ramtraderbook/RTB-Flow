"""
Tests de auditoría de role_hint — RTB-Flow v1.0

Valida que los 28 indicadores reclasificados en semantic_catalog.yaml
tengan el role_hint correcto según la auditoría:

  Grupo 1 — price_*_tap (12):     trigger → either
  Grupo 2 — cvd_divergence_* (5): trigger → either
  Grupo 3 — net_divergence (1):   trigger → either
  Grupo 4 — oi_*_entering_* (10): trigger → filter
"""

from __future__ import annotations

import pytest

from backend.signals.semantic_validator import (
    load_semantic_catalog,
    validate_strategy_semantics,
    Severity,
)


# ─── Fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def catalog() -> dict:
    return load_semantic_catalog()


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _cond(indicator: str, module: str = "general", tf: str | None = None, value: int = 0) -> dict:
    c: dict = {
        "module": module,
        "indicator": indicator,
        "operator": "==",
        "value": value,
    }
    if tf:
        c["timeframe"] = tf
    return c


def _minimal_strategy(required: list[dict], optional: list[dict] | None = None) -> dict:
    d: dict = {
        "name": "audit_test_strategy",
        "direction": "LONG",
        "required_conditions": required,
        "exit_config": {
            "stop_loss": {"type": "pct_from_entry", "value": 0.5},
        },
    }
    if optional:
        d["optional_conditions"] = {"min_required": 1, "conditions": optional}
    return d


# ─── Test 1: Todos los indicadores reclasificados tienen el role_hint correcto ──

PRICE_TAP_INDICATORS = [
    "price_high_daily_tap",
    "price_low_daily_tap",
    "price_high_weekly_tap",
    "price_low_weekly_tap",
    "price_high_monthly_tap",
    "price_low_monthly_tap",
    "price_high_quarterly_tap",
    "price_low_quarterly_tap",
    "price_high_semiannual_tap",
    "price_low_semiannual_tap",
    "price_high_annual_tap",
    "price_low_annual_tap",
]

CVD_DIVERGENCE_INDICATORS = [
    "cvd_divergence_5m",
    "cvd_divergence_15m",
    "cvd_divergence_1h",
    "cvd_divergence_4h",
    "cvd_divergence_1D",
]

OI_ENTERING_INDICATORS = [
    "oi_longs_entering_5m",
    "oi_shorts_entering_5m",
    "oi_longs_entering_15m",
    "oi_shorts_entering_15m",
    "oi_longs_entering_1h",
    "oi_shorts_entering_1h",
    "oi_longs_entering_4h",
    "oi_shorts_entering_4h",
    "oi_longs_entering_1D",
    "oi_shorts_entering_1D",
]


def test_reclassified_indicators_have_expected_role(catalog: dict) -> None:
    """
    Verifica que los 28 indicadores auditados tengan el role_hint correcto:
      - price_*_tap:       either
      - cvd_divergence_*:  either
      - net_divergence:    either
      - oi_*_entering_*:   filter
    """
    # catalog es un dict flat {name: entry_dict}
    entries: dict[str, dict] = catalog

    errors: list[str] = []

    # Grupo 1 + 2: esperamos 'either'. (net_divergence — Grupo 3 — fue removido del
    # catálogo en el audit del Módulo 3.0: su actor publica None en todos lados.)
    for name in PRICE_TAP_INDICATORS + CVD_DIVERGENCE_INDICATORS:
        entry = entries.get(name)
        if entry is None:
            errors.append(f"{name}: NOT FOUND in catalog")
        elif entry.get("role_hint") != "either":
            errors.append(f"{name}: expected 'either', got '{entry.get('role_hint')}'")

    # Grupo 4: esperamos 'filter'
    for name in OI_ENTERING_INDICATORS:
        entry = entries.get(name)
        if entry is None:
            errors.append(f"{name}: NOT FOUND in catalog")
        elif entry.get("role_hint") != "filter":
            errors.append(f"{name}: expected 'filter', got '{entry.get('role_hint')}'")

    assert not errors, "role_hint incorrecto en los siguientes indicadores:\n" + "\n".join(errors)


# ─── Test 2: price_*_tap (either) permitidos en required_conditions (R01) ────

def test_tap_indicators_allow_required(catalog: dict) -> None:
    """
    R01 bloquea role_hint=trigger en required_conditions.
    Con role_hint=either, los price_*_tap deben pasar R01 sin error.
    Usamos price_high_daily_tap como representativo del grupo.
    """
    # Necesitamos una required con horizon=scalping para satisfacer R03
    # price_high_daily_tap tiene horizon=macro; combinamos con una scalping
    strategy = _minimal_strategy(
        required=[
            _cond("delta_accum_96bars", module="orderflow", tf="5m", value=0),
            _cond("price_high_daily_tap", module="general"),
        ]
    )
    result = validate_strategy_semantics(strategy, catalog)
    r01_errors = [
        i for i in result.issues
        if i.severity == Severity.ERROR and i.rule_id == "R01"
    ]
    assert not r01_errors, (
        f"price_high_daily_tap con role=either no debería generar R01, "
        f"pero se encontró: {r01_errors}"
    )


# ─── Test 3: cvd_divergence_* y net_divergence (either) en required_conditions ─

def test_divergence_indicators_allow_required(catalog: dict) -> None:
    """
    R01 bloquea role_hint=trigger en required_conditions.
    Con role_hint=either, cvd_divergence_5m y net_divergence deben pasar R01.
    """
    for indicator, module, tf in [
        ("cvd_divergence_5m", "orderflow", "5m"),
        ("cvd_divergence_1h", "orderflow", "1h"),
    ]:
        strategy = _minimal_strategy(
            required=[
                _cond("delta_accum_96bars", module="orderflow", tf="5m", value=0),
                _cond(indicator, module=module, tf=tf),
            ]
        )
        result = validate_strategy_semantics(strategy, catalog)
        r01_errors = [
            i for i in result.issues
            if i.severity == Severity.ERROR and i.rule_id == "R01"
        ]
        assert not r01_errors, (
            f"{indicator} con role=either no debería generar R01, "
            f"pero se encontró: {r01_errors}"
        )


# ─── Test 4 (bonus): oi_*_entering_* (filter) también pasan R01 ──────────────

def test_oi_entering_indicators_allow_required(catalog: dict) -> None:
    """
    role_hint=filter también está permitido en required_conditions (R01 solo bloquea trigger).
    Verifica que oi_longs_entering_5m pase sin error R01.
    """
    strategy = _minimal_strategy(
        required=[
            _cond("delta_accum_96bars", module="orderflow", tf="5m", value=0),
            _cond("oi_longs_entering_5m", module="general", tf="5m"),
        ]
    )
    result = validate_strategy_semantics(strategy, catalog)
    r01_errors = [
        i for i in result.issues
        if i.severity == Severity.ERROR and i.rule_id == "R01"
    ]
    assert not r01_errors, (
        f"oi_longs_entering_5m con role=filter no debería generar R01, "
        f"pero se encontró: {r01_errors}"
    )
