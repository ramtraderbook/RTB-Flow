"""LiquidationRecorder — Graba el stream forceOrder a Parquet diario para backtesting.

El stream WS `btcusdt@forceOrder` emite la liquidación más grande de cada ventana
de 1000ms, que es la misma granularidad que /fapi/v1/forceOrders.

Formato de salida: Parquet en
    data/btcusdt/liquidations/YYYY-MM-DD.parquet

Columnas: timestamp (int64 ms), price (float64), quantity (float64), side (str)

El recorder es análogo al DepthHFRecorder:
- Se activa automáticamente cuando el backend arranca (start_auto=True en main.py).
- El supervisor lo gestiona vía /api/liquidation-recorder/* endpoints.
- El DataLoader lo consume para intercalar eventos en el replay.
"""
from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)

# Columnas del Parquet de salida
_LIQ_COLS = ["timestamp", "price", "quantity", "side"]
_LIQ_DTYPES = {
    "timestamp": "int64",
    "price": "float64",
    "quantity": "float64",
    "side": "str",
}

# Flush periódico: cada 5 minutos
PERIODIC_FLUSH_INTERVAL_S: int = 300

# Buffer máximo antes de flush automático (1 liq/s en media, 1h = 3600)
BUFFER_SIZE: int = 3600


class LiquidationRecorder:
    """Graba liquidaciones del stream forceOrder a Parquet diario para backtesting.

    Uso:
        recorder = LiquidationRecorder()
        # En main.py, pasar como callback al WSManager:
        ws_manager = BinanceWSManager(on_liquidation=recorder.on_liquidation)
        # Siempre activo desde el arranque — no requiere start() manual.
    """

    def __init__(
        self,
        data_dir: str = "data",
        symbol: str = "btcusdt",
        buffer_size: int = BUFFER_SIZE,
    ) -> None:
        self._data_dir = data_dir
        self._symbol = symbol.lower()
        self._buffer_size = buffer_size
        self._buffer: list[dict[str, Any]] = []
        self._session_count: int = 0
        self._running: bool = False
        self._flush_task: asyncio.Task | None = None
        self._periodic_flush_task: asyncio.Task | None = None
        self._flush_lock: asyncio.Lock = asyncio.Lock()
        self._last_periodic_flush_s: int = 0
        self._recording_since: datetime | None = None

        save_dir = os.path.join(data_dir, self._symbol, "liquidations")
        os.makedirs(save_dir, exist_ok=True)
        self._liq_dir = save_dir

    # ── Callback del stream ────────────────────────────────────────────────

    def on_liquidation(self, data: dict[str, Any]) -> None:
        """Callback síncrono invocado por el WSManager al recibir un forceOrder.

        Args:
            data: Dict parseado por parse_force_order() en stream_parser.py.
                  Claves: timestamp (ms), price (float), quantity (float), side (BUY|SELL).
        """
        if not self._running:
            return

        ts = int(data.get("timestamp", 0) or 0)
        price = float(data.get("price", 0.0) or 0.0)
        quantity = float(data.get("quantity", 0.0) or 0.0)
        side = str(data.get("side", "SELL") or "SELL").upper()

        if ts <= 0 or price <= 0 or quantity <= 0:
            return

        self._buffer.append({
            "timestamp": ts,
            "price": price,
            "quantity": quantity,
            "side": side,
        })
        self._session_count += 1

        # Flush periódico (cada PERIODIC_FLUSH_INTERVAL_S)
        import time
        now_s = int(time.monotonic())
        if (now_s - self._last_periodic_flush_s) >= PERIODIC_FLUSH_INTERVAL_S:
            if self._buffer and (self._periodic_flush_task is None or self._periodic_flush_task.done()):
                self._last_periodic_flush_s = now_s
                try:
                    loop = asyncio.get_event_loop()
                    if not loop.is_closed():
                        self._periodic_flush_task = loop.create_task(
                            self._flush_async(), name="liq-periodic-flush"
                        )
                except RuntimeError:
                    pass  # Sin event loop activo (tests síncronos)

        # Flush automático al llenar el buffer
        if len(self._buffer) >= self._buffer_size:
            if self._flush_task is None or self._flush_task.done():
                try:
                    loop = asyncio.get_event_loop()
                    if not loop.is_closed():
                        self._flush_task = loop.create_task(
                            self._flush_async(), name="liq-flush"
                        )
                except RuntimeError:
                    pass

    # ── Flush a disco ──────────────────────────────────────────────────────

    async def _flush_async(self) -> None:
        """Mueve el buffer a disco (Parquet diario, append idempotente)."""
        async with self._flush_lock:
            if not self._buffer:
                return
            buf = self._buffer.copy()
            written = len(buf)
            loop = asyncio.get_event_loop()
            try:
                await loop.run_in_executor(None, self._write_parquet, buf)
            except Exception as exc:
                logger.error(
                    "LiquidationRecorder error en flush (%d registros quedan): %s",
                    len(self._buffer), exc,
                )
                return
            del self._buffer[:written]

    def _write_parquet(self, rows: list[dict[str, Any]]) -> None:
        """Escribe/append filas a los Parquet diarios agrupando por fecha UTC."""
        by_date: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            date_str = datetime.fromtimestamp(
                row["timestamp"] / 1000, tz=timezone.utc
            ).strftime("%Y-%m-%d")
            by_date[date_str].append(row)

        for date_str, date_rows in by_date.items():
            path = os.path.join(self._liq_dir, f"{date_str}.parquet")
            new_df = pd.DataFrame(date_rows, columns=_LIQ_COLS)
            new_df["timestamp"] = new_df["timestamp"].astype("int64")
            new_df["price"] = new_df["price"].astype("float64")
            new_df["quantity"] = new_df["quantity"].astype("float64")

            if os.path.exists(path):
                try:
                    existing = pd.read_parquet(path)
                    combined = pd.concat([existing, new_df], ignore_index=True)
                    combined.drop_duplicates(subset=["timestamp", "side", "quantity"], inplace=True)
                    combined.sort_values("timestamp", inplace=True)
                    combined.reset_index(drop=True, inplace=True)
                except Exception as exc:
                    logger.warning(
                        "Error leyendo Parquet %s: %s — sobreescribiendo", path, exc
                    )
                    combined = new_df
            else:
                combined = new_df

            combined.to_parquet(path, compression="snappy", index=False)
            logger.debug(
                "LiquidationRecorder: %d registros en %s", len(combined), date_str
            )

    # ── Control ───────────────────────────────────────────────────────────

    async def start(self) -> bool:
        """Inicia grabación. Retorna False si ya estaba activo."""
        if self._running:
            return False
        self._running = True
        self._recording_since = datetime.now(timezone.utc)
        self._session_count = 0
        logger.info(
            "LiquidationRecorder iniciado — grabando en %s", self._liq_dir
        )
        return True

    async def stop(self) -> dict:
        """Detiene grabación y flushea el buffer. Retorna resumen."""
        if not self._running:
            return {"status": "already_stopped"}
        self._running = False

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
        if self._buffer:
            raise RuntimeError("LiquidationRecorder final flush failed; rows remain buffered")

        duration_min = 0.0
        if self._recording_since:
            duration_min = (
                datetime.now(timezone.utc) - self._recording_since
            ).total_seconds() / 60

        info = self.get_data_info()
        summary = {
            "status": "stopped",
            "session_duration_minutes": round(duration_min, 1),
            "session_liquidations": self._session_count,
            "data_dir": self._liq_dir,
            "date_range": info["date_range"],
            "total_files": info["total_days"],
            "total_size_mb": info["total_size_mb"],
        }
        logger.info(
            "LiquidationRecorder detenido: %d liquidaciones (%.1f min)",
            self._session_count,
            duration_min,
        )
        return summary

    async def shutdown(self) -> None:
        """Flush de seguridad al cerrar el backend."""
        if self._running:
            await self.stop()
        else:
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
                logger.info(
                    "LiquidationRecorder shutdown: flushing %d registros pendientes",
                    len(self._buffer),
                )
                await self._flush_async()
                if self._buffer:
                    raise RuntimeError("LiquidationRecorder final flush failed; rows remain buffered")

    # ── Info ──────────────────────────────────────────────────────────────

    def get_data_info(self) -> dict:
        """Retorna información sobre los datos grabados en disco."""
        if not os.path.isdir(self._liq_dir):
            return {
                "date_range": None,
                "total_days": 0,
                "total_size_mb": 0.0,
                "total_records": 0,
            }

        files = sorted(f for f in os.listdir(self._liq_dir) if f.endswith(".parquet"))
        if not files:
            return {
                "date_range": None,
                "total_days": 0,
                "total_size_mb": 0.0,
                "total_records": 0,
            }

        total_bytes = sum(
            os.path.getsize(os.path.join(self._liq_dir, f)) for f in files
        )
        dates = [f.replace(".parquet", "") for f in files]
        return {
            "date_range": f"{dates[0]} → {dates[-1]}",
            "total_days": len(files),
            "total_size_mb": round(total_bytes / (1024 * 1024), 2),
            "total_records": None,  # evitar leer todos los Parquets en cada info()
        }

    @property
    def is_running(self) -> bool:
        """Retorna True si el recorder está activo."""
        return self._running

    @property
    def session_count(self) -> int:
        """Retorna la cantidad de liquidaciones grabadas en la sesión actual."""
        return self._session_count
