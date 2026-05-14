"""DepthHFRecorder — Graba snapshots del orderbook a 1s en Parquet para backtesting."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    from backend.indicators.depth.dom import DOMProcessor

logger = logging.getLogger(__name__)

# 82 columnas: timestamp, mark_price, bid/ask × 20 niveles × price+qty
_BID_PRICE_COLS = [f"bid_price_{i}" for i in range(20)]
_BID_QTY_COLS   = [f"bid_qty_{i}"   for i in range(20)]
_ASK_PRICE_COLS = [f"ask_price_{i}" for i in range(20)]
_ASK_QTY_COLS   = [f"ask_qty_{i}"   for i in range(20)]
ALL_COLS = (
    ["timestamp", "mark_price"]
    + _BID_PRICE_COLS + _BID_QTY_COLS
    + _ASK_PRICE_COLS + _ASK_QTY_COLS
)


class DepthHFRecorder:
    """Graba el estado del DOM agrupado ($100 buckets) a 1 snapshot/segundo.

    Formato de salida: Parquet comprimido (snappy) en
        data/btcusdt/depth_snapshots/YYYY-MM-DD.parquet

    Estimado de tamaño: ~50-80 MB/día | ~1,5-2,5 GB/mes.

    NO se inicia automáticamente con el backend.
    Requiere llamada explícita a start() (via API o CLI).

    Uso:
        recorder = DepthHFRecorder()
        recorder.initialize(depth_module.dom)
        # En startup: NO se llama start()
        # Desde API/CLI: await recorder.start() / await recorder.stop()
        # En shutdown: await recorder.shutdown()  # flush si hay datos
    """

    # Flush periódico cada N segundos aunque el buffer no esté lleno.
    # Limita la pérdida de datos ante un crash a este intervalo máximo.
    PERIODIC_FLUSH_INTERVAL_S: int = 300  # 5 minutos

    def __init__(
        self,
        data_dir: str = "data",
        symbol: str = "btcusdt",
        buffer_size: int = 3600,
    ) -> None:
        self._data_dir = data_dir
        self._symbol = symbol.lower()
        self._buffer_size = buffer_size
        self._dom_store: DOMProcessor | None = None
        self._mark_price: float = 0.0
        self._running: bool = False
        self._recording_since: datetime | None = None
        self._session_snapshots: int = 0
        self._buffer: list[dict] = []
        self._last_record_s: int = 0      # throttle: máximo 1 snapshot/s
        self._last_periodic_flush_s: int = 0  # último flush periódico
        self._flush_task: asyncio.Task | None = None
        self._periodic_flush_task: asyncio.Task | None = None
        # Lock compartido por AMBOS paths de flush (periódico + buffer-lleno).
        # Sin esto, los dos tasks pueden correr en paralelo sobre el mismo
        # Parquet diario (read-modify-write) y pisarse mutuamente.
        self._flush_lock: asyncio.Lock = asyncio.Lock()

    # ── Setup ─────────────────────────────────────────────────────────────

    def initialize(self, dom_store: DOMProcessor) -> None:
        """Guarda referencia al DOMProcessor del Módulo 3.2 y crea el directorio."""
        self._dom_store = dom_store
        os.makedirs(self._depth_dir, exist_ok=True)
        logger.info("DepthHFRecorder inicializado: dir=%s", self._depth_dir)

    def set_price(self, price: float) -> None:
        """Actualiza el mark_price actual (llamar desde _on_mark_price)."""
        self._mark_price = price

    # ── Callbacks del stream ───────────────────────────────────────────────

    def on_depth(self) -> None:
        """Llamar desde _on_depth cada vez que llega un diff del stream.

        Internamente throttlea a 1 snapshot/segundo para no sobrecargar I/O.
        Dispara un flush periódico cada PERIODIC_FLUSH_INTERVAL_S para limitar
        la pérdida de datos ante un crash del backend.
        """
        if not self._running:
            return
        now_s = int(time.time())
        if now_s == self._last_record_s:
            return
        self._last_record_s = now_s
        self._capture_snapshot(now_s)

        # Flush periódico: independiente del tamaño del buffer.
        # Usa _periodic_flush_task (separado de _flush_task que gestiona el
        # flush por buffer lleno) para evitar que compitan por la misma variable.
        # El timestamp se actualiza SOLO cuando el task se crea efectivamente,
        # no antes. Si el buffer está vacío o el task anterior sigue corriendo,
        # el timer sigue corriendo para reintentar en el próximo tick.
        if (now_s - self._last_periodic_flush_s) >= self.PERIODIC_FLUSH_INTERVAL_S:
            if self._buffer and (self._periodic_flush_task is None or self._periodic_flush_task.done()):
                self._last_periodic_flush_s = now_s
                self._periodic_flush_task = asyncio.create_task(
                    self._flush_async(), name="depth-hf-periodic-flush"
                )
                logger.debug(
                    "DepthHFRecorder: flush periódico disparado (%d snapshots en buffer)",
                    len(self._buffer),
                )

    # ── Captura ────────────────────────────────────────────────────────────

    def _capture_snapshot(self, timestamp_s: int) -> None:
        """Captura el DOM actual y lo agrega al buffer."""
        if not self._dom_store:
            return
        indicators = self._dom_store.get_indicators()
        dom_levels: list[dict] = indicators.get("dom_levels") or []
        if not dom_levels:
            return

        # Separar bids (precio descendente) y asks (precio ascendente)
        bids = sorted(
            [(lvl["price"], lvl["bid_qty"]) for lvl in dom_levels if lvl.get("bid_qty", 0) > 0],
            key=lambda x: x[0],
            reverse=True,
        )
        asks = sorted(
            [(lvl["price"], lvl["ask_qty"]) for lvl in dom_levels if lvl.get("ask_qty", 0) > 0],
            key=lambda x: x[0],
        )

        row: dict = {
            "timestamp": timestamp_s * 1000,  # ms para consistencia con aggTrades
            "mark_price": self._mark_price,
        }
        for i in range(20):
            row[f"bid_price_{i}"] = float(bids[i][0]) if i < len(bids) else 0.0
            row[f"bid_qty_{i}"]   = float(bids[i][1]) if i < len(bids) else 0.0
            row[f"ask_price_{i}"] = float(asks[i][0]) if i < len(asks) else 0.0
            row[f"ask_qty_{i}"]   = float(asks[i][1]) if i < len(asks) else 0.0

        self._buffer.append(row)
        self._session_snapshots += 1

        # Flush automático al llenar el buffer (non-blocking)
        if len(self._buffer) >= self._buffer_size:
            if self._flush_task is None or self._flush_task.done():
                self._flush_task = asyncio.create_task(
                    self._flush_async(), name="depth-hf-flush"
                )

    # ── Flush a disco ──────────────────────────────────────────────────────

    async def _flush_async(self) -> None:
        """Mueve el buffer actual a disco serializando los dos paths de flush.

        Patrón write-then-clear:
        1. Snapshot del buffer (no se borra todavía).
        2. Intento de escribir a Parquet.
        3. SOLO si la escritura fue exitosa, se eliminan del buffer las filas
           ya persistidas (manteniendo las nuevas que llegaron mientras escribía).
        4. Si la escritura falla, el buffer queda intacto para reintento.

        Protegido por `_flush_lock`: el flush periódico y el flush por buffer
        lleno nunca corren en paralelo sobre el mismo archivo Parquet diario.
        """
        async with self._flush_lock:
            if not self._buffer:
                return
            buf = self._buffer.copy()
            written = len(buf)
            loop = asyncio.get_event_loop()
            try:
                await loop.run_in_executor(None, self._write_parquet, buf)
            except Exception as exc:
                # NO limpiar el buffer: las filas siguen pendientes para el
                # próximo intento de flush. Sin esto perdíamos datos en silencio.
                logger.error(
                    "DepthHFRecorder error en flush (%d snapshots quedan en buffer): %s",
                    len(self._buffer), exc,
                )
                return
            # Éxito: descartar SOLO las filas que efectivamente se escribieron,
            # preservando las que llegaron al buffer durante el await.
            del self._buffer[:written]

    def _write_parquet(self, rows: list[dict]) -> None:
        """Escribe/append filas a los archivos Parquet diarios."""
        # Agrupar por fecha UTC
        by_date: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            date_str = datetime.fromtimestamp(row["timestamp"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            by_date[date_str].append(row)

        for date_str, date_rows in by_date.items():
            path = os.path.join(self._depth_dir, f"{date_str}.parquet")
            dtype_map = {
                "timestamp": "int64",
                "mark_price": "float64",
                **{c: "float64" for c in _BID_PRICE_COLS + _BID_QTY_COLS + _ASK_PRICE_COLS + _ASK_QTY_COLS},
            }
            new_df = pd.DataFrame(date_rows, columns=ALL_COLS).astype(dtype_map)

            if os.path.exists(path):
                try:
                    existing = pd.read_parquet(path)
                    combined = pd.concat([existing, new_df], ignore_index=True)
                    combined.drop_duplicates(subset=["timestamp"], inplace=True)
                    combined.sort_values("timestamp", inplace=True)
                    combined.reset_index(drop=True, inplace=True)
                except Exception as exc:
                    logger.warning("Error leyendo Parquet existente %s: %s — sobreescribiendo", path, exc)
                    combined = new_df
            else:
                combined = new_df

            combined.to_parquet(path, compression="snappy", index=False)
            logger.debug("DepthHFRecorder: %d snapshots en %s", len(combined), date_str)

    # ── Control (start / stop / shutdown) ─────────────────────────────────

    async def start(self) -> bool:
        """Inicia grabación. Retorna False si ya estaba activo."""
        if self._running:
            return False
        self._running = True
        self._recording_since = datetime.now(timezone.utc)
        self._session_snapshots = 0
        logger.info(
            "DepthHFRecorder iniciado — 1 snapshot/s → %s",
            self._depth_dir,
        )
        return True

    async def stop(self) -> dict:
        """Detiene grabación, flush del buffer. Retorna resumen de sesión."""
        if not self._running:
            return {"status": "already_stopped"}
        self._running = False

        # Cancelar tasks de flush en vuelo para evitar escrituras concurrentes
        # con el flush final que ejecutamos a continuación.
        for task in (self._flush_task, self._periodic_flush_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._flush_task = None
        self._periodic_flush_task = None

        await self._flush_async()
        duration_min = 0.0
        if self._recording_since:
            duration_min = (datetime.now(timezone.utc) - self._recording_since).total_seconds() / 60
        info = self.get_data_info()
        summary = {
            "status": "stopped",
            "session_duration_minutes": round(duration_min, 1),
            "session_snapshots": self._session_snapshots,
            "data_dir": self._depth_dir,
            "date_range": info["date_range"],
            "total_files": info["total_days"],
            "total_size_mb": info["total_size_mb"],
        }
        logger.info(
            "DepthHFRecorder detenido: %d snapshots (%.1f min)",
            self._session_snapshots,
            duration_min,
        )
        return summary

    async def shutdown(self) -> None:
        """Flush de seguridad al cerrar el backend."""
        if self._running:
            # stop() ya cancela tasks en vuelo y hace flush final
            await self.stop()
        else:
            # Ya detenido: cancelar cualquier task residual y flushear buffer
            for task in (self._flush_task, self._periodic_flush_task):
                if task is not None and not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
            self._flush_task = None
            self._periodic_flush_task = None
            if self._buffer:
                logger.info("DepthHFRecorder shutdown: flushing %d registros pendientes", len(self._buffer))
                await self._flush_async()

    # ── Limpieza ──────────────────────────────────────────────────────────

    async def delete_before(self, before_date: str) -> dict:
        """Elimina archivos Parquet anteriores a before_date (YYYY-MM-DD).

        Args:
            before_date: Fecha límite exclusiva (formato YYYY-MM-DD).

        Returns:
            {deleted_files, freed_mb, remaining_files}
        """
        depth_dir = self._depth_dir
        deleted = 0
        freed_bytes = 0
        remaining = 0

        if not os.path.isdir(depth_dir):
            return {"deleted_files": 0, "freed_mb": 0.0, "remaining_files": 0}

        for fname in sorted(os.listdir(depth_dir)):
            if not fname.endswith(".parquet"):
                continue
            date_str = fname.replace(".parquet", "")
            fpath = os.path.join(depth_dir, fname)
            if date_str < before_date:
                freed_bytes += os.path.getsize(fpath)
                os.remove(fpath)
                deleted += 1
                logger.info("DepthHFRecorder: eliminado %s", fname)
            else:
                remaining += 1

        return {
            "deleted_files": deleted,
            "freed_mb": round(freed_bytes / 1024 / 1024, 2),
            "remaining_files": remaining,
        }

    # ── Status / Info ──────────────────────────────────────────────────────

    def get_status(self) -> dict:
        """Estado completo: sesión actual + datos acumulados en disco."""
        duration_min = 0.0
        if self._running and self._recording_since:
            duration_min = (datetime.now(timezone.utc) - self._recording_since).total_seconds() / 60

        info = self.get_data_info()
        return {
            "running": self._running,
            "recording_since": (
                self._recording_since.isoformat() if (self._running and self._recording_since) else None
            ),
            "current_session_snapshots": self._session_snapshots if self._running else 0,
            "current_session_duration_minutes": round(duration_min, 1),
            **info,
        }

    def get_data_info(self) -> dict:
        """Información sobre los archivos Parquet acumulados en disco."""
        depth_dir = self._depth_dir
        files_info: list[dict] = []
        total_size = 0
        total_snapshots = 0

        if os.path.isdir(depth_dir):
            for fname in sorted(os.listdir(depth_dir)):
                if not fname.endswith(".parquet"):
                    continue
                fpath = os.path.join(depth_dir, fname)
                fsize = os.path.getsize(fpath)
                try:
                    df_tmp = pd.read_parquet(fpath, columns=["timestamp"])
                    n_rows = len(df_tmp)
                except Exception:
                    n_rows = 0
                files_info.append({
                    "date": fname.replace(".parquet", ""),
                    "snapshots": n_rows,
                    "size_mb": round(fsize / 1024 / 1024, 2),
                })
                total_size += fsize
                total_snapshots += n_rows

        date_range = None
        if files_info:
            date_range = {"from": files_info[0]["date"], "to": files_info[-1]["date"]}

        return {
            "data_dir": depth_dir,
            "total_snapshots": total_snapshots,
            "total_days": len(files_info),
            "total_size_mb": round(total_size / 1024 / 1024, 2),
            "date_range": date_range,
            "files": files_info,
        }

    @property
    def _depth_dir(self) -> str:
        return os.path.join(self._data_dir, self._symbol, "depth_snapshots")
