"""Descarga de datos históricos de Binance Futures para backtesting."""

import asyncio
import datetime
import io
import logging
import os
import zipfile

import httpx
import pandas as pd
import pyarrow.parquet as pq

BASE_URL = "https://fapi.binance.com"
DATA_VISION_URL = "https://data.binance.vision"

logger = logging.getLogger(__name__)


class DataDownloader:
    """Descarga y persiste datos históricos de Binance Futures en formato Parquet."""

    def __init__(self, data_dir: str = "data", symbol: str = "BTCUSDT") -> None:
        self.data_dir = data_dir
        self.symbol = symbol.upper()
        self.base_url = BASE_URL
        self.logger = logging.getLogger(self.__class__.__name__)

    # ------------------------------------------------------------------
    # Klines 1m
    # ------------------------------------------------------------------

    async def download_klines_1m(self, date_from: str, date_to: str) -> dict:
        """Descarga klines de 1 minuto para cada día del rango.

        Si el archivo Parquet del día ya existe, lo salta.

        Returns:
            {"days_downloaded": N, "days_skipped": M, "total_rows": K}
        """
        dates = self._date_range(date_from, date_to)
        total_days = len(dates)
        days_downloaded = 0
        days_skipped = 0
        total_rows = 0

        save_dir = os.path.join(self.data_dir, self.symbol.lower(), "klines_1m")
        os.makedirs(save_dir, exist_ok=True)

        async with httpx.AsyncClient(timeout=30.0) as client:
            for idx, date in enumerate(dates, start=1):
                date_str = date.strftime("%Y-%m-%d")
                out_path = os.path.join(save_dir, f"{date_str}.parquet")

                self.logger.info(
                    "[Día %d/%d] %s — klines_1m", idx, total_days, date_str
                )

                klines_expected_cols = ["open_time", "close_time", "open", "high", "low", "close", "volume"]
                if self._validate_parquet(out_path, klines_expected_cols):
                    self.logger.info("  Existe (válido), saltando.")
                    days_skipped += 1
                    continue
                elif os.path.exists(out_path):
                    self.logger.warning(
                        "  Archivo existe pero corrupto/inválido — redescarando %s", date_str
                    )

                start_ts, end_ts = DataDownloader._utc_day_bounds(date)

                rows: list[list] = []
                try:
                    response = await client.get(
                        f"{self.base_url}/fapi/v1/klines",
                        params={
                            "symbol": self.symbol,
                            "interval": "1m",
                            "startTime": start_ts,
                            "endTime": end_ts,
                            "limit": 1500,
                        },
                    )
                    response.raise_for_status()
                    rows = response.json()
                except Exception as exc:
                    self.logger.error("  Error descargando klines %s: %s", date_str, exc)
                    await asyncio.sleep(0.2)
                    continue

                if not rows:
                    self.logger.warning("  Sin datos para %s.", date_str)
                    days_skipped += 1
                    await asyncio.sleep(0.2)
                    continue

                df = pd.DataFrame(
                    rows,
                    columns=[
                        "open_time",
                        "open",
                        "high",
                        "low",
                        "close",
                        "volume",
                        "close_time",
                        "quote_volume",
                        "trades",
                        "taker_buy_volume",
                        "taker_buy_quote_volume",
                        "ignore",
                    ],
                ).drop(columns=["ignore"])

                # Tipos correctos
                for col in ("open", "high", "low", "close", "volume",
                            "quote_volume", "taker_buy_volume", "taker_buy_quote_volume"):
                    df[col] = df[col].astype("float64")
                for col in ("open_time", "close_time", "trades"):
                    df[col] = df[col].astype("int64")

                self._write_parquet_atomic(df, out_path)
                days_downloaded += 1
                total_rows += len(df)
                self.logger.info("  Guardado: %d filas → %s", len(df), out_path)

                await asyncio.sleep(0.2)

        return {
            "days_downloaded": days_downloaded,
            "days_skipped": days_skipped,
            "total_rows": total_rows,
        }

    # ------------------------------------------------------------------
    # Aggregated Trades
    # ------------------------------------------------------------------

    async def download_agg_trades(self, date_from: str, date_to: str) -> dict:
        """Descarga aggTrades para cada día del rango desde data.binance.vision.

        Descarga archivos ZIP diarios sin rate limits ni API key.
        URL: data.binance.vision/data/futures/um/daily/aggTrades/{symbol}/{symbol}-aggTrades-{date}.zip

        Returns:
            {"days_downloaded": N, "days_skipped": M, "total_trades": K}
        """
        dates = self._date_range(date_from, date_to)
        total_days = len(dates)
        days_downloaded = 0
        days_skipped = 0
        total_trades = 0

        save_dir = os.path.join(self.data_dir, self.symbol.lower(), "aggTrades")
        os.makedirs(save_dir, exist_ok=True)

        # Timeout alto: los ZIPs pueden ser ~100-300 MB por día
        async with httpx.AsyncClient(timeout=300.0, follow_redirects=True) as client:
            for idx, date in enumerate(dates, start=1):
                date_str = date.strftime("%Y-%m-%d")
                out_path = os.path.join(save_dir, f"{date_str}.parquet")

                self.logger.info(
                    "[Dia %d/%d] %s — aggTrades (data.binance.vision)", idx, total_days, date_str
                )

                agg_expected_cols = ["timestamp", "price", "quantity", "is_buyer_maker"]
                if self._validate_parquet(out_path, agg_expected_cols):
                    self.logger.info("  Existe (válido), saltando.")
                    days_skipped += 1
                    continue
                elif os.path.exists(out_path):
                    self.logger.warning(
                        "  Archivo existe pero corrupto/inválido — redescarando %s", date_str
                    )

                zip_name = f"{self.symbol}-aggTrades-{date_str}.zip"
                url = (
                    f"{DATA_VISION_URL}/data/futures/um/daily/aggTrades"
                    f"/{self.symbol}/{zip_name}"
                )

                try:
                    response = await client.get(url)
                    if response.status_code == 404:
                        self.logger.warning("  No disponible en data.binance.vision: %s", date_str)
                        days_skipped += 1
                        continue
                    response.raise_for_status()

                    # Descomprimir en memoria
                    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
                        csv_name = zip_name.replace(".zip", ".csv")
                        with zf.open(csv_name) as f:
                            df = pd.read_csv(f, low_memory=False)

                    # Normalizar nombres de columnas (data.binance.vision usa cabecera)
                    col_map = {
                        "agg_trade_id": "agg_trade_id",
                        "price": "price",
                        "quantity": "quantity",
                        "first_trade_id": "first_trade_id",
                        "last_trade_id": "last_trade_id",
                        "transact_time": "timestamp",
                        "is_buyer_maker": "is_buyer_maker",
                    }
                    df.rename(columns=col_map, inplace=True)
                    keep = list(col_map.values())
                    df = df[[c for c in keep if c in df.columns]]

                except Exception as exc:
                    self.logger.error("  Error descargando %s: %s", date_str, exc)
                    continue

                if df.empty:
                    self.logger.warning("  Sin datos para %s.", date_str)
                    days_skipped += 1
                    continue

                # Tipos correctos
                for col in ("price", "quantity"):
                    df[col] = df[col].astype("float64")
                for col in ("agg_trade_id", "first_trade_id", "last_trade_id", "timestamp"):
                    df[col] = df[col].astype("int64")
                df["is_buyer_maker"] = df["is_buyer_maker"].astype(bool)

                df.sort_values(["timestamp", "agg_trade_id"], kind="mergesort", inplace=True)
                df.reset_index(drop=True, inplace=True)

                self._write_parquet_atomic(df, out_path)
                days_downloaded += 1
                total_trades += len(df)
                self.logger.info("  Guardado: %d trades -> %s", len(df), out_path)

        return {
            "days_downloaded": days_downloaded,
            "days_skipped": days_skipped,
            "total_trades": total_trades,
        }

    # ------------------------------------------------------------------
    # Open Interest History
    # ------------------------------------------------------------------

    async def download_oi_history(self, date_from: str, date_to: str) -> dict:
        """Descarga Open Interest histórico (5m) para cada día del rango.

        Returns:
            {"days_downloaded": N, "days_skipped": M, "total_rows": K}
        """
        dates = self._date_range(date_from, date_to)
        total_days = len(dates)
        days_downloaded = 0
        days_skipped = 0
        total_rows = 0

        save_dir = os.path.join(self.data_dir, self.symbol.lower(), "oi_history")
        os.makedirs(save_dir, exist_ok=True)

        async with httpx.AsyncClient(timeout=30.0) as client:
            for idx, date in enumerate(dates, start=1):
                date_str = date.strftime("%Y-%m-%d")
                out_path = os.path.join(save_dir, f"{date_str}.parquet")

                self.logger.info(
                    "[Día %d/%d] %s — oi_history", idx, total_days, date_str
                )

                oi_expected_cols = ["timestamp", "sum_open_interest"]
                if self._validate_parquet(out_path, oi_expected_cols):
                    self.logger.info("  Existe (válido), saltando.")
                    days_skipped += 1
                    continue
                elif os.path.exists(out_path):
                    self.logger.warning(
                        "  Archivo existe pero corrupto/inválido — redescarando %s", date_str
                    )

                start_ts, end_ts = DataDownloader._utc_day_bounds(date)

                all_records: list[dict] = []
                try:
                    response = await client.get(
                        f"{self.base_url}/futures/data/openInterestHist",
                        params={
                            "symbol": self.symbol,
                            "period": "5m",
                            "startTime": start_ts,
                            "endTime": end_ts,
                            "limit": 500,
                        },
                    )
                    response.raise_for_status()
                    all_records = response.json()
                except Exception as exc:
                    self.logger.error(
                        "  Error descargando OI %s: %s", date_str, exc
                    )
                    await asyncio.sleep(0.2)
                    continue

                if not all_records:
                    self.logger.warning("  Sin datos OI para %s.", date_str)
                    days_skipped += 1
                    continue

                df = pd.DataFrame(all_records)

                # La API retorna: symbol, sumOpenInterest, sumOpenInterestValue, timestamp
                rename_map = {
                    "sumOpenInterest": "sum_open_interest",
                    "sumOpenInterestValue": "sum_open_interest_value",
                    "timestamp": "timestamp",
                }
                df.rename(columns=rename_map, inplace=True)

                keep = ["timestamp", "sum_open_interest", "sum_open_interest_value"]
                df = df[[c for c in keep if c in df.columns]]

                df["timestamp"] = df["timestamp"].astype("int64")
                df["sum_open_interest"] = df["sum_open_interest"].astype("float64")
                df["sum_open_interest_value"] = df["sum_open_interest_value"].astype("float64")

                df.sort_values("timestamp", inplace=True)
                df.reset_index(drop=True, inplace=True)

                self._write_parquet_atomic(df, out_path)
                days_downloaded += 1
                total_rows += len(df)
                self.logger.info("  Guardado: %d filas → %s", len(df), out_path)

                await asyncio.sleep(0.2)

        return {
            "days_downloaded": days_downloaded,
            "days_skipped": days_skipped,
            "total_rows": total_rows,
        }

    # ------------------------------------------------------------------
    # Top-Trader Long/Short Position Ratio History (net_*)
    # ------------------------------------------------------------------

    async def download_top_position_ratio(self, date_from: str, date_to: str) -> dict:
        """Descarga historial de Top Trader Position Ratio (5m) para cada día del rango.

        Cloned from `download_oi_history`. Same endpoint family
        (`/futures/data/*`), same ~30-day retention window on Binance's side —
        requesting days outside that window simply returns no rows for that
        day (documented limitation, not a defect; same as OI history).

        Returns:
            {"days_downloaded": N, "days_skipped": M, "total_rows": K}
        """
        dates = self._date_range(date_from, date_to)
        total_days = len(dates)
        days_downloaded = 0
        days_skipped = 0
        total_rows = 0

        save_dir = os.path.join(self.data_dir, self.symbol.lower(), "net_positions")
        os.makedirs(save_dir, exist_ok=True)

        async with httpx.AsyncClient(timeout=30.0) as client:
            for idx, date in enumerate(dates, start=1):
                date_str = date.strftime("%Y-%m-%d")
                out_path = os.path.join(save_dir, f"{date_str}.parquet")

                self.logger.info(
                    "[Día %d/%d] %s — net_positions", idx, total_days, date_str
                )

                net_expected_cols = [
                    "timestamp", "longAccount", "shortAccount", "longShortRatio",
                ]
                if self._validate_parquet(out_path, net_expected_cols):
                    self.logger.info("  Existe (válido), saltando.")
                    days_skipped += 1
                    continue
                elif os.path.exists(out_path):
                    self.logger.warning(
                        "  Archivo existe pero corrupto/inválido — redescarando %s", date_str
                    )

                start_ts, end_ts = DataDownloader._utc_day_bounds(date)

                all_records: list[dict] = []
                try:
                    response = await client.get(
                        f"{self.base_url}/futures/data/topLongShortPositionRatio",
                        params={
                            "symbol": self.symbol,
                            "period": "5m",
                            "startTime": start_ts,
                            "endTime": end_ts,
                            "limit": 500,
                        },
                    )
                    response.raise_for_status()
                    all_records = response.json()
                except Exception as exc:
                    self.logger.error(
                        "  Error descargando net_positions %s: %s", date_str, exc
                    )
                    await asyncio.sleep(0.2)
                    continue

                if not all_records:
                    self.logger.warning("  Sin datos net_positions para %s.", date_str)
                    days_skipped += 1
                    continue

                df = pd.DataFrame(all_records)

                # La API retorna: symbol, longAccount, shortAccount, longShortRatio, timestamp
                keep = ["timestamp", "longAccount", "shortAccount", "longShortRatio"]
                df = df[[c for c in keep if c in df.columns]]

                df["timestamp"] = df["timestamp"].astype("int64")
                for col in ("longAccount", "shortAccount", "longShortRatio"):
                    df[col] = df[col].astype("float64")

                df.sort_values("timestamp", inplace=True)
                df.reset_index(drop=True, inplace=True)

                self._write_parquet_atomic(df, out_path)
                days_downloaded += 1
                total_rows += len(df)
                self.logger.info("  Guardado: %d filas → %s", len(df), out_path)

                await asyncio.sleep(0.2)

        return {
            "days_downloaded": days_downloaded,
            "days_skipped": days_skipped,
            "total_rows": total_rows,
        }

    # ------------------------------------------------------------------
    # Estimación
    # ------------------------------------------------------------------

    def get_download_estimate(
        self, date_from: str, date_to: str, mode: str
    ) -> dict:
        """Estima el tamaño y tiempo de descarga para el rango y modo dados.

        Returns:
            {
                "total_days": N,
                "mode": mode,
                "estimated_size_mb": X,
                "estimated_time_seconds": Y,
            }
        """
        dates = self._date_range(date_from, date_to)
        total_days = len(dates)

        if mode == "precise":
            size_per_day_mb = 300.0
            time_per_day_s = 300.0
        elif mode == "full":
            size_per_day_mb = 300.0 + 0.5   # aggTrades + depth snapshots aproximado
            time_per_day_s = 306.0
        else:  # fast
            size_per_day_mb = 0.5
            time_per_day_s = 6.0

        return {
            "total_days": total_days,
            "mode": mode,
            "estimated_size_mb": round(total_days * size_per_day_mb, 2),
            "estimated_time_seconds": round(total_days * time_per_day_s, 1),
        }

    # ------------------------------------------------------------------
    # UTC day-window helper
    # ------------------------------------------------------------------

    @staticmethod
    def _utc_day_bounds(date: datetime.date) -> tuple[int, int]:
        """Return UTC midnight start and end timestamps in milliseconds for a given date.

        The boundaries are timezone-aware and always use UTC regardless of the
        host machine's local timezone. This prevents data corruption when the
        downloader runs on a machine set to a non-UTC timezone.

        Args:
            date: A date object (e.g., datetime.date(2026, 3, 15)).

        Returns:
            (start_ms, end_ms) where start_ms is 00:00:00.000 UTC and
            end_ms is 23:59:59.999 UTC, both as int64 milliseconds.
        """
        start_dt = datetime.datetime.combine(
            date, datetime.time.min, tzinfo=datetime.timezone.utc
        )
        end_dt = datetime.datetime.combine(
            date, datetime.time.max, tzinfo=datetime.timezone.utc
        )
        start_ms = int(start_dt.timestamp() * 1000)
        end_ms = int(end_dt.timestamp() * 1000)
        return start_ms, end_ms

    # ------------------------------------------------------------------
    # Parquet validation
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_parquet(path: str, expected_columns: list[str]) -> bool:
        """Validate that an existing Parquet file is readable and has expected schema.

        Returns True if the file is valid and can be safely reused.
        Returns False if the file is missing, corrupt, empty, or missing columns.
        """
        if not os.path.exists(path):
            return False
        try:
            parquet_file = pq.ParquetFile(path)
        except Exception:
            return False
        metadata = parquet_file.metadata
        if metadata is None or metadata.num_rows <= 0:
            return False
        schema_names = parquet_file.schema.names
        for col in expected_columns:
            if col not in schema_names:
                return False
        return True

    @staticmethod
    def _write_parquet_atomic(df: pd.DataFrame, final_path: str) -> None:
        """Write DataFrame to a temp file and atomically replace the target path."""
        import tempfile
        tmp_fd, tmp_path = tempfile.mkstemp(
            suffix=".parquet", dir=os.path.dirname(final_path)
        )
        os.close(tmp_fd)
        try:
            df.to_parquet(tmp_path, index=False)
            os.replace(tmp_path, final_path)
        except Exception:
            # Clean up temp file on failure
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise

    # ------------------------------------------------------------------
    # Helper
    # ------------------------------------------------------------------

    def _date_range(self, date_from: str, date_to: str) -> list:
        """Retorna lista de objetos datetime.date entre date_from y date_to (inclusive)."""
        start = datetime.date.fromisoformat(date_from)
        end = datetime.date.fromisoformat(date_to)
        result: list[datetime.date] = []
        current = start
        while current <= end:
            result.append(current)
            current += datetime.timedelta(days=1)
        return result
