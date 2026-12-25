"""Read and flatten a Binance USD-M Futures position directly from the venue.

Logic lives here; ``scripts/flatten_venue.py`` is a thin CLI wrapper.

Safety properties:
- Default is read-only and testnet.
- The ONLY order this module can send is a reduce-only MARKET close for the
  exact current position quantity (``BinanceVenueApi.place_reduce_only_market_close``
  hardcodes ``reduce_only="true"`` — there is no parameter to open or increase
  exposure).
- Flattening needs an explicit confirmation token; mainnet needs its own token
  and its own ``--mainnet`` flag.
- It never depends on the arming gates: it only reduces risk.
- Credentials come from the lane's own environment variables (same names the
  launcher uses); there is no fallback between testnet and mainnet and values
  are never printed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from backend_nautilus.heartbeat_contract import HEARTBEAT_STALE_S

DEFAULT_SYMBOL = "BTCUSDT"
LANE_TESTNET = "testnet"
LANE_MAINNET = "mainnet"

# Same environment variable names the launcher uses for each lane. No fallback.
TESTNET_KEY_ENV = "BINANCE_FUTURES_TESTNET_API_KEY"
TESTNET_SECRET_ENV = "BINANCE_FUTURES_TESTNET_API_SECRET"
MAINNET_KEY_ENV = "BINANCE_API_KEY"
MAINNET_SECRET_ENV = "BINANCE_API_SECRET"

DEFAULT_TIMEOUT_S = 30.0
POLL_INTERVAL_S = 1.0
BINANCE_RECV_WINDOW_MS = "60000"
MAX_RATE_LIMIT_RETRIES = 5
RATE_LIMIT_BASE_SLEEP_S = 0.5
MAX_REDUCE_ONLY_REJECTIONS = 3
MAX_READ_RETRIES = 5

TERMINAL_ORDER_STATUSES = frozenset(
    {"FILLED", "CANCELED", "CANCELLED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED"}
)
_STOP_TYPES = frozenset(
    {"STOP", "STOP_MARKET", "STOP_LOSS", "STOP_LOSS_LIMIT", "TRAILING_STOP_MARKET"}
)
_TP_TYPES = frozenset(
    {"TAKE_PROFIT", "TAKE_PROFIT_MARKET", "TAKE_PROFIT_LIMIT"}
)

HEDGE_REFUSAL_MESSAGE = (
    "Hedge mode detectado (dualSidePosition=true): este comando solo opera en "
    "modo one-way. Rechazado sin enviar órdenes."
)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_DEFAULT_PROJECT_ROOT = str(_REPO_ROOT)

_AUTH_ERROR_CODES = frozenset({-2014, -2015, -2016})


def configure_console_streams() -> None:
    """Prevent UnicodeEncodeError on Windows consoles/redirects with accents."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="replace")
            except Exception:
                pass


def load_dotenv_into(project_root: Any, environ: dict) -> None:
    """Fill missing keys from ``<project_root>/.env`` exactly like the launcher.

    Mirrors ``scripts/run_live_nautilus.py::_load_dotenv``: same file, same
    parsing, and a key already present in ``environ`` (the process environment)
    is never overwritten. Values are never printed, logged or raised.
    """
    env_path = os.path.join(str(project_root), ".env")
    try:
        if not os.path.exists(env_path):
            return
        with open(env_path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in environ:
                    environ[key] = val
    except (OSError, UnicodeError):
        return


def resolve_environment(project_root: Any, environ: Optional[dict] = None) -> dict:
    """Resolve process environment + project ``.env`` (process env wins)."""
    resolved = dict(os.environ if environ is None else environ)
    load_dotenv_into(project_root, resolved)
    return resolved


def describe_venue_error(exc: VenueError) -> str:
    """Spanish, secret-free description of a venue failure."""
    code = exc.code
    if exc.ambiguous or code == -1007 or str(exc.message).strip().lower() == "timeout":
        return "sin respuesta del venue (red caída o timeout)"
    if exc.http_status in (401, 403) or code in _AUTH_ERROR_CODES:
        return f"el venue rechazó las credenciales o los permisos (código {code})"
    if code == -1021:
        return (
            "el venue rechazó la marca de tiempo por reloj desincronizado "
            f"(código -1021, recvWindow={BINANCE_RECV_WINDOW_MS} ms); "
            "sincronice la hora de Windows (w32tm /resync) y reintente"
        )
    if exc.rate_limited or code in (-1003, -1015):
        return f"el venue limitó los pedidos (código {code})"
    if code in (-2011, -2013):
        return "la orden ya no existe en el venue"
    if code == -2022:
        return "el venue rechazó la orden reduce-only (-2022)"
    if exc.http_status is not None:
        return f"error del venue (HTTP {exc.http_status}, código {code})"
    return "error del venue"


class VenueError(Exception):
    """Normalized venue error (never carries credentials or signed URLs)."""

    def __init__(
        self,
        message: str,
        *,
        code: Optional[int] = None,
        http_status: Optional[int] = None,
        rate_limited: bool = False,
        ambiguous: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status
        self.rate_limited = rate_limited
        self.ambiguous = ambiguous


class CredentialsError(Exception):
    """Missing lane-specific credentials (never includes secret values)."""


# ── Small helpers ─────────────────────────────────────────────────────────────

def normalize_symbol(symbol: Any) -> str:
    text = str(symbol or DEFAULT_SYMBOL).strip().upper()
    for suffix in ("-PERP", "_PERP", ".BINANCE", "-BINANCE"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    if "-" in text:
        text = text.split("-", 1)[0]
    if "." in text:
        text = text.split(".", 1)[0]
    return text or DEFAULT_SYMBOL


def format_decimal(value: Decimal) -> str:
    """Plain decimal string (never scientific notation)."""
    return format(value, "f")


def _format_like(value: Decimal, reference: str) -> str:
    """Format ``value`` with the decimal precision of ``reference``."""
    try:
        ref = Decimal(str(reference))
    except (InvalidOperation, TypeError, ValueError):
        return format_decimal(value)
    exponent = ref.as_tuple().exponent
    if isinstance(exponent, int) and exponent < 0:
        try:
            return format(value.quantize(Decimal(1).scaleb(exponent)), "f")
        except InvalidOperation:
            pass
    return format_decimal(value)


def _parse_decimal(raw: Any) -> Decimal:
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        raise VenueError(f"cantidad inválida del venue: {raw!r}") from None
    if not value.is_finite():
        raise VenueError(f"cantidad inválida del venue: {raw!r}")
    return value


def _decimal_or_zero(raw: Any) -> Decimal:
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")
    return value if value.is_finite() else Decimal("0")


def _is_true(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


def _enum_text(value: Any, default: str = "") -> str:
    """Return the clean string value of an enum/enum-like field.

    NautilusTrader's Binance schemas decode ``side``/``type``/``status`` as plain
    ``Enum`` instances (``BinanceOrderStatus.FILLED``); ``str(enum)`` would give
    ``"BinanceOrderStatus.FILLED"``. Use ``.value`` when present.
    """
    if value is None:
        return default
    if isinstance(value, str):
        return value
    enum_value = getattr(value, "value", None)
    if isinstance(enum_value, str):
        return enum_value
    return str(value)


def _already_gone(exc: VenueError) -> bool:
    return exc.code in (-2011, -2013)


def _reduce_only_rejected(exc: VenueError) -> bool:
    return exc.code == -2022


def _order_terminal(order: Optional[dict]) -> bool:
    if not isinstance(order, dict):
        return False
    return _enum_text(order.get("status")).upper() in TERMINAL_ORDER_STATUSES


def _order_fully_filled(order: Optional[dict], requested_quantity: Any) -> bool:
    if not isinstance(order, dict):
        return False
    status = _enum_text(order.get("status")).upper()
    if status == "FILLED":
        return True
    if status in TERMINAL_ORDER_STATUSES:
        requested = _decimal_or_zero(requested_quantity)
        executed = _decimal_or_zero(order.get("executed_quantity"))
        return requested > 0 and executed >= requested
    return False


def _is_retryable_read(exc: VenueError) -> bool:
    if exc.rate_limited or exc.ambiguous:
        return True
    if exc.http_status is not None and exc.http_status >= 500:
        return True
    return exc.code in (-1003, -1015)


def _retry_read(
    fn: Callable[[], Any],
    *,
    sleep: Callable[[float], None],
    max_tries: int = MAX_READ_RETRIES,
) -> Any:
    last: Optional[VenueError] = None
    for attempt in range(max_tries):
        try:
            return fn()
        except VenueError as exc:
            last = exc
            if attempt < max_tries - 1 and _is_retryable_read(exc):
                sleep(min(RATE_LIMIT_BASE_SLEEP_S * (2 ** attempt), 10.0))
                continue
            raise
    raise last  # pragma: no cover


def _retry_rate_limited(
    fn: Callable[[], Any],
    *,
    sleep: Callable[[float], None],
    max_tries: int = MAX_RATE_LIMIT_RETRIES,
) -> Any:
    """Retry a write ONLY when the venue definitely rejected it for rate limit."""
    for attempt in range(max_tries):
        try:
            return fn()
        except VenueError as exc:
            if exc.rate_limited and attempt < max_tries - 1:
                sleep(min(RATE_LIMIT_BASE_SLEEP_S * (2 ** attempt), 30.0))
                continue
            raise
    raise VenueError("rate limit", rate_limited=True)  # pragma: no cover


# ── Credentials ───────────────────────────────────────────────────────────────

def load_credentials(lane: str, environ: Optional[dict] = None) -> tuple[str, str]:
    """Return (api_key, api_secret) from the lane's own environment names."""
    env = os.environ if environ is None else environ
    if lane == LANE_MAINNET:
        key_name, secret_name = MAINNET_KEY_ENV, MAINNET_SECRET_ENV
    elif lane == LANE_TESTNET:
        key_name, secret_name = TESTNET_KEY_ENV, TESTNET_SECRET_ENV
    else:  # pragma: no cover - internal contract
        raise CredentialsError(f"carril desconocido: {lane!r}")

    key = str(env.get(key_name) or "").strip()
    secret = str(env.get(secret_name) or "").strip()
    missing = [name for name, value in ((key_name, key), (secret_name, secret)) if not value]
    if missing:
        raise CredentialsError(
            f"Faltan credenciales para el carril {lane}: {', '.join(missing)}. "
            "No hay respaldo entre testnet y mainnet."
        )
    return key, secret


def confirmation_token(lane: str, symbol: str) -> str:
    sym = normalize_symbol(symbol)
    if lane == LANE_MAINNET:
        return f"FLATTEN-MAINNET-{sym}"
    return f"FLATTEN-{sym}"


# ── Venue state normalization ─────────────────────────────────────────────────

@dataclass
class VenueState:
    hedge_mode: bool
    position: Optional[dict]
    orders: list[dict]
    algos: list[dict]


def _select_position(positions: Any, symbol: str) -> Optional[dict]:
    if not isinstance(positions, list):
        raise VenueError("respuesta inesperada al consultar la posición")
    open_rows = []
    for row in positions:
        if not isinstance(row, dict):
            raise VenueError("respuesta inesperada al consultar la posición")
        amount = _parse_decimal(row.get("amount"))
        if amount == 0:
            continue
        open_rows.append((row, amount))
    if not open_rows:
        return None
    if len(open_rows) > 1:
        raise VenueError(
            "el venue devolvió más de una posición abierta para el símbolo; "
            "no se puede aplanar con seguridad"
        )
    row, amount = open_rows[0]
    side = "LONG" if amount > 0 else "SHORT"
    entry = row.get("entry_price")
    return {
        "side": side,
        "quantity": format_decimal(abs(amount)),
        "entry_price": None if entry in (None, "") else str(entry),
        "symbol": str(row.get("symbol") or symbol),
    }


def _read_state(api: Any, symbol: str, *, sleep: Callable[[float], None]) -> VenueState:
    hedge = bool(_retry_read(api.hedge_mode, sleep=sleep))
    positions = _retry_read(lambda: api.positions(symbol), sleep=sleep)
    orders = _retry_read(lambda: api.open_orders(symbol), sleep=sleep)
    algos = _retry_read(lambda: api.open_algo_orders(symbol), sleep=sleep)
    if not isinstance(orders, list) or not isinstance(algos, list):
        raise VenueError("respuesta inesperada al consultar las órdenes")
    return VenueState(
        hedge_mode=hedge,
        position=_select_position(positions, symbol),
        orders=[dict(o) for o in orders],
        algos=[dict(a) for a in algos],
    )


# ── Order classification and stop coverage ────────────────────────────────────

def _is_protective(order: dict) -> bool:
    return _is_true(order.get("reduce_only")) or _is_true(order.get("close_position"))


def _order_tag(order: dict) -> str:
    if not _is_protective(order):
        return "entrada"
    order_type = _enum_text(order.get("type")).upper()
    if order_type in _STOP_TYPES:
        return "stop"
    if order_type in _TP_TYPES:
        return "tp"
    return "protección"


def stop_coverage(
    position: Optional[dict], orders: Iterable[dict], algos: Iterable[dict]
) -> Optional[tuple[Decimal, Decimal, Decimal]]:
    """Return (covered, position_qty, missing) or None when there is no position."""
    if position is None:
        return None
    position_qty = _parse_decimal(position.get("quantity"))
    closing_side = "SELL" if position.get("side") == "LONG" else "BUY"
    covered = Decimal("0")
    for order in list(orders) + list(algos):
        if not _is_protective(order) or _order_tag(order) != "stop":
            continue
        if str(order.get("side") or "").upper() != closing_side:
            continue
        if _is_true(order.get("close_position")):
            covered += position_qty
            continue
        remaining = _decimal_or_zero(order.get("quantity")) - _decimal_or_zero(
            order.get("executed_quantity")
        )
        if remaining > 0:
            covered += remaining
    covered = min(covered, position_qty)
    missing = max(position_qty - covered, Decimal("0"))
    return covered, position_qty, missing


def _format_order(order: dict, id_key: str, client_key: str) -> str:
    trigger = order.get("trigger_price")
    return (
        f"{id_key}={_enum_text(order.get(id_key))} "
        f"client_id={_enum_text(order.get(client_key))} "
        f"side={_enum_text(order.get('side'))} type={_enum_text(order.get('type'))} "
        f"qty={_enum_text(order.get('quantity'))} "
        f"reduce_only={'true' if _is_true(order.get('reduce_only')) else 'false'} "
        f"close_position={'true' if _is_true(order.get('close_position')) else 'false'} "
        f"trigger={'-' if trigger in (None, '') else _enum_text(trigger)} [{_order_tag(order)}]"
    )


def format_report(state: VenueState, *, lane: str, symbol: str) -> str:
    sym = normalize_symbol(symbol)
    lines = [f"Carril: {lane}", f"Símbolo: {sym}"]
    pos = state.position
    if pos is None:
        lines.append("Posición: PLANA")
    else:
        entry = pos.get("entry_price")
        tail = f" @ {entry}" if entry not in (None, "") else ""
        lines.append(f"Posición: {pos['side']} {pos['quantity']}{tail}")

    coverage = stop_coverage(pos, state.orders, state.algos)
    if coverage is None:
        lines.append("Stop: no aplica (sin posición)")
    else:
        covered, qty, missing = coverage
        if missing == 0:
            lines.append(
                f"Stop: cubierto {_format_like(covered, pos['quantity'])} / "
                f"{format_decimal(qty)} (OK)"
            )
        else:
            lines.append(
                f"Stop: FALTA {_format_like(missing, pos['quantity'])} sin stop "
                f"(cubierto {_format_like(covered, pos['quantity'])} / "
                f"{format_decimal(qty)})"
            )

    lines.append(f"Órdenes normales: {len(state.orders)}")
    for order in state.orders:
        lines.append("  " + _format_order(order, "order_id", "client_order_id"))
    lines.append(f"Órdenes condicionales (algo): {len(state.algos)}")
    for algo in state.algos:
        lines.append("  " + _format_order(algo, "algo_id", "client_algo_id"))
    return "\n".join(lines)


def _format_remainder(state: VenueState, out: Callable[[str], None]) -> int:
    out("ERROR: no quedó plano.")
    pos = state.position
    if pos is None:
        out("Posición restante: PLANA")
    else:
        entry = pos.get("entry_price")
        tail = f" @ {entry}" if entry not in (None, "") else ""
        out(f"Posición restante: {pos['side']} {pos['quantity']}{tail}")
    normal_ids = ",".join(str(o.get("order_id")) for o in state.orders)
    algo_ids = ",".join(str(a.get("algo_id")) for a in state.algos)
    normal_line = f"Órdenes normales restantes: {len(state.orders)}"
    if normal_ids:
        normal_line += f" (ids={normal_ids})"
    algo_line = f"Órdenes algo restantes: {len(state.algos)}"
    if algo_ids:
        algo_line += f" (ids={algo_ids})"
    out(normal_line)
    out(algo_line)
    return 1


# ── Live process heartbeat detection ──────────────────────────────────────────

def _read_json_file(path: Path) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _snapshot_is_fresh(
    snapshot: dict, path: Path, *, now_s: float, stale_s: float
) -> bool:
    hb = snapshot.get("heartbeat_ts")
    if hb is not None:
        try:
            hb_s = float(hb) / 1000.0
        except (TypeError, ValueError):
            hb_s = None
        if hb_s is not None and math.isfinite(hb_s):
            return (now_s - hb_s) < stale_s
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return False
    return (now_s - mtime) < stale_s


def find_live_sessions(
    logs_root: Any,
    lane: str,
    *,
    now_s: Optional[float] = None,
    stale_s: float = HEARTBEAT_STALE_S,
) -> list[dict]:
    """Return alive sessions for the given lane (recent heartbeat)."""
    root = Path(logs_root)
    now = time.time() if now_s is None else float(now_s)
    candidates: list[tuple[str, Path]] = []
    sessions_dir = root / "sessions"
    if sessions_dir.is_dir():
        for snap_path in sorted(sessions_dir.glob("*/snapshot.json")):
            candidates.append((snap_path.parent.name, snap_path))
    legacy = root / "live_state_snapshot.json"
    if legacy.exists():
        candidates.append(("_legacy", legacy))
    found = []
    for sid, path in candidates:
        snapshot = _read_json_file(path)
        if snapshot is None:
            continue
        if snapshot.get("mode") != lane:
            continue
        if snapshot.get("status") not in ("running", "exit_wedged"):
            continue
        if not _snapshot_is_fresh(snapshot, path, now_s=now, stale_s=stale_s):
            continue
        found.append({
            "session_id": str(snapshot.get("session_id") or sid),
            "path": str(path),
        })
    return found


def live_process_warning(sessions: Iterable[dict]) -> str:
    ids = ", ".join(sorted(str(s.get("session_id") or "?") for s in sessions))
    return (
        f"AVISO: hay una sesión viva en el carril (session_id={ids}, heartbeat "
        "reciente). El proceso puede reabrir la posición. Para aplanar igualmente "
        "agregue --confirm-live-process."
    )


# ── Show ──────────────────────────────────────────────────────────────────────

def show_venue(
    api: Any,
    symbol: str,
    *,
    lane: str,
    out: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    live_sessions: Iterable[dict] = (),
) -> int:
    sym = normalize_symbol(symbol)
    try:
        state = _read_state(api, sym, sleep=sleep)
    except VenueError as exc:
        out(f"ERROR: no se pudo leer el venue: {describe_venue_error(exc)}")
        return 1
    if state.hedge_mode:
        out(HEDGE_REFUSAL_MESSAGE)
        return 2
    sessions = list(live_sessions)
    if sessions:
        out(live_process_warning(sessions))
    out(format_report(state, lane=lane, symbol=sym))
    return 0


# ── Flatten ───────────────────────────────────────────────────────────────────

def _query_order_safe(
    api: Any,
    symbol: str,
    client_order_id: Optional[str],
    *,
    sleep: Callable[[float], None],
    order_id: Any = None,
) -> Optional[dict]:
    """Query an order, preferring the venue order id (robust to changed client ids)."""
    if order_id not in (None, ""):
        try:
            result = _retry_read(
                lambda: api.query_order(symbol, order_id=order_id),
                sleep=sleep,
            )
            if result is not None:
                return result
        except VenueError as exc:
            if not _already_gone(exc):
                raise
    if client_order_id:
        try:
            return _retry_read(
                lambda: api.query_order(symbol, client_order_id=client_order_id),
                sleep=sleep,
            )
        except VenueError as exc:
            if _already_gone(exc):
                return None
            raise
    return None


def _wait_order_terminal(
    api: Any,
    symbol: str,
    client_order_id: str,
    order: dict,
    *,
    deadline: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    poll_interval_s: float,
    out: Callable[[str], None],
) -> Optional[dict]:
    current = order
    while True:
        if _order_terminal(current):
            return current
        if clock() >= deadline:
            return None
        query_order_id = current.get("order_id") if isinstance(current, dict) else None
        query_client_id = (
            _enum_text(current.get("client_order_id")) if isinstance(current, dict) else ""
        ) or client_order_id
        try:
            result = _query_order_safe(
                api,
                symbol,
                query_client_id,
                order_id=query_order_id,
                sleep=sleep,
            )
        except VenueError as exc:
            out(
                f"ERROR consultando la orden {client_order_id}: "
                f"{describe_venue_error(exc)}"
            )
            return None
        if result is None:
            return None
        current = result
        if _order_terminal(current):
            return current
        if clock() >= deadline:
            return None
        sleep(poll_interval_s)


def _report_bot_reopened_position(
    state: VenueState, out: Callable[[str], None], *, closed_fully: bool
) -> int:
    """A new/different position appeared after our close filled (or during cleanup).

    Never touch its protective orders; exit 3 (distinct from a failed close) and
    tell the operator to stop the bot first.
    """
    if closed_fully:
        out("AVISO: la posición se cerró; el bot vivo abrió otra.")
    else:
        out(
            "AVISO: apareció una posición nueva mientras se limpiaban órdenes; "
            "detenga el bot primero."
        )
    pos = state.position
    if pos is not None:
        entry = pos.get("entry_price")
        tail = f" @ {entry}" if entry not in (None, "") else ""
        out(f"Posición nueva: {pos['side']} {pos['quantity']}{tail}")
        coverage = stop_coverage(pos, state.orders, state.algos)
        if coverage is not None:
            covered, qty, missing = coverage
            if missing == 0:
                out(
                    f"Stop: cubierto {_format_like(covered, pos['quantity'])} / "
                    f"{format_decimal(qty)} (OK)"
                )
            else:
                out(
                    f"Stop: FALTA {_format_like(missing, pos['quantity'])} sin stop "
                    f"(cubierto {_format_like(covered, pos['quantity'])} / "
                    f"{format_decimal(qty)})"
                )
    out(f"Órdenes nuevas: normales={len(state.orders)}, algo={len(state.algos)}")
    out(
        "Detenga el bot primero (parada limpia o Ctrl+C), verifique el venue en modo "
        "solo lectura y recién después aplane. No se tocaron las órdenes que protegen "
        "la nueva posición."
    )
    return 3


def flatten_position(
    api: Any,
    symbol: str,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    poll_interval_s: float = POLL_INTERVAL_S,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    out: Callable[[str], None] = print,
) -> int:
    sym = normalize_symbol(symbol)
    deadline = clock() + max(float(timeout_s), 0.0)
    run_tag = f"{int(clock() * 1000) % 1_000_000_000:09d}"
    sequence = 0

    def read_state() -> VenueState:
        return _read_state(api, sym, sleep=sleep)

    def finish_failure(reason: str) -> int:
        out(f"ERROR: {reason}")
        try:
            state = read_state()
        except VenueError as exc:
            out(f"ERROR: no se pudo verificar el estado final: {describe_venue_error(exc)}")
            return 1
        return _format_remainder(state, out)

    def cancel_entries(state: VenueState) -> None:
        for order in list(state.orders):
            if _is_protective(order):
                continue
            order_id = order.get("order_id")
            try:
                _retry_rate_limited(
                    lambda o=order: api.cancel_order(
                        sym,
                        order_id=o.get("order_id"),
                        client_order_id=o.get("client_order_id"),
                    ),
                    sleep=sleep,
                )
                out(f"Cancelada orden normal order_id={order_id}")
            except VenueError as exc:
                if _already_gone(exc):
                    out(f"Orden normal order_id={order_id} ya no existía (-2011/-2013)")
                else:
                    out(
                        f"ERROR: no se pudo cancelar la orden normal "
                        f"order_id={order_id}: {describe_venue_error(exc)}"
                    )
        for algo in list(state.algos):
            if _is_protective(algo):
                continue
            algo_id = algo.get("algo_id")
            try:
                _retry_rate_limited(
                    lambda a=algo: api.cancel_algo_order(
                        algo_id=a.get("algo_id"),
                        client_algo_id=a.get("client_algo_id"),
                    ),
                    sleep=sleep,
                )
                out(f"Cancelada orden algo algo_id={algo_id}")
            except VenueError as exc:
                if _already_gone(exc):
                    out(f"Orden algo algo_id={algo_id} ya no existía (-2011/-2013)")
                else:
                    out(
                        f"ERROR: no se pudo cancelar la orden algo "
                        f"algo_id={algo_id}: {describe_venue_error(exc)}"
                    )

    try:
        state = read_state()
    except VenueError as exc:
        out(f"ERROR: no se pudo leer el venue: {describe_venue_error(exc)}")
        return 1
    if state.hedge_mode:
        out(HEDGE_REFUSAL_MESSAGE)
        return 2

    # 1. Cancel entries first (never protective orders while a position is open).
    cancel_entries(state)

    rejection_count = 0
    closed_fully = False

    # 2. Send reduce-only market closes for the exact position until flat.
    while True:
        try:
            state = read_state()
        except VenueError as exc:
            out(f"ERROR: no se pudo releer el venue: {describe_venue_error(exc)}")
            return 1
        if state.hedge_mode:
            out(HEDGE_REFUSAL_MESSAGE)
            return 2
        if state.position is None:
            break
        if closed_fully:
            # Our close filled for the exact position; any position present now
            # is new exposure opened afterwards (bot alive or manual).
            return _report_bot_reopened_position(state, out, closed_fully=True)
        if clock() >= deadline:
            out("ERROR: tiempo agotado esperando que la posición llegue a cero.")
            return _format_remainder(state, out)

        cancel_entries(state)

        try:
            state = read_state()
        except VenueError as exc:
            out(f"ERROR: no se pudo releer el venue: {describe_venue_error(exc)}")
            return 1
        if state.position is None:
            break
        if clock() >= deadline:
            out("ERROR: tiempo agotado esperando que la posición llegue a cero.")
            return _format_remainder(state, out)

        pos = state.position
        closing_side = "SELL" if pos["side"] == "LONG" else "BUY"
        quantity = pos["quantity"]
        sequence += 1
        client_order_id = f"rtbflat-{run_tag}-{sequence}"
        placed_order: Optional[dict] = None
        try:
            placed_order = api.place_reduce_only_market_close(
                sym, closing_side, quantity, client_order_id
            )
        except VenueError as exc:
            if _already_gone(exc):
                out(f"Orden {client_order_id} ya no existía (-2011/-2013)")
                continue
            if _reduce_only_rejected(exc):
                out(
                    "El venue rechazó la orden reduce-only (-2022): "
                    f"{describe_venue_error(exc)}. Se relee la posición para usar la cantidad exacta."
                )
                rejection_count += 1
                try:
                    changed = read_state()
                except VenueError as read_exc:
                    out(f"ERROR: no se pudo releer el venue: {describe_venue_error(read_exc)}")
                    return finish_failure("no quedó plano")
                if changed.position is None:
                    state = changed
                    break
                if rejection_count >= MAX_REDUCE_ONLY_REJECTIONS:
                    out(
                        "ERROR: el venue rechazó la orden reduce-only varias veces (-2022)."
                    )
                    return _format_remainder(changed, out)
                if clock() >= deadline:
                    out("ERROR: tiempo agotado tras rechazo reduce-only (-2022).")
                    return _format_remainder(changed, out)
                sleep(poll_interval_s)
                continue
            if exc.rate_limited:
                out("Rate limit al enviar la orden de cierre; reintentando tras espera.")
                sleep(RATE_LIMIT_BASE_SLEEP_S)
                continue
            if exc.ambiguous:
                out(
                    f"Resultado desconocido al enviar la orden {client_order_id} "
                    "(timeout). Consultando la orden antes de repetir..."
                )
                try:
                    queried = _query_order_safe(api, sym, client_order_id, sleep=sleep)
                except VenueError as query_exc:
                    out(f"ERROR: no se pudo consultar la orden {client_order_id}: {describe_venue_error(query_exc)}")
                    return finish_failure("no quedó plano")
                if queried is not None:
                    placed_order = queried
                else:
                    try:
                        after = read_state()
                    except VenueError as read_exc:
                        out(f"ERROR: no se pudo releer el venue: {describe_venue_error(read_exc)}")
                        return finish_failure("no quedó plano")
                    if after.position is None:
                        state = after
                        break
                    if clock() >= deadline:
                        out("ERROR: tiempo agotado con resultado desconocido.")
                        return _format_remainder(after, out)
                    sleep(poll_interval_s)
                    continue
            else:
                out(f"ERROR al enviar la orden de cierre reduce-only: {describe_venue_error(exc)}")
                return finish_failure("no quedó plano")

        if placed_order is not None:
            out(
                f"Enviada orden reduce-only MARKET {closing_side} qty={quantity} "
                f"client_id={client_order_id} order_id={placed_order.get('order_id')}"
            )
            final_order = placed_order
            if not _order_terminal(final_order):
                waited = _wait_order_terminal(
                    api,
                    sym,
                    client_order_id,
                    final_order,
                    deadline=deadline,
                    clock=clock,
                    sleep=sleep,
                    poll_interval_s=poll_interval_s,
                    out=out,
                )
                if waited is None:
                    out(
                        f"Resultado desconocido o tiempo agotado esperando la orden "
                        f"{client_order_id}; se relee el venue."
                    )
                    try:
                        current = read_state()
                    except VenueError as read_exc:
                        out(f"ERROR: no se pudo releer el venue: {describe_venue_error(read_exc)}")
                        return finish_failure("no quedó plano")
                    if current.position is None:
                        state = current
                        break
                    return _format_remainder(current, out)
                final_order = waited
            if _order_fully_filled(final_order, quantity):
                closed_fully = True
        # Loop re-reads the spoke position; a partial fill leaves the exact
        # remainder for the next reduce-only close.

    out("Posición plana confirmada.")

    # 3. Cancel the rest (protective orders / leftovers) only once flat, and
    #    verify the venue ends flat with no open orders.
    while True:
        try:
            state = read_state()
        except VenueError as exc:
            out(f"ERROR: no se pudo releer el venue: {describe_venue_error(exc)}")
            return 1
        if state.hedge_mode:
            out(HEDGE_REFUSAL_MESSAGE)
            return 2
        if state.position is not None:
            return _report_bot_reopened_position(state, out, closed_fully=closed_fully)
        if not state.orders and not state.algos:
            out("Resultado: PLANO")
            return 0
        if clock() >= deadline:
            out("ERROR: tiempo agotado; quedan órdenes abiertas.")
            return _format_remainder(state, out)

        made_progress = False
        for order in list(state.orders):
            order_id = order.get("order_id")
            try:
                _retry_rate_limited(
                    lambda o=order: api.cancel_order(
                        sym,
                        order_id=o.get("order_id"),
                        client_order_id=o.get("client_order_id"),
                    ),
                    sleep=sleep,
                )
                out(f"Cancelada orden normal order_id={order_id}")
                made_progress = True
            except VenueError as exc:
                if _already_gone(exc):
                    out(f"Orden normal order_id={order_id} ya no existía (-2011/-2013)")
                    made_progress = True
                else:
                    out(
                        f"ERROR: no se pudo cancelar la orden normal "
                        f"order_id={order_id}: {describe_venue_error(exc)}"
                    )
        for algo in list(state.algos):
            algo_id = algo.get("algo_id")
            try:
                _retry_rate_limited(
                    lambda a=algo: api.cancel_algo_order(
                        algo_id=a.get("algo_id"),
                        client_algo_id=a.get("client_algo_id"),
                    ),
                    sleep=sleep,
                )
                out(f"Cancelada orden algo algo_id={algo_id}")
                made_progress = True
            except VenueError as exc:
                if _already_gone(exc):
                    out(f"Orden algo algo_id={algo_id} ya no existía (-2011/-2013)")
                    made_progress = True
                else:
                    out(
                        f"ERROR: no se pudo cancelar la orden algo "
                        f"algo_id={algo_id}: {describe_venue_error(exc)}"
                    )
        if not made_progress:
            if clock() >= deadline:
                continue
            sleep(poll_interval_s)


# ── Binance adapter wrapper (nautilus_trader) ─────────────────────────────────

def _extract_binance_code(message: Any) -> Optional[int]:
    code: Any = None
    if isinstance(message, dict):
        code = message.get("code")
    elif isinstance(message, str):
        try:
            parsed = json.loads(message)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, dict):
            code = parsed.get("code")
    try:
        return int(code) if code is not None else None
    except (TypeError, ValueError):
        return None


def _extract_binance_msg(message: Any) -> str:
    candidate: Any = message
    if isinstance(message, str):
        try:
            parsed = json.loads(message)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, dict):
            candidate = parsed
    if isinstance(candidate, dict):
        msg = candidate.get("msg")
        if isinstance(msg, str):
            return msg
    return ""


def _wrap_binance_error(exc: BaseException) -> VenueError:
    try:
        from nautilus_trader.adapters.binance.http.error import (
            BinanceClientError,
            BinanceServerError,
        )
    except Exception:  # pragma: no cover - import guarded by adapter use
        BinanceClientError = BinanceServerError = ()  # type: ignore[assignment,misc]

    if isinstance(exc, (BinanceClientError, BinanceServerError)):
        status = int(getattr(exc, "status", 0) or 0)
        code = _extract_binance_code(getattr(exc, "message", None))
        # Never surface the raw venue message (could echo request details).
        rate_limited = status in (418, 429) or code in (-1003, -1015)
        return VenueError(
            f"error del venue (HTTP {status}, código {code})",
            code=code,
            http_status=status,
            rate_limited=rate_limited,
        )
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, OSError)):
        return VenueError("sin respuesta del venue (red caída o timeout)", ambiguous=True)
    return VenueError("error del venue", ambiguous=True)


def _to_bool(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


class BinanceVenueApi:
    """Thin synchronous wrapper over nautilus_trader's Binance Futures HTTP API.

    The ONLY order-sending method is ``place_reduce_only_market_close`` — it
    hardcodes ``reduce_only="true"``. There is no other order path.
    """

    def __init__(self, api: Any) -> None:
        self._api = api
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @classmethod
    def from_credentials(cls, lane: str, api_key: str, api_secret: str) -> "BinanceVenueApi":
        from nautilus_trader.adapters.binance.common.enums import BinanceAccountType
        from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment
        from nautilus_trader.adapters.binance.common.urls import get_http_base_url
        from nautilus_trader.adapters.binance.futures.http.account import (
            BinanceFuturesAccountHttpAPI,
        )
        from nautilus_trader.adapters.binance.http.client import BinanceHttpClient
        from nautilus_trader.common.component import LiveClock

        environment = (
            BinanceEnvironment.LIVE if lane == LANE_MAINNET else BinanceEnvironment.TESTNET
        )
        clock = LiveClock()
        base_url = get_http_base_url(BinanceAccountType.USDT_FUTURES, environment, False)
        client = BinanceHttpClient(
            clock=clock,
            api_key=api_key,
            api_secret=api_secret,
            base_url=base_url,
        )
        api = BinanceFuturesAccountHttpAPI(client, clock, BinanceAccountType.USDT_FUTURES)
        return cls(api)

    def _run(self, coro: Any) -> Any:
        if self._loop is None or self._loop.is_closed():
            self._loop = asyncio.new_event_loop()
        try:
            return self._loop.run_until_complete(coro)
        except VenueError:
            raise
        except Exception as exc:
            raise _wrap_binance_error(exc) from None

    def close(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.close()
        self._loop = None

    def hedge_mode(self) -> bool:
        raw = self._run(
            self._api.query_futures_hedge_mode(recv_window=BINANCE_RECV_WINDOW_MS)
        )
        return _to_bool(getattr(raw, "dualSidePosition", raw))

    def positions(self, symbol: str) -> list[dict]:
        risks = self._run(
            self._api.query_futures_position_risk(
                symbol=symbol, recv_window=BINANCE_RECV_WINDOW_MS,
            )
        )
        return [
            {
                "symbol": _enum_text(getattr(row, "symbol", None), symbol),
                "position_side": _enum_text(getattr(row, "positionSide", None), "BOTH"),
                "amount": _enum_text(getattr(row, "positionAmt", None), "0"),
                "entry_price": _enum_text(getattr(row, "entryPrice", None), "0"),
            }
            for row in (risks or [])
        ]

    def open_orders(self, symbol: str) -> list[dict]:
        orders = self._run(
            self._api.query_open_orders(
                symbol=symbol, recv_window=BINANCE_RECV_WINDOW_MS,
            )
        )
        return [
            {
                "order_id": _enum_text(getattr(o, "orderId", None), ""),
                "client_order_id": _enum_text(getattr(o, "clientOrderId", None), ""),
                "side": _enum_text(getattr(o, "side", None), ""),
                "type": _enum_text(getattr(o, "type", None), ""),
                "quantity": _enum_text(getattr(o, "origQty", None), "0"),
                "executed_quantity": _enum_text(getattr(o, "executedQty", None), "0"),
                "reduce_only": _to_bool(getattr(o, "reduceOnly", False)),
                "close_position": _to_bool(getattr(o, "closePosition", False)),
                "trigger_price": _enum_text(getattr(o, "stopPrice", None), None),
                "status": _enum_text(getattr(o, "status", None), ""),
            }
            for o in (orders or [])
        ]

    def open_algo_orders(self, symbol: str) -> list[dict]:
        algos = self._run(
            self._api.query_open_algo_orders(
                symbol=symbol, recv_window=BINANCE_RECV_WINDOW_MS,
            )
        )
        return [
            {
                "algo_id": _enum_text(getattr(a, "algoId", None), ""),
                "client_algo_id": _enum_text(getattr(a, "clientAlgoId", None), ""),
                "side": _enum_text(getattr(a, "side", None), ""),
                "type": _enum_text(getattr(a, "orderType", None), ""),
                "quantity": _enum_text(getattr(a, "quantity", None), "0"),
                "reduce_only": _to_bool(getattr(a, "reduceOnly", False)),
                "close_position": _to_bool(getattr(a, "closePosition", False)),
                "trigger_price": _enum_text(getattr(a, "triggerPrice", None), None),
                "status": _enum_text(getattr(a, "algoStatus", None), ""),
            }
            for a in (algos or [])
        ]

    def cancel_order(
        self,
        symbol: str,
        *,
        order_id: Optional[str] = None,
        client_order_id: Optional[str] = None,
    ) -> None:
        self._run(
            self._api.cancel_order(
                symbol=symbol,
                order_id=int(order_id) if order_id not in (None, "") else None,
                orig_client_order_id=client_order_id,
                recv_window=BINANCE_RECV_WINDOW_MS,
            )
        )

    def cancel_algo_order(
        self,
        *,
        algo_id: Optional[str] = None,
        client_algo_id: Optional[str] = None,
    ) -> None:
        self._run(
            self._api.cancel_algo_order(
                algo_id=int(algo_id) if algo_id not in (None, "") else None,
                client_algo_id=client_algo_id,
                recv_window=BINANCE_RECV_WINDOW_MS,
            )
        )

    def place_reduce_only_market_close(
        self, symbol: str, side: str, quantity: str, client_order_id: str
    ) -> dict:
        """The only order path: reduce-only MARKET for the exact position qty."""
        from nautilus_trader.adapters.binance.common.enums import BinanceOrderSide
        from nautilus_trader.adapters.binance.common.enums import BinanceOrderType

        side_upper = str(side).upper()
        if side_upper not in ("BUY", "SELL"):
            raise ValueError(f"invalid close side: {side!r}")
        qty = _parse_decimal(quantity)
        if qty <= 0:
            raise ValueError("close quantity must be positive")
        order = self._run(
            self._api.new_order(
                symbol=symbol,
                side=BinanceOrderSide(side_upper),
                order_type=BinanceOrderType.MARKET,
                quantity=format_decimal(qty),
                reduce_only="true",
                new_client_order_id=client_order_id,
                recv_window=BINANCE_RECV_WINDOW_MS,
            )
        )
        return {
            "order_id": _enum_text(getattr(order, "orderId", None), ""),
            "client_order_id": _enum_text(
                getattr(order, "clientOrderId", None), ""
            ) or client_order_id,
            "side": side_upper,
            "type": "MARKET",
            "quantity": _enum_text(getattr(order, "origQty", None), "") or quantity,
            "executed_quantity": _enum_text(getattr(order, "executedQty", None), "0") or "0",
            "reduce_only": True,
            "close_position": False,
            "trigger_price": None,
            "status": _enum_text(getattr(order, "status", None), ""),
        }

    def query_order(
        self,
        symbol: str,
        *,
        order_id: Optional[str] = None,
        client_order_id: Optional[str] = None,
    ) -> Optional[dict]:
        try:
            order = self._run(
                self._api.query_order(
                    symbol=symbol,
                    order_id=int(order_id) if order_id not in (None, "") else None,
                    orig_client_order_id=client_order_id,
                    recv_window=BINANCE_RECV_WINDOW_MS,
                )
            )
        except VenueError as exc:
            if exc.code in (-2013, -2011):
                return None
            raise
        return {
            "order_id": _enum_text(getattr(order, "orderId", None), ""),
            "client_order_id": _enum_text(
                getattr(order, "clientOrderId", None), ""
            ) or client_order_id,
            "side": _enum_text(getattr(order, "side", None), ""),
            "type": _enum_text(getattr(order, "type", None), ""),
            "quantity": _enum_text(getattr(order, "origQty", None), "0"),
            "executed_quantity": _enum_text(getattr(order, "executedQty", None), "0"),
            "reduce_only": _to_bool(getattr(order, "reduceOnly", False)),
            "close_position": _to_bool(getattr(order, "closePosition", False)),
            "trigger_price": _enum_text(getattr(order, "stopPrice", None), None),
            "status": _enum_text(getattr(order, "status", None), ""),
        }


# ── CLI ───────────────────────────────────────────────────────────────────────

def _positive_float(raw: str) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("debe ser un número finito y positivo") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("debe ser un número finito y positivo")
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flatten_venue.py",
        description=(
            "Muestra la posición y las órdenes del venue de Binance USD-M Futures "
            "(por defecto testnet y solo lectura). Con --flatten cancela primero las "
            "entradas, mantiene los stops hasta que el cierre reduce-only llena por "
            "la cantidad exacta de la posición, cancela el resto y relee el venue "
            "hasta probar que quedó plano."
        ),
    )
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL, help="Símbolo USD-M Futures (default: BTCUSDT).")
    parser.add_argument(
        "--mainnet", action="store_true",
        help="Usa el carril mainnet (requiere su propia confirmación FLATTEN-MAINNET-<SYMBOL>).",
    )
    parser.add_argument(
        "--flatten", action="store_true",
        help="Aplana la posición con órdenes reduce-only y verifica que el venue quede plano.",
    )
    parser.add_argument(
        "--confirm", default=None, metavar="TOKEN",
        help=(
            "Token de confirmación para scripts: FLATTEN-<SYMBOL> en testnet o "
            "FLATTEN-MAINNET-<SYMBOL> en mainnet."
        ),
    )
    parser.add_argument(
        "--confirm-live-process", action="store_true", dest="confirm_live_process",
        help=(
            "Permite aplanar aunque haya un proceso de trading vivo con heartbeat "
            "reciente en el carril (ese proceso puede reabrir la posición)."
        ),
    )
    parser.add_argument(
        "--timeout", type=_positive_float, default=DEFAULT_TIMEOUT_S,
        help=f"Tiempo máximo en segundos para quedar plano y verificado (default {DEFAULT_TIMEOUT_S:.0f}).",
    )
    parser.add_argument(
        "--logs-dir", default=None,
        help="Directorio de logs para detectar sesiones vivas (default: <project-root>/logs).",
    )
    parser.add_argument(
        "--project-root", default=_DEFAULT_PROJECT_ROOT, dest="project_root",
        help=(
            "Raíz del proyecto operativo (default: el checkout que contiene este "
            "script; funciona desde cualquier directorio actual). De ahí se lee "
            "<raíz>/.env igual que el launcher; el entorno del proceso tiene prioridad."
        ),
    )
    return parser


def main(
    argv: Optional[list] = None,
    *,
    api_factory: Optional[Callable[[str, str, str], Any]] = None,
    input_fn: Callable[[str], str] = input,
    environ: Optional[dict] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    configure_console_streams()
    parser = _build_parser()
    args = parser.parse_args(argv)
    lane = LANE_MAINNET if args.mainnet else LANE_TESTNET
    symbol = normalize_symbol(args.symbol)
    expected = confirmation_token(lane, symbol)
    project_root = Path(args.project_root) if args.project_root else Path(_DEFAULT_PROJECT_ROOT)
    logs_root = Path(args.logs_dir) if args.logs_dir else (project_root / "logs")
    # Same configuration file and precedence as the launcher: <project-root>/.env
    # fills only keys absent from the process environment. Never printed.
    env = resolve_environment(project_root, environ)

    if args.confirm is not None and not args.flatten:
        print("ERROR: --confirm solo se usa junto con --flatten.")
        return 2
    if args.flatten and args.confirm is not None:
        if str(args.confirm).strip() != expected:
            print(
                f"ERROR: confirmación incorrecta para {lane}. "
                f"Se requiere exactamente: {expected}"
            )
            return 2

    live_sessions = find_live_sessions(logs_root, lane)
    if live_sessions:
        print(live_process_warning(live_sessions))
        if args.flatten and not args.confirm_live_process:
            print(
                "ERROR: hay un proceso de trading vivo en este carril; "
                "agregue --confirm-live-process para aplanar igualmente."
            )
            return 2

    try:
        api_key, api_secret = load_credentials(lane, env)
    except CredentialsError as exc:
        print(f"ERROR: {exc}")
        return 2

    factory = api_factory or BinanceVenueApi.from_credentials
    try:
        api = factory(lane, api_key, api_secret)
    except ImportError:
        print(
            "ERROR: falta la dependencia nautilus_trader para hablar con el venue; "
            "ejecute este comando con el Python de .venv-nautilus (por ejemplo "
            ".venv-nautilus/Scripts/python.exe scripts/flatten_venue.py ...)."
        )
        return 2
    except Exception as exc:
        print(
            "ERROR: no se pudo preparar el cliente del venue "
            f"({type(exc).__name__}); no se pudo confirmar el estado del venue."
        )
        return 1

    try:
        try:
            show_code = show_venue(api, symbol, lane=lane, out=print, sleep=sleep)
            if show_code != 0 or not args.flatten:
                return show_code

            if args.confirm is None:
                try:
                    answer = input_fn(f"Escriba {expected} para confirmar el aplanado: ")
                except EOFError:
                    answer = ""
                if str(answer or "").strip() != expected:
                    print("ERROR: confirmación incorrecta. No se envió ninguna orden.")
                    return 2

            return flatten_position(
                api,
                symbol,
                timeout_s=args.timeout,
                poll_interval_s=POLL_INTERVAL_S,
                sleep=sleep,
                clock=clock,
                out=print,
            )
        except KeyboardInterrupt:
            print(
                "ERROR: interrumpido por el operador; la posición puede seguir "
                "abierta. Verifique el venue en modo solo lectura antes de continuar."
            )
            return 130
        except VenueError as exc:
            print(f"ERROR: fallo del venue: {describe_venue_error(exc)}")
            return 1
        except Exception as exc:
            print(
                f"ERROR: fallo inesperado del comando ({type(exc).__name__}); "
                "no se pudo confirmar el estado del venue."
            )
            return 1
    finally:
        close = getattr(api, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
