"""Verifica que el HeatmapAccumulator incremental == recálculo completo."""
from __future__ import annotations

import random

from backend.indicators.depth.heatmap import HeatmapAccumulator, BIN_SIZE, MAX_SNAPSHOTS


def _naive_bins(snapshots: list[dict], n: int) -> dict:
    """Recalcula stats por bin desde cero (lógica de referencia O(K×N))."""
    all_keys: set[float] = set()
    for snap in snapshots:
        all_keys.update(snap.keys())
    bins: dict[float, dict] = {}
    for key in all_keys:
        bid_qtys = [s[key]["bid_qty"] for s in snapshots if key in s]
        ask_qtys = [s[key]["ask_qty"] for s in snapshots if key in s]
        presence = sum(1 for s in snapshots if key in s)
        bins[key] = {
            "avg_qty_bid": sum(bid_qtys) / len(bid_qtys) if bid_qtys else 0.0,
            "avg_qty_ask": sum(ask_qtys) / len(ask_qtys) if ask_qtys else 0.0,
            "max_qty_bid": max(bid_qtys) if bid_qtys else 0.0,
            "max_qty_ask": max(ask_qtys) if ask_qtys else 0.0,
            "presence_pct": presence / n,
        }
    return bins


def _feed(acc: HeatmapAccumulator, bids: dict, asks: dict, ts: float) -> None:
    """Inyecta un update saltando el throttle de 1s."""
    acc._last_snapshot_time = ts - 2.0
    acc.update(bids, asks)


def test_incremental_matches_full_recompute_with_evictions() -> None:
    """Tras >MAX_SNAPSHOTS updates, las stats incrementales == recálculo naïve."""
    rng = random.Random(42)
    acc = HeatmapAccumulator()
    base = 100_000.0

    n_updates = MAX_SNAPSHOTS + 150  # fuerza evictions
    for i in range(n_updates):
        bids = {}
        asks = {}
        # Niveles que varían: algunos bins entran y salen de la ventana.
        for _ in range(rng.randint(5, 25)):
            bids[base - rng.randint(0, 2000)] = round(rng.uniform(0.1, 50.0), 3)
        for _ in range(rng.randint(5, 25)):
            asks[base + rng.randint(0, 2000)] = round(rng.uniform(0.1, 50.0), 3)
        _feed(acc, bids, asks, ts=1000.0 + i)

    # Referencia: recálculo completo sobre el deque actual.
    naive = _naive_bins(list(acc._snapshots), len(acc._snapshots))

    # Forzar refresh de cualquier max dirty pendiente.
    acc._refresh_dirty_maxes()

    assert set(acc._bin_stats.keys()) == set(naive.keys()), "el set de bins difiere"

    for key, ref in naive.items():
        st = acc._bin_stats[key]
        count = st["count"]
        assert abs(st["bid_sum"] / count - ref["avg_qty_bid"]) < 1e-6, f"avg bid bin {key}"
        assert abs(st["ask_sum"] / count - ref["avg_qty_ask"]) < 1e-6, f"avg ask bin {key}"
        assert abs(st["max_bid"] - ref["max_qty_bid"]) < 1e-6, f"max bid bin {key}"
        assert abs(st["max_ask"] - ref["max_qty_ask"]) < 1e-6, f"max ask bin {key}"
        assert abs(count / len(acc._snapshots) - ref["presence_pct"]) < 1e-9, f"presence bin {key}"


def test_max_recalculated_when_peak_evicted() -> None:
    """Si el snapshot que sale tenía el pico de un bin, el max se recalcula."""
    acc = HeatmapAccumulator()
    key_price = 100_000.0

    # Llenar la ventana: primer snapshot con un pico alto en el bin.
    _feed(acc, {key_price: 999.0}, {}, ts=1000.0)
    for i in range(1, MAX_SNAPSHOTS):
        _feed(acc, {key_price: 1.0}, {}, ts=1000.0 + i)

    bin_key = float((key_price // BIN_SIZE) * BIN_SIZE)
    assert acc._bin_stats[bin_key]["max_bid"] == 999.0

    # Un update más expulsa el snapshot con el pico → max debe bajar a 1.0.
    _feed(acc, {key_price: 1.0}, {}, ts=1000.0 + MAX_SNAPSHOTS)
    acc._refresh_dirty_maxes()
    assert acc._bin_stats[bin_key]["max_bid"] == 1.0, "el max no se recalculó tras expulsar el pico"


def test_bin_removed_when_absent_from_window() -> None:
    """Un bin que deja de aparecer en toda la ventana se elimina de las stats."""
    acc = HeatmapAccumulator()
    transient = 100_000.0
    stable = 90_000.0

    # Primer snapshot incluye el bin transitorio.
    _feed(acc, {transient: 5.0, stable: 5.0}, {}, ts=1000.0)
    # El resto de la ventana NO lo incluye.
    for i in range(1, MAX_SNAPSHOTS + 5):
        _feed(acc, {stable: 5.0}, {}, ts=1000.0 + i)

    bin_transient = float((transient // BIN_SIZE) * BIN_SIZE)
    assert bin_transient not in acc._bin_stats, "el bin transitorio debió eliminarse"
