"""Carga de datos históricos en memoria para el motor de backtesting."""

import datetime
import logging
import os

import pandas as pd
import pyarrow.parquet as pq

logger = logging.getLogger(__name__)

# ── Raw-L2 chunked loader constants (design D2, Option A) ──────────────────
_DAY_MS = 86_400_000
# <=20min self-seeding sub-windows: bounds each in-memory
# DepthL2Reconstructor.load() call to a small diff/checkpoint slice (honors
# FIX W2's RAM envelope — never materializes a whole day of L2 diffs at
# once). 86_400_000 / 1_200_000 = 72 exact sub-windows per UTC day, no
# remainder.
_RAW_L2_SUB_WINDOW_MS = 20 * 60 * 1000


class DataLoader:
    """Lee archivos Parquet descargados y los expone como DataFrames."""

    _AVAILABILITY_SCHEMA_COLUMNS: dict[str, tuple[str | tuple[str, ...], ...]] = {
        "klines_1m": (
            "open_time",
            "close_time",
            "open",
            "high",
            "low",
            "close",
            "volume",
        ),
        "aggTrades": ("timestamp", "price", "quantity", "is_buyer_maker"),
        "depth_snapshots": ("timestamp", "mark_price"),
        "oi_history": (
            "timestamp",
            ("sum_open_interest", "sumOpenInterest"),
            ("sum_open_interest_value", "sumOpenInterestValue"),
        ),
        "liquidations": ("timestamp", "price", "quantity", "side"),
    }

    def __init__(self, data_dir: str = "data") -> None:
        self.data_dir = data_dir

    # ------------------------------------------------------------------
    # Loaders públicos
    # ------------------------------------------------------------------

    def iter_agg_trades_from_files(self, paths, *, start_ms: int, end_ms: int, batch_size: int = 65_536):
        """Yield bound aggTrade rows from explicit files only; never discover paths."""
        required = ["agg_trade_id", "price", "quantity", "first_trade_id", "last_trade_id", "timestamp", "is_buyer_maker"]
        if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size <= 0:
            raise ValueError("bound aggTrade batch size is invalid")
        for source_order, path in enumerate(paths):
            import pyarrow.parquet as pq
            parquet = pq.ParquetFile(path)
            if parquet.schema_arrow.names != required: raise ValueError("bound aggTrade schema is invalid")
            row_order = 0
            for batch in parquet.iter_batches(columns=required, batch_size=batch_size):
                frame = batch.to_pandas().sort_values("timestamp", kind="mergesort")
                for row in frame.to_dict("records"):
                    if start_ms <= int(row["timestamp"]) <= end_ms:
                        yield {key: row[key] for key in ("timestamp", "price", "quantity", "is_buyer_maker")} | {"kind": "agg_trade", "source_order": source_order, "row_order": row_order}
                    row_order += 1

    def load_agg_trades(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ) -> pd.DataFrame:
        """Carga aggTrades de múltiples Parquets concatenados y ordenados por timestamp."""
        return self._load_range(date_from, date_to, symbol, "aggTrades", "timestamp")

    def load_agg_trades_before(
        self,
        *,
        replay_start_ms: int,
        lookback_days: int,
        symbol: str = "btcusdt",
    ) -> pd.DataFrame:
        """Load a bounded pre-start aggTrades window for deterministic warmup.

        Candidate files are selected by UTC day from
        ``replay_start_ms - lookback_days`` through the replay-start UTC day
        inclusive. Rows are filtered after loading with the strict fidelity
        boundary ``warmup_start_ms <= timestamp < replay_start_ms`` so same-day
        pre-start trades are included and replay-window/future trades are never
        seeded.
        """
        if lookback_days <= 0:
            return pd.DataFrame(columns=list(self._AVAILABILITY_SCHEMA_COLUMNS["aggTrades"]))

        day_ms = 86_400_000
        warmup_start_ms = int(replay_start_ms) - int(lookback_days) * day_ms
        start_day = self._utc_date_from_ms(warmup_start_ms)
        replay_day = self._utc_date_from_ms(int(replay_start_ms))
        dir_path = self._get_dir(symbol, "aggTrades")

        frames: list[pd.DataFrame] = []
        for date_str in self._date_range(start_day, replay_day):
            path = os.path.join(dir_path, f"{date_str}.parquet")
            if not os.path.exists(path):
                logger.debug("Archivo aggTrades warmup no encontrado: %s", path)
                continue
            try:
                frames.append(pd.read_parquet(path))
            except Exception as exc:
                logger.error("Error leyendo aggTrades warmup %s: %s", path, exc)

        if not frames:
            return pd.DataFrame(columns=list(self._AVAILABILITY_SCHEMA_COLUMNS["aggTrades"]))

        combined = pd.concat(frames, ignore_index=True)
        if "timestamp" not in combined.columns:
            return pd.DataFrame(columns=list(self._AVAILABILITY_SCHEMA_COLUMNS["aggTrades"]))

        timestamps = combined["timestamp"].astype("int64")
        combined = combined[(timestamps >= warmup_start_ms) & (timestamps < int(replay_start_ms))]
        combined = combined.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
        return combined

    def load_klines_1m(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ) -> pd.DataFrame:
        """Carga klines de 1 minuto concatenados y ordenados por open_time."""
        return self._load_range(date_from, date_to, symbol, "klines_1m", "open_time")

    def iter_agg_trades_by_day(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ):
        """Genera un DataFrame de aggTrades por día para evitar cargar todo el rango en RAM.

        Usar en lugar de load_agg_trades() cuando el rango supera ~30 días en modo precise.
        El caller mantiene el estado entre iteraciones (tf_ps, tf_acc, etc.).

        Yields:
            (date_str, pd.DataFrame) — un día a la vez, ordenado por timestamp.
        """
        import pandas as pd

        dates = self._date_range(date_from, date_to)
        dir_path = self._get_dir(symbol, "aggTrades")
        missing: list[str] = []

        for date_str in dates:
            path = os.path.join(dir_path, f"{date_str}.parquet")
            if not os.path.exists(path):
                logger.debug("Archivo aggTrades no encontrado: %s", path)
                missing.append(date_str)
                continue
            try:
                df = pd.read_parquet(path)
                if "timestamp" in df.columns:
                    # kind="mergesort" (stable) — matches load_agg_trades_before.
                    # Uniform stable sort across the aggTrades path prevents a
                    # fidelity divergence if a parquet ever arrives not fully
                    # presorted: same-ms ties must resolve identically here
                    # and in warmup, or replay/warmup ordering could diverge.
                    df.sort_values("timestamp", inplace=True, kind="mergesort")
                    df.reset_index(drop=True, inplace=True)
                yield date_str, df
            except Exception as exc:
                logger.error("Error leyendo %s: %s", path, exc)

        self._warn_missing_days("aggTrades", dates, missing)

    def load_oi_history(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ) -> pd.DataFrame:
        """Carga OI histórico concatenado y ordenado por timestamp."""
        return self._load_range(date_from, date_to, symbol, "oi_history", "timestamp")

    def load_depth_snapshots(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ) -> pd.DataFrame:
        """Carga snapshots de depth grabados, ordenados por timestamp."""
        return self._load_range(
            date_from, date_to, symbol, "depth_snapshots", "timestamp"
        )

    def iter_depth(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ):
        """Genera BucketedDepthSnapshot por fila de depth_snapshots para el rango.

        Delega la conversion a `bucketed_depth_from_df()` (catalog_helpers) —
        un solo punto de verdad para leer los buckets ($100) grabados por el
        recorder, sin truncar (design D1). Si no hay parquet de
        depth_snapshots para ninguna fecha del rango, no yieldea nada y NO
        lanza excepcion — el stream de depth queda vacio pero la carga de
        aggTrades no se ve afectada (spec "Missing depth data does not break
        trade replay").

        Yields:
            BucketedDepthSnapshot, en el orden de lectura de cada parquet
            (usualmente ya ordenado por timestamp dentro del archivo).
        """
        from backend_nautilus.data.catalog_helpers import bucketed_depth_from_df, make_instrument

        dates = self._date_range(date_from, date_to)
        dir_path = self._get_dir(symbol, "depth_snapshots")
        instrument = make_instrument()

        found_any = False
        missing: list[str] = []
        for date_str in dates:
            path = os.path.join(dir_path, f"{date_str}.parquet")
            if not os.path.exists(path):
                logger.debug("Archivo depth_snapshots no encontrado: %s", path)
                missing.append(date_str)
                continue
            found_any = True
            try:
                df = pd.read_parquet(path)
            except Exception as exc:
                logger.error("Error leyendo depth_snapshots %s: %s", path, exc)
                continue
            if "timestamp" in df.columns:
                # kind="mergesort" (stable) — uniform sort stability across
                # the tick/depth data path (see iter_agg_trades_by_day).
                df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
            for depth in bucketed_depth_from_df(df, instrument):
                yield depth

        if not found_any:
            logger.info(
                "Sin depth_snapshots para %s->%s (%s) — stream de depth vacio "
                "(carga de aggTrades no afectada).",
                date_from, date_to, symbol,
            )
        elif missing:
            self._warn_missing_days("depth_snapshots", dates, missing)

    def load_depth(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ) -> list:
        """Materializa iter_depth() en una lista ordenada por ts_init.

        Lista lista para `engine.add_data(...)` (motor nativo Nautilus). Rango
        sin depth_snapshots -> lista vacia, nunca excepcion.
        """
        depths = list(self.iter_depth(date_from, date_to, symbol))
        depths.sort(key=lambda d: d.ts_init)
        return depths

    def iter_raw_l2(
        self,
        date_from: str,
        date_to: str,
        symbol: str = "btcusdt",
        sample_interval_ms: int = 100,
    ):
        """Genera `RawL2Snapshot` full per-price, día por día, en sub-ventanas
        <=20min self-seeding (design D2, Opción A — raw-L2 feed pilot).

        Cross-importa `DepthL2Reconstructor`
        (`backend/recorder/depth_l2_reconstructor.py`) — ÚNICO punto de
        import cruzado hacia el motor Legacy en este pilot (design D3): el
        reconstructor es puro/determinístico, sin wall-clock en su lógica.
        Su chequeo opt-in de continuidad agrega metadata reseed sin cambiar
        precios, cantidades ni los flags existentes de la reconstrucción.

        Por cada día del rango se recorre en sub-ventanas de
        `_RAW_L2_SUB_WINDOW_MS` (20 min). Cada sub-ventana llama
        `reconstructor.load(window_start_ms, window_end_ms)` — que YA aplica
        internamente el lookback `CHECKPOINT_LOOKBACK_MS` (10 min) para
        encontrar la semilla-checkpoint más reciente sin traer el día
        completo a memoria, y YA incluye el día anterior vía
        `_dates_for_range` (así una sub-ventana que arranca a medianoche
        encuentra el checkpoint de cierre del día previo). No hace falta
        re-implementar ese offset acá — es el mecanismo EXISTENTE del
        reconstructor, reusado tal cual.

        Dentro de cada sub-ventana se muestrea el grid a
        `sample_interval_ms` llamando `reconstruct_book_at(T)` por cada `T`
        — cada `RawL2Snapshot` es entonces, por construcción, EXACTAMENTE
        el resultado de esa llamada pública (spec "RawL2Snapshot contract
        parity"; translation gate en
        `backend_nautilus/tests/test_raw_l2_translation.py`).

        Nunca fabrica un book vacío silencioso: cuando no hay checkpoint
        semilla (`checkpoint_ts == -1`), el snapshot sale con
        `no_data=True` — DISTINTO de `gap=True` (spec "no seed checkpoint
        is distinguishable from a mid-stream gap"). Si no existen
        directorios/archivos `depth_l2_raw` para el símbolo, el
        reconstructor degrada a estructuras vacías (nunca lanza excepción)
        y CADA muestra del rango sale `no_data=True`.

        Yields:
            RawL2Snapshot, en orden de generación (ya ascendente por ts —
            días y sub-ventanas se recorren en orden, y cada sub-ventana
            muestrea con paso fijo hacia adelante).
        """
        from backend.recorder.depth_l2_reconstructor import DepthL2Reconstructor
        from backend_nautilus.data.catalog_helpers import make_instrument
        from backend_nautilus.data.depth_data import RawL2Snapshot

        interval = int(sample_interval_ms)
        if interval <= 0:
            raise ValueError("sample_interval_ms debe ser > 0")

        instrument = make_instrument()
        dates = self._date_range(date_from, date_to)
        reconstructor = DepthL2Reconstructor(data_dir=self.data_dir, symbol=symbol)
        previous_sample_ts = None

        for date_str in dates:
            day_start_ms = self._day_start_ms(date_str)
            day_end_ms = day_start_ms + _DAY_MS
            window_start = day_start_ms
            while window_start < day_end_ms:
                window_end = min(window_start + _RAW_L2_SUB_WINDOW_MS, day_end_ms)
                reconstructor.load(window_start, window_end)
                sample_ts = window_start
                while sample_ts < window_end:
                    book = reconstructor.reconstruct_book_at(sample_ts)
                    sample = self._raw_l2_snapshot_from_book(book, instrument, RawL2Snapshot)
                    previous = previous_sample_ts if previous_sample_ts is not None else sample_ts - interval
                    sample.reseed = reconstructor.has_reference_boundary(previous, sample_ts)
                    previous_sample_ts = sample_ts
                    yield sample
                    sample_ts += interval
                window_start = window_end

    def load_raw_l2(
        self,
        date_from: str,
        date_to: str,
        symbol: str = "btcusdt",
        sample_interval_ms: int = 100,
    ) -> list:
        """Materializa `iter_raw_l2()` en una lista ordenada por `ts_init`.

        ⚠️ NO usar para alimentar el `BacktestEngine` en producción — con
        `sample_interval_ms=100` default, UN solo día son 864.000
        `RawL2Snapshot` full-per-price (~28GB+ medido para un book
        REST-seeded de ~1000 niveles/lado, ver
        `test_raw_l2_day_scale_load.py::TestListPathEngineFeedRAMBound`;
        JD round1 CRITICAL 2). El feed de producción
        (`engine_runner.add_raw_l2_data_to_engine`) NO llama a este método
        — consume `iter_raw_l2()` directamente en batches acotados
        (`_RAW_L2_ENGINE_BATCH_MS`). Este método queda para tests/análisis
        de rangos chicos donde tener la lista completa en memoria es
        intencional (ordenamiento/inspección), rango sin `depth_l2_raw/` ->
        lista con `no_data=True` en cada muestra, nunca excepción (mismo
        contrato de degradación que `load_depth()`).
        """
        snapshots = list(
            self.iter_raw_l2(date_from, date_to, symbol=symbol, sample_interval_ms=sample_interval_ms)
        )
        snapshots.sort(key=lambda s: s.ts_init)
        return snapshots

    @staticmethod
    def _raw_l2_snapshot_from_book(book: dict, instrument, raw_l2_cls):
        """Convierte el dict de `reconstruct_book_at()`/`_empty_book_result()`
        a un `RawL2Snapshot`. Único punto de conversión — mantiene la
        exactitud del translation gate (ningún reordenamiento/redondeo
        adicional respecto de lo que el reconstructor ya devuelve).
        """
        ts_ns = int(book["ts"]) * 1_000_000
        no_data = book["checkpoint_ts"] == -1
        return raw_l2_cls(
            instrument_id=instrument.id,
            bid_prices=list(book["bids"].keys()),
            bid_qtys=list(book["bids"].values()),
            ask_prices=list(book["asks"].keys()),
            ask_qtys=list(book["asks"].values()),
            gap=bool(book["gap"]),
            no_data=bool(no_data),
            ts_event=ts_ns,
            ts_init=ts_ns,
        )

    @staticmethod
    def _day_start_ms(date_str: str) -> int:
        """Timestamp ms (UTC) de las 00:00:00 del día `YYYY-MM-DD`."""
        d = datetime.datetime.strptime(date_str, "%Y-%m-%d").replace(
            tzinfo=datetime.timezone.utc
        )
        return int(d.timestamp() * 1000)

    def load_liquidations(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ) -> pd.DataFrame:
        """Carga liquidaciones grabadas por el LiquidationRecorder, ordenadas por timestamp.

        Returns:
            DataFrame con columnas: timestamp (int64 ms), price (float64),
            quantity (float64), side (str). DataFrame vacío si no hay datos.
        """
        return self._load_range(
            date_from, date_to, symbol, "liquidations", "timestamp"
        )

    def load_net_positions(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ) -> pd.DataFrame:
        """Carga top-trader position-ratio histórico, ordenado por timestamp.

        Returns:
            DataFrame con columnas: timestamp (int64 ms), longAccount (float64),
            shortAccount (float64), longShortRatio (float64). DataFrame vacío
            si no hay datos.
        """
        return self._load_range(
            date_from, date_to, symbol, "net_positions", "timestamp"
        )

    def iter_liquidations_by_day(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ):
        """Genera un DataFrame de liquidaciones por día.

        Yields:
            (date_str, pd.DataFrame) — un día a la vez, ordenado por timestamp.
        """
        dates = self._date_range(date_from, date_to)
        dir_path = self._get_dir(symbol, "liquidations")
        missing: list[str] = []

        for date_str in dates:
            path = os.path.join(dir_path, f"{date_str}.parquet")
            if not os.path.exists(path):
                logger.debug("Archivo de liquidaciones no encontrado: %s", path)
                missing.append(date_str)
                continue
            try:
                df = pd.read_parquet(path)
                if "timestamp" in df.columns:
                    # kind="mergesort" (stable) — see iter_agg_trades_by_day.
                    df.sort_values("timestamp", inplace=True, kind="mergesort")
                    df.reset_index(drop=True, inplace=True)
                yield date_str, df
            except Exception as exc:
                logger.error("Error leyendo liquidaciones %s: %s", path, exc)

        self._warn_missing_days("liquidations", dates, missing)

    def has_liquidations(
        self, date_from: str, date_to: str, symbol: str = "btcusdt"
    ) -> bool:
        """Retorna True si hay al menos un archivo de liquidaciones en el rango.

        Args:
            date_from: Fecha de inicio (YYYY-MM-DD).
            date_to: Fecha de fin (YYYY-MM-DD).
            symbol: Símbolo en minúsculas.

        Returns:
            True si existe al menos un Parquet de liquidaciones en el rango.
        """
        dir_path = self._get_dir(symbol, "liquidations")
        if not os.path.isdir(dir_path):
            return False
        for date_str in self._date_range(date_from, date_to):
            path = os.path.join(dir_path, f"{date_str}.parquet")
            if os.path.exists(path):
                return True
        return False

    # ------------------------------------------------------------------
    # Disponibilidad y rangos
    # ------------------------------------------------------------------

    def check_data_availability(
        self,
        date_from: str,
        date_to: str,
        mode: str,
        symbol: str = "btcusdt",
    ) -> dict:
        """Verifica qué datos están disponibles para el rango y modo.

        mode "fast"    → verifica klines_1m/
        mode "precise" → verifica aggTrades/
        mode "full"    → verifica aggTrades/ + depth_snapshots/

        Returns:
            {
                "available_days": [...],
                "missing_days": [...],
                "complete": bool,
                "available_count": N,
                "total_count": M,
            }
        """
        dates = self._date_range(date_from, date_to)

        if mode == "fast":
            primary_type = "klines_1m"
            secondary_type = None
        elif mode == "precise":
            primary_type = "aggTrades"
            secondary_type = None
        else:  # full
            primary_type = "aggTrades"
            secondary_type = "depth_snapshots"

        primary_dir = self._get_dir(symbol, primary_type)
        secondary_dir = (
            self._get_dir(symbol, secondary_type) if secondary_type else None
        )

        available_days: list[str] = []
        missing_days: list[str] = []

        for date in dates:
            date_str = date
            primary_path = os.path.join(primary_dir, f"{date_str}.parquet")
            primary_ok = self._validate_parquet_structural(
                primary_path,
                expected_columns=self._AVAILABILITY_SCHEMA_COLUMNS.get(primary_type),
            )

            if secondary_dir:
                secondary_path = os.path.join(secondary_dir, f"{date_str}.parquet")
                secondary_ok = self._validate_parquet_structural(
                    secondary_path,
                    expected_columns=self._AVAILABILITY_SCHEMA_COLUMNS.get(secondary_type),
                )
            else:
                secondary_ok = True

            if primary_ok and secondary_ok:
                available_days.append(date_str)
            else:
                missing_days.append(date_str)

        total_count = len(dates)
        available_count = len(available_days)

        return {
            "available_days": available_days,
            "missing_days": missing_days,
            "complete": available_count == total_count,
            "available_count": available_count,
            "total_count": total_count,
        }

    def get_available_ranges(self, symbol: str = "btcusdt") -> dict:
        """Retorna rangos de datos disponibles por modo.

        Returns:
            {
                "fast":    {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD", "days": N, "size_mb": X},
                "precise": {...},
                "depth":   {...},
            }
        """
        result: dict = {}

        type_map = {
            "fast": "klines_1m",
            "precise": "aggTrades",
            "depth": "depth_snapshots",
        }

        for mode_key, data_type in type_map.items():
            dir_path = self._get_dir(symbol, data_type)
            if not os.path.isdir(dir_path):
                result[mode_key] = {
                    "from": None,
                    "to": None,
                    "days": 0,
                    "size_mb": 0.0,
                }
                continue

            parquet_files = sorted(self._iter_canonical_day_parquet_files(dir_path))

            if not parquet_files:
                result[mode_key] = {
                    "from": None,
                    "to": None,
                    "days": 0,
                    "size_mb": 0.0,
                }
                continue

            date_names = [f.replace(".parquet", "") for f in parquet_files]
            total_size_bytes = sum(
                os.path.getsize(os.path.join(dir_path, f)) for f in parquet_files
            )
            size_mb = round(total_size_bytes / (1024 * 1024), 2)

            result[mode_key] = {
                "from": date_names[0],
                "to": date_names[-1],
                "days": len(date_names),
                "size_mb": size_mb,
            }

        return result

    @staticmethod
    def _validate_parquet_structural(
        path: str,
        expected_columns: list[str | tuple[str, ...]] | tuple[str | tuple[str, ...], ...] | None = None,
    ) -> bool:
        """Validate parquet footer/schema without scanning the full payload."""
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            return False

        try:
            parquet_file = pq.ParquetFile(path)
            metadata = parquet_file.metadata
            schema = parquet_file.schema_arrow
        except Exception:
            return False

        if metadata is None or metadata.num_rows <= 0:
            return False

        if expected_columns:
            schema_names = set(schema.names)
            if not DataLoader._schema_matches_expected_columns(schema_names, expected_columns):
                return False

        return True

    @staticmethod
    def _schema_matches_expected_columns(
        schema_names: set[str],
        expected_columns: list[str | tuple[str, ...]] | tuple[str | tuple[str, ...], ...],
    ) -> bool:
        for expected in expected_columns:
            if isinstance(expected, tuple):
                if not any(candidate in schema_names for candidate in expected):
                    return False
                continue
            if expected not in schema_names:
                return False
        return True

    # ------------------------------------------------------------------
    # Helpers privados
    # ------------------------------------------------------------------

    def _load_range(
        self,
        date_from: str,
        date_to: str,
        symbol: str,
        data_type: str,
        sort_col: str,
    ) -> pd.DataFrame:
        """Carga y concatena Parquets del rango, ordenados por sort_col."""
        dates = self._date_range(date_from, date_to)
        dir_path = self._get_dir(symbol, data_type)

        frames: list[pd.DataFrame] = []
        missing: list[str] = []
        for date_str in dates:
            path = os.path.join(dir_path, f"{date_str}.parquet")
            if not os.path.exists(path):
                logger.debug("Archivo no encontrado: %s", path)
                missing.append(date_str)
                continue
            try:
                df = pd.read_parquet(path)
                frames.append(df)
            except Exception as exc:
                logger.error("Error leyendo %s: %s", path, exc)

        if not frames:
            logger.warning(
                "Sin datos de %s para %s→%s (%s)",
                data_type, date_from, date_to, symbol,
            )
            return pd.DataFrame()

        self._warn_missing_days(data_type, dates, missing)

        combined = pd.concat(frames, ignore_index=True)
        if sort_col in combined.columns:
            # kind="mergesort" (stable) — uniform sort stability across the
            # tick/depth/liquidation data path (see iter_agg_trades_by_day).
            combined.sort_values(sort_col, inplace=True, kind="mergesort")
            combined.reset_index(drop=True, inplace=True)

        return combined

    @staticmethod
    def _warn_missing_days(data_type: str, requested: list[str], missing: list[str]) -> None:
        """Emite UN warning por llamada cuando faltan dias en el rango pedido.

        Antes esto era solo logger.debug por archivo, invisible para el
        caller — un gap parcial (ej: dia intermedio faltante) pasaba
        desapercibido. Un solo warning por call, no uno por archivo.
        """
        if not missing:
            return
        if len(missing) == len(requested):
            logger.warning(
                "Ningun archivo de %s encontrado en el rango solicitado (%d dias, %s -> %s)",
                data_type, len(missing), requested[0], requested[-1],
            )
        else:
            logger.warning(
                "%d/%d dias de %s faltantes en el rango %s -> %s (faltantes: %s%s)",
                len(missing), len(requested), data_type, requested[0], requested[-1],
                ", ".join(missing[:3]),
                f", ... (+{len(missing) - 3} mas)" if len(missing) > 3 else "",
            )

    def _date_range(self, date_from: str, date_to: str) -> list:
        """Retorna lista de strings YYYY-MM-DD entre from y to (inclusive)."""
        start = datetime.date.fromisoformat(date_from)
        end = datetime.date.fromisoformat(date_to)
        result: list[str] = []
        current = start
        while current <= end:
            result.append(current.strftime("%Y-%m-%d"))
            current += datetime.timedelta(days=1)
        return result

    @staticmethod
    def _utc_date_from_ms(timestamp_ms: int) -> str:
        """Return the UTC date string for a millisecond timestamp."""
        epoch = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
        dt = epoch + datetime.timedelta(milliseconds=timestamp_ms)
        return dt.date().isoformat()

    def _get_dir(self, symbol: str, data_type: str) -> str:
        """Retorna path completo: data_dir/symbol/data_type/"""
        return os.path.join(self.data_dir, symbol.lower(), data_type)

    @staticmethod
    def _iter_canonical_day_parquet_files(dir_path: str) -> list[str]:
        """List canonical YYYY-MM-DD parquet files, excluding recovery sidecars."""
        return [
            fname
            for fname in os.listdir(dir_path)
            if fname.endswith(".parquet") and ".recovery_" not in fname
        ]
