import json
from hashlib import sha256
from types import SimpleNamespace as NS
from unittest.mock import Mock
import sys

import msgspec
import pytest
from nautilus_trader.adapters.binance.config import BinanceExecClientConfig
from nautilus_trader.adapters.binance.futures.enums import BinanceFuturesEnumParser
from nautilus_trader.adapters.binance.futures.schemas.user import BinanceFuturesOrderData
from nautilus_trader.live import node
from nautilus_trader.model.identifiers import StrategyId
from nautilus_trader.model.objects import Quantity
from nautilus_trader.test_kit.providers import TestInstrumentProvider

from backend_nautilus.live import execution_gate
from backend_nautilus.signals import strategy_loader
from backend_nautilus.tests.test_fill_recorder import _make_filled, _make_recorder
from scripts import run_live_nautilus as runner
from scripts.compare_fills_vs_backtest import aggregate_fills_by_order, load_real_fills
from scripts.derive_mainnet_evidence import derive_sessions


def test_partial_capture_consumers(tmp_path):
    rec = _make_recorder(tmp_path)
    path = tmp_path / "live_capture/test_session/fills/fills.jsonl"
    ts = 1796206080420000000

    def fill(tid, stamp, qty, price, fee):
        return _make_filled("client", "venue", tid, stamp, last_qty=qty,
                            last_px=price, commission=fee)

    rec._on_order_event(fill("11", ts, .001, 60000, .03))
    rec._on_order_event(fill("12", ts, .0008, 59800, .024))
    rec.flush()
    digest = sha256(path.read_bytes()).digest()
    rec._on_order_event(fill("11", ts + 1, .001, 60000, .03))
    rec.on_stop()
    rows = load_real_fills(str(path))
    order, = aggregate_fills_by_order(rows)
    print("fills/qty/VWAP/fee:", len(rows), order["last_qty"],
          order["last_px"], order["commission"])
    assert sha256(path.read_bytes()).digest() == digest
    assert len(rows) == 2
    assert [order[k] for k in ("last_qty", "last_px", "commission")] == pytest.approx(
        [.0018, 59911.11111111111, .054]
    )


def test_legacy_and_evidence(tmp_path):
    rec = _make_recorder(tmp_path)
    root = tmp_path / "live_capture"
    session = root / "test_session"
    session.mkdir(parents=True)
    (session / "snapshot.json").write_text(json.dumps(dict(
        mode="testnet", status="offline", pnl_total=10, heartbeat_ts=1796206080420,
        gate_status=dict(enabled=True, dry_run=False)
    )), encoding="utf-8")
    before = derive_sessions(root)
    assert before[0][0]["net_pnl_usdt"] == 10
    event = _make_filled("client", "venue", "unused", 1796206080420000000)
    names = ("client_order_id venue_order_id ts_event order_side order_type "
             "last_qty last_px commission liquidity_side position_id").split()
    legacy = NS(**{name: getattr(event, name) for name in names})
    rec._buffer_fill(legacy)
    rec._buffer_fill(legacy)
    legacy.ts_event += 1
    rec._buffer_fill(legacy)
    rec.on_stop()
    rows = load_real_fills(str(session / "fills/fills.jsonl"))
    assert len(rows) == 2 and rows[0] == rows[1]
    assert derive_sessions(root) == before


@pytest.mark.parametrize("lane", [(), ("--testnet-exec",), ("--real",)])
def test_provider_config(monkeypatch, lane):
    monkeypatch.setattr(sys, "argv", ["runner", "--strategy", "fixture", *lane,
                        "--session-id", "fixture", "--confirm-mainnet", "fixture"])
    for name in ("_load_dotenv", "_reject_replay_only_depth_live",
                 "_check_live_feed_coverage", "_check_latency_receipt",
                 "_check_robustness_receipt", "_precheck_market_data_or_exit"):
        monkeypatch.setattr(runner, name, lambda *a, **k: None)
    monkeypatch.setattr(runner, "_find_strategy_file", lambda *_: "fixture.yaml")
    monkeypatch.setattr(strategy_loader, "load_loaded_strategy",
                        lambda *_: NS(sha256="fixture", strategies=[]))
    monkeypatch.setattr(runner, "_read_crash_recovery_state", lambda *a: {"capital": 200})
    monkeypatch.setattr(runner, "_layering_actor_needed", lambda *a, **k: False)
    monkeypatch.setattr(runner, "_build_actors_and_strategy", lambda **kw: ([], NS()))
    monkeypatch.setattr(execution_gate, "assert_mainnet_safe", lambda *a: None)
    monkeypatch.setattr(execution_gate, "check_mainnet_confirm_token", lambda *a: True)
    for k in ("BINANCE_API_KEY", "BINANCE_API_SECRET", "BINANCE_FUTURES_TESTNET_API_KEY",
              "BINANCE_FUTURES_TESTNET_API_SECRET"):
        monkeypatch.setenv(k, "offline-" + k)
    configs = []

    def capture(config):
        configs.append(config)
        raise RuntimeError("offline stop before node creation")

    monkeypatch.setattr(node, "TradingNode", capture)
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 1
    config, = configs
    item, = config.exec_clients.values()
    print(lane, type(item).__name__, item.instrument_provider.load_ids)
    if lane:
        assert isinstance(item, BinanceExecClientConfig)
        assert item.instrument_provider.load_ids == frozenset({"BTCUSDT-PERP.BINANCE"})
        assert not item.use_trade_lite
    else:
        assert type(item).__name__ == "SandboxExecutionClientConfig"


def test_native_adapter_dispatch():
    inst = TestInstrumentProvider.btcusdt_perp_binance()
    update = msgspec.json.decode(json.dumps(dict(
        s="BTCUSDT", c="client", S="SELL", o="MARKET", f="GTC", q="0.0018",
        p="0", ap="60000", x="TRADE", X="PARTIALLY_FILLED", i=42, l="0.001",
        z="0.001", L="60000", N="USDT", n="0.031", T=1796206080420, t=11,
        b="0", a="0", m=False, R=True, wt="CONTRACT_PRICE", ot="MARKET",
        ps="BOTH", pP=False, si=0, ss=0, rp="0", gtd=0
    )), type=BinanceFuturesOrderData)
    client = Mock()
    client.account_id = _make_filled("client", "42", "11", 0).account_id
    client._get_cached_instrument_id.return_value = inst.id
    client._cache.strategy_id_for_order.return_value = StrategyId("YAML-001")
    client._cache.order.return_value = NS(
        is_closed=False, has_price=False, quantity=Quantity(.0018, inst.size_precision)
    )
    client._instrument_provider.find.return_value = None
    client._enum_parser = BinanceFuturesEnumParser()
    client._clock.timestamp_ns.return_value = 1796206080420000001
    client.use_position_ids = False
    update.handle_order_trade_update(client)
    client._send_order_status_report.assert_called_once()
    client.generate_order_filled.assert_not_called()
    client._send_order_status_report.reset_mock()
    client._instrument_provider.find.return_value = inst
    update.handle_order_trade_update(client)
    client._send_order_status_report.assert_not_called()
    client.generate_order_filled.assert_called_once()
    fill = client.generate_order_filled.call_args.kwargs
    print("TRADE:", fill["trade_id"], fill["commission"])
    assert str(fill["trade_id"]) == "11"
    assert str(fill["commission"]) == "0.03100000 USDT"

    client.generate_order_filled.reset_mock()
    incomplete = msgspec.structs.replace(update, L="0", N=None, n=None)
    incomplete.handle_order_trade_update(client)
    client.generate_order_filled.assert_called_once()
    assert client.generate_order_filled.call_args.kwargs["commission"].as_double() == 0
    client.generate_order_filled.reset_mock()
    client._cache.strategy_id_for_order.return_value = None
    update.handle_order_trade_update(client)
    client._send_order_status_report.assert_called_once()
    client.generate_order_filled.assert_not_called()
