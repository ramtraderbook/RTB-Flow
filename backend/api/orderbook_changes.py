"""Order Book Changes — net change aggregator sobre depth_history.db.

Calcula el **cambio neto** (qty_final − qty_inicial) del orderbook por bucket
de precio en una ventana temporal. Lee snapshots del DepthRecorder 30s/SQLite.

Semántica:
- Net > 0 → cantidad NETA agregada en la ventana (se publica como `added`).
- Net < 0 → cantidad NETA restada en la ventana (se publica como `subtracted`,
  valor absoluto positivo).
- Net = 0 → el bucket se descarta (sin movimiento direccional).

Esto reproduce el comportamiento de plataformas tipo Bookmap, donde cada fila
muestra solo UN lado (verde si neto positivo, rojo si neto negativo). Suprime
el ruido del market making que mueve órdenes constantemente sin cambiar el qty
final.

Implementación: suma de deltas consecutivos = qty_final − qty_inicial (telescópico),
así que computacionalmente equivale a comparar primer y último snapshot del bucket
en la ventana.

Diseño:
- Top-N por lado por |net| como filtro adaptativo (independiente de volatilidad).
- Ventana de precio escalada por TF para evitar zonas irrelevantes.
- Cache en memoria con TTL = 30s (alineado con el ciclo del recorder).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import aiosqlite

logger = logging.getLogger(__name__)

# (window_seconds, window_pct cada lado)
WINDOW_CONFIG: dict[str, tuple[int, float]] = {
    "1h":  (3600,   1.5),
    "4h":  (14400,  3.0),
    "12h": (43200,  5.0),
    "1D":  (86400,  7.0),
}

VALID_WINDOWS: tuple[str, ...] = tuple(WINDOW_CONFIG.keys())
VALID_BUCKETS: tuple[int, ...] = (100, 250)
TOP_N_PER_SIDE: int = 25
CACHE_TTL_S: float = 30.0

# Cache: (window, bucket) -> (monotonic_ts, payload)
_cache: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}
_cache_lock = asyncio.Lock()


def _empty_payload(
    window: str, bucket: int, window_pct: float, current_price: float, snap_count: int = 0
) -> dict[str, Any]:
    return {
        "window": window,
        "bucket_size": bucket,
        "window_pct": window_pct,
        "snapshot_count": snap_count,
        "current_price": current_price,
        "ts": int(time.time() * 1000),
        "asks": [],
        "bids": [],
    }


async def compute_orderbook_changes(
    db_path: str,
    window: str,
    bucket: int,
    current_price: float,
) -> dict[str, Any]:
    """Calcula added/subtracted por bucket en la ventana dada.

    Args:
        db_path: Ruta al SQLite `depth_history.db`.
        window: `1h` | `4h` | `12h` | `1D`.
        bucket: Tamaño de bucket en USD (100 o 250).
        current_price: Precio actual para acotar ventana de precio.

    Returns:
        Payload con asks (price > current_price) y bids (price < current_price),
        top-N por actividad, ordenados por precio descendente.
    """
    if window not in WINDOW_CONFIG:
        raise ValueError(f"Window inválido: {window!r}")
    if bucket not in VALID_BUCKETS:
        raise ValueError(f"Bucket inválido: {bucket!r}")
    if current_price <= 0:
        raise ValueError(f"current_price inválido: {current_price}")

    window_seconds, window_pct = WINDOW_CONFIG[window]
    now_s = int(time.time())
    start_ts = now_s - window_seconds
    low = current_price * (1 - window_pct / 100.0)
    high = current_price * (1 + window_pct / 100.0)

    # snap_id -> {bucket_price: [bid_qty, ask_qty]}
    snapshots: dict[int, dict[float, list[float]]] = {}
    snap_order: list[int] = []

    try:
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT s.id AS sid, l.price_level, l.bid_qty, l.ask_qty
                FROM depth_snapshots s
                JOIN depth_levels l ON l.snapshot_id = s.id
                WHERE s.timestamp >= ?
                  AND l.price_level BETWEEN ? AND ?
                ORDER BY s.timestamp ASC
                """,
                (start_ts, low, high),
            ) as cursor:
                async for row in cursor:
                    sid = row["sid"]
                    if sid not in snapshots:
                        snapshots[sid] = {}
                        snap_order.append(sid)
                    bk = round(row["price_level"] / bucket) * bucket
                    entry = snapshots[sid].get(bk)
                    if entry is None:
                        snapshots[sid][bk] = [float(row["bid_qty"]), float(row["ask_qty"])]
                    else:
                        entry[0] += float(row["bid_qty"])
                        entry[1] += float(row["ask_qty"])
    except Exception as exc:
        logger.warning("orderbook_changes query error: %s", exc)
        return _empty_payload(window, bucket, window_pct, current_price)

    if len(snap_order) < 2:
        return _empty_payload(window, bucket, window_pct, current_price, len(snap_order))

    # bucket -> {bid_added, bid_subtracted, ask_added, ask_subtracted}
    agg: dict[float, dict[str, float]] = {}

    for i in range(len(snap_order) - 1):
        a = snapshots[snap_order[i]]
        b = snapshots[snap_order[i + 1]]
        all_buckets = set(a.keys()) | set(b.keys())
        for bk in all_buckets:
            a_bid, a_ask = a.get(bk, [0.0, 0.0])
            b_bid, b_ask = b.get(bk, [0.0, 0.0])
            d_bid = b_bid - a_bid
            d_ask = b_ask - a_ask
            e = agg.setdefault(
                bk, {"bid_added": 0.0, "bid_subtracted": 0.0, "ask_added": 0.0, "ask_subtracted": 0.0}
            )
            if d_bid > 0:
                e["bid_added"] += d_bid
            elif d_bid < 0:
                e["bid_subtracted"] += -d_bid
            if d_ask > 0:
                e["ask_added"] += d_ask
            elif d_ask < 0:
                e["ask_subtracted"] += -d_ask

    ask_rows: list[dict[str, Any]] = []
    bid_rows: list[dict[str, Any]] = []

    # Reducimos a NET por bucket: net = added - subtracted.
    # Si net > 0 → fila con added=net, subtracted=0
    # Si net < 0 → fila con added=0, subtracted=|net|
    # Si net = 0 → se descarta (sin movimiento direccional).
    for bk, e in agg.items():
        if bk >= current_price:
            net = e["ask_added"] - e["ask_subtracted"]
            if net > 0:
                ask_rows.append({
                    "price": float(bk),
                    "added": net,
                    "subtracted": 0.0,
                    "_activity": net,
                })
            elif net < 0:
                ask_rows.append({
                    "price": float(bk),
                    "added": 0.0,
                    "subtracted": -net,
                    "_activity": -net,
                })
        else:
            net = e["bid_added"] - e["bid_subtracted"]
            if net > 0:
                bid_rows.append({
                    "price": float(bk),
                    "added": net,
                    "subtracted": 0.0,
                    "_activity": net,
                })
            elif net < 0:
                bid_rows.append({
                    "price": float(bk),
                    "added": 0.0,
                    "subtracted": -net,
                    "_activity": -net,
                })

    # Top-N adaptativo por actividad absoluta
    ask_rows.sort(key=lambda r: r["_activity"], reverse=True)
    bid_rows.sort(key=lambda r: r["_activity"], reverse=True)
    ask_rows = ask_rows[:TOP_N_PER_SIDE]
    bid_rows = bid_rows[:TOP_N_PER_SIDE]

    # Reordenar por precio descendente para display
    ask_rows.sort(key=lambda r: r["price"], reverse=True)
    bid_rows.sort(key=lambda r: r["price"], reverse=True)

    for r in ask_rows:
        r.pop("_activity", None)
        r["added"] = round(r["added"], 3)
        r["subtracted"] = round(r["subtracted"], 3)
    for r in bid_rows:
        r.pop("_activity", None)
        r["added"] = round(r["added"], 3)
        r["subtracted"] = round(r["subtracted"], 3)

    return {
        "window": window,
        "bucket_size": bucket,
        "window_pct": window_pct,
        "snapshot_count": len(snap_order),
        "current_price": current_price,
        "ts": now_s * 1000,
        "asks": ask_rows,
        "bids": bid_rows,
    }


async def get_orderbook_changes_cached(
    db_path: str,
    window: str,
    bucket: int,
    current_price: float,
) -> dict[str, Any]:
    """Wrapper con cache TTL=30s sobre `compute_orderbook_changes`.

    El cache key incluye solo (window, bucket) — current_price varía
    continuamente pero su impacto en el resultado es marginal dentro de 30s,
    y la cache se invalida con la frecuencia del DepthRecorder de todos modos.
    """
    key = (window, bucket)
    now_m = time.monotonic()

    async with _cache_lock:
        cached = _cache.get(key)
        if cached is not None:
            cached_at, payload = cached
            if now_m - cached_at < CACHE_TTL_S:
                return payload

    payload = await compute_orderbook_changes(db_path, window, bucket, current_price)

    async with _cache_lock:
        _cache[key] = (time.monotonic(), payload)

    return payload


def clear_cache() -> None:
    """Limpia la cache. Útil en tests."""
    _cache.clear()
