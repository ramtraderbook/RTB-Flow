"""An armed start reads the venue itself, whatever was declared or persisted."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from backend_nautilus.tests.test_t18_real_node import (
    _BoundaryReached,
    _offline_launcher,
    _run_launcher,
    _testnet_env,
    live_loop,  # noqa: F401  (fixture)
)

LANES = ("testnet-bar", "testnet-brackets", "mainnet")


def _venue(monkeypatch, *, position="0.000", orders=0, algos=0, error=None):
    from nautilus_trader.adapters.binance.futures.http.account import (
        BinanceFuturesAccountHttpAPI as api,
    )

    calls = []

    def reply(name, value):
        async def method(self, symbol=None, **_):
            calls.append(name)
            if error is not None:
                raise error
            return value

        monkeypatch.setattr(api, name, method)

    reply("query_open_orders", [object()] * orders)
    reply("query_open_algo_orders", [object()] * algos)
    reply(
        "query_futures_position_risk",
        [SimpleNamespace(symbol="BTCUSDT", positionAmt=position)],
    )
    return calls


def _start(monkeypatch, tmp_path, lane):
    """A real main() with a persisted position and a declared result."""
    from nautilus_trader.live import node as node_module

    import backend_nautilus.live.execution_gate as gate
    import scripts.run_live_nautilus as live

    real_precheck = live._native_bracket_venue_precheck
    real_readers = (
        live._read_crash_recovery_state, live._read_crash_recovery_state_mainnet,
    )
    name = f"venue_start_{lane.replace('-', '_')}"
    mode = "interval" if lane == "testnet-brackets" else "bar_close"
    _offline_launcher(monkeypatch, live, tmp_path, name, mode=mode)
    loop = asyncio.get_event_loop()

    def precheck(*args, **kwargs):
        try:
            return real_precheck(*args, **kwargs)
        finally:
            # asyncio.run unset the loop; under pytest Nautilus will not make one.
            asyncio.set_event_loop(loop)

    monkeypatch.setattr(live, "_native_bracket_venue_precheck", precheck)
    monkeypatch.setattr(live, "_read_crash_recovery_state", real_readers[0])
    monkeypatch.setattr(live, "_read_crash_recovery_state_mainnet", real_readers[1])
    (tmp_path / "session_1").write_text(json.dumps({
        "status": "offline", "capital": 1000.0, "strategy": name,
        "position": {"direction": "LONG", "quantity": 0.01},
    }), encoding="utf-8")

    handler = (
        "_handle_mainnet_reconciliation" if lane == "mainnet"
        else "_handle_testnet_reconciliation"
    )
    real_handler = getattr(live, handler)
    outcomes = []

    def reconcile_then_stop(*args, **kwargs):
        outcomes.append(real_handler(*args, **kwargs))
        raise _BoundaryReached("armed")

    monkeypatch.setattr(live, handler, reconcile_then_stop)
    argv = [
        "--strategy", name, "--strategies-dir", str(tmp_path),
        "--session-id", "venue-start", "--capital", "1000", "--leverage", "1",
        "--declare-daily-result", "-5",
    ]
    if lane == "mainnet":
        monkeypatch.setenv("BINANCE_API_KEY", "offline-main-key")
        monkeypatch.setenv("BINANCE_API_SECRET", "offline-main-secret")
        monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
        monkeypatch.setenv("MAINNET_EXEC_DRY_RUN", "false")
        monkeypatch.setattr(gate, "assert_mainnet_safe", lambda *a, **k: None)
        monkeypatch.setattr(gate, "check_mainnet_confirm_token", lambda *a, **k: True)
        for receipt in ("_check_latency_receipt", "_check_robustness_receipt"):
            monkeypatch.setattr(live, receipt, lambda *a, **k: None)
        argv += ["--mainnet-exec", "--confirm-mainnet", "offline-token"]
    else:
        _testnet_env(monkeypatch, armed=True)
        argv += [
            "--testnet-exec", "--allow-latency-unvalidated",
            "--allow-robustness-unvalidated",
        ]
    _run_launcher(monkeypatch, live, node_module, argv=argv)
    return live, outcomes


def _assert_commands(err, lane):
    flag = " --mainnet" if lane == "mainnet" else ""
    token = "FLATTEN-MAINNET-BTCUSDT" if lane == "mainnet" else "FLATTEN-BTCUSDT"
    assert f"scripts/flatten_venue.py{flag} --flatten --confirm {token}" in err


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize(
    "found,expected",
    [
        ({"position": "0.010"}, "1 open position(s)"),
        ({"orders": 1}, "1 open order(s)"),
        ({"algos": 1}, "1 open algo order(s)"),
        ({"error": TimeoutError("no answer")}, "venue state"),
    ],
    ids=["position", "resting_order", "conditional_order", "no_answer"],
)
def test_declared_result_does_not_skip_the_venue_read(
    tmp_path, monkeypatch, capsys, live_loop, lane, found, expected,  # noqa: F811
):
    calls = _venue(monkeypatch, **found)
    live, outcomes = _start(monkeypatch, tmp_path, lane)
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    assert calls and not outcomes
    err = capsys.readouterr().err
    assert expected in err
    _assert_commands(err, lane)
    assert not (tmp_path / "daily_loss_ledger").exists()


@pytest.mark.parametrize("lane", LANES)
def test_flat_venue_with_a_declared_result_arms(
    tmp_path, monkeypatch, live_loop, lane,  # noqa: F811
):
    calls = _venue(monkeypatch)
    live, outcomes = _start(monkeypatch, tmp_path, lane)
    with pytest.raises(_BoundaryReached, match="armed"):
        live.main()
    assert calls == [
        "query_open_orders", "query_open_algo_orders", "query_futures_position_risk",
    ]
    assert outcomes[0]["outcome"] == "fresh_start"
    assert outcomes[0]["declared_result_usdt"] == -5.0
