"""Lockstep guard: CVDSnapshot fields <-> RegistryAdapter.set_snapshot explosion.

RegistryAdapter.set_snapshot() hardcodes the CVD key explosion (11 keys per tf).
CVDSnapshot.__new__ declares the 11 cvd fields. These two MUST stay in lockstep:
if someone adds a field to CVDSnapshot but forgets to explode it in set_snapshot,
the new key is silently dropped in the Nautilus registry (never published, never
usable in a strategy) — a silent-dead footgun. This test fails the moment the two
counts diverge, forcing both sites to be updated together.
"""
from __future__ import annotations

import inspect

from backend_nautilus.indicators.orderflow.cvd_actor import CVDSnapshot
from backend_nautilus.registry.adapter import RegistryAdapter


def _make_dummy_snapshot(tf: str) -> CVDSnapshot:
    return CVDSnapshot(
        instrument_id="BTCUSDT",
        timeframe=tf,
        ts_event=0,
        ts_init=0,
        cvd=1.0,
        cvd_percentile=None,
        cvd_change=0.0,
        cvd_direction="flat",
        cvd_divergence=None,
        cvd_divergence_bars_ago=0,
        cvd_divergence_strength=None,
        cvd_divergence_hidden=None,
        cvd_divergence_hidden_bars_ago=0,
        cvd_divergence_hidden_strength=None,
        cvd_history=[],
    )


def test_cvd_snapshot_and_set_snapshot_stay_in_lockstep() -> None:
    # Count the cvd-data parameters declared by the snapshot constructor.
    params = list(inspect.signature(CVDSnapshot.__new__).parameters)
    cvd_fields = [p for p in params if p.startswith("cvd")]

    # Count the keys set_snapshot actually explodes for one timeframe.
    adapter = RegistryAdapter()
    adapter.set_snapshot("5m", _make_dummy_snapshot("5m"))
    exploded = [k for k in adapter._store if k.startswith("cvd") and "5m" in k]

    assert len(exploded) == len(cvd_fields), (
        f"CVDSnapshot declares {len(cvd_fields)} cvd fields ({cvd_fields}) but "
        f"RegistryAdapter.set_snapshot exploded {len(exploded)} keys ({sorted(exploded)}). "
        "They must stay in lockstep — update set_snapshot when adding/removing a CVD field, "
        "or the new key is silently dropped from the Nautilus registry."
    )


def test_set_snapshot_explodes_expected_11_keys() -> None:
    adapter = RegistryAdapter()
    adapter.set_snapshot("1h", _make_dummy_snapshot("1h"))
    exploded = {k for k in adapter._store if k.startswith("cvd")}
    expected = {
        "cvd_1h", "cvd_percentile_1h", "cvd_change_1h", "cvd_direction_1h",
        "cvd_divergence_1h", "cvd_divergence_1h_bars_ago", "cvd_divergence_1h_strength",
        "cvd_divergence_hidden_1h", "cvd_divergence_hidden_1h_bars_ago",
        "cvd_divergence_hidden_1h_strength", "cvd_history_1h",
    }
    assert exploded == expected, f"set_snapshot key contract drifted: {exploded ^ expected}"
