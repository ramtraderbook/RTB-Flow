"""Run a fresh Replay Nautilus with the shared read-only trace observer.

This does NOT edit any Replay engine file: it wraps the strategy/evaluator
methods in-process for the duration of `scripts/run_backtest_nautilus.py::main`
and writes a compact trace used by the paper-vs-Replay comparator.

Optional `forced_entries` replays paper entries as given (only exits are later
compared): normal strategy signals are suppressed, forced entries are injected
at their paper exchange instants when flat, and skipped overlaps are traced.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

from .observer import SessionObserver, TraceWriter, install_observer

_LOGGER = logging.getLogger("analysis.paper_replay.replay_trace")


def run_traced_replay(
    replay_argv: list[str],
    trace_path: str,
    *,
    span_start_ms: int | None = None,
    span_end_ms: int | None = None,
    l2_depth_levels: int | None = None,
    forced_entries: list[dict[str, Any]] | None = None,
) -> int:
    """Run `scripts/run_backtest_nautilus.py` in-process with a trace."""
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
    )
    from backend_nautilus.signals.models import EvaluationResult, MacroEntryDecision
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
            # Forced entries never processed before end of tape are marked skipped.
            if forced_state is not None:
                _emit_remaining_forced_skips()

        return _gen()

    writer = TraceWriter(trace_path)
    observer = SessionObserver(
        writer, side="replay", l2_depth_levels=l2_depth_levels,
    )
    forced_state: dict[str, Any] | None = None
    forced_restore: list[tuple[Any, str, Any, bool]] = []

    def _emit_forced_event(event: dict[str, Any]) -> None:
        try:
            writer.emit(event)
        except Exception as exc:
            observer.fail("forced_event", exc)

    def _emit_remaining_forced_skips() -> None:
        if forced_state is None:
            return
        schedule = forced_state["schedule"]
        while forced_state["next"] < len(schedule):
            item = schedule[forced_state["next"]]
            _emit_forced_event({
                "k": "fe", "idx": int(item["index"]),
                "ft": int(item["time_ms"]), "t": None,
                "side": str(item["side"]), "ok": 0, "why": "not_reached",
                "cid": None,
            })
            forced_state["next"] += 1

    # Install forced-entry wrappers first (if requested), then the observer so
    # the observer also sees the synthetic evaluation events.
    if forced_entries is not None:
        schedule = sorted(
            [dict(x) for x in forced_entries],
            key=lambda x: (int(x.get("time_ms", 0)), int(x.get("index", 0))),
        )
        forced_state = {"schedule": schedule, "next": 0}
        orig_maybe_forced = YAMLSignalStrategy._maybe_evaluate_on_change
        orig_eval_forced = TriggerEvaluator.evaluate_strategy
        orig_cooldown = YAMLSignalStrategy._check_cooldown

        def _forced_maybe(self, now_ms, ts_event, price, *, discontinuity=False):
            result = orig_maybe_forced(self, now_ms, ts_event, price, discontinuity=discontinuity)
            try:
                st = forced_state
                if st is not None:
                    while st["next"] < len(st["schedule"]):
                        item = st["schedule"][st["next"]]
                        if float(now_ms) < float(item["time_ms"]):
                            break
                        idx = int(item["index"])
                        side = str(item["side"])
                        decision_price = item.get("decision_price")
                        if decision_price is None:
                            decision_price = float(price or 0.0)
                        blocked = (
                            getattr(self, "_current_position", None) is not None
                            or getattr(self, "_native_open_trade", None) is not None
                            or getattr(self, "_pending_native_entry", None) is not None
                            or getattr(self, "_deferred_native_entry", None) is not None
                            or getattr(self, "_limit_entry", None) is not None
                            or getattr(self, "_pending_native_exit", None) is not None
                        )
                        if blocked:
                            _emit_forced_event({
                                "k": "fe", "idx": idx, "ft": int(item["time_ms"]),
                                "t": int(round(float(now_ms))), "side": side,
                                "ok": 0, "why": "position_open_or_pending",
                                "cid": None,
                            })
                            st["next"] += 1
                            continue
                        evaluator = getattr(self, "_trigger_evaluator", None)
                        if evaluator is None:
                            st["next"] += 1
                            break
                        evaluator._forced_active = True
                        evaluator._forced_side = side
                        evaluator._forced_price = float(decision_price)
                        try:
                            self._evaluate(float(now_ms), price_override=float(decision_price))
                        finally:
                            evaluator._forced_active = False
                        pending = getattr(self, "_pending_native_entry", None)
                        cid = pending.get("client_order_id") if isinstance(pending, dict) else None
                        ok = isinstance(pending, dict) or getattr(self, "_deferred_native_entry", None) is not None
                        _emit_forced_event({
                            "k": "fe", "idx": idx, "ft": int(item["time_ms"]),
                            "t": int(round(float(now_ms))), "side": side,
                            "ok": 1 if ok else 0,
                            "why": None if ok else "entry_refused",
                            "cid": str(cid) if cid is not None else None,
                        })
                        st["next"] += 1
                        break
            except Exception as exc:
                observer.fail("forced_maybe", exc)
            return result

        def _forced_eval(self, strategy, context, now_ms):
            if not getattr(self, "_forced_active", False):
                try:
                    return self._make_hold(
                        strategy, context, now_ms, "forced_replay_no_signal",
                        decision=MacroEntryDecision.BYPASSED,
                    )
                except Exception:
                    return EvaluationResult(
                        strategy_name=strategy.name, timestamp=now_ms,
                        conditions_total=0, conditions_passed=0,
                        all_conditions_met=False, signal="HOLD",
                        macro_entry_decision=MacroEntryDecision.BYPASSED,
                    )
            try:
                side = str(getattr(self, "_forced_side", "LONG"))
                price = float(getattr(self, "_forced_price", 0.0))
                stop = self._calculate_stop_loss(strategy.stop_loss, price, side)
                tp1 = self._calculate_take_profit(strategy.take_profit, price, stop, side)
                tp2 = (
                    self._calculate_take_profit(strategy.take_profit_2, price, stop, side)
                    if getattr(strategy, "take_profit_2", None) is not None else None
                )
                size_pct = self._get_position_size(strategy.position_size, 0)
                rr = (
                    abs(tp1 - price) / abs(price - stop)
                    if stop is not None and tp1 is not None and price != stop else None
                )
                return EvaluationResult(
                    strategy_name=strategy.name,
                    timestamp=now_ms,
                    conditions_total=1,
                    conditions_passed=1,
                    all_conditions_met=True,
                    required_met={"forced": True},
                    optional_met={},
                    optional_passed=0,
                    optional_required=0,
                    convergence_score=1,
                    market_mode="FORCED",
                    market_mode_allows=True,
                    macro_entry_decision=MacroEntryDecision.BYPASSED,
                    signal=side,
                    reason=f"FORCED — {side}",
                    entry_price=price,
                    stop_loss_price=stop,
                    take_profit_price=tp1,
                    take_profit_2_price=tp2,
                    position_size_pct=size_pct,
                    risk_reward_ratio=rr,
                )
            except Exception as exc:
                observer.fail("forced_eval", exc)
                return EvaluationResult(
                    strategy_name=strategy.name, timestamp=now_ms,
                    conditions_total=0, conditions_passed=0,
                    all_conditions_met=False, signal="HOLD",
                    macro_entry_decision=MacroEntryDecision.BYPASSED,
                )

        def _forced_cooldown(self, strategy_name, cooldown_s, now_ms):
            return True

        def _patch_forced(target, name, new):
            original = getattr(target, name)
            had_own = name in getattr(target, "__dict__", {})
            setattr(target, name, new)
            forced_restore.append((target, name, original, had_own))

        _patch_forced(YAMLSignalStrategy, "_maybe_evaluate_on_change", _forced_maybe)
        _patch_forced(TriggerEvaluator, "evaluate_strategy", _forced_eval)
        _patch_forced(YAMLSignalStrategy, "_check_cooldown", _forced_cooldown)

    handle = None
    try:
        try:
            handle = install_observer(
                YAMLSignalStrategy, writer=writer, side="replay",
                observer=observer, evaluator_cls=TriggerEvaluator,
            )
        except Exception as exc:
            observer.fail("install", exc)
        if span_start_ms is not None or span_end_ms is not None:
            DataLoader.load_depth = _bounded_load_depth
            engine_runner_mod.iter_raw_l2_engine_batches = _bounded_iter_raw_l2_engine_batches

        old_argv = list(sys.argv)
        sys.argv = ["scripts/run_backtest_nautilus.py", *replay_argv]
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
            sys.argv = old_argv
            DataLoader.load_depth = orig_load_depth
            engine_runner_mod.iter_raw_l2_engine_batches = orig_iter_raw
            if handle is not None:
                handle.uninstall()
            for target, name, original, had_own in reversed(forced_restore):
                try:
                    if had_own:
                        setattr(target, name, original)
                    else:
                        delattr(target, name)
                except Exception as exc:
                    observer.fail(f"restore {name}", exc)
        return code
    finally:
        if forced_state is not None:
            try:
                _emit_remaining_forced_skips()
            except Exception as exc:
                observer.fail("forced_remaining", exc)
        writer.close()
