"""Tests para backend.api.orderbook_changes."""

from __future__ import annotations

import os
import tempfile
import time

import aiosqlite
import pytest

from backend.api.orderbook_changes import (
    DUPLICATE_TS_WINDOW_S,
    MAX_GAP_S,
    MIN_APPEARANCES,
    TOP_N_PER_SIDE,
    VALID_BUCKETS,
    VALID_WINDOWS,
    WINDOW_CONFIG,
    clear_cache,
    compute_orderbook_changes,
    get_orderbook_changes_cached,
)


# ── Helpers ───────────────────────────────────────────────────────────────


async def _build_db(snapshots: list[tuple[int, float, list[tuple[float, float, float]]]]) -> str:
    """Crea un SQLite temporal con la estructura de depth_history.db.

    Args:
        snapshots: lista de (timestamp, market_price, levels) donde
                   levels = [(price_level, bid_qty, ask_qty), ...].

    Returns:
        Ruta absoluta al archivo SQLite generado.
    """
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    async with aiosqlite.connect(path) as db:
        await db.execute("""
            CREATE TABLE depth_snapshots (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp INTEGER NOT NULL,
                price     REAL NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE depth_levels (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_id INTEGER NOT NULL,
                price_level REAL NOT NULL,
                bid_qty     REAL NOT NULL,
                ask_qty     REAL NOT NULL
            )
        """)

        for ts, price, levels in snapshots:
            cur = await db.execute(
                "INSERT INTO depth_snapshots (timestamp, price) VALUES (?, ?)",
                (ts, price),
            )
            sid = cur.lastrowid
            for pl, bq, aq in levels:
                await db.execute(
                    "INSERT INTO depth_levels (snapshot_id, price_level, bid_qty, ask_qty) "
                    "VALUES (?, ?, ?, ?)",
                    (sid, pl, bq, aq),
                )
        await db.commit()

    return path


# ── Tests ─────────────────────────────────────────────────────────────────


def test_constants_consistency():
    assert VALID_WINDOWS == ("1h", "4h", "12h", "1D")
    assert VALID_BUCKETS == (100, 250)
    assert TOP_N_PER_SIDE == 25
    assert MIN_APPEARANCES >= 2
    assert MAX_GAP_S > 60  # debe ser mayor al intervalo nominal de 30s
    assert 0 < DUPLICATE_TS_WINDOW_S < 30  # menor al intervalo de 30s
    for w in VALID_WINDOWS:
        assert w in WINDOW_CONFIG
        secs, pct = WINDOW_CONFIG[w]
        assert secs > 0 and pct > 0


@pytest.mark.asyncio
async def test_empty_db_returns_empty_payload():
    path = await _build_db([])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        assert out["asks"] == []
        assert out["bids"] == []
        assert out["snapshot_count"] == 0
        assert out["bucket_size"] == 100
        assert out["window"] == "1h"
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_single_snapshot_returns_empty():
    """Con 1 solo snapshot no se pueden computar deltas."""
    now = int(time.time())
    path = await _build_db([
        (now - 100, 96500.0, [(96600.0, 0.0, 10.0)]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        assert out["snapshot_count"] == 1
        assert out["asks"] == []
        assert out["bids"] == []
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_ask_net_change_positive():
    """Ask qty sube y luego baja → se reporta el NET (semántica Bookmap)."""
    now = int(time.time())
    path = await _build_db([
        (now - 200, 96500.0, [(96700.0, 0.0, 5.0)]),
        (now - 170, 96500.0, [(96700.0, 0.0, 15.0)]),   # +10
        (now - 140, 96500.0, [(96700.0, 0.0, 8.0)]),    # -7  → net = +3
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        assert out["snapshot_count"] == 3
        assert len(out["asks"]) == 1
        assert out["bids"] == []
        row = out["asks"][0]
        assert row["price"] == 96700.0
        assert row["added"] == 3.0
        assert row["subtracted"] == 0.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_ask_net_change_negative():
    """Ask qty baja netamente → solo subtracted, added=0."""
    now = int(time.time())
    path = await _build_db([
        (now - 200, 96500.0, [(96700.0, 0.0, 20.0)]),
        (now - 170, 96500.0, [(96700.0, 0.0, 25.0)]),   # +5
        (now - 140, 96500.0, [(96700.0, 0.0, 5.0)]),    # -20 → net = -15
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        row = out["asks"][0]
        assert row["added"] == 0.0
        assert row["subtracted"] == 15.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_zero_net_change_excluded():
    """Bucket con last_qty == first_qty (mismo en primera y última aparición) NO aparece."""
    now = int(time.time())
    path = await _build_db([
        (now - 200, 96500.0, [(96700.0, 0.0, 10.0)]),
        (now - 170, 96500.0, [(96700.0, 0.0, 50.0)]),
        (now - 140, 96500.0, [(96700.0, 0.0, 10.0)]),   # last_ask == first_ask → net = 0
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        assert out["asks"] == []
        assert out["bids"] == []
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_bucket_missing_in_middle_snapshot_no_phantom_cancellation():
    """Bucket presente en t1, AUSENTE en t2, presente en t3 con qty similar a t1.

    Antes (bug): t1=qty>0, t2=qty=0 (asumido) → falso 'subtracted', luego t3 revive →
    también contado como 'added'. Sumando deltas se infla la actividad.

    Ahora: se ignora el snapshot intermedio donde el bucket no aparece. Net = qty(t3)
    − qty(t1). Si son iguales → bucket descartado (sin movimiento direccional).
    """
    now = int(time.time())
    path = await _build_db([
        (now - 300, 96500.0, [(96700.0, 0.0, 20.0), (96800.0, 0.0, 5.0)]),
        (now - 200, 96500.0, [(96800.0, 0.0, 5.0)]),                       # 96700 ausente
        (now - 100, 96500.0, [(96700.0, 0.0, 20.0), (96800.0, 0.0, 5.0)]),  # 96700 vuelve con misma qty
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        # 96700: first=20, last=20 → net=0 → descartado
        # 96800: first=5, last=5 → net=0 → descartado
        assert out["asks"] == []
        assert out["bids"] == []
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_dom_publication_shift_does_not_fabricate_subtractions():
    """Reproduce el bug del VPS: precio se mueve, DOMProcessor deja de publicar
    niveles lejanos. El algoritmo antiguo los reportaba como 'subtracted'.

    Snapshots: t1 publica buckets 96700..97000. t2 y t3 ya no publican 97000
    (DOM cambió de rango). Los buckets 96700..96900 cambian poco.

    Esperado: 97000 NO debe aparecer como subtracted (su última aparición real
    es t1 con qty=8, no hay segundo punto para computar delta → cae bajo
    MIN_APPEARANCES).
    """
    now = int(time.time())
    path = await _build_db([
        (now - 300, 96500.0, [
            (96700.0, 0.0, 5.0), (96800.0, 0.0, 6.0),
            (96900.0, 0.0, 7.0), (97000.0, 0.0, 8.0),
        ]),
        (now - 200, 96500.0, [
            (96700.0, 0.0, 6.0), (96800.0, 0.0, 6.0),
            (96900.0, 0.0, 8.0),
        ]),
        (now - 100, 96500.0, [
            (96700.0, 0.0, 7.0), (96800.0, 0.0, 7.0),
            (96900.0, 0.0, 9.0),
        ]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        prices_with_change = {r["price"] for r in out["asks"]}
        # 97000 aparece solo en 1 snapshot → MIN_APPEARANCES=2 → descartado.
        # NO debe aparecer como subtracted=8.
        assert 97000.0 not in prices_with_change
        # 96700, 96800, 96900 tienen cambios netos pequeños y reales.
        # Verificamos que ninguno reporte un subtracted > qty inicial razonable.
        for row in out["asks"]:
            assert row["subtracted"] < 5.0, f"subtracted artificial en {row}"
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_bucket_with_single_appearance_skipped():
    """Bucket que aparece en 1 sólo snapshot → menos que MIN_APPEARANCES → descartado."""
    now = int(time.time())
    path = await _build_db([
        (now - 300, 96500.0, [(96600.0, 0.0, 100.0)]),
        (now - 200, 96500.0, [(96700.0, 0.0, 10.0)]),
        (now - 100, 96500.0, [(96700.0, 0.0, 15.0)]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        prices = {r["price"] for r in out["asks"]}
        # 96600 aparece 1 vez → descartado (no fabrica subtracted de 100 BTC).
        assert 96600.0 not in prices
        # 96700 aparece 2 veces (cumple MIN_APPEARANCES) → +5 added.
        assert 96700.0 in prices
        row_96700 = next(r for r in out["asks"] if r["price"] == 96700.0)
        assert row_96700["added"] == 5.0
        assert row_96700["subtracted"] == 0.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_bucket_appears_late_is_measured():
    """Bucket ausente al principio y presente al final: usa primera y última
    apariciones reales — no asume qty=0 al principio."""
    now = int(time.time())
    path = await _build_db([
        (now - 300, 96500.0, [(96600.0, 0.0, 50.0)]),
        (now - 200, 96500.0, [(96600.0, 0.0, 50.0), (96800.0, 0.0, 10.0)]),  # 96800 nace
        (now - 100, 96500.0, [(96600.0, 0.0, 50.0), (96800.0, 0.0, 25.0)]),  # 96800 crece
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        row_96800 = next((r for r in out["asks"] if r["price"] == 96800.0), None)
        assert row_96800 is not None
        # Primera aparición real qty=10, última qty=25 → net=+15.
        assert row_96800["added"] == 15.0
        assert row_96800["subtracted"] == 0.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_bid_side_classification_below_current_price():
    """Buckets debajo del precio actual se clasifican como bid."""
    now = int(time.time())
    path = await _build_db([
        (now - 200, 96500.0, [(96200.0, 10.0, 0.0)]),
        (now - 170, 96500.0, [(96200.0, 25.0, 0.0)]),   # +15
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        assert len(out["bids"]) == 1
        assert out["asks"] == []
        assert out["bids"][0]["price"] == 96200.0
        assert out["bids"][0]["added"] == 15.0
        assert out["bids"][0]["subtracted"] == 0.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_bucket_rebucketing_with_250():
    """Distintos price_levels caen al mismo bucket con bucket=250."""
    now = int(time.time())
    # 96712 y 96788 ambos redondean a 96750 con bucket=250
    path = await _build_db([
        (now - 200, 96500.0, [
            (96712.0, 0.0, 3.0),
            (96788.0, 0.0, 2.0),
        ]),
        (now - 170, 96500.0, [
            (96712.0, 0.0, 5.0),
            (96788.0, 0.0, 4.0),
        ]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 250, 96500.0)
        assert len(out["asks"]) == 1
        bk = out["asks"][0]
        assert bk["price"] == 96750.0
        # Snap1 bucket=5, Snap2 bucket=9 → +4
        assert bk["added"] == 4.0
        assert bk["subtracted"] == 0.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_top_n_per_side_filter():
    """Con > TOP_N_PER_SIDE buckets, solo se devuelven los top por actividad."""
    now = int(time.time())
    # 30 buckets ask, cada uno con activity creciente
    levels_a = [(96500.0 + 100 * i, 0.0, 1.0) for i in range(1, 31)]
    levels_b = [(96500.0 + 100 * i, 0.0, 1.0 + i) for i in range(1, 31)]
    path = await _build_db([
        (now - 200, 96500.0, levels_a),
        (now - 170, 96500.0, levels_b),
    ])
    try:
        clear_cache()
        # Usar ventana 1D para evitar que window_pct=1.5% filtre buckets lejanos
        out = await compute_orderbook_changes(path, "1D", 100, 96500.0)
        assert len(out["asks"]) == TOP_N_PER_SIDE
        # Top debe ser el bucket más alejado (mayor delta)
        # i=30 → +30, i=29 → +29, etc. Los top 25 son i=30..6 → precios 99500..97100
        top_prices = {r["price"] for r in out["asks"]}
        assert 99500.0 in top_prices  # bucket i=30 (mayor delta)
        # Buckets más pequeños no deben aparecer
        assert 96600.0 not in top_prices  # bucket i=1 (menor delta)
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_asks_sorted_by_price_desc():
    now = int(time.time())
    path = await _build_db([
        (now - 200, 96500.0, [
            (96600.0, 0.0, 1.0),
            (96700.0, 0.0, 1.0),
            (96800.0, 0.0, 1.0),
        ]),
        (now - 170, 96500.0, [
            (96600.0, 0.0, 5.0),
            (96700.0, 0.0, 10.0),
            (96800.0, 0.0, 7.0),
        ]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        prices = [r["price"] for r in out["asks"]]
        assert prices == sorted(prices, reverse=True)
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_window_pct_filters_out_of_range():
    """Buckets fuera de la ventana de precio del TF deben ser descartados."""
    now = int(time.time())
    # En 1h la ventana es ±1.5% del precio. 96500 ± 1.5% = [95052, 97947].
    # 98500 está fuera → debe ser ignorado.
    path = await _build_db([
        (now - 200, 96500.0, [(98500.0, 0.0, 1.0), (96700.0, 0.0, 1.0)]),
        (now - 170, 96500.0, [(98500.0, 0.0, 10.0), (96700.0, 0.0, 10.0)]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        prices = {r["price"] for r in out["asks"]}
        assert 96700.0 in prices
        assert 98500.0 not in prices
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_invalid_window_raises():
    clear_cache()
    with pytest.raises(ValueError):
        await compute_orderbook_changes("/tmp/x.db", "30m", 100, 96500.0)


@pytest.mark.asyncio
async def test_invalid_bucket_raises():
    clear_cache()
    with pytest.raises(ValueError):
        await compute_orderbook_changes("/tmp/x.db", "1h", 500, 96500.0)


@pytest.mark.asyncio
async def test_invalid_current_price_raises():
    clear_cache()
    with pytest.raises(ValueError):
        await compute_orderbook_changes("/tmp/x.db", "1h", 100, 0.0)


@pytest.mark.asyncio
async def test_cache_hits_within_ttl():
    """La segunda llamada con misma key NO recomputa el cómputo pesado.

    `ts` y `current_price` SÍ se refrescan en cada hit (overlay live).
    Verificamos que las filas pesadas (asks/bids) sean el mismo objeto cacheado.
    """
    now = int(time.time())
    path = await _build_db([
        (now - 200, 96500.0, [(96700.0, 0.0, 1.0)]),
        (now - 170, 96500.0, [(96700.0, 0.0, 5.0)]),
    ])
    try:
        clear_cache()
        first = await get_orderbook_changes_cached(path, "1h", 100, 96500.0)
        second = await get_orderbook_changes_cached(path, "1h", 100, 96500.0)
        # Filas cacheadas — mismo cómputo
        assert first["asks"] == second["asks"]
        assert first["bids"] == second["bids"]
        assert first["snapshot_count"] == second["snapshot_count"]
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_cache_hit_overlays_live_current_price():
    """Cache hit debe devolver el current_price LIVE pasado al wrapper, no el viejo.

    Mantiene cacheadas las filas asks/bids (cómputo pesado) pero refresca el
    precio mostrado en la fila pivote para que la UI no muestre lag.
    """
    now = int(time.time())
    path = await _build_db([
        (now - 200, 96500.0, [(96700.0, 0.0, 1.0)]),
        (now - 170, 96500.0, [(96700.0, 0.0, 5.0)]),
    ])
    try:
        clear_cache()
        first = await get_orderbook_changes_cached(path, "1h", 100, 96500.0)
        # Segunda llamada con DIFERENTE current_price — cache hit pero overlay
        second = await get_orderbook_changes_cached(path, "1h", 100, 96502.5)
        assert first["current_price"] == 96500.0
        assert second["current_price"] == 96502.5
        # Las filas siguen siendo las cacheadas (mismo cómputo)
        assert first["asks"] == second["asks"]
        assert first["bids"] == second["bids"]
        # ts también refrescado (>= primero, puede ser igual o mayor)
        assert second["ts"] >= first["ts"]
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_cache_separate_per_key():
    """Cambiar window o bucket invalida cache (computa de nuevo)."""
    now = int(time.time())
    path = await _build_db([
        (now - 200, 96500.0, [(96700.0, 0.0, 1.0)]),
        (now - 170, 96500.0, [(96700.0, 0.0, 5.0)]),
    ])
    try:
        clear_cache()
        a = await get_orderbook_changes_cached(path, "1h", 100, 96500.0)
        b = await get_orderbook_changes_cached(path, "4h", 100, 96500.0)
        assert a["window"] != b["window"]
        # Diferente window_pct cacheado
        assert a["window_pct"] != b["window_pct"]
    finally:
        os.unlink(path)


# ── Gap detection (segmento continuo más reciente) ────────────────────────


@pytest.mark.asyncio
async def test_continuous_recording_no_gaps_detected():
    """Sin gaps temporales → has_gaps=False, snapshot_count = total."""
    now = int(time.time())
    # 4 snapshots cada 30s = continuo, sin gaps
    path = await _build_db([
        (now - 120, 96500.0, [(96700.0, 0.0, 5.0)]),
        (now -  90, 96500.0, [(96700.0, 0.0, 7.0)]),
        (now -  60, 96500.0, [(96700.0, 0.0, 9.0)]),
        (now -  30, 96500.0, [(96700.0, 0.0, 11.0)]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        assert out["has_gaps"] is False
        assert out["snapshot_count"] == 4
        assert out["total_snapshots_in_window"] == 4
        # Net = 11 - 5 = +6 (todo el bloque continuo)
        row = out["asks"][0]
        assert row["added"] == 6.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_gap_trims_to_recent_segment_only():
    """Reproduce el caso del VPS post-reinicio o laptop con sesiones intermitentes.

    Snapshots: 3 hace mucho (sesión vieja) + GAP de >120s + 3 recientes (sesión nueva).
    El algoritmo debe usar SOLO los 3 recientes — comparar entre sesiones distintas
    produciría artefactos porque el precio se movió en el gap.
    """
    now = int(time.time())
    path = await _build_db([
        # Sesión vieja: bucket con qty bajo
        (now - 1500, 96500.0, [(96700.0, 0.0, 5.0)]),
        (now - 1470, 96500.0, [(96700.0, 0.0, 6.0)]),
        (now - 1440, 96500.0, [(96700.0, 0.0, 7.0)]),
        # GAP de ~1200s entre sesiones
        # Sesión nueva: mismo bucket pero con qty mucho mayor (mercado se movió)
        (now -  240, 96500.0, [(96700.0, 0.0, 200.0)]),
        (now -  210, 96500.0, [(96700.0, 0.0, 210.0)]),
        (now -  180, 96500.0, [(96700.0, 0.0, 220.0)]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        assert out["has_gaps"] is True
        # Total en ventana = 6, pero efectivo = 3 (solo la sesión nueva)
        assert out["total_snapshots_in_window"] == 6
        assert out["snapshot_count"] == 3
        # Net del segmento reciente: 220 - 200 = +20 (NO +215 cruzando el gap)
        row = out["asks"][0]
        assert row["price"] == 96700.0
        assert row["added"] == 20.0
        assert row["subtracted"] == 0.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_multiple_gaps_uses_most_recent_segment():
    """Múltiples gaps en la ventana → usar el segmento más reciente."""
    now = int(time.time())
    path = await _build_db([
        # Segmento 1
        (now - 2500, 96500.0, [(96700.0, 0.0, 1.0)]),
        (now - 2470, 96500.0, [(96700.0, 0.0, 2.0)]),
        # GAP
        # Segmento 2
        (now - 1500, 96500.0, [(96700.0, 0.0, 50.0)]),
        (now - 1470, 96500.0, [(96700.0, 0.0, 60.0)]),
        (now - 1440, 96500.0, [(96700.0, 0.0, 70.0)]),
        # GAP
        # Segmento 3 (el más reciente)
        (now -  120, 96500.0, [(96700.0, 0.0, 100.0)]),
        (now -   90, 96500.0, [(96700.0, 0.0, 110.0)]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        assert out["has_gaps"] is True
        assert out["snapshot_count"] == 2  # solo el segmento 3
        # Net del último segmento: 110 - 100 = +10
        assert out["asks"][0]["added"] == 10.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_gap_segment_with_single_snapshot_returns_empty():
    """Si el segmento más reciente tiene 1 solo snapshot → empty payload.

    Datos no confiables: el recorder acaba de arrancar después de un gap.
    """
    now = int(time.time())
    path = await _build_db([
        # Segmento viejo con varios snapshots
        (now - 2000, 96500.0, [(96700.0, 0.0, 5.0)]),
        (now - 1970, 96500.0, [(96700.0, 0.0, 10.0)]),
        # GAP
        # Segmento reciente con UN solo snapshot (recorder recién arrancó)
        (now -   30, 96500.0, [(96700.0, 0.0, 100.0)]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        assert out["has_gaps"] is True
        assert out["snapshot_count"] == 1
        # No hay suficientes datos para computar deltas → tabla vacía
        assert out["asks"] == []
        assert out["bids"] == []
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_dual_recorder_detected_by_timestamp_collision():
    """Reproduce el bug del VPS: DOS recorders concurrentes con feeds distintos
    escribiendo a la misma DB. Cada uno graba cada 30s pero offset entre ellos
    es < 20s, así que los snapshots aparecen "intercalados de a pares".

    El algoritmo detecta colisión de timestamps y mantiene el snapshot cuyo
    `price` está más cerca de current_price (el feed real), descartando el
    stale (zombie).
    """
    now = int(time.time())
    # Pares intercalados a ~8s de distancia (señal de dual recorder):
    # Serie REAL a 96500, Serie ZOMBIE a 95500 (1% off)
    path = await _build_db([
        (now - 300, 96500.0, [(96700.0, 0.0, 10.0)]),  # real
        (now - 292, 95500.0, [(96700.0, 0.0, 100.0)]),  # zombie (8s después)
        (now - 270, 96500.0, [(96700.0, 0.0, 12.0)]),  # real
        (now - 262, 95500.0, [(96700.0, 0.0, 105.0)]),  # zombie
        (now - 240, 96500.0, [(96700.0, 0.0, 15.0)]),  # real
        (now - 232, 95500.0, [(96700.0, 0.0, 110.0)]),  # zombie
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        # Solo se usan los 3 snapshots reales (price más cercano a current=96500)
        # Net = 15 - 10 = +5 (no +110 mezclando con zombie)
        row = next(r for r in out["asks"] if r["price"] == 96700.0)
        assert row["added"] == 5.0
        assert row["subtracted"] == 0.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_no_collision_when_snapshots_spaced_normally():
    """Snapshots con spacing >= 20s NO se consideran colisión.

    Recording interval normal es 30s. Una sola corrida no genera colisiones.
    """
    now = int(time.time())
    path = await _build_db([
        (now - 120, 96500.0, [(96700.0, 0.0, 5.0)]),
        (now -  90, 96500.0, [(96700.0, 0.0, 7.0)]),
        (now -  60, 96500.0, [(96700.0, 0.0, 9.0)]),
        (now -  30, 96500.0, [(96700.0, 0.0, 11.0)]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        # Todos los snapshots usados, net = 11 - 5 = +6
        assert out["snapshot_count"] == 4
        row = next(r for r in out["asks"] if r["price"] == 96700.0)
        assert row["added"] == 6.0
    finally:
        os.unlink(path)


@pytest.mark.asyncio
async def test_effective_window_seconds_matches_segment_span():
    """`effective_window_seconds` debe reflejar el tiempo real del segmento usado."""
    now = int(time.time())
    path = await _build_db([
        (now - 1500, 96500.0, [(96700.0, 0.0, 5.0)]),   # aislado por gap
        # Gap de 1200s
        (now -  300, 96500.0, [(96700.0, 0.0, 10.0)]),
        (now -  270, 96500.0, [(96700.0, 0.0, 11.0)]),
        (now -  240, 96500.0, [(96700.0, 0.0, 13.0)]),
        (now -  210, 96500.0, [(96700.0, 0.0, 15.0)]),
    ])
    try:
        clear_cache()
        out = await compute_orderbook_changes(path, "1h", 100, 96500.0)
        # Segmento reciente: 4 snapshots de (now-300) a (now-210) = 90s
        assert out["has_gaps"] is True
        assert out["snapshot_count"] == 4
        assert 85 <= out["effective_window_seconds"] <= 95
        # Net en el segmento: 15 - 10 = +5
        assert out["asks"][0]["added"] == 5.0
    finally:
        os.unlink(path)
