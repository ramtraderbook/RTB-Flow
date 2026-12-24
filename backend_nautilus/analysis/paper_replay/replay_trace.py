"""Run a fresh Replay Nautilus with an evaluation/trace observer.

This does NOT edit any Replay engine file: it wraps the strategy/evaluator
methods in-process for the duration of `scripts/run_backtest_nautilus.py::main`
and writes a deterministic JSONL trace used by the paper-vs-Replay comparator.
"""
from __future__ import annotations

import json
import math
import os
import sys
from typing import Any


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if hasattr(value, "value") and isinstance(getattr(value, "value"), (str, int, float, bool)):
        return _json_safe(value.value)
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    return str(value)


def _ops():
    return {
        ">": lambda a, b: a > b,
        "<": lambda a, b: a < b,
        ">=": lambda a, b: a >= b,
        "<=": lambda a, b: a <= b,
        "==": lambda a, b: a == b,
        "!=": lambda a, b: a != b,
    }


_ONLY_AT_CLOSE_MS = {"1D": 86_400_000, "4h": 14_400_000}
_ORDERING = {">", "<", ">=", "<="}


def _resolve_key(condition: Any, *, value_side: bool) -> tuple[str, str | None]:
    if value_side:
        raw = getattr(condition, "value_indicator", None)
        timeframe = getattr(condition, "value_timeframe", None)
    else:
        raw = getattr(condition, "indicator", None)
        timeframe = getattr(condition, "timeframe", None)
    if not isinstance(raw, str) or not raw:
        return "", None
    base = raw
    subfield = None
    if "." in raw:
        base, subfield = raw.split(".", 1)
    if timeframe:
        base = f"{base}_{timeframe}"
    return base, subfield


def _read_registry_value(bridge: Any, module: str, key: str, subfield: str | None) -> Any:
    if not key:
        return None
    try:
        value = bridge.get(module, key)
    except Exception:
        return None
    if value is None:
        return None
    if subfield:
        if not isinstance(value, dict):
            return None
        value = value.get(subfield)
        if value is None:
            return None
    return value


def _evaluate_condition_ro(condition: Any, bridge: Any, now_ms: float) -> bool:
    try:
        if bridge.get_module(getattr(condition, "module", "")) is None:
            return False
    except Exception:
        return False
    only = getattr(condition, "only_at_close", None)
    if only is not None:
        period = _ONLY_AT_CLOSE_MS.get(only) if isinstance(only, str) else None
        if period is None or now_ms is None:
            return False
        try:
            now_int = int(float(now_ms))
        except (TypeError, ValueError):
            return False
        if float(now_ms) != now_int or now_int % period != 0:
            return False
    base, subfield = _resolve_key(condition, value_side=False)
    module = str(getattr(condition, "module", ""))
    value = _read_registry_value(bridge, module, base, subfield)
    if value is None:
        return False
    value_indicator = getattr(condition, "value_indicator", None)
    if value_indicator is None:
        cond_value = getattr(condition, "value", None)
    else:
        if getattr(condition, "value_lag_evaluations", None) is not None:
            # Lag history is not reconstructed by this read-only observer.
            return False
        base2, subfield2 = _resolve_key(condition, value_side=True)
        cond_value = _read_registry_value(bridge, module, base2, subfield2)
        if cond_value is None:
            return False
    op_name = getattr(condition, "operator", None)
    op = _ops().get(op_name)
    if op is None:
        return False
    if op_name in _ORDERING and (isinstance(value, str) or isinstance(cond_value, str)):
        return False
    if value_indicator is not None and op_name in _ORDERING:
        for v in (value, cond_value):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                return False
    try:
        return bool(op(value, cond_value))
    except (TypeError, ValueError):
        return False


def _strategy_condition_state(strategy: Any, bridge: Any, now_ms: float) -> dict[str, Any]:
    required = {}
    for cond in (getattr(strategy, "required_conditions", None) or []):
        required[str(getattr(cond, "description", ""))] = _evaluate_condition_ro(cond, bridge, now_ms)
    optional = {}
    optional_cfg = getattr(strategy, "optional_conditions", None)
    optional_total_passed = 0
    min_required = 0
    if optional_cfg is not None:
        min_required = int(getattr(optional_cfg, "min_required", 0) or 0)
        for cond in (getattr(optional_cfg, "conditions", None) or []):
            met = _evaluate_condition_ro(cond, bridge, now_ms)
            optional[str(getattr(cond, "description", ""))] = met
            if met:
                optional_total_passed += 1
    required_all = all(required.values()) if required else True
    optional_ok = optional_total_passed >= min_required
    return {
        "required_met": required,
        "optional_met": optional,
        "full_condition": bool(required_all and optional_ok),
    }


def run_traced_replay(
    replay_argv: list[str],
    trace_path: str,
    *,
    span_start_ms: int | None = None,
    span_end_ms: int | None = None,
) -> int:
    """Run `scripts/run_backtest_nautilus.py` in-process with a JSONL trace.

    When `span_start_ms`/`span_end_ms` are given, the heavy feeds are bounded
    to that span (the cut private data dir only contains span aggTrades; the
    depth/raw-L2 reads are filtered to the same span so a two-UTC-day Replay
    does not process the whole calendar days).
    """
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(
                ctypes.windll.kernel32.GetCurrentProcess(), 0x4000,  # BELOW_NORMAL
            )
        except Exception:
            pass

    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        _entry_condition_registry_keys,
    )
    import scripts.run_backtest_nautilus as runner
    from backend_nautilus.backtest.data_loader import DataLoader
    import backend_nautilus.backtest.engine_runner as engine_runner_mod

    orig_load_depth = DataLoader.load_depth
    orig_iter_raw = engine_runner_mod.iter_raw_l2_engine_batches

    def _bounded_load_depth(self, date_from, date_to, symbol="btcusdt"):
        depths = orig_load_depth(self, date_from, date_to, symbol=symbol)
        if span_start_ms is None and span_end_ms is None:
            return depths
        lo = span_start_ms * 1_000_000 if span_start_ms is not None else -(1 << 63)
        hi = span_end_ms * 1_000_000 if span_end_ms is not None else (1 << 63)
        out = []
        for depth in depths:
            ts_ns = int(getattr(depth, "ts_event", getattr(depth, "ts_init", 0)) or 0)
            if lo <= ts_ns < hi:
                out.append(depth)
        return out

    def _bounded_iter_raw_l2_engine_batches(
        data_dir, symbol, date_from, date_to, sample_interval_ms=100,
    ):
        if span_start_ms is None and span_end_ms is None:
            return orig_iter_raw(
                data_dir, symbol, date_from, date_to,
                sample_interval_ms=sample_interval_ms,
            )
        from nautilus_trader.model.data import CustomData, DataType
        from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor
        from backend_nautilus.backtest.data_loader import _DAY_MS, _RAW_L2_SUB_WINDOW_MS
        from backend_nautilus.data.catalog_helpers import make_instrument
        from backend_nautilus.data.depth_data import RawL2Snapshot

        interval = int(sample_interval_ms)
        if interval <= 0:
            raise ValueError("sample_interval_ms debe ser > 0")
        loader = DataLoader(data_dir=str(data_dir))
        instrument = make_instrument()
        raw_l2_data_type = DataType(RawL2Snapshot)
        reconstructor = DepthL2Reconstructor(data_dir=str(data_dir), symbol=symbol)
        dates = loader._date_range(date_from, date_to)
        lo = int(span_start_ms)
        hi = int(span_end_ms)

        def _gen():
            global_prev = None
            for date_str in dates:
                day_start_ms = loader._day_start_ms(date_str)
                day_end_ms = day_start_ms + _DAY_MS
                window_start = day_start_ms
                while window_start < day_end_ms:
                    window_end = min(window_start + _RAW_L2_SUB_WINDOW_MS, day_end_ms)
                    if window_end <= lo or window_start >= hi:
                        # Keep an exact 1:1 batch-to-window slot for the outer
                        # chunked day loop; an empty batch adds nothing.
                        yield []
                        window_start = window_end
                        continue
                    reconstructor.load(window_start, window_end)
                    batch = []
                    sample_ts = window_start
                    while sample_ts < window_end:
                        if lo <= sample_ts < hi:
                            book = reconstructor.reconstruct_book_at(sample_ts)
                            sample = loader._raw_l2_snapshot_from_book(
                                book, instrument, RawL2Snapshot,
                            )
                            previous = (
                                global_prev if global_prev is not None
                                else sample_ts - interval
                            )
                            sample.reseed = reconstructor.has_reference_boundary(
                                previous, sample_ts,
                            )
                            batch.append(CustomData(
                                data_type=raw_l2_data_type, data=sample,
                            ))
                        global_prev = sample_ts
                        sample_ts += interval
                    yield batch
                    window_start = window_end

        return _gen()

    os.makedirs(os.path.dirname(os.path.abspath(trace_path)) or ".", exist_ok=True)
    trace_fh = open(trace_path, "w", encoding="utf-8", buffering=1)
    state: dict[str, Any] = {"last_sig": {}, "first": {}}

    def emit(row: dict[str, Any]) -> None:
        try:
            trace_fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False, default=str))
            trace_fh.write("\n")
        except Exception:
            pass

    orig_maybe = YAMLSignalStrategy._maybe_evaluate_on_change
    orig_eval = TriggerEvaluator.evaluate_strategy
    orig_limit = YAMLSignalStrategy._submit_native_limit_tif_entry
    orig_market = YAMLSignalStrategy._submit_native_market_entry

    def wrapped_maybe(self, now_ms, ts_event, price, *, discontinuity=False):
        result = orig_maybe(self, now_ms, ts_event, price, discontinuity=discontinuity)
        try:
            strategies = getattr(self, "_strategies", None) or {}
            bridge = getattr(getattr(self, "_trigger_evaluator", None), "registry", None)
            registry = getattr(getattr(self, "_config", None), "registry", None)
            if bridge is not None and registry is not None:
                for name, strategy in sorted(strategies.items()):
                    keys: set[str] = set()
                    for cond in (getattr(strategy, "required_conditions", None) or []):
                        keys.update(_entry_condition_registry_keys(cond))
                    opt = getattr(strategy, "optional_conditions", None)
                    if opt is not None:
                        for cond in (getattr(opt, "conditions", None) or []):
                            keys.update(_entry_condition_registry_keys(cond))
                    watched = tuple(sorted(keys))
                    values = {}
                    for key in watched:
                        try:
                            values[key] = _json_safe(registry.get(key))
                        except Exception:
                            values[key] = None
                    signature = json.dumps(values, sort_keys=True, ensure_ascii=False, default=str)
                    changed = (name not in state["first"]) or (state["last_sig"].get(name) != signature)
                    if not changed and not discontinuity:
                        continue
                    cond_state = _strategy_condition_state(strategy, bridge, now_ms)
                    state["first"][name] = True
                    state["last_sig"][name] = signature
                    position_open = bool(
                        getattr(self, "_current_position", None) is not None
                        or getattr(self, "_native_open_trade", None) is not None
                    )
                    emit({
                        "kind": "condition",
                        "ts_ms": int(now_ms),
                        "ts_event_ns": int(ts_event or 0),
                        "strategy": str(name),
                        "values": values,
                        "required_met": cond_state["required_met"],
                        "optional_met": cond_state["optional_met"],
                        "full_condition": cond_state["full_condition"],
                        "discontinuity": bool(discontinuity),
                        "position_open": position_open,
                        "price": _json_safe(price),
                    })
        except Exception as exc:
            emit({"kind": "trace_error", "where": "condition", "error": f"{type(exc).__name__}: {exc}"})
        return result

    def wrapped_eval(self, strategy, context, now_ms):
        result = orig_eval(self, strategy, context, now_ms)
        try:
            emit({
                "kind": "evaluation",
                "ts_ms": int(now_ms),
                "strategy": str(getattr(strategy, "name", "?")),
                "signal": str(getattr(result, "signal", "HOLD")),
                "required_met": _json_safe(dict(getattr(result, "required_met", {}) or {})),
                "optional_met": _json_safe(dict(getattr(result, "optional_met", {}) or {})),
                "optional_passed": int(getattr(result, "optional_passed", 0) or 0),
                "convergence_score": int(getattr(result, "convergence_score", 0) or 0),
                "all_conditions_met": bool(getattr(result, "all_conditions_met", False)),
                "macro_entry_decision": _json_safe(getattr(result, "macro_entry_decision", None)),
            })
        except Exception as exc:
            emit({"kind": "trace_error", "where": "evaluation", "error": f"{type(exc).__name__}: {exc}"})
        return result

    def _wrap_submit(orig_fn, fn_label):
        def wrapped(self, sig, side, qty, *args, **kwargs):
            meta = dict(getattr(self, "_pending_native_entry", None) or {})
            result = orig_fn(self, sig, side, qty, *args, **kwargs)
            try:
                pending_after = getattr(self, "_pending_native_entry", None)
                cid = None
                if isinstance(pending_after, dict):
                    cid = pending_after.get("client_order_id")
                if cid is None:
                    cid = meta.get("client_order_id")
                side_val = getattr(getattr(sig, "type", None), "value", None)
                if side_val is None:
                    side_val = str(getattr(sig, "type", ""))
                if side_val in ("LONG", "SHORT"):
                    side_out = str(side_val)
                else:
                    side_out = "LONG" if str(side_val) in ("BUY", "LONG") else "SHORT"
                emit({
                    "kind": "entry_submit",
                    "fn": fn_label,
                    "ts_ms": int(meta.get("submit_time") or meta.get("intended_time") or 0),
                    "decision_time_ms": int(meta["intended_time"]) if meta.get("intended_time") is not None else None,
                    "decision_price": _json_safe(meta.get("intended_price")),
                    "submit_time_ms": int(meta["submit_time"]) if meta.get("submit_time") is not None else None,
                    "submit_price": _json_safe(meta.get("submit_price")),
                    "side": side_out,
                    "result": bool(result),
                    "outcome": _json_safe(getattr(self, "_native_entry_submit_outcome", None)),
                    "client_order_id": str(cid) if cid is not None else None,
                    "strategy": str(getattr(sig, "strategy_name", "")),
                })
            except Exception as exc:
                emit({"kind": "trace_error", "where": "entry_submit", "error": f"{type(exc).__name__}: {exc}"})
            return result
        return wrapped

    old_argv = list(sys.argv)
    sys.argv = ["scripts/run_backtest_nautilus.py", *replay_argv]
    YAMLSignalStrategy._maybe_evaluate_on_change = wrapped_maybe
    TriggerEvaluator.evaluate_strategy = wrapped_eval
    YAMLSignalStrategy._submit_native_limit_tif_entry = _wrap_submit(orig_limit, "limit_tif")
    YAMLSignalStrategy._submit_native_market_entry = _wrap_submit(orig_market, "market")
    if span_start_ms is not None or span_end_ms is not None:
        DataLoader.load_depth = _bounded_load_depth
        engine_runner_mod.iter_raw_l2_engine_batches = _bounded_iter_raw_l2_engine_batches
    code = 0
    try:
        try:
            runner.main()
        except SystemExit as exc:
            if isinstance(exc.code, int):
                code = exc.code
            elif exc.code is None:
                code = 0
            else:
                code = 1
    finally:
        DataLoader.load_depth = orig_load_depth
        engine_runner_mod.iter_raw_l2_engine_batches = orig_iter_raw
        YAMLSignalStrategy._maybe_evaluate_on_change = orig_maybe
        TriggerEvaluator.evaluate_strategy = orig_eval
        YAMLSignalStrategy._submit_native_limit_tif_entry = orig_limit
        YAMLSignalStrategy._submit_native_market_entry = orig_market
        sys.argv = old_argv
        trace_fh.close()
    return code
