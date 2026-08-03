"""Muros persistentes: agregación por lado + selección por ranking.

Contexto (2026-08-03). Dos defectos encadenados hacían que la sección de muros
persistentes —la fuente PRIMARIA de niveles del horizonte swing del módulo AI—
volviera vacía en ventanas largas. Medido contra la DB real: a 24h devolvía 2
muros, a 168h devolvía CERO.

1. **Ceros del otro lado.** `depth_levels` guarda una fila por (snapshot, bucket)
   con AMBOS lados. Un bucket arriba del precio tiene `bid_qty=0`. Promediar el
   lado bid sobre todas las filas metía esos ceros en el promedio del propio
   nivel. Medido: el nivel 64.500 promediaba 32 BTC de bid cuando, siendo muro
   bid de verdad, promediaba 239 (factor 7,4x); en 65.000 el factor era 178x.

2. **Umbral incompatible con datos promediados.** El test "qty media ≥ 3x el
   promedio global" funciona sobre un SNAPSHOT (hay picos de 3x) pero es
   inalcanzable sobre una cantidad promediada en el tiempo: promediar 24h suaviza
   los picos. Medido en la banda ±3%: max/promedio = 1,86x a 24h, 1,82x a 168h,
   p90 = 1,6x. Con umbral 3x calificaban CERO niveles, ni bajándolo a 1,8x.

Ahora los promedios y los conteos son por lado, y la selección es un RANKING por
peso sostenido (tamaño medio cuando presente × fracción del tiempo sostenida).
"""

from __future__ import annotations

import asyncio
import sqlite3
import time

import pytest

from backend.recorder.depth_recorder import DepthRecorder
from backend.indicators.depth.wall_persistence import WallPersistenceAnalyzer


# ── Constructor de una DB sintética con el esquema real ──────────────────────

def _build_db(path: str, snapshots: list[tuple[int, float, list[tuple[float, float, float]]]]) -> None:
    """snapshots: [(offset_segundos_atras, precio, [(nivel, bid_qty, ask_qty), ...])]"""
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE depth_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp INTEGER NOT NULL, price REAL NOT NULL);
        CREATE TABLE depth_levels (
            id INTEGER PRIMARY KEY AUTOINCREMENT, snapshot_id INTEGER NOT NULL,
            price_level REAL NOT NULL, bid_qty REAL NOT NULL, ask_qty REAL NOT NULL);
    """)
    now = int(time.time())
    for ago, price, levels in snapshots:
        cur = con.execute(
            "INSERT INTO depth_snapshots (timestamp, price) VALUES (?, ?)", (now - ago, price)
        )
        sid = cur.lastrowid
        con.executemany(
            "INSERT INTO depth_levels (snapshot_id, price_level, bid_qty, ask_qty) VALUES (?,?,?,?)",
            [(sid, lv, b, a) for lv, b, a in levels],
        )
    con.commit()
    con.close()


def _analyzer(path: str, **kw) -> WallPersistenceAnalyzer:
    rec = DepthRecorder.__new__(DepthRecorder)
    rec.db_path = path
    return WallPersistenceAnalyzer(rec, **kw)


def _run(analyzer, price, hours=24, range_pct=5.0):
    return asyncio.run(
        analyzer.analyze(hours_back=hours, current_price=price, price_range_pct=range_pct)
    )


# ── 1. Ceros del otro lado ───────────────────────────────────────────────────

def test_zero_side_rows_do_not_crush_the_average(tmp_path):
    """EL DEFECTO #1: un nivel que pasó la mitad del período arriba del precio.

    Mientras estuvo arriba tenía bid=0. Su promedio bid REAL, cuando fue muro
    bid, es 200 BTC. Promediando los ceros daría 100 — la mitad.
    """
    db = str(tmp_path / "zeros.db")
    snaps = []
    # 60 snapshots: en la mitad el nivel 100.000 es bid (200 BTC), en la otra es ask
    for i in range(60):
        ago = (60 - i) * 30
        if i < 30:
            snaps.append((ago, 100_500.0, [(100_000.0, 200.0, 0.0), (99_000.0, 40.0, 0.0)]))
        else:
            snaps.append((ago, 99_500.0, [(100_000.0, 0.0, 30.0), (99_000.0, 40.0, 0.0)]))
    _build_db(db, snaps)

    r = _run(_analyzer(db, min_wall_btc=0.0), 100_000.0)
    wall = next(w for w in r["persistent_bid_walls"] if w["price"] == 100_000.0)

    assert wall["avg_bid_qty"] == pytest.approx(200.0), "los ceros del otro lado se colaron"
    # Y la persistencia es POR LADO: fue muro bid en 30 de 60 snapshots.
    assert wall["persistence_pct"] == pytest.approx(50.0)


def test_side_persistence_is_not_bucket_existence(tmp_path):
    """La persistencia mide "fue muro de ESTE lado", no "el bucket existió".

    El nivel existe en el 100% de los snapshots pero solo tuvo bid en el 20%.
    Reportar 100% sería afirmar una permanencia que nunca tuvo.
    """
    db = str(tmp_path / "side.db")
    snaps = [
        (ago, 100_000.0, [(99_500.0, 300.0 if i < 20 else 0.0, 0.0 if i < 20 else 300.0)])
        for i, ago in enumerate(range((100) * 30, 0, -30))
    ]
    _build_db(db, snaps)

    r = _run(_analyzer(db, min_wall_btc=0.0, min_appearances_pct=0.10), 100_000.0)
    bid = next(w for w in r["persistent_bid_walls"] if w["price"] == 99_500.0)
    ask = next(w for w in r["persistent_ask_walls"] if w["price"] == 99_500.0)

    assert bid["persistence_pct"] == pytest.approx(20.0)
    assert ask["persistence_pct"] == pytest.approx(80.0)


# ── 2. Ranking en vez de umbral ──────────────────────────────────────────────

def _flat_book(n_snaps: int = 60) -> list:
    """Libro PAREJO: ningún nivel llega a 3x el promedio.

    Es la forma real de los datos promediados en el tiempo (medido: max/promedio
    = 1,86x). Con el umbral viejo esto devolvía cero muros.
    """
    levels_spec = [
        (99_900.0, 300.0), (99_800.0, 260.0), (99_700.0, 240.0),
        (99_600.0, 220.0), (99_500.0, 200.0), (99_400.0, 190.0),
        (99_300.0, 180.0), (99_200.0, 170.0),
    ]
    return [
        (ago, 100_000.0, [(lv, qty, 0.0) for lv, qty in levels_spec])
        for ago in range(n_snaps * 30, 0, -30)
    ]


def test_flat_book_still_returns_walls(tmp_path):
    """EL DEFECTO #2: con un libro parejo el umbral 3x no dispara nunca.

    Acá el mayor nivel es 300 sobre un promedio de 220 → 1,36x. Bajo el criterio
    viejo la sección volvía VACÍA. El ranking devuelve los más pesados igual.
    """
    db = str(tmp_path / "flat.db")
    _build_db(db, _flat_book())

    r = _run(_analyzer(db, top_n=3), 100_000.0)
    prices = [w["price"] for w in r["persistent_bid_walls"]]

    assert len(prices) == 3
    assert set(prices) == {99_900.0, 99_800.0, 99_700.0}  # los 3 más pesados
    # Ninguno llega a 3x: con el umbral viejo no habría salido ninguno.
    assert all(w["wall_strength"] < 3.0 for w in r["persistent_bid_walls"])


def test_ranking_is_by_sustained_weight_not_by_proximity(tmp_path):
    """El recorte a top-N es por PESO SOSTENIDO, no por cercanía al precio.

    Es la regresión que más importa: el módulo AI dejó de anclar en niveles
    pegados al precio justamente por esto. El nivel más cercano acá es el más
    liviano y no debe desplazar a los pesados de más lejos.
    """
    db = str(tmp_path / "rank.db")
    # OJO con el fixture: el nivel cercano tiene que SUPERAR el piso absoluto de
    # BTC, si no lo descarta el piso antes de llegar al ranking y el test pasaría
    # aunque el recorte se hiciera por cercanía (no discriminaría nada).
    levels = [
        (99_990.0, 100.0),  # pegadísimo al precio, el más liviano de los tres
        (99_500.0, 400.0),  # lejos, pesadísimo
        (99_400.0, 380.0),
    ]
    _build_db(db, [
        (ago, 100_000.0, [(lv, q, 0.0) for lv, q in levels])
        for ago in range(60 * 30, 0, -30)
    ])

    r = _run(_analyzer(db, top_n=2), 100_000.0)
    prices = [w["price"] for w in r["persistent_bid_walls"]]

    assert 99_990.0 not in prices
    assert set(prices) == {99_500.0, 99_400.0}


def test_presentation_order_is_by_distance_after_the_cut(tmp_path):
    """El orden de presentación sí es por cercanía — pero DESPUÉS del recorte.

    OJO con el fixture: NO sirve `_flat_book()`, donde el peso decrece junto con
    la distancia — ahí el orden por peso y el orden por cercanía coinciden y la
    aserción pasa aunque se recorte por cercanía. Hace falta que los pesados
    estén LEJOS, para que el conjunto seleccionado y el orden de salida sean dos
    hechos independientes.
    """
    db = str(tmp_path / "order.db")
    levels = [
        (99_950.0, 60.0),   # cerca y liviano  -> NO debe entrar
        (99_600.0, 400.0),  # lejos y pesado   -> entra
        (99_500.0, 380.0),  # más lejos aún    -> entra
        (99_700.0, 300.0),  # intermedio       -> entra
    ]
    _build_db(db, [
        (ago, 100_000.0, [(lv, q, 0.0) for lv, q in levels])
        for ago in range(60 * 30, 0, -30)
    ])

    walls = _run(_analyzer(db, top_n=3), 100_000.0)["persistent_bid_walls"]

    # El recorte fue por peso: el cercano y liviano quedó afuera...
    assert 99_950.0 not in [w["price"] for w in walls]
    # ...y los que sobrevivieron salen ordenados por cercanía.
    dists = [abs(w["distance_pct"]) for w in walls]
    assert dists == sorted(dists)
    assert [w["price"] for w in walls] == [99_700.0, 99_600.0, 99_500.0]


# ── 3.b Correcciones de la ronda de revisión ─────────────────────────────────

def test_side_flipping_level_is_not_dropped_from_both_sides(tmp_path):
    """W2: el piso pasó a contarse POR LADO, y eso lo volvió más estricto.

    Un nivel que en una semana volátil fue bid ~32% del tiempo y ask ~28% pasaba
    el piso viejo (contaba la existencia del bucket: 60%) y con 0,30 por lado
    quedaba descartado de AMBOS lados — vaciando la sección por otra vía.
    """
    db = str(tmp_path / "flip.db")
    snaps = []
    for i, ago in enumerate(range(100 * 30, 0, -30)):
        if i < 32:
            lv = [(99_500.0, 250.0, 0.0)]
        elif i < 60:
            lv = [(99_500.0, 0.0, 250.0)]
        else:
            lv = [(99_500.0, 0.0, 0.0)]
        snaps.append((ago, 100_000.0, lv))
    _build_db(db, snaps)

    r = _run(_analyzer(db), 100_000.0)
    assert [w["price"] for w in r["persistent_bid_walls"]] == [99_500.0]
    assert [w["price"] for w in r["persistent_ask_walls"]] == [99_500.0]


def test_unknown_side_age_is_none_not_false(tmp_path):
    """W4: sin dato de antigüedad del lado, `is_new=False` sería una afirmación.

    Caerse al `first_seen` global mezclaría lados: un nivel que fue ask hace
    días y recién ahora es muro bid reportaría 72h de antigüedad para su lado
    bid y apagaría la alerta de spoofing justo donde hace falta.
    """
    db = str(tmp_path / "age.db")
    _build_db(db, _flat_book())

    an = _analyzer(db, top_n=2)
    real = an.recorder.get_aggregated_levels

    async def esquema_viejo(**kw):
        rows, total = await real(**kw)
        for r in rows:  # un recorder anterior no trae NINGUNA de las 4 columnas
            for k in ("bid_appearances", "ask_appearances", "bid_first_seen", "ask_first_seen"):
                r.pop(k, None)
        return rows, total

    an.recorder.get_aggregated_levels = esquema_viejo
    walls = _run(an, 100_000.0)["persistent_bid_walls"]

    assert len(walls) == 2  # degrada, no rompe
    assert all(w["is_new"] is None for w in walls)
    assert all(w["first_seen_hours_ago"] is None for w in walls)


def test_duplicate_rows_cannot_push_persistence_over_100(tmp_path):
    """W6: `depth_levels` no tiene UNIQUE(snapshot_id, price_level).

    Una fila duplicada (backfill manual, un segundo escritor) inflaría un
    SUM(CASE...) y daría persistencia > 100%. El conteo por snapshot es inmune.
    """
    db = str(tmp_path / "dupes.db")
    _build_db(db, [
        # el mismo nivel DOS veces en cada snapshot
        (ago, 100_000.0, [(99_500.0, 200.0, 0.0), (99_500.0, 200.0, 0.0)])
        for ago in range(60 * 30, 0, -30)
    ])

    wall = _run(_analyzer(db), 100_000.0)["persistent_bid_walls"][0]
    assert wall["persistence_pct"] <= 100.0


def test_settings_drive_the_defaults(monkeypatch, tmp_path):
    """W5: son parámetros de calibración por mercado, no constantes de código."""
    from backend.config import settings

    monkeypatch.setattr(settings, "wall_persistence_top_n", 2)
    monkeypatch.setattr(settings, "wall_persistence_min_wall_btc", 999.0)
    monkeypatch.setattr(settings, "wall_persistence_min_appearances_pct", 0.15)

    db = str(tmp_path / "settings.db")
    _build_db(db, _flat_book())

    an = _analyzer(db)  # sin kwargs: debe leer settings
    assert an.top_n == 2
    assert an.min_wall_btc == 999.0
    assert _run(an, 100_000.0)["persistent_bid_walls"] == []  # el piso de 999 corta todo


def test_top_n_is_respected(tmp_path):
    db = str(tmp_path / "topn.db")
    _build_db(db, _flat_book())
    assert len(_run(_analyzer(db, top_n=2), 100_000.0)["persistent_bid_walls"]) == 2
    assert len(_run(_analyzer(db, top_n=8), 100_000.0)["persistent_bid_walls"]) == 8


# ── 3. Pisos ─────────────────────────────────────────────────────────────────

def test_absolute_btc_floor_keeps_a_thin_book_empty(tmp_path):
    """Un ranking sin piso listaría 6 niveles de juguete en un libro vacío."""
    db = str(tmp_path / "thin.db")
    _build_db(db, [
        (ago, 100_000.0, [(99_900.0, 2.0, 0.0), (99_800.0, 1.5, 0.0)])
        for ago in range(60 * 30, 0, -30)
    ])

    assert _run(_analyzer(db, min_wall_btc=25.0), 100_000.0)["persistent_bid_walls"] == []
    assert len(_run(_analyzer(db, min_wall_btc=0.0), 100_000.0)["persistent_bid_walls"]) == 2


def test_persistence_floor_drops_a_flash_wall(tmp_path):
    """Un muro enorme que apareció 2 minutos no es un nivel: es un evento."""
    db = str(tmp_path / "flash.db")
    snaps = []
    for i, ago in enumerate(range(60 * 30, 0, -30)):
        lv = [(99_500.0, 250.0, 0.0)]
        if i >= 56:  # solo los últimos 4 snapshots (~6%)
            lv.append((99_900.0, 5000.0, 0.0))
        snaps.append((ago, 100_000.0, lv))
    _build_db(db, snaps)

    prices = [w["price"] for w in _run(_analyzer(db), 100_000.0)["persistent_bid_walls"]]
    assert 99_900.0 not in prices, "un muro flash de 5000 BTC no puede rankear como persistente"
    assert 99_500.0 in prices


# ── 4. Degradación honesta ───────────────────────────────────────────────────

def test_insufficient_history_reports_insufficient(tmp_path):
    db = str(tmp_path / "cold.db")
    _build_db(db, [(30, 100_000.0, [(99_900.0, 300.0, 0.0)])])

    r = _run(_analyzer(db), 100_000.0)
    assert r["analysis_quality"] == "INSUFFICIENT"
    assert r["persistent_bid_walls"] == []


def test_no_price_reference_returns_empty(tmp_path):
    db = str(tmp_path / "noprice.db")
    _build_db(db, _flat_book())
    r = _run(_analyzer(db), 0.0)
    assert r["persistent_bid_walls"] == []
    assert r["persistent_ask_walls"] == []


def test_falls_back_when_recorder_has_no_side_counts(tmp_path):
    """Un recorder de esquema anterior no trae los conteos por lado.

    Debe degradar al conteo total en vez de romper — el analyzer y el recorder
    pueden desplegarse por separado.
    """
    db = str(tmp_path / "legacy.db")
    _build_db(db, _flat_book())

    an = _analyzer(db, top_n=3)
    real = an.recorder.get_aggregated_levels

    async def sin_conteos_por_lado(**kw):
        rows, total = await real(**kw)
        for r in rows:
            r.pop("bid_appearances", None)
            r.pop("ask_appearances", None)
        return rows, total

    an.recorder.get_aggregated_levels = sin_conteos_por_lado
    r = _run(an, 100_000.0)
    assert len(r["persistent_bid_walls"]) == 3
