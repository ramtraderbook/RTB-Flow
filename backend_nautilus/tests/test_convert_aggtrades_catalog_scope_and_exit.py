"""Regression test for FIX C — convert_aggTrades_to_catalog.py delete scoping + exit code.

Before the fix, `catalog.delete_data_range(TradeTick/Bar, ...)` was called
with `identifier=None`, which deletes the day's range across ALL
instruments/bar-types in the catalog (verified against nautilus_trader
source), not just the instrument being converted. `main()` also always
returned `None` (implicit exit code 0), so a per-day conversion failure was
invisible to any caller checking the process exit code (CI, orchestration).

This test asserts, against a synthetic `ParquetDataCatalog` in a tempdir
(no real `data/` needed):
  1. delete is SCOPED to the target instrument — a second instrument's
     same-day data survives a `--force` re-conversion of the first
     instrument's day.
  2. `--force` re-conversion is idempotent (running it twice does not
     duplicate ticks/bars for the converted instrument).
  3. a failure path (unreadable/corrupt source parquet) yields a non-zero
     `main()` return value.
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

nautilus_trader = pytest.importorskip("nautilus_trader")

from nautilus_trader.persistence.catalog import ParquetDataCatalog  # noqa: E402
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue  # noqa: E402
from nautilus_trader.model.instruments import CryptoPerpetual  # noqa: E402
from nautilus_trader.model.objects import Money, Price, Quantity  # noqa: E402
from nautilus_trader.model.currencies import BTC, USDT  # noqa: E402

from backend_nautilus.data.catalog_helpers import (  # noqa: E402
    make_instrument,
    trade_ticks_from_df,
    bars_from_df,
    bar_types_for,
)


def _load_module():
    module_path = Path(__file__).resolve().parents[2] / "scripts" / "convert_aggTrades_to_catalog.py"
    spec = importlib.util.spec_from_file_location("convert_aggTrades_to_catalog", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_other_instrument():
    """A SECOND instrument, distinct from the script's hardcoded BTCUSDT-PERP,
    used to prove the delete is scoped and does not clobber other instruments
    sharing the same catalog directory."""
    return CryptoPerpetual(
        instrument_id=InstrumentId(symbol=Symbol("ETHUSDT-PERP"), venue=Venue("BINANCE")),
        raw_symbol=Symbol("ETHUSDT"),
        base_currency=BTC,
        quote_currency=USDT,
        settlement_currency=USDT,
        is_inverse=False,
        price_precision=2,
        price_increment=Price.from_str("0.01"),
        size_precision=3,
        size_increment=Quantity.from_str("0.001"),
        max_quantity=Quantity.from_str("1000.000"),
        min_quantity=Quantity.from_str("0.001"),
        max_notional=None,
        min_notional=Money(10.00, USDT),
        max_price=Price.from_str("100000.0"),
        min_price=Price.from_str("1.0"),
        margin_init=Decimal("0.0500"),
        margin_maint=Decimal("0.0250"),
        maker_fee=Decimal("0.0002"),
        taker_fee=Decimal("0.00018"),
        ts_event=1646199312128000000,
        ts_init=1646199342953849862,
    )


def _write_synthetic_aggtrades(path: Path, base_ms: int, last_price: float = 90020.0) -> None:
    rows = [
        {"timestamp": base_ms + 15, "price": 90000.0, "quantity": 0.01, "is_buyer_maker": False},
        {"timestamp": base_ms + 3_600_000, "price": 90010.0, "quantity": 0.02, "is_buyer_maker": True},
        {"timestamp": base_ms + 43_200_000, "price": last_price, "quantity": 0.03, "is_buyer_maker": False},
    ]
    df = pd.DataFrame(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)


def _day_start_ms(day_str: str) -> int:
    dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def test_delete_scoped_to_instrument_and_force_idempotent(tmp_path, monkeypatch):
    day = "2026-03-11"
    day_ms = _day_start_ms(day)

    data_dir = tmp_path / "data"
    _write_synthetic_aggtrades(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet", day_ms)

    catalog_dir = tmp_path / "catalog"
    catalog_dir.mkdir(parents=True, exist_ok=True)

    # Pre-seed the catalog with a SECOND instrument's data for the SAME day —
    # this must survive the BTCUSDT day's delete+re-convert cycle.
    other_instrument = _make_other_instrument()
    other_df = pd.DataFrame(
        [
            {"timestamp": day_ms + 100, "price": 3000.0, "quantity": 1.0, "is_buyer_maker": False},
            {"timestamp": day_ms + 3_600_100, "price": 3005.0, "quantity": 2.0, "is_buyer_maker": True},
        ]
    )
    other_ticks = trade_ticks_from_df(other_df, other_instrument)
    other_bars = bars_from_df(other_df, other_instrument)
    catalog = ParquetDataCatalog(str(catalog_dir))
    catalog.write_data(other_ticks)
    catalog.write_data(other_bars)

    mod = _load_module()
    argv = [
        "convert_aggTrades_to_catalog.py",
        "--from", day, "--to", day,
        "--data-dir", str(data_dir),
        "--catalog-dir", str(catalog_dir),
    ]

    monkeypatch.setattr(sys, "argv", argv)
    rc1 = mod.main()
    assert rc1 == 0

    monkeypatch.setattr(sys, "argv", argv + ["--force"])
    rc2 = mod.main()
    assert rc2 == 0

    # (1) Scoping: the other instrument's data must be untouched.
    reload_catalog = ParquetDataCatalog(str(catalog_dir))
    other_id = other_instrument.id.value
    survived_ticks = reload_catalog.trade_ticks(instrument_ids=[other_id])
    survived_bars = reload_catalog.bars(instrument_ids=[other_id])
    assert len(survived_ticks) == len(other_ticks), "other instrument's ticks were deleted by a non-scoped delete"
    assert len(survived_bars) == len(other_bars), "other instrument's bars were deleted by a non-scoped delete"

    # (2) Idempotency: re-running --force must not duplicate BTCUSDT ticks.
    btc_instrument = make_instrument()
    btc_id = btc_instrument.id.value
    btc_ticks = reload_catalog.trade_ticks(instrument_ids=[btc_id])
    assert len(btc_ticks) == 3, f"expected exactly 3 BTCUSDT ticks after idempotent re-conversion, got {len(btc_ticks)}"


def test_main_returns_nonzero_on_conversion_failure(tmp_path, monkeypatch):
    day = "2026-03-12"
    data_dir = tmp_path / "data"
    bad_path = data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet"
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    # Corrupt/unreadable "parquet" — triggers the read-error failure path.
    bad_path.write_bytes(b"not a real parquet file")

    catalog_dir = tmp_path / "catalog"

    mod = _load_module()
    argv = [
        "convert_aggTrades_to_catalog.py",
        "--from", day, "--to", day,
        "--data-dir", str(data_dir),
        "--catalog-dir", str(catalog_dir),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    rc = mod.main()
    assert rc == 1, "main() must return non-zero when a requested day fails to convert"


def _btc_daily_bars(catalog_dir: Path):
    """Return this instrument's 1-DAY bars from the catalog on disk."""
    btc_id = make_instrument().id.value
    cat = ParquetDataCatalog(str(catalog_dir))
    return [b for b in cat.bars(instrument_ids=[btc_id]) if "1-DAY" in str(b.bar_type)]


def test_force_reconvert_prunes_stale_bars_when_source_changes(tmp_path, monkeypatch):
    """FIX C (round 2): Bars are partitioned by bar_type, not instrument id.

    A --force re-conversion of a day whose source parquet CHANGED must prune
    the old bars and write the new ones. Before the fix the Bar delete was
    scoped by instrument id (a non-existent directory), so it silently deleted
    nothing and write_data skipped the same-named files, leaving STALE bars.
    """
    day = "2026-03-11"
    day_ms = _day_start_ms(day)
    data_dir = tmp_path / "data"
    src = data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet"
    _write_synthetic_aggtrades(src, day_ms, last_price=90020.0)

    catalog_dir = tmp_path / "catalog"
    catalog_dir.mkdir(parents=True, exist_ok=True)

    mod = _load_module()
    base_argv = [
        "convert_aggTrades_to_catalog.py",
        "--from", day, "--to", day,
        "--data-dir", str(data_dir),
        "--catalog-dir", str(catalog_dir),
    ]
    monkeypatch.setattr(sys, "argv", base_argv)
    assert mod.main() == 0

    daily = _btc_daily_bars(catalog_dir)
    assert len(daily) == 1
    assert float(daily[0].close) == 90020.0

    # Change the source (last trade price defines the 1D close) and re-convert.
    _write_synthetic_aggtrades(src, day_ms, last_price=95555.0)
    monkeypatch.setattr(sys, "argv", base_argv + ["--force"])
    assert mod.main() == 0

    daily_after = _btc_daily_bars(catalog_dir)
    assert len(daily_after) == 1, "duplicate/leftover 1D bar after --force re-conversion"
    assert float(daily_after[0].close) == 95555.0, (
        "stale 1D bar survived --force re-conversion (Bar delete was a silent no-op)"
    )


def test_force_reconvert_does_not_clobber_previous_day_closing_bar(tmp_path, monkeypatch):
    """Adjacent-day safety: re-converting day D must NOT delete day D-1's
    closing bar (stamped at D's start-midnight). The Bar delete range is
    (day_start, next_midnight] — exclusive of day_start.
    """
    day_prev = "2026-03-10"
    day = "2026-03-11"
    prev_ms = _day_start_ms(day_prev)
    day_ms = _day_start_ms(day)
    next_ms = _day_start_ms("2026-03-12")
    day_start_ns = day_ms * 1_000_000        # D-1's 1D close ts_event (== D start)
    next_midnight_ns = next_ms * 1_000_000   # D's 1D close ts_event

    data_dir = tmp_path / "data"
    agg_dir = data_dir / "btcusdt" / "aggTrades"
    _write_synthetic_aggtrades(agg_dir / f"{day_prev}.parquet", prev_ms, last_price=80000.0)
    _write_synthetic_aggtrades(agg_dir / f"{day}.parquet", day_ms, last_price=90020.0)

    catalog_dir = tmp_path / "catalog"
    catalog_dir.mkdir(parents=True, exist_ok=True)

    mod = _load_module()
    monkeypatch.setattr(sys, "argv", [
        "convert_aggTrades_to_catalog.py",
        "--from", day_prev, "--to", day,
        "--data-dir", str(data_dir),
        "--catalog-dir", str(catalog_dir),
    ])
    assert mod.main() == 0

    prev_before = [b for b in _btc_daily_bars(catalog_dir) if int(b.ts_event) == day_start_ns]
    assert len(prev_before) == 1 and float(prev_before[0].close) == 80000.0

    # Re-convert ONLY day D with a changed source.
    _write_synthetic_aggtrades(agg_dir / f"{day}.parquet", day_ms, last_price=95555.0)
    monkeypatch.setattr(sys, "argv", [
        "convert_aggTrades_to_catalog.py",
        "--from", day, "--to", day,
        "--data-dir", str(data_dir),
        "--catalog-dir", str(catalog_dir),
        "--force",
    ])
    assert mod.main() == 0

    # D-1's closing bar intact (adjacent-day safety) ...
    prev_after = [b for b in _btc_daily_bars(catalog_dir) if int(b.ts_event) == day_start_ns]
    assert len(prev_after) == 1, "previous day's 1D closing bar was clobbered by re-converting day D"
    assert float(prev_after[0].close) == 80000.0
    # ... and D's closing bar updated to the new source value.
    d_after = [b for b in _btc_daily_bars(catalog_dir) if int(b.ts_event) == next_midnight_ns]
    assert len(d_after) == 1
    assert float(d_after[0].close) == 95555.0


def test_force_reconvert_empty_source_prunes_stale_bars(tmp_path, monkeypatch):
    """Round-3 residual: a re-downloaded source parquet with ZERO rows produces
    no bars, so scoping the prune to the freshly built bars would skip the Bar
    delete and leave STALE bars (ticks emptied, old bars kept). The static
    BAR_SPECS-derived scope must prune the day's old bars regardless.
    """
    day = "2026-03-11"
    day_ms = _day_start_ms(day)
    data_dir = tmp_path / "data"
    src = data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet"
    _write_synthetic_aggtrades(src, day_ms, last_price=90020.0)

    catalog_dir = tmp_path / "catalog"
    catalog_dir.mkdir(parents=True, exist_ok=True)

    mod = _load_module()
    base_argv = [
        "convert_aggTrades_to_catalog.py",
        "--from", day, "--to", day,
        "--data-dir", str(data_dir),
        "--catalog-dir", str(catalog_dir),
    ]
    monkeypatch.setattr(sys, "argv", base_argv)
    assert mod.main() == 0
    assert len(_btc_daily_bars(catalog_dir)) == 1

    # Re-download yields an EMPTY source parquet, then --force re-convert.
    empty = pd.DataFrame(columns=["timestamp", "price", "quantity", "is_buyer_maker"])
    empty.to_parquet(src)
    monkeypatch.setattr(sys, "argv", base_argv + ["--force"])
    assert mod.main() == 0

    # No stale bars may survive — the day is now consistently empty.
    assert len(_btc_daily_bars(catalog_dir)) == 0, (
        "stale bars survived --force re-conversion of a zero-row source"
    )
    btc_id = make_instrument().id.value
    cat = ParquetDataCatalog(str(catalog_dir))
    assert len(cat.trade_ticks(instrument_ids=[btc_id])) == 0


def test_bar_types_for_matches_bars_from_df_output():
    """bar_types_for() (the static prune scope) must equal the distinct bar
    types bars_from_df() actually emits — otherwise the prune could miss a
    timeframe. Guards the two from drifting apart."""
    instrument = make_instrument()
    day_ms = _day_start_ms("2026-03-11")
    df = pd.DataFrame(
        [
            {"timestamp": day_ms + 15, "price": 90000.0, "quantity": 0.01, "is_buyer_maker": False},
            {"timestamp": day_ms + 3_600_000, "price": 90010.0, "quantity": 0.02, "is_buyer_maker": True},
        ]
    )
    produced = {str(b.bar_type) for b in bars_from_df(df, instrument)}
    declared = {str(bt) for bt in bar_types_for(instrument)}
    assert declared == produced and len(declared) == 5
