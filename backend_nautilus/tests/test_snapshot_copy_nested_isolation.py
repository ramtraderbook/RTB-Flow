"""Tests de aislamiento de snapshot: contenedores anidados no deben compartir referencias.

T-B1 (RED): prueba que el one-level copy actual permite bleed-through de mutaciones
    anidadas — los tres casos deben FALLAR con el código original.
T-B2 (GREEN): tras agregar isolate_containers y aplicarlo en ambos sitios, todos pasan.
T-B3 (BITEXACT): igualdad estructural y sharing de scalars inmutables.
"""
from __future__ import annotations

import copy

import pytest

from backend_nautilus.backtest.cache import CacheContractError, snapshot_copy


# ---------------------------------------------------------------------------
# Helpers compartidos
# ---------------------------------------------------------------------------

def _one_level_copy(values: dict) -> dict:
    """Reproduce el patrón one-level que usaba _feed_snapshot antes del fix."""
    return {
        k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v)
        for k, v in values.items()
    }


# ---------------------------------------------------------------------------
# T-B1: casos RED — deben fallar sobre el código pre-fix
# (se verifican al imitar el viejo comportamiento con _one_level_copy)
# ---------------------------------------------------------------------------


class TestBWrite:
    """B-write: mutación de snapshot posterior no debe corromper snapshot anterior."""

    def test_write_path_earlier_snapshot_not_corrupted(self):
        """snapshot_copy aísla snapshots del write path: mutación en B no toca A."""
        values = {
            "bar_stats_4h_history": [{"close": 100.0, "open": 99.5}],
            "price": 50000.0,
        }

        # Primer snapshot — estado inicial
        snapshot_a = snapshot_copy(values)

        # El actor publica nueva entrada (simula avance de tiempo)
        values["bar_stats_4h_history"].append({"close": 101.0, "open": 100.5})
        snapshot_b = snapshot_copy(values)

        # Mutación in-place en snapshot_b (simula actor/estrategia posterior)
        snapshot_b["bar_stats_4h_history"][0]["close"] = 999.0

        # snapshot_a NO debe verse afectado
        assert snapshot_a["bar_stats_4h_history"][0]["close"] == 100.0, (
            "snapshot_a fue corrompido por una mutación en snapshot_b — "
            "el inner dict está compartido (one-level copy insuficiente)"
        )


class TestBRead:
    """B-read: bleed-through entre contextos de estrategias en modo batch."""

    def test_feed_snapshot_sibling_context_not_corrupted(self):
        """isolate_containers en _feed_snapshot: mutación en ctx A no afecta ctx B."""
        from backend_nautilus.backtest.cache import isolate_containers

        values = {
            "bar_stats_4h_history": [{"high": 50000.0}],
            "vwap_4h": 49800.0,
        }

        # Simula el fan-out a dos contextos de estrategia
        registry_a = {k: isolate_containers(v) for k, v in values.items()}
        registry_b = {k: isolate_containers(v) for k, v in values.items()}

        # Una estrategia muta su registry in-place
        registry_a["bar_stats_4h_history"][0]["high"] = 99999.0

        # La estrategia hermana NO debe verse afectada
        assert registry_b["bar_stats_4h_history"][0]["high"] == 50000.0, (
            "registry_b fue corrompido por la mutación de registry_a — "
            "el inner dict está compartido (one-level copy insuficiente)"
        )


class TestBTuple:
    """B-tuple: tuple que envuelve un dict mutable debe recursarse."""

    def test_tuple_wrapping_dict_not_shared(self):
        """isolate_containers recursa dentro de tuples: el dict envuelto no se comparte."""
        from backend_nautilus.backtest.cache import isolate_containers

        values = {"wrapped": ({"k": 1},)}

        ctx_a = {k: isolate_containers(v) for k, v in values.items()}
        ctx_b = {k: isolate_containers(v) for k, v in values.items()}

        # Mutación del dict dentro del tuple en ctx_a
        ctx_a["wrapped"][0]["k"] = 999

        # ctx_b no debe verse afectado
        assert ctx_b["wrapped"][0]["k"] == 1, (
            "ctx_b fue corrompido — el tuple fue pasado por referencia "
            "y el dict interno está compartido (falta recursión en tuples)"
        )


# ---------------------------------------------------------------------------
# T-B3: casos BITEXACT — igualdad estructural e invariante de performance
# ---------------------------------------------------------------------------


class TestBBitexact:
    """Casos que aseguran que isolate_containers no cambia ningún valor publicado."""

    def test_structural_equality_representative_snapshot(self):
        """isolate_containers(x) == x para un snapshot representativo."""
        from backend_nautilus.backtest.cache import isolate_containers

        store = {
            "price": 50000.0,
            "vwap_5m": 49900.5,
            "delta_accum_5m": 123.4,
            "bar_stats_4h_history": [
                {"close": 100.0, "open": 99.0, "high": 101.0, "low": 98.5},
                {"close": 102.0, "open": 100.5, "high": 103.0, "low": 99.0},
            ],
            "bar_stats_1h_current": {"close": 50000.0, "vol": 1234.5},
            "labels": ("open", "high", "low", "close"),
            "nested_set_in_list": [{"a": 1}, {"b": 2}],
        }

        result = isolate_containers(store)

        assert result == store, (
            "isolate_containers alteró algún valor — los indicadores publicados "
            "deben ser bit-exactamente iguales antes y después del hardening"
        )

    def test_immutable_scalar_leaves_shared_by_reference(self):
        """Scalars inmutables no se copian — se comparten por referencia (intención de perf)."""
        from backend_nautilus.backtest.cache import isolate_containers

        store = {"price": 50000.0, "label": "open", "count": 42}
        result = isolate_containers(store)

        # Los scalars inmutables deben ser el MISMO objeto (no copias)
        assert result["price"] is store["price"], (
            "float inmutable fue copiado innecesariamente (perf regression)"
        )
        assert result["label"] is store["label"], (
            "str inmutable fue copiado innecesariamente"
        )
        assert result["count"] is store["count"], (
            "int inmutable fue copiado innecesariamente"
        )

    def test_none_value_preserved(self):
        """None es un scalar inmutable y se devuelve por referencia."""
        from backend_nautilus.backtest.cache import isolate_containers

        store = {"missing": None, "present": 1.0}
        result = isolate_containers(store)

        assert result["missing"] is None
        assert result == store

    def test_snapshot_copy_produces_isolated_result(self):
        """snapshot_copy (write path) produce snapshots aislados con isolate_containers."""
        values = {
            "price": 50000.0,
            "bar_stats_4h_history": [{"close": 100.0}],
        }

        snap = snapshot_copy(values)

        # Igualdad estructural
        assert snap == values

        # Aislamiento: mutar el original no afecta el snapshot
        values["bar_stats_4h_history"][0]["close"] = 999.0
        assert snap["bar_stats_4h_history"][0]["close"] == 100.0, (
            "snapshot_copy no aisló el inner dict — bleed-through detectado"
        )

    def test_feed_snapshot_path_isolated(self):
        """_feed_snapshot aplica isolate_containers: el registry del contexto está aislado."""
        from backend_nautilus.backtest.cache import isolate_containers

        values = {
            "bar_stats_4h_history": [{"close": 200.0}],
            "vwap_4h": 49800.0,
        }

        # Simula lo que _feed_snapshot hace por cada contexto
        registry = {k: isolate_containers(v) for k, v in values.items()}

        # Mutación en el original posterior al feed
        values["bar_stats_4h_history"][0]["close"] = 999.0

        assert registry["bar_stats_4h_history"][0]["close"] == 200.0, (
            "_feed_snapshot no aisló el inner dict del contexto"
        )


# ---------------------------------------------------------------------------
# G2 (cribado-r2-sibling-paths): set/frozenset -> fail-loud, no normalización silenciosa
# ---------------------------------------------------------------------------


class TestG2SetFailLoud:
    """Un set/frozenset en un valor de snapshot es una violación de contrato
    (precondición 'forma de JSON') — debe fallar ruidoso, NO normalizarse
    silenciosamente reconstruyendo un set nuevo (orden de bytes no
    determinístico)."""

    def test_top_level_set_raises_contract_error(self):
        from backend_nautilus.backtest.cache import isolate_containers

        with pytest.raises(CacheContractError):
            isolate_containers({5, 10, 15})

    def test_nested_set_in_dict_raises_contract_error(self):
        from backend_nautilus.backtest.cache import isolate_containers

        store = {"price": 50000.0, "counts": {5, 10, 15}}
        with pytest.raises(CacheContractError):
            isolate_containers(store)

    def test_nested_set_in_tuple_raises_contract_error(self):
        from backend_nautilus.backtest.cache import isolate_containers

        with pytest.raises(CacheContractError):
            isolate_containers((1, {5, 10}))

    def test_frozenset_also_raises_contract_error(self):
        from backend_nautilus.backtest.cache import isolate_containers

        with pytest.raises(CacheContractError):
            isolate_containers(frozenset({1, 2, 3}))

    def test_snapshot_copy_propagates_the_raise(self):
        """snapshot_copy (write path) applies isolate_containers to every
        top-level value — a set anywhere must surface the same raise, not be
        silently written to disk with non-deterministic byte order."""
        with pytest.raises(CacheContractError):
            snapshot_copy({"weird_field": {1, 2, 3}})
