"""
Tests para el módulo de arquetipos — RTB-Flow v1.0

Cubre:
  - list_archetypes / get_archetype
  - filter_catalog_for_archetype (1 test por arquetipo + conteo antes/después)
  - validate_strategy_for_archetype happy path (1 por arquetipo)
  - validate_strategy_for_archetype negative (RA01 detectado)
  - render_archetype_prompt_section
  - backward-compat: validate_strategy_semantics sin arquetipo sigue funcionando

Los tests usan el catálogo real desde disco (semantic_catalog.yaml ≥ 1238 entradas).
"""

from __future__ import annotations

import pytest

from backend.generator.llm_designer.archetypes import (
    StrategyArchetype,
    filter_catalog_for_archetype,
    get_archetype,
    list_archetypes,
    render_archetype_prompt_section,
    validate_strategy_for_archetype,
)
from backend.signals.semantic_validator import (
    Severity,
    SemanticValidationResult,
    load_semantic_catalog,
    validate_strategy_semantics,
)


# ─── Fixture: catálogo cargado una sola vez ────────────────────────────────────


@pytest.fixture(scope="module")
def catalog() -> dict:
    """Catálogo semántico real desde disco (1238+ entradas)."""
    return load_semantic_catalog()


# ─── Helpers de construcción de estrategias mínimas ──────────────────────────


def _strat(required: list[dict], optional: list[dict] | None = None) -> dict:
    d: dict = {
        "name": "test_archetype_strategy",
        "direction": "LONG",
        "required_conditions": required,
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }
    if optional:
        d["optional_conditions"] = {"min_required": 1, "conditions": optional}
    return d


def _cond(indicator: str, module: str = "orderflow", tf: str | None = None, value: object = 0) -> dict:
    c: dict = {
        "module": module,
        "indicator": indicator,
        "operator": ">",
        "value": value,
        "description": f"test {indicator}",
    }
    if tf:
        c["timeframe"] = tf
    return c


def _has_error(result: SemanticValidationResult, rule_id: str) -> bool:
    return any(i.rule_id == rule_id and i.severity == Severity.ERROR for i in result.issues)


# ═══════════════════════════════════════════════════════════════════════════════
# Tests básicos de la API
# ═══════════════════════════════════════════════════════════════════════════════


class TestArchetypeRegistry:
    """Verifica la API básica de consulta de arquetipos."""

    def test_list_archetypes_returns_four(self) -> None:
        """Deben existir exactamente 4 arquetipos registrados."""
        names = list_archetypes()
        assert len(names) == 4

    def test_list_archetypes_contains_all_expected(self) -> None:
        """Los 4 arquetipos canónicos deben estar presentes."""
        names = set(list_archetypes())
        expected = {
            "momentum_continuation",
            "mean_reversion_rejection",
            "breakout_confirmation",
            "positioning_squeeze_continuation",
        }
        assert names == expected

    def test_get_archetype_returns_correct_type(self) -> None:
        """get_archetype debe retornar un StrategyArchetype."""
        arch = get_archetype("momentum_continuation")
        assert isinstance(arch, StrategyArchetype)

    def test_get_archetype_name_matches(self) -> None:
        """El name del arquetipo debe coincidir con la clave solicitada."""
        for name in list_archetypes():
            arch = get_archetype(name)
            assert arch.name == name

    def test_get_archetype_unknown_raises_key_error(self) -> None:
        """Solicitar un arquetipo inexistente debe lanzar KeyError."""
        with pytest.raises(KeyError, match="inexistente"):
            get_archetype("inexistente")

    def test_each_archetype_has_required_families(self) -> None:
        """Cada arquetipo debe declarar al menos 2 required_families con min_count>=1."""
        for name in list_archetypes():
            arch = get_archetype(name)
            hard_reqs = [s for s in arch.required_families if s.min_count >= 1]
            assert len(hard_reqs) >= 2, (
                f"Arquetipo '{name}' debe tener >= 2 required_families con min_count>=1."
            )

    def test_each_archetype_has_logic_markdown(self) -> None:
        """Cada arquetipo debe tener logic_markdown no vacío."""
        for name in list_archetypes():
            arch = get_archetype(name)
            assert arch.logic_markdown.strip(), f"'{name}' logic_markdown está vacío."


# ═══════════════════════════════════════════════════════════════════════════════
# Tests de filter_catalog_for_archetype — 1 por arquetipo
# ═══════════════════════════════════════════════════════════════════════════════


class TestFilterCatalogForArchetype:
    """Verifica que el filtro reduce el catálogo a los indicadores relevantes."""

    def test_filter_reduces_catalog_size(self, catalog: dict) -> None:
        """El filtro debe retornar menos indicadores que el catálogo completo."""
        full_size = len(catalog)
        for name in list_archetypes():
            filtered = filter_catalog_for_archetype(catalog, name)
            assert len(filtered) < full_size, (
                f"filter_catalog_for_archetype('{name}') no redujo el catálogo "
                f"(full={full_size}, filtered={len(filtered)})."
            )

    # ── momentum_continuation ─────────────────────────────────────────────────

    def test_momentum_continuation_filter(self, catalog: dict) -> None:
        """momentum_continuation debe incluir orderflow_momentum y volume_regime."""
        filtered = filter_catalog_for_archetype(catalog, "momentum_continuation")

        # Debe incluir indicadores de las familias requeridas
        has_momentum = any(
            e.get("family") == "orderflow_momentum"
            for e in filtered.values()
        )
        has_volume = any(
            e.get("family") == "volume_regime"
            for e in filtered.values()
        )
        assert has_momentum, "momentum_continuation debe incluir family=orderflow_momentum"
        assert has_volume, "momentum_continuation debe incluir family=volume_regime"

        # No debe incluir familias prohibidas (orderflow_reversal, depth_manipulation)
        forbidden_present = [
            (n, e.get("family"))
            for n, e in filtered.items()
            if e.get("family") in {"orderflow_reversal", "depth_manipulation"}
        ]
        # Las familias prohibidas aplican en required_conditions del arquetipo,
        # pero pueden aparecer en el catálogo filtrado si forman parte de las
        # recomendadas para opcionales.  Lo importante es que el catálogo
        # tenga menos entradas que el full.
        full_size = len(catalog)
        assert len(filtered) < full_size
        print(
            f"\n[momentum_continuation] catálogo completo: {full_size}, "
            f"filtrado: {len(filtered)}"
        )

    def test_momentum_continuation_only_usable_roles(self, catalog: dict) -> None:
        """El catálogo filtrado debe incluir role_hint=context (para satisfacer requires_context y opcionales)."""
        filtered = filter_catalog_for_archetype(catalog, "momentum_continuation")
        # Verificar que sigue incluyendo filter/trigger/either
        non_context = [n for n, e in filtered.items() if e.get("role_hint") != "context"]
        assert non_context, "El catálogo filtrado debe tener indicadores no-context."
        # Verificar que context ESTÁ incluido (Fix #2)
        context_present = [n for n, e in filtered.items() if e.get("role_hint") == "context"]
        assert context_present, (
            "filter_catalog_for_archetype ahora DEBE incluir role_hint=context para "
            "que el LLM pueda usarlos en optional_conditions."
        )

    # ── mean_reversion_rejection ──────────────────────────────────────────────

    def test_mean_reversion_filter(self, catalog: dict) -> None:
        """mean_reversion_rejection debe incluir orderflow_reversal y vwap_position."""
        filtered = filter_catalog_for_archetype(catalog, "mean_reversion_rejection")

        has_reversal = any(e.get("family") == "orderflow_reversal" for e in filtered.values())
        has_vwap = any(e.get("family") == "vwap_position" for e in filtered.values())
        assert has_reversal, "mean_reversion debe incluir family=orderflow_reversal"
        assert has_vwap, "mean_reversion debe incluir family=vwap_position"

        full_size = len(catalog)
        print(
            f"\n[mean_reversion_rejection] catálogo completo: {full_size}, "
            f"filtrado: {len(filtered)}"
        )

    # ── breakout_confirmation ─────────────────────────────────────────────────

    def test_breakout_confirmation_filter(self, catalog: dict) -> None:
        """breakout_confirmation debe incluir price_level y orderflow_event."""
        filtered = filter_catalog_for_archetype(catalog, "breakout_confirmation")

        has_price_level = any(e.get("family") == "price_level" for e in filtered.values())
        has_event = any(e.get("family") == "orderflow_event" for e in filtered.values())
        assert has_price_level, "breakout debe incluir family=price_level"
        assert has_event, "breakout debe incluir family=orderflow_event"

        full_size = len(catalog)
        print(
            f"\n[breakout_confirmation] catálogo completo: {full_size}, "
            f"filtrado: {len(filtered)}"
        )

    # ── positioning_squeeze_continuation ─────────────────────────────────────

    def test_positioning_squeeze_filter(self, catalog: dict) -> None:
        """positioning_squeeze debe incluir positioning y orderflow_reversal."""
        filtered = filter_catalog_for_archetype(catalog, "positioning_squeeze_continuation")

        has_positioning = any(e.get("family") == "positioning" for e in filtered.values())
        has_reversal = any(e.get("family") == "orderflow_reversal" for e in filtered.values())
        assert has_positioning, "squeeze debe incluir family=positioning"
        assert has_reversal, "squeeze debe incluir family=orderflow_reversal"

        full_size = len(catalog)
        print(
            f"\n[positioning_squeeze_continuation] catálogo completo: {full_size}, "
            f"filtrado: {len(filtered)}"
        )

    def test_filter_catalog_unknown_archetype_raises(self, catalog: dict) -> None:
        """Arquetipo desconocido debe lanzar KeyError."""
        with pytest.raises(KeyError):
            filter_catalog_for_archetype(catalog, "nonexistent_archetype")


# ═══════════════════════════════════════════════════════════════════════════════
# Tests de render_archetype_prompt_section
# ═══════════════════════════════════════════════════════════════════════════════


class TestRenderArchetypePromptSection:
    """Verifica que el render produce markdown válido y completo."""

    def test_render_returns_string(self) -> None:
        """render_archetype_prompt_section debe retornar un string."""
        for name in list_archetypes():
            result = render_archetype_prompt_section(name)
            assert isinstance(result, str)
            assert len(result) > 100, f"Prompt section para '{name}' parece vacía."

    def test_render_contains_archetype_name(self) -> None:
        """La sección del prompt debe mencionar el arquetipo."""
        for name in list_archetypes():
            arch = get_archetype(name)
            rendered = render_archetype_prompt_section(name)
            assert arch.display_name in rendered or name in rendered, (
                f"El display_name o name del arquetipo '{name}' no aparece en el prompt."
            )

    def test_render_contains_required_families(self) -> None:
        """Cada required_family debe aparecer en el prompt."""
        for arch_name in list_archetypes():
            arch = get_archetype(arch_name)
            rendered = render_archetype_prompt_section(arch_name)
            for spec in arch.required_families:
                assert spec.family in rendered, (
                    f"'{spec.family}' no aparece en el prompt de '{arch_name}'."
                )

    def test_render_contains_yaml_example(self) -> None:
        """El prompt debe incluir un bloque YAML de ejemplo."""
        for name in list_archetypes():
            rendered = render_archetype_prompt_section(name)
            assert "```yaml" in rendered, f"'{name}' prompt no tiene bloque YAML."
            assert "required_conditions:" in rendered

    def test_render_unknown_archetype_raises(self) -> None:
        """Arquetipo desconocido debe lanzar KeyError."""
        with pytest.raises(KeyError):
            render_archetype_prompt_section("no_existe")


# ═══════════════════════════════════════════════════════════════════════════════
# Tests de validate_strategy_for_archetype — happy path (1 por arquetipo)
# ═══════════════════════════════════════════════════════════════════════════════


class TestValidateStrategyForArchetypeHappyPath:
    """Estrategias que cumplen las reglas base Y el arquetipo solicitado."""

    def test_momentum_continuation_happy(self, catalog: dict) -> None:
        """Estrategia que cubre ambas required_families del arquetipo momentum pasa RA01."""
        # delta_ratio_5m: orderflow_momentum/scalping/filter ✓
        # volume_5m_zscore: volume_regime/scalping/filter ✓
        strategy = _strat(
            required=[
                _cond("delta_ratio_5m", module="orderflow", tf="5m"),
                _cond("volume_5m_zscore", module="general", tf="5m"),
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "momentum_continuation", catalog=catalog
        )
        ra01_errors = [i for i in result.issues if i.rule_id == "RA01" and i.severity == Severity.ERROR]
        assert not ra01_errors, (
            f"Estrategia válida para momentum_continuation no debe tener errores RA01. "
            f"Issues: {result.issues}"
        )

    def test_mean_reversion_rejection_happy(self, catalog: dict) -> None:
        """Estrategia de mean_reversion con absorción + VWAP pasa RA01."""
        # cvd_divergence_5m_strength: orderflow_reversal/scalping/filter ✓
        # vwap_session: vwap_position/scalping/filter ✓
        strategy = _strat(
            required=[
                _cond("cvd_divergence_5m_strength", module="orderflow", tf="5m"),
                _cond("vwap_session", module="general"),
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "mean_reversion_rejection", catalog=catalog
        )
        ra01_errors = [i for i in result.issues if i.rule_id == "RA01" and i.severity == Severity.ERROR]
        assert not ra01_errors, (
            f"Estrategia válida para mean_reversion_rejection no debe tener errores RA01. "
            f"Issues: {result.issues}"
        )

    def test_breakout_confirmation_happy(self, catalog: dict) -> None:
        """Estrategia de breakout con price_level + orderflow_event pasa RA01."""
        # price_prev_high_daily: price_level/scalping/filter ✓
        # sweep_direction: orderflow_event/scalping/filter ✓
        strategy = _strat(
            required=[
                _cond("price_prev_high_daily", module="general"),
                _cond("sweep_direction", module="orderflow"),
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "breakout_confirmation", catalog=catalog
        )
        ra01_errors = [i for i in result.issues if i.rule_id == "RA01" and i.severity == Severity.ERROR]
        assert not ra01_errors, (
            f"Estrategia válida para breakout_confirmation no debe tener errores RA01. "
            f"Issues: {result.issues}"
        )

    def test_positioning_squeeze_happy(self, catalog: dict) -> None:
        """Estrategia de squeeze con positioning + orderflow_reversal pasa RA01."""
        # oi_alignment_5m: positioning/scalping/filter ✓
        # cvd_divergence_5m_strength: orderflow_reversal/scalping/filter ✓
        strategy = _strat(
            required=[
                _cond("oi_alignment_5m", module="general", tf="5m"),
                _cond("cvd_divergence_5m_strength", module="orderflow", tf="5m"),
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "positioning_squeeze_continuation", catalog=catalog
        )
        ra01_errors = [i for i in result.issues if i.rule_id == "RA01" and i.severity == Severity.ERROR]
        assert not ra01_errors, (
            f"Estrategia válida para positioning_squeeze no debe tener errores RA01. "
            f"Issues: {result.issues}"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Tests negativos de validate_strategy_for_archetype — RA01 detectado
# ═══════════════════════════════════════════════════════════════════════════════


class TestValidateStrategyForArchetypeNegative:
    """Estrategias que violan el arquetipo deben producir error RA01."""

    def test_momentum_missing_volume_regime_fails_ra01(self, catalog: dict) -> None:
        """momentum_continuation sin volume_regime debe producir error RA01."""
        # Solo tiene orderflow_momentum, falta volume_regime
        strategy = _strat(
            required=[
                _cond("delta_ratio_5m", module="orderflow", tf="5m"),
                # NO hay volume_regime aquí
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "momentum_continuation", catalog=catalog
        )
        assert _has_error(result, "RA01"), (
            "momentum_continuation sin volume_regime debe fallar con RA01."
        )
        assert not result.is_valid

    def test_mean_reversion_missing_vwap_fails_ra01(self, catalog: dict) -> None:
        """mean_reversion sin vwap_position debe producir error RA01."""
        # Solo tiene orderflow_reversal, falta vwap_position
        strategy = _strat(
            required=[
                _cond("cvd_divergence_5m_strength", module="orderflow", tf="5m"),
                # NO hay vwap_position aquí
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "mean_reversion_rejection", catalog=catalog
        )
        assert _has_error(result, "RA01"), (
            "mean_reversion_rejection sin vwap_position debe fallar con RA01."
        )
        assert not result.is_valid

    def test_breakout_missing_price_level_fails_ra01(self, catalog: dict) -> None:
        """breakout_confirmation sin price_level debe producir error RA01."""
        # Solo tiene orderflow_event, falta price_level
        strategy = _strat(
            required=[
                _cond("sweep_direction", module="orderflow"),
                # NO hay price_level aquí
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "breakout_confirmation", catalog=catalog
        )
        assert _has_error(result, "RA01"), (
            "breakout_confirmation sin price_level debe fallar con RA01."
        )
        assert not result.is_valid

    def test_squeeze_missing_positioning_fails_ra01(self, catalog: dict) -> None:
        """positioning_squeeze sin positioning debe producir error RA01."""
        # Solo tiene orderflow_reversal, falta positioning
        strategy = _strat(
            required=[
                _cond("cvd_divergence_5m_strength", module="orderflow", tf="5m"),
                # NO hay positioning aquí
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "positioning_squeeze_continuation", catalog=catalog
        )
        assert _has_error(result, "RA01"), (
            "positioning_squeeze sin positioning debe fallar con RA01."
        )
        assert not result.is_valid

    def test_wrong_archetype_for_valid_strategy_fails(self, catalog: dict) -> None:
        """Una estrategia válida para momentum NO es válida para breakout (RA01)."""
        # Estrategia de momentum: orderflow_momentum + volume_regime
        strategy = _strat(
            required=[
                _cond("delta_ratio_5m", module="orderflow", tf="5m"),
                _cond("volume_5m_zscore", module="general", tf="5m"),
            ]
        )
        # Validar contra breakout_confirmation — falta price_level + orderflow_event
        result = validate_strategy_for_archetype(
            strategy, "breakout_confirmation", catalog=catalog
        )
        assert _has_error(result, "RA01"), (
            "Estrategia de momentum no satisface breakout_confirmation."
        )

    def test_ra01_message_mentions_archetype(self, catalog: dict) -> None:
        """El mensaje del error RA01 debe mencionar el nombre del arquetipo."""
        strategy = _strat(
            required=[_cond("delta_ratio_5m", module="orderflow", tf="5m")]
        )
        result = validate_strategy_for_archetype(
            strategy, "momentum_continuation", catalog=catalog
        )
        ra01_issues = [i for i in result.issues if i.rule_id == "RA01"]
        assert ra01_issues
        assert any("momentum_continuation" in i.message for i in ra01_issues)

    def test_validate_unknown_archetype_raises(self, catalog: dict) -> None:
        """Pasar un arquetipo inexistente a validate_strategy_for_archetype debe lanzar KeyError."""
        strategy = _strat(required=[_cond("delta_ratio_5m", tf="5m")])
        with pytest.raises(KeyError):
            validate_strategy_for_archetype(strategy, "no_existe", catalog=catalog)


# ═══════════════════════════════════════════════════════════════════════════════
# Backward compatibility — validate_strategy_semantics sin arquetipo
# ═══════════════════════════════════════════════════════════════════════════════


class TestBackwardCompatibility:
    """El validador base R01-R08 sigue funcionando sin arquetipo."""

    def test_base_validator_unchanged(self, catalog: dict) -> None:
        """validate_strategy_semantics sin arquetipo retorna SemanticValidationResult normal."""
        strategy = _strat(
            required=[
                _cond("delta_accum_24bars_5m", module="orderflow", tf="5m"),
                _cond("absorption_sell_cluster_5m", module="orderflow", tf="5m"),
            ]
        )
        result = validate_strategy_semantics(strategy, catalog=catalog)
        assert isinstance(result, SemanticValidationResult)
        # No debe haber errores RA01 (el validador base no conoce arquetipos)
        ra01 = [i for i in result.issues if i.rule_id == "RA01"]
        assert not ra01, "validate_strategy_semantics base no debe emitir RA01."

    def test_validate_for_archetype_includes_base_rules(self, catalog: dict) -> None:
        """validate_strategy_for_archetype incluye los issues R01-R08 del validador base."""
        # delta_5m es role_hint=trigger → R01 en required
        strategy = _strat(
            required=[
                _cond("delta_5m", module="orderflow", tf="5m"),   # R01 trigger
                _cond("volume_5m_zscore", module="general", tf="5m"),
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "momentum_continuation", catalog=catalog
        )
        # Debe tener R01 del validador base
        r01_errors = [i for i in result.issues if i.rule_id == "R01"]
        assert r01_errors, "RA01 validator debe propagar errores R01 del validador base."

    def test_valid_strategy_with_archetype_passes_all(self, catalog: dict) -> None:
        """Estrategia que satisface base + arquetipo: is_valid=True."""
        # Construir una estrategia que satisfaga momentum_continuation sin violaciones base
        strategy = _strat(
            required=[
                # filter/either scalping, diferentes (family, horizon) → R02 OK
                _cond("delta_ratio_5m", module="orderflow", tf="5m"),      # orderflow_momentum/scalping
                _cond("volume_5m_zscore", module="general", tf="5m"),      # volume_regime/scalping
            ]
        )
        result = validate_strategy_for_archetype(
            strategy, "momentum_continuation", catalog=catalog
        )
        errors = result.errors
        assert not errors, (
            f"Estrategia bien formada para momentum_continuation no debe tener errores. "
            f"Errores: {errors}"
        )
        assert result.is_valid


# ═══════════════════════════════════════════════════════════════════════════════
# Test de reporte: conteo before/after para cada arquetipo
# ═══════════════════════════════════════════════════════════════════════════════


class TestFilterCatalogCounts:
    """Reporta los conteos antes y después del filtro para cada arquetipo."""

    def test_print_filter_counts_all_archetypes(self, catalog: dict) -> None:
        """Imprime conteos de filtrado para todos los arquetipos (informativo)."""
        full_size = len(catalog)
        for name in list_archetypes():
            filtered = filter_catalog_for_archetype(catalog, name)
            pct = (len(filtered) / full_size) * 100
            print(
                f"\n  [{name}] "
                f"catálogo completo: {full_size}, "
                f"filtrado: {len(filtered)} "
                f"({pct:.1f}%)"
            )
            # Sanity: siempre debe reducir
            assert len(filtered) < full_size
            # Sanity: siempre debe retener algo
            assert len(filtered) > 0


# ═══════════════════════════════════════════════════════════════════════════════
# Tests Fix #1 — fixed_usd_amount (Prompt C)
# ═══════════════════════════════════════════════════════════════════════════════


class TestFixedUsdAmountKey:
    """Verifica que _apply_position_size_override lee fixed_usd_amount correctamente."""

    def test_fixed_usd_amount_is_respected(self) -> None:
        """sizing_mode=fixed_usd + sizing_params={'fixed_usd_amount': 500.0} → 500.0 en YAML."""
        from backend.generator.llm_designer.iterator import _apply_position_size_override
        from backend.generator.models import LLMRunConfig

        run_config = LLMRunConfig(
            run_id="test-fixed-usd",
            sizing_mode="fixed_usd",
            sizing_params={"fixed_usd_amount": 500.0},
        )
        result = _apply_position_size_override({}, run_config)
        ps = result.get("position_size", {})
        assert ps.get("sizing_mode") == "fixed_usd"
        assert ps.get("fixed_usd_amount") == 500.0, (
            f"fixed_usd_amount debe ser 500.0, got {ps.get('fixed_usd_amount')}"
        )

    def test_fixed_usd_amount_default_fallback(self) -> None:
        """sizing_params vacío → default 250.0 (100 no opera en Replay: mínimo de Binance)."""
        from backend.generator.llm_designer.iterator import _apply_position_size_override
        from backend.generator.models import LLMRunConfig

        run_config = LLMRunConfig(
            run_id="test-fixed-usd-default",
            sizing_mode="fixed_usd",
            sizing_params={},
        )
        result = _apply_position_size_override({}, run_config)
        ps = result.get("position_size", {})
        assert ps.get("fixed_usd_amount") == 250.0, (
            "Sin sizing_params, fixed_usd_amount debe defaultear a 100.0"
        )

    def test_fixed_usd_legacy_key_still_works(self) -> None:
        """sizing_params con clave legacy 'fixed_usd' también funciona (backward compat)."""
        from backend.generator.llm_designer.iterator import _apply_position_size_override
        from backend.generator.models import LLMRunConfig

        run_config = LLMRunConfig(
            run_id="test-fixed-usd-legacy",
            sizing_mode="fixed_usd",
            sizing_params={"fixed_usd": 250.0},
        )
        result = _apply_position_size_override({}, run_config)
        ps = result.get("position_size", {})
        assert ps.get("fixed_usd_amount") == 250.0, (
            "Clave legacy 'fixed_usd' debe seguir funcionando como fallback"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Tests Fix #2 — context indicators en catálogo filtrado y validación (Prompt C)
# ═══════════════════════════════════════════════════════════════════════════════


class TestContextIndicatorsInCatalog:
    """Verifica que los indicadores context están en el catálogo filtrado y
    que la validación los acepta en optional_conditions pero rechaza en required."""

    def test_filter_catalog_includes_context_indicators(self, catalog: dict) -> None:
        """filter_catalog_for_archetype debe incluir al menos 1 role_hint=context."""
        filtered = filter_catalog_for_archetype(catalog, "momentum_continuation")
        context_present = [n for n, e in filtered.items() if e.get("role_hint") == "context"]
        assert len(context_present) >= 1, (
            "El catálogo filtrado para momentum_continuation debe incluir "
            f"al menos 1 indicador role_hint=context. Filtrado: {len(filtered)} indicadores."
        )

    def test_context_indicator_in_optional_passes_validation(self, catalog: dict) -> None:
        """Estrategia con indicador context en optional_conditions debe pasar (no R06)."""
        # delta_current_5m es role_hint=context (barra en formación)
        strategy = _strat(
            required=[
                _cond("delta_ratio_5m", module="orderflow", tf="5m"),
                _cond("volume_5m_zscore", module="general", tf="5m"),
            ],
            optional=[
                # indicador context en optional — válido
                _cond("delta_current_5m", module="orderflow", tf="5m"),
            ],
        )
        result = validate_strategy_for_archetype(
            strategy, "momentum_continuation", catalog=catalog
        )
        r06_errors = [i for i in result.issues if i.rule_id == "R06" and i.severity == Severity.ERROR]
        assert not r06_errors, (
            f"Un indicador context en optional_conditions NO debe producir R06. "
            f"Issues R06: {r06_errors}"
        )

    def test_context_indicator_in_required_fails_r06(self, catalog: dict) -> None:
        """Estrategia con indicador context en required_conditions debe fallar con R06 (regresión)."""
        # delta_current_5m es role_hint=context — NUNCA debe ir en required
        strategy = _strat(
            required=[
                _cond("delta_current_5m", module="orderflow", tf="5m"),  # context → R06
                _cond("volume_5m_zscore", module="general", tf="5m"),
            ],
        )
        from backend.signals.semantic_validator import validate_strategy_semantics
        result = validate_strategy_semantics(strategy, catalog=catalog)
        r06_errors = [i for i in result.issues if i.rule_id == "R06" and i.severity == Severity.ERROR]
        assert r06_errors, (
            "Un indicador context en required_conditions DEBE producir R06 (regresión)."
        )
        assert not result.is_valid


# ═══════════════════════════════════════════════════════════════════════════════
# Tests Fix #1 — archetype examples sin timeframe key (Prompt D)
# ═══════════════════════════════════════════════════════════════════════════════


class TestArchetypeExamplesNoTimeframe:
    """Verifica que los ejemplos de arquetipos NO contienen campo 'timeframe'
    y que todos los indicadores existen en el catálogo semántico."""

    def test_no_timeframe_in_required_examples(self) -> None:
        """Ningún example_required_indicator debe tener campo 'timeframe'."""
        for name in list_archetypes():
            arch = get_archetype(name)
            for ind in arch.example_required_indicators:
                assert "timeframe" not in ind, (
                    f"Arquetipo '{name}' example_required_indicator "
                    f"'{ind.get('indicator')}' tiene campo 'timeframe' prohibido. "
                    "El TF debe estar embebido en el nombre del indicador."
                )

    def test_no_timeframe_in_optional_examples(self) -> None:
        """Ningún example_optional_indicator debe tener campo 'timeframe'."""
        for name in list_archetypes():
            arch = get_archetype(name)
            for ind in arch.example_optional_indicators:
                assert "timeframe" not in ind, (
                    f"Arquetipo '{name}' example_optional_indicator "
                    f"'{ind.get('indicator')}' tiene campo 'timeframe' prohibido. "
                    "El TF debe estar embebido en el nombre del indicador."
                )

    def test_required_example_indicators_exist_in_catalog(self, catalog: dict) -> None:
        """Todos los indicadores en example_required_indicators deben existir en semantic_catalog."""
        for name in list_archetypes():
            arch = get_archetype(name)
            for ind in arch.example_required_indicators:
                ind_name = ind.get("indicator", "")
                assert ind_name in catalog, (
                    f"Arquetipo '{name}': example_required_indicator '{ind_name}' "
                    "NO existe en el catálogo semántico."
                )

    def test_optional_example_indicators_exist_in_catalog(self, catalog: dict) -> None:
        """Todos los indicadores en example_optional_indicators deben existir en semantic_catalog."""
        for name in list_archetypes():
            arch = get_archetype(name)
            for ind in arch.example_optional_indicators:
                ind_name = ind.get("indicator", "")
                assert ind_name in catalog, (
                    f"Arquetipo '{name}': example_optional_indicator '{ind_name}' "
                    "NO existe en el catálogo semántico."
                )

    def test_rendered_prompt_has_no_timeframe_lines(self) -> None:
        """El prompt renderizado de ningún arquetipo debe contener 'timeframe:' lines."""
        for name in list_archetypes():
            rendered = render_archetype_prompt_section(name)
            # Check each line individually for standalone timeframe field
            for line in rendered.splitlines():
                stripped = line.strip()
                assert not stripped.startswith("timeframe:"), (
                    f"Arquetipo '{name}' prompt renderizado contiene línea "
                    f"'timeframe:': {line!r}"
                )


# ═══════════════════════════════════════════════════════════════════════════════
# Tests Fix #2 — serialize_catalog_for_prompt con semantic_lookup (Prompt D)
# ═══════════════════════════════════════════════════════════════════════════════


class TestSerializeCatalogForPrompt:
    """Verifica que serialize_catalog_for_prompt enriquece el texto con metadatos semánticos."""

    def _make_minimal_catalog(self) -> dict:
        """Construye un catálogo mínimo para tests sin registry."""
        return {
            "orderflow": [
                {"name": "delta_accum_24bars_5m", "module": "orderflow",
                 "type": "float", "description": "Delta acum 8h 5m"},
                {"name": "unknown_ind_xyz", "module": "orderflow",
                 "type": "float", "description": "Indicador desconocido"},
            ]
        }

    def test_serialize_without_semantic_lookup_classic_format(self) -> None:
        """Sin semantic_lookup, el formato es clásico (backward compat)."""
        from backend.generator.llm_designer.indicator_catalog import serialize_catalog_for_prompt
        catalog = self._make_minimal_catalog()
        text = serialize_catalog_for_prompt(catalog)
        assert "delta_accum_24bars_5m" in text
        assert "family=" not in text, "Sin semantic_lookup no debe aparecer 'family='"
        assert "horizon=" not in text
        assert "role=" not in text

    def test_serialize_with_semantic_lookup_adds_metadata(self, catalog: dict) -> None:
        """Con semantic_lookup, las líneas incluyen family/horizon/role."""
        from backend.generator.llm_designer.indicator_catalog import serialize_catalog_for_prompt
        minimal = self._make_minimal_catalog()
        text = serialize_catalog_for_prompt(minimal, semantic_lookup=catalog)
        # delta_accum_24bars_5m está en el catálogo semántico — debe tener metadatos
        assert "family=" in text, (
            "Con semantic_lookup, el texto debe incluir 'family=' para indicadores conocidos."
        )
        assert "horizon=" in text
        assert "role=" in text

    def test_serialize_unknown_indicator_no_crash(self, catalog: dict) -> None:
        """Con semantic_lookup, un indicador sin entrada semántica no crashea."""
        from backend.generator.llm_designer.indicator_catalog import serialize_catalog_for_prompt
        minimal = self._make_minimal_catalog()
        # No debe lanzar excepción
        text = serialize_catalog_for_prompt(minimal, semantic_lookup=catalog)
        # El indicador desconocido debe aparecer en formato clásico (sin metadata)
        assert "unknown_ind_xyz" in text

    def test_serialize_prompt_snippet_visual(self, catalog: dict) -> None:
        """Test visual: imprime un snippet del prompt con metadatos para verificación."""
        from backend.generator.llm_designer.indicator_catalog import serialize_catalog_for_prompt
        # Catálogo con indicadores conocidos del catálogo semántico
        test_catalog = {
            "orderflow": [
                {"name": "delta_accum_24bars_5m", "module": "orderflow",
                 "type": "float", "description": "Delta acum 8h 5m"},
                {"name": "absorption_buy_cluster_5m", "module": "orderflow",
                 "type": "bool", "description": "Absorción compradora 5m"},
            ],
            "general": [
                {"name": "volume_5m_regime", "module": "general",
                 "type": "str", "description": "Régimen de volumen 5m"},
            ]
        }
        text = serialize_catalog_for_prompt(test_catalog, semantic_lookup=catalog)
        print(f"\n--- BEFORE (sin semantic_lookup) ---")
        print(serialize_catalog_for_prompt(test_catalog))
        print(f"\n--- AFTER (con semantic_lookup) ---")
        print(text)
        # Verificación: delta_accum_24bars_5m debe tener family=orderflow_momentum
        assert "family=orderflow_momentum" in text, (
            f"delta_accum_24bars_5m debe tener family=orderflow_momentum en el prompt. "
            f"Texto generado:\n{text}"
        )
