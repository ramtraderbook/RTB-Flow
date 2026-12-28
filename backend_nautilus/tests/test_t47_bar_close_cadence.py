"""T47 follow-up: bar_close reads while exposed and stores the post-repair net."""
from __future__ import annotations

import pytest

from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_t47_algo_finished_terminal as T
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])
MODES = pytest.mark.parametrize("mode", ["bar_close", "on_change"])


def _ledger_reasons(state):
    reasons = []
    for ep in list(state.get("episodes") or []) + [state.get("open_episode")]:
        if isinstance(ep, dict):
            reasons.extend(ep.get("reasons") or [])
            if ep.get("reason"):
                reasons.append(ep["reason"])
    return reasons


@DIRS
def test_run10_bar_close_repairs_target_and_state_within_6s(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = T._session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.004)], mode="bar_close",
    )
    rec = s.__dict__["_live_mass_status_reconciler"]
    rec._exposure_interval_ms = 5_000.0  # production live cadence
    try:
        T._open(s, v)
        R8._run(s, v, v.t + 500, v.px)
        target = next(
            o for o in v.o.values()
            if o.get("k") == "LIMIT" and o.get("r") and o.get("live")
        )
        qty = float(target["q"]) - float(target["z"])
        v.drop = lambda m: (
            m.get("e") == "ORDER_TRADE_UPDATE"
            and m["o"].get("c") == target["c"]
        )
        t0 = v.t
        v.fill(target, qty)
        gone_at = None
        while v.t < t0 + 7_000:
            D.run(s, v, v.t, v.t + 50, v.px, 50)
            state = s.__dict__.get("_live_episode_state") or {}
            repaired = abs(
                float(s.portfolio.net_position(s._instrument_id)) - v.pos
            ) <= 1e-9
            if (
                repaired and state
                and "venue_net_differs" not in _ledger_reasons(state)
            ):
                gone_at = v.t - t0
                break
        state = s.__dict__.get("_live_episode_state") or {}
        assert abs(float(s.portfolio.net_position(s._instrument_id)) - v.pos) <= 1e-9
        assert "venue_net_differs" not in _ledger_reasons(state), _ledger_reasons(state)
        assert gone_at is not None and gone_at <= 6_000, gone_at
    finally:
        ledger.close()


def _count_reads(tmp_path, monkeypatch, mode, exposed):
    s, v, ledger = T._session(
        tmp_path, "LONG", monkeypatch, entry=[(5, 0.002)], mode=mode,
    )
    rec = s.__dict__["_live_mass_status_reconciler"]
    rec._exposure_interval_ms = 5_000.0
    try:
        if exposed:
            T._open(s, v)
        base = rec.status()["reads"]
        start = v.t
        while v.t < start + 60_000:
            D.run(s, v, v.t, v.t + 100, v.px, 100)
        reads = rec.status()["reads"] - base
        return reads, reads * 11.0
    finally:
        ledger.close()


@MODES
def test_reads_per_minute_healthy_stream(tmp_path, monkeypatch, mode):
    exposed_reads, exposed_weight = _count_reads(
        tmp_path, monkeypatch, mode, exposed=True,
    )
    flat_reads, flat_weight = _count_reads(
        tmp_path, monkeypatch, mode, exposed=False,
    )
    if mode == "bar_close":
        assert 10 <= exposed_reads <= 12, exposed_reads
        assert exposed_weight == exposed_reads * 11.0
        assert flat_reads == 0 and flat_weight == 0.0, flat_reads
    else:
        assert 10 <= exposed_reads <= 12, exposed_reads
        assert 1 <= flat_reads <= 2, flat_reads
        assert flat_weight == flat_reads * 11.0
    assert exposed_weight <= 132.0 and flat_weight <= 22.0
