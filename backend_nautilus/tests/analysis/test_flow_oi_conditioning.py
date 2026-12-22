"""Tests for the research-only OI-conditioning extension (T3, S10)."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend_nautilus.analysis.flow_combinations.cli import cli_main as old_cli_main
from backend_nautilus.analysis.flow_combinations.oi_cli import cli_main as oi_cli_main
from backend_nautilus.analysis.flow_combinations.oi_conditioning import (
    OI_STRATA,
    load_oi_window,
)


DAY_MS = 86_400_000
MINUTE_MS = 60_000
FIVE_MINUTES_MS = 300_000


@pytest.fixture(autouse=True)
def _ample_ram(monkeypatch):
    import backend_nautilus.analysis.edge_scan.safety as safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)


def _day_start_ms(day: str) -> int:
    d = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    return int(d.timestamp() * 1000)


def _minute_ts(day: str, minute: int) -> int:
    return _day_start_ms(day) + minute * MINUTE_MS


def _fake_context(**overrides):
    from backend_nautilus.backtest.cache import CacheContext

    kwargs = dict(
        symbol="BTCUSDT",
        code_hash="testhash",
        actor_plan_hash="testplan",
        execution_mode="compat_fixed_slippage",
        engine_order_hash="testorder",
        actor_plan={},
    )
    kwargs.update(overrides)
    return CacheContext(**kwargs)


def _continuation_values(*, flow: float = 0.5, zscore: float = 1.0) -> dict:
    vals: dict = {}
    for tok in ("5m", "15m", "1h"):
        total = 4.0
        buy = total * (1.0 + flow) / 2.0
        sell = total - buy
        vals[f"ohlcv_{tok}_open"] = 100.0
        vals[f"ohlcv_{tok}_close"] = 100.1
        vals[f"ohlcv_{tok}_high"] = 100.2
        vals[f"ohlcv_{tok}_low"] = 99.9
        vals[f"atr_{tok}"] = 1.0
        vals[f"delta_buy_volume_{tok}"] = buy
        vals[f"delta_sell_volume_{tok}"] = sell
    vals["delta_accum_zscore_4h"] = zscore
    # Cache OI keys must never be used by the conditioning extension.
    vals["oi_current"] = 9_999_999.0
    vals["oi_trend_1h"] = "rising"
    return vals


def _default_values() -> dict:
    vals = _continuation_values(flow=0.0, zscore=0.0)
    return vals


def _write_cache_days(cache_dir: Path, ctx, days: dict[str, list[tuple[int, dict]]]) -> None:
    from backend_nautilus.backtest.cache import (
        CacheKey,
        CacheStorage,
        DayCache,
        RegistrySnapshot,
    )

    storage = CacheStorage(cache_dir)
    for day, snaps in days.items():
        key = CacheKey.from_context(ctx, date=day)
        snaps = sorted(snaps)
        if len(snaps) < 2:
            snaps = snaps + [(_day_start_ms(day) + DAY_MS, _default_values())]
        day_cache = DayCache(
            key=key,
            snapshots=[
                RegistrySnapshot(ts, values, {"boundary": "5m_bar_close", "day": day})
                for ts, values in snaps
            ],
            total_ticks=len(snaps),
            metadata={"day": day},
        )
        storage.save(day_cache)


def _write_klines(path: Path, day: str, rows: dict[int, tuple]) -> None:
    if not rows:
        path.parent.mkdir(parents=True, exist_ok=True)
        return
    start = _day_start_ms(day)
    ordered = sorted(rows)
    times = [start + m * MINUTE_MS for m in ordered]
    volumes = [float(rows[m][4]) if len(rows[m]) > 4 else 1.0 for m in ordered]
    table = pa.table(
        {
            "open_time": pa.array(times, type=pa.int64()),
            "open": pa.array([rows[m][0] for m in ordered], type=pa.float64()),
            "high": pa.array([rows[m][1] for m in ordered], type=pa.float64()),
            "low": pa.array([rows[m][2] for m in ordered], type=pa.float64()),
            "close": pa.array([rows[m][3] for m in ordered], type=pa.float64()),
            "volume": pa.array(volumes, type=pa.float64()),
            "close_time": pa.array([t + MINUTE_MS - 1 for t in times], type=pa.int64()),
            "quote_volume": pa.array([100.0 for _ in ordered], type=pa.float64()),
        }
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path)


def _write_oi_day(
    data_dir: Path,
    day: str,
    rows: dict[int, float],
    *,
    symbol: str = "btcusdt",
) -> Path:
    path = data_dir / symbol / "oi_history" / f"{day}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows)
    times = [_day_start_ms(day) + m * MINUTE_MS for m in ordered]
    table = pa.table(
        {
            "timestamp": pa.array(times, type=pa.int64()),
            "sum_open_interest": pa.array(
                [rows[m] for m in ordered], type=pa.float64()
            ),
            "sum_open_interest_value": pa.array(
                [float(rows[m]) * 100_000.0 for m in ordered], type=pa.float64()
            ),
        }
    )
    pq.write_table(table, path)
    return path


def _target_bar(
    rows: dict[int, tuple],
    end_minute: int,
    tf_minutes: int,
    *,
    open_price: float = 100.0,
    close_price: float = 101.0,
) -> None:
    high = max(open_price, close_price) + 0.1
    low = min(open_price, close_price) - 0.1
    for minute in range(end_minute - tf_minutes, end_minute):
        rows[minute] = (open_price, high, low, close_price, 1.0)


def _fill_event(
    rows: dict[int, tuple],
    entry_minute: int,
    *,
    entry_price: float = 100.0,
    exit_price: float = 100.1,
    span: int = 15,
) -> None:
    high = max(entry_price, exit_price)
    low = min(entry_price, exit_price)
    for minute in range(entry_minute, entry_minute + span):
        rows[minute] = (entry_price, high, low, exit_price, 1.0)


def _run_oi(
    tmp_path: Path,
    cache_dir: Path,
    data_dir: Path,
    *,
    design_from: str = "2026-01-01",
    design_to: str = "2026-01-01",
    holdout_from: str = "2026-01-02",
    holdout_to: str = "2026-01-02",
    extra_args: list[str] | None = None,
    ctx=None,
    out_name: str = "out",
):
    out = tmp_path / out_name
    ctx = ctx or _fake_context()
    args = [
        "--design-from", design_from,
        "--design-to", design_to,
        "--holdout-from", holdout_from,
        "--holdout-to", holdout_to,
        "--cache-dir", str(cache_dir),
        "--data-dir", str(data_dir),
        "--out", str(out),
        "--bootstrap-resamples", "50",
        "--min-free-ram-gb", "0",
    ]
    if extra_args:
        args += extra_args
    rc = oi_cli_main(args, context_resolver=lambda: ctx)
    return rc, out


def _run_old(
    tmp_path: Path,
    cache_dir: Path,
    data_dir: Path,
    *,
    out_name: str = "old_out",
    ctx=None,
):
    out = tmp_path / out_name
    ctx = ctx or _fake_context()
    args = [
        "--design-from", "2026-01-01",
        "--design-to", "2026-01-01",
        "--holdout-from", "2026-01-02",
        "--holdout-to", "2026-01-02",
        "--cache-dir", str(cache_dir),
        "--data-dir", str(data_dir),
        "--out", str(out),
        "--bootstrap-resamples", "50",
        "--min-free-ram-gb", "0",
    ]
    rc = old_cli_main(args, context_resolver=lambda: ctx)
    return rc, out


def _rows(out: Path) -> list[dict]:
    with (out / "rows.csv").open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _row(rows: list[dict], **match) -> dict:
    found = [
        row for row in rows
        if all(str(row[key]) == str(value) for key, value in match.items())
    ]
    assert len(found) == 1, (match, len(found))
    return found[0]


def _oi_rows_by_stratum(rows: list[dict], **match) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in rows:
        if all(str(row[k]) == str(v) for k, v in match.items()):
            out[row["stratum"]] = row
    assert set(out) == set(OI_STRATA), sorted(out)
    return out


# ---------------------------------------------------------------------------
# Strata classification, strict positive-finite handling, partition
# ---------------------------------------------------------------------------

def test_oi_strata_rising_falling_unchanged_unknown_and_partition(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    day = "2026-01-01"
    # Six 5m continuation LONG events, spaced 20m so H=15 admits all.
    event_specs = [
        (20, 100.10),   # +10 bps, rising
        (40, 100.20),   # +20 bps, falling
        (60, 100.30),   # +30 bps, unchanged
        (80, 99.80),    # -20 bps, unknown (missing exact endpoint)
        (100, 100.05),  # +5 bps, unknown (nonpositive start)
        (120, 100.00),  # 0 bps, unknown (nonfinite end)
    ]
    days = {
        day: [
            (_minute_ts(day, t), _continuation_values(flow=0.5, zscore=1.0))
            for t, _ in event_specs
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    for t, exit_price in event_specs:
        _target_bar(rows_klines, t, 5, open_price=100.0, close_price=101.0)
        _fill_event(rows_klines, t, entry_price=100.0, exit_price=exit_price, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / f"{day}.parquet", day, rows_klines)
    oi = {
        5: 90.0,
        10: 100.0, 15: 110.0,          # T=20 rising (130 - 100? wait set below)
        30: 100.0, 35: 90.0,           # T=40 falling
        50: 100.0, 55: 100.0,          # T=60 unchanged
        # 75 intentionally absent; 70 and 80 exist (no forward fill)
        70: 100.0, 80: 200.0,          # T=80 unknown
        90: 0.0, 95: 100.0,            # T=100 nonpositive start -> unknown
        110: 100.0, 115: float("nan"), # T=120 nonfinite end -> unknown
    }
    # Correct T=20 endpoints are OI(15) - OI(10); make 15 > 10.
    oi[15] = 110.0
    _write_oi_day(data, day, oi)
    rc, out = _run_oi(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    match = dict(
        mechanism="efficient_impact_continuation",
        decision_tf_minutes="5",
        side="LONG",
        horizon_minutes="15",
        window="design",
    )
    strata = _oi_rows_by_stratum(rows, **match)
    assert int(strata["rising"]["n_trades"]) == 1
    assert int(strata["falling"]["n_trades"]) == 1
    assert int(strata["unchanged"]["n_trades"]) == 1
    assert int(strata["unknown"]["n_trades"]) == 3
    assert sum(int(row["n_trades"]) for row in strata.values()) == 6
    assert int(strata["rising"]["full_cohort_n"]) == 6
    assert int(strata["rising"]["cohort_unknown_n"]) == 3
    assert float(strata["rising"]["mean_gross_bps"]) == pytest.approx(10.0)
    assert float(strata["falling"]["mean_gross_bps"]) == pytest.approx(20.0)
    assert float(strata["unchanged"]["mean_gross_bps"]) == pytest.approx(30.0)
    assert float(strata["unknown"]["mean_gross_bps"]) == pytest.approx((-20.0 + 5.0 + 0.0) / 3.0)
    full_mean = (10.0 + 20.0 + 30.0 - 20.0 + 5.0 + 0.0) / 6.0
    for row in strata.values():
        assert int(row["full_cohort_n"]) == 6
        assert float(row["full_cohort_mean_gross_bps"]) == pytest.approx(full_mean)
        assert float(row["cost_bps"]) == pytest.approx(13.0)
        assert row["min_trades_required"] == "60"
        assert row["old_benchmark_required_active_days"] == "120"
        assert row["evidence_floor_met"] == "false"
        assert row["old_benchmark_met"] == "false"
        assert row["diagnostic_only"] == "true"
    assert float(strata["rising"]["stratum_minus_full_cohort_gross_bps"]) == pytest.approx(10.0 - full_mean)
    assert float(strata["rising"]["mean_cost_diagnostic_net_bps"]) == pytest.approx(10.0 - 13.0)
    summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
    assert "no statistical difference" in summary.lower()
    assert "sum_open_interest" in summary
    assert "120 design active UTC days / 90 holdout active UTC days" in summary
    capsys.readouterr()


def test_absent_oi_files_are_unknown_not_error(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    day = "2026-01-01"
    days = {
        day: [(_minute_ts(day, 20), _continuation_values())],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 20, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 20, entry_price=100.0, exit_price=100.1, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / f"{day}.parquet", day, rows_klines)
    # No oi_history directory at all.
    rc, out = _run_oi(tmp_path, cache, data)
    assert rc == 0
    strata = _oi_rows_by_stratum(
        _rows(out),
        mechanism="efficient_impact_continuation",
        decision_tf_minutes="5",
        side="LONG",
        horizon_minutes="15",
        window="design",
    )
    assert int(strata["unknown"]["n_trades"]) == 1
    assert int(strata["unknown"]["full_cohort_n"]) == 1
    assert int(strata["unknown"]["cohort_unknown_n"]) == 1
    assert int(strata["rising"]["n_trades"]) == 0
    summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
    assert "oi_history" in summary
    capsys.readouterr()


# ---------------------------------------------------------------------------
# Strict prior TF endpoints, overnight padding, no forward fill
# ---------------------------------------------------------------------------

def test_strict_prior_tf_padding_overnight_and_no_future(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    day = "2026-01-01"
    prev = "2025-12-31"
    # Cache snapshots for 5m T=5, 15m T=15 decision T+5=20, and 60m/15m T=60 decision 65.
    days = {
        day: [
            (_minute_ts(day, 5), _continuation_values()),
            (_minute_ts(day, 20), _continuation_values()),
            (_minute_ts(day, 65), _continuation_values()),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    # Complete target bars for 5m T=5, 15m T=15, and 60m T=60.
    for minute in range(0, 60):
        rows_klines[minute] = (100.0, 102.0, 99.0, 101.0, 1.0)
    for minute in range(60, 90):
        rows_klines[minute] = (100.0, 100.2, 99.9, 100.1, 1.0)
    _write_klines(data / "btcusdt" / "klines_1m" / f"{day}.parquet", day, rows_klines)
    # Previous day padding: 23:50 for 5m T=5 start, 23:55 for 15m/60m starts.
    _write_oi_day(
        data,
        prev,
        {
            23 * 60 + 50: 100.0,
            23 * 60 + 55: 50.0,
        },
    )
    # Current day: 00:00 is a decoy (wrong endpoint), 00:10/00:55 correct ends,
    # OI at T itself is a future decoy that must never be read.
    _write_oi_day(
        data,
        day,
        {
            0: 500.0,
            10: 60.0,
            15: 1.0,   # future decoy at target boundary T=15
            55: 80.0,
            60: 1.0,   # future decoy at target boundary T=60
        },
    )
    rc, out = _run_oi(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    expected = {
        # 5m T=5 rising (overnight); 5m T=20 falling from the future decoy at 15.
        "5": {"rising": 1, "falling": 1, "unchanged": 0, "unknown": 0},
        # 15m T=15 rising via prior-day 23:55; T=60 missing 00:40 start -> unknown.
        "15": {"rising": 1, "falling": 0, "unchanged": 0, "unknown": 1},
        # 60m T=60 rising via prior-day 23:55 (not 00:00 decoy).
        "60": {"rising": 1, "falling": 0, "unchanged": 0, "unknown": 0},
    }
    for tf in ("5", "15", "60"):
        strata = _oi_rows_by_stratum(
            rows,
            mechanism="efficient_impact_continuation",
            decision_tf_minutes=tf,
            side="LONG",
            horizon_minutes="15",
            window="design",
        )
        for stratum in OI_STRATA:
            assert int(strata[stratum]["n_trades"]) == expected[tf][stratum], (tf, stratum)
    summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
    assert "prior_padding_days=1" in summary or "prior_padding" in summary
    capsys.readouterr()


# ---------------------------------------------------------------------------
# Count partition and no re-admission / exact old cohort
# ---------------------------------------------------------------------------

def test_overlap_not_readmitted_and_old_cli_cohort_matches(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    day = "2026-01-01"
    # T=20 and overlapping T=25 both pass price+flow; base admission keeps only T=20.
    days = {
        day: [
            (_minute_ts(day, 20), _continuation_values()),
            (_minute_ts(day, 25), _continuation_values()),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 20, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 20, entry_price=100.0, exit_price=100.1, span=15)
    _target_bar(rows_klines, 25, 5, open_price=100.0, close_price=101.0)
    # OI: T=20 rising, T=25 falling. Only T=20 may appear.
    _write_oi_day(
        data,
        day,
        {
            10: 100.0, 15: 110.0,   # T=20 endpoints
            20: 110.0, 25: 1.0,     # T=25 endpoints (falling)
        },
    )
    _write_klines(data / "btcusdt" / "klines_1m" / f"{day}.parquet", day, rows_klines)
    old_rc, old_out = _run_old(tmp_path, cache, data)
    assert old_rc == 0
    old_row = _row(
        _rows(old_out),
        mechanism="efficient_impact_continuation",
        layer="plus_flow",
        decision_tf_minutes="5",
        side="LONG",
        horizon_minutes="15",
        window="design",
    )
    rc, out = _run_oi(tmp_path, cache, data)
    assert rc == 0
    strata = _oi_rows_by_stratum(
        _rows(out),
        mechanism="efficient_impact_continuation",
        decision_tf_minutes="5",
        side="LONG",
        horizon_minutes="15",
        window="design",
    )
    assert int(strata["rising"]["n_trades"]) == 1
    assert int(strata["falling"]["n_trades"]) == 0
    assert int(strata["unknown"]["n_trades"]) == 0
    assert int(strata["rising"]["full_cohort_n"]) == int(old_row["n_trades"]) == 1
    assert float(strata["rising"]["full_cohort_mean_gross_bps"]) == pytest.approx(
        float(old_row["mean_gross_bps"])
    )
    assert float(strata["rising"]["mean_gross_bps"]) == pytest.approx(
        float(old_row["mean_gross_bps"])
    )
    capsys.readouterr()


# ---------------------------------------------------------------------------
# Evidence floors: 60/30 trades and separate 120/90 active days
# ---------------------------------------------------------------------------

def test_design_holdout_trade_floors_and_old_active_day_benchmark(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    design_days = ["2026-01-01", "2026-01-02"]
    holdout_days = ["2026-01-03", "2026-01-04"]

    def build_day(day: str, count: int):
        snaps = []
        klines: dict[int, tuple] = {}
        for i in range(count):
            target = 10 + 20 * i  # never a 4h boundary; 20m spacing avoids H=15 overlap
            snaps.append((_minute_ts(day, target), _continuation_values()))
            _target_bar(klines, target, 5, open_price=100.0, close_price=101.0)
            _fill_event(klines, target, entry_price=100.0, exit_price=100.1, span=15)
        _write_klines(data / "btcusdt" / "klines_1m" / f"{day}.parquet", day, klines)
        return snaps

    days: dict[str, list[tuple[int, dict]]] = {}
    for day in design_days:
        days[day] = build_day(day, 30)
    for day in holdout_days:
        days[day] = build_day(day, 15)
    _write_cache_days(cache, ctx, days)

    # Strictly increasing OI every 5m across all loaded days -> every event rising.
    all_days = ["2025-12-31", *design_days, *holdout_days]
    for day_index, day in enumerate(all_days):
        base = 10_000.0 + day_index * 10_000.0
        rows = {m: base + (m // 5) for m in range(0, 1440, 5)}
        _write_oi_day(data, day, rows)

    rc, out = _run_oi(
        tmp_path,
        cache,
        data,
        design_from="2026-01-01",
        design_to="2026-01-02",
        holdout_from="2026-01-03",
        holdout_to="2026-01-04",
    )
    assert rc == 0
    rows = _rows(out)
    for window, n, floor, old_days in (
        ("design", 60, "60", "120"),
        ("holdout", 30, "30", "90"),
    ):
        strata = _oi_rows_by_stratum(
            rows,
            mechanism="efficient_impact_continuation",
            decision_tf_minutes="5",
            side="LONG",
            horizon_minutes="15",
            window=window,
        )
        row = strata["rising"]
        assert int(row["n_trades"]) == n
        assert int(row["unique_event_days"]) == 2
        assert int(row["full_cohort_n"]) == n
        assert row["min_trades_required"] == floor
        assert row["old_benchmark_required_active_days"] == old_days
        assert row["evidence_floor_met"] == "true"
        assert row["old_benchmark_met"] == "false"
        assert row["diagnostic_only"] == "true"
        assert int(strata["falling"]["n_trades"]) == 0
        assert int(strata["unchanged"]["n_trades"]) == 0
        assert int(strata["unknown"]["n_trades"]) == 0
        assert row["uncertainty"] == "day_block_bootstrap_95"
    summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
    assert "60" in summary and "30" in summary
    assert "120 design active UTC days / 90 holdout active UTC days" in summary
    capsys.readouterr()


# ---------------------------------------------------------------------------
# Public CLI contract, failure and no-output behavior
# ---------------------------------------------------------------------------

def test_help_documents_new_public_cli():
    proc = subprocess.run(
        [sys.executable, "-B", "scripts/research/flow_oi_conditioning.py", "--help"],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[3],
    )
    assert proc.returncode == 0
    assert "--design-from" in proc.stdout
    assert "--data-dir" in proc.stdout
    assert "OI" in proc.stdout
    assert proc.stderr == ""


def test_invalid_config_and_missing_key_fail_closed_without_output(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    day = "2026-01-01"
    days = {
        day: [(_minute_ts(day, 20), _continuation_values())],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 20, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 20, entry_price=100.0, exit_price=100.1, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / f"{day}.parquet", day, rows_klines)
    _write_oi_day(data, day, {10: 100.0, 15: 110.0})

    # Invalid date order.
    out_bad = tmp_path / "out_bad"
    rc = oi_cli_main(
        [
            "--design-from", "2026-01-02",
            "--design-to", "2026-01-01",
            "--holdout-from", "2026-01-03",
            "--holdout-to", "2026-01-04",
            "--cache-dir", str(cache),
            "--data-dir", str(data),
            "--out", str(out_bad),
            "--min-free-ram-gb", "0",
        ],
        context_resolver=lambda: ctx,
    )
    err = capsys.readouterr().err
    assert rc == 2
    assert "flow_oi_conditioning: error:" in err
    assert not out_bad.exists()

    # Missing required cache key; no output directory.
    bad_days = {
        day: [(_minute_ts(day, 20), {k: v for k, v in _continuation_values().items() if k != "atr_1h"})],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, bad_days)
    out_missing = tmp_path / "out_missing_key"
    rc = oi_cli_main(
        [
            "--design-from", "2026-01-01",
            "--design-to", "2026-01-01",
            "--holdout-from", "2026-01-02",
            "--holdout-to", "2026-01-02",
            "--cache-dir", str(cache),
            "--data-dir", str(data),
            "--out", str(out_missing),
            "--min-free-ram-gb", "0",
        ],
        context_resolver=lambda: ctx,
    )
    err = capsys.readouterr().err
    assert rc == 2
    assert "missing required key" in err and "atr_1h" in err
    assert not out_missing.exists()


def _minimal_ok_fixture(tmp_path):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    day = "2026-01-01"
    days = {
        day: [(_minute_ts(day, 20), _continuation_values())],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 20, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 20, entry_price=100.0, exit_price=100.1, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / f"{day}.parquet", day, rows_klines)
    return ctx, cache, data, day


@pytest.mark.parametrize(
    "kind",
    ["missing_column", "misaligned_timestamp", "outside_day_timestamp", "duplicate_timestamp", "wrong_timestamp_type"],
)
def test_bad_oi_parquet_timestamp_or_duplicates_fails_closed_without_output(
    tmp_path, capsys, kind
):
    ctx, cache, data, day = _minimal_ok_fixture(tmp_path)
    path = data / "btcusdt" / "oi_history" / f"{day}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    day_start = _day_start_ms(day)
    if kind == "missing_column":
        table = pa.table({"timestamp": pa.array([day_start], type=pa.int64())})
    elif kind == "misaligned_timestamp":
        table = pa.table(
            {
                "timestamp": pa.array([day_start + MINUTE_MS], type=pa.int64()),
                "sum_open_interest": pa.array([100.0], type=pa.float64()),
            }
        )
    elif kind == "outside_day_timestamp":
        table = pa.table(
            {
                "timestamp": pa.array([day_start + DAY_MS], type=pa.int64()),
                "sum_open_interest": pa.array([100.0], type=pa.float64()),
            }
        )
    elif kind == "duplicate_timestamp":
        ts = day_start + 5 * FIVE_MINUTES_MS
        table = pa.table(
            {
                "timestamp": pa.array([ts, ts], type=pa.int64()),
                "sum_open_interest": pa.array([100.0, 101.0], type=pa.float64()),
            }
        )
    else:
        table = pa.table(
            {
                "timestamp": pa.array(["not-an-int"], type=pa.string()),
                "sum_open_interest": pa.array([100.0], type=pa.float64()),
            }
        )
    pq.write_table(table, path)
    rc, out = _run_oi(tmp_path, cache, data)
    err = capsys.readouterr().err
    assert rc == 2
    assert "flow_oi_conditioning: error:" in err
    assert not out.exists()


def test_load_oi_window_exact_slots_no_forward_fill(tmp_path):
    data = tmp_path / "data"
    day = "2026-01-01"
    _write_oi_day(
        data,
        day,
        {
            10: 100.0,
            15: 110.0,
            # 20 absent
            25: 120.0,
            30: 0.0,             # nonpositive -> unavailable, not zero
            35: float("inf"),    # nonfinite -> unavailable
        },
    )
    grid = load_oi_window(day, day, data_dir=data, prior_padding_minutes=0)
    ts = np.array(
        [
            _minute_ts(day, 10),
            _minute_ts(day, 15),
            _minute_ts(day, 20),
            _minute_ts(day, 25),
            _minute_ts(day, 30),
            _minute_ts(day, 35),
        ],
        dtype=np.int64,
    )
    # Exact 5m endpoint lookup: 10->100, 15->110, 20->NaN, 25->120,
    # 30 (nonpositive)->NaN, 35 (nonfinite)->NaN.
    values = grid.at(ts)
    assert np.isfinite(values[0]) and values[0] == pytest.approx(100.0)
    assert values[1] == pytest.approx(110.0)
    assert np.isnan(values[2])
    assert values[3] == pytest.approx(120.0)
    assert np.isnan(values[4])
    assert np.isnan(values[5])
    cov = grid.coverage
    assert cov.invalid_slots >= 2
    assert cov.valid_slots == 3
