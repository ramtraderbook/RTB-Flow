"""T33: Nautilus Money rounding must not raise the ledger alarm (S20/S24)."""
from __future__ import annotations

from decimal import Decimal
import math
from types import SimpleNamespace

import pytest

from backend_nautilus.live import episode_ledger
from backend_nautilus.signals import yaml_signal_strategy as y

START = 1000.0
ALARM = "ledger at position close differs"
EQUITY_ALARM = "does not follow the closed trades"

# Testnet 2026-12-26 15:25-15:28 UTC: (side, qty, price, commission).
REAL_LONG = [
    ("BUY", "0.0020", "49406.10", "0.03952488"),
    ("BUY", "0.0061", "49406.60", "0.12055210"),
    ("SELL", "0.0011", "49396.70", "0.02173454"),
    ("SELL", "0.0020", "49396.70", "0.03951736"),
    ("SELL", "0.0018", "49392.70", "0.03556274"),
    ("SELL", "0.0011", "49392.70", "0.02173278"),
    ("SELL", "0.0018", "49392.70", "0.03556274"),
    ("SELL", "0.0003", "49392.70", "0.00592712"),
]
_MIRROR = {"BUY": "SELL", "SELL": "BUY"}
REAL_SHORT = [(_MIRROR[s], q, p, c) for s, q, p, c in REAL_LONG]
MANY = (
    [("BUY", "0.0001", "49406.10", "0.00197624")] * 100
    + [("SELL", "0.0001", "49396.70", "0.00197587")] * 100
)
CASES = pytest.mark.parametrize(
    "fills", [REAL_LONG, REAL_SHORT, MANY], ids=["long", "short", "200-fills"],
)


def _exact(fills):
    return sum(
        (1 if s == "SELL" else -1) * Decimal(q) * Decimal(p) - Decimal(c)
        for s, q, p, c in fills
    )


def _run(monkeypatch, fills, booked, *, incomplete=None):
    """Reconcile one closed row booked at `booked` against the venue fills."""
    entry_side = fills[0][0]
    trades = [
        {
            "trade_id": str(i + 1), "cid": "E" if s == entry_side else "X",
            "order_id": "1" if s == entry_side else "2", "side": s,
            "qty": float(q), "price": float(p), "commission": float(c),
            "commission_currency": "USDT", "ts": i + 1, "own": True,
        }
        for i, (s, q, p, c) in enumerate(fills)
    ]
    built = episode_ledger.build_ledger(
        [], [], trades=trades, venue_net=0.0, fee_rate=0.0004,
    )
    built["incomplete_reason"] = incomplete
    logs: list[tuple[str, str]] = []
    equity_records: list[float] = []
    gate_deltas: list[float] = []
    st = y.YAMLSignalStrategy.__new__(y.YAMLSignalStrategy)
    st.__dict__.update({
        "native_trade_history": [{
            "id": 1, "status": "CLOSED", "realized_pnl": booked,
            "entry_client_order_id": "E", "entry_order_id": "1",
            "exit_client_order_id": "X", "exit_order_id": "2",
        }],
        "_native_trade_counter": 1,
        "_instrument_id": None, "portfolio": None,
        "_native_result_incomplete_reason": None,
        "_native_session_start_equity": START,
        "_native_current_equity": START + booked,
        "_native_peak_equity": START, "_native_mtm_peak_equity": START,
        "_native_ledger": SimpleNamespace(
            record_equity=lambda row: equity_records.append(row["equity"]),
        ),
        "_record_gate_realized_result": lambda v, p: gate_deltas.append(v),
        "_maybe_trip_gate_on_daily_loss": lambda: None,
    })
    monkeypatch.setattr(y, "_live_intrabar_active", lambda self: True)
    monkeypatch.setattr(
        y.YAMLSignalStrategy, "_sync_live_episode_state",
        lambda self, force=False: built,
    )
    monkeypatch.setattr(y, "logger", SimpleNamespace(**{
        level: (lambda level: lambda msg, *a, **k: logs.append((level, msg % a)))(level)
        for level in ("debug", "info", "warning", "error", "critical")
    }))
    y.YAMLSignalStrategy._reconcile_native_ledger_on_close(st, {"ts_event": 5})
    return st, logs, equity_records, gate_deltas


def _assert_money(st, fills, booked, equity_records, gate_deltas):
    exact = float(_exact(fills))
    rows = st.native_trade_history
    assert [r["realized_pnl"] for r in rows] == [exact]
    target = START + exact
    assert st._native_current_equity == target
    if target != START + booked:
        assert equity_records == [target]
    if abs(target - (START + booked)) > 1e-12:
        assert gate_deltas == [target - (START + booked)]


def _criticals(logs):
    return [m for level, m in logs if level == "critical"]


def test_the_real_difference_is_one_money_unit():
    assert _exact(REAL_LONG) == Decimal("-0.41930426")
    assert Decimal("-0.41930427") - _exact(REAL_LONG) == Decimal("-1E-8")


@CASES
def test_rounding_books_the_exact_value_without_alarm(monkeypatch, fills):
    # Nautilus rounds to 1e-8 per fill: one unit on eight fills (the real
    # log), and here up to half a unit per fill of the 200.
    units = 1 if len(fills) == len(REAL_LONG) else len(fills) // 2
    booked = float(_exact(fills) - units * Decimal("1E-8"))
    st, logs, records, deltas = _run(monkeypatch, fills, booked)
    assert not _criticals(logs), _criticals(logs)
    assert not any(ALARM in m for _, m in logs)
    notes = [m for _, m in logs if "rounding" in m]
    assert any(f"{booked:.8f}" in m for m in notes), logs
    _assert_money(st, fills, booked, records, deltas)


@CASES
def test_difference_just_above_the_limit_is_still_critical(monkeypatch, fills):
    booked = float(_exact(fills)) - (len(fills) * 1e-8 + 5e-9)
    st, logs, records, deltas = _run(monkeypatch, fills, booked)
    assert any(ALARM in m and f"{booked:.8f}" in m for m in _criticals(logs)), logs
    assert any(EQUITY_ALARM in m for m in _criticals(logs)), logs
    _assert_money(st, fills, booked, records, deltas)


@pytest.mark.parametrize("fills", [REAL_LONG, REAL_SHORT], ids=["long", "short"])
def test_missing_fee_of_one_small_fill_is_still_critical(monkeypatch, fills):
    booked = float(_exact(fills) + Decimal(fills[-1][3]))
    st, logs, records, deltas = _run(monkeypatch, fills, booked)
    assert any(ALARM in m for m in _criticals(logs)), logs
    _assert_money(st, fills, booked, records, deltas)


@pytest.mark.parametrize("units,alarm", [(1, False), (900, True)])
def test_incomplete_result_uses_the_same_rule_for_equity(
    monkeypatch, units, alarm,
):
    booked = float(_exact(REAL_LONG) - units * Decimal("1E-8"))
    st, logs, _records, _deltas = _run(
        monkeypatch, REAL_LONG, booked, incomplete="synthetic_fill_used",
    )
    assert bool(_criticals(logs)) is alarm, logs
    assert st._native_current_equity == START + math.fsum(
        r["realized_pnl"] for r in st.native_trade_history
    )
