"""JD-A-R5 FIX L3 — a ts-mismatch (or missing-5m-snapshot) HTF overlay skip
in ``BarSnapshotActor._capture_post_htf_keys`` must log at WARNING, not
DEBUG. Before this fix these gaps were silent by default (DEBUG requires
``--verbose``); a real data gap or dispatch-order surprise would otherwise be
invisible unless the operator happened to run verbose.
"""
from __future__ import annotations

import logging

from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter

from nautilus_trader.model.data import Bar, BarSpecification, BarType
from nautilus_trader.model.enums import BarAggregation, PriceType


def _make_4h_bar(instrument, ts_ns: int) -> Bar:
    spec = BarSpecification(4, BarAggregation.HOUR, PriceType.LAST)
    bar_type = BarType(INSTRUMENT_ID, spec)
    price = 68_000.0
    return Bar(
        bar_type=bar_type,
        open=instrument.make_price(price),
        high=instrument.make_price(price + 1),
        low=instrument.make_price(price - 1),
        close=instrument.make_price(price),
        volume=instrument.make_qty(1.0),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


class TestHtfOverlaySkipLogsAtWarning:
    def test_missing_5m_snapshot_logs_warning(self, caplog):
        registry = RegistryAdapter()
        actor = BarSnapshotActor(registry=registry, instrument_id=INSTRUMENT_ID)
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
        bar = _make_4h_bar(instrument, ts_ns=4 * 3600 * 1_000 * 1_000_000)

        with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.bar_snapshot_actor"):
            actor._capture_post_htf_keys(bar, "4h")

        warning_records = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any("no 5m" in r.message for r in warning_records), (
            "expected a WARNING-level log line for the missing-5m-snapshot "
            f"case, got: {[r.message for r in caplog.records]}"
        )

    def test_mismatched_timestamp_logs_warning(self, caplog):
        registry = RegistryAdapter()
        actor = BarSnapshotActor(registry=registry, instrument_id=INSTRUMENT_ID)
        actor.snapshots.append({
            "ts_event_ns": 123,
            "ts_event_ms": 0,
            "values": {"fake_indicator_4h": "ORIGINAL"},
        })
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
        bar = _make_4h_bar(instrument, ts_ns=4 * 3600 * 1_000 * 1_000_000)
        assert bar.ts_event != 123

        with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.bar_snapshot_actor"):
            actor._capture_post_htf_keys(bar, "4h")

        warning_records = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any("no exact match" in r.message for r in warning_records), (
            "expected a WARNING-level log line for the ts-mismatch case, got: "
            f"{[r.message for r in caplog.records]}"
        )
        # The overlay is still NOT attached to the mismatched snapshot — L3
        # only changes observability, never the FIX-A no-fallback invariant.
        assert actor.snapshots[-1]["values"] == {"fake_indicator_4h": "ORIGINAL"}
        assert "values_post_htf" not in actor.snapshots[-1]
