"""Pure contract tests for the private mark-source export helper (Strict TDD).

Recovery regressions exercise bounded raw validation, lifecycle eligibility and
ordering independently of the HTTP seam. The helper is pure stdlib.

Run:
    python -m pytest --noconftest backend/tests/test_mark_source_helper.py -q
"""
from __future__ import annotations

import ast
import pathlib

import pytest

import importlib.util
import sys

# Execute only the pure helper, never a project package initializer.
_spec = importlib.util.spec_from_file_location(
    "_isolated_mark_source", pathlib.Path(__file__).resolve().parents[1] / "api/mark_source.py"
)
mark_source_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mark_source_module
try:
    _spec.loader.exec_module(mark_source_module)
finally:
    del sys.modules[_spec.name]
MarkSourceExporter = mark_source_module.MarkSourceExporter
is_loopback_host = mark_source_module.is_loopback_host
validate_stream_urls = mark_source_module.validate_stream_urls

MAINNET_URLS = [
    "wss://fstream.binance.com/market/stream?streams="
    "btcusdt@aggTrade/btcusdt@markPrice@1s/btcusdt@forceOrder",
    "wss://fstream.binance.com/public/stream?streams=btcusdt@depth@100ms",
]
TESTNET_URLS = [
    "wss://stream.binancefuture.com/stream?streams="
    "btcusdt@aggTrade/btcusdt@depth@100ms/btcusdt@markPrice@1s/btcusdt@forceOrder",
]
SNAPSHOT_KEYS = {
    "configured_symbol",
    "configured_environment",
    "configured_market",
    "observed_symbol",
    "event_time_ms",
    "mark_price",
    "source_generation",
}


def _configured() -> MarkSourceExporter:
    exporter = MarkSourceExporter()
    exporter.configure(MAINNET_URLS)
    return exporter


def _accept(
    exporter: MarkSourceExporter,
    generation: int,
    *,
    symbol: object = "BTCUSDT",
    event_time_ms: object = 1_700_000_000_000,
    mark_price: object = 50_000.0,
) -> None:
    exporter.observe(
        symbol=symbol,
        event_time_ms=event_time_ms,
        mark_price=mark_price,
        generation=generation,
    )


class TestLoopbackPredicate:
    """Only numeric loopback peers pass; hostnames/LAN/missing are denied."""

    @pytest.mark.parametrize(
        "host",
        ["127.0.0.1", "127.1.2.3", "::1", "::ffff:127.0.0.1", "::ffff:127.1.2.3"],
    )
    def test_loopback_allowed(self, host: str) -> None:
        assert is_loopback_host(host) is True

    @pytest.mark.parametrize(
        "host",
        [
            None,
            "",
            "testclient",
            "localhost",
            "example.com",
            "192.168.1.10",
            "10.0.0.1",
            "172.16.0.1",
            "8.8.8.8",
            "::ffff:8.8.8.8",
        ],
    )
    def test_non_loopback_denied(self, host: object) -> None:
        assert is_loopback_host(host) is False


class TestValidationAndConfigure:
    def test_helper_module_is_pure_stdlib(self) -> None:
        tree = ast.parse(
            pathlib.Path(mark_source_module.__file__).read_text(encoding="utf-8")
        )
        roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".")[0])
        assert "backend" not in roots
        assert not (roots & {"logging", "os", "time", "sys", "socket", "asyncio"})

    def test_starts_unconfigured(self) -> None:
        exporter = MarkSourceExporter()
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "not_configured"
        assert exporter.configured is False

    def test_mainnet_labels_derived_from_selected_urls(self) -> None:
        assert validate_stream_urls(MAINNET_URLS) == ("BTCUSDT", "mainnet", "binance-usdm-futures")
        exporter = _configured()
        assert exporter.configured is True
        assert exporter.configured_symbol == "BTCUSDT"
        assert exporter.configured_environment == "mainnet"
        assert exporter.configured_market == "binance-usdm-futures"
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "no_mark_event_yet"

    def test_testnet_single_combined_url(self) -> None:
        assert validate_stream_urls(TESTNET_URLS) == ("BTCUSDT", "testnet", "binance-usdm-futures")

    @pytest.mark.parametrize(
        "urls",
        [
            [],
            ["wss://example.com/stream?streams=btcusdt@markPrice@1s"],
            ["https://fstream.binance.com/market/stream?streams=btcusdt@markPrice@1s"],
            ["wss://user:pass@fstream.binance.com/market/stream?streams=btcusdt@markPrice@1s"],
            ["wss://fstream.binance.com/market/stream?streams=btcusdt@markPrice@1s&api_key=leak"],
            ["wss://fstream.binance.com/market/stream?streams=btcusdt@markPrice@1s/ethusdt@aggTrade"],
            ["wss://fstream.binance.com/public/stream?streams=btcusdt@depth@100ms"],
        ],
    )
    def test_unknown_or_unsafe_config_fails_closed(self, urls: list[str]) -> None:
        assert validate_stream_urls(urls) is None
        exporter = MarkSourceExporter()
        exporter.configure(urls)
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "unknown_endpoint"
        assert exporter.configured is False


class TestObserveValidation:
    def test_valid_event_exports_exact_seven_fields(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation)
        snapshot, reason = exporter.snapshot()
        assert reason is None
        assert snapshot is not None
        assert set(snapshot.keys()) == SNAPSHOT_KEYS
        assert snapshot == {
            "configured_symbol": "BTCUSDT",
            "configured_environment": "mainnet",
            "configured_market": "binance-usdm-futures",
            "observed_symbol": "BTCUSDT",
            "event_time_ms": 1_700_000_000_000,
            "mark_price": 50_000.0,
            "source_generation": generation,
        }

    def test_snapshot_is_a_defensive_copy(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation)
        first, _ = exporter.snapshot()
        first["mark_price"] = -1.0  # type: ignore[index]
        second, _ = exporter.snapshot()
        assert second["mark_price"] == 50_000.0  # type: ignore[index]

    @pytest.mark.parametrize("bad_symbol", [None, "", 123, "BT CUSDT", "B" * 33, "-BTC"])
    def test_malformed_symbol_clears_export(self, bad_symbol: object) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation, symbol=bad_symbol)
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "invalid_event"

    @pytest.mark.parametrize(
        "bad_e", [True, False, 0, -1, 1.5, "1700000000000", None, [], {}]
    )
    def test_malformed_raw_event_time_clears_export(self, bad_e: object) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation, event_time_ms=bad_e)
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "invalid_event"

    @pytest.mark.parametrize(
        "bad_mark",
        [True, False, 0, 0.0, -1.0, float("inf"), float("-inf"), float("nan"), "5", None],
    )
    def test_malformed_mark_clears_export(self, bad_mark: object) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation, mark_price=bad_mark)
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "invalid_event"

    @pytest.mark.parametrize("bad_generation", [True, False, None, 1.5, "3", -1])
    def test_malformed_generation_clears_export(self, bad_generation: object) -> None:
        exporter = _configured()
        exporter.begin_connection()
        _accept(exporter, bad_generation)  # type: ignore[arg-type]
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "invalid_event"

    def test_symbol_mismatch_clears_export(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation, symbol="ETHUSDT")
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "symbol_mismatch"

    def test_mismatch_after_valid_export_clears_previous(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation)
        assert exporter.snapshot()[0] is not None
        _accept(exporter, generation, event_time_ms=1_700_000_000_001, symbol="ETHUSDT")
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "symbol_mismatch"


class TestSameGenerationOrdering:
    def test_duplicate_event_is_idempotent(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation)
        first, _ = exporter.snapshot()
        _accept(exporter, generation)
        second, reason = exporter.snapshot()
        assert second == first
        assert reason is None

    def test_older_event_cannot_regress_newer(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation, event_time_ms=2_000, mark_price=100.0)
        _accept(exporter, generation, event_time_ms=1_000, mark_price=999.0)
        snapshot, _ = exporter.snapshot()
        assert snapshot["event_time_ms"] == 2_000  # type: ignore[index]
        assert snapshot["mark_price"] == 100.0  # type: ignore[index]

    def test_conflicting_same_event_time_clears_export(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation, event_time_ms=2_000, mark_price=100.0)
        _accept(exporter, generation, event_time_ms=2_000, mark_price=101.0)
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "event_conflict"

    def test_newer_event_updates_export(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation, event_time_ms=2_000, mark_price=100.0)
        _accept(exporter, generation, event_time_ms=3_000, mark_price=101.0)
        snapshot, _ = exporter.snapshot()
        assert snapshot["event_time_ms"] == 3_000  # type: ignore[index]
        assert snapshot["mark_price"] == 101.0  # type: ignore[index]


class TestEpochInvalidation:
    def test_disconnect_invalidates_and_blocks_old_generation(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation)
        assert exporter.snapshot()[0] is not None

        exporter.on_transport_disconnect(generation)
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "source_disconnected"

        _accept(exporter, generation)
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "stale_generation"

        fresh = exporter.begin_connection()
        assert fresh > generation
        _accept(exporter, fresh)
        assert exporter.snapshot()[0] is not None

    def test_reconfigure_seeds_fresh_epoch_and_rejects_old_generation(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation)
        assert exporter.snapshot()[0] is not None

        exporter.configure(MAINNET_URLS)
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "no_mark_event_yet"

        _accept(exporter, generation)
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "stale_generation"

        fresh = exporter.begin_connection()
        assert fresh > generation
        _accept(exporter, fresh)
        snapshot, _ = exporter.snapshot()
        assert snapshot is not None
        assert snapshot["source_generation"] == fresh  # type: ignore[index]

    def test_begin_connection_clears_previous_snapshot(self) -> None:
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation)
        assert exporter.snapshot()[0] is not None
        exporter.begin_connection()
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "no_mark_event_yet"

    def test_observe_before_configure_stays_not_configured(self) -> None:
        exporter = MarkSourceExporter()
        generation = exporter.begin_connection()
        _accept(exporter, generation)
        snapshot, reason = exporter.snapshot()
        assert snapshot is None
        assert reason == "not_configured"


class TestRecoveryRegressions:
    @pytest.mark.parametrize("url", [
        "wss://[broken/stream?streams=btcusdt@markPrice@1s",
        "wss://fstream.binance.com:bad/stream?streams=btcusdt@markPrice@1s",
        "wss://fstream.binance.com:/stream?streams=btcusdt@markPrice@1s",
        "wss://fstream.binance.com:99999/stream?streams=btcusdt@markPrice@1s",
        "wss://fstream.binance.com/stream?streams=btcusdt@markPrice@1s#fragment",
        "wss://fstream.binance.com/unknown?streams=btcusdt@markPrice@1s",
        "wss://fstream.binance.com/stream?streams=btcusdt@markPriceFake",
        "wss://fstream.binance.com/stream?streams=btcusdt@markPrice@1s&streams=ethusdt@aggTrade",
        "wss://fstream.binance.com/stream?streams=" + "x" * 5000,
    ], ids=["bracket", "port-text", "port-empty", "port-range", "fragment", "path", "stream", "duplicate", "long"])
    def test_url_validation_is_total_and_bounded(self, url):
        assert validate_stream_urls([url]) is None

    @pytest.mark.parametrize("field,value", [
        ("mark_price", 10 ** 1000), ("event_time_ms", 2 ** 53),
        ("symbol", "\uff22\uff34\uff23\uff35\uff33\uff24\uff34"),
    ], ids=["huge-price", "unsafe-time", "unicode-symbol"])
    def test_bounded_raw_values(self, field, value):
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation)
        _accept(exporter, generation, **{field: value})
        assert exporter.snapshot()[0] is None

    @pytest.mark.parametrize("invalidate", ["conflict", "bad_price", "bad_symbol"])
    def test_invalidation_preserves_event_highwater(self, invalidate):
        exporter = _configured()
        generation = exporter.begin_connection()
        _accept(exporter, generation, event_time_ms=2000)
        if invalidate == "conflict":
            _accept(exporter, generation, event_time_ms=2000, mark_price=7)
        elif invalidate == "bad_price":
            _accept(exporter, generation, event_time_ms=3000, mark_price=False)
        else:
            _accept(exporter, generation, event_time_ms=3000, symbol="ETHUSDT")
        assert exporter.snapshot()[0] is None
        _accept(exporter, generation, event_time_ms=1000)
        assert exporter.snapshot()[0] is None
        _accept(exporter, generation, event_time_ms=2000)
        assert exporter.snapshot()[0] is None
        _accept(exporter, generation, event_time_ms=4000)
        assert exporter.snapshot()[0] is not None

    def test_new_connection_retires_old_and_unknown_generations(self):
        exporter = _configured()
        old = exporter.begin_connection()
        new = exporter.begin_connection()
        _accept(exporter, old)
        assert exporter.snapshot()[0] is None
        _accept(exporter, new + 100)
        assert exporter.snapshot()[0] is None
        _accept(exporter, new)
        assert exporter.snapshot()[0] is not None
        exporter.on_transport_disconnect(old)
        assert exporter.snapshot()[0] is not None
