"""Hourly model history, backfill and virtual position records (display only).

Nothing here trades. ``approved_for_trading`` is always false and virtual
positions/trades are explicitly labelled ``virtual``.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from pathlib import Path

import numpy as np
import pandas as pd

import ms_core as core
import ms_inputs as inputs
from ms_inputs import DAY, HOUR, T0

MODEL_HISTORY_FILENAME = "model_history.jsonl"
MODEL_POSITIONS_FILENAME = "model_positions.jsonl"
HISTORY_RETENTION_HOURS = 24 * 60  # at least 60 days kept
DEFAULT_BACKFILL_HOURS = 168
MAX_BACKFILL_HOURS = 168
FORECAST_HORIZONS = (8, 24, 72)
VIRTUAL_COST_BPS = 6.5


def iso(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def _finite(value) -> float | None:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def round_num(value, digits: int = 4):
    f = _finite(value)
    return None if f is None else round(f, digits)


def _ts_ms(value) -> int | None:
    if value is None:
        return None
    try:
        ts = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(ts):
        return None
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return int(ts.value // 1_000_000)


def hour_ts_ms(index: int) -> int:
    return int(T0 + (int(index) + 1) * HOUR)


def hourly_volatility(pc) -> np.ndarray:
    """Trailing hourly log-return std, same as reference model.py ``vol``."""
    series = pd.Series(np.asarray(pc, dtype=float))
    return series.pipe(np.log).diff().rolling(720, min_periods=600).std().to_numpy()


def _pred_value(pred_row, key: str) -> float | None:
    try:
        value = pred_row[key]
    except (KeyError, TypeError, IndexError):
        return None
    return _finite(value)


def forecast_percent(pred_row, vol, horizon: int) -> float | None:
    """Forecast percent for one horizon.

    Formula: ((ridge + mean(5 tree seeds)) / 2) * trailing_hourly_volatility *
    sqrt(horizon) * 100.
    """
    v = _finite(vol)
    if v is None:
        return None
    ridge = _pred_value(pred_row, f"base_dom|{horizon}|ridge")
    trees = [_pred_value(pred_row, f"base_dom|{horizon}|gbm{s}") for s in range(5)]
    if ridge is None or any(t is None for t in trees):
        return None
    mean_pred = (ridge + sum(trees) / 5.0) / 2.0
    return round(mean_pred * v * math.sqrt(horizon) * 100.0, 4)


def forecasts_from_predrow(pred_row, vol) -> dict:
    return {f"{h}h": forecast_percent(pred_row, vol, h) for h in FORECAST_HORIZONS}


def delta_ratio_24h(T: np.ndarray, i: int) -> float | None:
    if i < 23:
        return None
    window = np.asarray(T[i - 23:i + 1], dtype=float)
    if window.shape[0] != 24 or not np.isfinite(window).all():
        return None
    buys = float(window[:, :4].sum())
    sells = float(window[:, 4:].sum())
    return round((buys - sells) / (buys + sells + 1e-9), 6)


def compact_inputs(z: dict, dom: pd.DataFrame, i: int, *, price=None) -> dict:
    """Compact set of observed inputs shown to the user (null when missing)."""
    out = dict.fromkeys(
        ("large_trade_delta_btc", "small_trade_delta_btc", "delta_ratio_24h",
         "dom_imbalance_1pct", "dom_imbalance_2pct", "open_interest", "funding_bps",
         "top_trader_ratio", "global_ratio", "prior_day_vpoc",
         "prior_day_vpoc_distance_pct"),
    )
    T = z.get("T")
    if T is not None and 0 <= i < len(T):
        row = np.asarray(T[i], dtype=float)
        if np.isfinite(row[[2, 3, 6, 7]]).all():
            out["large_trade_delta_btc"] = round_num(
                (row[2] + row[3]) - (row[6] + row[7]), 6)
        if np.isfinite(row[[0, 4]]).all():
            out["small_trade_delta_btc"] = round_num(row[0] - row[4], 6)
        out["delta_ratio_24h"] = delta_ratio_24h(T, i)
    if dom is not None and 0 <= i < len(dom):
        row = dom.iloc[i]
        for band, key in ((1, "dom_imbalance_1pct"), (2, "dom_imbalance_2pct")):
            bid = _finite(row.get(f"b{band}"))
            ask = _finite(row.get(f"a{band}"))
            if bid is not None and ask is not None and (bid + ask) != 0:
                out[key] = round((bid - ask) / (bid + ask), 6)
    M = z.get("M")
    if M is not None and 0 <= i < len(M):
        row = np.asarray(M[i], dtype=float)
        if np.isfinite(row[0]):
            out["open_interest"] = round_num(row[0], 4)
        if len(row) > 1 and np.isfinite(row[1]):
            out["top_trader_ratio"] = round_num(row[1], 4)
        if len(row) > 2 and np.isfinite(row[2]):
            out["global_ratio"] = round_num(row[2], 4)
    F = z.get("F")
    if F is not None and 0 <= i < len(F) and np.isfinite(F[i]):
        out["funding_bps"] = round_num(F[i], 4)
    lev = z.get("lev")
    day = i // 24
    if lev is not None and day >= 1 and day - 1 < len(lev):
        vpoc = _finite(lev[day - 1][2])
        if vpoc is not None:
            out["prior_day_vpoc"] = round_num(vpoc, 4)
            p = _finite(price)
            if p is not None and vpoc != 0:
                out["prior_day_vpoc_distance_pct"] = round_num(
                    (p - vpoc) / vpoc * 100.0, 4)
    return out


def history_record(ctx, i: int, *, source: str, history_decisions: dict | None = None) -> dict:
    """Build one hourly record from an already-computed causal context."""
    i = int(i)
    t = ctx.t
    ts = t[i]
    month = core.month_of(ts)
    if ctx.month_status:
        model_state = ctx.month_status.get(month, "missing")
    else:
        model_state = "ok" if month in (ctx.models or {}) else "missing"
    model_ok = model_state == "ok" and month in (ctx.models or {})

    q = ctx.q
    reasons = list(core.gate(q["trades_ok"], q["depth_ok"], q["klines_ok"], i))
    if not bool(q["depth_ok"][i]) and "last_hour_lacks_depth" not in reasons:
        reasons.append("last_hour_lacks_depth")
    if not model_ok:
        reasons.append("model_not_available_for_month")

    klines_ok = bool(q["klines_ok"][i])
    price_close = round_num(ctx.z["pc"][i], 4) if klines_ok else None
    price_high = round_num(ctx.z["hi"][i], 4) if klines_ok else None
    price_low = round_num(ctx.z["lo"][i], 4) if klines_ok else None
    if klines_ok and price_close is None:
        reasons.append("last_hour_lacks_price")
    raw_price = ctx.z["pc"][i] if (klines_ok and price_close is not None) else None
    observed = compact_inputs(ctx.z, ctx.dom, i, price=raw_price)

    percentile = None
    raw_percentile = None
    if not reasons:
        raw_percentile = core.percentile_at(ctx.state.signal, t, i)
        if raw_percentile is None or not np.isfinite(raw_percentile):
            reasons.append("insufficient_percentile_window")
        else:
            percentile = round(float(raw_percentile), 4)
    status = "ok" if not reasons and percentile is not None else "not_available"
    if status == "ok":
        label = core.label(raw_percentile)
        contributions = core.contributions(
            ctx.models[month], ctx.built.X.to_numpy()[i], ctx.Q, i)
        vol = ctx.vol[i] if i < len(ctx.vol) else None
        forecasts = forecasts_from_predrow(ctx.Q.iloc[i], vol)
    else:
        percentile = None
        label = None
        contributions = None
        forecasts = {"8h": None, "24h": None, "72h": None}

    state = ctx.state
    pos = int(np.searchsorted(state.idx, i, side="right") - 1)
    decision = {
        "decision_ts": None, "execution_ts": None,
        "decision_score_percentile": None, "decision_status": None,
        "target_exposure": None, "previous_exposure": None,
        "rules": None, "decision_model_month": None,
    }
    if pos >= 0:
        d = int(state.idx[pos])
        dec_ts = iso(t[d])
        hrow = history_decisions.get(dec_ts) if history_decisions else None
        if hrow is not None:
            decision = {
                "decision_ts": hrow.get("decision_ts", dec_ts),
                "execution_ts": hrow.get("execution_ts"),
                "decision_score_percentile": round_num(
                    hrow.get("decision_score_percentile"), 4),
                "decision_status": hrow.get("decision_status"),
                "target_exposure": round_num(hrow.get("target_exposure"), 6),
                "previous_exposure": round_num(hrow.get("previous_exposure"), 6),
                "rules": dict(hrow.get("rules") or {}),
                "decision_model_month": hrow.get("model_month"),
            }
        else:
            decision_ts = dec_ts
            execution_ts = iso(core.decision_times(t[d])["execution"])
            pctd = float(state.pct[pos]) * 100.0
            rules_arr = state.rules[:, pos]
            decision = {
                "decision_ts": decision_ts,
                "execution_ts": execution_ts,
                "decision_score_percentile": round_num(pctd, 4),
                "decision_status": "applied" if np.isfinite(pctd) else "held_no_data",
                "target_exposure": round_num(state.exposure[pos], 6),
                "previous_exposure": (
                    round_num(state.exposure[pos - 1], 6) if pos > 0 else 0.0),
                "rules": {
                    "long": int((rules_arr > 0).sum()),
                    "short": int((rules_arr < 0).sum()),
                    "flat": int((rules_arr == 0).sum()),
                },
                "decision_model_month": core.month_of(t[d]),
            }

    return {
        "approved_for_trading": False,
        "hour_ts": iso(ts),
        "source": source,
        "generated_at": getattr(ctx, "generated_at", None),
        "score_status": status,
        "reason": reasons,
        "score_percentile": percentile,
        "label": label,
        "price_close": price_close,
        "price_high": price_high,
        "price_low": price_low,
        "forecasts": forecasts,
        "contributions_ridge": contributions,
        "decision_ts": decision["decision_ts"],
        "execution_ts": decision["execution_ts"],
        "decision_score_percentile": decision["decision_score_percentile"],
        "decision_status": decision["decision_status"],
        "target_exposure": decision["target_exposure"],
        "previous_exposure": decision["previous_exposure"],
        "rules": decision["rules"],
        "decision_model_month": decision["decision_model_month"],
        "model_month": month,
        "inputs": observed,
    }


def read_history(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def merge_history(path: str | Path, new_records: list[dict], *,
                  retention_hours: int = HISTORY_RETENTION_HOURS) -> dict:
    """Atomic keyed-by-hour merge. A live record is never overwritten by a recalculation."""
    path = Path(path)
    by_hour: dict[int, dict] = {}
    for row in read_history(path):
        ms = _ts_ms(row.get("hour_ts"))
        if ms is not None:
            by_hour[ms] = row
    for row in new_records:
        if not isinstance(row, dict):
            continue
        ms = _ts_ms(row.get("hour_ts"))
        if ms is None:
            continue
        record = dict(row)
        record["approved_for_trading"] = False
        existing = by_hour.get(ms)
        if existing is not None:
            if existing.get("source") == "live" and record.get("source") != "live":
                continue
        by_hour[ms] = record
    if by_hour:
        newest = max(by_hour)
        cutoff = newest - int(retention_hours) * HOUR
        by_hour = {ms: row for ms, row in by_hour.items() if ms >= cutoff}
    lines = []
    for ms in sorted(by_hour):
        row = dict(by_hour[ms])
        row["approved_for_trading"] = False
        lines.append(json.dumps(row, allow_nan=False))
    text = "".join(line + "\n" for line in lines)
    core.write_text(path, text)
    return {"records": len(lines), "path": str(path)}


def merge_positions(path: str | Path, new_records: list[dict], *,
                    retention_hours: int = HISTORY_RETENTION_HOURS) -> dict:
    path = Path(path)
    by_decision: dict[int, dict] = {}
    for row in read_history(path):
        ms = _ts_ms(row.get("decision_ts"))
        if ms is not None:
            by_decision[ms] = row
    for row in new_records:
        if not isinstance(row, dict):
            continue
        ms = _ts_ms(row.get("decision_ts"))
        if ms is None:
            continue
        record = dict(row)
        record["approved_for_trading"] = False
        record["virtual"] = True
        by_decision[ms] = record
    if by_decision:
        newest = max(by_decision)
        cutoff = newest - int(retention_hours) * HOUR
        by_decision = {ms: row for ms, row in by_decision.items() if ms >= cutoff}
    lines = []
    for ms in sorted(by_decision):
        row = dict(by_decision[ms])
        row["approved_for_trading"] = False
        row["virtual"] = True
        lines.append(json.dumps(row, allow_nan=False))
    text = "".join(line + "\n" for line in lines)
    core.write_text(path, text)
    return {"records": len(lines), "path": str(path)}


def history_decisions(path: str | Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in read_history(path):
        ts = row.get("decision_ts")
        if isinstance(ts, str):
            out[ts] = row
    return out


def validate_backfill_hours(hours) -> int:
    try:
        n = int(hours)
    except (TypeError, ValueError):
        raise ValueError("backfill hours must be an integer") from None
    if not (1 <= n <= MAX_BACKFILL_HOURS):
        raise ValueError(f"backfill hours must be in 1..{MAX_BACKFILL_HOURS}")
    return n


def parse_backfill_hours(value: str) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("backfill hours must be an integer") from None
    if not (1 <= n <= MAX_BACKFILL_HOURS):
        raise argparse.ArgumentTypeError(
            f"backfill hours must be in 1..{MAX_BACKFILL_HOURS}")
    return n


def target_hour_indices(end: int, hours: int) -> list[int]:
    end = max(0, int(end))
    return list(range(max(0, end - int(hours)), end))


def missing_target_indices(path: str | Path, end: int, hours: int) -> list[int]:
    existing = {_ts_ms(row.get("hour_ts")) for row in read_history(path)}
    existing.discard(None)
    return [i for i in target_hour_indices(end, hours) if hour_ts_ms(i) not in existing]


def month_model_status(models_dir: str | Path, month: str, features: list[str]) -> str:
    folder = Path(models_dir) / month
    manifest = folder / "manifest.json"
    if not manifest.is_file():
        return "missing"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return "mismatch"
    if data.get("month") != month or data.get("features") != list(features):
        return "mismatch"
    return "ok"


def load_models_for_months(models_dir: str | Path, months, features: list[str]):
    models: dict[str, dict] = {}
    statuses: dict[str, str] = {}
    for month in sorted(set(months)):
        status = month_model_status(models_dir, month, features)
        if status == "missing":
            statuses[month] = "missing"
            continue
        if status == "mismatch":
            statuses[month] = "missing"
            continue
        try:
            models[month] = core.load_models(Path(models_dir), month, list(features))
            statuses[month] = "ok"
        except (core.ModelMismatch, ImportError):
            statuses[month] = "missing"
    return models, statuses


def execution_price_from_klines(src, execution_ms: int, cache: dict | None = None):
    """Open of the 1m kline starting at execution_ts, from local klines only."""
    day = pd.Timestamp(int(execution_ms), unit="ms").strftime("%Y-%m-%d")
    frame = None
    if cache is not None and day in cache:
        frame = cache[day]
    else:
        candidates = [
            Path(src.research) / "klines_1m" / f"{day}.parquet",
            Path(src.data_root) / "data" / "btcusdt" / "klines_1m" / f"{day}.parquet",
        ]
        for path in candidates:
            if path.is_file():
                try:
                    frame = pd.read_parquet(path)
                except (OSError, ValueError):
                    frame = None
                if frame is not None:
                    break
        if cache is not None:
            cache[day] = frame
    if frame is None or "open" not in frame.columns:
        return None
    time_col = "open_time" if "open_time" in frame.columns else frame.columns[0]
    try:
        stamps = frame[time_col].astype("int64").to_numpy()
    except (TypeError, ValueError):
        return None
    rows = np.flatnonzero(stamps == int(execution_ms))
    if not rows.size:
        return None
    value = _finite(frame["open"].to_numpy()[rows[0]])
    return value


_SEG_RE = re.compile(r"^seg-(\d+)-(\d+)\.parquet$")


def _local_tape_segments(day_dir: Path, cache: dict | None = None):
    if cache is not None:
        key = ("seg_meta", str(day_dir))
        if key in cache:
            return cache[key]
    result = []
    try:
        names = sorted(os.listdir(day_dir))
    except OSError:
        names = []
    try:
        import pyarrow.parquet as pq
    except ImportError:
        pq = None
    for name in names:
        match = _SEG_RE.match(name)
        if not match:
            continue
        path = day_dir / name
        try:
            if pq is not None:
                metadata = pq.ParquetFile(path).metadata
                idx = metadata.schema.names.index("timestamp")
                stats = metadata.row_group(0).column(idx).statistics
                if stats is not None and stats.has_min_max:
                    ts_min, ts_max = int(stats.min), int(stats.max)
                else:
                    stamps = pd.read_parquet(path, columns=["timestamp"])["timestamp"]
                    ts_min, ts_max = int(stamps.min()), int(stamps.max())
            else:
                stamps = pd.read_parquet(path, columns=["timestamp"])["timestamp"]
                ts_min, ts_max = int(stamps.min()), int(stamps.max())
        except Exception:
            try:
                stamps = pd.read_parquet(path, columns=["timestamp"])["timestamp"]
                ts_min, ts_max = int(stamps.min()), int(stamps.max())
            except Exception:
                continue
        result.append((int(match.group(1)), int(match.group(2)), ts_min, ts_max, path))
    result.sort(key=lambda item: (item[0], item[1]))
    if cache is not None:
        cache[("seg_meta", str(day_dir))] = result
    return result


def execution_price_from_local_trades(src, execution_ms: int, cache: dict | None = None):
    """First trade at or after execution_ts from local tape/aggTrades (no network).

    This is the same minute-5 open definition as a 1m kline open; it fills the
    current hour before local kline files are written.
    """
    day = pd.Timestamp(int(execution_ms), unit="ms").strftime("%Y-%m-%d")
    day_dir = Path(src.data_root) / "data" / "btcusdt" / "aggTrades_tape" / day
    if day_dir.is_dir():
        seg_key = ("segments", str(day_dir))
        segments = cache.get(seg_key) if cache is not None else None
        if segments is None:
            try:
                segments = _local_tape_segments(day_dir, cache)
            except Exception:
                segments = []
            if cache is not None:
                cache[seg_key] = segments
        ordered = sorted(segments, key=lambda item: (item[2], item[0]))
        best: tuple[int, float] | None = None
        for _first, _last, ts_min, ts_max, path in ordered:
            if ts_max < execution_ms:
                continue
            if best is not None and ts_min > best[0]:
                break
            try:
                frame = pd.read_parquet(path, columns=["timestamp", "price"])
            except (OSError, ValueError):
                continue
            stamps = frame["timestamp"].astype("int64").to_numpy()
            mask = stamps >= int(execution_ms)
            if not mask.any():
                continue
            rows = np.flatnonzero(mask)
            j = rows[int(np.argmin(stamps[rows]))]
            price = _finite(frame["price"].to_numpy()[j])
            if price is None:
                continue
            candidate = (int(stamps[j]), price)
            if best is None or candidate[0] < best[0]:
                best = candidate
        if best is not None:
            return best[1]
    agg_path = Path(src.data_root) / "data" / "btcusdt" / "aggTrades" / f"{day}.parquet"
    if agg_path.is_file():
        key = ("agg", str(agg_path))
        frame = cache.get(key) if cache is not None else None
        if frame is None and (cache is None or key not in cache):
            try:
                frame = pd.read_parquet(agg_path, columns=["timestamp", "price"])
            except (OSError, ValueError):
                frame = None
            if cache is not None:
                cache[key] = frame
        if frame is not None:
            stamps = frame["timestamp"].astype("int64").to_numpy()
            mask = stamps >= int(execution_ms)
            if mask.any():
                rows = np.flatnonzero(mask)
                j = rows[int(np.argmin(stamps[rows]))]
                return _finite(frame["price"].to_numpy()[j])
    return None


def positions_for_window(src, ctx, history_decisions_map: dict | None, end: int, *,
                         window_hours: int = DEFAULT_BACKFILL_HOURS) -> list[dict]:
    end = int(min(int(end), len(ctx.t)))
    if end <= 0:
        return []
    window_start = ctx.t[end - 1] - pd.Timedelta(hours=int(window_hours))
    history_map = history_decisions_map or {}
    state = ctx.state
    F = ctx.z["F"]
    kline_cache: dict = {}
    trade_cache: dict = {}
    records = []
    for pos in range(len(state.idx)):
        d = int(state.idx[pos])
        if d >= end:
            continue
        ts = ctx.t[d]
        dec_iso = iso(ts)
        if ts < window_start and dec_iso not in history_map:
            continue
        hrow = history_map.get(dec_iso)
        times = core.decision_times(ts)
        exec_ts = times["execution"]
        exec_ms = int(pd.Timestamp(exec_ts).value // 1_000_000)
        price = execution_price_from_klines(src, exec_ms, cache=kline_cache)
        if price is None:
            price = execution_price_from_local_trades(src, exec_ms, cache=trade_cache)
        if price is None:
            o5 = ctx.z.get("o5")
            if o5 is not None and d + 1 < len(o5):
                fallback = _finite(o5[d + 1])
                if fallback is not None:
                    price = fallback
        if hrow is not None:
            decision_ts = hrow.get("decision_ts", dec_iso)
            execution_ts = hrow.get("execution_ts", iso(exec_ts))
            exposure_before = round_num(hrow.get("previous_exposure"), 6)
            exposure_after = round_num(hrow.get("target_exposure"), 6)
            decision_pct = round_num(hrow.get("decision_score_percentile"), 4)
            decision_status = hrow.get("decision_status")
            rules = dict(hrow.get("rules") or {})
            model_month = hrow.get("model_month")
        else:
            decision_ts = dec_iso
            execution_ts = iso(exec_ts)
            exposure_before = (
                round_num(state.exposure[pos - 1], 6) if pos > 0 else 0.0)
            exposure_after = round_num(state.exposure[pos], 6)
            pctd = float(state.pct[pos]) * 100.0
            decision_pct = round_num(pctd, 4)
            decision_status = "applied" if np.isfinite(pctd) else "held_no_data"
            rules_arr = state.rules[:, pos]
            rules = {
                "long": int((rules_arr > 0).sum()),
                "short": int((rules_arr < 0).sum()),
                "flat": int((rules_arr == 0).sum()),
            }
            model_month = core.month_of(ts)
        next_d = (int(state.idx[pos + 1])
                  if pos + 1 < len(state.idx) and int(state.idx[pos + 1]) < end else None)
        start = d + 2
        stop = min((next_d + 2) if next_d is not None else len(F), len(F), end)
        if start < stop:
            vals = np.asarray(F[start:stop], dtype=float)
            if np.isfinite(vals).all():
                funding = round(float(vals.sum()), 4)
            else:
                funding = None
        else:
            funding = 0.0
        records.append({
            "approved_for_trading": False,
            "virtual": True,
            "decision_ts": decision_ts,
            "execution_ts": execution_ts,
            "execution_price": round_num(price, 4) if price is not None else None,
            "exposure_before": exposure_before,
            "exposure_after": exposure_after,
            "rules": rules,
            "decision_score_percentile": decision_pct,
            "decision_status": decision_status,
            "model_month": model_month,
            "funding_bps": funding,
        })
    return records


def update_positions(src, ctx, history_map: dict, end: int, *,
                     window_hours: int = DEFAULT_BACKFILL_HOURS) -> int:
    records = positions_for_window(src, ctx, history_map, end, window_hours=window_hours)
    merge_positions(Path(src.state) / MODEL_POSITIONS_FILENAME, records)
    return len(records)


def build_backfill_context(src, now_ms: int, target_indices):
    research = pd.read_parquet(src.results / "pred_v3.parquet", columns=core.COLUMNS)
    end = int((now_ms - T0) // HOUR)
    z, dom, q = inputs.assemble(src, end, now_ms)
    built = core.build_features(z, dom)
    t = built.t
    n = len(t)
    seam = min(research.index[-1], t[-1]) if len(research) else t[-1]
    blocked = np.zeros(n, bool)
    for j in np.flatnonzero(np.asarray((t > seam) & (t.hour % 4 == 0))):
        blocked[j] = bool(core.gate(q["trades_ok"], q["depth_ok"], q["klines_ok"], int(j)))
    t_arr = np.asarray(t)
    months_arr = np.array([core.month_of(ts) for ts in t])
    after = t_arr > seam
    months_after = sorted(set(months_arr[after].tolist())) if after.any() else []
    target_months = sorted({core.month_of(t[int(j)]) for j in target_indices
                            if 0 <= int(j) < n})
    models, statuses = load_models_for_months(
        src.state / "models", set(months_after) | set(target_months), list(built.X.columns))
    Q = research.reindex(index=t, columns=core.COLUMNS).astype("float64")
    for month in months_after:
        model = models.get(month)
        if model is None:
            continue
        mask = after & (months_arr == month)
        if mask.any():
            pred = core.predict_month(model, built.X[mask])
            Q.loc[t_arr[mask], core.COLUMNS] = pred[core.COLUMNS].to_numpy()
    for j in target_indices:
        j = int(j)
        if not (0 <= j < n) or t_arr[j] > seam:
            continue
        month = months_arr[j]
        model = models.get(month)
        if model is None:
            Q.iloc[j, :] = np.nan
        else:
            pred = core.predict_month(model, built.X.iloc[[j]])
            Q.iloc[j, :] = pred[core.COLUMNS].to_numpy()[0]
    state = core.run_rules(Q, z["pc"], t, blocked=blocked)
    ctx = type("Ctx", (), {})()
    ctx.t, ctx.z, ctx.dom, ctx.q, ctx.built, ctx.Q = t, z, dom, q, built, Q
    ctx.state, ctx.models, ctx.month_status = state, models, statuses
    ctx.vol = hourly_volatility(z["pc"])
    ctx.generated_at = iso(pd.Timestamp(now_ms, unit="ms"))
    ctx.end = end
    return ctx


def backfill(src, now_ms: int, hours: int = DEFAULT_BACKFILL_HOURS, *,
             context=None) -> dict:
    hours = validate_backfill_hours(hours)
    end = int((now_ms - T0) // HOUR)
    state_dir = Path(src.state)
    history_path = state_dir / MODEL_HISTORY_FILENAME
    missing = missing_target_indices(history_path, end, hours)
    summary = {
        "requested_hours": hours,
        "end_hour_ts": iso(pd.Timestamp(hour_ts_ms(end - 1), unit="ms")) if end > 0 else None,
        "missing_hours": len(missing),
        "filled": 0,
        "unavailable": 0,
        "records": len(read_history(history_path)),
        "positions": 0,
    }
    if not missing:
        return summary
    ctx = context if context is not None else build_backfill_context(src, now_ms, missing)
    history_map = history_decisions(state_dir / "history.jsonl")
    records = []
    for idx in missing:
        if idx >= len(ctx.t):
            continue
        record = history_record(ctx, idx, source="recalculated",
                                history_decisions=history_map)
        records.append(record)
    merged = merge_history(history_path, records)
    summary["filled"] = len(records)
    summary["unavailable"] = sum(1 for r in records if r["score_status"] != "ok")
    summary["records"] = merged["records"]
    summary["positions"] = update_positions(
        src, ctx, history_map, min(end, len(ctx.t)), window_hours=hours)
    return summary
