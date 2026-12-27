"""Atomic state and append-only logs for one paper account."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import time
from typing import Any

from .config import AccountConfig, BotConfig, PaperPaths
from .freshness import persisted_mark
from .rules import SIZE_EPS, equity_from_ledger, utc_date

STATE_VERSION = 1
COUNTER_KEYS = (
    "decisions_received",
    "decisions_matched",
    "decisions_late",
    "taker_closes",
    "changes_skipped_rounding",
    "decisions_missed",
    "orders_posted",
    "orders_rejected",
    "orders_reposted",
    "orders_filled",
    "orders_partially_filled",
    "orders_merged",
    "orders_canceled",
    "changes_skipped_minimum",
    "changes_skipped_safety",
    "fill_events",
    "fills_count",
    "partial_fill_events",
    "wait_count",
    "wait_seconds_total",
    "wait_seconds_max",
    "fees_usdt",
    "funding_usdt",
    "funding_count",
    "position_mismatches",
    "shadow_fills",
)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, sort_keys=True, allow_nan=False)
        fh.write("\n")
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass
    last: OSError | None = None
    for attempt in range(50):
        try:
            os.replace(tmp, path)
            return
        except OSError as exc:
            last = exc
            transient = isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32, 33)
            if not transient:
                raise
            time.sleep(0.01 * (attempt + 1))
    if last is not None:
        raise last


class FileLock:
    """Non-blocking exclusive lock held for the life of one writer process."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.handle = handle
        return True

    def release(self) -> None:
        if self.handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.handle.close()
        self.handle = None


_TAIL_BYTES = 65_536


def _tail(path: Path) -> bytes:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - _TAIL_BYTES))
            return fh.read()
    except FileNotFoundError:
        return b""


def repair_tail(path: Path) -> None:
    """A power cut can leave half a line: drop it, or end it if it is complete."""
    tail = _tail(path)
    last = tail[tail.rfind(b"\n") + 1:]
    if not last:
        return
    with open(path, "r+b") as fh:
        fh.seek(0, os.SEEK_END)
        try:
            json.loads(last)
            fh.write(b"\n")
        except ValueError:
            fh.truncate(fh.tell() - len(last))


def _ends_in_half_a_line(fh) -> bool:
    if fh.seek(0, os.SEEK_END) == 0:
        return False
    fh.seek(-1, os.SEEK_END)
    return fh.read(1) != b"\n"


def _tail_ids(path: Path) -> set[str]:
    ids = set()
    for line in _tail(path).split(b"\n"):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("id"):
            ids.add(str(row["id"]))
    return ids


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(record, sort_keys=True, allow_nan=False) + os.linesep).encode("utf-8")
    fh = open(path, "a+b")
    try:
        if _ends_in_half_a_line(fh):
            fh.close()
            repair_tail(path)
            fh = open(path, "a+b")
        fh.write(line)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass
    finally:
        fh.close()


class ConfigMismatch(ValueError):
    """Saved money settings differ from the configured ones."""


def config_mismatch(state: dict[str, Any], account: AccountConfig) -> str | None:
    """Why this saved state cannot be continued with this configuration."""
    capital = float(state.get("initial_capital", account.initial_capital))
    leverage = float(state.get("leverage", account.leverage))
    if abs(capital - account.initial_capital) <= 1e-9 and leverage == account.leverage:
        return None
    return (f"saved state is {capital:g} USDT at {leverage:g}x, "
            f"configured {account.initial_capital:g} USDT at {account.leverage}x")


def new_state(config: BotConfig, account: AccountConfig, now_ms: int) -> dict[str, Any]:
    day = utc_date(int(now_ms))
    capital = float(account.initial_capital)
    shadow = {
        "simulated": True,
        "cash_usdt": capital,
        "position_qty": 0.0,
        "avg_entry_price": 0.0,
        "realized_pnl": 0.0,
        "equity": capital,
        "peak_equity": capital,
        "fees_usdt": 0.0,
        "funding_usdt": 0.0,
        "last_decision_ts_ms": None,
    }
    state = {
        "schema_version": STATE_VERSION,
        "bot_id": config.bot_id,
        "display_name": config.display_name,
        "account_id": account.account_id,
        "simulated": True,
        "approved_for_trading": False,
        "initial_capital": capital,
        "leverage": int(account.leverage),
        "limits_config": {
            "day_loss_pause_pct": account.day_loss_pause_pct,
            "drawdown_warn_pct": account.drawdown_warn_pct,
            "drawdown_pause_pct": account.drawdown_pause_pct,
            "drawdown_end_pct": account.drawdown_end_pct,
        },
        "status": "running",
        "pause_reason": None,
        "end_reason": None,
        "last_heartbeat_ts": int(now_ms),
        "created_ts": int(now_ms),
        "started_ts": int(now_ms),
        "cash_usdt": capital,
        "position_qty": 0.0,
        "avg_entry_price": 0.0,
        "realized_pnl": 0.0,
        "last_price": 0.0,
        "last_price_ts": None,
        "last_trade_ts": None,
        "best_bid": None,
        "best_ask": None,
        "best_quote_ts": None,
        "equity": capital,
        "peak_equity": capital,
        "day_date": day,
        "day_start_equity": capital,
        "target_exposure": 0.0,
        "expected_position_qty": 0.0,
        "resume_ack": None,
        "pause_breaches": [],
        "pause_day": None,
        "closing": None,
        "retry_change": False,
        "retry_after_ms": 0,
        "order_seq": 0,
        "log_backlog": [],
        "log_seq": 0,
        "interrupted_change": None,
        "decision_invalid": False,
        "missed_reason": None,
        "day_from_exchange": False,
        "first_start_ts": None,  # where the account's test begins; never changed
        "unfilled_since_ms": None,
        "unfilled_target": None,
        "blocked_change": None,
        "price_requests": [],
        "best_quote_seen_ms": None,
        "decision_source": None,
        "last_processed_decision_ts": None,
        "last_consumed_decision_ts": None,
        "last_decision_ts": None,
        "open_order": None,
        "pending_decision": None,
        "last_order_cid": None,
        "counters": {key: 0 for key in COUNTER_KEYS},
        "limits": {
            "day_loss_pct": 0.0,
            "drawdown_pct": 0.0,
            "warning_active": False,
            "last_warning_ts": None,
            "last_evaluated_ts": None,
        },
        "data_safety": {
            "decision_status": "not_checked",
            "decision_reason": None,
            "market_data_status": "missing",
            "market_data_reason": None,
            "decision_ts": None,
        },
        "funding": {
            "last_settlement_ts": None,
            "last_error": None,
            "rates_count": 0,
        },
        "restore": {
            "pending": False,
            "restore_cid": None,
            "restore_price": None,
            "restore_qty": 0.0,
            "restore_side": None,
        },
        "engine": {
            "position_qty": None,
            "last_check_ts": None,
            "mismatch": False,
        },
        "shadow": shadow,
        "last_equity_log_ts": None,
    }
    if account.minimum_order_floor:  # other accounts keep their state unchanged
        state["minimum_order_floor"] = True
        state["minimum_floor"] = {"target": None, "last": None}
        state["counters"]["minimum_floor_used"] = 0
    return state


def normalize_state(state: dict[str, Any], config: BotConfig, account: AccountConfig) -> dict[str, Any]:
    mismatch = config_mismatch(state, account)
    if mismatch:  # never reinterpreted
        raise ConfigMismatch(mismatch)
    base = new_state(config, account, int(state.get("created_ts") or state.get("last_heartbeat_ts") or 0))
    merged = deepcopy(base)
    for key, value in state.items():
        if key == "counters" and isinstance(value, dict):
            merged["counters"].update({k: value.get(k, 0) for k in base["counters"]})
        elif key == "shadow" and isinstance(value, dict):
            merged["shadow"].update(value)
        elif key in ("limits", "data_safety", "funding", "restore", "engine") and isinstance(value, dict):
            merged[key].update(value)
        else:
            merged[key] = value
    # Fixed identity/frozen config always wins.
    merged["bot_id"] = config.bot_id
    merged["display_name"] = config.display_name
    merged["account_id"] = account.account_id
    merged["simulated"] = True
    merged["approved_for_trading"] = False
    merged["initial_capital"] = float(account.initial_capital)
    merged["leverage"] = int(account.leverage)
    merged["limits_config"] = base["limits_config"]
    merged.pop("config_mismatch", None)
    for key, default in base["counters"].items():
        merged["counters"].setdefault(key, default)
    # Keep equity coherent with ledger if price exists.
    qty = float(merged.get("position_qty", 0.0))
    if abs(qty) <= SIZE_EPS:
        merged["position_qty"] = 0.0
        if abs(float(merged.get("avg_entry_price", 0.0))) <= SIZE_EPS:
            merged["avg_entry_price"] = 0.0
    return merged


class PaperStateStore:
    def __init__(self, paths: PaperPaths):
        self.paths = paths
        self.root = Path(paths.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.paths.control_dir.mkdir(parents=True, exist_ok=True)

    def exists(self) -> bool:
        return self.paths.state_path.is_file()

    def load(self, config: BotConfig | None = None, account: AccountConfig | None = None,
             now_ms: int | None = None) -> dict[str, Any]:
        if not self.paths.state_path.is_file():
            if config is None or account is None:
                raise FileNotFoundError(str(self.paths.state_path))
            state = new_state(config, account, int(now_ms if now_ms is not None else time.time() * 1000))
            self.save(state)
            return state
        raw = json.loads(self.paths.state_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("state file must contain a JSON object")
        if config is not None and account is not None:
            raw = normalize_state(raw, config, account)
        return raw

    def save(self, state: dict[str, Any]) -> None:
        state["simulated"] = True
        state["approved_for_trading"] = False
        state["last_heartbeat_ts"] = int(state.get("last_heartbeat_ts") or 0)
        _atomic_write_json(self.paths.state_path, state)

    def _log_paths(self) -> dict[str, Path]:
        return {
            "events": self.paths.events_path,
            "decisions": self.paths.decisions_path,
            "orders": self.paths.orders_path,
            "fills": self.paths.fills_path,
            "equity": self.paths.equity_path,
            "limits": self.paths.limits_path,
        }

    def repair_logs(self) -> None:
        for path in self._log_paths().values():
            repair_tail(path)

    def written(self, kind: str, record_id: str | None) -> bool:
        """Is this line already at the end of its file?"""
        return bool(record_id) and record_id in _tail_ids(self._log_paths()[kind])

    def last_log_seq(self) -> int:
        found = 0
        for path in self._log_paths().values():
            for record_id in _tail_ids(path):
                seq = record_id.rpartition("-")[2]
                if seq.isdigit():
                    found = max(found, int(seq))
        return found

    def append(self, kind: str, record: dict[str, Any]) -> None:
        mapping = self._log_paths()
        if kind not in mapping:
            raise ValueError(f"unknown log kind: {kind!r}")
        payload = dict(record)
        payload.setdefault("simulated", True)
        payload.setdefault("approved_for_trading", False)
        payload.setdefault("account_id", self.paths.account_id)
        append_jsonl(mapping[kind], payload)


def compute_restore_starting_balance(
    state: dict[str, Any],
    account: AccountConfig,
    config: BotConfig,
) -> tuple[float, float | None, float]:
    """Return (starting_balance, restore_price, restore_qty) for a fresh sandbox.

    For an open position the persisted equity is preserved by re-basing the
    position at the persisted mark and putting the exact restore taker fee on
    top so the sandbox balance after the synthetic restore fill equals equity.
    """
    qty = float(state.get("position_qty", 0.0) or 0.0)
    if abs(qty) <= SIZE_EPS:
        return float(state.get("cash_usdt", account.initial_capital)), None, 0.0
    price = persisted_mark(state)
    if price <= 0.0:
        return float(state.get("cash_usdt", account.initial_capital)), None, 0.0
    cash = float(state.get("cash_usdt", 0.0))
    avg = float(state.get("avg_entry_price", price))
    equity = cash + qty * (price - avg)
    restore_fee = abs(qty) * price * float(config.taker_fee)
    return equity + restore_fee, price, qty


def read_records(path: str | Path) -> list[dict[str, Any]]:
    """Every parseable object of an append-only file; missing means none."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return []
    out = []
    seen: set = set()
    for line in raw.split(b"\n"):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and (row.get("id") is None or row["id"] not in seen):
            seen.add(row.get("id"))
            out.append(row)
    return out


def equity_mark(state: dict[str, Any], price: float | None = None) -> float:
    if price is None:
        price = persisted_mark(state)
    return equity_from_ledger(
        {
            "cash_usdt": state.get("cash_usdt", 0.0),
            "position_qty": state.get("position_qty", 0.0),
            "avg_entry_price": state.get("avg_entry_price", 0.0),
        },
        float(price),
    )
