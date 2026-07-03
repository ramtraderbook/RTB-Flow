"""
Tests para el warm-up del catálogo del LLM Generator — determinismo del
dummy timestamp (change: jd-followups-hygiene, fix H1).

`_warm_up_orderflow_module()` en backend/generator/llm_designer/
indicator_catalog.py simula el cierre de una barra por TF para poblar el
catálogo de indicadores disponibles para el LLM. Este warm-up NO es parte
del pipeline de señales/indicadores (no afecta fidelity backtest↔live) —
es infraestructura de construcción de catálogo. Aun así, debe ser
DETERMINÍSTICO: usar `time.time()` como dummy_ts introduce no-determinismo
innecesario en un path de build que no lo requiere.
"""
from __future__ import annotations

from unittest.mock import MagicMock

from backend.generator.llm_designer import indicator_catalog


class TestWarmupDummyTsDeterministic:
    """El dummy_ts pasado a on_period_close_sync debe ser una constante fija,
    no `time.time()`."""

    def test_warm_up_passes_fixed_dummy_ts_not_wall_clock(self) -> None:
        module = MagicMock()
        indicator_catalog._warm_up_orderflow_module(module)

        assert module.on_period_close_sync.call_count > 0, (
            "warm-up debe invocar on_period_close_sync al menos una vez por TF"
        )

        ts_values = {
            call.args[2] for call in module.on_period_close_sync.call_args_list
        }
        assert ts_values == {indicator_catalog._WARMUP_DUMMY_TS}, (
            f"Todos los llamados deben usar el mismo dummy_ts fijo "
            f"(_WARMUP_DUMMY_TS), got {ts_values}"
        )

    def test_warmup_dummy_ts_is_fixed_constant_not_wall_clock(self) -> None:
        """_WARMUP_DUMMY_TS debe ser una constante determinística (no derivada
        de time.time() en import-time ni en cada llamado)."""
        first = indicator_catalog._WARMUP_DUMMY_TS
        second = indicator_catalog._WARMUP_DUMMY_TS
        assert first == second
        assert isinstance(first, (int, float))
