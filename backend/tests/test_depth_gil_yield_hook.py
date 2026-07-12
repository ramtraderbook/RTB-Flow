"""Tests bit-exact para B3 (hook opcional de yield del GIL entre detectores).

`DepthModule._on_book_changes()` corre la cadena de 15 detectores del
Módulo 3.2 como UN bloque síncrono en el worker thread del scheduler. El
hook (`set_gil_yield_hook`) permite ceder el GIL entre pasos — pero es
PURO interleaving: mismas llamadas, mismo orden, ningún valor computado
puede cambiar. Default None ⇒ el path queda idéntico al de antes de B3
(el chequeo `is not None` es la única diferencia, sin costo de reloj).

Run:
    python -m pytest backend/tests/test_depth_gil_yield_hook.py -v
"""
from __future__ import annotations

import copy

from backend.indicators.base import IndicatorRegistry
from backend.indicators.depth.module import DepthModule


def _normalize_snapshot(snap: dict) -> dict:
    """Neutraliza los campos wall-clock conocidos embebidos en un value.

    Mismo espíritu que el helper de `test_scheduler_gil_and_book_snapshot.py`
    (que solo cubre `pulling_significant_last`): acá además
    `stacking_significant_last["timestamp"]` es otro sello wall-clock de
    display (Módulo 3.2 live-only) — dos runs secuenciales del MISMO código
    jamás coinciden en él porque corren en instantes distintos. Todo lo
    demás se compara bit-exact sin tocar.
    """
    out = copy.deepcopy(snap)
    depth = out.get("depth", {})
    for key in ("pulling_significant_last", "stacking_significant_last"):
        entry = depth.get(key)
        if isinstance(entry, dict):
            entry.pop("timestamp", None)
    return out

# Mismo orden que _DETECT_STEPS_32 en backend/indicators/depth/module.py —
# la lista canónica de pasos de la cadena de detección.
_DETECT_STEPS_32 = [
    "dom", "ob_depth", "heatmap", "pulling", "stacking", "walls",
    "layering", "pay_movement", "absorption_passive", "exhaustion",
    "walls_get_current", "ltht", "spoofing", "flipping", "passive_levels",
]


def _depth_seq() -> list[dict]:
    """Dos snapshots de book — el primero solo siembra el BookTracker
    (`_initialized=False` en su primera llamada, no dispara listeners);
    el segundo dispara `_on_book_changes` con cambios reales."""
    return [
        {
            "timestamp": 1_700_000_000_000,
            "bids": [[50_000.0, 1.0], [49_999.0, 2.0]],
            "asks": [[50_001.0, 1.5], [50_002.0, 0.5]],
        },
        {
            "timestamp": 1_700_000_000_500,
            "bids": [[50_000.0, 1.5], [49_998.5, 3.0]],
            "asks": [[50_001.0, 0.8], [50_003.0, 2.0]],
        },
    ]


def _feed(module: DepthModule) -> None:
    for depth in _depth_seq():
        module.process_depth_sync(depth)


def _spy_wrap(name: str, fn, calls: list[str]):
    def wrapped(*args, **kwargs):
        calls.append(name)
        return fn(*args, **kwargs)

    return wrapped


def _install_spies(module: DepthModule, calls: list[str]) -> None:
    """Envuelve los 15 detectores en el MISMO orden que _DETECT_STEPS_32."""
    module.dom.update = _spy_wrap("dom", module.dom.update, calls)
    module.ob_depth.update = _spy_wrap("ob_depth", module.ob_depth.update, calls)
    module.heatmap.update = _spy_wrap("heatmap", module.heatmap.update, calls)
    module.pulling.on_book_changes = _spy_wrap("pulling", module.pulling.on_book_changes, calls)
    module.stacking.on_book_changes = _spy_wrap("stacking", module.stacking.on_book_changes, calls)
    module.walls.on_book_changes = _spy_wrap("walls", module.walls.on_book_changes, calls)
    module.layering.on_book_changes = _spy_wrap("layering", module.layering.on_book_changes, calls)
    module.pay_movement.on_book_changes = _spy_wrap(
        "pay_movement", module.pay_movement.on_book_changes, calls
    )
    module.absorption_passive.on_book_changes = _spy_wrap(
        "absorption_passive", module.absorption_passive.on_book_changes, calls
    )
    module.exhaustion.update = _spy_wrap("exhaustion", module.exhaustion.update, calls)
    module.walls.get_current_walls = _spy_wrap(
        "walls_get_current", module.walls.get_current_walls, calls
    )
    module.ltht.update = _spy_wrap("ltht", module.ltht.update, calls)
    module.spoofing.update = _spy_wrap("spoofing", module.spoofing.update, calls)
    module.flipping.update = _spy_wrap("flipping", module.flipping.update, calls)
    module.passive_levels.on_book_changes = _spy_wrap(
        "passive_levels", module.passive_levels.on_book_changes, calls
    )


class TestHookUnsetIsNoOp:
    def test_hook_unset_produces_identical_snapshots_across_runs(self) -> None:
        """(a) Hook nunca wireado ⇒ dos runs idénticos producen valores
        idénticos y un hook centinela (jamás asignado) permanece en 0
        invocaciones — prueba que el default None no dispara nada."""
        sentinel_calls: list[int] = []

        def _sentinel() -> None:
            sentinel_calls.append(1)

        registry_a = IndicatorRegistry()
        module_a = DepthModule(registry=registry_a)
        registry_a.register_module(module_a)
        assert module_a._gil_yield_hook is None
        _feed(module_a)

        registry_b = IndicatorRegistry()
        module_b = DepthModule(registry=registry_b)
        registry_b.register_module(module_b)
        assert module_b._gil_yield_hook is None
        _feed(module_b)

        assert _normalize_snapshot(registry_a.get_snapshot()) == _normalize_snapshot(
            registry_b.get_snapshot()
        )
        assert sentinel_calls == [], "el sentinel nunca fue wireado — no debía invocarse"


class TestHookSetVsUnsetIdentity:
    def test_hook_set_preserves_values_and_call_order(self) -> None:
        """(b) Con hook SET vs UNSET sobre el MISMO input: valores publicados
        y orden de invocación de los 15 detectores deben ser idénticos —
        el hook solo intercala, nunca reordena ni recomputa."""
        calls_unset: list[str] = []
        registry_unset = IndicatorRegistry()
        module_unset = DepthModule(registry=registry_unset)
        registry_unset.register_module(module_unset)
        _install_spies(module_unset, calls_unset)
        _feed(module_unset)

        calls_set: list[str] = []
        hook_calls = {"n": 0}

        def _counting_hook() -> None:
            hook_calls["n"] += 1

        registry_set = IndicatorRegistry()
        module_set = DepthModule(registry=registry_set)
        registry_set.register_module(module_set)
        module_set.set_gil_yield_hook(_counting_hook)
        _install_spies(module_set, calls_set)
        _feed(module_set)

        assert calls_set == calls_unset == _DETECT_STEPS_32
        assert _normalize_snapshot(registry_set.get_snapshot()) == _normalize_snapshot(
            registry_unset.get_snapshot()
        )
        assert hook_calls["n"] > 0, "el hook set jamás se invocó — test sin valor"


class TestHookInvokedBetweenDetectors:
    def test_hook_invoked_at_least_once_per_batch(self) -> None:
        """(c) Hook SET ⇒ se invoca al menos una vez por batch de detección
        (en la implementación actual, una vez por cada uno de los 15 pasos)."""
        hook_calls = {"n": 0}

        def _counting_hook() -> None:
            hook_calls["n"] += 1

        registry = IndicatorRegistry()
        module = DepthModule(registry=registry)
        registry.register_module(module)
        module.set_gil_yield_hook(_counting_hook)

        _feed(module)

        assert hook_calls["n"] >= 1
        # Sanity del mecanismo: se invoca una vez por paso de _DETECT_STEPS_32.
        assert hook_calls["n"] == len(_DETECT_STEPS_32)


class TestNoBacktestWiring:
    def test_gil_yield_hook_defaults_to_none_and_stays_unset_without_explicit_wiring(self) -> None:
        """Guard de fidelidad: sin llamar `set_gil_yield_hook` explícitamente
        (como hace SOLO backend/main.py en el carril live), el hook queda
        None — ningún backtest/replay puede activarlo por accidente."""
        registry = IndicatorRegistry()
        module = DepthModule(registry=registry)
        registry.register_module(module)
        assert module._gil_yield_hook is None
