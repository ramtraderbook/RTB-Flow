"""Synthetic behavioral fixtures for the L2 zone trigger family (T2 S5/S7)."""
from __future__ import annotations

import calendar
from collections import Counter
from datetime import date, timedelta
import csv
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from test_setup_lab import DAY, MS, run_cli, save_day

ROOT = Path(__file__).resolve().parents[3]
EPOCH = date(1970, 1, 1)


def flat_bars(price: float, volume: float = 10.0, n: int = 1440) -> np.ndarray:
    bars = np.empty((n, 5), dtype=float)
    bars[:, :4] = price
    bars[:, 4] = volume
    return bars


def day_start(day: date) -> int:
    return (day - EPOCH).days * 1440 * MS


def decision_ms(day: date, minute: int) -> int:
    """1m bar exclusive end T (the S5 decision cutoff)."""
    return day_start(day) + minute * MS


def sampling_ms(day: date, minute: int) -> int:
    """Last whole-second L2 sample at or before T - 1 s."""
    return decision_ms(day, minute) - 1000


def save_agg(data: Path, day: date, trades) -> None:
    """trades: (offset_ms, price, quantity, is_buyer_maker)."""
    rows = list(trades)
    path = data / 'btcusdt' / 'aggTrades' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    start = day_start(day)
    n = len(rows)
    cols = dict(
        agg_trade_id=np.arange(n, dtype=np.int64),
        price=np.array([r[1] for r in rows], dtype=float),
        quantity=np.array([r[2] for r in rows], dtype=float),
        first_trade_id=np.arange(n, dtype=np.int64),
        last_trade_id=np.arange(n, dtype=np.int64),
        timestamp=np.array([start + r[0] for r in rows], dtype=np.int64),
        is_buyer_maker=np.array([r[3] for r in rows], dtype=bool),
    )
    pq.write_table(pa.table(cols), path)


def l2_default_row(ts_ms: int, **changes) -> dict:
    from backend_nautilus.analysis.setup_lab.l2_windows import COLUMNS
    row = {name: 0.0 for name in COLUMNS if name not in ('ts_ms', 'usable')}
    row.update(ts_ms=int(ts_ms), usable=True, mid=100.0, spread_bps=2.0,
               bid_depth_5bps=10.0, ask_depth_5bps=10.0,
               bid_depth_10bps=10.0, ask_depth_10bps=10.0,
               bid_depth_25bps=10.0, ask_depth_25bps=10.0,
               bid_largest_price=99.9, ask_largest_price=100.1,
               bid_largest_qty=1.0, ask_largest_qty=1.0,
               bid_largest_age_s=1.0, ask_largest_age_s=1.0)
    row.update(changes)
    return row


def save_l2_features(l2_dir: Path, day: date, rows: list[dict]) -> None:
    from backend_nautilus.analysis.setup_lab.l2_windows import COLUMNS
    schema = pa.schema([
        (name, pa.bool_() if name == 'usable'
         else pa.int64() if name == 'ts_ms' else pa.float64())
        for name in COLUMNS
    ])
    path = l2_dir / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)


def add_event_rows(store: dict[int, dict], day: date, minute: int,
                   changes: dict | None = None) -> int:
    t = sampling_ms(day, minute)
    for offset in range(-120, 1):
        ts = t + offset * 1000
        store.setdefault(ts, l2_default_row(ts))
    if changes:
        store[t].update(changes)
    return t


def val_bar() -> list[float]:
    return [105., 106., 99., 105., 10.]


def vah_bar() -> list[float]:
    return [105., 111., 104., 105., 10.]


def vpoc_long_bar() -> list[float]:
    return [106., 107., 104., 106., 10.]


def vpoc_short_bar() -> list[float]:
    return [104., 106., 103., 104., 10.]


def base_day_data(base: Path, day: date = DAY,
                  bar: list[float] | None = None, minute: int = 10) -> Path:
    data = base / 'data'
    save_day(data, day - timedelta(days=1), flat_bars(100.0))
    today = flat_bars(105.0)
    if bar is not None:
        today[minute - 1] = bar
    save_day(data, day, today)
    return data


def run_case(base: Path, *, bar=None, changes=None, against: float | None = None,
             side: int = 1, threshold: float = 10.0, missing_ts: bool = False,
             unusable_ts: bool = False, minute: int = 10,
             day: date = DAY):
    from backend_nautilus.analysis.setup_lab.l2_zone import L2ZoneThresholds, day_signals
    from backend_nautilus.analysis.setup_lab.source import MarketSource
    data = base_day_data(base, day=day, bar=bar if bar is not None else val_bar(),
                         minute=minute)
    if against is not None:
        buyer_maker = side == 1
        # Any timestamp inside the event bar's minute is in the 60 s window.
        offset = (minute - 1) * MS + 1000
        save_agg(data, day, [(offset, 100.0, against, buyer_maker)])
    l2 = base / 'l2'
    store: dict[int, dict] = {}
    t = add_event_rows(store, day, minute, changes)
    if missing_ts:
        del store[t - 30_000]
    if unusable_ts:
        store[t - 30_000]['usable'] = False
    rows = [store[k] for k in sorted(store)]
    save_l2_features(l2, day, rows)
    source = MarketSource(data)
    missing = Counter()
    stats: dict[str, int] = {}
    emitted = list(day_signals(source, day, l2, L2ZoneThresholds(threshold),
                               missing=missing, stats=stats))
    return emitted, stats, missing, t


def variants(emitted):
    return sorted((minute, variant, side) for minute, variant, side in emitted)


def test_zone_event_side_rules_and_exact_boundaries():
    from backend_nautilus.analysis.setup_lab.l2_zone import zone_events
    previous = flat_bars(100.0)  # VAH=110, VAL=100, VPOC=105
    today = flat_bars(105.0)     # open == VPOC -> no event
    today[0] = [100., 100., 100., 100., 10.]   # minute 1: VAL exact inclusive
    today[1] = [110., 110., 110., 110., 10.]   # minute 2: VAH exact inclusive
    today[2] = vpoc_long_bar()                  # minute 3: open above VPOC
    today[3] = vpoc_short_bar()                 # minute 4: open below VPOC
    today[4] = [105., 105., 105., 105., 10.]   # open == VPOC -> none
    today[5] = [105., 105.5, 100.01, 105., 10.]  # misses VAL by 0.01 -> none
    today[6] = [105., 110., 99., 105., 10.]    # minute 7: VAL and VAH
    assert zone_events(previous, today) == [
        (1, 'val', 1),
        (2, 'vah', -1),
        (3, 'vpoc', 1),
        (4, 'vpoc', -1),
        (7, 'val', 1),
        (7, 'vah', -1),
    ]


def test_control_and_all_variants_share_admitted_event(tmp_path):
    changes = dict(
        bid_depth_10bps=13.0, bid_depth_10bps_change_60s=3.0,
        ask_depth_10bps=7.0, ask_depth_10bps_change_60s=-3.0,
        imbalance_10bps=0.3,
    )
    emitted, stats, _, _ = run_case(tmp_path / 'all', changes=changes,
                                    against=10.0, threshold=10.0)
    assert stats == {'admitted': 1, 'excluded': 0, 'excluded_l2_rows': 0, 'excluded_agg_invalid': 0}
    assert variants(emitted) == sorted(
        (10, f'val_{name}', 1)
        for name in ('none', 'absorb', 'pull', 'stack', 'imbalance', 'absorb_pull')
    )


@pytest.mark.parametrize('kind', ['missing', 'unusable'])
def test_missing_or_unusable_row_excludes_event_from_control_and_variants(tmp_path, kind):
    emitted, stats, _, _ = run_case(
        tmp_path / kind, changes=dict(bid_depth_10bps=13.0,
                                      bid_depth_10bps_change_60s=3.0),
        against=10.0, threshold=10.0,
        missing_ts=kind == 'missing', unusable_ts=kind == 'unusable')
    assert variants(emitted) == []
    assert stats == {'admitted': 0, 'excluded': 1, 'excluded_l2_rows': 1, 'excluded_agg_invalid': 0}


@pytest.mark.parametrize('case, changes, against, expected, forbidden', [
    ('absorb_at_70pct_and_exact_quintile',
     dict(bid_depth_10bps=7.0, bid_depth_10bps_change_60s=-3.0), 10.0,
     {'none', 'absorb'}, set()),
    ('absorb_volume_below_quintile',
     dict(bid_depth_10bps=7.0, bid_depth_10bps_change_60s=-3.0), 9.999,
     {'none'}, {'absorb', 'absorb_pull'}),
    ('absorb_depth_below_70pct',
     dict(bid_depth_10bps=6.99, bid_depth_10bps_change_60s=-3.01), 10.0,
     {'none'}, {'absorb', 'absorb_pull'}),
    ('pull_exact_30pct_fall',
     dict(ask_depth_10bps=7.0, ask_depth_10bps_change_60s=-3.0), None,
     {'none', 'pull'}, set()),
    ('pull_below_30pct_fall',
     dict(ask_depth_10bps=7.01, ask_depth_10bps_change_60s=-2.99), None,
     {'none'}, {'pull', 'absorb_pull'}),
    ('stack_exact_30pct_rise',
     dict(bid_depth_10bps=13.0, bid_depth_10bps_change_60s=3.0), None,
     {'none', 'stack'}, set()),
    ('stack_below_30pct_rise',
     dict(bid_depth_10bps=12.9, bid_depth_10bps_change_60s=2.9), None,
     {'none'}, {'stack'}),
    ('imbalance_exact_0_3',
     dict(imbalance_10bps=0.3), None,
     {'none', 'imbalance'}, set()),
    ('imbalance_below_0_3',
     dict(imbalance_10bps=0.299), None,
     {'none'}, {'imbalance'}),
    ('absorb_pull_both_exact',
     dict(bid_depth_10bps=7.0, bid_depth_10bps_change_60s=-3.0,
          ask_depth_10bps=7.0, ask_depth_10bps_change_60s=-3.0), 10.0,
     {'none', 'absorb', 'pull', 'absorb_pull'}, set()),
    ('absorb_pull_missing_pull',
     dict(bid_depth_10bps=7.0, bid_depth_10bps_change_60s=-3.0,
          ask_depth_10bps=7.01, ask_depth_10bps_change_60s=-2.99), 10.0,
     {'none', 'absorb'}, {'pull', 'absorb_pull'}),
    ('absorb_pull_missing_absorb',
     dict(bid_depth_10bps=6.99, bid_depth_10bps_change_60s=-3.01,
          ask_depth_10bps=7.0, ask_depth_10bps_change_60s=-3.0), 10.0,
     {'none', 'pull'}, {'absorb', 'absorb_pull'}),
])
def test_variant_exact_threshold_boundaries(tmp_path, case, changes, against,
                                            expected, forbidden):
    emitted, stats, _, _ = run_case(tmp_path / case, changes=changes,
                                    against=against, threshold=10.0)
    assert stats == {'admitted': 1, 'excluded': 0, 'excluded_l2_rows': 0, 'excluded_agg_invalid': 0}
    got = {variant.split('_', 1)[1] for _, variant, _ in emitted}
    assert expected <= got
    assert not (forbidden & got)


def test_imbalance_threshold_in_short_direction(tmp_path):
    # SHORT at VAH; imbalance in the trade direction is negative.
    emitted, stats, _, _ = run_case(
        tmp_path / 'short', bar=vah_bar(), changes=dict(imbalance_10bps=-0.3),
        side=-1)
    assert stats == {'admitted': 1, 'excluded': 0, 'excluded_l2_rows': 0, 'excluded_agg_invalid': 0}
    assert ('vah_none', -1) in {(v, s) for _, v, s in emitted}
    assert ('vah_imbalance', -1) in {(v, s) for _, v, s in emitted}
    emitted2, _, _, _ = run_case(
        tmp_path / 'short_below', bar=vah_bar(),
        changes=dict(imbalance_10bps=-0.299), side=-1)
    assert {v for _, v, _ in emitted2} == {'vah_none'}


def test_design_fitted_quintile_is_frozen_for_holdout(tmp_path):
    from backend_nautilus.analysis.setup_lab.l2_zone import (
        L2ZoneThresholds, day_signals, fit_l2_zone_thresholds,
    )
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    design = date(2026, 2, 2)
    holdout = design + timedelta(days=1)
    data = tmp_path / 'data'
    save_day(data, design - timedelta(days=1), flat_bars(100.0))
    design_bars = flat_bars(105.0)
    design_minutes = [10, 20, 30, 40, 50]
    trades = []
    for i, minute in enumerate(design_minutes):
        design_bars[minute - 1] = val_bar()
        trades.append(((minute - 1) * MS + 1000, 100.0, float(i + 1), True))
    save_day(data, design, design_bars)
    save_agg(data, design, trades)
    l2 = tmp_path / 'l2'
    store: dict[int, dict] = {}
    for minute in design_minutes:
        add_event_rows(store, design, minute)
    save_l2_features(l2, design, [store[k] for k in sorted(store)])

    # Holdout has very large volumes and an exact/failing boundary event.
    save_day(data, holdout, flat_bars(105.0))
    holdout_bars = flat_bars(105.0)
    holdout_minutes = [10, 20, 30]
    holdout_volumes = {10: 100.0, 20: 4.2, 30: 4.199}
    holdout_trades = []
    for minute in holdout_minutes:
        holdout_bars[minute - 1] = val_bar()
        holdout_trades.append(((minute - 1) * MS + 1000, 100.0,
                               holdout_volumes[minute], True))
    save_day(data, holdout, holdout_bars)
    save_agg(data, holdout, holdout_trades)
    store_hold: dict[int, dict] = {}
    for minute in holdout_minutes:
        add_event_rows(store_hold, holdout, minute)
    save_l2_features(l2, holdout, [store_hold[k] for k in sorted(store_hold)])

    fitted = fit_l2_zone_thresholds(MarketSource(data), design, design, l2)
    assert fitted.absorb_volume == pytest.approx(float(np.quantile([1, 2, 3, 4, 5], 0.8)))

    source = MarketSource(data)
    emitted = list(day_signals(source, holdout, l2, fitted))
    assert sorted((minute, variant) for minute, variant, side in emitted
                  if variant == 'val_absorb') == [
        (10, 'val_absorb'), (20, 'val_absorb')]
    assert all(variant != 'val_absorb'
               for minute, variant, side in emitted if minute == 30)
    # The threshold is design-fitted; changing holdout trades cannot change it.
    save_agg(data, holdout, holdout_trades + [
        ((holdout_minutes[0] - 1) * MS + 2000, 100.0, 9999.0, True)])
    again = fit_l2_zone_thresholds(MarketSource(data), design, design, l2)
    assert again.absorb_volume == pytest.approx(fitted.absorb_volume)


def test_causality_changes_after_decision_second_do_not_change_signal(tmp_path):
    from backend_nautilus.analysis.setup_lab.l2_zone import L2ZoneThresholds, day_signals
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    def build(base: Path, future_change: bool):
        data = base_day_data(base, bar=val_bar())
        offset = (10 - 1) * MS + 1000
        trades = [(offset, 100.0, 10.0, True)]
        if future_change:
            trades.append((10 * MS + 1000, 100.0, 999.0, False))
        save_agg(data, DAY, trades)
        store: dict[int, dict] = {}
        changes = dict(bid_depth_10bps=7.0, bid_depth_10bps_change_60s=-3.0)
        t = add_event_rows(store, DAY, 10, changes)
        if future_change:
            store[t + 1000] = l2_default_row(t + 1000, mid=999.0, usable=False)
            store[t + 2000] = l2_default_row(t + 2000, bid_depth_10bps=999.0)
        l2 = base / 'l2'
        save_l2_features(l2, DAY, [store[k] for k in sorted(store)])
        return list(day_signals(MarketSource(data), DAY, l2,
                                L2ZoneThresholds(10.0)))

    first = build(tmp_path / 'a', False)
    second = build(tmp_path / 'b', True)
    assert variants(first) == variants(second)
    assert any(v == 'val_absorb' for _, v, _ in first)


def _engine_run(data: Path, l2: Path, *, design=DAY,
                holdout=DAY + timedelta(days=1), **kwargs):
    from backend_nautilus.analysis.setup_lab.engine import Config, run
    from backend_nautilus.analysis.setup_lab.source import MarketSource
    config = Config((design, design), (holdout, holdout), {'l2_zone_trigger'},
                    13., 60, .05, 10, 12345, l2_zone_dir=l2, **kwargs)
    return run(MarketSource(data), config)


def _l2_row(rows, *, side='LONG', stop=15.0, target=30.0, timeout=15):
    return next(row for row in rows
                if row['family'] == 'l2_zone_trigger'
                and row['setup'] == 'val_none'
                and row['tf_minutes'] == 1
                and row['side'] == side
                and row['stop_atr'] == pytest.approx(stop)
                and row['target_r'] == pytest.approx(target)
                and row['timeout_minutes'] == timeout)


def _exit_fixture(base: Path, after_entry: dict[int, list[float]]):
    data = base_day_data(base)
    # Rewrite entry and subsequent bars keeping the signal bar at minute 10.
    today = flat_bars(105.0)
    today[9] = [100., 100.5, 99., 100.5, 10.]  # VAL touch only; closes far below VPOC
    today[10:] = [106., 106.05, 106., 106., 10.]  # gap entry away from all levels
    for index, values in after_entry.items():
        today[index] = values
    save_day(data, DAY, today)
    l2 = base / 'l2'
    store: dict[int, dict] = {}
    add_event_rows(store, DAY, 10)
    save_l2_features(l2, DAY, [store[k] for k in sorted(store)])
    return data, l2


def test_entries_next_1m_open_and_target_stop_timeout_costs(tmp_path):
    # Target 30 bps from entry open 100.0 -> 100.3, net 30 - 13 = 17 bps.
    data, l2 = _exit_fixture(tmp_path / 'target', {
        11: [106., 106.318, 106., 106.318, 10.],
    })
    result = _engine_run(data, l2)
    row = _l2_row(result.rows, stop=15.0, target=30.0, timeout=15)
    assert row['design_n'] == 1
    assert row['design_mean_gross_bps'] == pytest.approx(30.0)
    assert row['design_mean_net_bps'] == pytest.approx(17.0)

    # Stop 20 bps -> 99.8, net -20 - 13 = -33 bps.
    data, l2 = _exit_fixture(tmp_path / 'stop', {
        11: [106., 106., 105.788, 105.788, 10.],
    })
    result = _engine_run(data, l2)
    row = _l2_row(result.rows, stop=20.0, target=45.0, timeout=30)
    assert row['design_n'] == 1
    assert row['design_mean_gross_bps'] == pytest.approx(-20.0)
    assert row['design_mean_net_bps'] == pytest.approx(-33.0)

    # Timeout 15m exits at bars[10 + 14] = bars[24] close 100.1, net 10 - 13.
    data, l2 = _exit_fixture(tmp_path / 'timeout', {
        24: [106., 106.12, 106., 106.106, 10.],
    })
    result = _engine_run(data, l2)
    row = _l2_row(result.rows, stop=15.0, target=45.0, timeout=15)
    assert row['design_n'] == 1
    assert row['design_mean_gross_bps'] == pytest.approx(10.0)
    assert row['design_mean_net_bps'] == pytest.approx(-3.0)

    # Same-bar stop and target: stop wins and is marked ambiguous.
    data, l2 = _exit_fixture(tmp_path / 'both', {
        11: [106., 106.318, 105.788, 106., 10.],
    })
    result = _engine_run(data, l2)
    row = _l2_row(result.rows, stop=15.0, target=30.0, timeout=15)
    assert row['design_n'] == 1
    assert row['design_ambiguous'] == 1
    assert row['design_exit_stop'] == 1
    assert row['design_exit_target'] == 0
    assert row['design_mean_gross_bps'] == pytest.approx(-15.0)
    assert row['design_mean_net_bps'] == pytest.approx(-28.0)
    assert len(result.rows) == 288
    assert result.l2_zone['design']['admitted'] == 1
    assert result.l2_zone['design']['excluded'] == 0


def test_cli_l2_zone_flag_determinism_and_summary(tmp_path):
    data = base_day_data(tmp_path / 'base', bar=val_bar())
    l2 = tmp_path / 'l2'
    store: dict[int, dict] = {}
    add_event_rows(store, DAY, 10)
    save_l2_features(l2, DAY, [store[k] for k in sorted(store)])
    outputs = []
    for name in ('a', 'b'):
        out = tmp_path / name
        result = run_cli(data, out, '--setups', 'l2_zone_trigger',
                         '--l2-zone-dir', str(l2), '--bootstrap-resamples', '10')
        assert (result.returncode, result.stderr) == (0, '')
        assert 'family_size: 288\n' in result.stdout
        outputs.append(out)
    for fname in ('SUMMARY.md', 'trades_summary.csv'):
        assert (outputs[0] / fname).read_bytes() == (outputs[1] / fname).read_bytes()
    summary = (outputs[0] / 'SUMMARY.md').read_text(encoding='utf-8')
    assert '## L2 zone trigger events' in summary
    assert 'L2 zone trigger absorb volume quintile threshold' in summary
    assert 'admitted' in summary and 'excluded' in summary
    assert 'conditional on resampled draws' in summary
    assert 'de-overlapped holdout trade count' in summary
    rows = list(csv.DictReader((outputs[0] / 'trades_summary.csv').open()))
    assert len(rows) == 288
    assert {row['tf_minutes'] for row in rows} == {'1'}

    missing = run_cli(data, tmp_path / 'missing', '--setups', 'l2_zone_trigger')
    assert missing.returncode == 2
    assert '--l2-zone-dir' in missing.stderr


def test_cli_maker_cross_uses_same_l2_bps_grid(tmp_path):
    from backend_nautilus.analysis.setup_lab.engine import Config, run, _maker_config
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    data = base_day_data(tmp_path / 'base')
    # Signal close 105 -> LONG maker limit 105*(1-2/10000)=104.979 -> 104.9 floor.
    today = flat_bars(105.0)
    today[9] = val_bar()
    today[10] = [105., 105.1, 104.8, 105., 10.]  # crosses 104.9
    today[11] = [104.9, 105.3, 104.9, 105.2, 10.]
    save_day(data, DAY, today)
    l2 = tmp_path / 'l2'
    store: dict[int, dict] = {}
    add_event_rows(store, DAY, 10)
    save_l2_features(l2, DAY, [store[k] for k in sorted(store)])
    config = Config((DAY, DAY), (DAY + timedelta(days=1), DAY + timedelta(days=1)),
                    {'l2_zone_trigger'}, 13., 60, .05, 10, 12345,
                    entry_model='maker', maker_fill_rule='cross', l2_zone_dir=l2)
    result = run(MarketSource(data), config)
    row = _l2_row(result.rows, stop=15.0, target=30.0, timeout=15)
    # Entry limit 104.9; target 104.9*(1+30/10000)=105.2147 reached on bar 11.    assert row['design_n'] == 1
    assert row['design_filled_entries'] == 1
    assert row['design_missed_entries'] == 0
    assert row['entry_model'] == 'maker'
    expected_gross = (104.9 * (1 + 30 / 10_000) - 104.9) / 104.9 * 10_000
    expected_cost = config.maker_bps + (config.taker_side_bps or 6.5)
    assert row['design_mean_gross_bps'] == pytest.approx(expected_gross)
    assert row['design_mean_net_bps'] == pytest.approx(expected_gross - expected_cost)


def test_s5_does_not_count_agg_trade_after_decision_ms(tmp_path):
    from backend_nautilus.analysis.setup_lab.l2_zone import (
        L2ZoneThresholds, day_signals, decision_ms as cutoff_ms,
    )
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    data = base_day_data(tmp_path, bar=val_bar())
    l2 = tmp_path / 'l2'
    rows = {}
    add_event_rows(rows, DAY, 10)
    save_l2_features(l2, DAY, list(rows.values()))
    cutoff = cutoff_ms(DAY, 10) - day_start(DAY)
    # [T - 60 s, T): the 9 BTC trade at T-1 ms is counted, the 100 BTC trade
    # at T is excluded, so the absorb top-quintile threshold (10) is not met.
    save_agg(data, DAY, [(cutoff - 1, 100., 9., True),
                         (cutoff, 100., 100., True)])
    signals = list(day_signals(MarketSource(data), DAY, l2,
                               L2ZoneThresholds(10.)))
    assert (10, 'val_none', 1) in signals
    assert (10, 'val_absorb', 1) not in signals


def test_s5_agg_trade_at_t_minus_1_is_included(tmp_path):
    from backend_nautilus.analysis.setup_lab.l2_zone import (
        L2ZoneThresholds, day_signals, decision_ms as cutoff_ms,
    )
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    data = base_day_data(tmp_path, bar=val_bar())
    l2 = tmp_path / 'l2'
    rows = {}
    add_event_rows(rows, DAY, 10)
    save_l2_features(l2, DAY, list(rows.values()))
    cutoff = cutoff_ms(DAY, 10) - day_start(DAY)
    save_agg(data, DAY, [(cutoff - 1, 100., 10., True)])
    signals = list(day_signals(MarketSource(data), DAY, l2,
                               L2ZoneThresholds(10.)))
    assert (10, 'val_absorb', 1) in signals


def test_s5_decision_waits_for_completed_zone_bar():
    from backend_nautilus.analysis.setup_lab.l2_zone import decision_ms

    assert decision_ms(DAY, 10) == day_start(DAY) + 10 * MS
    assert decision_ms(DAY, 10) >= day_start(DAY) + 10 * MS - 1


def test_s5_malformed_future_trade_does_not_erase_absorb(tmp_path):
    from backend_nautilus.analysis.setup_lab.l2_zone import (
        L2ZoneThresholds, day_signals,
    )
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    data = base_day_data(tmp_path, bar=val_bar())
    l2 = tmp_path / 'l2'
    rows = {}
    add_event_rows(rows, DAY, 10)
    save_l2_features(l2, DAY, list(rows.values()))
    tape = [(10 * MS - 1, 100., 10., True)]

    def signals():
        return list(day_signals(MarketSource(data), DAY, l2,
                                L2ZoneThresholds(10.)))

    save_agg(data, DAY, tape)
    before = signals()
    assert (10, 'val_absorb', 1) in before
    save_agg(data, DAY, tape + [(10 * MS + 1, 100., 0., True)])
    assert signals() == before


def test_s5_invalid_trade_row_excludes_affected_events_with_reason(tmp_path):
    from backend_nautilus.analysis.setup_lab.l2_zone import (
        L2ZoneThresholds, day_signals,
    )
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    data = base_day_data(tmp_path, bar=val_bar())
    bars = flat_bars(105.0)
    bars[9] = val_bar()
    bars[29] = val_bar()
    save_day(data, DAY, bars)
    l2 = tmp_path / 'l2'
    rows = {}
    add_event_rows(rows, DAY, 10)
    add_event_rows(rows, DAY, 30, dict(imbalance_10bps=0.3))
    save_l2_features(l2, DAY, [rows[k] for k in sorted(rows)])
    # Invalid row inside minute 10's [T-60s, T) slice; minute 30 follows it.
    save_agg(data, DAY, [(10 * MS - 1, 100., 10., True),
                         (10 * MS - 30_000, 100., 0., True),
                         (30 * MS - 1, 100., 10., True)])
    stats: dict[str, int] = {}
    emitted = list(day_signals(MarketSource(data), DAY, l2,
                               L2ZoneThresholds(10.0), stats=stats))
    assert emitted == []
    assert stats['admitted'] == 0
    assert stats['excluded'] == 2
    assert stats['excluded_agg_invalid'] == 2
    assert stats['excluded_l2_rows'] == 0


def _event_level_fixture(base: Path):
    data = base / 'data'
    save_day(data, DAY - timedelta(days=1), flat_bars(100.0))
    today = flat_bars(101.0)
    today[9] = [100., 100.5, 99.5, 100., 10.]      # minute 10: VAL LONG
    today[24] = [101.05, 101.15, 101.05, 101.101, 10.]  # timeout 15m, +10 bps
    today[29] = [101., 101.2, 99.8, 101., 10.]     # minute 30: VAL LONG
    today[44] = [101.05, 101.25, 101.05, 101.202, 10.]  # timeout 15m, +20 bps
    save_day(data, DAY, today)
    l2 = base / 'l2'
    store: dict[int, dict] = {}
    add_event_rows(store, DAY, 10)
    add_event_rows(store, DAY, 30, dict(imbalance_10bps=0.3))
    save_l2_features(l2, DAY, [store[k] for k in sorted(store)])
    return data, l2


def _event_row(result, *, window='design', zone='val', side='LONG',
               variant='val_none', stop=15.0, target=45.0, timeout=15):
    return next(row for row in result.l2_zone[window]['event_rows']
                if row['zone'] == zone and row['side'] == side
                and row['variant'] == variant
                and row['stop_bps'] == pytest.approx(stop)
                and row['target_bps'] == pytest.approx(target)
                and row['timeout_minutes'] == timeout)


def test_event_level_uplift_hand_computed_and_deterministic(tmp_path):
    data, l2 = _event_level_fixture(tmp_path / 'base')
    first = _engine_run(data, l2)
    none_row = _event_row(first, variant='val_none', timeout=15)
    assert none_row['triggered_n'] == 2
    assert none_row['admitted_n'] == 2
    assert none_row['triggered_mean_gross_bps'] == pytest.approx(15.0)
    assert none_row['admitted_mean_gross_bps'] == pytest.approx(15.0)
    assert none_row['difference_bps'] == pytest.approx(0.0)
    imb_row = _event_row(first, variant='val_imbalance', timeout=15)
    assert imb_row['triggered_n'] == 1
    assert imb_row['admitted_n'] == 2
    assert imb_row['triggered_mean_gross_bps'] == pytest.approx(20.0)
    assert imb_row['admitted_mean_gross_bps'] == pytest.approx(15.0)
    assert imb_row['difference_bps'] == pytest.approx(5.0)
    assert imb_row['ci_low_bps'] == pytest.approx(5.0)
    assert imb_row['ci_high_bps'] == pytest.approx(5.0)
    summary = first.l2_zone['design']
    assert summary['event_rows']
    second = _engine_run(data, l2)
    second_row = _event_row(second, variant='val_imbalance', timeout=15)
    assert second_row == imb_row


def test_event_level_simulates_admitted_events_without_overlap_skip(tmp_path):
    data = tmp_path / 'data'
    save_day(data, DAY - timedelta(days=1), flat_bars(100.0))
    today = flat_bars(100.2)
    today[9] = [100.1, 100.4, 99.99, 100.1, 10.]   # minute 10: VAL event
    today[10:] = [100.1, 100.4, 100.01, 100.1, 10.]
    today[19] = [100.1, 100.4, 99.99, 100.1, 10.]  # minute 20: VAL event
    today[20:] = [100.1, 100.4, 100.01, 100.1, 10.]
    save_day(data, DAY, today)
    l2 = tmp_path / 'l2'
    store: dict[int, dict] = {}
    add_event_rows(store, DAY, 10)
    add_event_rows(store, DAY, 20)
    save_l2_features(l2, DAY, [store[k] for k in sorted(store)])
    result = _engine_run(data, l2)
    grid_row = _l2_row(result.rows, stop=15.0, target=45.0, timeout=60)
    assert grid_row['design_n'] == 1  # de-overlapped grid still skips overlap
    event_row = _event_row(result, variant='val_none', timeout=60)
    assert event_row['triggered_n'] == 2
    assert event_row['admitted_n'] == 2


def test_s7_same_path_raw_replacement_invalidates_resume(tmp_path):
    data, root = _builder_fixture(tmp_path / 'base')
    out = tmp_path / 'features'
    args = ('--l2-root', str(root), '--data-dir', str(data),
            '--from', str(L2_DAY), '--to', str(L2_DAY), '--out', str(out),
            '--min-free-ram-gb', '0')
    first = _run_builder(*args)
    assert first.returncode == 0, first.stderr
    _write_raw_l2(root, [_checkpoint(
        L2_START - 10_000, 1, {149.99: 2.}, {150.01: 1.})])
    second = _run_builder(*args)
    assert second.returncode == 0, second.stderr
    assert 'skipped' not in second.stdout
    assert set(pq.read_table(out / f'{L2_DAY}.parquet')['mid'].to_pylist()) == {150.}


# ---------------------------------------------------------------- S7 builder

L2_DAY = date(2026, 10, 5)
L2_DAY_MS = calendar.timegm((2026, 10, 5, 0, 0, 0)) * 1000
L2_START = L2_DAY_MS + 60_000
BIDS = {99.99: 2.0, 99.96: 3.0, 99.94: 1.0, 99.90: 4.0, 99.80: 10.0}
ASKS = {100.01: 1.0, 100.04: 2.0, 100.08: 3.0, 100.10: 4.0, 100.30: 10.0}


def _checkpoint(ts, last_u, bids, asks):
    return {
        'timestamp': ts, 'last_u': last_u,
        'bid_prices': [p for p, _ in sorted(bids.items())],
        'bid_qtys': [q for _, q in sorted(bids.items())],
        'ask_prices': [p for p, _ in sorted(asks.items())],
        'ask_qtys': [q for _, q in sorted(asks.items())],
    }


def _write_raw_l2(root: Path, checkpoints, *, bids=None, asks=None,
                  day: date = L2_DAY):
    import pandas as pd
    raw = root / 'btcusdt' / 'depth_l2_raw'
    for sub in ('diff', 'checkpoint', 'reports'):
        (raw / sub).mkdir(parents=True, exist_ok=True)
    day_str = day.isoformat()
    cp_cols = ['timestamp', 'bid_prices', 'bid_qtys', 'ask_prices', 'ask_qtys', 'last_u']
    diff_cols = ['timestamp', 'U', 'u', 'pu', 'bid_prices', 'bid_qtys',
                 'ask_prices', 'ask_qtys']
    pd.DataFrame(checkpoints, columns=cp_cols).to_parquet(
        raw / 'checkpoint' / f'{day_str}.parquet', compression='snappy', index=False)
    pd.DataFrame([], columns=diff_cols).to_parquet(
        raw / 'diff' / f'{day_str}.parquet', compression='snappy', index=False)
    return root


def _builder_fixture(base: Path):
    data = base / 'data'
    save_day(data, L2_DAY - timedelta(days=1), flat_bars(100.0))
    today = flat_bars(105.0)
    today[2] = val_bar()        # minute 3: VAL LONG
    today[3] = vpoc_long_bar()  # minute 4: VPOC LONG
    save_day(data, L2_DAY, today)
    root = _write_raw_l2(base / 'l2', [
        _checkpoint(L2_START - 10_000, 1, BIDS, ASKS),
    ])
    return data, root


def _run_builder(*args, timeout=120):
    return subprocess.run(
        [sys.executable, '-B', str(ROOT / 'scripts' / 'research' / 'l2_zone_build.py'),
         *args], capture_output=True, text=True, timeout=timeout)


def test_builder_merges_windows_writes_atomically_and_skips_on_rerun(tmp_path):
    from backend_nautilus.analysis.setup_lab import l2_windows
    data, root = _builder_fixture(tmp_path / 'base')
    out = tmp_path / 'features'
    args = ['--l2-root', str(root), '--data-dir', str(data),
            '--from', '2026-10-05', '--to', '2026-10-05',
            '--out', str(out), '--workers', '1',
            '--min-free-ram-gb', '0', '--max-seconds', '120']
    first = _run_builder(*args)
    assert (first.returncode, first.stderr) == (0, ''), first.stdout
    parquet = out / '2026-10-05.parquet'
    manifest_path = out / '2026-10-05.manifest.json'
    assert parquet.is_file() and manifest_path.is_file()
    assert not list(out.glob('*.tmp*'))
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    assert manifest['day'] == '2026-10-05'
    assert manifest['l2_roots'] == [str(root.resolve())]
    assert manifest['data_dir'] == str(data.resolve())
    # Minute 3 decision t=179s window [59s,179s]; minute 4 [119s,239s]
    # overlap and merge into [59s,239s] inclusive -> 181 unique seconds.
    assert manifest['windows'] == [[L2_DAY_MS + 59_000, L2_DAY_MS + 239_000]]
    table = pq.read_table(parquet)
    rows = table.to_pylist()
    assert len(rows) == 181
    stamps = [row['ts_ms'] for row in rows]
    assert stamps == list(range(L2_DAY_MS + 59_000, L2_DAY_MS + 239_000 + 1000, 1000))
    assert len(set(stamps)) == len(stamps)
    assert all(row['usable'] for row in rows)

    # Builder output equals direct l2_windows rows for the merged window.
    direct = l2_windows.l2_window_rows(root, manifest['windows'])
    assert len(direct) == len(rows)
    for expected, actual in zip(direct, rows):
        for name in l2_windows.COLUMNS:
            if isinstance(expected[name], float) and math.isnan(expected[name]):
                assert math.isnan(actual[name]), name
            else:
                assert actual[name] == expected[name], name

    # Merged features at decision seconds equal separate per-event windows on
    # the trigger columns (age is relative to where a read starts).
    trigger_cols = ('ts_ms', 'mid', 'spread_bps',
                    'bid_depth_10bps', 'ask_depth_10bps', 'imbalance_10bps',
                    'bid_depth_10bps_change_60s', 'ask_depth_10bps_change_60s',
                    'usable')
    unmerged = l2_windows.l2_window_rows(root, [
        [L2_DAY_MS + 59_000, L2_DAY_MS + 179_000],
        [L2_DAY_MS + 119_000, L2_DAY_MS + 239_000],
    ])
    by_ts = {row['ts_ms']: row for row in unmerged}
    for decision in (L2_DAY_MS + 179_000, L2_DAY_MS + 239_000):
        merged = next(row for row in rows if row['ts_ms'] == decision)
        for name in trigger_cols:
            assert merged[name] == by_ts[decision][name], name

    # Same inputs -> day skipped and file not rewritten.
    before = (parquet.read_bytes(), parquet.stat().st_mtime_ns)
    second = _run_builder(*args)
    assert (second.returncode, second.stderr) == (0, '')
    assert 'skipped' in second.stdout.lower()
    assert (parquet.read_bytes(), parquet.stat().st_mtime_ns) == before


def test_s7_arriving_day_gap_report_invalidates_resume(tmp_path):
    data, root = _builder_fixture(tmp_path / 'base')
    bars = flat_bars(105.)
    bars[-1] = val_bar()
    save_day(data, L2_DAY, bars)
    end = L2_DAY_MS + 86_400_000
    _write_raw_l2(root, [
        _checkpoint(end - 160_000, 1, BIDS, ASKS),
        _checkpoint(end - 30_000, 1, BIDS, ASKS),
    ])
    out = tmp_path / 'out'
    args = ('--l2-root', str(root), '--data-dir', str(data),
            '--from', str(L2_DAY), '--to', str(L2_DAY),
            '--out', str(out), '--min-free-ram-gb', '0')
    first = _run_builder(*args)
    assert first.returncode == 0, first.stderr
    artifact = out / f'{L2_DAY}.parquet'
    assert pq.read_table(artifact).to_pylist()[-1]['usable']

    tomorrow = str(L2_DAY + timedelta(days=1))
    report = root / 'btcusdt' / 'depth_l2_raw' / 'reports' / tomorrow / '_done.json'
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({
        'day': tomorrow, 'seed_source': 'prev_day_snapshot',
        'gaps': [{'day': tomorrow, 'start': end - 2000, 'end': end + 10000,
                  'reason': 'snapshot_reseed'}],
    }), encoding='utf-8')
    second = _run_builder(*args)
    assert second.returncode == 0, second.stderr
    assert 'built' in second.stdout
    assert not pq.read_table(artifact).to_pylist()[-1]['usable']


def test_builder_first_root_with_day_wins_without_mixing(tmp_path):
    data, root = _builder_fixture(tmp_path / 'base')
    alt = tmp_path / 'alt'
    alt_bids = {199.99: 2.0, 199.90: 4.0}
    alt_asks = {200.01: 1.0, 200.10: 3.0}
    _write_raw_l2(alt, [_checkpoint(L2_START - 10_000, 1, alt_bids, alt_asks)])
    empty_root = tmp_path / 'empty_root'
    (empty_root / 'btcusdt' / 'depth_l2_raw' / 'diff').mkdir(parents=True)
    (empty_root / 'btcusdt' / 'depth_l2_raw' / 'checkpoint').mkdir(parents=True)

    out = tmp_path / 'out_alt'
    result = _run_builder('--l2-root', str(alt), '--l2-root', str(root),
                          '--data-dir', str(data), '--from', '2026-10-05',
                          '--to', '2026-10-05', '--out', str(out),
                          '--workers', '1', '--min-free-ram-gb', '0',
                          '--max-seconds', '120')
    assert (result.returncode, result.stderr) == (0, ''), result.stdout
    manifest = json.loads((out / '2026-10-05.manifest.json').read_text('utf-8'))
    assert manifest['selected_l2_root'] == str(alt.resolve())
    rows = pq.read_table(out / '2026-10-05.parquet').to_pylist()
    assert all(row['mid'] == pytest.approx(200.0) for row in rows)

    out2 = tmp_path / 'out_second'
    result2 = _run_builder('--l2-root', str(empty_root), '--l2-root', str(root),
                           '--data-dir', str(data), '--from', '2026-10-05',
                           '--to', '2026-10-05', '--out', str(out2),
                           '--workers', '1', '--min-free-ram-gb', '0',
                           '--max-seconds', '120')
    assert (result2.returncode, result2.stderr) == (0, ''), result2.stdout
    manifest2 = json.loads((out2 / '2026-10-05.manifest.json').read_text('utf-8'))
    assert manifest2['selected_l2_root'] == str(root.resolve())
    rows2 = pq.read_table(out2 / '2026-10-05.parquet').to_pylist()
    assert all(row['mid'] == pytest.approx(100.0) for row in rows2)
