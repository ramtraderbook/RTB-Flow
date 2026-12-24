"""OB Depth — bandas 1/2/5/10% desde el libro live, con cobertura honesta.

Regresión del defecto 2026-12-24: 5%/10% se calculaban desde un snapshot REST
de 1.000 niveles (truncado), mezclándolo como si fuera el libro completo.
El libro WS mantenido por diffs es completo y ahora es la única fuente.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from backend.api import routes
from backend.indicators.base import IndicatorRegistry
from backend.indicators.depth.module import DepthModule
from backend.indicators.depth.ob_depth import OBDepthCalculator

MID = 50_000.0
PCTS = (1, 2, 5, 10)


def _dense_book(*, max_pct: float = 12.0, bid_qty: float = 2.0, ask_qty: float = 1.0):
    """Libro sintético denso: un nivel cada 0.01% de 0.01% hasta max_pct."""
    bids: dict[float, float] = {}
    asks: dict[float, float] = {}
    n = int(round(max_pct / 0.01))
    for i in range(1, n + 1):
        pct = i * 0.01
        bids[round(MID * (1 - pct / 100.0), 1)] = bid_qty
        asks[round(MID * (1 + pct / 100.0), 1)] = ask_qty
    return bids, asks


def _expected(bids, asks, mid=MID):
    out = {}
    for pct in PCTS:
        low = mid * (1 - pct / 100.0)
        high = mid * (1 + pct / 100.0)
        bid = sum(q for p, q in bids.items() if p >= low)
        ask = sum(q for p, q in asks.items() if p <= high)
        out[pct] = (bid, ask)
    return out


def _reseeding_book():
    """Forma post-reseed: ~200 niveles por lado apiñados dentro de 0.4%."""
    bids = {round(MID * (1 - (i * 0.002) / 100.0), 1): 1.0 for i in range(1, 201)}
    asks = {round(MID * (1 + (i * 0.002) / 100.0), 1): 1.0 for i in range(1, 201)}
    return bids, asks


def test_live_book_bands_ignore_truncated_rest_snapshot() -> None:
    bids, asks = _dense_book()
    expected = _expected(bids, asks)
    calc = OBDepthCalculator()

    # Simula el deep book REST truncado (1.000 niveles ≈ 0.25% del precio)
    # que la implementación vieja mezclaba para 5%/10%.
    calc._deep_bids = {p: q for p, q in bids.items() if p >= MID * (1 - 0.0025)}
    calc._deep_asks = {p: q for p, q in asks.items() if p <= MID * (1 + 0.0025)}
    assert calc._deep_bids and calc._deep_asks

    calc.update(bids, asks, MID)
    values = calc.get_indicators()
    for pct in PCTS:
        bid, ask = expected[pct]
        assert values[f"ob_depth_bid_{pct}pct"] == pytest.approx(bid)
        assert values[f"ob_depth_ask_{pct}pct"] == pytest.approx(ask)
        assert values[f"ob_depth_total_{pct}pct"] == pytest.approx(bid + ask)
        assert values[f"ob_depth_ratio_{pct}pct"] == pytest.approx(bid / ask)


def test_band_edges_are_inclusive_and_just_outside_is_excluded() -> None:
    bids, asks = _dense_book()
    low1 = MID * (1 - 0.01)
    high1 = MID * (1 + 0.01)
    # Exactamente en el borde: cuenta. Justo afuera: no cuenta para 1%, sí 2%.
    bids[round(low1, 1)] = 33.3
    bids[round(low1 - 0.1, 1)] = 77.7
    asks[round(high1, 1)] = 44.4
    asks[round(high1 + 0.1, 1)] = 88.8

    calc = OBDepthCalculator()
    calc.update(bids, asks, MID)
    values = calc.get_indicators()
    expected = _expected(bids, asks)
    for pct in PCTS:
        bid, ask = expected[pct]
        assert values[f"ob_depth_bid_{pct}pct"] == pytest.approx(bid)
        assert values[f"ob_depth_ask_{pct}pct"] == pytest.approx(ask)

    # Sanity explícito del borde 1%
    one_bid, one_ask = expected[1]
    without_edge_bid = sum(q for p, q in bids.items() if p >= low1 and p != round(low1, 1))
    assert values["ob_depth_bid_1pct"] != pytest.approx(without_edge_bid)
    assert one_bid > without_edge_bid
    assert values["ob_depth_bid_1pct"] >= 33.3


def test_reseed_truncated_book_publishes_none_and_pressure_none() -> None:
    bids, asks = _reseeding_book()
    calc = OBDepthCalculator()
    calc.update(bids, asks, MID)
    values = calc.get_indicators()

    for pct in PCTS:
        for field in ("bid", "ask", "ratio", "total"):
            assert values[f"ob_depth_{field}_{pct}pct"] is None
    assert values["ob_depth_pressure"] in (None, "UNKNOWN")


def test_single_stray_far_level_does_not_cover_band() -> None:
    bids, asks = _dense_book(max_pct=1.2)
    # Un único nivel perdido lejano en cada lado (20%).
    bids[round(MID * 0.8, 1)] = 5.0
    asks[round(MID * 1.2, 1)] = 5.0

    calc = OBDepthCalculator()
    calc.update(bids, asks, MID)
    values = calc.get_indicators()

    # 1% sí está cubierto (libro denso hasta 1.2%); 2/5/10% no.
    expected = _expected(bids, asks)
    bid1, ask1 = expected[1]
    assert values["ob_depth_bid_1pct"] == pytest.approx(bid1)
    assert values["ob_depth_ask_1pct"] == pytest.approx(ask1)
    for pct in (2, 5, 10):
        for field in ("bid", "ask", "ratio", "total"):
            assert values[f"ob_depth_{field}_{pct}pct"] is None
    assert values["ob_depth_pressure"] in (None, "UNKNOWN")


def test_none_after_reseed_and_recovery_when_covered() -> None:
    reseed_b, reseed_a = _reseeding_book()
    full_b, full_a = _dense_book(bid_qty=2.0, ask_qty=1.0)
    calc = OBDepthCalculator()

    calc.update(full_b, full_a, MID)
    values = calc.get_indicators()
    expected = _expected(full_b, full_a)
    for pct in PCTS:
        bid, ask = expected[pct]
        assert values[f"ob_depth_bid_{pct}pct"] == pytest.approx(bid)
        assert values[f"ob_depth_ask_{pct}pct"] == pytest.approx(ask)
    assert values["ob_depth_ratio_5pct"] == pytest.approx(2.0)
    assert values["ob_depth_pressure"] == "BID_HEAVY"

    # Reseed: el libro vuelve a ~1.000 niveles cerca del touch -> todo None
    calc.update(reseed_b, reseed_a, MID)
    values = calc.get_indicators()
    for pct in PCTS:
        for field in ("bid", "ask", "ratio", "total"):
            assert values[f"ob_depth_{field}_{pct}pct"] is None
    assert values["ob_depth_pressure"] in (None, "UNKNOWN")

    # Recovered: vuelve a cubrir -> valores reales y presión real
    calc.update(full_b, full_a, MID)
    values = calc.get_indicators()
    assert values["ob_depth_bid_5pct"] == pytest.approx(expected[5][0])
    assert values["ob_depth_pressure"] == "BID_HEAVY"


def test_api_ob_depth_returns_null_instead_of_zero_for_uncovered() -> None:
    all_keys = [
        f"ob_depth_{field}_{pct}pct"
        for pct in PCTS
        for field in ("bid", "ask", "ratio", "total")
    ]

    class _FakeModule:
        def __init__(self, values):
            self._values = values

        def get_value(self, key):
            return self._values.get(key)

    fake_module = _FakeModule({**{k: None for k in all_keys}, "ob_depth_pressure": None})
    fake_state = SimpleNamespace(
        indicator_registry=SimpleNamespace(get_module=lambda name: fake_module if name == "depth" else None)
    )
    routes.set_app_state(fake_state)
    try:
        payload = asyncio.run(routes.get_ob_depth())
    finally:
        routes.set_app_state(None)

    for pct in ("1pct", "2pct", "5pct", "10pct"):
        assert payload[pct] == {"bid": None, "ask": None, "ratio": None, "total": None}
    assert payload["pressure"] is None

    # Números presentes se devuelven tal cual (sin coerción).
    numeric = {
        "ob_depth_bid_1pct": 12.5,
        "ob_depth_ask_1pct": 10.0,
        "ob_depth_ratio_1pct": 1.25,
        "ob_depth_total_1pct": 22.5,
        "ob_depth_pressure": "BID_HEAVY",
    }
    fake_module = _FakeModule(numeric)
    fake_state = SimpleNamespace(
        indicator_registry=SimpleNamespace(get_module=lambda name: fake_module if name == "depth" else None)
    )
    routes.set_app_state(fake_state)
    try:
        payload = asyncio.run(routes.get_ob_depth())
    finally:
        routes.set_app_state(None)
    assert payload["1pct"] == {"bid": 12.5, "ask": 10.0, "ratio": 1.25, "total": 22.5}
    assert payload["pressure"] == "BID_HEAVY"


def test_live_book_touches_ob_depth_freshness() -> None:
    registry = IndicatorRegistry()
    module = DepthModule(registry=registry)
    touched: list[tuple[str, float]] = []

    class _FakeSignalEngine:
        def touch_source(self, source: str, ts_ms: float) -> None:
            touched.append((source, ts_ms))

    module.set_signal_engine(_FakeSignalEngine())
    bids, asks = _dense_book()
    ts1 = 1_700_000_000_000
    ts2 = ts1 + 500
    module.process_depth_sync({
        "timestamp": ts1,
        "bids": [[p, q] for p, q in bids.items()],
        "asks": [[p, q] for p, q in asks.items()],
    })
    module.process_depth_sync({
        "timestamp": ts2,
        "bids": [[p, q] for p, q in bids.items()],
        "asks": [[p, q] for p, q in asks.items()],
    })

    assert ("ob_depth", ts2) in touched


def test_rest_poller_is_not_scheduled_or_exposed() -> None:
    registry = IndicatorRegistry()
    module = DepthModule(registry=registry, rest_client=object())
    assert not hasattr(module, "_periodic_ob_depth_refresh")
    assert not hasattr(OBDepthCalculator, "update_rest_depth")

    created: list[str | None] = []

    async def _noop_restore(_db_path: str) -> None:
        return None

    module.passive_levels.restore_from_sqlite = _noop_restore
    original_create_task = asyncio.create_task

    def _capture_task(coro, *, name=None, **kwargs):
        created.append(name)
        coro.close()
        return SimpleNamespace(done=lambda: True)

    asyncio.create_task = _capture_task
    try:
        asyncio.run(module.initialize())
    finally:
        asyncio.create_task = original_create_task

    assert "ob-depth-rest" not in created


def test_ai_evidence_ignores_none_ob_depth() -> None:
    from backend.ai_analysis.claim_extractor import extract_evidence_blocks_from_text
    from backend.ai_analysis.response_parser import AnalysisResponseParser

    snapshot = {
        "ob_depth_bid_1pct": None,
        "ob_depth_ask_1pct": None,
        "ob_depth_ratio_1pct": None,
        "ob_depth_total_1pct": None,
        "ob_depth_ratio_2pct": None,
        "ob_depth_ratio_5pct": None,
        "ob_depth_pressure": None,
    }
    parser = AnalysisResponseParser()
    blocks = extract_evidence_blocks_from_text(
        "El order book muestra una presión clara.",
        snapshot,
        resolve_indicator=parser._resolve_indicator,
        format_value=parser._format_value,
    )
    assert not [b for b in blocks if "ob_depth" in b["indicator"]]
    assert parser._build_evidence_blocks_from_snapshot(snapshot) == []


def test_frontend_snapshot_preserves_null_ob_depth_payload() -> None:
    registry = IndicatorRegistry()
    module = DepthModule(registry=registry)
    registry.register_module(module)
    module._set("ob_depth_bid_5pct", None)
    module._set("ob_depth_pressure", None)

    snapshot = registry.get_frontend_snapshot()
    assert snapshot["depth"]["ob_depth_bid_5pct"] is None
    assert snapshot["depth"]["ob_depth_pressure"] is None
    payload = json.dumps({"type": "indicator_update", "data": snapshot})
    assert '"ob_depth_bid_5pct": null' in payload
    assert '"ob_depth_pressure": null' in payload


# ── Time-gated coverage (seed/swap age in exchange event time) ───────────────


def _feed_module(module, bids, asks, ts_ms, generation="absent", *, throttle_zero=True):
    if throttle_zero:
        module._indicator_throttle = 0
    depth = {
        "timestamp": ts_ms,
        "bids": [[p, q] for p, q in bids.items()],
        "asks": [[p, q] for p, q in asks.items()],
    }
    if generation != "absent":
        depth["generation"] = generation
    module.process_depth_sync(depth)


def _band_fields(values, pct):
    return (
        values.get(f"ob_depth_bid_{pct}pct"),
        values.get(f"ob_depth_ask_{pct}pct"),
        values.get(f"ob_depth_ratio_{pct}pct"),
        values.get(f"ob_depth_total_{pct}pct"),
    )


def _make_depth_module():
    registry = IndicatorRegistry()
    module = DepthModule(registry=registry)
    registry.register_module(module)
    module._indicator_throttle = 0
    return module


def test_seconds_after_seed_all_bands_none_even_with_many_far_levels() -> None:
    bids, asks = _dense_book()  # niveles densos hasta 12% (muy lejos de todos los bordes)
    module = _make_depth_module()
    t0 = 1_700_000_000_000
    _feed_module(module, bids, asks, t0, generation=1)
    _feed_module(module, bids, asks, t0 + 10_000, generation=1)

    for pct in PCTS:
        assert _band_fields(module.get_all_values(), pct) == (None, None, None, None)
    assert module.get_value("ob_depth_pressure") in (None, "UNKNOWN")


def test_each_band_appears_at_its_own_time_without_generation_key() -> None:
    bids, asks = _dense_book()
    module = _make_depth_module()
    t0 = 1_700_000_000_000
    # Sin clave generation: la edad cuenta desde el primer snapshot visto.
    _feed_module(module, bids, asks, t0)
    _feed_module(module, bids, asks, t0 + 5 * 60_000)
    vals = module.get_all_values()
    assert _band_fields(vals, 1) != (None, None, None, None)
    assert _band_fields(vals, 2) != (None, None, None, None)
    assert _band_fields(vals, 5) == (None, None, None, None)
    assert _band_fields(vals, 10) == (None, None, None, None)
    assert module.get_value("ob_depth_pressure") in (None, "UNKNOWN")

    _feed_module(module, bids, asks, t0 + 30 * 60_000)
    vals = module.get_all_values()
    assert _band_fields(vals, 1) != (None, None, None, None)
    assert _band_fields(vals, 2) != (None, None, None, None)
    assert _band_fields(vals, 5) != (None, None, None, None)
    assert _band_fields(vals, 10) == (None, None, None, None)
    assert module.get_value("ob_depth_pressure") not in (None, "UNKNOWN")

    _feed_module(module, bids, asks, t0 + 60 * 60_000)
    vals = module.get_all_values()
    for pct in PCTS:
        assert _band_fields(vals, pct) != (None, None, None, None)


def test_new_seed_generation_resets_age_for_every_band() -> None:
    bids, asks = _dense_book()
    module = _make_depth_module()
    t0 = 1_700_000_000_000
    _feed_module(module, bids, asks, t0, generation=1)
    _feed_module(module, bids, asks, t0 + 60 * 60_000, generation=1)
    vals = module.get_all_values()
    assert all(_band_fields(vals, pct) != (None, None, None, None) for pct in PCTS)

    # Nuevo seed (generation change) en t1: mismo libro con niveles lejanos,
    # pero la edad vuelve a 0 -> ninguna banda publicada.
    t1 = t0 + 60 * 60_000 + 1_000
    _feed_module(module, bids, asks, t1, generation=2)
    vals = module.get_all_values()
    for pct in PCTS:
        assert _band_fields(vals, pct) == (None, None, None, None)
    assert module.get_value("ob_depth_pressure") in (None, "UNKNOWN")

    _feed_module(module, bids, asks, t1 + 5 * 60_000, generation=2)
    vals = module.get_all_values()
    assert _band_fields(vals, 1) != (None, None, None, None)
    assert _band_fields(vals, 2) != (None, None, None, None)
    assert _band_fields(vals, 5) == (None, None, None, None)
    assert _band_fields(vals, 10) == (None, None, None, None)

    _feed_module(module, bids, asks, t1 + 30 * 60_000, generation=2)
    vals = module.get_all_values()
    assert _band_fields(vals, 5) != (None, None, None, None)
    assert _band_fields(vals, 10) == (None, None, None, None)

    _feed_module(module, bids, asks, t1 + 60 * 60_000, generation=2)
    vals = module.get_all_values()
    assert _band_fields(vals, 10) != (None, None, None, None)


def test_time_uses_exchange_event_timestamps_not_wall_clock() -> None:
    bids, asks = _dense_book()
    module = _make_depth_module()
    # Timestamp histórico (2023), muy lejos del wall clock actual.
    t0 = 1_700_000_000_000
    _feed_module(module, bids, asks, t0)
    _feed_module(module, bids, asks, t0 + 5 * 60_000)
    vals = module.get_all_values()
    assert _band_fields(vals, 1) != (None, None, None, None)
    assert _band_fields(vals, 2) != (None, None, None, None)


def test_out_of_order_timestamps_do_not_break_age_or_reset_seed() -> None:
    bids, asks = _dense_book()
    module = _make_depth_module()
    t0 = 1_700_000_000_000
    _feed_module(module, bids, asks, t0)
    _feed_module(module, bids, asks, t0 - 1_000)  # anterior al seed: age 0
    vals = module.get_all_values()
    for pct in PCTS:
        assert _band_fields(vals, pct) == (None, None, None, None)

    _feed_module(module, bids, asks, t0 + 5 * 60_000)
    assert _band_fields(module.get_all_values(), 1) != (None, None, None, None)
    # Llega tarde un evento con timestamp anterior (4 min): no debe romper la
    # cobertura ya alcanzada ni mover la edad hacia atrás.
    _feed_module(module, bids, asks, t0 + 4 * 60_000)
    vals = module.get_all_values()
    assert _band_fields(vals, 1) != (None, None, None, None)
    assert _band_fields(vals, 2) != (None, None, None, None)
    _feed_module(module, bids, asks, t0 + 6 * 60_000)
    assert _band_fields(module.get_all_values(), 1) != (None, None, None, None)


def test_normal_diff_stream_does_not_reset_seed_age() -> None:
    bids, asks = _dense_book()
    module = _make_depth_module()
    t0 = 1_700_000_000_000
    _feed_module(module, bids, asks, t0)
    first_bid = next(iter(bids))
    for k in range(1, 5):
        bids[first_bid] = 2.0 + k * 0.01  # diff normal de cantidad
        _feed_module(module, bids, asks, t0 + k * 60_000)
        vals = module.get_all_values()
        for pct in PCTS:
            assert _band_fields(vals, pct) == (None, None, None, None)
    _feed_module(module, bids, asks, t0 + 5 * 60_000)
    assert _band_fields(module.get_all_values(), 1) != (None, None, None, None)
    assert _band_fields(module.get_all_values(), 2) != (None, None, None, None)


def test_dom_snapshot_exposes_additive_generation_key() -> None:
    from backend.engine.dom import DOMProcessor as EngineDOMProcessor

    proc = EngineDOMProcessor()
    proc.initialize_book([[100.0, 1.0]], [[101.0, 1.0]])
    raw = proc.copy_book_raw()
    assert raw["generation"] == proc._book_generation
    materialized = EngineDOMProcessor.materialize_snapshot(raw)
    assert materialized["generation"] == raw["generation"]

    proc.swap_book({100.0: 2.0}, {101.0: 2.0})
    assert proc.copy_book_raw()["generation"] == raw["generation"] + 1


def test_checkpoint_row_byte_identical_with_and_without_generation_key(tmp_path) -> None:
    from backend.recorder.depth_l2_raw_recorder import DepthL2RawRecorder

    rec = DepthL2RawRecorder(data_dir=str(tmp_path / "rec"), symbol="btcusdt")
    raw_without = {
        "bids": {50000.0: 1.5, 49999.5: 2.25},
        "asks": {50000.5: 0.75, 50001.0: 3.0},
        "timestamp": 1_700_000_000_000.0,
    }
    raw_with = {**raw_without, "generation": 7}
    event_ts_ms = 1_700_000_000_000
    row_without = rec._checkpoint_row(raw_without, event_ts_ms=event_ts_ms, last_u=42)
    row_with = rec._checkpoint_row(raw_with, event_ts_ms=event_ts_ms, last_u=42)
    assert row_with == row_without


# ── Libro inválido: las 17 keys se limpian desde el scheduler ─────────────────

ALL_OB_DEPTH_KEYS = tuple(
    [
        f"ob_depth_{field}_{pct}pct"
        for pct in PCTS
        for field in ("bid", "ask", "ratio", "total")
    ]
    + ["ob_depth_pressure"]
)


def _make_live_stack():
    """DOMProcessor real + DepthModule + IndicatorScheduler con validez wireada."""
    from backend.engine.dom import DOMProcessor
    from backend.utils.indicator_scheduler import IndicatorScheduler

    registry = IndicatorRegistry()
    module = DepthModule(registry=registry)
    registry.register_module(module)
    module._indicator_throttle = 0
    dom = DOMProcessor()
    scheduler = IndicatorScheduler(
        interval_s=2.0,
        depth_module=module,
        indicator_registry=registry,
        depth_book_valid=dom.is_book_valid,
    )
    return dom, module, registry, scheduler


def _init_dom(dom, *, t0_ms=1_700_000_000_000):
    bids, asks = _dense_book(bid_qty=2.0, ask_qty=1.0)
    dom.initialize_book(
        [[p, q] for p, q in bids.items()],
        [[p, q] for p, q in asks.items()],
    )
    dom.apply_depth_update({
        "timestamp": t0_ms,
        "first_update_id": 1,
        "final_update_id": 1,
        "prev_final_update_id": -1,
        "bids": [],
        "asks": [],
    })
    return t0_ms


def _advance_dom_snapshot(scheduler, dom, module, ts_ms, *, prev_u, final_u):
    assert dom.apply_depth_update({
        "timestamp": ts_ms,
        "first_update_id": prev_u + 1,
        "final_update_id": final_u,
        "prev_final_update_id": prev_u,
        "bids": [],
        "asks": [],
    })
    scheduler.push_depth(dom.copy_book_raw())
    scheduler._compute_cycle_sync()


def _age_and_publish(scheduler, dom, module, t0_ms):
    scheduler.push_depth(dom.copy_book_raw())
    scheduler._compute_cycle_sync()
    _advance_dom_snapshot(
        scheduler, dom, module, t0_ms + 60 * 60 * 1000, prev_u=1, final_u=2,
    )
    values = module.get_all_values()
    for key in ALL_OB_DEPTH_KEYS:
        assert values.get(key) is not None, key


def _assert_all_ob_depth_none(module, registry, scheduler) -> None:
    values = module.get_all_values()
    for key in ALL_OB_DEPTH_KEYS:
        assert values.get(key) is None, key
        assert registry.get("depth", key) is None, key
        assert registry.get_frontend_snapshot()["depth"][key] is None, key
        assert scheduler.frontend_snapshot()["depth"][key] is None, key


def test_aged_live_book_publishes_all_bands() -> None:
    dom, module, registry, scheduler = _make_live_stack()
    t0 = _init_dom(dom)
    _age_and_publish(scheduler, dom, module, t0)
    assert module.get_value("ob_depth_pressure") == "BID_HEAVY"


def test_gap_clears_all_17_keys_without_any_later_depth_message() -> None:
    dom, module, registry, scheduler = _make_live_stack()
    t0 = _init_dom(dom)
    _age_and_publish(scheduler, dom, module, t0)

    dom.invalidate_book("gap secuencia")
    scheduler._compute_cycle_sync()  # no push_depth after invalidation

    _assert_all_ob_depth_none(module, registry, scheduler)

    routes.set_app_state(SimpleNamespace(
        indicator_registry=registry,
        signal_engine=None,
    ))
    try:
        payload = asyncio.run(routes.get_ob_depth())
    finally:
        routes.set_app_state(None)
    for pct in ("1pct", "2pct", "5pct", "10pct"):
        assert payload[pct] == {"bid": None, "ask": None, "ratio": None, "total": None}
    assert payload["pressure"] is None


def test_queued_older_valid_snapshot_does_not_republish_after_invalidation() -> None:
    dom, module, registry, scheduler = _make_live_stack()
    t0 = _init_dom(dom)
    _age_and_publish(scheduler, dom, module, t0)

    # Snapshot válido y ya aged queda encolado en el scheduler; luego el libro
    # se invalida antes de que el worker lo consuma.
    queued = dom.copy_book_raw()
    scheduler.push_depth(queued)
    dom.invalidate_book("transporte perdido")
    scheduler._compute_cycle_sync()

    _assert_all_ob_depth_none(module, registry, scheduler)


def test_reseed_recovers_only_after_new_age_and_reach() -> None:
    dom, module, registry, scheduler = _make_live_stack()
    t0 = _init_dom(dom)
    _age_and_publish(scheduler, dom, module, t0)
    dom.invalidate_book("gap secuencia")
    scheduler._compute_cycle_sync()
    _assert_all_ob_depth_none(module, registry, scheduler)

    bids, asks = _dense_book(bid_qty=2.0, ask_qty=1.0)
    dom.swap_book(bids, asks)
    t1 = t0 + 2 * 60 * 60 * 1000
    dom.apply_depth_update({
        "timestamp": t1,
        "first_update_id": 100,
        "final_update_id": 100,
        "prev_final_update_id": -1,
        "bids": [],
        "asks": [],
    })
    scheduler.push_depth(dom.copy_book_raw())
    scheduler._compute_cycle_sync()
    # Nuevo seed: edad 0 -> sigue sin publicar.
    _assert_all_ob_depth_none(module, registry, scheduler)

    _advance_dom_snapshot(
        scheduler, dom, module, t1 + 60 * 60 * 1000, prev_u=100, final_u=101,
    )
    values = module.get_all_values()
    for key in ALL_OB_DEPTH_KEYS:
        assert values.get(key) is not None, key


def test_invalid_book_does_not_touch_ob_depth_freshness() -> None:
    dom, module, registry, scheduler = _make_live_stack()
    touched: list[tuple[str, float]] = []

    class _FakeSignalEngine:
        def touch_source(self, source: str, ts_ms: float) -> None:
            touched.append((source, ts_ms))

    module.set_signal_engine(_FakeSignalEngine())
    t0 = _init_dom(dom)
    _age_and_publish(scheduler, dom, module, t0)
    assert any(src == "ob_depth" for src, _ in touched)
    touched.clear()

    dom.invalidate_book("gap secuencia")
    scheduler.push_depth(dom.copy_book_raw())  # old snapshot queued pre-gap
    for _ in range(3):
        scheduler._compute_cycle_sync()
        _assert_all_ob_depth_none(module, registry, scheduler)
    assert touched == []


def test_main_wires_live_dom_book_validity_into_scheduler(monkeypatch) -> None:
    import backend.main as main_mod

    registry = IndicatorRegistry()
    module = DepthModule(registry=registry)
    registry.register_module(module)
    module._indicator_throttle = 0

    from backend.engine.dom import DOMProcessor

    dom = DOMProcessor()
    state = SimpleNamespace(
        indicator_registry=registry,
        dom_processor=dom,
        last_aggtrade_ts_ms=None,
    )
    scheduler = main_mod._create_indicator_scheduler(state, module, None, None)

    t0 = _init_dom(dom)
    _age_and_publish(scheduler, dom, module, t0)
    dom.invalidate_book("gap secuencia")
    scheduler._compute_cycle_sync()
    _assert_all_ob_depth_none(module, registry, scheduler)
