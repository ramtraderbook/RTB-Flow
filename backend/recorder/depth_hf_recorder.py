"""DepthHFRecorder — Graba snapshots del orderbook a 1s en Parquet para backtesting."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import pandas as pd

from backend.utils.process_liveness import pid_liveness_async
from backend.utils.reclaim_lock import reclaim_lock, reclaim_lock_path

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
WRITER_MARKER_CORRUPT_GRACE_S = 5.0
HF_WRITE_BATCH_ROWS = 4096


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
        self._inflight_executor_futures: set[asyncio.Future] = set()
        self._stop_failure: dict | None = None
        # W3: último motivo de rechazo de start() — surfaceado en get_status()
        # para que un outage por fail-closed nunca parezca salud verde.
        self._last_start_error: dict | None = None
        # Causa del último reclaim fallido (seteada por
        # _replace_stale_writer_marker): distingue contención del reclaim lock
        # (transitoria, benigna) del conflicto de contenido / marker recreado
        # (posible segundo writer real) en el reason de last_start_error.
        self._last_reclaim_failure_cause: str | None = None
        # W7: True mientras ESTA instancia adquirió el marker y todavía no lo
        # liberó con éxito. Distingue "residuo propio de un stop() fallido"
        # (re-adquirible) de "otra instancia de este mismo proceso lo tiene"
        # (rechazar) — el PID solo no alcanza para eso.
        self._writer_marker_owned: bool = False
        # W1 (JD r2): nonce por INSTANCIA, escrito en el marker JSON. El par
        # (PID, flag) no alcanza para "residuo propio": un flag stale (release
        # early-return) + PID compartido permitiría robarle el marker a una
        # instancia hermana del mismo proceso. El reclaim de residuo propio
        # exige además nonce match. Markers del código anterior (sin nonce)
        # NUNCA califican como residuo propio ⇒ fail-closed (remedio:
        # clear-{hf,l2}-marker tras verificación manual).
        self._writer_marker_nonce: str = uuid.uuid4().hex

    # ── Setup ─────────────────────────────────────────────────────────────

    def initialize(self, dom_store: DOMProcessor) -> None:
        """Guarda referencia al DOMProcessor del Módulo 3.2 y crea el directorio."""
        self._dom_store = dom_store
        os.makedirs(self._depth_dir, exist_ok=True)
        logger.info("DepthHFRecorder inicializado: dir=%s", self._depth_dir)

    def set_price(self, price: float) -> None:
        """Actualiza el mark_price actual (llamar desde _on_mark_price)."""
        self._mark_price = price

    def _normalize_writer_marker_metadata(self, metadata: object) -> tuple[dict | None, int | None]:
        """Validate writer-marker metadata shape and coerce PID safely."""
        if not isinstance(metadata, dict):
            return None, None
        raw_pid = metadata.get("pid")
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            return metadata, None
        if pid <= 0:
            return metadata, None
        return metadata, pid

    def _create_writer_marker(self, marker_path: str, json_module) -> None:
        """Create the atomic single-writer marker for the current process."""
        fd = os.open(marker_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json_module.dump({
                "pid": os.getpid(),
                "started_at": datetime.now(timezone.utc).isoformat(),
                "nonce": self._writer_marker_nonce,  # W1: identidad por instancia
            }, f)

    def _replace_stale_writer_marker(
        self, marker_path: str, json_module, expected_raw: str | None = None
    ) -> bool:
        """Reclaim serializado del marker stale: compare-and-delete BAJO un
        lock exclusivo inter-proceso (C1, JD round 2).

        La sección crítica entera (re-read → compare → remove → create O_EXCL)
        corre bajo ``reclaim_lock`` (``.writer_lock.reclaim``, msvcrt/flock).
        Sin el lock, el compare-and-delete solo ANGOSTABA el TOCTOU de
        segundos a microsegundos: dos procesos podían re-leer el mismo marker
        stale (ambos matchean), y el perdedor ejecutar su remove ya decidido
        sobre el marker FRESCO del ganador ⇒ dos writers. Con el lock, el
        perdedor entra a la sección DESPUÉS del create del ganador: su re-read
        ve contenido que ya no matchea ``expected_raw`` y aborta (test
        cross-process: ``test_cross_process_interleaved_reclaim_yields_single_writer``).

        - Lock no adquirible ⇒ fail-closed: False, no se toca el marker.
        - Sin awaits ni I/O larga bajo el lock (todo sync, archivos <200 B).
        - Garantía honesta: bajo el lock, el remove solo ocurre byte-idéntico
          a lo sondeado. El residuo restante es PID-reuse en la sonda previa
          (fuera de alcance — ver runbook en docs/DEPTH_AND_SUPERVISOR.md).
        - ``expected_raw=None`` (marker ilegible) ⇒ solo avanzar si el marker
          ya no existe; si reapareció legible, abortar.

        Deja la causa del fallo en ``_last_reclaim_failure_cause``
        (``reclaim_lock_busy`` / ``marker_conflict`` / ``marker_recreated``)
        para que el caller pueda darle un reason estable y distinguible en
        ``last_start_error`` — tres causas semánticamente distintas que antes
        colapsaban en un mismo reason genérico.
        """
        self._last_reclaim_failure_cause = None
        with reclaim_lock(reclaim_lock_path(marker_path)) as lock_acquired:
            if not lock_acquired:
                logger.error(
                    "DepthHFRecorder: reclaim lock de %s ocupado (otro reclaim en "
                    "curso) — fail-closed, no se reclama",
                    marker_path,
                )
                self._last_reclaim_failure_cause = "reclaim_lock_busy"
                return False
            try:
                with open(marker_path, encoding="utf-8") as mf:
                    current_raw = mf.read()
            except FileNotFoundError:
                current_raw = None  # ya no está — pasar directo al create atómico
            except OSError:
                # no verificable ⇒ fail-closed, no remover
                self._last_reclaim_failure_cause = "marker_conflict"
                return False
            if current_raw is not None:
                if expected_raw is None or current_raw != expected_raw:
                    # el marker cambió desde la sonda — abortar
                    self._last_reclaim_failure_cause = "marker_conflict"
                    return False
                try:
                    os.remove(marker_path)
                except OSError:
                    pass
            try:
                self._create_writer_marker(marker_path, json_module)
                return True
            except FileExistsError:
                self._last_reclaim_failure_cause = "marker_recreated"
                return False

    def _reclaim_failure_start_error(
        self, fallback_reason: str, marker_path: str, holder_pid: int | None = None
    ) -> dict:
        """Arma el ``last_start_error`` de un reclaim fallido con reason estable.

        Traduce la causa dejada por ``_replace_stale_writer_marker``:
        - ``reclaim_lock_busy`` ⇒ transitorio/benigno (otro reclaim en curso);
          lo resuelve el retry del supervisor (3x cada 5s), sin acción manual.
        - ``marker_recreated`` ⇒ ``marker_recreated_during_reclaim``: alguien
          recreó el marker en la ventana remove→create O_EXCL (un competidor
          vivo ganó — verificar que no haya un segundo writer).
        - ``marker_conflict`` (o causa desconocida) ⇒ ``fallback_reason`` del
          call site (conflicto de contenido bajo el lock).
        """
        cause = self._last_reclaim_failure_cause
        if cause == "reclaim_lock_busy":
            reason = "reclaim_lock_busy"
        elif cause == "marker_recreated":
            reason = "marker_recreated_during_reclaim"
        else:
            reason = fallback_reason
        err: dict = {"reason": reason, "marker_path": marker_path}
        if holder_pid is not None:
            err["holder_pid"] = holder_pid
        if reason == "reclaim_lock_busy":
            err["remedy"] = (
                "benigno/transitorio: otro reclaim en curso — esperar el "
                "retry del supervisor (3x cada 5s); no requiere acción manual"
            )
        return err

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

    async def _flush_async(self, *, raise_on_error: bool = False) -> None:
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
            try:
                await self._run_write_parquet_in_executor(buf)
            except Exception as exc:
                # NO limpiar el buffer: las filas siguen pendientes para el
                # próximo intento de flush. Sin esto perdíamos datos en silencio.
                logger.error(
                    "DepthHFRecorder error en flush (%d snapshots quedan en buffer): %s",
                    len(self._buffer), exc,
                )
                if raise_on_error:
                    raise
                return
            # Éxito: descartar SOLO las filas que efectivamente se escribieron,
            # preservando las que llegaron al buffer durante el await.
            del self._buffer[:written]

    async def _run_write_parquet_in_executor(self, rows: list[dict]) -> None:
        """Await executor writes without releasing flush protection on cancellation."""
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(None, self._write_parquet, rows)
        self._inflight_executor_futures.add(future)
        try:
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                await asyncio.shield(future)
                return
        finally:
            self._inflight_executor_futures.discard(future)

    def _try_streaming_append(self, path: str, new_df: pd.DataFrame) -> bool:
        """Reescribe por bloques solo el append ordenado y compatible.

        False delega al merge/recovery original. Los errores de escritura
        se propagan: no se confunden con corrupción del archivo existente.
        Conserva el archivo diario; reduce copias en RAM, no el I/O diario.
        """
        import tempfile

        import pyarrow as pa
        import pyarrow.parquet as pq

        new_timestamps = new_df["timestamp"]
        if not (new_timestamps.is_monotonic_increasing and new_timestamps.is_unique):
            return False
        incoming = pa.Table.from_pandas(new_df, preserve_index=False)
        try:
            reader = pq.ParquetFile(path)
        except Exception:
            return False  # El path original decide recovery sin pisar el archivo.

        tmp = None
        try:
            with reader:
                # Incluye metadata pandas: variantes antiguas conservan su merge.
                if not reader.schema_arrow.equals(incoming.schema, check_metadata=True):
                    return False
                fd, tmp = tempfile.mkstemp(suffix=".parquet", dir=self._depth_dir)
                os.close(fd)
                with pq.ParquetWriter(tmp, incoming.schema, compression="snappy") as writer:
                    batches = iter(reader.iter_batches(
                        batch_size=HF_WRITE_BATCH_ROWS, use_threads=False,
                    ))
                    previous_timestamp = None
                    first_incoming = int(new_timestamps.iloc[0])
                    while True:
                        try:
                            batch = next(batches)
                        except StopIteration:
                            break
                        except Exception:
                            return False  # Lectura fallida, no escritura fallida.
                        if not batch.num_rows:
                            continue
                        timestamps = batch.column(0)
                        if timestamps.null_count:
                            return False
                        values = timestamps.to_numpy(zero_copy_only=False)
                        if ((values[1:] <= values[:-1]).any()
                                or (previous_timestamp is not None
                                    and int(values[0]) <= previous_timestamp)
                                or int(values[-1]) >= first_incoming):
                            return False
                        previous_timestamp = int(values[-1])
                        writer.write_batch(batch)
                    writer.write_table(incoming)
            # Cerrar reader Y writer antes del replace (también en Windows).
            os.replace(tmp, path)
            logger.debug("DepthHFRecorder: append por bloques en %s", path)
            return True
        finally:
            if tmp is not None:
                try:
                    os.remove(tmp)
                except FileNotFoundError:
                    pass
                except OSError:
                    logger.warning("DepthHFRecorder: no se pudo limpiar temporal %s", tmp)

    def _write_parquet(self, rows: list[dict]) -> None:
        """Escribe/append filas a los archivos Parquet diarios.

        Nunca sobreescribe un Parquet existente si falla la lectura.
        Si el existente está corrupto, escribe los nuevos datos en un archivo
        sidecar de recuperación para no perder el historial anterior.

        Todas las escrituras usan temp file + atomic replace.
        """
        import tempfile

        # Agrupar por fecha UTC
        by_date: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            date_str = datetime.fromtimestamp(
                row["timestamp"] / 1000, tz=timezone.utc
            ).strftime("%Y-%m-%d")
            by_date[date_str].append(row)

        dtype_map = {
            "timestamp": "int64",
            "mark_price": "float64",
            **{c: "float64" for c in _BID_PRICE_COLS + _BID_QTY_COLS + _ASK_PRICE_COLS + _ASK_QTY_COLS},
        }

        for date_str, date_rows in by_date.items():
            path = os.path.join(self._depth_dir, f"{date_str}.parquet")
            new_df = pd.DataFrame(date_rows, columns=ALL_COLS).astype(dtype_map)

            if os.path.exists(path):
                if self._try_streaming_append(path, new_df):
                    continue
                try:
                    existing = pd.read_parquet(path)
                    combined = pd.concat([existing, new_df], ignore_index=True)
                    combined.drop_duplicates(subset=["timestamp"], inplace=True)
                    combined.sort_values("timestamp", inplace=True)
                    combined.reset_index(drop=True, inplace=True)
                except Exception as exc:
                    # NEVER overwrite: preserve existing data, write new batch
                    # to a sidecar recovery file. The existing file may still
                    # be recoverable manually.
                    # Use time_ns() to avoid second-resolution collisions when
                    # two flushes hit the same corrupt date within the same second.
                    recovery_ns = time.time_ns()
                    sidecar = os.path.join(
                        self._depth_dir,
                        f"{date_str}.recovery_{recovery_ns}.parquet",
                    )
                    # If the sidecar path already exists (extremely rare nanos
                    # collision), append a sequence suffix to avoid overwrite.
                    if os.path.exists(sidecar):
                        for seq in range(1, 1000):
                            alt = os.path.join(
                                self._depth_dir,
                                f"{date_str}.recovery_{recovery_ns}_{seq}.parquet",
                            )
                            if not os.path.exists(alt):
                                sidecar = alt
                                break
                    logger.error(
                        "Error leyendo Parquet existente %s: %s — "
                        "NO se sobreescribe. Nuevos datos en sidecar: %s",
                        path, exc, sidecar,
                    )
                    # Write sidecar with temp file + atomic replace
                    fd, tmp = tempfile.mkstemp(
                        suffix=".parquet", dir=self._depth_dir
                    )
                    os.close(fd)
                    try:
                        new_df.to_parquet(tmp, compression="snappy", index=False)
                        os.replace(tmp, sidecar)
                    except Exception:
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
                        raise
                    logger.debug(
                        "DepthHFRecorder: %d snapshots en sidecar %s (día %s, original corrupto)",
                        len(new_df), os.path.basename(sidecar), date_str,
                    )
                    continue
            else:
                combined = new_df

            # Atomic write via temp file
            fd, tmp = tempfile.mkstemp(suffix=".parquet", dir=self._depth_dir)
            os.close(fd)
            try:
                combined.to_parquet(tmp, compression="snappy", index=False)
                os.replace(tmp, path)
            except Exception:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            logger.debug(
                "DepthHFRecorder: %d snapshots en %s", len(combined), date_str
            )

    # ── Control (start / stop / shutdown) ─────────────────────────────────

    async def start(self) -> bool:
        """Inicia grabación. Retorna False si ya estaba activo o marker ocupado.

        Acquires an atomic single-writer marker via os.O_CREAT|O_EXCL in
        depth_snapshots/.writer_lock.  If the marker already exists and the
        holder PID is alive, the start is rejected — only one DepthHFRecorder
        may write to the output directory at a time.
        """
        import json as _json

        if self._running:
            return False

        # Ensure the output directory exists before trying to create the marker
        os.makedirs(self._depth_dir, exist_ok=True)

        # ── Acquire writer marker ──────────────────────────────────────────
        marker_path = self._writer_marker_path
        try:
            self._create_writer_marker(marker_path, _json)
        except FileExistsError:
            # Marker exists — check if holder is still alive
            raw_marker_text: str | None = None
            try:
                with open(marker_path, encoding="utf-8") as mf:
                    raw_marker_text = mf.read()
                raw_existing = _json.loads(raw_marker_text)
                existing, holder_pid = self._normalize_writer_marker_metadata(raw_existing)
                if (
                    holder_pid is not None
                    and holder_pid == os.getpid()
                    and self._writer_marker_owned
                    and (existing or {}).get("nonce") == self._writer_marker_nonce
                ):
                    # W7: marker residual con NUESTRO PID que ESTA instancia
                    # adquirió y cuyo stop() no pudo liberar. Sondear el PID
                    # propio daría True para siempre ⇒ stalemate de por vida
                    # del proceso. self._running ya es False acá (guard al
                    # inicio) ⇒ residuo propio: re-adquirir. W1 (JD r2): el
                    # flag _writer_marker_owned solo no alcanza (puede quedar
                    # stale si un release early-returneó) — el nonce por
                    # instancia debe TAMBIÉN matchear para no robarle el
                    # marker a una instancia hermana del mismo proceso.
                    # Marker viejo sin nonce ⇒ nunca residuo propio (fail-
                    # closed vía la rama de la sonda de abajo).
                    logger.warning(
                        "DepthHFRecorder: writer marker residual del PID propio %d "
                        "(stop() previo no lo liberó) — re-adquiriendo",
                        holder_pid,
                    )
                    if not self._replace_stale_writer_marker(
                        marker_path, _json, expected_raw=raw_marker_text
                    ):
                        self._last_start_error = self._reclaim_failure_start_error(
                            "marker_changed_during_reclaim", marker_path,
                            holder_pid=holder_pid,
                        )
                        logger.error(
                            "DepthHFRecorder: writer marker %s cambió durante la "
                            "re-adquisición del residuo propio. start() rechazado.",
                            marker_path,
                        )
                        return False
                elif holder_pid is not None:
                    # Sonda tri-estado compartida (True/False/None), corrida
                    # off-loop — la versión inline (tasklist bloqueante en el
                    # event loop, except ⇒ "muerto") era el bug B1/B2 del 8h
                    # report. NOTA: scripts/supervisor.py mantiene su propia
                    # copia (_pid_liveness) por ser script standalone sin
                    # backend.* en sys.path — cambios de semántica van en ambos.
                    pid_alive = await pid_liveness_async(holder_pid)

                    if pid_alive is None:
                        # FAIL-CLOSED: liveness indeterminada ⇒ tratar el marker
                        # como ocupado. NUNCA robar un marker que no se probó
                        # huérfano (dos writers = parquet irrecuperable). El
                        # supervisor reintenta /start 3x cada 5s, así que un
                        # glitch transitorio de la sonda solo demora el arranque.
                        # W3: el detalle de la causa (excepción/rc/stdout vacío)
                        # lo loguea process_liveness a WARNING; acá va el
                        # contexto accionable + el remedio manual.
                        self._last_start_error = {
                            "reason": "holder_liveness_indeterminate",
                            "marker_path": marker_path,
                            "holder_pid": holder_pid,
                            "holder_started_at": (existing or {}).get("started_at"),
                            "remedy": "python scripts/supervisor.py clear-hf-marker [--force]",
                        }
                        logger.error(
                            "DepthHFRecorder: liveness del PID holder %d INDETERMINADA — "
                            "fail-closed: se preserva el marker %s (started_at=%s) y se "
                            "rechaza start(). Causa concreta de la sonda: ver WARNING "
                            "previo de process_liveness. Si persiste (tasklist roto, PID "
                            "absurdo, PID reciclado), verificá a mano que no haya writer "
                            "y usá `python scripts/supervisor.py clear-hf-marker --force`.",
                            holder_pid, marker_path,
                            (existing or {}).get("started_at", "desconocido"),
                        )
                        return False

                    if pid_alive:
                        self._last_start_error = {
                            "reason": "holder_alive",
                            "marker_path": marker_path,
                            "holder_pid": holder_pid,
                            "holder_started_at": (existing or {}).get("started_at"),
                        }
                        logger.error(
                            "DepthHFRecorder: writer marker %s ocupado por PID %d (vivo desde %s). "
                            "Otra instancia del recorder ya está grabando. start() rechazado. "
                            "Ojo PID reuse: si ese PID es de OTRO proceso no-writer (el SO lo "
                            "recicló), verificá a mano y usá clear-hf-marker --force.",
                            marker_path, holder_pid, (existing or {}).get("started_at", "desconocido"),
                        )
                        return False
                    else:
                        logger.warning(
                            "DepthHFRecorder: writer marker stale (PID %d muerto) — "
                            "removiendo y adquiriendo nuevo",
                            holder_pid,
                        )
                        if not self._replace_stale_writer_marker(
                            marker_path, _json, expected_raw=raw_marker_text
                        ):
                            self._last_start_error = self._reclaim_failure_start_error(
                                "marker_reacquired_by_other_process", marker_path,
                                holder_pid=holder_pid,
                            )
                            logger.error(
                                "DepthHFRecorder: writer marker re-adquirido por otro proceso "
                                "tras limpiar marker stale. start() rechazado."
                            )
                            return False
                else:
                    if self._marker_is_fresh(marker_path):
                        logger.warning(
                            "DepthHFRecorder: writer marker parcial/corrupto pero fresco — "
                            "preservando y rechazando start() para no interferir con un writer activo"
                        )
                        self._last_start_error = {
                            "reason": "marker_corrupt_but_fresh",
                            "marker_path": marker_path,
                        }
                        return False
                    logger.warning("DepthHFRecorder: writer marker corrupto (sin PID) — removiendo")
                    if not self._replace_stale_writer_marker(
                        marker_path, _json, expected_raw=raw_marker_text
                    ):
                        self._last_start_error = self._reclaim_failure_start_error(
                            "marker_reacquired_by_other_process", marker_path,
                        )
                        logger.error(
                            "DepthHFRecorder: writer marker re-adquirido por otro proceso "
                            "tras limpiar marker corrupto. start() rechazado."
                        )
                        return False
            except (OSError, ValueError, KeyError):
                if self._marker_is_fresh(marker_path):
                    logger.warning(
                        "DepthHFRecorder: writer marker parcial/corrupto pero fresco — "
                        "preservando y rechazando start() para no interferir con un writer activo"
                    )
                    self._last_start_error = {
                        "reason": "marker_corrupt_but_fresh",
                        "marker_path": marker_path,
                    }
                    return False
                logger.warning("DepthHFRecorder: writer marker corrupto — removiendo")
                if not self._replace_stale_writer_marker(
                    marker_path, _json, expected_raw=raw_marker_text
                ):
                    self._last_start_error = self._reclaim_failure_start_error(
                        "marker_reacquired_by_other_process", marker_path,
                    )
                    logger.error(
                        "DepthHFRecorder: writer marker re-adquirido por otro proceso "
                        "tras limpiar marker corrupto. start() rechazado."
                    )
                    return False

        self._last_start_error = None
        self._writer_marker_owned = True
        logger.info(
            "DepthHFRecorder: writer marker adquirido (PID %d)",
            os.getpid(),
        )

        # ── Log recovery sidecars (never auto-merge) ───────────────────────
        self._log_recovery_sidecars()

        self._running = True
        self._recording_since = datetime.now(timezone.utc)
        self._session_snapshots = 0
        logger.info(
            "DepthHFRecorder iniciado — 1 snapshot/s → %s",
            self._depth_dir,
        )
        return True

    async def stop(self) -> dict:
        """Detiene grabación, flush del buffer, libera writer marker. Retorna resumen de sesión."""
        if not self._running and not self._stop_failure:
            return {"status": "already_stopped"}
        self._running = False

        # IMPORTANTE: no cancelar flushes en vuelo.  Si el task ya entró a
        # run_in_executor(), cancelar el Task NO detiene el thread pool write y
        # libera el lock demasiado pronto, habilitando un segundo read-modify-
        # write concurrente sobre el mismo Parquet diario.  Primero esperamos a
        # que terminen, recién después hacemos el flush final del buffer.
        await self._drain_flush_tasks()
        self._flush_task = None
        self._periodic_flush_task = None

        try:
            await self._flush_async(raise_on_error=True)
        except Exception as exc:
            pending_buffer_count = len(self._buffer)
            self._stop_failure = {
                "status": "stop_failed",
                "reason": "final_flush_failed",
                "error": str(exc),
                "buffered_snapshots": pending_buffer_count,
                "dirty_buffer": pending_buffer_count > 0,
                "pending_buffer_count": pending_buffer_count,
                "writer_lock_released": False,
            }
            logger.error(
                "DepthHFRecorder stop falló: el flush final no persistió %d snapshots pendientes: %s",
                pending_buffer_count,
                exc,
            )
            return dict(self._stop_failure)
        duration_min = 0.0
        if self._recording_since:
            duration_min = (datetime.now(timezone.utc) - self._recording_since).total_seconds() / 60
        info = self.get_data_info()

        # ── Release writer marker ──────────────────────────────────────────
        self._release_writer_marker()
        self._stop_failure = None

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

    def _release_writer_marker(self) -> None:
        """Libera el writer marker en un stop ordenado.

        W1 (JD r2): TODO path que determine que el marker en disco ya no es
        verificablemente nuestro limpia ``_writer_marker_owned`` — dejarlo en
        True autorizaría un futuro reclaim "residuo propio" equivocado (robo
        del marker de una hermana con el mismo PID). Solo el path de
        excepción (disco ilegible) lo deja intacto: no se pudo verificar
        nada, y el nonce gatea cualquier reclaim posterior igual.
        """
        marker_path = self._writer_marker_path
        if not os.path.exists(marker_path):
            self._writer_marker_owned = False
            return
        try:
            with open(marker_path, encoding="utf-8") as fh:
                raw_marker_data = json.load(fh)
            marker_data, marker_pid = self._normalize_writer_marker_metadata(raw_marker_data)
            if marker_pid is None:
                self._writer_marker_owned = False
                logger.warning(
                    "DepthHFRecorder: writer marker preservado — metadata inválida o PID no entero"
                )
                return
            if marker_pid != os.getpid():
                self._writer_marker_owned = False
                logger.warning(
                    "DepthHFRecorder: writer marker preservado — pertenece al PID %d, no al actual %d",
                    marker_pid,
                    os.getpid(),
                )
                return
            if (marker_data or {}).get("nonce") != self._writer_marker_nonce:
                # W1: mismo PID pero nonce de OTRA instancia de este proceso
                # (o marker de formato viejo) — no es nuestro; preservarlo.
                self._writer_marker_owned = False
                logger.warning(
                    "DepthHFRecorder: writer marker preservado — mismo PID pero "
                    "nonce de otra instancia (no es nuestro marker)"
                )
                return
            os.remove(marker_path)
            self._writer_marker_owned = False
            logger.debug("DepthHFRecorder: writer marker liberado")
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            logger.warning(
                "DepthHFRecorder: no se pudo verificar/liberar writer marker — %s",
                exc,
            )

    def _marker_is_fresh(self, marker_path: str) -> bool:
        """True when a partial/corrupt marker may still be mid-write by a live owner."""
        try:
            age_s = max(0.0, time.time() - os.path.getmtime(marker_path))
        except OSError:
            return False
        return age_s < WRITER_MARKER_CORRUPT_GRACE_S

    async def _drain_flush_tasks(self) -> None:
        """Wait for any in-flight flush task before issuing another flush."""
        current = asyncio.current_task()
        for task in (self._flush_task, self._periodic_flush_task):
            if task is None or task.done() or task is current:
                continue
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning("DepthHFRecorder: flush task falló durante el drenaje — %s", exc)

        if self._inflight_executor_futures:
            pending = tuple(self._inflight_executor_futures)
            await asyncio.gather(*(asyncio.shield(future) for future in pending), return_exceptions=True)

    async def shutdown(self) -> None:
        """Flush de seguridad al cerrar el backend."""
        if self._running or self._stop_failure:
            # stop() ya drena tasks en vuelo y hace flush final
            result = await self.stop()
            if result.get("status") == "stop_failed":
                raise RuntimeError(f"DepthHFRecorder shutdown failed: {result}")
        else:
            # Ya detenido: primero drenar cualquier flush residual, luego buffer.
            await self._drain_flush_tasks()
            self._flush_task = None
            self._periodic_flush_task = None
            if self._buffer:
                logger.info("DepthHFRecorder shutdown: flushing %d registros pendientes", len(self._buffer))
                await self._flush_async(raise_on_error=True)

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
            if not self._is_canonical_day_parquet(fname):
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
        """Estado completo: sesión actual + datos acumulados en disco + writer lock + sidecars."""
        duration_min = 0.0
        if self._running and self._recording_since:
            duration_min = (datetime.now(timezone.utc) - self._recording_since).total_seconds() / 60

        info = self.get_data_info()

        # ── Writer lock ────────────────────────────────────────────────────
        writer_lock = os.path.exists(self._writer_marker_path)
        pending_buffer_count = len(self._buffer)
        stop_failed = self._stop_failure is not None
        status = "running" if self._running else ("stop_failed" if stop_failed else "stopped")

        # ── Recovery sidecars (never auto-merged) ──────────────────────────
        recovery_sidecars: list[dict] = []
        if os.path.isdir(self._depth_dir):
            for fname in sorted(os.listdir(self._depth_dir)):
                if "recovery_" not in fname or not fname.endswith(".parquet"):
                    continue
                fpath = os.path.join(self._depth_dir, fname)
                fsize = os.path.getsize(fpath)
                try:
                    df = pd.read_parquet(fpath, columns=["timestamp"])
                    n_rows = len(df)
                except Exception:
                    n_rows = 0
                recovery_sidecars.append({
                    "path": fname,
                    "size_mb": round(fsize / 1024 / 1024, 2),
                    "rows": n_rows,
                })

        return {
            "status": status,
            "running": self._running,
            "stop_failed": stop_failed,
            "stop_failure_reason": (self._stop_failure or {}).get("reason"),
            "stop_failure_error": (self._stop_failure or {}).get("error"),
            "recording_since": (
                self._recording_since.isoformat() if (self._running and self._recording_since) else None
            ),
            "current_session_snapshots": self._session_snapshots if self._running else 0,
            "current_session_duration_minutes": round(duration_min, 1),
            "writer_lock": writer_lock,
            # W3: motivo del último start() rechazado — un outage por
            # fail-closed no puede parecer salud verde en supervisor/API.
            "last_start_error": self._last_start_error,
            "dirty_buffer": pending_buffer_count > 0,
            "pending_buffer_count": pending_buffer_count,
            "recovery_sidecars_count": len(recovery_sidecars),
            "recovery_sidecars": recovery_sidecars,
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
                if not self._is_canonical_day_parquet(fname):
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

    @property
    def _writer_marker_path(self) -> str:
        """Path to the atomic single-writer marker in depth_snapshots/."""
        return os.path.join(self._depth_dir, ".writer_lock")

    def _log_recovery_sidecars(self) -> None:
        """Log existing recovery sidecar files on session start.  NEVER auto-merge.

        Sidecars are created when _write_parquet encounters a corrupt existing
        Parquet and writes new data to a .recovery_*.parquet instead of
        overwriting.  The operator must review and manually resolve them.
        """
        if not os.path.isdir(self._depth_dir):
            return
        sidecars_found = 0
        for fname in sorted(os.listdir(self._depth_dir)):
            if "recovery_" not in fname or not fname.endswith(".parquet"):
                continue
            fpath = os.path.join(self._depth_dir, fname)
            fsize = os.path.getsize(fpath)
            try:
                df = pd.read_parquet(fpath, columns=["timestamp"])
                n_rows = len(df)
            except Exception:
                n_rows = 0
            logger.warning(
                "DepthHFRecorder: recovery sidecar encontrado — %s (%.1f MB, %d filas). "
                "Revisar y eliminar manualmente. NO se auto-mergea.",
                fname, fsize / 1024 / 1024, n_rows,
            )
            sidecars_found += 1
        if sidecars_found:
            logger.warning(
                "DepthHFRecorder: %d recovery sidecar(s) pendientes de revisión manual",
                sidecars_found,
            )

    @staticmethod
    def _is_canonical_day_parquet(fname: str) -> bool:
        """Return True only for canonical YYYY-MM-DD.parquet day files."""
        return fname.endswith(".parquet") and ".recovery_" not in fname
