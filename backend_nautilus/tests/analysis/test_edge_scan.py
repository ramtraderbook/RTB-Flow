"""Tests for the edge-scan research CLI and pure analysis helpers (ODD T1)."""
from __future__ import annotations

import csv
import math
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from backend_nautilus.analysis.edge_scan import (
    Bar,
    Condition,
    ScanConfig,
    SurvivorEvidence,
    baseline_mean_net_bps,
    benjamini_hochberg,
    block_bootstrap_mean_ci,
    build_conditions,
    build_key_regime_assignment,
    build_trend_regime_assignment,
    cli_main,
    compute_trailing_return_bps,
    fill_missing_ohlc_from_klines,
    is_survivor,
    load_bars_from_cache,
    render_csv,
    render_summary,
    run_scan_from_bars,
    run_scan_from_columns,
    stream_compact_bars,
    wilson_interval,
)
from backend_nautilus.analysis.edge_scan.columns import columnar_from_bars


def test_session_utc_close_time_boundaries():
    from backend_nautilus.analysis.edge_scan.regimes import build_session_regime_assignment
    base = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    minutes = [0, 479, 480, 779, 780, 1259, 1260, 1439]
    bars = [Bar(base + m * 60000, "2026-01-01", 100., 101., 99., {}) for m in minutes]
    result = build_session_regime_assignment(columnar_from_bars(bars))
    assert result.labels.tolist() == ["ASIA", "ASIA", "EUROPE", "EUROPE", "US", "US", "LATE", "LATE"]


def test_session_cli_outputs_regime_rows(tmp_path, capsys, monkeypatch):
    import backend_nautilus.analysis.edge_scan.safety as safety
    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 40 * 1024**3)
    cache = tmp_path / "cache"
    ctx = _fake_context()
    _write_cache_days(cache, ctx, _synthetic_cache_days())
    out = tmp_path / "out"
    rc = cli_main([
        "--design-from", "2026-01-01", "--design-to", "2026-01-02",
        "--holdout-from", "2026-01-03", "--holdout-to", "2026-01-04",
        "--horizons", "3", "--min-n", "3", "--bootstrap-resamples", "100",
        "--regime", "session", "--cache-dir", str(cache), "--out", str(out),
    ], context_resolver=lambda: ctx)
    assert rc == 0
    rows = list(csv.DictReader((out / "conditions.csv").read_text(encoding="utf-8").splitlines()))
    assert rows and {row["regime"] for row in rows} == {"ASIA"}
    summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
    assert "regime_mode: session" in summary and "| ASIA |" in summary
    assert "regime_lookback_days" not in summary
    capsys.readouterr()


def test_low_ram_aborts_before_output(tmp_path, capsys, monkeypatch):
    import backend_nautilus.analysis.edge_scan.safety as safety

    monkeypatch.setattr(safety, "available_ram_bytes", lambda: 10 * 1024**3)
    out = tmp_path / "out"
    rc = cli_main([
        "--design-from", "2026-01-01", "--design-to", "2026-01-01",
        "--holdout-from", "2026-01-02", "--holdout-to", "2026-01-02",
        "--min-free-ram-gb", "15", "--out", str(out),
    ], context_resolver=_fake_context)
    captured = capsys.readouterr()
    assert rc == 3
    assert "available" in captured.err.lower() and "15" in captured.err
    assert not out.exists()


def test_low_ram_during_loading_aborts_without_csv(tmp_path, capsys, monkeypatch):
    import backend_nautilus.analysis.edge_scan.safety as safety
    import backend_nautilus.analysis.edge_scan.source as source
    cache_dir = tmp_path / "cache"
    ctx = _fake_context()
    _write_cache_days(cache_dir, ctx, _synthetic_cache_days())
    memory = [40 * 1024**3]
    monkeypatch.setattr(safety, "available_ram_bytes", lambda: memory[0])
    original = source._load_day_strict

    def load_then_drop(storage, key):
        day = original(storage, key)
        memory[0] = 10 * 1024**3
        return day

    monkeypatch.setattr(source, "_load_day_strict", load_then_drop)
    out = tmp_path / "out"
    rc = cli_main([
        "--design-from", "2026-01-01", "--design-to", "2026-01-02",
        "--holdout-from", "2026-01-03", "--holdout-to", "2026-01-04",
        "--cache-dir", str(cache_dir), "--out", str(out),
    ], context_resolver=lambda: ctx)
    assert rc == 3
    assert "available system RAM" in capsys.readouterr().err
    assert not out.exists()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[3]


def _ts(year: int, month: int, day: int, i: int) -> int:
    base = datetime(year, month, day, 0, 5, tzinfo=timezone.utc)
    return int((base + timedelta(minutes=5 * i)).timestamp() * 1000)


def _bar(ts: int, day: str, close: float, high: float, low: float, **values) -> Bar:
    return Bar(
        timestamp_ms=ts,
        day=day,
        close=close,
        high=high,
        low=low,
        values=dict(values),
    )


def _values_for_cache(close: float, high: float, low: float, **extra) -> dict:
    vals = {
        "ohlcv_5m_close": close,
        "ohlcv_5m_high": high,
        "ohlcv_5m_low": low,
        "ohlcv_5m_open": close,
    }
    vals.update(extra)
    return vals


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


def _synthetic_cache_days():
    day_specs = {
        "2026-01-01": (1, 2),
        "2026-01-02": (3, 4),
        "2026-01-03": (5, 6),
        "2026-01-04": (7, 8),
    }
    days: dict[str, list[tuple[int, dict]]] = {}
    for day, (kind, _) in day_specs.items():
        y, m, d = (int(p) for p in day.split("-"))
        snaps = []
        price = 100.0 + kind
        for i in range(24):
            close = price * (1.0 + 0.001 * (i + kind))
            high = close * 1.001
            low = close * 0.999
            x = float(i + kind * 10)
            flag = bool(i % 2 == 0)
            label = "A" if i < 12 else "B"
            vals = _values_for_cache(
                close,
                high,
                low,
                synthetic_x=x,
                synthetic_flag=flag,
                synthetic_label=label,
            )
            snaps.append((_ts(y, m, d, i), vals))
        days[day] = snaps
    return days


# ---------------------------------------------------------------------------
# S3: conditions
# ---------------------------------------------------------------------------

def test_condition_building_exclusions_quantiles_and_categorical():
    day = "2026-01-01"
    vals = []
    for i in range(10):
        vals.append(
            {
                "numeric_key": float(i + 1),
                "flag_key": bool(i % 2 == 0),
                "str_key": "A" if i < 6 else "B",
                "rare_str": "X" if i == 0 else "Y",
                "const_key": 5.0,
                "mostly_missing": 1.0 if i == 0 else None,
                "oi_value": float(i + 1),
                "liq_value": float(i + 1),
                "net_ls_ratio": float(i + 1),
                "container_key": [1, 2],
            }
        )
    bars = [
        _bar(_ts(2026, 1, 1, i), day, 100.0, 101.0, 99.0, **vals[i])
        for i in range(10)
    ]

    conditions = build_conditions(bars, min_n=3)
    keys = {c.key for c in conditions}
    assert "numeric_key" in keys
    assert "flag_key" in keys
    assert "str_key" in keys
    assert "const_key" not in keys
    assert "mostly_missing" not in keys
    assert "oi_value" not in keys
    assert "liq_value" not in keys
    assert "net_ls_ratio" not in keys
    assert "container_key" not in keys

    numeric = [c for c in conditions if c.key == "numeric_key"]
    assert [(c.op, c.threshold) for c in numeric] == [
        ("<=", pytest.approx(float(np.quantile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.10)))),
        ("<=", pytest.approx(float(np.quantile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.20)))),
        (">=", pytest.approx(float(np.quantile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.80)))),
        (">=", pytest.approx(float(np.quantile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.90)))),
    ]
    # boolean + categorical value conditions
    flag_vals = sorted([c.threshold for c in conditions if c.key == "flag_key"])
    assert flag_vals == [False, True]
    str_vals = sorted([c.threshold for c in conditions if c.key == "str_key"])
    assert str_vals == ["A", "B"]
    # rare_str's "Y" occurs 9 >= min_n, "X" only 1 < min_n -> only Y survives
    rare_conds = [c for c in conditions if c.key == "rare_str"]
    assert [c.threshold for c in rare_conds] == ["Y"]


def test_thresholds_frozen_to_design_window():
    design_day = "2026-01-01"
    holdout_day = "2026-01-02"
    design = [
        _bar(_ts(2026, 1, 1, i), design_day, 100.0, 101.0, 99.0, x=float(i + 1))
        for i in range(10)
    ]
    conds = build_conditions(design, min_n=1)
    q80 = [c for c in conds if c.key == "x" and c.op == ">="][0]
    assert q80.threshold == pytest.approx(8.2)

    # Holdout values all far above the frozen design threshold. If thresholds
    # were recomputed on holdout, only the top ~20% would match; frozen q80
    # matches every holdout bar.
    holdout = [
        _bar(_ts(2026, 1, 2, i), holdout_day, 100.0, 101.0, 99.0, x=float(100 + i))
        for i in range(10)
    ]
    cfg = ScanConfig(
        design_from=design_day,
        design_to=design_day,
        holdout_from=holdout_day,
        holdout_to=holdout_day,
        horizons=(1,),
        cost_bps=0.0,
        min_n=1,
        bootstrap_resamples=50,
    )
    res = run_scan_from_bars(design, holdout, cfg, conditions=[q80])
    row = res.rows[0]
    # 10 holdout bars all fire; H=1 de-overlap accepts all of them. The last
    # bar has no forward bar but the earlier 9 do.
    assert row.holdout_n >= 8
    # Explicitly confirm the threshold in the output is the design threshold.
    assert row.threshold == pytest.approx(8.2)


# ---------------------------------------------------------------------------
# S4: outcomes, costs, de-overlap, MFE/MAE
# ---------------------------------------------------------------------------

def test_deoverlap_events_after_h_bars():
    day = "2026-01-01"
    bars = []
    for i in range(26):
        x = 10.0 if 2 <= i <= 22 else 0.0
        close = 100.0 + i
        bars.append(
            _bar(_ts(2026, 1, 1, i), day, close, close + 1.0, close - 1.0, x=x)
        )
    cond = Condition(key="x", kind="numeric", op=">=", threshold=5.0)
    cfg = ScanConfig(
        design_from=day,
        design_to=day,
        holdout_from="2026-01-02",
        holdout_to="2026-01-02",
        horizons=(3,),
        cost_bps=0.0,
        min_n=1,
        bootstrap_resamples=50,
    )
    res = run_scan_from_bars(bars, [], cfg, conditions=[cond])
    row = res.rows[0]
    # Signals at 2,3,...,22 with H=3 -> selected at 2,5,8,11,14,17,20 = 7
    # (signal 23 would be needed for 8th; 22 has forward bar 25 which exists,
    #  but 22 < 20+3 = 23 so it is suppressed).
    assert row.design_n == 7


def test_net_cost_mfe_mae_long_short():
    day = "2026-01-01"
    bars = []
    # Entry bar at index 0 close 100. Next 3 bars: high max 108, low min 95,
    # exit close 105. H=3.
    specs = [
        (100.0, 100.0, 100.0),
        (101.0, 102.0, 99.0),
        (102.0, 108.0, 100.0),
        (105.0, 106.0, 95.0),
    ]
    for i, (close, high, low) in enumerate(specs):
        bars.append(
            _bar(
                _ts(2026, 1, 1, i),
                day,
                close,
                high,
                low,
                x=10.0 if i == 0 else 0.0,
            )
        )
    cond = Condition(key="x", kind="numeric", op=">=", threshold=5.0)
    cfg = ScanConfig(
        design_from=day,
        design_to=day,
        holdout_from="2026-01-02",
        holdout_to="2026-01-02",
        horizons=(3,),
        cost_bps=13.0,
        min_n=1,
        bootstrap_resamples=50,
    )
    res = run_scan_from_bars(bars, [], cfg, conditions=[cond])
    rows = {r.side: r for r in res.rows}
    long_row = rows["LONG"]
    short_row = rows["SHORT"]
    assert long_row.design_mean_gross_bps == pytest.approx(500.0)
    assert long_row.design_mean_net_bps == pytest.approx(487.0)
    assert long_row.design_mfe_bps == pytest.approx(800.0)
    assert long_row.design_mae_bps == pytest.approx(-500.0)
    assert short_row.design_mean_gross_bps == pytest.approx(-500.0)
    assert short_row.design_mean_net_bps == pytest.approx(-513.0)
    assert short_row.design_mfe_bps == pytest.approx(500.0)
    assert short_row.design_mae_bps == pytest.approx(-800.0)


# ---------------------------------------------------------------------------
# S5: statistics
# ---------------------------------------------------------------------------

def test_wilson_interval_known_values():
    from statistics import NormalDist

    k, n = 8, 10
    z = NormalDist().inv_cdf(0.975)
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    margin = (z / denom) * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    expected = (max(0.0, center - margin), min(1.0, center + margin))
    low, high = wilson_interval(k, n)
    assert low == pytest.approx(expected[0], rel=1e-9, abs=1e-12)
    assert high == pytest.approx(expected[1], rel=1e-9, abs=1e-12)
    assert low <= p <= high


def test_benjamini_hochberg_known_values():
    q = benjamini_hochberg([0.001, 0.01, 0.04, 0.2], q=0.05)
    assert q == pytest.approx([0.004, 0.02, 0.05333333333333334, 0.2])
    assert [v <= 0.05 for v in q] == [True, True, False, False]


def test_block_bootstrap_mean_ci_deterministic_and_over_days():
    by_day = {"2026-01-01": [1.0, 2.0, 3.0], "2026-01-02": [4.0, 5.0], "2026-01-03": [9.0]}
    r1 = block_bootstrap_mean_ci(by_day, resamples=200, seed=7)
    r2 = block_bootstrap_mean_ci(
        {"2026-01-03": [9.0], "2026-01-01": [1.0, 2.0, 3.0], "2026-01-02": [4.0, 5.0]},
        resamples=200,
        seed=7,
    )
    assert (r1.low, r1.high, r1.se) == pytest.approx((r2.low, r2.high, r2.se))
    assert r1.low <= r1.high
    assert r1.low >= 1.0 and r1.high <= 9.0


def test_baseline_and_lift_columns():
    day = "2026-01-01"
    bars = []
    closes = [100, 101, 102, 103, 105, 106]
    for i, close in enumerate(closes):
        bars.append(
            _bar(
                _ts(2026, 1, 1, i),
                day,
                float(close),
                float(close),
                float(close),
                x=10.0 if i == 0 else 0.0,
            )
        )
    cond = Condition(key="x", kind="numeric", op=">=", threshold=5.0)
    cfg = ScanConfig(
        design_from=day,
        design_to=day,
        holdout_from="2026-01-02",
        holdout_to="2026-01-02",
        horizons=(1,),
        cost_bps=13.0,
        min_n=1,
        bootstrap_resamples=50,
    )
    res = run_scan_from_bars(bars, [], cfg, conditions=[cond])
    long_row = [r for r in res.rows if r.side == "LONG"][0]
    # Baseline all bars with H=1: (101/100-1), (102/101-1), ... = 5 returns
    baseline = np.mean(
        [(closes[i + 1] / closes[i] - 1.0) * 10000.0 - 13.0 for i in range(len(closes) - 1)]
    )
    assert long_row.design_baseline_mean_net_bps == pytest.approx(float(baseline))
    assert long_row.design_lift_bps == pytest.approx(
        long_row.design_mean_net_bps - long_row.design_baseline_mean_net_bps
    )
    # Public helper agrees with the row baseline
    public_baseline = baseline_mean_net_bps(
        bars, horizon=1, side="LONG", window_from=day, window_to=day, cost_bps=13.0
    )
    assert public_baseline == pytest.approx(float(baseline))


# ---------------------------------------------------------------------------
# S6: survivor rule and ranking
# ---------------------------------------------------------------------------

def test_survivor_rule_clauses():
    base = SurvivorEvidence(
        design_bh_significant=True,
        design_mean_net_bps=5.0,
        design_ci_mean_low=1.0,
        design_lift_bps=2.0,
        holdout_n=30,
        holdout_mean_net_bps=3.0,
        holdout_lift_bps=1.0,
    )
    assert is_survivor(base, min_n=60) is True

    def replace(**kw):
        d = dict(base.__dict__)
        d.update(kw)
        return SurvivorEvidence(**d)

    assert is_survivor(replace(design_bh_significant=False), min_n=60) is False
    assert is_survivor(replace(design_mean_net_bps=0.0), min_n=60) is False
    assert is_survivor(replace(design_ci_mean_low=0.0), min_n=60) is False
    assert is_survivor(replace(holdout_n=29), min_n=60) is False
    assert is_survivor(replace(holdout_mean_net_bps=0.0), min_n=60) is False
    assert is_survivor(replace(holdout_lift_bps=-1.0), min_n=60) is False
    assert is_survivor(replace(holdout_lift_bps=0.0), min_n=60) is False
    assert is_survivor(replace(holdout_mean_net_bps=None), min_n=60) is False


def _two_day_return_series(day: str, start_kind: int, price0: float = 100.0):
    """41 bars/day: x pattern yields H=1 outcomes 1bps/10bps/50bps."""
    y, m, d = (int(p) for p in day.split("-"))
    posts = []
    prev_close = price0
    for i in range(41):
        if i < 20:
            x, ret = 1.0, 0.0001
        elif i < 30:
            x, ret = 6.0, 0.0010
        elif i < 40:
            x, ret = 9.0, 0.0050
        else:
            x, ret = 0.0, 0.0
        close = prev_close * (1.0 + ret)
        posts.append((i, close, x))
        prev_close = close
    bars = []
    for i, close, x in posts:
        bars.append(
            _bar(
                _ts(y, m, d, i),
                day,
                close,
                close * 1.0005,
                close * 0.9995,
                x=x,
                tag=start_kind,
            )
        )
    return bars


def test_holdout_survivors_ranked_by_holdout_mean_net():
    design_bars = (
        _two_day_return_series("2026-01-01", 1)
        + _two_day_return_series("2026-01-02", 2)
    )
    holdout_bars = (
        _two_day_return_series("2026-01-03", 3)
        + _two_day_return_series("2026-01-04", 4)
    )
    cond_a = Condition(key="x", kind="numeric", op=">=", threshold=5.0)
    cond_b = Condition(key="x", kind="numeric", op=">=", threshold=8.0)
    cfg = ScanConfig(
        design_from="2026-01-01",
        design_to="2026-01-02",
        holdout_from="2026-01-03",
        holdout_to="2026-01-04",
        horizons=(1,),
        cost_bps=0.0,
        min_n=10,
        bootstrap_resamples=100,
    )
    res = run_scan_from_bars(
        design_bars, holdout_bars, cfg, conditions=[cond_a, cond_b]
    )
    long_rows = {r.threshold: r for r in res.rows if r.side == "LONG"}
    row_a = long_rows[5.0]
    row_b = long_rows[8.0]
    assert row_a.survivor is True
    assert row_b.survivor is True
    assert row_b.holdout_mean_net_bps > row_a.holdout_mean_net_bps
    assert row_b.holdout_rank == 1
    assert row_a.holdout_rank == 2


# ---------------------------------------------------------------------------
# S7/S2/S8: rendering, cache read-only, CLI refusal and help
# ---------------------------------------------------------------------------

def test_render_csv_is_byte_deterministic():
    day = "2026-01-01"
    bars = [
        _bar(_ts(2026, 1, 1, i), day, 100.0 + i, 101.0 + i, 99.0 + i, x=float(i))
        for i in range(8)
    ]
    cond = Condition(key="x", kind="numeric", op=">=", threshold=3.0)
    cfg = ScanConfig(
        design_from=day,
        design_to=day,
        holdout_from="2026-01-02",
        holdout_to="2026-01-02",
        horizons=(1,),
        cost_bps=13.0,
        min_n=1,
        bootstrap_resamples=50,
    )
    r1 = run_scan_from_bars(bars, [], cfg, conditions=[cond])
    r2 = run_scan_from_bars(bars, [], cfg, conditions=[cond])
    c1 = render_csv(r1.rows)
    c2 = render_csv(r2.rows)
    assert c1 == c2
    header = c1.splitlines()[0].split(",")
    assert "design_n" in header and "holdout_mean_net_bps" in header
    assert "survivor" in header and "holdout_rank" in header


def test_stream_compact_bars_drops_containers_and_excluded_families(tmp_path):
    cache_dir = tmp_path / "cache"
    ctx = _fake_context()
    days = {}
    for day, base in (("2026-01-01", 1), ("2026-01-02", 2)):
        y, m, d = (int(p) for p in day.split("-"))
        snaps = []
        for i in range(6):
            vals = _values_for_cache(
                100.0 + i,
                101.0 + i,
                99.0 + i,
                numeric_key=float(i + base),
                precise_key=i + 0.1,
                flag_key=bool(i % 2 == 0),
                str_key="A" if i < 3 else "B",
                container_key=[1, 2],
                oi_value=float(i),
                liq_value=float(i),
                net_ls_ratio=float(i),
            )
            snaps.append((_ts(y, m, d, i), vals))
        days[day] = snaps
    _write_cache_days(cache_dir, ctx, days)

    columns, design_cov, holdout_cov = stream_compact_bars(
        ctx,
        design_from="2026-01-01",
        design_to="2026-01-01",
        holdout_from="2026-01-02",
        holdout_to="2026-01-02",
        cache_dir=cache_dir,
    )
    assert design_cov.covered_count == 1
    assert holdout_cov.covered_count == 1
    assert len(columns) == 12
    assert columns.numeric["numeric_key"].dtype == np.float32
    assert columns.numeric["precise_key"].dtype == np.float64
    assert columns.numeric["precise_key"][0] == 0.1
    assert columns.boolean["flag_key"].dtype == np.int8
    codes, categories = columns.categorical["str_key"]
    assert codes.dtype == np.int32
    assert categories == ("A", "B")
    for dropped in ("container_key", "oi_value", "liq_value", "net_ls_ratio"):
        assert dropped not in columns.key_kinds


def test_stream_keeps_key_with_all_missing_design_day(tmp_path):
    from backend_nautilus.analysis.edge_scan.columns import build_conditions_from_columns

    cache_dir = tmp_path / "cache"
    ctx = _fake_context()
    days = {}
    for day, missing in (("2026-01-01", False), ("2026-01-02", True)):
        y, m, d = (int(p) for p in day.split("-"))
        snaps = []
        for i in range(6):
            vals = _values_for_cache(
                100.0 + i,
                101.0 + i,
                99.0 + i,
                daily_key=None if missing else float(i + 1),
            )
            snaps.append((_ts(y, m, d, i), vals))
        days[day] = snaps
    _write_cache_days(cache_dir, ctx, days)
    columns, _, _ = stream_compact_bars(
        ctx,
        design_from="2026-01-01",
        design_to="2026-01-02",
        holdout_from="2026-01-02",
        holdout_to="2026-01-02",
        cache_dir=cache_dir,
    )
    assert "daily_key" in columns.key_kinds
    conditions = build_conditions_from_columns(
        columns, design_from="2026-01-01", design_to="2026-01-02", min_n=1
    )
    assert any(c.key == "daily_key" for c in conditions)


def test_streamed_path_matches_in_memory_csv(tmp_path):
    cache_dir = tmp_path / "cache"
    ctx = _fake_context()
    days = _synthetic_cache_days()
    _write_cache_days(cache_dir, ctx, days)
    cfg = ScanConfig(
        design_from="2026-01-01",
        design_to="2026-01-02",
        holdout_from="2026-01-03",
        holdout_to="2026-01-04",
        horizons=(3,),
        cost_bps=13.0,
        min_n=3,
        bootstrap_resamples=100,
    )

    bars = load_bars_from_cache(ctx, dates=sorted(days), cache_dir=cache_dir)
    in_memory = run_scan_from_bars(bars, [], cfg)
    columns, design_cov, holdout_cov = stream_compact_bars(
        ctx,
        design_from=cfg.design_from,
        design_to=cfg.design_to,
        holdout_from=cfg.holdout_from,
        holdout_to=cfg.holdout_to,
        cache_dir=cache_dir,
    )
    assert design_cov.covered_count == 2 and holdout_cov.covered_count == 2
    streamed = run_scan_from_columns(columns, cfg)
    expected_csv = render_csv(in_memory.rows)
    assert render_csv(streamed.rows) == expected_csv

    out = tmp_path / "cli_out"
    rc = cli_main(
        [
            "--design-from", cfg.design_from,
            "--design-to", cfg.design_to,
            "--holdout-from", cfg.holdout_from,
            "--holdout-to", cfg.holdout_to,
            "--horizons", "3",
            "--cost-bps", "13",
            "--min-n", "3",
            "--bootstrap-resamples", "100",
            "--cache-dir", str(cache_dir),
            "--out", str(out),
        ],
        context_resolver=lambda: ctx,
    )
    assert rc == 0
    assert (out / "conditions.csv").read_text(encoding="utf-8") == expected_csv


def test_cli_hard_errors_on_covered_day_load_exception(tmp_path, capsys, monkeypatch):
    from backend_nautilus.backtest.cache import CacheStorage

    cache_dir = tmp_path / "cache"
    ctx = _fake_context()
    _write_cache_days(cache_dir, ctx, _synthetic_cache_days())
    real_load_strict = CacheStorage.load_strict

    def boom(self, key):
        if key.date == "2026-01-02":
            raise MemoryError("simulated out-of-memory")
        return real_load_strict(self, key)

    monkeypatch.setattr(CacheStorage, "load_strict", boom)
    rc = cli_main(
        [
            "--design-from", "2026-01-01",
            "--design-to", "2026-01-02",
            "--holdout-from", "2026-01-03",
            "--holdout-to", "2026-01-04",
            "--horizons", "3",
            "--min-n", "3",
            "--cache-dir", str(cache_dir),
            "--out", str(tmp_path / "out"),
        ],
        context_resolver=lambda: ctx,
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert "MemoryError while loading 2026-01-02" in captured.err
    assert "no cache coverage" not in captured.err.lower()
    assert "corrupt" not in captured.err.lower()


def test_cli_synthetic_cache_success_readonly_and_byte_identical(tmp_path, capsys):
    cache_dir = tmp_path / "cache"
    ctx = _fake_context()
    _write_cache_days(cache_dir, ctx, _synthetic_cache_days())
    before_files = sorted(p.name for p in cache_dir.glob("*"))
    before_bytes = {p.name: p.read_bytes() for p in cache_dir.glob("*")}

    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"
    base_args = [
        "--design-from", "2026-01-01",
        "--design-to", "2026-01-02",
        "--holdout-from", "2026-01-03",
        "--holdout-to", "2026-01-04",
        "--horizons", "3",
        "--cost-bps", "13",
        "--min-n", "3",
        "--bootstrap-resamples", "100",
        "--cache-dir", str(cache_dir),
    ]
    rc1 = cli_main(base_args + ["--out", str(out1)], context_resolver=lambda: ctx)
    cap1 = capsys.readouterr()
    rc2 = cli_main(base_args + ["--out", str(out2)], context_resolver=lambda: ctx)
    capsys.readouterr()
    assert rc1 == 0 and rc2 == 0
    assert "code_hash: testhash" in cap1.out
    assert "covered" in cap1.out

    csv1 = out1 / "conditions.csv"
    csv2 = out2 / "conditions.csv"
    md1 = out1 / "SUMMARY.md"
    assert csv1.exists() and csv2.exists() and md1.exists()
    assert csv1.read_bytes() == csv2.read_bytes()
    assert md1.read_bytes() == (out2 / "SUMMARY.md").read_bytes()

    rows = list(csv.DictReader(csv1.read_text(encoding="utf-8").splitlines()))
    assert len(rows) > 0
    assert any(r["key"].startswith("synthetic_") for r in rows)
    assert [r["key"] for r in rows] == sorted(r["key"] for r in rows)
    for r in rows:
        assert r["side"] in ("LONG", "SHORT")
        assert int(r["design_n"]) >= 3
        float(r["design_mean_net_bps"])
        float(r["design_q_value"])
        assert r["survivor"] in ("true", "false")

    summary = md1.read_text(encoding="utf-8")
    for needle in ("testhash", "family_size", "bh_q", "2026-01-01", "coverage", "SURVIVOR"):
        assert needle in summary

    # read-only guarantee: cache files untouched
    assert sorted(p.name for p in cache_dir.glob("*")) == before_files
    assert {p.name: p.read_bytes() for p in cache_dir.glob("*")} == before_bytes


def test_cli_refuses_uncovered_dates_exit_2(tmp_path, capsys):
    cache_dir = tmp_path / "cache"
    ctx = _fake_context()
    days = _synthetic_cache_days()
    only_one = {"2026-01-01": days["2026-01-01"]}
    _write_cache_days(cache_dir, ctx, only_one)
    before = {p.name: p.read_bytes() for p in cache_dir.glob("*")}

    out = tmp_path / "out"
    rc = cli_main(
        [
            "--design-from", "2026-01-01",
            "--design-to", "2026-01-02",
            "--holdout-from", "2026-01-03",
            "--holdout-to", "2026-01-04",
            "--cache-dir", str(cache_dir),
            "--out", str(out),
        ],
        context_resolver=lambda: ctx,
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert "no cache coverage" in captured.err.lower()
    assert "testhash" in captured.err
    assert "2026-01-02" in captured.err
    assert {p.name: p.read_bytes() for p in cache_dir.glob("*")} == before
    assert not out.exists()

    # Non-existent cache dir must not be created by the read-only check.
    missing_dir = tmp_path / "missing_cache"
    rc2 = cli_main(
        [
            "--design-from", "2026-01-01",
            "--design-to", "2026-01-01",
            "--holdout-from", "2026-01-02",
            "--holdout-to", "2026-01-02",
            "--cache-dir", str(missing_dir),
            "--out", str(tmp_path / "out2"),
        ],
        context_resolver=lambda: ctx,
    )
    captured2 = capsys.readouterr()
    assert rc2 == 2
    assert "no cache coverage" in captured2.err.lower()
    assert not missing_dir.exists()


def test_cli_help_documents_everything():
    proc = subprocess.run(
        [sys.executable, "scripts/research/edge_scan.py", "--help"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    for flag in (
        "--design-from",
        "--design-to",
        "--holdout-from",
        "--holdout-to",
        "--horizons",
        "--cost-bps",
        "--min-n",
        "--out",
        "--native-engine",
        "--cache-dir",
        "--regime",
        "--regime-key",
        "--regime-lookback-days",
    ):
        assert flag in proc.stdout


def _contiguous_trend_bars(n: int = 600):
    base = int(datetime(2026, 1, 1, 0, 5, tzinfo=timezone.utc).timestamp() * 1000)
    closes = np.array(
        [100.0 + 0.03 * i + 0.7 * math.sin(i / 7.0) for i in range(n)],
        dtype=np.float64,
    )
    bars = []
    for i in range(n):
        ts = base + i * 300_000
        if i < 288:
            day = "2026-01-01"
        elif i < 576:
            day = "2026-01-02"
        else:
            day = "2026-01-03"
        close = float(closes[i])
        bars.append(
            Bar(
                ts,
                day,
                close,
                close * 1.001,
                close * 0.999,
                {"x": 1.0},
            )
        )
    return bars, closes


def test_trend_regime_trailing_return_causality_and_none():
    bars, closes = _contiguous_trend_bars(600)
    columns = columnar_from_bars(
        bars, design_from="2026-01-01", design_to="2026-01-02"
    )
    ret = compute_trailing_return_bps(columns, lookback_days=1.0)
    # No exact bar 1 day earlier for the first 288 bars -> NaN / regime NONE.
    assert np.all(np.isnan(ret[:288]))
    assert math.isfinite(float(ret[288]))
    assert float(ret[288]) == pytest.approx(
        (closes[288] / closes[0] - 1.0) * 10_000.0
    )
    assignment = build_trend_regime_assignment(
        columns,
        design_from="2026-01-01",
        design_to="2026-01-02",
        lookback_days=1.0,
    )
    assert all(label is None for label in assignment.labels[:288])
    assert any(label == "BULL" for label in assignment.labels[288:])
    assert any(label == "BEAR" for label in assignment.labels[288:])
    assert any(label == "RANGE" for label in assignment.labels[288:])

    # Causality of the trailing return: changing closes at/after index 400 must
    # not change any earlier bar's trailing return.
    closes2 = closes.copy()
    closes2[400:] = closes2[400:] * 1.7 + 3.0
    bars2, _ = _contiguous_trend_bars(600)
    for i, bar in enumerate(bars2):
        close = float(closes2[i])
        bars2[i] = Bar(
            bar.timestamp_ms,
            bar.day,
            close,
            close * 1.001,
            close * 0.999,
            {"x": 1.0},
        )
    columns2 = columnar_from_bars(
        bars2, design_from="2026-01-01", design_to="2026-01-02"
    )
    ret2 = compute_trailing_return_bps(columns2, lookback_days=1.0)
    np.testing.assert_allclose(ret2[:400], ret[:400], equal_nan=True)

    # Label causality for future HOLDOUT changes: design thresholds are frozen,
    # so bars before the changed holdout bars keep the same regime.
    closes3 = closes.copy()
    closes3[585:] = closes3[585:] * 0.5
    bars3, _ = _contiguous_trend_bars(600)
    for i, bar in enumerate(bars3):
        close = float(closes3[i])
        bars3[i] = Bar(
            bar.timestamp_ms,
            bar.day,
            close,
            close * 1.001,
            close * 0.999,
            {"x": 1.0},
        )
    columns3 = columnar_from_bars(
        bars3, design_from="2026-01-01", design_to="2026-01-02"
    )
    assignment3 = build_trend_regime_assignment(
        columns3,
        design_from="2026-01-01",
        design_to="2026-01-02",
        lookback_days=1.0,
    )
    assert assignment3.thresholds == pytest.approx(assignment.thresholds)
    assert list(assignment3.labels[:585]) == list(assignment.labels[:585])


def test_trend_regime_terciles_are_frozen_for_holdout():
    bars, closes = _contiguous_trend_bars(600)
    columns = columnar_from_bars(
        bars, design_from="2026-01-01", design_to="2026-01-02"
    )
    assignment = build_trend_regime_assignment(
        columns,
        design_from="2026-01-01",
        design_to="2026-01-02",
        lookback_days=1.0,
    )
    ret = compute_trailing_return_bps(columns, lookback_days=1.0)
    design_idx = [i for i, b in enumerate(bars) if b.day in ("2026-01-01", "2026-01-02")]
    design_valid = ret[design_idx]
    design_valid = design_valid[np.isfinite(design_valid)]
    expected = np.quantile(design_valid, [1.0 / 3.0, 2.0 / 3.0])
    assert assignment.thresholds == pytest.approx(tuple(float(x) for x in expected))

    # Wildly change the holdout closes; design-window terciles must not move.
    closes2 = closes.copy()
    closes2[576:] = closes2[576:] * 2.5 + 50.0
    bars2, _ = _contiguous_trend_bars(600)
    for i, bar in enumerate(bars2):
        close = float(closes2[i])
        bars2[i] = Bar(
            bar.timestamp_ms,
            bar.day,
            close,
            close * 1.001,
            close * 0.999,
            {"x": 1.0},
        )
    columns2 = columnar_from_bars(
        bars2, design_from="2026-01-01", design_to="2026-01-02"
    )
    assignment2 = build_trend_regime_assignment(
        columns2,
        design_from="2026-01-01",
        design_to="2026-01-02",
        lookback_days=1.0,
    )
    low, high = assignment.thresholds
    assert assignment2.thresholds == pytest.approx(assignment.thresholds)
    ret2 = compute_trailing_return_bps(columns2, lookback_days=1.0)
    for i in range(576, 600):
        r = float(ret2[i])
        if not math.isfinite(r):
            assert assignment2.labels[i] is None
        elif r >= high:
            assert assignment2.labels[i] == "BULL"
        elif r <= low:
            assert assignment2.labels[i] == "BEAR"
        else:
            assert assignment2.labels[i] == "RANGE"


def test_per_regime_baselines_and_survivor_rule():
    n = 40
    base = int(datetime(2026, 1, 1, 0, 5, tzinfo=timezone.utc).timestamp() * 1000)
    signal_indices = {0, 2, 4, 6, 8, 10, 12, 14, 20, 22, 24, 26, 28, 30, 32, 34}
    returns = [1.0] * (n - 1)
    for i in range(n - 1):
        if i in {0, 2, 4, 6, 8, 20, 22, 24, 26, 28}:
            returns[i] = 50.0
        elif i in {10, 12, 14}:
            returns[i] = 50.0
        elif i in {30, 32, 34}:
            returns[i] = -50.0
        else:
            returns[i] = 1.0
    closes = [100.0]
    for r in returns:
        closes.append(closes[-1] * (1.0 + r / 10_000.0))
    bars = []
    for i in range(n):
        day = "2026-01-01" if i < 20 else "2026-01-02"
        regime = "A" if (i < 10 or 20 <= i < 30) else "B"
        close = closes[i]
        bars.append(
            Bar(
                base + i * 300_000,
                day,
                close,
                close * 1.0001,
                close * 0.9999,
                {"regime": regime, "sig": 10.0 if i in signal_indices else 0.0},
            )
        )
    cond = Condition(key="sig", kind="numeric", op=">=", threshold=5.0)
    cfg = ScanConfig(
        design_from="2026-01-01",
        design_to="2026-01-01",
        holdout_from="2026-01-02",
        holdout_to="2026-01-02",
        horizons=(1,),
        cost_bps=0.0,
        min_n=3,
        bootstrap_resamples=50,
        regime_key="regime",
    )
    res = run_scan_from_bars(bars, [], cfg, conditions=[cond])
    assert res.regime_mode == "key"
    assert res.regime_key == "regime"
    assert res.none_design_bars == 0 and res.none_holdout_bars == 0
    counts = {c.regime: c for c in res.regime_bar_counts}
    assert (counts["A"].design_bars, counts["A"].holdout_bars) == (10, 10)
    assert (counts["B"].design_bars, counts["B"].holdout_bars) == (10, 10)
    long_rows = {r.regime: r for r in res.rows if r.side == "LONG"}
    row_a = long_rows["A"]
    row_b = long_rows["B"]
    assert row_a.design_mean_net_bps == pytest.approx(50.0)
    assert row_a.holdout_mean_net_bps == pytest.approx(50.0)
    assert row_a.design_baseline_mean_net_bps == pytest.approx(25.5)
    assert row_a.holdout_baseline_mean_net_bps == pytest.approx(25.5)
    assert row_a.design_lift_bps == pytest.approx(24.5)
    assert row_a.holdout_lift_bps == pytest.approx(24.5)
    assert row_a.survivor is True
    assert row_b.design_mean_net_bps == pytest.approx(50.0)
    assert row_b.holdout_mean_net_bps == pytest.approx(-50.0)
    assert row_b.design_baseline_mean_net_bps == pytest.approx(15.7)
    assert row_b.holdout_baseline_mean_net_bps == pytest.approx(-16.0)
    assert row_b.survivor is False
    baseline_rows = [
        b for b in res.regime_baselines if b.regime == "B" and b.side == "LONG"
    ]
    by_window = {b.window: b.baseline_mean_net_bps for b in baseline_rows}
    assert by_window["design"] == pytest.approx(15.7)
    assert by_window["holdout"] == pytest.approx(-16.0)


def test_trend_regime_engine_rows_and_summary():
    n = 30
    base = int(datetime(2026, 1, 1, 0, 5, tzinfo=timezone.utc).timestamp() * 1000)
    bars = []
    for i in range(n):
        day = "2026-01-01" if i < 10 else ("2026-01-02" if i < 20 else "2026-01-03")
        close = 100.0 + 2.5 * math.sin(i / 1.7) + 0.03 * i
        bars.append(
            Bar(
                base + i * 300_000,
                day,
                close,
                close * 1.001,
                close * 0.999,
                {"x": 10.0},
            )
        )
    cond = Condition(key="x", kind="numeric", op=">=", threshold=5.0)
    cfg = ScanConfig(
        design_from="2026-01-01",
        design_to="2026-01-02",
        holdout_from="2026-01-03",
        holdout_to="2026-01-03",
        horizons=(1,),
        cost_bps=0.0,
        min_n=1,
        bootstrap_resamples=50,
        regime="trend",
        regime_lookback_days=1.0 / 288.0,
    )
    res = run_scan_from_bars(bars, [], cfg, conditions=[cond])
    assert res.regime_mode == "trend"
    assert res.regime_lookback_days == pytest.approx(1.0 / 288.0)
    assert res.regime_thresholds is not None and len(res.regime_thresholds) == 2
    assert res.none_design_bars == 1
    assert res.none_holdout_bars == 0
    assert sum(c.design_bars for c in res.regime_bar_counts) == 19
    assert sum(c.holdout_bars for c in res.regime_bar_counts) == 10
    assert len({r.regime for r in res.rows}) >= 2
    assert all(r.regime in ("BULL", "BEAR", "RANGE") for r in res.rows)
    summary = render_summary(
        res,
        {
            "code_hash": "c",
            "design_from": "2026-01-01",
            "design_to": "2026-01-02",
            "design_covered_count": 2,
            "design_total_count": 2,
            "holdout_from": "2026-01-03",
            "holdout_to": "2026-01-03",
            "holdout_covered_count": 1,
            "holdout_total_count": 1,
            "horizons": "1",
            "cost_bps": 0.0,
            "min_n": 1,
        },
    )
    assert "Regime summary" in summary
    assert "Regime baselines" in summary
    assert "regime_mode: trend" in summary
    assert "regime_none_bars: design=1 holdout=0" in summary


def test_cli_regime_key_csv_and_summary(tmp_path, capsys):
    cache_dir = tmp_path / "cache"
    ctx = _fake_context()
    _write_cache_days(cache_dir, ctx, _synthetic_cache_days())
    out = tmp_path / "out"
    rc = cli_main(
        [
            "--design-from", "2026-01-01",
            "--design-to", "2026-01-02",
            "--holdout-from", "2026-01-03",
            "--holdout-to", "2026-01-04",
            "--horizons", "3",
            "--cost-bps", "13",
            "--min-n", "3",
            "--bootstrap-resamples", "100",
            "--regime-key", "synthetic_label",
            "--cache-dir", str(cache_dir),
            "--out", str(out),
        ],
        context_resolver=lambda: ctx,
    )
    capsys.readouterr()
    assert rc == 0
    csv_text = (out / "conditions.csv").read_text(encoding="utf-8")
    rows = list(csv.DictReader(csv_text.splitlines()))
    assert "regime" in rows[0]
    assert {r["regime"] for r in rows} <= {"A", "B"}
    summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
    assert "Regime summary" in summary
    assert "Regime baselines" in summary
    assert "regime_mode: key" in summary
    assert "regime_key: synthetic_label" in summary


def test_no_regime_csv_byte_identical_golden(tmp_path, capsys):
    import hashlib

    cache_dir = tmp_path / "cache"
    ctx = _fake_context()
    _write_cache_days(cache_dir, ctx, _synthetic_cache_days())
    out = tmp_path / "out"
    rc = cli_main(
        [
            "--design-from", "2026-01-01",
            "--design-to", "2026-01-02",
            "--holdout-from", "2026-01-03",
            "--holdout-to", "2026-01-04",
            "--horizons", "3",
            "--cost-bps", "13",
            "--min-n", "3",
            "--bootstrap-resamples", "100",
            "--cache-dir", str(cache_dir),
            "--out", str(out),
        ],
        context_resolver=lambda: ctx,
    )
    capsys.readouterr()
    assert rc == 0
    data = (out / "conditions.csv").read_bytes()
    assert "regime" not in data.decode("utf-8").splitlines()[0].split(",")
    assert hashlib.sha256(data).hexdigest() == "1e5404646368204127484f9922188629bd397c7c9fc65d2edc3ad1726cc7b2db"


def test_klines_fallback_fills_missing_ohlc_and_never_fabricates(tmp_path):
    import pandas as pd

    data_dir = tmp_path / "data"
    kdir = data_dir / "btcusdt" / "klines_1m"
    kdir.mkdir(parents=True)
    base = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    rows = []
    for i in range(5):
        rows.append(
            {
                "open_time": base + i * 60_000,
                "open": 100.0 + i,
                "high": 101.0 + i,
                "low": 99.0 + i,
                "close": 100.5 + i,
                "volume": 1.0,
            }
        )
    pd.DataFrame(rows).to_parquet(kdir / "2026-01-01.parquet", index=False)

    bar = Bar(
        timestamp_ms=base + 300_000,
        day="2026-01-01",
        close=None,
        high=None,
        low=None,
        values={"x": 1.0},
    )
    missing_bar = Bar(
        timestamp_ms=base + 600_000,
        day="2026-01-01",
        close=None,
        high=None,
        low=None,
        values={"x": 1.0},
    )
    filled = fill_missing_ohlc_from_klines([bar, missing_bar], data_dir)
    assert filled[0].close == pytest.approx(104.5)
    assert filled[0].high == pytest.approx(105.0)
    assert filled[0].low == pytest.approx(99.0)
    # No klines for that bucket -> still None, never fabricated.
    assert filled[1].close is None
    assert filled[1].high is None
    assert filled[1].low is None
