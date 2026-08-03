"""DepthRecorder — Graba snapshots del DOM en SQLite cada N segundos."""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import aiosqlite

if TYPE_CHECKING:
    from backend.indicators.depth.dom import DOMProcessor

logger = logging.getLogger(__name__)


class DepthRecorder:
    """Graba snapshots del DOM agrupado en SQLite para análisis histórico.

    Captura el estado del orderbook cada 30 segundos (configurable).
    Con 7 días de retención: ~20.000 snapshots × ~20 niveles ≈ ~50 MB SQLite.

    Uso:
        recorder = DepthRecorder()
        await recorder.initialize(depth_module.dom)
        await recorder.start()
        # ... app corriendo ...
        await recorder.stop()
    """

    def __init__(
        self,
        db_path: str = "data/depth_history.db",
        snapshot_interval_seconds: int = 30,
        max_days_retention: int = 14,
    ) -> None:
        self.db_path = db_path
        self.interval = snapshot_interval_seconds
        self.max_days = max_days_retention
        self._dom_store: DOMProcessor | None = None
        self._running: bool = False
        self._task: asyncio.Task | None = None
        self._cycle_count: int = 0
        self._snapshots_taken: int = 0

    async def initialize(self, dom_store: DOMProcessor) -> None:
        """Crea la DB si no existe, configura WAL y guarda referencia al DOM store.

        Args:
            dom_store: Instancia de DOMProcessor del Módulo 3.2.
        """
        self._dom_store = dom_store

        # Crear carpeta data/ si no existe
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)

        async with aiosqlite.connect(self.db_path) as db:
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
                "CREATE INDEX IF NOT EXISTS idx_levels_price "
                "ON depth_levels(price_level)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_levels_snapshot "
                "ON depth_levels(snapshot_id)"
            )
            await db.commit()

        # Contar snapshots existentes (datos de sesiones anteriores)
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT COUNT(*) FROM depth_snapshots"
            ) as cursor:
                row = await cursor.fetchone()
                self._snapshots_taken = row[0] if row else 0

        logger.info(
            "DepthRecorder inicializado: db=%s, snapshots_existentes=%d",
            self.db_path,
            self._snapshots_taken,
        )

    async def start(self) -> None:
        """Inicia el loop de grabación periódica."""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(
            self._recording_loop(), name="depth-recorder"
        )
        logger.info(
            "DepthRecorder iniciado: intervalo=%ds, retención=%d días",
            self.interval,
            self.max_days,
        )

    async def stop(self) -> None:
        """Detiene el loop gracefully."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("DepthRecorder detenido. Total snapshots grabados: %d", self._snapshots_taken)

    async def _recording_loop(self) -> None:
        """Loop principal: graba snapshot cada N segundos."""
        while self._running:
            try:
                await self._take_snapshot()
                self._cycle_count += 1
                # Limpieza cada 100 ciclos (~50 min con intervalo=30s)
                if self._cycle_count % 100 == 0:
                    await self._cleanup_old_records()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("DepthRecorder error en ciclo: %s", exc)
            try:
                await asyncio.sleep(self.interval)
            except asyncio.CancelledError:
                break

    async def _take_snapshot(self) -> None:
        """Graba el estado actual del DOM en la DB."""
        if not self._dom_store:
            return

        indicators = self._dom_store.get_indicators()
        dom_levels = indicators.get("dom_levels", [])
        current_price = indicators.get("dom_mid_price", 0.0)

        if not dom_levels or not current_price:
            return

        timestamp = int(datetime.now(timezone.utc).timestamp())

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            cursor = await db.execute(
                "INSERT INTO depth_snapshots (timestamp, price) VALUES (?, ?)",
                (timestamp, current_price),
            )
            snapshot_id = cursor.lastrowid
            await db.executemany(
                "INSERT INTO depth_levels (snapshot_id, price_level, bid_qty, ask_qty) "
                "VALUES (?, ?, ?, ?)",
                [
                    (snapshot_id, lvl["price"], lvl["bid_qty"], lvl["ask_qty"])
                    for lvl in dom_levels
                ],
            )
            await db.commit()

        self._snapshots_taken += 1

    async def _cleanup_old_records(self) -> None:
        """Elimina registros más antiguos que max_days."""
        cutoff = int(
            (datetime.now(timezone.utc) - timedelta(days=self.max_days)).timestamp()
        )
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            # Borrar niveles de snapshots antiguos primero
            await db.execute(
                "DELETE FROM depth_levels WHERE snapshot_id IN "
                "(SELECT id FROM depth_snapshots WHERE timestamp < ?)",
                (cutoff,),
            )
            result = await db.execute(
                "DELETE FROM depth_snapshots WHERE timestamp < ?", (cutoff,)
            )
            deleted = result.rowcount
            await db.commit()
        if deleted:
            logger.info("DepthRecorder: %d snapshots antiguos eliminados", deleted)

    async def get_wall_history(
        self,
        price_level: float,
        hours_back: int = 24,
        tolerance_pct: float = 0.1,
    ) -> list[dict]:
        """Retorna el historial de cantidad en un nivel de precio específico.

        Args:
            price_level: Precio del nivel a consultar.
            hours_back: Horas hacia atrás a consultar.
            tolerance_pct: Tolerancia ±% para agrupar niveles cercanos.

        Returns:
            Lista de {timestamp, market_price, bid_qty, ask_qty}.
        """
        cutoff = int(
            (datetime.now(timezone.utc) - timedelta(hours=hours_back)).timestamp()
        )
        tolerance = price_level * tolerance_pct / 100

        results = []
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT s.timestamp, s.price AS market_price, l.bid_qty, l.ask_qty
                FROM depth_snapshots s
                JOIN depth_levels l ON l.snapshot_id = s.id
                WHERE s.timestamp > ?
                  AND l.price_level BETWEEN ? AND ?
                ORDER BY s.timestamp
                """,
                (cutoff, price_level - tolerance, price_level + tolerance),
            ) as cursor:
                async for row in cursor:
                    results.append(dict(row))
        return results

    async def get_aggregated_levels(
        self,
        hours_back: int,
        current_price: float,
        price_range_pct: float,
    ) -> tuple[list[dict], int]:
        """Retorna niveles agregados por precio para el WallPersistenceAnalyzer.

        Args:
            hours_back: Periodo de análisis en horas.
            current_price: Precio actual para filtrar el rango.
            price_range_pct: % de rango a analizar.

        Returns:
            Tupla de (lista de niveles agregados, total de snapshots en el periodo).
        """
        cutoff = int(
            (datetime.now(timezone.utc) - timedelta(hours=hours_back)).timestamp()
        )
        low = current_price * (1 - price_range_pct / 100)
        high = current_price * (1 + price_range_pct / 100)

        aggregated: list[dict] = []
        total_snapshots = 0

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row

            # Total de snapshots en el periodo (para calcular persistence_pct)
            async with db.execute(
                "SELECT COUNT(*) FROM depth_snapshots WHERE timestamp > ?",
                (cutoff,),
            ) as cursor:
                row = await cursor.fetchone()
                total_snapshots = row[0] if row else 0

            if total_snapshots == 0:
                return [], 0

            # Niveles agrupados con estadísticas POR LADO.
            #
            # CRÍTICO — por qué cada agregado va condicionado a `qty > 0`:
            # `depth_levels` guarda una fila por (snapshot, bucket) con AMBOS
            # lados. Un bucket que está ARRIBA del precio tiene `bid_qty = 0`, y
            # uno que está ABAJO tiene `ask_qty = 0`. Promediar el lado bid sobre
            # TODAS las filas del nivel mete los ceros de los períodos en que ese
            # nivel estuvo del otro lado del precio, y aplasta el promedio.
            #
            # Medido sobre la DB real (168h, 2026-08-03): el nivel 64.500 aparece
            # en 18.162 snapshots pero solo en 2.452 tenía bid. Su "promedio bid"
            # daba 32 BTC; cuando REALMENTE era un muro bid promediaba 239 BTC —
            # factor 7,4x. En 65.000 el factor era 178x. Con ventanas largas eso
            # hunde a todo nivel que haya cruzado el precio durante el período, y
            # en una semana tendencial los cruza a todos.
            #
            # `AVG(CASE WHEN ... END)` ignora los NULL en SQLite, así que el
            # promedio queda sobre las apariciones REALES de ese lado. El conteo
            # por lado se publica aparte para que la persistencia también sea por
            # lado: "cuánto tiempo fue un muro bid", no "cuánto tiempo existió el
            # bucket en el libro".
            async with db.execute(
                """
                SELECT
                    l.price_level,
                    COUNT(DISTINCT l.snapshot_id) AS appearances,
                    -- COUNT(DISTINCT ...), no SUM(CASE ...): `depth_levels` no
                    -- tiene UNIQUE(snapshot_id, price_level), así que una fila
                    -- duplicada (backfill manual, un segundo escritor futuro)
                    -- inflaría un SUM y podría dar persistencia > 100%. El
                    -- conteo por snapshot es inmune, igual que `appearances`.
                    COUNT(DISTINCT CASE WHEN l.bid_qty > 0 THEN l.snapshot_id END) AS bid_appearances,
                    AVG(CASE WHEN l.bid_qty > 0 THEN l.bid_qty END) AS avg_bid_qty,
                    MAX(l.bid_qty) AS max_bid_qty,
                    COUNT(DISTINCT CASE WHEN l.ask_qty > 0 THEN l.snapshot_id END) AS ask_appearances,
                    AVG(CASE WHEN l.ask_qty > 0 THEN l.ask_qty END) AS avg_ask_qty,
                    MAX(l.ask_qty) AS max_ask_qty,
                    MIN(CASE WHEN l.bid_qty > 0 THEN s.timestamp END) AS bid_first_seen,
                    MIN(CASE WHEN l.ask_qty > 0 THEN s.timestamp END) AS ask_first_seen,
                    MIN(s.timestamp) AS first_seen,
                    MAX(s.timestamp) AS last_seen
                FROM depth_levels l
                JOIN depth_snapshots s ON s.id = l.snapshot_id
                WHERE s.timestamp > ?
                  AND l.price_level BETWEEN ? AND ?
                GROUP BY l.price_level
                ORDER BY l.price_level
                """,
                (cutoff, low, high),
            ) as cursor:
                async for row in cursor:
                    aggregated.append(dict(row))

        return aggregated, total_snapshots

    async def query_passive_levels_history(
        self,
        bucket_size: float,
        win_low: float,
        win_high: float,
        lookback_days: int = 14,
        min_qty: float = 1.0,
        min_appearances: int = 5,
    ) -> list[dict]:
        """Reconstruye first_seen por bucket para restauración al arranque.

        Consulta los últimos `lookback_days` días de snapshots y agrupa niveles
        por bucket (MEDIUM=250, TIGHT=100, WIDE=500) dentro de la ventana de precio.

        Args:
            bucket_size: Tamaño del bucket en USD (100, 250 o 500).
            win_low: Precio mínimo de la ventana.
            win_high: Precio máximo de la ventana.
            lookback_days: Días hacia atrás a consultar (default 14).
            min_qty: Cantidad mínima para considerar un nivel relevante.
            min_appearances: Apariciones mínimas para incluir el bucket (anti-efímero).

        Returns:
            Lista de dicts con: side, bucket_price, first_seen_s (epoch s).
            Máximo 200 filas (LIMIT del query).
        """
        from datetime import datetime, timedelta, timezone
        cutoff_ts = int(
            (datetime.now(timezone.utc) - timedelta(days=lookback_days)).timestamp()
        )

        results: list[dict] = []
        try:
            async with aiosqlite.connect(self.db_path) as db:
                db.row_factory = aiosqlite.Row
                # Índice idx_levels_snapshot y idx_snapshots_timestamp aceleran JOIN
                query = """
                    SELECT
                        ROUND(dl.price_level / :bucket) * :bucket AS bucket_price,
                        CASE WHEN dl.bid_qty >= dl.ask_qty THEN 'bid' ELSE 'ask' END AS side,
                        MIN(s.timestamp) AS first_seen_ts,
                        MAX(s.timestamp) AS last_seen_ts,
                        COUNT(*) AS appearances
                    FROM depth_snapshots s
                    JOIN depth_levels dl ON dl.snapshot_id = s.id
                    WHERE s.timestamp >= :cutoff
                      AND dl.price_level BETWEEN :win_low AND :win_high
                      AND (dl.bid_qty >= :min_qty OR dl.ask_qty >= :min_qty)
                    GROUP BY bucket_price, side
                    HAVING appearances >= :min_appearances
                    ORDER BY first_seen_ts ASC
                    LIMIT 200
                """
                params = {
                    "bucket": bucket_size,
                    "cutoff": cutoff_ts,
                    "win_low": win_low,
                    "win_high": win_high,
                    "min_qty": min_qty,
                    "min_appearances": min_appearances,
                }
                async with db.execute(query, params) as cursor:
                    async for row in cursor:
                        results.append({
                            "side": row["side"],
                            "bucket_price": float(row["bucket_price"]),
                            "first_seen_s": float(row["first_seen_ts"]),  # epoch s
                        })
        except Exception as exc:
            logger.warning("query_passive_levels_history error: %s", exc)
        return results

    async def get_stats(self) -> dict:
        """Estadísticas del recorder para monitoreo."""
        oldest = None
        newest = None
        total = self._snapshots_taken
        db_size_mb = 0.0

        try:
            if os.path.exists(self.db_path):
                db_size_mb = round(os.path.getsize(self.db_path) / 1024 / 1024, 3)

            async with aiosqlite.connect(self.db_path) as db:
                async with db.execute(
                    "SELECT MIN(timestamp), MAX(timestamp), COUNT(*) FROM depth_snapshots"
                ) as cursor:
                    row = await cursor.fetchone()
                    if row and row[2]:
                        oldest = row[0]
                        newest = row[1]
                        total = row[2]
        except Exception as exc:
            logger.warning("DepthRecorder.get_stats error: %s", exc)

        return {
            "is_running": self._running,
            "snapshots_total": total,
            "oldest_snapshot": oldest,
            "newest_snapshot": newest,
            "db_size_mb": db_size_mb,
            "interval_seconds": self.interval,
            "max_days_retention": self.max_days,
        }
