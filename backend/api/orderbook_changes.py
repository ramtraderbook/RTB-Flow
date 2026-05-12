"""Order Book Changes — net change aggregator sobre depth_history.db.

Calcula el **cambio neto** (qty_final − qty_inicial) del orderbook por bucket
de precio en una ventana temporal. Lee snapshots del DepthRecorder 30s/SQLite.

Semántica:
- Net > 0 → cantidad NETA agregada en la ventana (se publica como `added`).
- Net < 0 → cantidad NETA restada en la ventana (se publica como `subtracted`,
  valor absoluto positivo).
- Net = 0 → el bucket se descarta (sin movimiento direccional).

Esto reproduce el comportamiento de plataformas tipo Bookmap, donde cada fila
muestra solo UN lado (verde si neto positivo, rojo si neto negativo).

Robustez frente a publicación variable del DOM (v2):
El DOMProcessor publica distintos rangos de niveles en cada snapshot según
proximidad al spread y agregación interna. Eso implica que un bucket puede
aparecer en un snapshot y NO aparecer en el siguiente — no porque haya sido
cancelado sino porque dejó de publicarse. El algoritmo anterior trataba toda
ausencia como qty=0 → reportaba cancelaciones falsas (toda la tabla en rojo
cuando el precio se movía).

Algoritmo actual:
1. Cargar todos los snapshots de la ventana.
2. Detectar gaps temporales entre snapshots consecutivos (> MAX_GAP_S = 120s)
   → indica que el recorder se pausó o reinició entremedio.
3. Segmentar la corrida en bloques continuos. **Usar solo el segmento más
   reciente** para evitar comparar qty atravesando pausas (durante las
   cuales el precio probablemente se movió, generando artefactos).
4. Para cada bucket, registrar únicamente los snapshots del segmento efectivo
   donde aparece.
5. Si aparece en menos de `MIN_APPEARANCES` snapshots → se descarta.
6. Net = qty(last_appearance) − qty(first_appearance).

El payload incluye `effective_window_seconds` (cuánto cubre realmente la
ventana efectiva tras trimming) y `has_gaps` (bool) para que el frontend
informe al usuario cuando la ventana solicitada se vio reducida por gaps
de grabación.

Trade-off: si una liquidez se cancela del todo y el DOM deja de publicarla,
el algoritmo registra como `last` el último snapshot donde aún se publicaba
(qty residual o 0 explícito). No fabrica subtracted ficticios.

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

# Mínimo de snapshots en los que un bucket debe aparecer para considerarlo
# medible. Por debajo de este umbral, el bucket se descarta (sin datos
# confiables para computar net). Vale para todos los TFs por igual: si un
# bucket solo aparece 1 vez no podemos calcular un delta; si aparece pocas
# veces el resultado es ruido.
MIN_APPEARANCES: int = 2

# Gap máximo entre dos snapshots consecutivos para considerarlos parte de
# la misma "corrida continua". Mayor que esto = el recorder se pausó o
# reinició entre medio. El intervalo nominal de grabación es 30s; usamos
# 120s (= 4× el intervalo) para tolerar latencias normales pero detectar
# pausas reales sin falsos positivos.
MAX_GAP_S: int = 120

# Detección de DUAL-RECORDER: dos procesos backend escribiendo simultáneamente
# a depth_history.db con feeds de mercado distintos. Se detecta por TIMESTAMP
# COLLISION — el recorder graba cada 30s, así que dos snapshots dentro de
# DUPLICATE_TS_WINDOW_S segundos casi seguro son de procesos distintos. Cuando
# se detecta una colisión, se mantiene el snapshot cuyo `price` está más cerca
# del `current_price` (feed real) y se descarta el otro (feed stale).
# Threshold de 20s: el intervalo nominal es 30s, una colisión < 20s es señal
# inequívoca de dual recorder (un recorder solo no graba dos veces tan rápido).
DUPLICATE_TS_WINDOW_S: int = 20

# Cache: (window, bucket) -> (monotonic_ts, payload)
_cache: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}
_cache_lock = asyncio.Lock()


def _empty_payload(
    window: str,
    bucket: int,
    window_pct: float,
    current_price: float,
    snap_count: int = 0,
    total_in_window: int = 0,
    effective_window_seconds: int = 0,
    has_gaps: bool = False,
) -> dict[str, Any]:
    return {
        "window": window,
        "bucket_size": bucket,
        "window_pct": window_pct,
        "snapshot_count": snap_count,
        "total_snapshots_in_window": total_in_window,
        "effective_window_seconds": effective_window_seconds,
        "has_gaps": has_gaps,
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
    snap_ts: dict[int, int] = {}
    snap_price: dict[int, float] = {}  # mid-price del snapshot (para outlier filter)

    try:
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT s.id AS sid, s.timestamp AS ts, s.price AS sprice,
                       l.price_level, l.bid_qty, l.ask_qty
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
                        snap_ts[sid] = int(row["ts"])
                        snap_price[sid] = float(row["sprice"])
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

    # Detección de DUAL-RECORDER: si encontramos dos snapshots con timestamps
    # muy cercanos (< DUPLICATE_TS_WINDOW_S), hay dos recorders concurrentes.
    # Mantenemos el snapshot cuyo `price` está más cerca de `current_price`
    # (feed real del mercado) y descartamos el otro (feed stale del zombie).
    if len(snap_order) >= 2:
        # snap_order ya está ordenado cronológicamente por la query.
        kept: list[int] = [snap_order[0]]
        removed_dup = 0
        for sid in snap_order[1:]:
            prev_sid = kept[-1]
            dt = snap_ts[sid] - snap_ts[prev_sid]
            if dt < DUPLICATE_TS_WINDOW_S:
                # Colisión: elegir el que tenga price más cercano a current_price
                d_curr  = abs(snap_price[sid]      - current_price)
                d_prev  = abs(snap_price[prev_sid] - current_price)
                if d_curr < d_prev:
                    # El actual es mejor: reemplaza al previo
                    kept[-1] = sid
                # else: descartamos el actual (no lo agregamos)
                removed_dup += 1
            else:
                kept.append(sid)
        if removed_dup > 0:
            logger.info(
                "orderbook_changes: descartados %d snapshots por colisión de "
                "timestamp (< %ds) — probable dual-recorder. current=%.1f",
                removed_dup, DUPLICATE_TS_WINDOW_S, current_price,
            )
        snap_order = kept

    total_in_window = len(snap_order)
    if total_in_window < 2:
        return _empty_payload(
            window, bucket, window_pct, current_price,
            snap_count=total_in_window, total_in_window=total_in_window,
        )

    # Detectar gaps temporales y segmentar la corrida en bloques continuos.
    # Usamos SOLO el segmento más reciente para evitar cruzar pausas/reinicios
    # del recorder, que producirían artefactos al comparar qty antes y después
    # del gap (precio probablemente se movió en el medio).
    segments: list[list[int]] = []
    current_seg: list[int] = [snap_order[0]]
    for i in range(1, len(snap_order)):
        prev_ts = snap_ts[snap_order[i - 1]]
        this_ts = snap_ts[snap_order[i]]
        if this_ts - prev_ts > MAX_GAP_S:
            segments.append(current_seg)
            current_seg = []
        current_seg.append(snap_order[i])
    if current_seg:
        segments.append(current_seg)

    has_gaps = len(segments) > 1
    effective_snap_order = segments[-1]  # segmento más reciente
    effective_count = len(effective_snap_order)

    if effective_count < 2:
        return _empty_payload(
            window, bucket, window_pct, current_price,
            snap_count=effective_count, total_in_window=total_in_window,
            has_gaps=has_gaps,
        )

    effective_window_seconds = (
        snap_ts[effective_snap_order[-1]] - snap_ts[effective_snap_order[0]]
    )

    # Por cada bucket trackeamos solo los snapshots donde APARECE realmente,
    # restringido al segmento continuo más reciente.
    # Estructura: bk -> {"first": [bid, ask], "last": [bid, ask], "count": n}
    bucket_track: dict[float, dict[str, Any]] = {}

    for sid in effective_snap_order:
        buckets_in_snap = snapshots[sid]
        for bk, qtys in buckets_in_snap.items():
            track = bucket_track.get(bk)
            if track is None:
                bucket_track[bk] = {
                    "first": [qtys[0], qtys[1]],
                    "last":  [qtys[0], qtys[1]],
                    "count": 1,
                }
            else:
                track["last"] = [qtys[0], qtys[1]]
                track["count"] += 1

    ask_rows: list[dict[str, Any]] = []
    bid_rows: list[dict[str, Any]] = []

    # Net = qty(última aparición) − qty(primera aparición), por lado.
    # Esto NO trata la ausencia de un bucket en algún snapshot como qty=0:
    # solo se considera lo que efectivamente se publicó.
    for bk, track in bucket_track.items():
        if track["count"] < MIN_APPEARANCES:
            continue
        first_bid, first_ask = track["first"]
        last_bid,  last_ask  = track["last"]

        if bk >= current_price:
            net = last_ask - first_ask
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
            net = last_bid - first_bid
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
        "snapshot_count": effective_count,
        "total_snapshots_in_window": total_in_window,
        "effective_window_seconds": effective_window_seconds,
        "has_gaps": has_gaps,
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
    continuamente pero su impacto en el cómputo pesado (filas, net change) es
    marginal dentro de 30s.

    Para evitar mostrar un precio actual desfasado en la UI (el endpoint suele
    consumirse cada pocos segundos pero el cómputo se cachea), al servir un
    cache hit hacemos OVERLAY de `current_price` y `ts` LIVE sobre el payload.
    Las filas asks/bids y la metadata pesada siguen viniendo del cache.
    """
    key = (window, bucket)
    now_m = time.monotonic()

    async with _cache_lock:
        cached = _cache.get(key)
        if cached is not None:
            cached_at, payload = cached
            if now_m - cached_at < CACHE_TTL_S:
                # Cache hit: overlay LIVE current_price + ts.
                return {
                    **payload,
                    "current_price": current_price,
                    "ts": int(time.time() * 1000),
                }

    payload = await compute_orderbook_changes(db_path, window, bucket, current_price)

    async with _cache_lock:
        _cache[key] = (time.monotonic(), payload)

    return payload


def clear_cache() -> None:
    """Limpia la cache. Útil en tests."""
    _cache.clear()
