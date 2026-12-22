"""Tests for the research-only flow-combinations screen (T1, S2-S8)."""
from __future__ import annotations

import csv
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend_nautilus.analysis.flow_combinations import (
    PRESET,
    cli_main,
    old_benchmark_met,
    required_keys,
)


DAY_MS = 86_400_000
MINUTE_MS = 60_000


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


def _default_values() -> dict:
    vals: dict = {}
    for tok in ("5m", "15m", "1h"):
        vals[f"ohlcv_{tok}_open"] = 100.0
        vals[f"ohlcv_{tok}_close"] = 100.1
        vals[f"ohlcv_{tok}_high"] = 100.2
        vals[f"ohlcv_{tok}_low"] = 99.9
        vals[f"atr_{tok}"] = 1.0
        vals[f"delta_buy_volume_{tok}"] = 1.0
        vals[f"delta_sell_volume_{tok}"] = 1.0
    vals["delta_accum_zscore_4h"] = 0.0
    return vals


def _set_registry_tf(
    vals: dict,
    tok: str,
    *,
    atr: float = 1.0,
    flow: float = 0.0,
    registry_open: float | None = None,
    registry_close: float | None = None,
) -> None:
    total = 4.0
    buy = total * (1.0 + flow) / 2.0
    sell = total - buy
    vals[f"atr_{tok}"] = atr
    vals[f"delta_buy_volume_{tok}"] = buy
    vals[f"delta_sell_volume_{tok}"] = sell
    if registry_open is not None:
        vals[f"ohlcv_{tok}_open"] = registry_open
        vals[f"ohlcv_{tok}_high"] = max(registry_open, registry_close if registry_close is not None else registry_open) + 0.1
    if registry_close is not None:
        vals[f"ohlcv_{tok}_close"] = registry_close
        vals[f"ohlcv_{tok}_low"] = min(registry_open if registry_open is not None else registry_close, registry_close) - 0.1


def _continuation_values(
    tok: str,
    *,
    flow: float = 0.5,
    zscore: float = 1.0,
    atr: float = 1.0,
    registry_open: float | None = None,
    registry_close: float | None = None,
) -> dict:
    vals = _default_values()
    _set_registry_tf(
        vals, tok, atr=atr, flow=flow,
        registry_open=registry_open, registry_close=registry_close,
    )
    vals["delta_accum_zscore_4h"] = zscore
    return vals


def _fade_values(
    tok: str = "5m",
    *,
    flow: float = 0.5,
    atr: float = 1.0,
    registry_open: float | None = 100.0,
    registry_close: float | None = 99.9,
) -> dict:
    vals = _default_values()
    _set_registry_tf(
        vals, tok, atr=atr, flow=flow,
        registry_open=registry_open, registry_close=registry_close,
    )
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


def _write_klines(
    path: Path,
    day: str,
    rows: dict[int, tuple],
) -> None:
    if not rows:
        path.parent.mkdir(parents=True, exist_ok=True)
        return
    start = _day_start_ms(day)
    ordered = sorted(rows)
    times = [start + m * MINUTE_MS for m in ordered]
    volumes = [
        float(rows[m][4]) if len(rows[m]) > 4 else 1.0
        for m in ordered
    ]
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


def _target_bar(
    rows: dict[int, tuple],
    end_minute: int,
    tf_minutes: int,
    *,
    open_price: float = 100.0,
    close_price: float = 101.0,
    volume: float = 1.0,
) -> None:
    high = max(open_price, close_price) + 0.1
    low = min(open_price, close_price) - 0.1
    for minute in range(end_minute - tf_minutes, end_minute):
        rows[minute] = (open_price, high, low, close_price, volume)


def _fill_event(
    rows: dict[int, tuple],
    entry_minute: int,
    *,
    entry_price: float = 100.0,
    target_price: float = 100.1,
    span: int = 60,
    volume: float = 1.0,
) -> None:
    high = max(entry_price, target_price)
    low = min(entry_price, target_price)
    for minute in range(entry_minute, min(entry_minute + span, 1440)):
        rows[minute] = (entry_price, high, low, target_price, volume)


def _vwap_baseline(rows: dict[int, tuple], *, price: float = 100.0, end_minute: int = 240) -> None:
    for minute in range(end_minute):
        rows[minute] = (price, price, price, price, 1.0)


def _run(
    tmp_path: Path,
    cache_dir: Path,
    data_dir: Path,
    *,
    design_from: str = "2026-01-01",
    design_to: str = "2026-01-01",
    holdout_from: str = "2026-01-02",
    holdout_to: str = "2026-01-02",
    extra_klines_dir: Path | str | None = None,
    out_name: str = "out",
    ctx=None,
    extra_args: list[str] | None = None,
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
    if extra_klines_dir is not None:
        args += ["--extra-klines-dir", str(extra_klines_dir)]
    if extra_args:
        args += extra_args
    rc = cli_main(args, context_resolver=lambda: ctx)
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


# ---------------------------------------------------------------------------
# Frozen protocol and public CLI
# ---------------------------------------------------------------------------

def test_protocol_is_frozen_catalog_exact_and_fixed():
    assert PRESET.decision_tfs == (5, 15, 60)
    assert dict(PRESET.tf_tokens) == {5: "5m", 15: "15m", 60: "1h"}
    assert PRESET.horizons_minutes == (15, 30, 60)
    assert PRESET.flow_threshold == 0.25
    assert PRESET.continuation_displacement_atr == 0.5
    assert PRESET.min_trades_design == 60
    assert PRESET.min_trades_holdout == 30
    assert PRESET.old_benchmark_design_active_days == 120
    assert PRESET.old_benchmark_holdout_active_days == 90
    assert PRESET.context_key_continuation == "delta_accum_zscore_4h"
    assert PRESET.fade_context_method == "completed_4h_vwap"
    keys = set(required_keys())
    for tok in ("5m", "15m", "1h"):
        assert {
            f"atr_{tok}",
            f"delta_buy_volume_{tok}",
            f"delta_sell_volume_{tok}",
        } <= keys
    assert "delta_accum_zscore_4h" in keys
    assert "value_area_state_4h" not in keys
    assert not any(key.startswith("ohlcv_") for key in keys)
    with pytest.raises(FrozenInstanceError):
        PRESET.flow_threshold = 0.1  # type: ignore[misc]
    assert old_benchmark_met("design", 120) is True
    assert old_benchmark_met("design", 119) is False
    assert old_benchmark_met("holdout", 90) is True
    assert old_benchmark_met("holdout", 89) is False


def test_cli_positive_nested_attribution_and_fields(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = {
        "2026-01-01": [
            (_minute_ts("2026-01-01", 60), _continuation_values("5m", flow=0.5, zscore=1.0)),
            (_minute_ts("2026-01-01", 120), _continuation_values("5m", flow=0.0, zscore=1.0)),
            (_minute_ts("2026-01-01", 180), _continuation_values("5m", flow=0.5, zscore=-1.0)),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _fill_event(rows_klines, 60, entry_price=100.0, target_price=100.3, span=60)
    _fill_event(rows_klines, 120, entry_price=100.0, target_price=99.8, span=60)
    _fill_event(rows_klines, 180, entry_price=100.0, target_price=100.05, span=60)
    for event_minute in (60, 120, 180):
        _target_bar(rows_klines, event_minute, 5, open_price=100.0, close_price=101.0)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    base = _row(rows, mechanism="efficient_impact_continuation", layer="base_price",
                decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    flow = _row(rows, mechanism="efficient_impact_continuation", layer="plus_flow",
                decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    context = _row(rows, mechanism="efficient_impact_continuation", layer="plus_context",
                   decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    assert [base["raw_events"], flow["raw_events"], context["raw_events"]] == ["3", "2", "1"]
    assert [base["n_trades"], flow["n_trades"], context["n_trades"]] == ["3", "2", "1"]
    assert [float(base["mean_gross_bps"]), float(flow["mean_gross_bps"]), float(context["mean_gross_bps"])] == pytest.approx(
        [5.0, 17.5, 30.0]
    )
    assert base["prev_stage_n"] == "3"
    assert flow["prev_stage_n"] == "3"
    assert flow["rejected_n"] == "1"
    assert flow["missing_indicator_n"] == "0"
    assert float(flow["kept_minus_rejected_gross_bps"]) == pytest.approx(17.5 - (-20.0))
    assert context["prev_stage_n"] == "2"
    assert context["rejected_n"] == "1"
    assert context["missing_indicator_n"] == "0"
    assert float(context["kept_minus_rejected_gross_bps"]) == pytest.approx(30.0 - 5.0)
    assert context["qualified"] == "false"
    assert context["evidence_floor_met"] == "false"
    assert context["diagnostic_only"] == "true"
    assert context["old_benchmark_met"] == "false"
    assert context["old_benchmark_required_active_days"] == "120"
    assert context["uncertainty"] == "no_inference_single_active_day"
    assert context["decision_delay_mean_minutes"] == "0"
    assert context["entry_delay_mean_minutes"] == "0"
    holdout = _row(rows, mechanism="efficient_impact_continuation", layer="base_price",
                   decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="holdout")
    assert holdout["n_trades"] == "0"
    assert holdout["old_benchmark_required_active_days"] == "90"
    summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
    assert "code_hash: testhash" in summary
    assert "Research-only" in summary
    assert "Silantyev" in summary and "Cont" in summary
    assert "delta_buy_volume_5m" in summary and "delta_accum_zscore_4h" in summary
    assert "value_area_state_4h" not in summary
    assert "120 design active UTC days / 90 holdout active UTC days" in summary
    assert "not strategy approval" in summary.lower()
    capsys.readouterr()


def test_cli_fade_mechanism_vwap_context_attribution(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    day = "2026-01-01"
    events = [
        (_minute_ts(day, 250), 100.5, 100.2, 0.5, 100.0, 99.9),   # context above VWAP -> +10 short
        (_minute_ts(day, 310), 99.9, 99.8, 0.5, 100.0, 100.1),    # below VWAP -> -10 short
        (_minute_ts(day, 370), 100.5, 100.2, -0.5, 100.0, 100.3), # flow not absorbed -> -30 short
    ]
    days = {
        day: [],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    # Build snapshots explicitly from the event tuples.
    snaps = []
    rows_klines: dict[int, tuple] = {}
    _vwap_baseline(rows_klines, price=100.0, end_minute=240)
    for ts, open_p, close_p, flow, entry_p, target_p in events:
        minute = (ts - _day_start_ms(day)) // MINUTE_MS
        snaps.append((ts, _fade_values(flow=flow)))
        _target_bar(rows_klines, minute, 5, open_price=open_p, close_price=close_p)
        _fill_event(rows_klines, minute, entry_price=entry_p, target_price=target_p, span=15)
    days[day] = snaps
    _write_cache_days(cache, ctx, days)
    _write_klines(data / "btcusdt" / "klines_1m" / f"{day}.parquet", day, rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    base = _row(rows, mechanism="impact_failure_fade", layer="base_price",
                decision_tf_minutes="5", side="SHORT", horizon_minutes="15", window="design")
    flow = _row(rows, mechanism="impact_failure_fade", layer="plus_flow",
                decision_tf_minutes="5", side="SHORT", horizon_minutes="15", window="design")
    context = _row(rows, mechanism="impact_failure_fade", layer="plus_context",
                   decision_tf_minutes="5", side="SHORT", horizon_minutes="15", window="design")
    assert [base["raw_events"], flow["raw_events"], context["raw_events"]] == ["3", "2", "1"]
    assert [base["n_trades"], flow["n_trades"], context["n_trades"]] == ["3", "2", "1"]
    assert [float(base["mean_gross_bps"]), float(flow["mean_gross_bps"]), float(context["mean_gross_bps"])] == pytest.approx(
        [-10.0, 0.0, 10.0]
    )
    assert flow["prev_stage_n"] == "3" and flow["rejected_n"] == "1"
    assert context["prev_stage_n"] == "2" and context["rejected_n"] == "1"
    capsys.readouterr()


def test_cli_qualification_uncertainty_and_old_benchmark_day_floor(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days: dict[str, list[tuple[int, dict]]] = {}
    klines: dict[str, dict[int, tuple]] = {}

    def add_day(day: str, count: int):
        snaps = []
        rows: dict[int, tuple] = {}
        for i in range(count):
            minute = 10 + 20 * i  # 20m spacing avoids 4h-boundary delay overlap
            snaps.append((_minute_ts(day, minute), _continuation_values("5m")))
            _target_bar(rows, minute, 5, open_price=100.0, close_price=101.0)
            _fill_event(rows, minute, entry_price=100.0, target_price=100.1, span=15)
        days[day] = snaps
        klines[day] = rows

    add_day("2026-01-01", 30)
    add_day("2026-01-02", 30)
    add_day("2026-01-03", 15)
    add_day("2026-01-04", 15)
    _write_cache_days(cache, ctx, days)
    for day, rows in klines.items():
        _write_klines(data / "btcusdt" / "klines_1m" / f"{day}.parquet", day, rows)
    rc, out = _run(
        tmp_path, cache, data,
        design_from="2026-01-01", design_to="2026-01-02",
        holdout_from="2026-01-03", holdout_to="2026-01-04",
    )
    assert rc == 0
    rows = _rows(out)
    for window, n, days_active, required in (("design", 60, 2, "120"), ("holdout", 30, 2, "90")):
        for layer in ("base_price", "plus_flow", "plus_context"):
            row = _row(rows, mechanism="efficient_impact_continuation", layer=layer,
                       decision_tf_minutes="5", side="LONG", horizon_minutes="15", window=window)
            assert int(row["n_trades"]) == n
            assert int(row["unique_event_days"]) == days_active
            assert row["evidence_floor_met"] == "true"
            assert row["qualified"] == "true"
            assert row["diagnostic_only"] == "true"
            assert row["old_benchmark_required_active_days"] == required
            assert row["old_benchmark_met"] == "false"
            assert row["uncertainty"] == "day_block_bootstrap_95"
    summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
    assert "120 design active UTC days / 90 holdout active UTC days" in summary
    assert "design_calendar_days: 2" in summary
    assert "holdout_calendar_days: 2" in summary
    assert "old_benchmark_calendar_attainable" in summary
    capsys.readouterr()


# ---------------------------------------------------------------------------
# B1: target price aggregation and timing separation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("tf", "tok", "target_minute", "aligned_minute"),
    [(15, "15m", 15, 20), (60, "1h", 60, 65)],
)
def test_partial_registry_ohlc_mismatch_uses_closed_target_1m_bar(
    tmp_path, capsys, tf, tok, target_minute, aligned_minute
):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    # Registry OHLC at T+5 is the next bar's partial negative bar; closed
    # target bar [T-TF, T) in 1m is strongly positive.
    post = _continuation_values(tok, flow=0.5, zscore=1.0,
                                registry_open=101.5, registry_close=100.4)
    days = {
        "2026-01-01": [
            (_minute_ts("2026-01-01", target_minute), _default_values()),
            (_minute_ts("2026-01-01", aligned_minute), post),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, target_minute, tf, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, aligned_minute, entry_price=100.0, target_price=100.1, span=45)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    for layer in ("base_price", "plus_flow", "plus_context"):
        row = _row(rows, mechanism="efficient_impact_continuation", layer=layer,
                   decision_tf_minutes=str(tf), side="LONG", horizon_minutes="15", window="design")
        assert int(row["raw_events"]) == 1
        assert int(row["n_trades"]) == 1
        assert float(row["mean_gross_bps"]) == pytest.approx(10.0)
        assert float(row["decision_delay_mean_minutes"]) == 5.0
        assert float(row["entry_delay_mean_minutes"]) == 5.0
    capsys.readouterr()


def test_5m_target_bar_also_uses_1m_not_registry_ohlc(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    vals = _continuation_values("5m", flow=0.5, zscore=1.0,
                                registry_open=101.5, registry_close=100.4)
    days = {
        "2026-01-01": [(_minute_ts("2026-01-01", 10), vals)],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 10, 5, open_price=100.0, close_price=101.0)
    # Entry open at T=00:10 is 100 (not signal-bar close 101).
    _fill_event(rows_klines, 10, entry_price=100.0, target_price=100.1, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    row = _row(_rows(out), mechanism="efficient_impact_continuation", layer="plus_context",
               decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    assert int(row["n_trades"]) == 1
    assert float(row["mean_gross_bps"]) == pytest.approx(10.0)
    assert float(row["mean_mfe_bps"]) == pytest.approx(10.0)
    assert float(row["mean_mae_bps"]) == pytest.approx(0.0)
    assert float(row["decision_delay_mean_minutes"]) == 0.0
    capsys.readouterr()


def test_missing_aligned_snapshot_fails_closed_no_forward_fill(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = {
        "2026-01-01": [
            (_minute_ts("2026-01-01", 15), _default_values()),
            (_minute_ts("2026-01-01", 25), _continuation_values("15m")),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 15, 15, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 25, entry_price=100.0, target_price=100.1, span=45)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    row = _row(_rows(out), mechanism="efficient_impact_continuation", layer="base_price",
               decision_tf_minutes="15", side="LONG", horizon_minutes="15", window="design")
    assert row["raw_events"] == "0" and row["n_trades"] == "0"
    assert "missing_snapshots" in (out / "SUMMARY.md").read_text(encoding="utf-8")
    capsys.readouterr()


def test_delta_accum_zscore_4h_boundary_uses_t_plus_5_and_delays_entry(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    pre_decision = _continuation_values("5m", flow=0.5, zscore=-1.0)  # closed 5m target + PRE 4h z
    post_context = _default_values()
    post_context["delta_accum_zscore_4h"] = 1.0  # POST 4h boundary z-score
    days = {
        "2026-01-01": [
            (_minute_ts("2026-01-01", 240), pre_decision),
            (_minute_ts("2026-01-01", 245), post_context),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 240, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 245, entry_price=100.0, target_price=100.1, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    for layer in ("base_price", "plus_flow", "plus_context"):
        row = _row(rows, mechanism="efficient_impact_continuation", layer=layer,
                   decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
        assert int(row["n_trades"]) == 1
        assert float(row["mean_gross_bps"]) == pytest.approx(10.0)
        assert float(row["decision_delay_mean_minutes"]) == 5.0
        assert float(row["entry_delay_mean_minutes"]) == 5.0
    capsys.readouterr()


def test_missing_entry_minute_never_forwards_fill(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = {
        "2026-01-01": [(_minute_ts("2026-01-01", 10), _continuation_values("5m"))],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 10, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 11, entry_price=100.0, target_price=101.0, span=20)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    row = _row(_rows(out), mechanism="efficient_impact_continuation", layer="plus_context",
               decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    assert row["raw_events"] == "1" and row["n_trades"] == "0"
    assert row["skipped_missing_entry"] == "1"
    assert row["mean_gross_bps"] == ""
    assert row["prev_stage_n"] == "0"
    capsys.readouterr()


def test_missing_path_minute_fails_closed_per_horizon(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = {
        "2026-01-01": [(_minute_ts("2026-01-01", 10), _continuation_values("5m"))],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 10, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 10, entry_price=100.0, target_price=100.1, span=60)
    del rows_klines[25]
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    row15 = _row(rows, mechanism="efficient_impact_continuation", layer="plus_context",
                 decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    row30 = _row(rows, mechanism="efficient_impact_continuation", layer="plus_context",
                 decision_tf_minutes="5", side="LONG", horizon_minutes="30", window="design")
    row60 = _row(rows, mechanism="efficient_impact_continuation", layer="plus_context",
                 decision_tf_minutes="5", side="LONG", horizon_minutes="60", window="design")
    assert row15["n_trades"] == "1" and row15["skipped_missing_path"] == "0"
    assert row30["n_trades"] == "0" and row30["skipped_missing_path"] == "1"
    assert row60["n_trades"] == "0" and row60["skipped_missing_path"] == "1"
    capsys.readouterr()


# ---------------------------------------------------------------------------
# B3: same admitted cohort, nested filters, unknown distinct
# ---------------------------------------------------------------------------

def test_filter_does_not_reanchor_or_create_false_cohort_uplift(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = {
        "2026-01-01": [
            (_minute_ts("2026-01-01", 10), _continuation_values("5m", flow=0.0, zscore=1.0)),
            (_minute_ts("2026-01-01", 15), _continuation_values("5m", flow=0.5, zscore=1.0)),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    # T0 target [00:05,00:10) up; T0 entry 100 at 00:10, H=15 exit 99.8 at 00:24 (-20 bps).
    _target_bar(rows_klines, 10, 5, open_price=100.0, close_price=101.0)
    # T1 target [00:10,00:15) also up; T1 would be +100 bps but is inside T0's base hold.
    _target_bar(rows_klines, 15, 5, open_price=100.0, close_price=101.0)
    for minute in range(10, 25):
        rows_klines.setdefault(minute, (100.0, 100.1, 99.7, 99.8, 1.0))
    rows_klines[10] = (100.0, 101.1, 99.7, 99.8, 1.0)
    rows_klines[14] = (100.0, 101.1, 99.7, 101.0, 1.0)  # T1 target close
    rows_klines[15] = (101.0, 101.1, 100.9, 101.0, 1.0)
    for minute in range(15, 30):
        rows_klines[minute] = (101.0, 102.1, 100.9, 102.01, 1.0)
    rows_klines[24] = (101.0, 101.0, 99.7, 99.8, 1.0)  # T0 H=15 exit = -20 bps
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    base = _row(rows, mechanism="efficient_impact_continuation", layer="base_price",
                decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    flow = _row(rows, mechanism="efficient_impact_continuation", layer="plus_flow",
                decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    context = _row(rows, mechanism="efficient_impact_continuation", layer="plus_context",
                   decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    assert base["n_trades"] == "1"
    assert float(base["mean_gross_bps"]) == pytest.approx(-20.0)
    assert base["skipped_overlap"] == "1"
    assert flow["raw_events"] == "1"
    assert flow["prev_stage_n"] == "1"
    assert flow["n_trades"] == "0"
    assert flow["rejected_n"] == "1"
    assert flow["missing_indicator_n"] == "0"
    assert float(flow["rejected_mean_gross_bps"]) == pytest.approx(-20.0)
    assert flow["mean_gross_bps"] == ""
    assert context["prev_stage_n"] == "0" and context["n_trades"] == "0"
    capsys.readouterr()


def test_missing_filter_indicator_is_unknown_not_rejected(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    vals = _continuation_values("5m", flow=0.5, zscore=1.0)
    vals["delta_buy_volume_5m"] = 0.0
    vals["delta_sell_volume_5m"] = 0.0  # zero valid volume -> flow unknown
    days = {
        "2026-01-01": [
            (_minute_ts("2026-01-01", 10), vals),
            (_minute_ts("2026-01-01", 20), _default_values()),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 10, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 10, entry_price=100.0, target_price=100.1, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    flow = _row(rows, mechanism="efficient_impact_continuation", layer="plus_flow",
                decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    context = _row(rows, mechanism="efficient_impact_continuation", layer="plus_context",
                   decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    assert flow["prev_stage_n"] == "1"
    assert flow["n_trades"] == "0"
    assert flow["rejected_n"] == "0"
    assert flow["missing_indicator_n"] == "1"
    assert float(flow["missing_indicator_mean_gross_bps"]) == pytest.approx(10.0)
    assert flow["raw_events"] == "0"
    assert context["prev_stage_n"] == "0" and context["n_trades"] == "0"
    capsys.readouterr()


def test_context_missing_indicator_is_unknown_not_rejected(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    vals = _continuation_values("5m", flow=0.5, zscore=1.0)
    vals["delta_accum_zscore_4h"] = None
    days = {
        "2026-01-01": [
            (_minute_ts("2026-01-01", 10), vals),
            (_minute_ts("2026-01-01", 20), _default_values()),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 10, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 10, entry_price=100.0, target_price=100.1, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    flow = _row(rows, mechanism="efficient_impact_continuation", layer="plus_flow",
                decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    context = _row(rows, mechanism="efficient_impact_continuation", layer="plus_context",
                   decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    assert flow["n_trades"] == "1"
    assert context["prev_stage_n"] == "1"
    assert context["n_trades"] == "0"
    assert context["rejected_n"] == "0"
    assert context["missing_indicator_n"] == "1"
    assert float(context["missing_indicator_mean_gross_bps"]) == pytest.approx(10.0)
    capsys.readouterr()


# ---------------------------------------------------------------------------
# B4: holdout-only computed context survives exactly
# ---------------------------------------------------------------------------

def test_holdout_only_computed_vwap_context_survives(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    day_design, day_holdout = "2026-01-01", "2026-01-02"

    def build_day(day: str, vwap_price: float, open_p: float, close_p: float,
                  entry_p: float, target_p: float):
        snaps = [(_minute_ts(day, 250), _fade_values(flow=0.5))]
        rows: dict[int, tuple] = {}
        _vwap_baseline(rows, price=vwap_price, end_minute=240)
        _target_bar(rows, 250, 5, open_price=open_p, close_price=close_p)
        _fill_event(rows, 250, entry_price=entry_p, target_price=target_p, span=15)
        return snaps, rows

    # Design: target close 99.8 < VWAP 100 -> SHORT context NOT eligible.
    design_snaps, design_rows = build_day(day_design, 100.0, 99.9, 99.8, 100.0, 100.1)
    # Holdout: target close 100.2 > VWAP 100 -> context eligible ONLY in holdout.
    hold_snaps, hold_rows = build_day(day_holdout, 100.0, 100.5, 100.2, 100.0, 99.9)
    _write_cache_days(cache, ctx, {day_design: design_snaps, day_holdout: hold_snaps})
    _write_klines(data / "btcusdt" / "klines_1m" / f"{day_design}.parquet", day_design, design_rows)
    _write_klines(data / "btcusdt" / "klines_1m" / f"{day_holdout}.parquet", day_holdout, hold_rows)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    design_ctx = _row(rows, mechanism="impact_failure_fade", layer="plus_context",
                      decision_tf_minutes="5", side="SHORT", horizon_minutes="15", window="design")
    hold_base = _row(rows, mechanism="impact_failure_fade", layer="base_price",
                     decision_tf_minutes="5", side="SHORT", horizon_minutes="15", window="holdout")
    hold_flow = _row(rows, mechanism="impact_failure_fade", layer="plus_flow",
                     decision_tf_minutes="5", side="SHORT", horizon_minutes="15", window="holdout")
    hold_ctx = _row(rows, mechanism="impact_failure_fade", layer="plus_context",
                    decision_tf_minutes="5", side="SHORT", horizon_minutes="15", window="holdout")
    assert design_ctx["n_trades"] == "0"
    assert hold_base["n_trades"] == "1" and hold_flow["n_trades"] == "1"
    assert hold_ctx["n_trades"] == "1"
    assert float(hold_ctx["mean_gross_bps"]) == pytest.approx(10.0)
    assert "value_area_state_4h" not in (out / "SUMMARY.md").read_text(encoding="utf-8")
    capsys.readouterr()


# ---------------------------------------------------------------------------
# De-overlap, strict split, repeatability, external roots
# ---------------------------------------------------------------------------

def test_deoverlap_one_trade_per_horizon(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = {
        "2026-01-01": [
            (_minute_ts("2026-01-01", 60), _continuation_values("5m")),
            (_minute_ts("2026-01-01", 65), _continuation_values("5m")),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _fill_event(rows_klines, 60, entry_price=100.0, target_price=100.1, span=15)
    _fill_event(rows_klines, 65, entry_price=100.0, target_price=100.2, span=15)
    _target_bar(rows_klines, 60, 5, open_price=100.0, close_price=101.0)
    _target_bar(rows_klines, 65, 5, open_price=100.0, close_price=101.0)
    rows_klines[74] = (100.0, 100.1, 99.9, 100.1, 1.0)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    row = _row(_rows(out), mechanism="efficient_impact_continuation", layer="plus_context",
               decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    assert row["raw_events"] == "2"
    assert row["n_trades"] == "1"
    assert row["skipped_overlap"] == "1"
    assert float(row["mean_gross_bps"]) == pytest.approx(10.0)
    capsys.readouterr()


def test_split_straddling_returns_are_inadmissible(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = {
        "2026-01-01": [
            (_minute_ts("2026-01-01", 1425), _continuation_values("5m")),
            (_minute_ts("2026-01-01", 1435), _continuation_values("5m")),
        ],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _fill_event(rows_klines, 1425, entry_price=100.0, target_price=100.1, span=15)
    _target_bar(rows_klines, 1425, 5, open_price=100.0, close_price=101.0)
    _target_bar(rows_klines, 1435, 5, open_price=100.0, close_price=101.0)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    assert rc == 0
    rows = _rows(out)
    row15 = _row(rows, mechanism="efficient_impact_continuation", layer="plus_context",
                 decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    row60 = _row(rows, mechanism="efficient_impact_continuation", layer="plus_context",
                 decision_tf_minutes="5", side="LONG", horizon_minutes="60", window="design")
    assert row15["raw_events"] == "2"
    assert row15["n_trades"] == "1"
    assert row15["skipped_split_straddle"] == "1"
    assert float(row15["mean_gross_bps"]) == pytest.approx(10.0)
    assert row60["n_trades"] == "0"
    assert row60["skipped_split_straddle"] == "2"
    capsys.readouterr()


def test_repeatability_and_design_holdout_isolation(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = {
        "2026-01-01": [(_minute_ts("2026-01-01", 10), _continuation_values("5m"))],
        "2026-01-02": [(_minute_ts("2026-01-02", 10), _continuation_values("5m"))],
    }
    _write_cache_days(cache, ctx, days)
    for day, target in (("2026-01-01", 100.1), ("2026-01-02", 100.2)):
        rows: dict[int, tuple] = {}
        _target_bar(rows, 10, 5, open_price=100.0, close_price=101.0)
        _fill_event(rows, 10, entry_price=100.0, target_price=target, span=15)
        _write_klines(data / "btcusdt" / "klines_1m" / f"{day}.parquet", day, rows)
    rc1, out1 = _run(tmp_path, cache, data, out_name="out1")
    rc2, out2 = _run(tmp_path, cache, data, out_name="out2")
    assert rc1 == rc2 == 0
    assert (out1 / "rows.csv").read_bytes() == (out2 / "rows.csv").read_bytes()
    first_design = [r for r in _rows(out1) if r["window"] == "design"]
    rows_holdout: dict[int, tuple] = {}
    _target_bar(rows_holdout, 10, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_holdout, 10, entry_price=100.0, target_price=99.0, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-02.parquet", "2026-01-02", rows_holdout)
    days["2026-01-02"] = [(_minute_ts("2026-01-02", 10), _continuation_values("5m", zscore=-1.0))]
    _write_cache_days(cache, ctx, days)
    rc3, out3 = _run(tmp_path, cache, data, out_name="out3")
    assert rc3 == 0
    third_design = [r for r in _rows(out3) if r["window"] == "design"]
    assert third_design == first_design
    capsys.readouterr()


def test_cli_extra_klines_absolute_root_fills_only_missing_minutes(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    extra = tmp_path / "external_klines"
    days = {
        "2026-01-01": [(_minute_ts("2026-01-01", 10), _continuation_values("5m"))],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    primary_rows: dict[int, tuple] = {}
    _target_bar(primary_rows, 10, 5, open_price=100.0, close_price=101.0)
    _fill_event(primary_rows, 10, entry_price=100.0, target_price=100.1, span=10)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", primary_rows)
    extra_rows: dict[int, tuple] = {
        10: (200.0, 201.0, 200.0, 201.0, 1.0),
    }
    _fill_event(extra_rows, 20, entry_price=100.0, target_price=100.1, span=10)
    _write_klines(extra / "2026-01-01.parquet", "2026-01-01", extra_rows)
    rc, out = _run(tmp_path, cache, data, extra_klines_dir=extra)
    assert rc == 0
    row = _row(_rows(out), mechanism="efficient_impact_continuation", layer="plus_context",
               decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    assert row["n_trades"] == "1"
    assert float(row["mean_gross_bps"]) == pytest.approx(10.0)
    summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
    assert "extra_klines_dir:" in summary
    cov_line = next(
        line for line in summary.splitlines() if line.startswith("- klines_coverage_design:")
    )
    assert "extra_filled_minutes=10" in cov_line
    capsys.readouterr()


# ---------------------------------------------------------------------------
# B6: invalid explicit extra root fails closed; valid directory/missing day kept
# ---------------------------------------------------------------------------

def test_cli_invalid_or_non_directory_extra_root_exits_two_without_reports(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = {
        "2026-01-01": [(_minute_ts("2026-01-01", 10), _continuation_values("5m"))],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 10, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 10, entry_price=100.0, target_price=100.1, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    missing = tmp_path / "missing_extra"
    file_path = tmp_path / "not_a_dir"
    file_path.write_text("x", encoding="utf-8")
    for path in (missing, file_path):
        rc, out = _run(tmp_path, cache, data, extra_klines_dir=path, out_name=f"out_{path.name}")
        err = capsys.readouterr().err
        assert rc == 2
        assert f"flow_combinations: error: --extra-klines-dir is not an existing directory: {path}" in err
        assert not out.exists()


def test_cli_valid_extra_directory_missing_day_is_not_an_error(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    extra = tmp_path / "valid_extra_empty"
    extra.mkdir()
    days = {
        "2026-01-01": [(_minute_ts("2026-01-01", 10), _continuation_values("5m"))],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 10, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 11, entry_price=100.0, target_price=100.1, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data, extra_klines_dir=extra)
    assert rc == 0
    row = _row(_rows(out), mechanism="efficient_impact_continuation", layer="base_price",
               decision_tf_minutes="5", side="LONG", horizon_minutes="15", window="design")
    assert row["n_trades"] == "0" and row["skipped_missing_entry"] == "1"
    capsys.readouterr()


# ---------------------------------------------------------------------------
# Fail-closed CLI validation: missing key, hash mismatch, coverage
# ---------------------------------------------------------------------------

def _minimal_valid_days():
    return {
        "2026-01-01": [(_minute_ts("2026-01-01", 10), _continuation_values("5m"))],
        "2026-01-02": [(_minute_ts("2026-01-02", 5), _default_values())],
    }


def test_cli_missing_required_key_exits_two_without_output(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = _minimal_valid_days()
    for _, snaps in days.items():
        for _, vals in snaps:
            vals.pop("atr_1h", None)
    _write_cache_days(cache, ctx, days)
    rows_klines: dict[int, tuple] = {}
    _target_bar(rows_klines, 10, 5, open_price=100.0, close_price=101.0)
    _fill_event(rows_klines, 10, span=15)
    _write_klines(data / "btcusdt" / "klines_1m" / "2026-01-01.parquet", "2026-01-01", rows_klines)
    rc, out = _run(tmp_path, cache, data)
    err = capsys.readouterr().err
    assert rc == 2
    assert "missing required key" in err and "atr_1h" in err
    assert not out.exists()


def test_cli_hash_mismatch_exits_two_without_output(tmp_path, capsys):
    writer_ctx = _fake_context(code_hash="testhash")
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    _write_cache_days(cache, writer_ctx, _minimal_valid_days())
    rc, out = _run(tmp_path, cache, data, ctx=_fake_context(code_hash="otherhash"))
    err = capsys.readouterr().err
    assert rc == 2
    assert "no cache coverage" in err
    assert "otherhash" in err
    assert not out.exists()


def test_cli_missing_cache_day_coverage_exits_two_without_output(tmp_path, capsys):
    ctx = _fake_context()
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    days = {"2026-01-01": _minimal_valid_days()["2026-01-01"]}
    _write_cache_days(cache, ctx, days)
    rc, out = _run(
        tmp_path, cache, data,
        design_from="2026-01-01", design_to="2026-01-02",
        holdout_from="2026-01-03", holdout_to="2026-01-03",
    )
    err = capsys.readouterr().err
    assert rc == 2
    assert "uncovered_dates" in err and "2026-01-02" in err
    assert not out.exists()
