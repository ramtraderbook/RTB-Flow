#!/usr/bin/env python3
"""Convert daily aggTrades parquet files to Nautilus ParquetDataCatalog.

Pre-converts BTCUSDT-PERP.BINANCE TradeTick + 5m/15m/1h/4h/1D Bar data so
run_backtest_nautilus.py --use-catalog can skip pandas->Nautilus conversion.

Usage:
    python scripts/convert_aggTrades_to_catalog.py \
        --from 2026-01-01 --to 2026-03-31

    python scripts/convert_aggTrades_to_catalog.py \
        --from 2026-01-01 --to 2026-03-31 --force

Incremental: skips days already converted (marker files in
<catalog-dir>/_rtb_markers/). Changed source or carry fails closed. Use
--force to re-convert the affected range and later catalog days.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import shlex
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ── Path setup ─────────────────────────────────────────────────────────────────
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"

for _p in [NAUTILUS_ROOT, PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, NAUTILUS_ROOT)
sys.path.insert(0, PROJECT_ROOT)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert aggTrades parquet -> Nautilus ParquetDataCatalog",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--from", dest="date_from", required=True,
        help="Start date YYYY-MM-DD (inclusive).",
    )
    parser.add_argument(
        "--to", dest="date_to", required=True,
        help="End date YYYY-MM-DD (inclusive).",
    )
    parser.add_argument(
        "--symbol", default="btcusdt",
        help="Symbol in lowercase. Default: btcusdt.",
    )
    parser.add_argument(
        "--data-dir", default=os.path.join(PROJECT_ROOT, "data"),
        help="Historical data directory. Default: <project_root>/data.",
    )
    parser.add_argument(
        "--catalog-dir",
        default=os.path.join(PROJECT_ROOT, "data", "nautilus_catalog", "btcusdt"),
        help="Catalog output directory. Default: data/nautilus_catalog/btcusdt/.",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Re-convert the requested range and later catalog days, including stale dependencies.",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Verbose logging.",
    )
    return parser.parse_args()


def _marker_path(catalog_dir: str, day_str: str) -> str:
    return os.path.join(catalog_dir, "_rtb_markers", f"{day_str}.json")


def _parquet_signature(parquet_path: Path) -> dict[str, str | int]:
    """Return a stable signature for source parquet used by marker validation."""
    stat = parquet_path.stat()
    return {
        "path": str(parquet_path),
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
    }


def _build_marker_payload(*, day: str, symbol: str, parquet_path: Path, carry_source: dict | None = None) -> dict[str, object]:
    return {
        "schema": 2,
        "day": day,
        "symbol": symbol.lower(),
        "source": _parquet_signature(parquet_path),
        "carry_source": carry_source,
        "bar_order": "canonical-stable-v2",
    }


def _previous_source(data_dir: Path, symbol: str, day: str) -> dict | None:
    """Find the nearest previous non-empty source day, independently of catalog state."""
    import pandas as pd

    source_dir = data_dir / symbol / "aggTrades"
    for path in sorted(source_dir.glob("????-??-??.parquet"), reverse=True):
        if path.stem >= day:
            continue
        try:
            datetime.strptime(path.stem, "%Y-%m-%d")
        except ValueError:
            continue
        df = pd.read_parquet(path, columns=["timestamp", "price"])
        if df.empty:
            continue
        start_ms = int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
        df = df[df["timestamp"] < start_ms].sort_values("timestamp", kind="mergesort")
        if not df.empty:
            row = df.iloc[-1]
            return {"day": path.stem, "source": _parquet_signature(path),
                    "timestamp": int(row["timestamp"]), "close": float(row["price"])}
    return None


def _marker_matches(*, marker: dict[str, object], expected: dict[str, object]) -> bool:
    return (
        marker.get("schema") == expected.get("schema")
        and marker.get("day") == expected.get("day")
        and marker.get("symbol") == expected.get("symbol")
        and marker.get("source") == expected.get("source")
        and marker.get("bar_order") == expected.get("bar_order")
        and "carry_source" in marker
        and marker.get("carry_source") == expected.get("carry_source")
    )


def _read_marker(catalog_dir: str, day_str: str) -> dict[str, object] | None:
    path = Path(_marker_path(catalog_dir, day_str))
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except Exception:
        return None


def _valid_signature(value: object) -> bool:
    return (isinstance(value, dict) and isinstance(value.get('path'), str)
            and type(value.get('size')) is int and value['size'] >= 0
            and type(value.get('mtime_ns')) is int and value['mtime_ns'] >= 0)


def _valid_carry(value: object) -> bool:
    if value is None:
        return True
    if not isinstance(value, dict) or not isinstance(value.get('day'), str):
        return False
    try:
        datetime.strptime(value['day'], '%Y-%m-%d')
    except ValueError:
        return False
    close = value.get('close')
    if type(close) not in (int, float):
        return False
    try:
        valid_close = math.isfinite(close) and close > 0
    except OverflowError:
        return False
    return _valid_signature(value.get('source')) and type(value.get('timestamp')) is int and valid_close


def assert_catalog_current(catalog_dir: str, date_from: str, date_to: str, symbol: str, data_dir: str, *, allow_missing: bool = False) -> None:
    """Reject malformed or source-stale markers before accessing catalog data."""
    invalid = []
    for day in _date_range(date_from, date_to):
        marker = _read_marker(catalog_dir, day)
        if marker is None and allow_missing and not os.path.exists(_marker_path(catalog_dir, day)):
            continue
        source = marker.get("source") if marker is not None else None
        if (marker is None or marker.get("schema") != 2 or marker.get("day") != day
                or marker.get("symbol") != symbol.lower() or marker.get("bar_order") != "canonical-stable-v2"
                or "carry_source" not in marker or not _valid_carry(marker.get('carry_source'))
                or not _valid_signature(source)):
            invalid.append(day)
    if invalid:
        command = " ".join(shlex.quote(x) for x in ["python", "scripts/convert_aggTrades_to_catalog.py", "--from", date_from, "--to", date_to, "--symbol", symbol, "--data-dir", str(data_dir), "--catalog-dir", str(catalog_dir), "--force"])
        raise ValueError(f"catalog range {date_from}..{date_to} has stale or missing markers: {', '.join(invalid)}; reconvert: {command}")
    marker_dir = Path(catalog_dir) / '_rtb_markers'
    existing = sorted(p.stem for p in marker_dir.glob('????-??-??.json')) if marker_dir.exists() else []
    stale = []
    data = Path(data_dir)
    for day in existing:
        source = data / symbol / 'aggTrades' / f'{day}.parquet'
        marker = _read_marker(catalog_dir, day)
        if not source.exists() or marker is None:
            stale.append(day)
            continue
        expected = _build_marker_payload(day=day, symbol=symbol, parquet_path=source,
                                         carry_source=_previous_source(data, symbol, day))
        if not _marker_matches(marker=marker, expected=expected):
            stale.append(day)
    if stale:
        first = min(stale)
        last = max(d for d in existing if d >= first)
        command = ' '.join(shlex.quote(x) for x in ['python', 'scripts/convert_aggTrades_to_catalog.py',
            '--from', first, '--to', last, '--symbol', symbol, '--data-dir', str(data_dir),
            '--catalog-dir', str(catalog_dir), '--force'])
        raise ValueError(f'catalog range {first}..{last} has changed source or carry; reconvert: {command}')


def _is_converted(catalog_dir: str, day_str: str) -> bool:
    return os.path.exists(_marker_path(catalog_dir, day_str))


def _mark_converted(catalog_dir: str, day_str: str, payload: dict[str, object]) -> None:
    mp = _marker_path(catalog_dir, day_str)
    os.makedirs(os.path.dirname(mp), exist_ok=True)
    Path(mp).write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def _date_range(date_from: str, date_to: str) -> list[str]:
    dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    dt_end = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    days = []
    while dt <= dt_end:
        days.append(dt.strftime("%Y-%m-%d"))
        dt += timedelta(days=1)
    return days


def _should_skip_day(*, catalog_dir: str, day_str: str, symbol: str, parquet_path: Path, force: bool, carry_source: dict | None = None) -> bool:
    """True when this day is already converted and source parquet is unchanged."""
    if force or not parquet_path.exists() or not _is_converted(catalog_dir, day_str):
        return False
    marker = _read_marker(catalog_dir, day_str)
    if marker is None:
        return False
    expected = _build_marker_payload(day=day_str, symbol=symbol, parquet_path=parquet_path, carry_source=carry_source)
    return _marker_matches(marker=marker, expected=expected)


def main() -> int:
    args = parse_args()

    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    try:
        import pandas as pd
        from nautilus_trader.persistence.catalog import ParquetDataCatalog
        from nautilus_trader.model.data import Bar, TradeTick
        from backend_nautilus.data.catalog_helpers import (
            BarCarry,
            make_instrument,
            trade_ticks_from_df,
            bars_from_df,
            bar_types_for,
        )
    except ImportError as exc:
        print(f"Error: cannot import required modules: {exc}")
        print(
            "Run with Nautilus venv:\n"
            "  C:/Users/ramir/Desktop/RTB-Flow-v1.0/"
            ".venv-nautilus/Scripts/python.exe scripts/convert_aggTrades_to_catalog.py ..."
        )
        sys.exit(1)

    data_dir = Path(args.data_dir)
    requested_days = _date_range(args.date_from, args.date_to)
    marker_dir = Path(args.catalog_dir) / "_rtb_markers"
    existing_days = sorted(p.stem for p in marker_dir.glob("????-??-??.json")) if marker_dir.exists() else []
    relevant_days = sorted(set(requested_days) | set(existing_days))
    try:
        if not args.force:
            assert_catalog_current(args.catalog_dir, args.date_from, args.date_to, args.symbol, args.data_dir, allow_missing=True)
        carry_sources = {day: _previous_source(data_dir, args.symbol, day) for day in relevant_days}
        stale = []
        for day in relevant_days:
            if day not in existing_days:
                continue
            source = data_dir / args.symbol / "aggTrades" / f"{day}.parquet"
            marker = _read_marker(args.catalog_dir, day)
            if not source.exists() or marker is None or not _marker_matches(
                marker=marker, expected=_build_marker_payload(day=day, symbol=args.symbol,
                    parquet_path=source, carry_source=carry_sources[day])
            ):
                stale.append(day)
        if stale and not args.force:
            first = min(stale)
            last = max([d for d in existing_days if d >= first] + [first])
            command = " ".join(shlex.quote(x) for x in ["python", "scripts/convert_aggTrades_to_catalog.py", "--from", first, "--to", last, "--symbol", args.symbol, "--data-dir", str(args.data_dir), "--catalog-dir", str(args.catalog_dir), "--force"])
            raise ValueError(f"catalog range {first}..{last} has changed source or carry; reconvert: {command}")
        if args.force and existing_days:
            first = min([args.date_from] + stale)
            last = max([args.date_to] + [d for d in existing_days if d >= first])
            requested_days = []
            for day in _date_range(first, last):
                source = data_dir / args.symbol / 'aggTrades' / f'{day}.parquet'
                if not source.exists():
                    if day in existing_days:
                        raise ValueError(f"source missing for forced catalog range {first}..{last}: {day}")
                    continue
                requested_days.append(day)
                if day not in carry_sources:
                    carry_sources[day] = _previous_source(data_dir, args.symbol, day)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    instrument = make_instrument()
    # Static set of this instrument's bar types (5m/15m/1h/4h/1D), used to scope
    # the catalog Bar prune. Derived from BAR_SPECS (not from a day's produced
    # bars) so re-converting a day whose source yielded ZERO rows still prunes
    # the day's OLD bars instead of leaving them stale.
    all_bar_types = bar_types_for(instrument)
    catalog = ParquetDataCatalog(args.catalog_dir)
    days = requested_days

    # ── Filter already-converted days (unless --force) ─────────────────────────
    to_convert: list[str] = []
    skipped: list[str] = []
    for d in days:
        parquet_path = data_dir / args.symbol / "aggTrades" / f"{d}.parquet"
        if _should_skip_day(
            catalog_dir=args.catalog_dir,
            day_str=d,
            symbol=args.symbol,
            parquet_path=parquet_path,
            force=args.force,
            carry_source=carry_sources[d],
        ):
            skipped.append(d)
        else:
            to_convert.append(d)

    if skipped:
        print(f"Skipping {len(skipped)} already-converted day(s). Use --force to re-convert.")

    if not to_convert:
        print("Nothing to convert.")
        return 0

    print(f"Converting {len(to_convert)} day(s): {to_convert[0]} -> {to_convert[-1]}")
    print(f"Catalog: {args.catalog_dir}")
    print()

    total_ticks = 0
    total_bars = 0
    failed_days: list[str] = []
    t0 = time.monotonic()

    instrument_identifier = str(instrument.id)

    from backend_nautilus.data.catalog_helpers import BAR_SPECS
    for idx, day_str in enumerate(days):
        if day_str in skipped:
            continue
        bar_carry = BarCarry()
        prior = carry_sources[day_str]
        if prior is not None:
            start_ms = int(pd.Timestamp(day_str, tz="UTC").value // 1_000_000)
            bar_carry.last = {tf: (start_ms - duration, prior["close"])
                              for tf, (duration, _, _) in BAR_SPECS.items()}
        parquet_path = data_dir / args.symbol / "aggTrades" / f"{day_str}.parquet"
        if not parquet_path.exists():
            print(f"[SKIP] {day_str} — parquet not found: {parquet_path}")
            failed_days.append(day_str)
            continue

        print(f"[{idx+1}/{len(to_convert)}] {day_str} ...", end=" ", flush=True)

        try:
            df = pd.read_parquet(str(parquet_path))
            df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
        except Exception as exc:
            print(f"ERROR reading parquet: {exc}")
            failed_days.append(day_str)
            continue

        try:
            ticks = trade_ticks_from_df(df, instrument)
            window_end_ms = int((pd.Timestamp(day_str, tz="UTC") + pd.Timedelta(days=1)).value // 1_000_000)
            bars = bars_from_df(df, instrument, carry=bar_carry, window_end_ms=window_end_ms)
        except Exception as exc:
            print(f"ERROR converting: {exc}")
            failed_days.append(day_str)
            continue

        # Prune any existing catalog intervals for this day before rewriting.
        # Re-converting a day whose source parquet changed (--force, or a
        # signature mismatch) would otherwise hit Nautilus's
        # "non-disjoint intervals" ValueError on write_data and silently
        # leave the OLD (stale) catalog data in place for that day. Deleting
        # the day's range first makes the write idempotent.
        #
        # Scoping (verified against nautilus_trader source — catalog
        # delete/query bounds are INCLUSIVE on both ends):
        #  * TradeTick is partitioned by instrument id, so the tick delete is
        #    scoped with `identifier=instrument_identifier`. Without it the
        #    delete would span ALL instruments in the catalog.
        #  * Bar is partitioned by BAR_TYPE string (e.g.
        #    "BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL"), NOT by instrument
        #    id. Passing the bare instrument id matched no directory and
        #    silently deleted nothing — leaving STALE bars behind on --force
        #    re-conversion (the write then skips same-named files). So the Bar
        #    delete is scoped per bar_type over the static `all_bar_types`
        #    (from BAR_SPECS), NOT the freshly built `bars` — otherwise a
        #    zero-row re-download would skip the prune and keep stale bars.
        dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        dt_next = dt + timedelta(days=1)
        day_start_ns = int(dt.timestamp()) * 1_000_000_000
        next_midnight_ns = int(dt_next.timestamp()) * 1_000_000_000
        # TradeTick range: [day_start, next_midnight) — a trade at exactly
        # 00:00:00.000 belongs to THIS day (end inclusive => next_midnight - 1).
        tick_delete_end_ns = next_midnight_ns - 1
        # Bar range: (day_start, next_midnight]. Bars are stamped at their
        # CLOSE, so this day's closing bars (5m/15m/1h/4h/1D) land EXACTLY on
        # next_midnight, while a bar at day_start midnight is the PREVIOUS
        # day's close. Excluding day_start and including next_midnight prunes
        # this day's own bars WITHOUT clobbering the previous day's closing
        # bar (adjacent-day safety).
        bar_delete_start_ns = day_start_ns + 1
        bar_delete_end_ns = next_midnight_ns
        # A source parquet that re-downloads to zero rows would produce no bars,
        # so scoping the prune to the freshly built bars would skip the delete
        # entirely and leave the OLD bars stale. Warn and still prune the full
        # static bar-type set so the day never ends up tick/bar-inconsistent.
        if not ticks and not bars:
            print(
                f"WARNING: {day_str} source parquet yielded 0 rows — writing an "
                "empty day; any previously-converted catalog data for this day "
                "is pruned (verify the source download)."
            )
        tick_delete_ok = False
        try:
            catalog.delete_data_range(
                TradeTick, identifier=instrument_identifier,
                start=day_start_ns, end=tick_delete_end_ns,
            )
            tick_delete_ok = True
            for bar_type in all_bar_types:
                catalog.delete_data_range(
                    Bar, identifier=str(bar_type),
                    start=bar_delete_start_ns, end=bar_delete_end_ns,
                )
        except Exception as exc:
            if tick_delete_ok:
                # TradeTick delete succeeded but Bar delete failed — the
                # catalog is now ASYMMETRICALLY partially pruned for this day
                # (old ticks gone, old bars still present). This is a
                # distinct, worse state than "delete failed before any
                # pruning happened" and needs its own remediation message.
                print(
                    f"ERROR pruning existing Bar data for {day_str}: {exc}\n"
                    "  ASYMMETRIC PARTIAL PRUNE: this day's TradeTick range was "
                    "already deleted, but the Bar range delete failed — old bars "
                    "for this day are still present while old ticks are gone. "
                    f"Remediation: manually inspect/clean the catalog directory "
                    f"for this day before re-running --force: {args.catalog_dir}"
                )
            else:
                print(
                    f"ERROR pruning existing catalog data for {day_str}: {exc}\n"
                    "  Remediation: manually inspect/clean the catalog directory "
                    f"for this day before re-running --force: {args.catalog_dir}"
                )
            failed_days.append(day_str)
            continue

        try:
            catalog.write_data(ticks)
            catalog.write_data(bars)
        except Exception as exc:
            print(
                f"ERROR writing catalog for {day_str}: {exc}\n"
                "  Catalog may now be PARTIALLY pruned for this day (stale data "
                "removed but new data not written). Remediation: re-run with "
                f"--force for {day_str}, or manually inspect: {args.catalog_dir}"
            )
            failed_days.append(day_str)
            continue

        marker_payload = _build_marker_payload(day=day_str, symbol=args.symbol, parquet_path=parquet_path, carry_source=carry_sources[day_str])
        _mark_converted(args.catalog_dir, day_str, marker_payload)

        n_t = len(ticks)
        n_b = len(bars)
        total_ticks += n_t
        total_bars += n_b
        print(f"{n_t:>8,} ticks, {n_b:>5,} bars  [OK]")

    elapsed = time.monotonic() - t0
    print()
    print(f"Done. {len(to_convert) - len(failed_days)}/{len(to_convert)} day(s) converted in {elapsed:.1f}s")
    print(f"Total: {total_ticks:,} ticks, {total_bars:,} bars")
    print(f"Catalog: {args.catalog_dir}")
    if failed_days:
        print(f"FAILED: {len(failed_days)} day(s) did not convert: {failed_days}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
