"""LB-02 retained-contract characterization — legacy retirement (isolated branch).

Characterizes RETAINED contracts that the legacy-backtester retirement must
not disturb. Post LB-05 the legacy execution leaves (``replay`` et al.) are
deleted, so the registry-tuple contract is now sourced from
``backend.registry_bootstrap`` (``build_backtest_registry``) with identical
assertions. These are BASELINE tests: they detect accidental contract drift.

Surfaces covered (all offline, mocked/synthetic — no network, no services):
  1. ``BacktestRESTStub`` (via ``backend.registry_bootstrap``) +
     ``build_backtest_registry()`` registry tuple: order, module names,
     flags, no-network stub.
  2. Backend market GET contract (``/price``, ``/metrics``, ``/dom``,
     ``/indicators/snapshot``) with a mocked app state — the Hermes-facing
     protected boundary (G1).
  3. WS broadcast message envelope schema (``{"type", "data"}``) and JSON
     NaN/Inf sanitization, via ``ConnectionManager`` with fake sockets.
  4. History/availability: ``DataLoader.check_data_availability`` / ``has_liquidations``
     keys and empty-dir semantics.
  5. ``check_indicators_available`` gate contract (trade-only families,
     trade-aware unlock, liq data unlock).

No production code is imported-for-effect beyond the retained surfaces above;
every test constructs its own fixtures under ``tmp_path`` or pure in-memory
fakes.
"""
from __future__ import annotations

import asyncio
import json
import math
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.api import routes as market_routes
from backend.api.ws_server import ConnectionManager, BroadcastQueue
from backend.backtest.data_loader import DataLoader
from backend.backtest.indicator_availability import check_indicators_available
from backend.config import TIMEFRAMES
from backend.registry_bootstrap import BacktestRESTStub, build_backtest_registry


# ────────────────────────────────────────────────────────────────────────
# 1. Registry bootstrap tuple — order / flags / keys / no-network stub
# ────────────────────────────────────────────────────────────────────────


class TestBacktestRESTStub:
    """The REST stub used by the backtest bootstrap must be network-free."""

    def test_get_klines_returns_empty_list(self) -> None:
        stub = BacktestRESTStub()
        result = asyncio.run(stub.get_klines())
        assert result == []
        assert isinstance(result, list)

    def test_get_klines_accepts_interval_and_limit(self) -> None:
        stub = BacktestRESTStub()
        result = asyncio.run(stub.get_klines(interval="1h", limit=10))
        assert result == []


class TestReplayStubAliasRetired:
    """The ``backend.backtest.replay`` alias is gone with the engine (LB-05).

    The canonical stub is ``backend.registry_bootstrap.BacktestRESTStub``;
    any caller still importing the old alias must fail loudly.
    """

    def test_replay_module_no_longer_importable(self) -> None:
        import importlib

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("backend.backtest.replay")


class TestSetupModulesContract:
    """Registry tuple contract (now via ``build_backtest_registry()``).

    Same assertions as the pre-deletion ``BacktestReplay._setup_modules()``
    baseline: order, flags, no-network stub, no depth module.
    """

    @pytest.fixture()
    def setup(self):
        return build_backtest_registry()

    def test_returns_three_tuple(self, setup) -> None:
        registry, general_mod, orderflow_mod = setup
        assert registry is not None
        assert general_mod is not None
        assert orderflow_mod is not None

    def test_module_registration_order(self, setup) -> None:
        registry, _, _ = setup
        assert list(registry.get_all_modules().keys()) == ["general", "orderflow"]

    def test_no_depth_module(self, setup) -> None:
        """Mode full is retired: the precise bootstrap must not register 3.2."""
        registry, _, _ = setup
        assert registry.get_module("depth") is None
        assert "depth" not in registry.get_all_modules()

    def test_general_module_backtest_flag(self, setup) -> None:
        """general._backtest_mode=True suppresses per-cycle log spam."""
        _, general_mod, _ = setup
        assert general_mod._backtest_mode is True
        assert general_mod.module_name == "general"

    def test_general_module_uses_stub_rest(self, setup) -> None:
        """The REST dependency is the network-free stub, not a real client."""
        _, general_mod, _ = setup
        assert isinstance(general_mod._rest, BacktestRESTStub)

    def test_orderflow_module_registered_in_registry(self, setup) -> None:
        registry, _, orderflow_mod = setup
        assert orderflow_mod.module_name == "orderflow"
        assert registry.get_module("orderflow") is orderflow_mod

    def test_registry_get_unknown_indicator_is_none(self, setup) -> None:
        registry, _, _ = setup
        assert registry.get("general", "definitely_not_a_key") is None

    def test_snapshot_keys_match_modules(self, setup) -> None:
        registry, _, _ = setup
        assert set(registry.get_snapshot().keys()) == {"general", "orderflow"}


class TestSetupModulesFullRetired:
    """Mode 'full' execution is physically deleted (LB-05).

    The old ``BacktestReplay._setup_modules_full()`` RuntimeError guard lived
    on the deleted replay module; the mode is now unreachable by construction
    (pinned by test_backtest_deletion_contract.py).
    """

    def test_full_mode_module_deleted(self) -> None:
        import importlib

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("backend.backtest.replay")


# ────────────────────────────────────────────────────────────────────────
# 2. Market GET contract (protected Hermes-facing boundary, mocked state)
# ────────────────────────────────────────────────────────────────────────


class _FakeAggregator:
    def get_current_state(self, timeframe: str | None = None) -> dict:
        if timeframe is not None:
            return {"delta": 1.5, "vwap": 100.0}
        return {tf: {"delta": 1.5, "vwap": 100.0} for tf in TIMEFRAMES}


class _FakeOITracker:
    current = {"oi": 123.0}


class _FakeDomProcessor:
    last_snapshot: dict | None = None


def _fake_app_state(**overrides) -> SimpleNamespace:
    base = {
        "last_price": 50123.5,
        "last_mark_price": 50120.0,
        "funding_rate": 0.0001,
        "next_funding_time": 1700000000000,
        "price_timestamp": 1699999999000.0,
        "aggregator": _FakeAggregator(),
        "oi_tracker": _FakeOITracker(),
        "dom_processor": _FakeDomProcessor(),
        "indicator_registry": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


class TestMarketGetContract:
    """GET schema/types the root dashboard and external readers consume."""

    def test_price_shape_and_types(self, monkeypatch) -> None:
        monkeypatch.setattr(market_routes, "_app_state", _fake_app_state())
        result = asyncio.run(market_routes.get_price())
        assert set(result.keys()) == {
            "price", "mark_price", "funding_rate",
            "next_funding_time", "timestamp",
        }
        assert result["price"] == 50123.5
        assert result["mark_price"] == 50120.0
        assert result["funding_rate"] == 0.0001
        assert result["next_funding_time"] == 1700000000000
        assert result["timestamp"] == 1699999999000.0

    def test_metrics_covers_all_timeframes_with_exact_keys(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(market_routes, "_app_state", _fake_app_state())
        result = asyncio.run(market_routes.get_all_metrics())
        assert list(result.keys()) == list(TIMEFRAMES.keys())
        for tf, payload in result.items():
            assert set(payload.keys()) == {
                "delta", "delta_cumulative", "vwap", "oi",
                "buy_volume", "sell_volume", "period_start", "is_current",
            }, f"unexpected metric keys for {tf}"

    def test_metrics_defaults_for_missing_state(self, monkeypatch) -> None:
        """Missing keys default honestly: 0.0 values, is_current=True."""
        empty_agg = _FakeAggregator()
        empty_agg.get_current_state = lambda timeframe=None: {tf: {} for tf in TIMEFRAMES}
        monkeypatch.setattr(
            market_routes,
            "_app_state",
            _fake_app_state(aggregator=empty_agg, oi_tracker=_FakeOITracker()),
        )
        result = asyncio.run(market_routes.get_all_metrics())
        tf5 = result["5m"]
        assert tf5["delta"] == 0.0
        assert tf5["delta_cumulative"] == 0.0
        assert tf5["vwap"] == 0.0
        assert tf5["oi"] == 123.0
        assert tf5["period_start"] == 0
        assert tf5["is_current"] is True

    def test_metrics_by_timeframe_echoes_timeframe(self, monkeypatch) -> None:
        monkeypatch.setattr(market_routes, "_app_state", _fake_app_state())
        result = asyncio.run(market_routes.get_metrics_by_timeframe("5m"))
        assert result["timeframe"] == "5m"
        assert result["delta"] == 1.5
        assert result["oi"] == 123.0

    @pytest.mark.parametrize("bad_tf", ["3m", "2h", "1W", ""])
    def test_metrics_by_timeframe_invalid_rejected(self, monkeypatch, bad_tf) -> None:
        monkeypatch.setattr(market_routes, "_app_state", _fake_app_state())
        with pytest.raises(HTTPException) as excinfo:
            asyncio.run(market_routes.get_metrics_by_timeframe(bad_tf))
        assert excinfo.value.status_code == 400

    def test_dom_empty_snapshot_default_shape(self, monkeypatch) -> None:
        monkeypatch.setattr(
            market_routes, "_app_state", _fake_app_state()
        )  # dom_processor.last_snapshot = None
        result = asyncio.run(market_routes.get_dom())
        assert result == {
            "bids": [], "asks": [],
            "bid_total": 0.0, "ask_total": 0.0,
            "ratio": 0.0, "timestamp": 0,
        }

    def test_dom_passes_snapshot_through_unchanged(self, monkeypatch) -> None:
        snap = {
            "bids": [{"price": 50000.0, "size": 1.2}],
            "asks": [{"price": 50100.0, "size": 0.8}],
            "bid_total": 1.2, "ask_total": 0.8,
            "ratio": 0.6, "timestamp": 1699999999000,
        }
        monkeypatch.setattr(
            market_routes,
            "_app_state",
            _fake_app_state(dom_processor=SimpleNamespace(last_snapshot=snap)),
        )
        assert asyncio.run(market_routes.get_dom()) == snap

    def test_indicators_snapshot_no_registry_returns_empty_dict(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(market_routes, "_app_state", _fake_app_state())
        assert asyncio.run(market_routes.get_indicators_snapshot()) == {}

    @pytest.mark.parametrize("endpoint", ["price", "metrics", "dom"])
    def test_not_initialized_returns_503(self, monkeypatch, endpoint) -> None:
        monkeypatch.setattr(market_routes, "_app_state", None)
        func = {
            "price": market_routes.get_price,
            "metrics": market_routes.get_all_metrics,
            "dom": market_routes.get_dom,
        }[endpoint]
        with pytest.raises(HTTPException) as excinfo:
            asyncio.run(func())
        assert excinfo.value.status_code == 503


# ────────────────────────────────────────────────────────────────────────
# 3. WS broadcast envelope contract (root dashboard consumer)
# ────────────────────────────────────────────────────────────────────────


class _FakeWebSocket:
    """Minimal stand-in for starlette WebSocket (send_text capture)."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.client_state = SimpleNamespace(name="CONNECTED")
        self.application_state = SimpleNamespace(name="CONNECTED")

    async def send_text(self, data: str) -> None:
        self.sent.append(data)


class TestWsMessageEnvelope:
    """Messages reach clients as JSON {"type", "data"} envelopes, NaN→None."""

    @staticmethod
    def _manager_with_client() -> tuple[ConnectionManager, _FakeWebSocket]:
        manager = ConnectionManager()
        ws = _FakeWebSocket()
        manager._clients.add(ws)  # type: ignore[arg-type]
        return manager, ws

    @pytest.mark.asyncio
    async def test_broadcast_impl_delivers_type_data_envelope(self) -> None:
        manager, ws = self._manager_with_client()
        await manager._broadcast_impl({"type": "trade", "data": {"q": 0.5}})
        assert len(ws.sent) == 1
        msg = json.loads(ws.sent[0])
        assert set(msg.keys()) == {"type", "data"}
        assert msg["type"] == "trade"
        assert msg["data"] == {"q": 0.5}

    @pytest.mark.asyncio
    async def test_broadcast_sanitizes_nan_and_inf_to_null(self) -> None:
        manager, ws = self._manager_with_client()
        await manager._broadcast_impl(
            {"type": "price", "data": {"p": float("nan"), "f": float("inf")}}
        )
        msg = json.loads(ws.sent[0])
        assert msg["data"] == {"p": None, "f": None}
        assert math.isnan(float("nan"))  # sanity: json roundtrip gave null, not NaN

    @pytest.mark.asyncio
    async def test_helper_envelopes_queued_for_non_coalesced_types(self) -> None:
        """send_trade / send_signal enqueue {"type", "data"} for the worker."""
        manager, _ = self._manager_with_client()
        queue = BroadcastQueue()
        manager.set_broadcast_queue(queue)
        manager.send_trade({"q": 0.25})
        manager.send_signal({"side": "LONG"})
        assert queue._queue.get_nowait() == {"type": "trade", "data": {"q": 0.25}}
        assert queue._queue.get_nowait() == {"type": "signal", "data": {"side": "LONG"}}

    def test_price_is_coalesced_high_frequency_type(self) -> None:
        """Contract pin: price/delta/vwap/oi/dom are coalesced to last value."""
        manager = ConnectionManager()
        for t in ("price", "delta_update", "vwap_update", "oi_update", "dom_update"):
            assert t in manager._coalesced_message_types

    def test_no_clients_broadcast_is_noop(self) -> None:
        manager = ConnectionManager()
        queue = BroadcastQueue()
        manager.set_broadcast_queue(queue)
        manager.send_trade({"q": 1.0})  # must not raise nor enqueue
        assert queue._queue.qsize() == 0


# ────────────────────────────────────────────────────────────────────────
# 4. History / availability (retained readers)
# ────────────────────────────────────────────────────────────────────────


class TestDataAvailabilityContract:
    """DataLoader availability readers on synthetic empty dirs (no network)."""

    @pytest.mark.parametrize("mode", ["fast", "precise"])
    def test_empty_dir_reports_missing_not_error(self, tmp_path, mode) -> None:
        loader = DataLoader(str(tmp_path))
        result = loader.check_data_availability("2026-01-01", "2026-01-02", mode)
        assert set(result.keys()) == {
            "available_days", "missing_days", "complete",
            "available_count", "total_count",
        }
        assert result["available_days"] == []
        assert result["missing_days"] == ["2026-01-01", "2026-01-02"]
        assert result["complete"] is False
        assert result["available_count"] == 0
        assert result["total_count"] == 2

    def test_single_day_range(self, tmp_path) -> None:
        loader = DataLoader(str(tmp_path))
        result = loader.check_data_availability("2026-03-01", "2026-03-01", "precise")
        assert result["total_count"] == 1
        assert result["missing_days"] == ["2026-03-01"]

    def test_has_liquidations_false_on_empty_dir(self, tmp_path) -> None:
        loader = DataLoader(str(tmp_path))
        assert loader.has_liquidations("2026-01-01", "2026-01-03") is False


# ────────────────────────────────────────────────────────────────────────
# 5. Indicator availability gate (retained shared helper)
# ────────────────────────────────────────────────────────────────────────


class TestIndicatorAvailabilityGate:
    """check_indicators_available: sorted offenders, unlocks, liq handling."""

    def test_fast_mode_blocks_trade_only(self) -> None:
        offenders = check_indicators_available(
            {"general": {"vwap_weekly"}, "orderflow": {"sweep_detected"}},
            has_liquidation_data=False,
            trade_aware=False,
        )
        assert offenders == ["general.vwap_weekly", "orderflow.sweep_detected"]

    def test_trade_aware_unlocks_sweep(self) -> None:
        offenders = check_indicators_available(
            {"orderflow": {"sweep_detected", "aggressive_burst_detected"}},
            has_liquidation_data=False,
            trade_aware=True,
        )
        assert offenders == []

    def test_vwap_weekly_stays_blocked_even_trade_aware(self) -> None:
        """REST-seeded weekly/monthly VWAP has no backtest seed — always blocked."""
        offenders = check_indicators_available(
            {"general": {"vwap_weekly", "vwap_monthly"}},
            has_liquidation_data=False,
            trade_aware=True,
        )
        assert offenders == ["general.vwap_monthly", "general.vwap_weekly"]

    def test_sweep_follow_through_never_unlocked(self) -> None:
        """ADR-0013: follow-through exists only in the Nautilus engine."""
        offenders = check_indicators_available(
            {"orderflow": {"sweep_follow_through_5m"}},
            has_liquidation_data=False,
            trade_aware=True,
        )
        assert offenders == ["orderflow.sweep_follow_through_5m"]

    def test_liq_blocked_without_data_unlocked_with_data(self) -> None:
        refs = {"orderflow": {"liq_cascade_active"}}
        assert check_indicators_available(refs, False, True) == [
            "orderflow.liq_cascade_active"
        ]
        assert check_indicators_available(refs, True, True) == []

    def test_offenders_sorted_regardless_of_ref_order(self) -> None:
        offenders = check_indicators_available(
            {"orderflow": {"sweep_detected"}, "general": {"vwap_monthly"}},
            has_liquidation_data=False,
            trade_aware=False,
        )
        assert offenders == sorted(offenders)

    def test_clean_refs_pass(self) -> None:
        assert check_indicators_available(
            {"general": {"vwap_session", "ohlcv_close"}, "orderflow": {"delta"}},
            has_liquidation_data=False,
            trade_aware=True,
        ) == []
