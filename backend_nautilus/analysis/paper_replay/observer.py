"""Bounded, behaviour-neutral trace observer shared by paper and Replay.

The observer only wraps existing methods; every wrapper calls the original
method with identical arguments and returns its exact result.  All observer
bookkeeping is wrapped in try/except and logged, so an observer failure can
never alter orders, signals, positions or fills.

Trace format (compact JSONL, optional gzip if path ends `.gz`):
  header: {"kind":"trace_header","schema_version":"2.0",...}
  condition change: {"k":"c","s":<strategy>,"t":<exchange_ms>,"p":<processing_ms>,
                     "v":[watched values...],"r":"<required bits>","o":"<optional bits>",
                     "f":0|1,"z":0|1,...}
  evaluation: {"k":"e",...}
  entry submit: {"k":"s",...}
  fill/target fill: {"k":"f",...}
  forced entry: {"k":"fe",...}
Only changes are written; serialization and disk I/O run on a background
thread with a bounded queue.
"""
from __future__ import annotations

from collections import deque
import gzip
import json
import logging
import math
import os
import threading
import time
from typing import Any, Callable

_LOGGER = logging.getLogger("analysis.paper_replay.observer")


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


class TraceWriter:
    """Bounded, non-blocking JSONL writer with a background flush thread."""

    def __init__(self, path: str, *, max_queue: int = 4096, flush_interval_s: float = 0.25):
        self.path = str(path)
        self.max_queue = max(1, int(max_queue))
        self.flush_interval_s = max(0.01, float(flush_interval_s))
        self._items: deque[dict[str, Any]] = deque()
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._stop = False
        self._closed = False
        self._stats = {"written": 0, "dropped": 0, "errors": 0}
        self._thread: threading.Thread | None = None
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)) or ".", exist_ok=True)
            self._thread = threading.Thread(
                target=self._run, name="paper-replay-trace-writer", daemon=True,
            )
            self._thread.start()
        except Exception as exc:  # observer must never break the session
            self._stats["errors"] += 1
            self._log_failure(f"start {self.path}: {type(exc).__name__}: {exc}")

    def _log_failure(self, message: str) -> None:
        try:
            _LOGGER.warning("paper_replay observer trace writer: %s", message)
        except Exception:
            pass

    @property
    def stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._stats)

    def emit(self, event: dict[str, Any]) -> None:
        try:
            with self._lock:
                if self._closed:
                    return
                if len(self._items) >= self.max_queue:
                    self._items.popleft()
                    self._stats["dropped"] += 1
                self._items.append(event)
                self._cv.notify()
        except Exception as exc:
            self._stats["errors"] += 1
            self._log_failure(f"emit failed: {type(exc).__name__}: {exc}")

    def _run(self) -> None:
        fh = None
        try:
            if self.path.endswith(".gz"):
                fh = gzip.open(self.path, "wt", encoding="utf-8", compresslevel=6)
            else:
                fh = open(self.path, "w", encoding="utf-8", buffering=65536)
            last_flush = time.monotonic()
            while True:
                batch: list[dict[str, Any]] = []
                with self._lock:
                    if not self._items and not self._stop:
                        self._cv.wait(timeout=self.flush_interval_s)
                    if self._items:
                        batch = list(self._items)
                        self._items.clear()
                    stop = self._stop and not self._items
                if batch:
                    written_now = 0
                    for event in batch:
                        try:
                            fh.write(json.dumps(
                                event, ensure_ascii=False, separators=(",", ":"),
                                sort_keys=True, default=str,
                            ))
                            fh.write("\n")
                            written_now += 1
                        except Exception as exc:
                            with self._lock:
                                self._stats["errors"] += 1
                            self._log_failure(f"serialize failed: {type(exc).__name__}: {exc}")
                    with self._lock:
                        self._stats["written"] += written_now
                    now = time.monotonic()
                    if now - last_flush >= self.flush_interval_s or stop:
                        try:
                            fh.flush()
                        except Exception as exc:
                            with self._lock:
                                self._stats["errors"] += 1
                            self._log_failure(f"flush failed: {type(exc).__name__}: {exc}")
                        last_flush = now
                if stop:
                    try:
                        fh.flush()
                    except Exception:
                        pass
                    break
        except Exception as exc:
            with self._lock:
                self._stats["errors"] += 1
            self._log_failure(f"writer thread failed: {type(exc).__name__}: {exc}")
        finally:
            if fh is not None:
                try:
                    fh.close()
                except Exception:
                    pass

    def close(self, timeout: float = 5.0) -> None:
        try:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
                self._stop = True
                self._cv.notify_all()
            thread = self._thread
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=timeout)
        except Exception as exc:
            self._stats["errors"] += 1
            self._log_failure(f"close failed: {type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# Read-only condition evaluation helpers (shared with tests)
# ---------------------------------------------------------------------------

_ONLY_AT_CLOSE_MS = {"1D": 86_400_000, "4h": 14_400_000}
_ORDERING = {">", "<", ">=", "<="}


def _ops():
    return {
        ">": lambda a, b: a > b,
        "<": lambda a, b: a < b,
        ">=": lambda a, b: a >= b,
        "<=": lambda a, b: a <= b,
        "==": lambda a, b: a == b,
        "!=": lambda a, b: a != b,
    }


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


def evaluate_condition_ro(condition: Any, bridge: Any, now_ms: float) -> bool:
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


def strategy_condition_state(strategy: Any, bridge: Any, now_ms: float) -> dict[str, Any]:
    required: dict[str, bool] = {}
    for cond in (getattr(strategy, "required_conditions", None) or []):
        required[str(getattr(cond, "description", ""))] = evaluate_condition_ro(cond, bridge, now_ms)
    optional: dict[str, bool] = {}
    optional_cfg = getattr(strategy, "optional_conditions", None)
    optional_passed = 0
    min_required = 0
    if optional_cfg is not None:
        min_required = int(getattr(optional_cfg, "min_required", 0) or 0)
        for cond in (getattr(optional_cfg, "conditions", None) or []):
            met = evaluate_condition_ro(cond, bridge, now_ms)
            optional[str(getattr(cond, "description", ""))] = met
            if met:
                optional_passed += 1
    required_all = all(required.values()) if required else True
    optional_ok = optional_passed >= min_required
    return {
        "required_met": required,
        "optional_met": optional,
        "full_condition": bool(required_all and optional_ok),
    }


def _bits(met: dict[str, bool], keys: list[str]) -> str:
    return "".join("1" if bool(met.get(key, False)) else "0" for key in keys)


def _num_or_none(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class SessionObserver:
    """Read-only observer that emits compact trace change events."""

    def __init__(
        self,
        writer: TraceWriter,
        *,
        side: str,
        clock_ms: Callable[[], int] | None = None,
        l2_depth_levels: int | None = None,
        book_view: dict[str, Any] | None = None,
    ):
        self.writer = writer
        self.side = str(side)
        self.clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self.l2_depth_levels = l2_depth_levels
        self.book_view = dict(book_view) if isinstance(book_view, dict) else book_view
        self._header_written = False
        self._strategy_meta: dict[str, dict[str, Any]] = {}
        self._last_signature: dict[tuple[int, str], str] = {}
        self._quotes: dict[int, dict[str, Any]] = {}
        self._order_roles: dict[str, str] = {}
        self.errors = 0
        self._logged_failures: set[str] = set()

    def proc_ms(self) -> int | None:
        try:
            return int(self.clock_ms())
        except Exception as exc:
            self.fail("clock", exc)
            return None

    def fail(self, where: str, exc: BaseException) -> None:
        self.errors += 1
        key = f"{where}:{type(exc).__name__}"
        if key in self._logged_failures:
            return
        self._logged_failures.add(key)
        try:
            _LOGGER.warning(
                "paper_replay observer failure (%s): %s: %s", where,
                type(exc).__name__, exc,
            )
        except Exception:
            pass

    def _watched_keys(self, strategy: Any) -> list[str]:
        try:
            from backend_nautilus.signals.yaml_signal_strategy import (
                _entry_condition_registry_keys,
            )
        except Exception:
            return []
        keys: set[str] = set()
        for cond in (getattr(strategy, "required_conditions", None) or []):
            keys.update(_entry_condition_registry_keys(cond))
        opt = getattr(strategy, "optional_conditions", None)
        if opt is not None:
            for cond in (getattr(opt, "conditions", None) or []):
                keys.update(_entry_condition_registry_keys(cond))
        return sorted(str(k) for k in keys)

    def ensure_header(self, yaml_strategy: Any) -> None:
        if self._header_written:
            return
        strategies = getattr(yaml_strategy, "_strategies", None) or {}
        meta_map: dict[str, dict[str, Any]] = {}
        for name, strategy in strategies.items():
            req = [str(getattr(c, "description", "")) for c in (getattr(strategy, "required_conditions", None) or [])]
            opt_cfg = getattr(strategy, "optional_conditions", None)
            opt = [
                str(getattr(c, "description", "")) for c in (
                    getattr(opt_cfg, "conditions", None) or [] if opt_cfg is not None else []
                )
            ]
            meta_map[str(name)] = {
                "watched_keys": self._watched_keys(strategy),
                "required": req,
                "optional": opt,
                "cooldown_ms": int(getattr(strategy, "cooldown_seconds", 0) or 0) * 1000,
            }
        self._strategy_meta = meta_map
        book_view = self.book_view
        if book_view is None:
            try:
                bv = getattr(yaml_strategy, "_raw_l2_book_view_metadata", None)
                if isinstance(bv, dict):
                    book_view = dict(bv)
                else:
                    depth_session = getattr(yaml_strategy, "_live_depth_session", None)
                    if depth_session is not None:
                        # Read-only declaration; do not invoke status/provider hooks.
                        levels = getattr(depth_session, "_book_view_levels", None)
                        if levels is not None:
                            book_view = {
                                "levels_per_side": int(levels),
                                "selection": "nearest_touch",
                            }
            except Exception as exc:
                self.fail("header_book_view", exc)
        self.writer.emit({
            "kind": "trace_header",
            "schema_version": "2.0",
            "side": self.side,
            "strategies": meta_map,
            "l2_depth_levels": self.l2_depth_levels,
            "book_view": _json_safe(book_view),
        })
        self._header_written = True

    def record_quote(self, yaml_strategy: Any, tick: Any) -> None:
        try:
            self._quotes[id(yaml_strategy)] = {
                "bid": _num_or_none(getattr(tick, "bid_price", None)),
                "ask": _num_or_none(getattr(tick, "ask_price", None)),
                "ts_ms": _int_or_none(getattr(tick, "ts_event", 0)) // 1_000_000
                if getattr(tick, "ts_event", None) is not None else None,
            }
        except Exception as exc:
            self.fail("quote", exc)

    def _held_keys(self, yaml_strategy: Any) -> list[str]:
        held: set[str] = set()
        try:
            holds = getattr(yaml_strategy, "_on_change_depth_holds", None) or {}
            held.update(str(k) for k in holds.keys())
            session = getattr(yaml_strategy, "_live_depth_session", None)
            for k in (getattr(session, "_held_keys", None) or []):
                held.add(str(k))
        except Exception as exc:
            self.fail("held_keys", exc)
        return sorted(held)

    def _skipped_count(self, yaml_strategy: Any) -> int | None:
        try:
            session = getattr(yaml_strategy, "_live_depth_session", None)
            if session is not None:
                dispatcher = getattr(session, "_dispatcher", None)
                if dispatcher is not None:
                    val = getattr(dispatcher, "_skipped_total", None)
                    if val is not None:
                        return int(val)
                stats = getattr(session, "_dispatcher_stats", None)
                if isinstance(stats, dict) and "skipped_total" in stats:
                    return int(stats["skipped_total"])
            return None
        except Exception as exc:
            self.fail("skipped_count", exc)
            return None

    def record_condition(
        self,
        yaml_strategy: Any,
        now_ms: float,
        ts_event: int,
        price: float | None,
        *,
        discontinuity: bool = False,
        proc_ms: int | None = None,
    ) -> None:
        try:
            self.ensure_header(yaml_strategy)
            bridge = getattr(getattr(yaml_strategy, "_trigger_evaluator", None), "registry", None)
            registry = getattr(getattr(yaml_strategy, "_config", None), "registry", None)
            if bridge is None or registry is None:
                return
            strategies = getattr(yaml_strategy, "_strategies", None) or {}
            proc = self.proc_ms() if proc_ms is None else proc_ms
            for name in sorted(strategies.keys()):
                strategy = strategies[name]
                info = self._strategy_meta.get(name) or {}
                keys = info.get("watched_keys") or []
                values = []
                for key in keys:
                    try:
                        values.append(_json_safe(registry.get(key)))
                    except Exception:
                        values.append(None)
                cond = strategy_condition_state(strategy, bridge, float(now_ms))
                req_keys = info.get("required") or []
                opt_keys = info.get("optional") or []
                rb = _bits(cond["required_met"], req_keys)
                ob = _bits(cond["optional_met"], opt_keys)
                full = bool(cond["full_condition"])
                pos = getattr(yaml_strategy, "_current_position", None)
                open_trade = getattr(yaml_strategy, "_native_open_trade", None)
                position_open = bool(pos is not None or open_trade is not None)
                pos_side = None
                pos_qty = None
                if pos is not None:
                    pos_side = getattr(pos, "direction", None)
                    pos_qty = _num_or_none(getattr(pos, "quantity", None))
                    if pos_qty is None:
                        rem = _num_or_none(getattr(pos, "remaining_pct", None))
                        pos_qty = rem
                if pos_side is None and isinstance(open_trade, dict):
                    pos_side = "LONG" if str(open_trade.get("entry_side")) in ("BUY", "LONG") else "SHORT"
                    pos_qty = _num_or_none(open_trade.get("remaining_quantity") or open_trade.get("entry_quantity"))
                cooldown_ms = int(info.get("cooldown_ms") or 0)
                last_signal = None
                try:
                    last_signal = (getattr(yaml_strategy, "_last_signal_time", None) or {}).get(name)
                except Exception:
                    last_signal = None
                cooldown_remaining = 0
                if last_signal is not None:
                    try:
                        cooldown_remaining = max(0, int(float(last_signal) + cooldown_ms - float(now_ms)))
                    except (TypeError, ValueError):
                        cooldown_remaining = 0
                cooldown_active = cooldown_remaining > 0
                pending_deferred = getattr(yaml_strategy, "_deferred_native_entry", None) is not None
                limit_entry = getattr(yaml_strategy, "_limit_entry", None) is not None
                held = tuple(self._held_keys(yaml_strategy))
                skipped = self._skipped_count(yaml_strategy)
                signature = json.dumps({
                    "v": values, "r": rb, "o": ob, "f": full,
                    "z": position_open, "ps": pos_side, "pq": pos_qty,
                    "cd": cooldown_active, "h": list(held), "sk": skipped,
                    "pd": pending_deferred, "le": limit_entry, "d": bool(discontinuity),
                }, sort_keys=True, separators=(",", ":"), default=str)
                sig_key = (id(yaml_strategy), str(name))
                if self._last_signature.get(sig_key) == signature:
                    continue
                self._last_signature[sig_key] = signature
                event: dict[str, Any] = {
                    "k": "c", "s": str(name),
                    "t": int(round(float(now_ms))), "p": proc,
                    "v": values, "r": rb, "o": ob,
                    "f": 1 if full else 0, "z": 1 if position_open else 0,
                    "cd": cooldown_remaining, "h": list(held),
                }
                if pos_side is not None:
                    event["ps"] = str(pos_side)
                if pos_qty is not None:
                    event["pq"] = pos_qty
                if skipped is not None:
                    event["sk"] = int(skipped)
                if pending_deferred:
                    event["pd"] = 1
                if limit_entry:
                    event["le"] = 1
                if discontinuity:
                    event["d"] = 1
                self.writer.emit(event)
        except Exception as exc:
            self.fail("condition", exc)

    def record_evaluation(
        self,
        strategy: Any,
        result: Any,
        now_ms: float,
        proc_ms: int | None = None,
    ) -> None:
        try:
            name = str(getattr(strategy, "name", getattr(result, "strategy_name", "?")))
            info = self._strategy_meta.get(name) or {}
            req_keys = info.get("required") or []
            opt_keys = info.get("optional") or []
            event = {
                "k": "e", "s": name,
                "t": int(round(float(now_ms))), "p": self.proc_ms() if proc_ms is None else proc_ms,
                "g": str(getattr(result, "signal", "HOLD")),
                "r": _bits(dict(getattr(result, "required_met", {}) or {}), req_keys),
                "o": _bits(dict(getattr(result, "optional_met", {}) or {}), opt_keys),
                "f": 1 if bool(getattr(result, "all_conditions_met", False)) else 0,
                "c": int(getattr(result, "convergence_score", 0) or 0),
                "m": _json_safe(getattr(result, "macro_entry_decision", None)),
            }
            self.writer.emit(event)
        except Exception as exc:
            self.fail("evaluation", exc)

    def record_entry_submit(
        self,
        yaml_strategy: Any,
        sig: Any,
        meta: dict[str, Any],
        result: bool,
        outcome: Any,
        *,
        fn_label: str,
        client_order_id: Any = None,
        limit_price: Any = None,
        proc_ms: int | None = None,
    ) -> None:
        try:
            quote = self._quotes.get(id(yaml_strategy)) or {}
            side_val = getattr(getattr(sig, "type", None), "value", None)
            if side_val is None:
                side_val = str(getattr(sig, "type", ""))
            if side_val in ("LONG", "SHORT"):
                side_out = str(side_val)
            else:
                side_out = "LONG" if str(side_val) in ("BUY", "LONG") else "SHORT"
            strategy_name = str(getattr(sig, "strategy_name", ""))
            event: dict[str, Any] = {
                "k": "s", "s": strategy_name,
                "t": _int_or_none(meta.get("intended_time")),
                "p": self.proc_ms() if proc_ms is None else proc_ms,
                "st": _int_or_none(meta.get("submit_time")),
                "dp": _num_or_none(meta.get("intended_price")),
                "sp": _num_or_none(meta.get("submit_price")),
                "side": side_out,
                "bid": quote.get("bid"),
                "ask": quote.get("ask"),
                "qts": quote.get("ts_ms"),
                "cid": str(client_order_id) if client_order_id is not None else None,
                "ok": 1 if result else 0,
                "out": _json_safe(outcome),
                "fn": fn_label,
            }
            lp = _num_or_none(limit_price)
            if lp is not None:
                event["lim"] = lp
            self.writer.emit(event)
        except Exception as exc:
            self.fail("entry_submit", exc)

    def record_order_role(self, order: Any) -> None:
        try:
            cid = getattr(order, "client_order_id", None)
            if cid is not None and hasattr(cid, "value"):
                cid = cid.value
            if cid is None:
                return
            tags = getattr(order, "tags", None) or ()
            for tag in tags:
                t = str(tag)
                if t.startswith("RTB-LEG:"):
                    self._order_roles[str(cid)] = t.removeprefix("RTB-LEG:")
                    return
        except Exception as exc:
            self.fail("order_role", exc)

    def record_fill(
        self,
        yaml_strategy: Any,
        event_obj: Any,
        *,
        proc_ms: int | None = None,
    ) -> None:
        try:
            cid = getattr(event_obj, "client_order_id", None)
            if cid is not None and hasattr(cid, "value"):
                cid = cid.value
            cid_s = str(cid) if cid is not None else None
            role = None
            if cid_s and cid_s in self._order_roles:
                role = self._order_roles[cid_s]
            if cid_s and role is None:
                order = None
                cache = getattr(yaml_strategy, "cache", None)
                if cache is not None:
                    try:
                        from nautilus_trader.model.identifiers import ClientOrderId
                        lookup_id = ClientOrderId(cid_s)
                    except Exception:
                        lookup_id = cid_s
                    for candidate in (lookup_id, cid_s):
                        try:
                            order = cache.order(candidate)
                        except Exception:
                            order = None
                        if order is not None:
                            break
                try:
                    if order is not None:
                        for tag in (getattr(order, "tags", None) or ()):
                            t = str(tag)
                            if t.startswith("RTB-LEG:"):
                                role = t.removeprefix("RTB-LEG:")
                                break
                except Exception:
                    role = None
                if role is None:
                    for attr, candidate in (
                        ("_bracket_tp1_id", "take_profit_1"),
                        ("_bracket_tp2_id", "take_profit_2"),
                        ("_bracket_sl_id", "stop_loss"),
                    ):
                        if cid_s and str(getattr(yaml_strategy, attr, None)) == cid_s:
                            role = candidate
                            break
                if role is None:
                    roles = getattr(yaml_strategy, "_fresh_order_roles", None)
                    if isinstance(roles, dict):
                        role = roles.get(cid_s)
            ts_event = getattr(event_obj, "ts_event", None)
            t_ms = (_int_or_none(ts_event) // 1_000_000) if ts_event is not None else None
            quote = self._quotes.get(id(yaml_strategy)) or {}
            side = _json_safe(getattr(event_obj, "order_side", None))
            order_type = _json_safe(getattr(event_obj, "order_type", None))
            liquidity = _json_safe(getattr(event_obj, "liquidity_side", None))
            event: dict[str, Any] = {
                "k": "f", "t": t_ms,
                "p": self.proc_ms() if proc_ms is None else proc_ms,
                "cid": cid_s,
                "side": side,
                "ot": order_type,
                "role": role,
                "target": 1 if role in ("take_profit_1", "take_profit_2") else 0,
                "px": _num_or_none(getattr(event_obj, "last_px", None)),
                "qty": _num_or_none(getattr(event_obj, "last_qty", None)),
                "bid": quote.get("bid"),
                "ask": quote.get("ask"),
                "qts": quote.get("ts_ms"),
                "comm": _num_or_none(getattr(event_obj, "commission", None)),
                "liq": liquidity,
            }
            self.writer.emit(event)
        except Exception as exc:
            self.fail("fill", exc)

    def emit_forced_entry(self, event: dict[str, Any]) -> None:
        try:
            self.writer.emit(event)
        except Exception as exc:
            self.fail("forced_entry", exc)


class ObserverHandle:
    def __init__(self, observer: SessionObserver, patches: list[tuple[Any, str, Any, bool]]):
        self.observer = observer
        self._patches = patches
        self._installed = True

    def uninstall(self) -> None:
        if not self._installed:
            return
        self._installed = False
        for target, name, original, had_own in reversed(self._patches):
            try:
                if had_own:
                    setattr(target, name, original)
                else:
                    delattr(target, name)
            except Exception as exc:
                self.observer.fail(f"uninstall {name}", exc)


def install_observer(
    strategy_cls: type,
    *,
    writer: TraceWriter,
    side: str,
    observer: SessionObserver | None = None,
    evaluator_cls: type | None = None,
    clock_ms: Callable[[], int] | None = None,
    l2_depth_levels: int | None = None,
    book_view: dict[str, Any] | None = None,
) -> ObserverHandle:
    """Install read-only observer wrappers; original methods are always called."""
    obs = observer or SessionObserver(
        writer, side=side, clock_ms=clock_ms,
        l2_depth_levels=l2_depth_levels, book_view=book_view,
    )
    patches: list[tuple[Any, str, Any, bool]] = []

    def patch(target: type, name: str, factory: Callable[[Any], Any]) -> None:
        if not hasattr(target, name):
            return
        original = getattr(target, name)
        had_own = name in getattr(target, "__dict__", {})
        wrapped = factory(original)
        setattr(target, name, wrapped)
        patches.append((target, name, original, had_own))

    def wrap_maybe(original):
        def wrapped(self, now_ms, ts_event, price, *args, **kwargs):
            proc = obs.proc_ms()
            discontinuity = bool(kwargs.get("discontinuity", False))
            try:
                obs.ensure_header(self)
            except Exception as exc:
                obs.fail("ensure_header", exc)
            result = original(self, now_ms, ts_event, price, *args, **kwargs)
            try:
                obs.record_condition(
                    self, now_ms, ts_event, price,
                    discontinuity=discontinuity, proc_ms=proc,
                )
            except Exception as exc:
                obs.fail("condition_wrapper", exc)
            return result
        return wrapped

    def wrap_interval(original):
        def wrapped(self, now_ms, tick):
            proc = obs.proc_ms()
            try:
                obs.ensure_header(self)
            except Exception as exc:
                obs.fail("ensure_header", exc)
            result = original(self, now_ms, tick)
            try:
                obs.record_condition(
                    self, now_ms, int(getattr(tick, "ts_event", 0) or 0),
                    float(getattr(tick, "price", 0.0)), proc_ms=proc,
                )
            except Exception as exc:
                obs.fail("interval_wrapper", exc)
            return result
        return wrapped

    def wrap_order_role(original):
        def wrapped(self, order, role):
            try:
                obs.record_order_role(order)
            except Exception as exc:
                obs.fail("order_role_wrapper", exc)
            return original(self, order, role)
        return wrapped

    def wrap_order_initialized(original):
        def wrapped(self, event):
            try:
                obs.record_order_role(event)
            except Exception as exc:
                obs.fail("order_initialized_wrapper", exc)
            return original(self, event)
        return wrapped

    def wrap_quote(original):
        def wrapped(self, tick):
            try:
                obs.record_quote(self, tick)
            except Exception as exc:
                obs.fail("quote_wrapper", exc)
            return original(self, tick)
        return wrapped

    def wrap_fill(original):
        def wrapped(self, event):
            proc = obs.proc_ms()
            try:
                obs.record_fill(self, event, proc_ms=proc)
            except Exception as exc:
                obs.fail("fill_wrapper", exc)
            return original(self, event)
        return wrapped

    def wrap_submit(label: str):
        def factory(original):
            def wrapped(self, sig, side, qty, *args, **kwargs):
                meta: dict[str, Any] = {}
                try:
                    pending = getattr(self, "_pending_native_entry", None)
                    if isinstance(pending, dict):
                        for key in (
                            "strategy_name", "intended_price", "intended_time",
                            "submit_time", "submit_price",
                        ):
                            if key in pending:
                                meta[key] = pending.get(key)
                        meta.setdefault("strategy_name", getattr(sig, "strategy_name", ""))
                except Exception as exc:
                    obs.fail("submit_meta", exc)
                result = original(self, sig, side, qty, *args, **kwargs)
                try:
                    pending_after = getattr(self, "_pending_native_entry", None)
                    cid = None
                    if isinstance(pending_after, dict):
                        cid = pending_after.get("client_order_id")
                    if cid is None:
                        cid = meta.get("client_order_id")
                    limit_price = None
                    if label == "limit_tif":
                        if args:
                            limit_price = args[0]
                        else:
                            limit_price = kwargs.get("limit_price")
                    obs.record_entry_submit(
                        self, sig, meta, bool(result),
                        getattr(self, "_native_entry_submit_outcome", None),
                        fn_label=label, client_order_id=cid,
                        limit_price=limit_price,
                    )
                except Exception as exc:
                    obs.fail("submit_record", exc)
                return result
            return wrapped
        return factory

    def wrap_eval(original):
        def wrapped(self, strategy, context, now_ms):
            proc = obs.proc_ms()
            result = original(self, strategy, context, now_ms)
            try:
                obs.record_evaluation(strategy, result, now_ms, proc_ms=proc)
            except Exception as exc:
                obs.fail("eval_wrapper", exc)
            return result
        return wrapped

    try:
        patch(strategy_cls, "_maybe_evaluate_on_change", wrap_maybe)
        patch(strategy_cls, "_maybe_evaluate_interval", wrap_interval)
        patch(strategy_cls, "on_quote_tick", wrap_quote)
        patch(strategy_cls, "on_order_filled", wrap_fill)
        patch(strategy_cls, "_submit_native_limit_tif_entry", wrap_submit("limit_tif"))
        patch(strategy_cls, "_submit_native_market_entry", wrap_submit("market"))
        patch(strategy_cls, "_record_fresh_order_role", wrap_order_role)
        patch(strategy_cls, "on_order_initialized", wrap_order_initialized)
        if evaluator_cls is not None:
            patch(evaluator_cls, "evaluate_strategy", wrap_eval)
    except Exception as exc:
        obs.fail("install", exc)
        ObserverHandle(obs, patches).uninstall()
        raise
    return ObserverHandle(obs, patches)
