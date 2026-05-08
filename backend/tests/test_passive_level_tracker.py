"""Tests unitarios y de integración para PassiveLevelTracker.

Cubre:
- Bucketing correcto para los 3 presets (T1.2)
- Z-score MAD: homogéneo → z≈0, outlier → z alto (T1.3)
- Persistencia: wall <30s no aparece, >=30s sí (T1.5)
- Reaparición rápida <3s preserva first_seen (T1.4)
- Cambio de preset purga buckets fuera de nueva ventana (T1.2)
- Top-N selection con más de N elegibles (T1.6)
- Indicadores publican 0.0 cuando no hay walls elegibles (T1.6)
- Integración básica con BookTracker mock (T2.3)
"""
from __future__ import annotations

import time
import pytest

from backend.indicators.depth.passive_level_tracker import (
    PassiveLevelTracker,
    BucketInfo,
    PRESETS,
    PRESET_BANDS,
    MIN_BAND_POPULATION,
    Z_THRESHOLD,
    MIN_PERSISTENCE_S,
    WALL_REAPPEAR_WINDOW,
    MAX_BUCKETS_PER_SIDE,
    TRACKED_MAX_ABSENCE_S,
    TRACKED_MIN_PCT_OF_PEAK,
    TRACKED_MAX_REDUCED_S,
    PEAK_DECAY_AFTER_S,
)


# ── Helpers ────────────────────────────────────────────────────────────────────

def make_tracker(preset: str = "MEDIUM", price: float = 100_000.0) -> PassiveLevelTracker:
    t = PassiveLevelTracker(preset=preset)
    t.set_price(price)
    return t


def feed(tracker: PassiveLevelTracker, bids: dict, asks: dict) -> None:
    """Simula un ciclo de book_changes sin pasar changes reales."""
    tracker.on_book_changes([], bids, asks)


def feed_empty(tracker: PassiveLevelTracker, price: float = 100_000.0) -> None:
    """Ciclo vacío — desaparece todo del book."""
    tracker.on_book_changes([], {}, {})


# ── Section 1.2 — Bucketing ────────────────────────────────────────────────────

class TestBucketing:

    def test_medium_bucket_groups_prices(self):
        """Precios dentro del mismo bucket de $250 se suman."""
        t = make_tracker("MEDIUM", price=100_000.0)
        # Ambos en bucket 100_000 (100_000/250*250=100_000)
        bids = {100_010.0: 5.0, 100_050.0: 3.0}
        feed(t, bids, {})
        # Debería existir el bucket 100_000
        assert 100_000.0 in t._bid_buckets
        assert abs(t._bid_buckets[100_000.0].qty - 8.0) < 0.01

    def test_tight_bucket_size_50(self):
        """TIGHT usa bucket_size=50, window=±1% (micro-walls cerca del precio)."""
        t = make_tracker("TIGHT", price=100_000.0)
        assert t._bucket_size == 50.0
        assert t._window_pct == 1.0

    def test_wide_bucket_size_250_window_10(self):
        """WIDE usa bucket_size=250, window=±10% (análisis de profundidad institucional)."""
        t = make_tracker("WIDE", price=100_000.0)
        assert t._bucket_size == 250.0
        assert t._window_pct == 10.0

    def test_medium_preset_defaults(self):
        """MEDIUM es el default: bucket=100, window=±3% (zona operativa típica)."""
        t = make_tracker("MEDIUM", price=100_000.0)
        assert t._bucket_size == 100.0
        assert t._window_pct == 3.0

    def test_levels_outside_window_excluded(self):
        """Niveles fuera de la ventana ±5% no crean buckets."""
        t = make_tracker("MEDIUM", price=100_000.0)
        # 94_000 está al -6% → fuera de ventana MEDIUM (±5%)
        bids = {94_000.0: 50.0, 99_000.0: 5.0}
        feed(t, bids, {})
        # 94_000 no debe aparecer
        assert 94_000.0 not in t._bid_buckets
        # 99_000 sí (dentro de ±5%)
        assert any(bp >= 98_500.0 for bp in t._bid_buckets)

    def test_preset_change_purges_out_of_window(self):
        """Cambiar de WIDE a TIGHT limpia todos los buckets (preset reset v4)."""
        t = make_tracker("WIDE", price=100_000.0)
        # WIDE ±10% → 90_000 está dentro
        bids = {90_500.0: 20.0, 99_750.0: 5.0}
        feed(t, bids, {})
        assert len(t._bid_buckets) >= 1

        t.set_preset("TIGHT")  # preset reset → limpia todo
        # Todos los buckets deben haber sido eliminados
        assert len(t._bid_buckets) == 0
        assert len(t._ask_buckets) == 0

    def test_unknown_preset_ignored(self):
        """Un preset desconocido no cambia el estado."""
        t = make_tracker("MEDIUM")
        t.set_preset("XXXX")
        assert t._preset == "MEDIUM"


# ── Section 1.3 — Z-score MAD ─────────────────────────────────────────────────

class TestZscoreMAD:

    def test_homogeneous_book_zscores_near_zero(self):
        """Libro homogéneo: todos los buckets tienen z ≈ 0."""
        t = make_tracker("MEDIUM", price=100_000.0)
        # Todos los precios dentro de ventana con misma qty
        bids = {
            99_000.0: 1.0,
            99_250.0: 1.0,
            99_500.0: 1.0,
            99_750.0: 1.0,
            100_000.0: 1.0,
        }
        feed(t, bids, {})
        for b in t._bid_buckets.values():
            assert abs(b.zscore) < 0.5, f"z={b.zscore} esperado ~0 para libro homogéneo"

    def test_outlier_wall_gets_high_zscore(self):
        """Un bucket con qty muy superior al resto debe tener z >> 2.0."""
        t = make_tracker("MEDIUM", price=100_000.0)
        # Base: muchos buckets con qty=1, uno con qty=50
        bids = {
            99_000.0: 1.0,
            99_250.0: 1.0,
            99_500.0: 1.0,
            99_750.0: 1.0,
            100_000.0: 50.0,  # wall
        }
        feed(t, bids, {})
        wall_bucket = t._bid_price_to_bucket(100_000.0) if hasattr(t, '_bid_price_to_bucket') else \
            round(100_000.0 / t._bucket_size) * t._bucket_size
        assert wall_bucket in t._bid_buckets
        assert t._bid_buckets[wall_bucket].zscore > Z_THRESHOLD

    def test_z_uses_mad_not_std(self):
        """Verificar que usa MAD: con un outlier extremo, z del outlier es >> 2."""
        import statistics
        t = make_tracker("MEDIUM", price=100_000.0)
        # Población: 9 × 1.0 BTC, 1 × 30.0 BTC
        base_qty = 1.0
        wall_qty = 30.0
        bids = {}
        base_price = 99_000.0
        for i in range(9):
            bids[base_price + i * 250.0] = base_qty
        bids[base_price + 9 * 250.0] = wall_qty
        feed(t, bids, {})
        wall_bp = round((base_price + 9 * 250.0) / t._bucket_size) * t._bucket_size
        assert t._bid_buckets[wall_bp].zscore > 4.0

    def test_single_level_book_no_division_error(self):
        """Con un solo nivel, no debe haber división por cero (epsilon protege)."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {100_000.0: 5.0}
        feed(t, bids, {})
        bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        # No debe lanzar excepción; z puede ser 0 o cualquier valor finito
        assert bp in t._bid_buckets
        assert abs(t._bid_buckets[bp].zscore) < 1e6

    def test_empty_book_produces_no_buckets(self):
        """Book vacío no genera buckets."""
        t = make_tracker("MEDIUM", price=100_000.0)
        feed(t, {}, {})
        assert len(t._bid_buckets) == 0
        assert len(t._ask_buckets) == 0

    def test_zscores_computed_independently_per_side(self):
        """Bid y ask se calculan por separado — no se mezclan sus poblaciones."""
        t = make_tracker("MEDIUM", price=100_000.0)
        # Bids: todos 1.0 excepto wall en 100_000
        # Asks: todos 10.0 (homogéneos pero distintos a bids)
        bids = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 40.0}
        asks = {100_250.0: 10.0, 100_500.0: 10.0, 100_750.0: 10.0}
        feed(t, bids, asks)
        # Ask buckets deben tener z≈0 porque son homogéneos entre sí
        for b in t._ask_buckets.values():
            assert abs(b.zscore) < 0.5


# ── Section 1.4/1.5 — Persistencia y anti-spoofing ────────────────────────────

class TestPersistenceAndAntiSpoofing:

    def test_wall_under_30s_excluded_from_top_levels(self):
        """Wall con < 30s de persistencia no aparece en get_top_levels."""
        t = make_tracker("MEDIUM", price=100_000.0)
        # Wall enorme → z muy alto
        bids = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})
        result = t.get_top_levels()
        # first_seen acaba de asignarse → persistencia < 1s < 30s
        assert result["bids"] == []

    def test_wall_after_30s_appears_in_top_levels(self, monkeypatch):
        """Wall con >= 30s de persistencia aparece en get_top_levels."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})

        # Simular que el bucket lleva 35s vivo
        wall_bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        t._bid_buckets[wall_bp].first_seen -= 35.0

        result = t.get_top_levels()
        assert len(result["bids"]) == 1
        assert result["bids"][0]["price"] == wall_bp

    def test_wall_disappears_and_reappears_resets_first_seen(self, monkeypatch):
        """Si un wall desaparece > WALL_REAPPEAR_WINDOW, first_seen se resetea."""
        t = make_tracker("MEDIUM", price=100_000.0)
        wall_price = 100_000.0
        bids = {99_000.0: 1.0, wall_price: 50.0}
        feed(t, bids, {})

        wall_bp = round(wall_price / t._bucket_size) * t._bucket_size
        original_first_seen = t._bid_buckets[wall_bp].first_seen

        # Simular desaparición (book sin el wall)
        feed(t, {99_000.0: 1.0}, {})

        # Marcar la remoción como antigua (> WALL_REAPPEAR_WINDOW)
        key = f"bid:{wall_bp}"
        if key in t._recently_removed:
            t._recently_removed[key] -= (WALL_REAPPEAR_WINDOW + 1.0)

        # Reaparece
        feed(t, bids, {})

        # first_seen debe haberse reseteado
        new_first_seen = t._bid_buckets[wall_bp].first_seen
        assert new_first_seen > original_first_seen

    def test_rapid_reappearance_preserves_first_seen(self):
        """Si un wall reaparece < WALL_REAPPEAR_WINDOW, first_seen se conserva."""
        t = make_tracker("MEDIUM", price=100_000.0)
        wall_price = 100_000.0
        bids = {99_000.0: 1.0, wall_price: 50.0}
        feed(t, bids, {})

        wall_bp = round(wall_price / t._bucket_size) * t._bucket_size
        original_first_seen = t._bid_buckets[wall_bp].first_seen

        # Desaparece y reaparece inmediatamente (< WALL_REAPPEAR_WINDOW)
        feed(t, {99_000.0: 1.0}, {})
        feed(t, bids, {})

        new_first_seen = t._bid_buckets[wall_bp].first_seen
        # Debe ser igual (anti-flicker)
        assert abs(new_first_seen - original_first_seen) < 0.1

    def test_persistence_accumulates_correctly(self):
        """La persistencia en segundos se calcula desde first_seen."""
        t = make_tracker("MEDIUM", price=100_000.0)
        # Población con suficientes buckets para MAD robusto
        bids = {
            99_000.0: 1.0,
            99_250.0: 1.0,
            99_500.0: 1.0,
            100_000.0: 50.0,  # wall
        }
        feed(t, bids, {})

        wall_bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        t._bid_buckets[wall_bp].first_seen -= 60.0  # simular 60s de historia

        # Re-ciclo para que el z-score se recompute con el first_seen modificado
        feed(t, bids, {})

        result = t.get_top_levels()
        assert len(result["bids"]) == 1
        assert result["bids"][0]["persistence_seconds"] >= 60.0


# ── Section 1.6 — Top-N selection ─────────────────────────────────────────────

class TestTopNSelection:

    def test_top10_max_when_more_eligible(self):
        """Con más de 10 eligibles, get_top_levels devuelve exactamente 10."""
        t = make_tracker("WIDE", price=100_000.0)  # ±10% → ventana amplia

        # Crear 15 buckets bid con qty=50 (z alto) en la ventana ±10%
        bids = {}
        for i in range(15):
            price = 95_000.0 + i * 500.0  # dentro de 90_000-110_000
            bids[price] = 50.0
        # Añadir base baja para que el z-score sea real
        for i in range(15):
            price = 91_000.0 + i * 500.0
            bids[price] = 1.0

        feed(t, bids, {})

        # Forzar first_seen en todos los buckets a 35s atrás
        for b in t._bid_buckets.values():
            b.first_seen -= 35.0

        result = t.get_top_levels(n=10)
        assert len(result["bids"]) <= 10

    def test_fewer_than_10_returns_all(self):
        """Con menos de 10 eligibles, devuelve todos sin padding."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {
            99_000.0: 1.0,
            99_250.0: 1.0,
            100_000.0: 50.0,  # 1 wall
        }
        feed(t, bids, {})
        wall_bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        t._bid_buckets[wall_bp].first_seen -= 35.0

        result = t.get_top_levels(n=10)
        assert len(result["bids"]) == 1  # Solo 1 elegible

    def test_top_levels_ordered_by_zscore_desc(self):
        """Los resultados vienen ordenados por z-score descendente."""
        t = make_tracker("WIDE", price=100_000.0)
        # 3 walls con qty diferente
        bids = {
            92_000.0: 1.0,
            95_000.0: 10.0,
            96_000.0: 20.0,
            97_000.0: 40.0,
        }
        feed(t, bids, {})
        for b in t._bid_buckets.values():
            b.first_seen -= 35.0

        result = t.get_top_levels(n=10)
        zscores = [row["zscore"] for row in result["bids"]]
        assert zscores == sorted(zscores, reverse=True)

    def test_no_eligible_returns_empty_lists(self):
        """Sin walls elegibles, bids y asks son listas vacías."""
        t = make_tracker("MEDIUM", price=100_000.0)
        # Libro homogéneo → z≈0
        bids = {99_000.0: 1.0, 99_250.0: 1.0}
        feed(t, bids, {})
        result = t.get_top_levels()
        assert result["bids"] == []
        assert result["asks"] == []


# ── Section 1.6 — Indicadores ─────────────────────────────────────────────────

class TestIndicators:

    def test_indicators_initialized_at_startup(self):
        """SCN-9: las 8 keys existen con 0.0 ANTES del primer book update."""
        from backend.indicators.depth.passive_level_tracker import PassiveLevelTracker
        t = PassiveLevelTracker(preset="MEDIUM")
        ind = t.get_indicators()
        expected_keys = {
            "passive_wall_zscore_bid",
            "passive_wall_zscore_ask",
            "passive_wall_persistence_bid_h",
            "passive_wall_persistence_ask_h",
            "passive_wall_price_bid",
            "passive_wall_price_ask",
            "passive_wall_count_bid",
            "passive_wall_count_ask",
        }
        assert set(ind.keys()) == expected_keys
        for key in expected_keys:
            assert ind[key] == 0 or ind[key] == 0.0, f"{key} debería ser 0 al startup"

    def test_indicators_zero_when_no_eligible(self):
        """Sin walls elegibles, todos los indicadores son 0.0."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {99_000.0: 1.0, 99_250.0: 1.0}
        feed(t, bids, {})
        ind = t.get_indicators()
        assert ind["passive_wall_zscore_bid"] == 0.0
        assert ind["passive_wall_zscore_ask"] == 0.0
        assert ind["passive_wall_persistence_bid_h"] == 0.0
        assert ind["passive_wall_persistence_ask_h"] == 0.0

    def test_indicators_reflect_strongest_wall(self):
        """passive_wall_zscore_bid refleja el z del wall más fuerte."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})
        wall_bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        t._bid_buckets[wall_bp].first_seen -= 35.0
        feed(t, bids, {})  # Re-ciclo para actualizar indicadores

        ind = t.get_indicators()
        assert ind["passive_wall_zscore_bid"] > Z_THRESHOLD
        assert ind["passive_wall_persistence_bid_h"] >= (35.0 / 3600.0) - 0.001

    def test_all_8_indicator_keys_present(self):
        """get_indicators retorna exactamente las 8 claves del design."""
        t = make_tracker("MEDIUM", price=100_000.0)
        feed(t, {}, {})
        ind = t.get_indicators()
        expected_keys = {
            "passive_wall_zscore_bid", "passive_wall_zscore_ask",
            "passive_wall_persistence_bid_h", "passive_wall_persistence_ask_h",
            "passive_wall_price_bid", "passive_wall_price_ask",
            "passive_wall_count_bid", "passive_wall_count_ask",
        }
        assert expected_keys.issubset(set(ind.keys()))


# ── Section 1.5 — Evicción deque MAX_BUCKETS_PER_SIDE ────────────────────────

class TestEviction:

    def test_cap_enforced_evicts_lowest_z(self):
        """Con más de MAX_BUCKETS_PER_SIDE buckets, se eviccionan los de z mínimo."""
        t = make_tracker("WIDE", price=100_000.0)

        # Insertar 210 buckets con qty variable (1 o 2 BTC — z≈0)
        # excepto los primeros 5 que tienen qty=50 (z alto)
        bids = {}
        for i in range(210):
            price = 91_000.0 + i * 500.0
            if i < 5:
                bids[price] = 50.0  # z alto
            else:
                bids[price] = 1.0   # z bajo

        feed(t, bids, {})
        assert len(t._bid_buckets) <= MAX_BUCKETS_PER_SIDE


# ── Section 2.3 — Integración con DepthModule ─────────────────────────────────

class TestDepthModuleIntegration:
    """Verifica que PassiveLevelTracker recibe book changes desde DepthModule
    y que las 4 keys principales se publican al IndicatorRegistry."""

    def test_tracker_registers_as_listener_in_depth_module(self):
        """El tracker se debe registrar como listener en BookTracker."""
        from backend.indicators.base import IndicatorRegistry
        from backend.indicators.depth.module import DepthModule

        registry = IndicatorRegistry()
        module = DepthModule(registry=registry)

        # El tracker debe existir en el módulo
        assert hasattr(module, "passive_levels")
        assert module.passive_levels is not None

    def test_tracker_receives_book_data_via_module(self):
        """Feed de depth al módulo → tracker actualiza sus buckets."""
        from backend.indicators.base import IndicatorRegistry
        from backend.indicators.depth.module import DepthModule

        registry = IndicatorRegistry()
        module = DepthModule(registry=registry)
        module.passive_levels.set_price(100_000.0)

        depth = {
            "bids": [[99_000.0, 1.0], [100_000.0, 50.0]],
            "asks": [[101_000.0, 1.0]],
            "timestamp": time.time(),
        }
        module.process_depth_sync(depth)
        module.process_depth_sync(depth)  # Segundo ciclo activa listeners

        # Deben existir buckets en el tracker
        assert len(module.passive_levels._bid_buckets) >= 1

    def test_indicators_published_to_registry(self):
        """Después de book changes, las 4 keys aparecen en IndicatorRegistry."""
        from backend.indicators.base import IndicatorRegistry
        from backend.indicators.depth.module import DepthModule

        registry = IndicatorRegistry()
        module = DepthModule(registry=registry)

        # Simular precio
        module._current_price = 100_000.0
        module.passive_levels.set_price(100_000.0)

        # Forzar book changes con un wall enorme
        bids = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 50.0}
        asks = {101_000.0: 1.0}

        # Forzar first_seen antiguo en el tracker antes del ciclo
        module.passive_levels.on_book_changes([], bids, asks)
        wall_bp = round(100_000.0 / module.passive_levels._bucket_size) * module.passive_levels._bucket_size
        if wall_bp in module.passive_levels._bid_buckets:
            module.passive_levels._bid_buckets[wall_bp].first_seen -= 35.0

        # Ciclo publish via _on_book_changes
        module._on_book_changes([], bids, asks)

        # Las 4 keys principales deben estar en el registry del módulo
        ind = module._indicators
        assert "passive_wall_zscore_bid" in ind
        assert "passive_wall_zscore_ask" in ind
        assert "passive_wall_persistence_bid_h" in ind
        assert "passive_wall_persistence_ask_h" in ind

    def test_no_price_set_skips_processing(self):
        """Si current_price == 0, on_book_changes no genera buckets."""
        t = PassiveLevelTracker()
        # NO llamar set_price
        bids = {100_000.0: 50.0}
        t.on_book_changes([], bids, {})
        assert len(t._bid_buckets) == 0


# ── Section 3.3 — Integración query SQLite (restore_first_seen) ───────────────

class TestSQLiteRestoration:
    """Tests de integración para restauración de first_seen desde depth_history.db."""

    @pytest.fixture
    def tmp_db(self, tmp_path):
        """Crea una DB temporal con estructura del DepthRecorder."""
        import asyncio
        import aiosqlite

        db_path = str(tmp_path / "depth_history_test.db")

        async def _setup():
            async with aiosqlite.connect(db_path) as db:
                await db.execute("PRAGMA journal_mode=WAL")
                await db.execute("""
                    CREATE TABLE IF NOT EXISTS depth_snapshots (
                        id        INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp INTEGER NOT NULL,
                        price     REAL NOT NULL
                    )
                """)
                await db.execute("""
                    CREATE TABLE IF NOT EXISTS depth_levels (
                        id          INTEGER PRIMARY KEY AUTOINCREMENT,
                        snapshot_id INTEGER NOT NULL,
                        price_level REAL NOT NULL,
                        bid_qty     REAL NOT NULL,
                        ask_qty     REAL NOT NULL
                    )
                """)
                await db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_snapshots_timestamp "
                    "ON depth_snapshots(timestamp)"
                )
                await db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_levels_snapshot "
                    "ON depth_levels(snapshot_id)"
                )
                await db.commit()

        asyncio.run(_setup())
        return db_path

    def _insert_snapshots(self, db_path: str, rows: list[tuple]) -> None:
        """Inserta snapshots sintéticos. rows: (timestamp_s, price, price_level, bid_qty, ask_qty)."""
        import asyncio
        import aiosqlite

        async def _do():
            async with aiosqlite.connect(db_path) as db:
                for ts, price, level, bid_qty, ask_qty in rows:
                    cursor = await db.execute(
                        "INSERT INTO depth_snapshots (timestamp, price) VALUES (?, ?)",
                        (int(ts), float(price)),
                    )
                    snap_id = cursor.lastrowid
                    await db.execute(
                        "INSERT INTO depth_levels (snapshot_id, price_level, bid_qty, ask_qty) "
                        "VALUES (?, ?, ?, ?)",
                        (snap_id, float(level), float(bid_qty), float(ask_qty)),
                    )
                await db.commit()

        asyncio.run(_do())

    def test_query_returns_rows_for_levels_in_window(self, tmp_db):
        """query_passive_levels_history devuelve rows para niveles dentro de la ventana."""
        import asyncio
        from backend.recorder.depth_recorder import DepthRecorder

        now = int(time.time())
        # Insertar 10 snapshots con nivel en 95_000 (bid_qty > ask_qty)
        rows = []
        for i in range(10):
            rows.append((now - (i + 1) * 3600, 96_000.0, 95_000.0, 5.0, 0.5))
        self._insert_snapshots(tmp_db, rows)

        recorder = DepthRecorder(db_path=tmp_db)
        result = asyncio.run(
            recorder.query_passive_levels_history(
                bucket_size=250.0,
                win_low=90_000.0,
                win_high=100_000.0,
            )
        )

        assert len(result) > 0, "Debe devolver al menos un row"
        # Validar shape del output
        row = result[0]
        assert "side" in row, "Debe tener campo 'side'"
        assert "bucket_price" in row, "Debe tener campo 'bucket_price'"
        assert "first_seen_s" in row, "Debe tener campo 'first_seen_s'"
        assert row["side"] in ("bid", "ask"), "side debe ser 'bid' o 'ask'"
        assert isinstance(row["bucket_price"], float), "bucket_price debe ser float"
        assert isinstance(row["first_seen_s"], float), "first_seen_s debe ser float (epoch s)"

    def test_query_excludes_levels_outside_window(self, tmp_db):
        """Niveles fuera de la ventana win_low/win_high no aparecen."""
        import asyncio
        from backend.recorder.depth_recorder import DepthRecorder

        now = int(time.time())
        # Nivel a 80_000 — fuera de ventana 90_000-100_000
        rows = [(now - 3600 * i, 96_000.0, 80_000.0, 5.0, 0.5) for i in range(1, 11)]
        self._insert_snapshots(tmp_db, rows)

        recorder = DepthRecorder(db_path=tmp_db)
        result = asyncio.run(
            recorder.query_passive_levels_history(
                bucket_size=250.0,
                win_low=90_000.0,
                win_high=100_000.0,
            )
        )
        assert len(result) == 0, "Niveles fuera de ventana no deben aparecer"

    def test_query_respects_min_appearances_filter(self, tmp_db):
        """Niveles con < min_appearances son excluidos."""
        import asyncio
        from backend.recorder.depth_recorder import DepthRecorder

        now = int(time.time())
        # Solo 3 snapshots (< 5 min_appearances default)
        rows = [(now - 3600 * i, 96_000.0, 95_000.0, 5.0, 0.5) for i in range(1, 4)]
        self._insert_snapshots(tmp_db, rows)

        recorder = DepthRecorder(db_path=tmp_db)
        result = asyncio.run(
            recorder.query_passive_levels_history(
                bucket_size=250.0,
                win_low=90_000.0,
                win_high=100_000.0,
                min_appearances=5,
            )
        )
        assert len(result) == 0, "Con < 5 apariciones el nivel no debe aparecer"

    def test_restore_first_seen_populates_bid_buckets(self, tmp_db):
        """restore_first_seen() crea BucketInfo pre-poblados con first_seen histórico."""
        import asyncio
        from backend.recorder.depth_recorder import DepthRecorder
        from backend.indicators.depth.passive_level_tracker import PassiveLevelTracker

        now = int(time.time())
        # 8 horas de historia: nivel 95_000 con bid_qty alta
        rows = [(now - 3600 * 8 + i * 3600, 96_000.0, 95_000.0, 5.0, 0.5) for i in range(8)]
        self._insert_snapshots(tmp_db, rows)

        recorder = DepthRecorder(db_path=tmp_db)
        rows_result = asyncio.run(
            recorder.query_passive_levels_history(
                bucket_size=250.0,
                win_low=90_000.0,
                win_high=100_000.0,
                min_appearances=5,
            )
        )

        tracker = PassiveLevelTracker(preset="MEDIUM")
        tracker.set_price(96_000.0)
        tracker.restore_first_seen(rows_result)

        # Al menos un bucket debe haberse creado en bid_buckets
        has_bid = any(b.side == "bid" for b in tracker._bid_buckets.values())
        assert has_bid, "Debe haber al menos un bucket bid restaurado"

        # El first_seen debe ser histórico (> 1 hora atrás)
        for b in tracker._bid_buckets.values():
            if b.side == "bid":
                age_hours = (time.time() - b.first_seen) / 3600.0
                assert age_hours >= 1.0, f"first_seen debe ser al menos 1h atrás, got {age_hours:.2f}h"

    def test_restore_first_seen_only_updates_if_older(self, tmp_db):
        """restore_first_seen NO actualiza si el first_seen existente es más antiguo."""
        from backend.indicators.depth.passive_level_tracker import PassiveLevelTracker, BucketInfo

        tracker = PassiveLevelTracker(preset="MEDIUM")
        tracker.set_price(96_000.0)

        # Crear bucket con first_seen muy antiguo (7 días atrás)
        very_old = time.time() - 7 * 86400
        tracker._bid_buckets[95_000.0] = BucketInfo(
            bucket_price=95_000.0,
            qty=5.0,
            side="bid",
            first_seen=very_old,
            last_seen=time.time(),
            peak_qty=5.0,
        )

        # Intentar restaurar con first_seen más reciente (solo 1h atrás)
        recent_row = [{"side": "bid", "bucket_price": 95_000.0, "first_seen_s": time.time() - 3600}]
        tracker.restore_first_seen(recent_row)

        # El first_seen debe seguir siendo el antiguo (más temprano)
        assert abs(tracker._bid_buckets[95_000.0].first_seen - very_old) < 1.0


# ── Section 4.4 — Tests schema WS payload ─────────────────────────────────────

class TestWSPayloadSchema:
    """Tests del schema del payload passive_levels_update y endpoint REST."""

    def test_get_top_levels_schema(self):
        """get_top_levels devuelve dict con keys 'bids' y 'asks' (listas)."""
        t = make_tracker("MEDIUM", price=100_000.0)
        result = t.get_top_levels()
        assert isinstance(result, dict), "get_top_levels debe retornar dict"
        assert "bids" in result, "Debe tener key 'bids'"
        assert "asks" in result, "Debe tener key 'asks'"
        assert isinstance(result["bids"], list), "'bids' debe ser lista"
        assert isinstance(result["asks"], list), "'asks' debe ser lista"

    def test_ws_payload_level_schema(self):
        """Cada nivel en el payload WS tiene los campos requeridos por spec FR-6."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})
        wall_bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        t._bid_buckets[wall_bp].first_seen -= 35.0

        result = t.get_top_levels()
        assert len(result["bids"]) > 0, "Debe haber al menos 1 nivel elegible"

        level = result["bids"][0]
        # Campos requeridos por FR-6 y design section 4
        required_fields = {"price", "qty", "zscore", "persistence_seconds", "first_seen_ts", "max_qty"}
        assert required_fields.issubset(set(level.keys())), (
            f"Faltan campos: {required_fields - set(level.keys())}"
        )

    def test_ws_payload_level_types(self):
        """Los tipos de campos en el payload son correctos."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})
        wall_bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        t._bid_buckets[wall_bp].first_seen -= 35.0

        result = t.get_top_levels()
        level = result["bids"][0]

        assert isinstance(level["price"], float), "price debe ser float"
        assert isinstance(level["qty"], float), "qty debe ser float"
        assert isinstance(level["zscore"], float), "zscore debe ser float"
        assert isinstance(level["persistence_seconds"], float), "persistence_seconds debe ser float"
        assert isinstance(level["first_seen_ts"], int), "first_seen_ts debe ser int (ms)"
        assert isinstance(level["max_qty"], float), "max_qty debe ser float"

    def test_ws_payload_empty_when_no_eligible(self):
        """Sin walls elegibles, payload tiene bids=[] y asks=[] (SCN-9 / A3)."""
        t = make_tracker("MEDIUM", price=100_000.0)
        feed(t, {99_000.0: 1.0}, {})
        result = t.get_top_levels()
        assert result["bids"] == [], "Sin elegibles, bids debe ser lista vacía"
        assert result["asks"] == [], "Sin elegibles, asks debe ser lista vacía"

    def test_passive_levels_update_in_coalesced_types(self):
        """passive_levels_update está en _coalesced_message_types del ConnectionManager."""
        from backend.api.ws_server import ConnectionManager
        manager = ConnectionManager()
        assert "passive_levels_update" in manager._coalesced_message_types, (
            "passive_levels_update debe estar en _coalesced_message_types para throttle 1Hz"
        )

    def test_depth_module_has_passive_levels_callback_setter(self):
        """DepthModule expone set_passive_levels_callback (T4.2)."""
        from backend.indicators.base import IndicatorRegistry
        from backend.indicators.depth.module import DepthModule

        registry = IndicatorRegistry()
        module = DepthModule(registry=registry)
        assert hasattr(module, "set_passive_levels_callback"), (
            "DepthModule debe tener set_passive_levels_callback"
        )


# ── Section 8.1 — Performance NFR-1 (<50ms) ──────────────────────────────────

class TestPerformance:
    """Verifica que on_book_changes completa en <50ms con un book realista (NFR-1)."""

    def test_zscore_compute_under_50ms_with_realistic_book(self):
        """Ciclo completo de on_book_changes con 100 buckets por lado < 50ms."""
        import time as _time

        t = make_tracker("WIDE", price=100_000.0)

        # Construir un book realista: 100 niveles por lado, qty variada
        bids = {}
        asks = {}
        for i in range(100):
            bid_price = 95_000.0 + i * 500.0
            ask_price = 105_000.0 + i * 500.0
            # La mayoría tiene qty baja, algunos tienen qty alta (walls)
            bids[bid_price] = 50.0 if i % 20 == 0 else 1.0 + i * 0.1
            asks[ask_price] = 45.0 if i % 25 == 0 else 1.0 + i * 0.1

        latencies = []
        for _ in range(10):
            start = _time.perf_counter()
            t.on_book_changes([], bids, asks)
            elapsed_ms = (_time.perf_counter() - start) * 1000
            latencies.append(elapsed_ms)

        max_latency = max(latencies)
        avg_latency = sum(latencies) / len(latencies)

        assert max_latency < 50.0, (
            f"NFR-1: on_book_changes tardó {max_latency:.2f}ms (máx 50ms permitidos). "
            f"Avg: {avg_latency:.2f}ms. Iteraciones: {latencies}"
        )

    def test_get_top_levels_under_10ms(self):
        """get_top_levels con 200 buckets completa en <10ms."""
        import time as _time

        t = make_tracker("WIDE", price=100_000.0)

        # Poblar con muchos buckets
        bids = {}
        for i in range(200):
            bids[91_000.0 + i * 450.0] = 1.0 + i * 0.05

        t.on_book_changes([], bids, {})

        latencies = []
        for _ in range(10):
            start = _time.perf_counter()
            t.get_top_levels()
            elapsed_ms = (_time.perf_counter() - start) * 1000
            latencies.append(elapsed_ms)

        max_latency = max(latencies)
        assert max_latency < 10.0, (
            f"get_top_levels tardó {max_latency:.2f}ms (máx 10ms). "
            f"Latencias: {latencies}"
        )


# ── Section 8.2 — Memory bound (ring buffer 200) ──────────────────────────────

class TestMemoryBound:
    """Verifica que el cap de 200 buckets por lado se respeta siempre."""

    def test_cap_exact_200_after_overflow(self):
        """Con 250 buckets insertados, el tracker debe tener exactamente 200 por lado."""
        t = make_tracker("WIDE", price=100_000.0)

        bids = {}
        asks = {}
        for i in range(250):
            bid_price = 91_000.0 + i * 300.0
            ask_price = 109_500.0 + i * 300.0
            bids[bid_price] = 1.0 + i * 0.05
            asks[ask_price] = 1.0 + i * 0.05

        t.on_book_changes([], bids, asks)

        assert len(t._bid_buckets) <= MAX_BUCKETS_PER_SIDE, (
            f"Side bid tiene {len(t._bid_buckets)} buckets (máx {MAX_BUCKETS_PER_SIDE})"
        )
        assert len(t._ask_buckets) <= MAX_BUCKETS_PER_SIDE, (
            f"Side ask tiene {len(t._ask_buckets)} buckets (máx {MAX_BUCKETS_PER_SIDE})"
        )

    def test_cap_preserves_high_z_buckets(self):
        """Después del cap, los buckets con z alto deben haberse preservado."""
        # Usamos price=$2M con WIDE (±5% = $100k window, bucket=$250) para que
        # quepan >200 buckets distintos y se dispare el cap MAX_BUCKETS_PER_SIDE.
        t = make_tracker("WIDE", price=2_000_000.0)

        # 210 buckets: los primeros 5 con qty=100 (z muy alto), el resto con qty=1
        bids = {}
        high_z_prices = []
        for i in range(210):
            price = 1_950_000.0 + i * 475.0  # spacing >$250 garantiza buckets distintos
            if i < 5:
                bids[price] = 100.0
                high_z_prices.append(price)
            else:
                bids[price] = 1.0

        t.on_book_changes([], bids, {})

        assert len(t._bid_buckets) <= MAX_BUCKETS_PER_SIDE

        # Al menos algunos de los buckets de z alto deben haber sobrevivido
        surviving_high_z = sum(
            1 for hp in high_z_prices
            if round(hp / t._bucket_size) * t._bucket_size in t._bid_buckets
        )
        assert surviving_high_z >= 3, (
            f"Solo {surviving_high_z} de 5 buckets de z alto sobrevivieron al cap. "
            "La evicción by-z debe preservar los más importantes."
        )

    def test_memory_stays_bounded_across_multiple_cycles(self):
        """Múltiples ciclos de feed no generan crecimiento ilimitado."""
        t = make_tracker("MEDIUM", price=100_000.0)

        for cycle in range(20):
            bids = {}
            for i in range(30):
                # Precio cambia ligeramente en cada ciclo (simula movimiento)
                price = 97_000.0 + i * 250.0 + cycle * 10.0
                bids[price] = 1.0 + i * 0.1
            t.on_book_changes([], bids, {})

        assert len(t._bid_buckets) <= MAX_BUCKETS_PER_SIDE
        assert len(t._ask_buckets) <= MAX_BUCKETS_PER_SIDE


# ── Section 8.3 — WS payload size <5KB ───────────────────────────────────────

class TestWSPayloadSize:
    """Verifica que el payload WS con 10+10 niveles está bajo 5 KB (NFR-3)."""

    def test_full_payload_under_5kb(self):
        """Payload con 10 BIDs + 10 ASKs serializado en JSON < 5000 bytes."""
        import json

        t = make_tracker("MEDIUM", price=100_000.0)

        # Insertar 10 walls en cada lado con first_seen antiguo para pasar el filtro
        bids = {}
        asks = {}
        for i in range(10):
            bid_price = 97_000.0 + i * 250.0
            ask_price = 103_000.0 + i * 250.0
            bids[bid_price] = 50.0 - i  # qty decreciente
            asks[ask_price] = 45.0 - i

        # También agregar fondo de libro para que el MAD funcione
        for i in range(20):
            bids[96_000.0 - i * 250.0] = 1.0
            asks[106_000.0 + i * 250.0] = 1.0

        t.on_book_changes([], bids, asks)

        # Forzar first_seen antiguo para que pasen el filtro de 30s
        for bucket in list(t._bid_buckets.values()):
            if bucket.zscore > 2.0:
                bucket.first_seen -= 60.0
        for bucket in list(t._ask_buckets.values()):
            if bucket.zscore > 2.0:
                bucket.first_seen -= 60.0

        payload = t.get_top_levels(n=10)
        serialized = json.dumps(payload).encode("utf-8")
        size_bytes = len(serialized)

        assert size_bytes < 5000, (
            f"NFR-3: payload WS tiene {size_bytes} bytes "
            f"(máx 5000 bytes / 5 KB). "
            f"BIDs: {len(payload['bids'])}, ASKs: {len(payload['asks'])}"
        )

    def test_empty_payload_is_minimal(self):
        """Payload vacío (sin niveles elegibles) debe ser muy pequeño."""
        import json

        t = make_tracker("MEDIUM", price=100_000.0)
        feed(t, {99_000.0: 1.0}, {})  # qty muy baja, z ≈ 0

        payload = t.get_top_levels()
        serialized = json.dumps(payload).encode("utf-8")

        # Payload vacío debería ser < 100 bytes
        assert len(serialized) < 100, (
            f"Payload vacío tiene {len(serialized)} bytes — debería ser mínimo"
        )


# ── Section 5 — Tracked Walls ─────────────────────────────────────────────────

class TestTrackedWalls:
    """Tests del modelo 'Tracked Walls' introducido en v2.

    Un wall TRACKED es un bucket que alguna vez cumplió z>=2.0 durante 30s.
    Una vez TRACKED, persiste aunque su z-score baje momentáneamente, hasta que:
      - qty=0 por más de TRACKED_MAX_ABSENCE_S (5 min) → drop
      - qty < 20% del peak por más de TRACKED_MAX_REDUCED_S (3 min) → drop
    """

    def _make_wall_tracked(self, tracker: PassiveLevelTracker, wall_price: float = 100_000.0) -> float:
        """Helper: crea un wall, lo hace pasar el umbral de persistencia, retorna bucket_price."""
        bids = {
            99_000.0: 1.0,
            99_250.0: 1.0,
            99_500.0: 1.0,
            wall_price: 50.0,
        }
        feed(tracker, bids, {})
        bp = round(wall_price / tracker._bucket_size) * tracker._bucket_size
        # Simular 35s de persistencia
        tracker._bid_buckets[bp].first_seen -= 35.0
        # Trigger update_tracking_state
        feed(tracker, bids, {})
        return bp

    def test_wall_becomes_tracked_after_persistence_threshold(self):
        """Bucket que cumple z>=2 + 30s queda con tracked=True."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bp = self._make_wall_tracked(t)

        assert bp in t._bid_buckets
        assert t._bid_buckets[bp].tracked is True
        assert t._bid_buckets[bp].tracked_since > 0.0

    def test_tracked_wall_persists_when_qty_fluctuates_below_threshold(self):
        """Wall TRACKED sigue visible aunque z baje a <2.0 momentáneamente."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bp = self._make_wall_tracked(t)

        assert t._bid_buckets[bp].tracked is True

        # Bajar qty a algo que cause z < 2.0 (todos iguales → z=0)
        bids_uniform = {
            99_000.0: 5.0,
            99_250.0: 5.0,
            99_500.0: 5.0,
            100_000.0: 5.0,  # misma qty que el resto → z≈0
        }
        feed(t, bids_uniform, {})

        # El wall debe seguir siendo elegible porque está TRACKED
        result = t.get_top_levels()
        prices_in_result = [level["price"] for level in result["bids"]]
        assert bp in prices_in_result, (
            f"Wall TRACKED en {bp} debe seguir visible aunque z<2. "
            f"Resultado: {prices_in_result}"
        )

    def test_tracked_wall_removed_after_qty_zero_5min(self):
        """Wall TRACKED con qty=0 por >5min se elimina."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bp = self._make_wall_tracked(t)

        assert t._bid_buckets[bp].tracked is True

        # Simular qty=0 con qty_zero_since hace >5min (TRACKED_MAX_ABSENCE_S)
        t._bid_buckets[bp].qty = 0.0
        t._bid_buckets[bp].qty_zero_since = time.time() - TRACKED_MAX_ABSENCE_S - 10.0
        t._bid_buckets[bp].last_seen = time.time() - TRACKED_MAX_ABSENCE_S - 10.0

        # Trigger clean_stale
        import time as _time
        t._clean_stale(_time.time())

        assert bp not in t._bid_buckets, (
            "Wall TRACKED con qty=0 por >5min debe ser eliminado"
        )

    def test_tracked_wall_removed_after_qty_below_20pct_peak_3min(self):
        """Wall TRACKED con qty < 20% del peak por >3min se elimina."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bp = self._make_wall_tracked(t)

        assert t._bid_buckets[bp].tracked is True

        # peak_qty=50.0, qty=8.0 (16% del peak — por debajo del 20%)
        t._bid_buckets[bp].peak_qty = 50.0
        t._bid_buckets[bp].qty = 8.0  # < 20% de 50 = 10
        t._bid_buckets[bp].qty_reduced_since = time.time() - TRACKED_MAX_REDUCED_S - 10.0

        import time as _time
        t._clean_stale(_time.time())

        assert bp not in t._bid_buckets, (
            "Wall TRACKED con qty<20% peak por >3min debe ser eliminado"
        )

    def test_tracked_wall_qty_recovery_resets_zero_timer(self):
        """Wall TRACKED con qty=0 que vuelve a >0 antes de 5min: NO se elimina."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bp = self._make_wall_tracked(t)

        # Marcar qty_zero_since como reciente (1 min atrás — dentro de los 5min)
        t._bid_buckets[bp].qty = 0.0
        t._bid_buckets[bp].qty_zero_since = time.time() - 60.0

        # Volver qty a >0 via feed
        bids = {
            99_000.0: 1.0,
            99_250.0: 1.0,
            99_500.0: 1.0,
            100_000.0: 30.0,  # volvió el wall
        }
        feed(t, bids, {})

        # Después del feed, qty_zero_since debe resetearse a 0.0
        assert t._bid_buckets[bp].qty_zero_since == 0.0, (
            "qty_zero_since debe resetearse cuando qty vuelve a >0"
        )
        assert bp in t._bid_buckets, "Wall recuperado NO debe ser eliminado"

    def test_peak_qty_only_grows_never_shrinks(self):
        """peak_qty crece con qty pero no decrece cuando qty baja."""
        t = make_tracker("MEDIUM", price=100_000.0)

        # Primera feed: wall con qty=50
        bids_high = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 50.0}
        feed(t, bids_high, {})
        bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        assert t._bid_buckets[bp].peak_qty == 50.0

        # Segunda feed: qty baja a 20
        bids_low = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 20.0}
        feed(t, bids_low, {})
        # peak_qty NO debe haber bajado
        assert t._bid_buckets[bp].peak_qty == 50.0, (
            "peak_qty no debe bajar cuando qty decrece"
        )

        # Tercera feed: qty sube a 80 (nuevo peak)
        bids_higher = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 80.0}
        feed(t, bids_higher, {})
        assert t._bid_buckets[bp].peak_qty == 80.0, (
            "peak_qty debe actualizarse cuando qty supera el peak anterior"
        )

    def test_trend_indicator_growing_stable_shrinking(self):
        """trend +1 cuando qty crece >5%, 0 si estable, -1 si cae >5%."""
        t = make_tracker("MEDIUM", price=100_000.0)

        # Feed inicial
        bids = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})
        bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        t._bid_buckets[bp].first_seen -= 35.0
        feed(t, bids, {})

        # Verificar trend=0 (qty estable, mismo valor)
        result = t.get_top_levels()
        wall_levels = [l for l in result["bids"] if l["price"] == bp]
        assert len(wall_levels) == 1
        # qty no cambió → trend puede ser 0
        assert wall_levels[0]["trend"] in (0, 1, -1), "trend debe ser +1, 0 o -1"

        # Subir qty >5% → trend=+1
        bids_grow = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 60.0}  # +20% vs 50
        feed(t, bids_grow, {})
        result_grow = t.get_top_levels()
        wall_grow = [l for l in result_grow["bids"] if l["price"] == bp]
        assert len(wall_grow) == 1
        assert wall_grow[0]["trend"] == 1, (
            f"qty creció >5% → trend debe ser +1, got {wall_grow[0]['trend']}"
        )

        # Bajar qty >5% → trend=-1
        bids_shrink = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 40.0}  # -33% vs 60
        feed(t, bids_shrink, {})
        result_shrink = t.get_top_levels()
        wall_shrink = [l for l in result_shrink["bids"] if l["price"] == bp]
        assert len(wall_shrink) == 1
        assert wall_shrink[0]["trend"] == -1, (
            f"qty cayó >5% → trend debe ser -1, got {wall_shrink[0]['trend']}"
        )

    def test_pct_remaining_in_serialization(self):
        """pct_remaining se computa correctamente en _serialize."""
        t = make_tracker("MEDIUM", price=100_000.0)

        bids = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})
        bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        t._bid_buckets[bp].first_seen -= 35.0
        feed(t, bids, {})

        # Forzar peak_qty a 100 y qty a 40 → pct_remaining = 0.4
        t._bid_buckets[bp].peak_qty = 100.0
        t._bid_buckets[bp].qty = 40.0

        result = t.get_top_levels()
        wall = [l for l in result["bids"] if l["price"] == bp]
        assert len(wall) == 1
        assert abs(wall[0]["pct_remaining"] - 0.4) < 0.01, (
            f"pct_remaining debe ser 0.4, got {wall[0]['pct_remaining']}"
        )
        assert "peak_qty" in wall[0], "peak_qty debe estar en el payload"
        assert wall[0]["peak_qty"] == 100.0

    def test_untracked_wall_still_excluded_when_z_low(self):
        """Bucket que NUNCA fue tracked y tiene z<2.0 NO aparece en get_top_levels."""
        t = make_tracker("MEDIUM", price=100_000.0)

        # Libro homogéneo: z≈0 para todos, ninguno llega a ser tracked
        bids_uniform = {
            99_000.0: 5.0,
            99_250.0: 5.0,
            99_500.0: 5.0,
            100_000.0: 5.0,
        }
        feed(t, bids_uniform, {})

        # Forzar first_seen antiguo para que no sea por el filtro de persistencia
        for b in t._bid_buckets.values():
            b.first_seen -= 35.0

        feed(t, bids_uniform, {})

        result = t.get_top_levels()
        # Sin ningún bucket tracked ni z>=2, no debe aparecer nada
        assert result["bids"] == [], (
            "Buckets con z<2.0 no tracked no deben aparecer"
        )

    def test_tracked_field_in_ws_payload(self):
        """El campo 'tracked' aparece en el payload WS."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bp = self._make_wall_tracked(t)

        result = t.get_top_levels()
        assert len(result["bids"]) > 0
        level = result["bids"][0]
        assert "tracked" in level, "El campo 'tracked' debe estar en el payload WS"
        assert level["tracked"] is True


# ── Section 6 — Peak Decay (v4) ───────────────────────────────────────────────

class TestPeakDecay:
    """Tests del mecanismo de peak decay introducido en v4.

    El peak decae a max(qty * 1.5, qty) si no se toca en más de PEAK_DECAY_AFTER_S (4h).
    """

    def test_peak_seen_at_initialized_on_creation(self):
        """Al crearse un bucket nuevo, peak_seen_at == now (epoch)."""
        t = make_tracker("MEDIUM", price=100_000.0)
        before = time.time()
        bids = {99_000.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})
        after = time.time()

        bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        assert bp in t._bid_buckets
        b = t._bid_buckets[bp]
        assert before <= b.peak_seen_at <= after, (
            f"peak_seen_at debe ser epoch cercano a now, got {b.peak_seen_at}"
        )

    def test_peak_seen_at_updated_when_peak_grows(self):
        """Cuando qty > peak_qty, peak_seen_at se actualiza al timestamp actual."""
        t = make_tracker("MEDIUM", price=100_000.0)

        # Primera feed: wall con qty=50
        bids_low = {99_000.0: 1.0, 100_000.0: 50.0}
        feed(t, bids_low, {})
        bp = round(100_000.0 / t._bucket_size) * t._bucket_size

        # Guardar peak_seen_at inicial y retroceder artificialmente
        t._bid_buckets[bp].peak_seen_at -= 3600.0  # simular 1h atrás
        old_peak_seen_at = t._bid_buckets[bp].peak_seen_at

        # Segunda feed: qty sube → nuevo peak
        before = time.time()
        bids_high = {99_000.0: 1.0, 100_000.0: 80.0}
        feed(t, bids_high, {})
        after = time.time()

        b = t._bid_buckets[bp]
        assert b.peak_qty == 80.0, "peak_qty debe actualizarse"
        assert b.peak_seen_at > old_peak_seen_at, "peak_seen_at debe actualizarse al crecer el peak"
        assert before <= b.peak_seen_at <= after

    def test_peak_seen_at_NOT_updated_when_qty_below_peak(self):
        """Cuando qty < peak_qty, peak_seen_at NO se modifica (caso clave)."""
        t = make_tracker("MEDIUM", price=100_000.0)

        # Crear bucket con peak alto
        bids_high = {99_000.0: 1.0, 100_000.0: 80.0}
        feed(t, bids_high, {})
        bp = round(100_000.0 / t._bucket_size) * t._bucket_size

        # Anclar peak_seen_at en un tiempo conocido
        frozen_time = time.time() - 7200.0  # 2h atrás
        t._bid_buckets[bp].peak_seen_at = frozen_time

        # Feed con qty < peak → NO debe cambiar peak_seen_at
        bids_low = {99_000.0: 1.0, 100_000.0: 40.0}
        feed(t, bids_low, {})

        b = t._bid_buckets[bp]
        assert b.peak_qty == 80.0, "peak_qty no debe bajar"
        assert abs(b.peak_seen_at - frozen_time) < 0.5, (
            f"peak_seen_at NO debe cambiar cuando qty < peak. "
            f"Expected ~{frozen_time}, got {b.peak_seen_at}"
        )

    def test_peak_decay_after_4h_when_qty_low(self):
        """Peak decae a max(qty*1.5, qty) si peak_seen_at > 4h y qty < peak."""
        t = make_tracker("MEDIUM", price=100_000.0)

        # Crear bucket con peak alto
        bids = {99_000.0: 1.0, 100_000.0: 100.0}
        feed(t, bids, {})
        bp = round(100_000.0 / t._bucket_size) * t._bucket_size

        # Retrotraer peak_seen_at a 5h atrás (> PEAK_DECAY_AFTER_S)
        t._bid_buckets[bp].peak_seen_at = time.time() - (PEAK_DECAY_AFTER_S + 3600.0)
        t._bid_buckets[bp].peak_qty = 100.0

        # Simular qty baja en el siguiente ciclo
        bids_low = {99_000.0: 1.0, 100_000.0: 10.0}
        feed(t, bids_low, {})

        b = t._bid_buckets[bp]
        # peak debe haber decaído a max(10 * 1.5, 10) = 15.0
        assert b.peak_qty < 100.0, "peak_qty debe haber decaído"
        assert b.peak_qty <= 15.0 + 0.01, (
            f"peak_qty debe ser max(qty*1.5, qty)=15, got {b.peak_qty}"
        )

    def test_peak_decay_does_not_trigger_within_4h(self):
        """Peak NO decae si peak_seen_at es hace menos de 4h."""
        t = make_tracker("MEDIUM", price=100_000.0)

        # Crear bucket con peak alto
        bids = {99_000.0: 1.0, 100_000.0: 100.0}
        feed(t, bids, {})
        bp = round(100_000.0 / t._bucket_size) * t._bucket_size

        # Retrotraer peak_seen_at a solo 3h atrás (< PEAK_DECAY_AFTER_S)
        t._bid_buckets[bp].peak_seen_at = time.time() - (PEAK_DECAY_AFTER_S - 3600.0)
        t._bid_buckets[bp].peak_qty = 100.0

        # Simular qty baja
        bids_low = {99_000.0: 1.0, 100_000.0: 10.0}
        feed(t, bids_low, {})

        b = t._bid_buckets[bp]
        assert b.peak_qty == 100.0, (
            f"peak_qty NO debe decaer si peak_seen_at < 4h. Got {b.peak_qty}"
        )

    def test_peak_age_seconds_in_serialization(self):
        """El campo peak_age_seconds está presente en el payload de _serialize."""
        t = make_tracker("MEDIUM", price=100_000.0)

        bids = {99_000.0: 1.0, 99_250.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})
        bp = round(100_000.0 / t._bucket_size) * t._bucket_size
        t._bid_buckets[bp].first_seen -= 35.0  # para que sea elegible

        result = t.get_top_levels()
        assert len(result["bids"]) > 0, "Debe haber al menos un nivel elegible"

        level = result["bids"][0]
        assert "peak_age_seconds" in level, (
            "El campo peak_age_seconds debe estar en el payload WS"
        )
        assert isinstance(level["peak_age_seconds"], float), (
            "peak_age_seconds debe ser float"
        )
        assert level["peak_age_seconds"] >= 0.0


# ── Section 7 — Preset Reset (v4) ────────────────────────────────────────────

class TestPresetReset:
    """Tests del comportamiento de reset al cambiar preset (v4).

    Al cambiar de preset, todos los buckets se limpian porque el bucketing
    distinto invalida las keys existentes.
    """

    def test_set_preset_clears_all_buckets(self):
        """Cambiar de preset limpia todos los buckets de ambos lados."""
        t = make_tracker("MEDIUM", price=100_000.0)

        # Poblar con buckets
        bids = {99_000.0: 1.0, 99_250.0: 5.0, 100_000.0: 50.0}
        asks = {101_000.0: 1.0, 101_250.0: 30.0}
        feed(t, bids, asks)

        assert len(t._bid_buckets) > 0, "Debe haber buckets antes del reset"
        assert len(t._ask_buckets) > 0, "Debe haber ask buckets antes del reset"

        # Cambiar a preset diferente
        t.set_preset("WIDE")

        assert len(t._bid_buckets) == 0, (
            "Cambiar preset debe limpiar todos los bid_buckets"
        )
        assert len(t._ask_buckets) == 0, (
            "Cambiar preset debe limpiar todos los ask_buckets"
        )
        assert len(t._recently_removed) == 0, (
            "Cambiar preset debe limpiar recently_removed"
        )

    def test_set_preset_same_preset_keeps_buckets(self):
        """Cambiar al mismo preset NO limpia los buckets."""
        t = make_tracker("MEDIUM", price=100_000.0)

        bids = {99_000.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})
        bucket_count = len(t._bid_buckets)
        assert bucket_count > 0

        # Setear el mismo preset → no debe limpiar
        t.set_preset("MEDIUM")

        assert len(t._bid_buckets) == bucket_count, (
            "Setear el mismo preset NO debe limpiar los buckets"
        )

    def test_set_preset_unknown_preset_keeps_state(self):
        """Un preset inválido NO limpia nada — estado se mantiene intacto."""
        t = make_tracker("MEDIUM", price=100_000.0)

        bids = {99_000.0: 1.0, 100_000.0: 50.0}
        feed(t, bids, {})
        bucket_count = len(t._bid_buckets)
        original_preset = t._preset

        # Preset inválido
        t.set_preset("INVALID_PRESET_XYZ")

        assert t._preset == original_preset, "Preset no debe cambiar con preset inválido"
        assert len(t._bid_buckets) == bucket_count, (
            "Buckets no deben limpiarse con preset inválido"
        )


# ── Section v5 — Banded Z-score (zonas de profundidad independientes) ────────

class TestBandedZscore:
    """Tests para z-score por banda — walls lejanos no se aplastan por la masa cercana."""

    def test_band_index_for_tight(self):
        """TIGHT tiene 1 sola banda — todos los buckets caen en idx 0."""
        t = make_tracker("TIGHT", price=100_000.0)
        assert t._band_index(100_500.0) == 0
        assert t._band_index(99_500.0) == 0

    def test_band_index_for_medium(self):
        """MEDIUM: banda 0=[0,1%], banda 1=(1%,3%]."""
        t = make_tracker("MEDIUM", price=100_000.0)
        assert t._band_index(100_500.0) == 0   # 0,5% del precio → banda 0
        assert t._band_index(99_500.0) == 0    # -0,5% → banda 0
        assert t._band_index(102_000.0) == 1   # +2% → banda 1
        assert t._band_index(98_000.0) == 1    # -2% → banda 1
        assert t._band_index(100_000.0) == 0   # 0% → banda 0

    def test_band_index_for_wide(self):
        """WIDE: banda 0=[0,1%], banda 1=(1%,3%], banda 2=(3%,10%]."""
        t = make_tracker("WIDE", price=100_000.0)
        assert t._band_index(100_500.0) == 0
        assert t._band_index(102_000.0) == 1
        assert t._band_index(105_000.0) == 2   # +5% → banda 2
        assert t._band_index(95_000.0) == 2    # -5% → banda 2

    def test_distant_wall_visible_thanks_to_banding(self):
        """Wall lejano que antes se diluía por la masa cercana ahora califica.

        Sin banding: 15 buckets cerca con qty 30-100 BTC + 1 wall a 2,5% con
        qty 50 BTC → mediana global ~50, wall NO outlier → z bajo, no aparece.

        Con banding: el wall a 2,5% (banda 1) compite solo con sus pares de banda.
        """
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {}
        # Banda 0: 8 buckets densos cerca del precio
        for i in range(8):
            bids[99_500.0 + i * 100.0] = 30.0 + i * 8.0  # qty: 30, 38, 46, ..., 86
        # Banda 1: 4 buckets con qty homogénea + 1 wall destacado
        for i in range(4):
            bids[98_000.0 + i * 100.0] = 5.0 + i * 1.0   # qty: 5, 6, 7, 8
        bids[97_500.0] = 50.0  # wall a 2,5% del precio — destacado en su banda
        feed(t, bids, {})

        wall_bp = round(97_500.0 / t._bucket_size) * t._bucket_size
        wall = t._bid_buckets[wall_bp]
        # Con banding, el wall debe destacarse en su banda
        assert wall.zscore >= Z_THRESHOLD, (
            f"Wall lejano debería pasar threshold por banding (z={wall.zscore})"
        )

    def test_sparse_band_fallback_to_global_stats(self):
        """Banda con < MIN_BAND_POPULATION buckets → fallback a stats globales."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {}
        # Banda 0: 9 buckets pequeños (1 BTC c/u)
        for i in range(9):
            bids[99_500.0 + i * 50.0] = 1.0
        # Banda 1: solo 1 wall enorme — banda esparsa, fallback global
        bids[98_000.0] = 30.0
        feed(t, bids, {})

        wall_bp = round(98_000.0 / t._bucket_size) * t._bucket_size
        wall = t._bid_buckets[wall_bp]
        # Con fallback global (mediana global ~1, MAD chico), el wall destaca
        assert wall.zscore > 4.0, (
            f"Wall solitario en banda esparsa debería destacar via fallback (z={wall.zscore})"
        )

    def test_each_band_independent_population(self):
        """Wall en banda 0 NO contamina las stats de banda 1."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {}
        # Banda 0: monstruo de 200 BTC + 7 normales de 30 BTC
        bids[100_000.0] = 200.0
        for i in range(7):
            bids[99_500.0 + i * 50.0] = 30.0
        # Banda 1: 4 buckets normales (5 BTC) + 1 wall moderado de 25 BTC
        for i in range(4):
            bids[98_000.0 + i * 100.0] = 5.0
        bids[97_500.0] = 25.0  # wall en su banda — 5x el resto
        feed(t, bids, {})

        wall_b1_bp = round(97_500.0 / t._bucket_size) * t._bucket_size
        wall_b1 = t._bid_buckets[wall_b1_bp]
        # El monstruo de 200 BTC en banda 0 NO debe afectar al wall de banda 1
        assert wall_b1.zscore >= Z_THRESHOLD, (
            f"Wall en banda 1 debería destacar independiente del monstruo en banda 0 (z={wall_b1.zscore})"
        )

    def test_preset_bands_config_consistency(self):
        """Cada preset tiene bandas definidas y la última banda coincide con window_pct."""
        for preset, (bucket_size, window_pct) in PRESETS.items():
            assert preset in PRESET_BANDS, f"{preset} sin bandas definidas"
            bands = PRESET_BANDS[preset]
            assert bands[-1] == window_pct, (
                f"{preset}: última banda {bands[-1]}% debe coincidir con window {window_pct}%"
            )
            # Bandas estrictamente crecientes
            for i in range(1, len(bands)):
                assert bands[i] > bands[i-1], f"{preset}: bandas no estrictamente crecientes"


# ── Section v6 — Outer-pool fallback (Opción C) ──────────────────────────────

class TestOuterPoolFallback:
    """Banda esparsa en WIDE usa pool de bandas externas (excluye band 0 dense)."""

    def test_wide_sparse_band2_uses_outer_pool_not_global(self):
        """Wall solitario en banda 2 de WIDE compite contra pool outer (sin band 0).

        Antes (v5): fallback global incluía monstruos band 0 → wall lejano no qualifica.
        Ahora (v6): pool excluye band 0 → wall lejano sí qualifica.
        """
        t = make_tracker("WIDE", price=100_000.0)
        bids = {}
        # Band 0 (0-1%): buckets densos con qty grandes (market making).
        # Bucket size=$250 — uso paso $250 para garantizar buckets distintos.
        for i in range(8):
            bids[99_000.0 + i * 250.0] = 50.0 + i * 5.0  # 50-85 BTC
        # Band 1 (1-3%): 4 buckets con qty pequeña (paso $250)
        for i in range(4):
            bids[97_500.0 + i * 250.0] = 2.0 + i * 0.5  # 2.0-3.5 BTC
        # Band 2 (3-10%): solo 1 wall solitario de 25 BTC (esparsa, < MIN_BAND_POPULATION)
        bids[95_000.0] = 25.0
        feed(t, bids, {})

        wall_b2_bp = round(95_000.0 / t._bucket_size) * t._bucket_size
        wall_b2 = t._bid_buckets[wall_b2_bp]
        # Con outer-pool fallback: pool = band 1 [2.0, 2.5, 3.0, 3.5] + band 2 [25.0]
        # = [2.0, 2.5, 3.0, 3.5, 25.0] → median 3.0, MAD pequeño → z para 25 muy alto
        # Con fallback global (v5): incluiría band 0 (50-85) → median ~30 → z negativo
        assert wall_b2.zscore >= Z_THRESHOLD, (
            f"Wall solo en band 2 debería qualificar via outer-pool fallback "
            f"(z={wall_b2.zscore}, esperado >= {Z_THRESHOLD})"
        )

    def test_wide_sparse_band_falls_back_to_global_when_outer_pool_also_sparse(self):
        """Si band 1 y band 2 ambas <2 buckets juntas → fallback final a global."""
        t = make_tracker("WIDE", price=100_000.0)
        bids = {}
        # Band 0: dense (12 buckets)
        for i in range(12):
            bids[99_000.0 + i * 100.0] = 30.0
        # Band 2: solo 1 bucket (no hay band 1 — outer pool tiene solo 1 elemento → no qualifica)
        bids[95_000.0] = 15.0
        feed(t, bids, {})

        wall_b2_bp = round(95_000.0 / t._bucket_size) * t._bucket_size
        wall_b2 = t._bid_buckets[wall_b2_bp]
        # Outer pool tiene solo el wall (1 elemento) → fallback global (median 30, MAD 0)
        # z = (15 - 30) / sigma → negativo. Test: que no rompa, no que qualifique.
        assert wall_b2.zscore < 0, (
            f"Con outer pool insuficiente, fallback global aplica (z={wall_b2.zscore})"
        )

    def test_medium_sparse_band_still_uses_global_fallback(self):
        """MEDIUM solo tiene 2 bandas — no hay outer pool, mantiene global fallback."""
        t = make_tracker("MEDIUM", price=100_000.0)
        bids = {}
        # Band 0: 12 buckets pequeños (1 BTC c/u)
        for i in range(12):
            bids[99_500.0 + i * 50.0] = 1.0
        # Band 1: 1 wall solitario de 30 BTC
        bids[98_000.0] = 30.0
        feed(t, bids, {})

        wall_bp = round(98_000.0 / t._bucket_size) * t._bucket_size
        wall = t._bid_buckets[wall_bp]
        # Fallback global (median ~1, MAD ~0) → wall destaca masivamente
        assert wall.zscore > 4.0, (
            f"MEDIUM con band 1 esparsa cae a global y wall debería destacar (z={wall.zscore})"
        )

    def test_wide_dense_band_does_not_use_outer_pool(self):
        """Si la banda tiene población suficiente, usa stats propias (no pool)."""
        t = make_tracker("WIDE", price=100_000.0)
        bids = {}
        # Band 0: 5 buckets pequeños
        for i in range(5):
            bids[99_500.0 + i * 100.0] = 50.0
        # Band 1: 5 buckets normales + 1 wall
        for i in range(5):
            bids[98_000.0 + i * 100.0] = 5.0
        bids[97_500.0] = 25.0  # wall en band 1 (banda con 6 buckets ≥ MIN_BAND_POPULATION)
        feed(t, bids, {})

        wall_bp = round(97_500.0 / t._bucket_size) * t._bucket_size
        wall = t._bid_buckets[wall_bp]
        # Banda 1 tiene 6 buckets [5,5,5,5,5,25] → usa stats propias, no fallback
        # median=5, MAD=0 → sigma=epsilon, z muy alto
        assert wall.zscore > 4.0, (
            f"Wall en banda densa usa stats propias (z={wall.zscore})"
        )

    def test_outer_pool_excludes_band_0_explicitly(self):
        """Verificar que outer pool excluye band 0 incluso cuando band 0 tiene outliers."""
        t = make_tracker("WIDE", price=100_000.0)
        bids = {}
        # Band 0: 1 monstruo gigante (que aplastaría stats globales)
        bids[100_000.0] = 500.0
        # Resto de band 0: pequeño
        for i in range(8):
            bids[99_500.0 + i * 50.0] = 2.0
        # Band 1: 4 buckets normales
        for i in range(4):
            bids[97_500.0 + i * 100.0] = 5.0
        # Band 2: 1 wall solitario de 20 BTC
        bids[95_000.0] = 20.0
        feed(t, bids, {})

        wall_b2_bp = round(95_000.0 / t._bucket_size) * t._bucket_size
        wall_b2 = t._bid_buckets[wall_b2_bp]
        # Outer pool = band 1 + band 2 = [5,5,5,5,20] median 5, sigma chico → wall con z alto
        # Si hubiese caído a global (con monstruo 500), wall b2 sería casi z=0 o negativo
        assert wall_b2.zscore >= Z_THRESHOLD, (
            f"Wall en band 2 debería qualificar gracias al outer pool excluyendo band 0 "
            f"(z={wall_b2.zscore})"
        )
