"""T12 / T11 (S19): detection at the venue also finds a wrong cache."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from backend_nautilus.tests import _t9_live_venue_double as D


def _runner_config():
    path = Path(__file__).resolve().parents[2] / "scripts" / "run_live_nautilus.py"
    spec = importlib.util.spec_from_file_location("_t12_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._intrabar_real_venue_exec_engine_config()


@pytest.fixture
def make(tmp_path, monkeypatch):
    config, engine = _runner_config(), D.LiveExecutionEngine
    monkeypatch.setattr(D, "LiveExecutionEngine", lambda **k: engine(config=config, **k))

    def build(direction="LONG", **k):
        D.EXQ.clear()
        s, v = D.make(tmp_path, direction, **k)
        v.sign = 1 if direction == "LONG" else -1
        return s, v
    return build


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_t11_finds_venue_position_when_cache_is_flat(make, direction):
    s, v = make(direction)
    sign = 1 if direction == "LONG" else -1
    # Venue holds an open position while the session cache believes it is flat.
    v.pos = round(sign * 0.1, 3)
    # The venue position is backed by a real unbooked venue trade (Z3: a
    # position difference is only repaired when unbooked trades add up to it).
    v.trades.append((
        next(v.tid), v.t,
        {"oid": next(v.oid), "S": "BUY" if sign > 0 else "SELL"},
        0.1, v.px,
    ))
    reconciler = s.__dict__["_live_mass_status_reconciler"]
    while v.t < 40_000 and reconciler.status()["repairs"] < 1:
        D.tick(s, v, v.t + 100, 50_000.0)
        v.pump()
    status = reconciler.status()
    assert status["repairs"] >= 1, status
    assert status["counted_reads"] >= 2, status
    # The cache now knows the venue quantity on the session's own position id.
    positions = [
        p for p in v.cache.positions()
        if "EXTERNAL" not in str(p.strategy_id)
    ]
    assert any(abs(float(p.signed_qty) - v.pos) < 1e-9 for p in positions) or v.pos == 0.0
    assert not [
        p for p in v.cache.positions()
        if "EXTERNAL" in str(p.id) or "EXTERNAL" in str(p.strategy_id)
    ]
    # The periodic safety net/owner truth protects or closes the repaired cache
    # exposure; no naked position remains. (The synthetic T11 repair is not an
    # order execution, so the strategy ledger quantity is not compared.)
    D.run(s, v, v.t, v.t + 5_000, 50_000.0, 100)
    assert v.pos == 0 or v.stops() + v.closes() + 1e-9 >= abs(v.pos)
    assert not [p for p in D.problems(s, v) if not p.startswith("LEDGER")]
