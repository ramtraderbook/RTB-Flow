"""Tests unitarios e integración para FreshnessTracker.

Cubre:
  - FreshnessTracker (10 tests): touch, staleness, umbrales, report, reset
  - get_source_for_indicator (6 tests): prefijos, longest-match, default
  - TriggerEvaluator + freshness (4 tests): Nivel 1/2, backtest bypass
  - check_transitions (2 tests): fresh→stale y stale→fresh
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from backend.signals.freshness import FreshnessConfig, FreshnessTracker, get_source_for_indicator
from backend.signals.context_state import ContextState
from backend.signals.trigger_evaluator import TriggerEvaluator
from backend.signals.models import (
    OptionalConditionsConfig,
    SignalCondition,
    Strategy,
)


# ── Constantes de tiempo ──────────────────────────────────────────────────────

_NOW_MS = 1_000_000_000_000.0  # timestamp fijo, 1 billón ms ≈ sep 2001


# ── Fakes compartidos ─────────────────────────────────────────────────────────

class FakeRegistry:
    """Registry mínimo para tests de TriggerEvaluator."""

    def __init__(self, data: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        self._data: Dict[str, Dict[str, Any]] = data or {}
        # Por defecto, los módulos que tienen datos existen
        self._modules = set(self._data.keys())

    def get(self, module: str, key: str) -> Any:
        return self._data.get(module, {}).get(key)

    def get_module(self, module: str) -> Any:
        return self if module in self._modules else None

    def set(self, module: str, key: str, value: Any) -> None:
        if module not in self._data:
            self._data[module] = {}
        self._data[module][key] = value


def _make_context(
    market_mode: str = "TRENDING_BULLISH",
    long_allowed: bool = True,
    now_ms: float = _NOW_MS,
) -> ContextState:
    """Construye un ContextState válido para tests de TriggerEvaluator."""
    ctx = ContextState(
        evaluated_at=now_ms - 1_000,
        valid_until=now_ms + 14_400_000,   # 4h de validez
        market_mode=market_mode,
        long_context_allowed=long_allowed,
        short_context_allowed=True,
    )
    return ctx


def _make_strategy(
    direction: str = "LONG",
    required_conditions: Optional[List[SignalCondition]] = None,
    optional_conditions: Optional[List[SignalCondition]] = None,
    min_optional: int = 1,
) -> Strategy:
    """Strategy mínima para tests."""
    opt_config: Optional[OptionalConditionsConfig] = None
    if optional_conditions is not None:
        opt_config = OptionalConditionsConfig(
            min_required=min_optional,
            conditions=optional_conditions,
        )
    return Strategy(
        name="Test_Freshness",
        version="1.0",
        description="Test",
        direction=direction,
        required_conditions=required_conditions or [],
        optional_conditions=opt_config,
        allowed_market_modes=["TRENDING_BULLISH", "TRENDING_BEARISH", "RANGE", "TRANSITION"],
    )


def _cond(
    indicator: str,
    timeframe: Optional[str] = None,
    description: str = "",
    module: str = "orderflow",
    operator: str = ">",
    value: Any = 0,
) -> SignalCondition:
    """Construye un SignalCondition con defaults razonables."""
    return SignalCondition(
        module=module,
        indicator=indicator,
        timeframe=timeframe,
        operator=operator,
        value=value,
        description=description or f"{indicator}_{timeframe or 'no_tf'}",
    )


def _evaluator(
    registry: Optional[FakeRegistry] = None,
    freshness_tracker: Optional[FreshnessTracker] = None,
) -> TriggerEvaluator:
    return TriggerEvaluator(
        registry=registry or FakeRegistry(),
        freshness_tracker=freshness_tracker,
    )


# ── 1. FreshnessTracker ────────────────────────────────────────────────────────

class TestFreshnessTracker:
    """Tests del tracker de frescura: touch, staleness, umbrales, reporte, reset."""

    def test_fresh_after_touch(self):
        """touch() inmediato → is_fresh() True."""
        tracker = FreshnessTracker()
        now = _NOW_MS
        tracker.touch("aggTrade", now)
        assert tracker.is_fresh("aggTrade", now) is True

    def test_stale_never_touched(self):
        """Source que nunca se actualizó → is_fresh() False."""
        tracker = FreshnessTracker()
        assert tracker.is_fresh("aggTrade", _NOW_MS) is False

    def test_stale_after_timeout(self):
        """Touch hace 15s, max_age aggTrade=10s → stale."""
        tracker = FreshnessTracker()
        touch_ms = _NOW_MS - 15_000   # 15 segundos atrás
        tracker.touch("aggTrade", touch_ms)
        assert tracker.is_fresh("aggTrade", _NOW_MS) is False

    def test_depth_has_more_reconnect_tolerance(self):
        """depth tolera cortes breves → 10s fresh, 16s stale."""
        tracker = FreshnessTracker()
        tracker.touch("depth", _NOW_MS - 10_000)
        assert tracker.is_fresh("depth", _NOW_MS) is True
        tracker.touch("depth", _NOW_MS - 16_000)
        assert tracker.is_fresh("depth", _NOW_MS) is False

    def test_fresh_within_threshold(self):
        """Touch hace 8s, max_age aggTrade=10s → fresh."""
        tracker = FreshnessTracker()
        touch_ms = _NOW_MS - 8_000    # 8 segundos atrás
        tracker.touch("aggTrade", touch_ms)
        assert tracker.is_fresh("aggTrade", _NOW_MS) is True

    def test_default_max_age(self):
        """Source no listado en config → usa 'default' (30s)."""
        tracker = FreshnessTracker()
        # Tocar source desconocido hace 25s (dentro del default de 30s)
        tracker.touch("unknown_source_xyz", _NOW_MS - 25_000)
        assert tracker.is_fresh("unknown_source_xyz", _NOW_MS) is True
        # Tocar hace 35s (fuera del default de 30s)
        tracker.touch("unknown_source_xyz", _NOW_MS - 35_000)
        assert tracker.is_fresh("unknown_source_xyz", _NOW_MS) is False

    def test_get_stale_sources_mixed(self):
        """2 sources frescos + 1 stale → get_stale_sources() lista solo el stale."""
        tracker = FreshnessTracker()
        # aggTrade y depth frescos
        tracker.touch("aggTrade", _NOW_MS - 1_000)  # 1s atrás, max=10s → fresh
        tracker.touch("depth", _NOW_MS - 1_000)     # 1s atrás, max=5s  → fresh
        # markPrice stale: tocado hace 15s, max=10s
        tracker.touch("markPrice", _NOW_MS - 15_000)

        stale = tracker.get_stale_sources(_NOW_MS)

        assert "markPrice" in stale
        assert "aggTrade" not in stale
        assert "depth" not in stale

    def test_has_critical_stale_depth(self):
        """depth stale (nunca tocado) → has_critical_stale = (True, ['depth'])."""
        tracker = FreshnessTracker()
        # Tocar aggTrade para que no interfiera
        tracker.touch("aggTrade", _NOW_MS)

        has_problem, critical = tracker.has_critical_stale(_NOW_MS)

        assert has_problem is True
        assert "depth" in critical
        assert "aggTrade" not in critical

    def test_force_order_generous_threshold_and_not_critical(self):
        """H9.3: forceOrder (liquidaciones) era el único stream crítico sin
        tracking de freshness. Debe existir con umbral generoso (esporádico
        por naturaleza) y NUNCA marcarse crítico — su ausencia prolongada es
        normal, no una falla del pipeline."""
        tracker = FreshnessTracker()

        # Nunca tocado → stale, pero NO crítico (no debe forzar has_critical_stale).
        tracker.touch("aggTrade", _NOW_MS)
        tracker.touch("depth", _NOW_MS)
        has_problem, critical = tracker.has_critical_stale(_NOW_MS)
        assert has_problem is False
        assert "forceOrder" not in critical
        assert "forceOrder" in tracker.get_stale_sources(_NOW_MS)

        # Tocado hace 30min → sigue fresh (umbral generoso, no como aggTrade).
        tracker.touch("forceOrder", _NOW_MS - 30 * 60 * 1000)
        assert tracker.is_fresh("forceOrder", _NOW_MS) is True

        # Tocado hace 2h → ahora sí stale, pero sigue sin ser crítico.
        tracker.touch("forceOrder", _NOW_MS - 2 * 3600 * 1000)
        assert tracker.is_fresh("forceOrder", _NOW_MS) is False
        has_problem, critical = tracker.has_critical_stale(_NOW_MS)
        assert has_problem is False
        assert "forceOrder" not in critical

    def test_force_order_appears_in_health_report_after_touch(self):
        """forceOrder debe aparecer en el reporte de salud como cualquier
        otro source, una vez tocado."""
        tracker = FreshnessTracker()
        tracker.touch("forceOrder", _NOW_MS - 5_000)

        report = tracker.get_health_report(_NOW_MS)

        assert "forceOrder" in report
        entry = report["forceOrder"]
        assert entry["is_fresh"] is True
        assert entry["is_critical"] is False

    def test_no_critical_stale_when_only_oi_stale(self):
        """depth y aggTrade frescos, OI stale → has_critical_stale = (False, [])."""
        tracker = FreshnessTracker()
        tracker.touch("aggTrade", _NOW_MS)
        tracker.touch("depth", _NOW_MS)
        # open_interest sin tocar (stale, pero no crítico)

        has_problem, critical = tracker.has_critical_stale(_NOW_MS)

        assert has_problem is False
        assert critical == []

    def test_health_report_complete(self):
        """get_health_report() retorna estructura completa por source."""
        tracker = FreshnessTracker()
        tracker.touch("aggTrade", _NOW_MS - 2_000)

        report = tracker.get_health_report(_NOW_MS)

        assert "aggTrade" in report
        entry = report["aggTrade"]
        assert "last_updated_ms" in entry
        assert "age_seconds" in entry
        assert "max_age_seconds" in entry
        assert "is_fresh" in entry
        assert "is_critical" in entry
        # aggTrade tiene age ~2s, max=10s → fresh
        assert entry["is_fresh"] is True
        assert entry["is_critical"] is True
        assert abs(entry["age_seconds"] - 2.0) < 0.1

    def test_reset_clears_all(self):
        """reset() limpia todo el estado → todos los sources quedan stale."""
        tracker = FreshnessTracker()
        tracker.touch("aggTrade", _NOW_MS)
        tracker.touch("depth", _NOW_MS)

        assert tracker.is_fresh("aggTrade", _NOW_MS) is True

        tracker.reset()

        assert tracker.is_fresh("aggTrade", _NOW_MS) is False
        assert tracker.is_fresh("depth", _NOW_MS) is False


# ── 2. get_source_for_indicator ───────────────────────────────────────────────

class TestGetSourceForIndicator:
    """Tests del mapeo indicador → source group por prefijo más largo."""

    def test_dom_indicator(self):
        """Indicadores DOM → source 'depth'."""
        assert get_source_for_indicator("dom_imbalance_pct") == "depth"

    def test_delta_indicator(self):
        """Indicadores delta → source 'aggTrade'."""
        assert get_source_for_indicator("delta_5m") == "aggTrade"

    def test_oi_indicator(self):
        """Indicadores OI → source 'open_interest'."""
        assert get_source_for_indicator("oi_change_pct_4h") == "open_interest"

    def test_longest_prefix_wins(self):
        """'price_above_vwap_session' matchea 'price_above_vwap' (len=16)
        antes que 'price' (len=5) → 'aggTrade', no 'markPrice'."""
        result = get_source_for_indicator("price_above_vwap_session")
        assert result == "aggTrade"

    def test_unknown_indicator_returns_default(self):
        """Indicador sin prefijo conocido → 'default'."""
        assert get_source_for_indicator("something_completely_random_xyz") == "default"

    def test_wall_indicator(self):
        """'nearest_bid_wall' es entrada exacta en el mapa → 'depth'."""
        assert get_source_for_indicator("nearest_bid_wall") == "depth"


# ── 3. TriggerEvaluator + FreshnessTracker ────────────────────────────────────

class TestTriggerEvaluatorFreshness:
    """Integración: FreshnessTracker actúa correctamente en evaluate_strategy()."""

    def test_critical_stale_forces_hold(self):
        """depth stale → Nivel 1: HOLD con reason 'critical_data_stale'."""
        tracker = FreshnessTracker()
        tracker.touch("aggTrade", _NOW_MS)
        # depth nunca tocado → stale (critical)

        registry = FakeRegistry({"orderflow": {"delta_1h": 500}})
        evaluator = _evaluator(registry=registry, freshness_tracker=tracker)

        strategy = _make_strategy(required_conditions=[
            _cond("delta", "1h", "Delta 1H"),
        ])
        ctx = _make_context(now_ms=_NOW_MS)
        result = evaluator.evaluate_strategy(strategy, ctx, _NOW_MS)

        assert result.signal == "HOLD"
        assert "critical_data_stale" in result.reason

    def test_non_critical_stale_ignores_condition(self):
        """aggTrade y depth frescos, open_interest stale.
        Condición OI se omite; condición delta sí se evalúa."""
        tracker = FreshnessTracker()
        tracker.touch("aggTrade", _NOW_MS)
        tracker.touch("depth", _NOW_MS)
        # open_interest no tocado → stale (no crítico)

        registry = FakeRegistry({
            "orderflow": {
                "delta_1h": 500,            # > 0 → condición True
                "oi_squeeze_1h": True,      # existe pero su source estará stale
            }
        })
        evaluator = _evaluator(registry=registry, freshness_tracker=tracker)

        strategy = _make_strategy(required_conditions=[
            _cond("delta", "1h", "Delta 1H positivo"),
            _cond("oi_squeeze", "1h", "OI Squeeze 1H"),
        ])
        ctx = _make_context(now_ms=_NOW_MS)
        result = evaluator.evaluate_strategy(strategy, ctx, _NOW_MS)

        # Nivel 1 no disparó (críticos frescos)
        assert "critical_data_stale" not in result.reason
        # Condición delta evaluada; condición OI omitida (su source es stale)
        assert "Delta 1H positivo" in result.required_met
        assert result.required_met["Delta 1H positivo"] is True
        # OI squeeze falla porque open_interest está stale
        assert "OI Squeeze 1H" in result.required_met
        assert result.required_met["OI Squeeze 1H"] is False

    def test_all_fresh_normal_flow(self):
        """Todos los sources frescos → ambas condiciones evaluadas normalmente."""
        tracker = FreshnessTracker()
        tracker.touch("aggTrade", _NOW_MS)
        tracker.touch("depth", _NOW_MS)
        tracker.touch("open_interest", _NOW_MS)

        registry = FakeRegistry({
            "orderflow": {
                "delta_1h": 500,
                "oi_squeeze_1h": True,
            }
        })
        evaluator = _evaluator(registry=registry, freshness_tracker=tracker)

        strategy = _make_strategy(required_conditions=[
            _cond("delta", "1h", "Delta 1H positivo"),
            _cond("oi_squeeze", "1h", "OI Squeeze 1H"),
        ])
        ctx = _make_context(now_ms=_NOW_MS)
        result = evaluator.evaluate_strategy(strategy, ctx, _NOW_MS)

        # Ambas condiciones en required_met (todas evaluadas)
        assert "Delta 1H positivo" in result.required_met
        assert result.required_met["Delta 1H positivo"] is True
        assert "OI Squeeze 1H" in result.required_met
        assert result.required_met["OI Squeeze 1H"] is True

    def test_backtest_skips_freshness(self):
        """freshness_tracker=None → todos los checks omitidos, evaluación normal."""
        # Sin tracker: open_interest stale no importa
        registry = FakeRegistry({
            "orderflow": {
                "delta_1h": 500,
                "oi_squeeze_1h": True,
            }
        })
        # freshness_tracker=None → modo backtest
        evaluator = _evaluator(registry=registry, freshness_tracker=None)

        strategy = _make_strategy(required_conditions=[
            _cond("delta", "1h", "Delta 1H positivo"),
            _cond("oi_squeeze", "1h", "OI Squeeze 1H"),
        ])
        ctx = _make_context(now_ms=_NOW_MS)
        result = evaluator.evaluate_strategy(strategy, ctx, _NOW_MS)

        # Sin tracker → ambas condiciones evaluadas (ningún check de frescura)
        assert "Delta 1H positivo" in result.required_met
        assert result.required_met["Delta 1H positivo"] is True
        assert "OI Squeeze 1H" in result.required_met
        assert result.required_met["OI Squeeze 1H"] is True
        # No HOLD por frescura
        assert "critical_data_stale" not in result.reason


# ── 4. check_transitions ──────────────────────────────────────────────────────

class TestCheckTransitions:
    """Tests de detección de cambios de estado fresh↔stale."""

    def test_transition_fresh_to_stale(self):
        """Source pasa de fresh a stale → check_transitions() detecta 'stale'."""
        tracker = FreshnessTracker()
        # T=0: tocar aggTrade → fresh
        t0 = 0.0
        tracker.touch("aggTrade", t0)

        # Primera llamada: registra estado fresh, sin transiciones emitidas
        transitions_first = tracker.check_transitions(t0)
        assert all(tr["source"] != "aggTrade" for tr in transitions_first), (
            "Primera llamada no debe emitir transición (no hay estado previo)"
        )

        # T=15000ms (15s después): aggTrade stale (max_age=10s)
        t1 = 15_000.0
        transitions_second = tracker.check_transitions(t1)

        aggTrade_tr = [tr for tr in transitions_second if tr["source"] == "aggTrade"]
        assert len(aggTrade_tr) == 1, "Debe haber exactamente 1 transición para aggTrade"
        assert aggTrade_tr[0]["status"] == "stale"
        assert aggTrade_tr[0]["age_seconds"] == pytest.approx(15.0, abs=0.2)
        assert aggTrade_tr[0]["max_age_seconds"] == 10.0
        assert "impact" in aggTrade_tr[0]

    def test_transition_stale_to_fresh(self):
        """Source pasa de stale a fresh → check_transitions() detecta 'recovered'."""
        tracker = FreshnessTracker()
        # T=0: aggTrade nunca tocado → stale

        # Primera llamada: registra estado stale, sin transiciones
        transitions_first = tracker.check_transitions(0.0)
        assert all(tr["source"] != "aggTrade" for tr in transitions_first), (
            "Primera llamada no debe emitir transición"
        )

        # Tocar aggTrade → ahora fresh
        t1 = 1_000.0
        tracker.touch("aggTrade", t1)
        transitions_second = tracker.check_transitions(t1)

        aggTrade_tr = [tr for tr in transitions_second if tr["source"] == "aggTrade"]
        assert len(aggTrade_tr) == 1, "Debe haber exactamente 1 transición para aggTrade"
        assert aggTrade_tr[0]["status"] == "recovered"
        assert aggTrade_tr[0]["age_seconds"] == pytest.approx(0.0, abs=0.1)
        assert aggTrade_tr[0]["max_age_seconds"] == 10.0
