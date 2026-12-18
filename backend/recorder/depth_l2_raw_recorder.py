"""DepthL2RawRecorder — Graba diffs L2 crudos (U/u/pu reales) + checkpoints periódicos.

Captura DOS streams separados, en formato Parquet nested list-columns
(formato validado empíricamente — ver Engram #2330, no re-validar).
Layout: un shard NUEVO por flush dentro de un directorio por día (append-only,
sin read-modify-write — ver `_write_rows_by_date`):

    data/{symbol}/depth_l2_raw/diff/YYYY-MM-DD/{first_ts}-{last_ts}.{ns}.parquet
    data/{symbol}/depth_l2_raw/checkpoint/YYYY-MM-DD/{first_ts}-{last_ts}.{ns}.parquet

(Los archivos planos legacy `YYYY-MM-DD.parquet` pre-shard siguen siendo
leídos por el reconstructor y purgados por el size-cap hasta que expiren —
sin migración.)

- diff/: un row por mensaje @depth@100ms APLICADO, con los IDs de secuencia
  Binance reales (U/u/pu) preservados tal cual llegan — NO sintetizados.
- checkpoint/: un row por snapshot completo del book (copy_book_raw()),
  a cadencia configurable, para poder reconstruir el book sin reproducir
  toda la sesión desde el inicio.

Diff + checkpoints permiten reconstruir el estado del book en cualquier
punto de la sesión (checkpoint más cercano + diffs subsiguientes aplicados).

NO reemplaza a DepthHFRecorder (agregado $100, 1 snapshot/s) ni a
DepthRecorder (30s/SQLite) — coexiste en directorio propio, con su propio
`.writer_lock`, sin tocar ninguno de los dos.

Queue-position (por-orden) está fuera de alcance: este recorder NO modela
ni persiste identificadores de orden individuales.

NO se inicia automáticamente con el backend. Requiere start() explícito
(via API o CLI) — ver Task 3 / control surface.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import stat
import tempfile
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from backend.utils.process_liveness import pid_liveness_async
from backend.utils.reclaim_lock import reclaim_lock, reclaim_lock_path

logger = logging.getLogger(__name__)

# Leading YYYY-MM-DD of a day-stamped parquet: matches BOTH the canonical
# `<date>.parquet` and recovery sidecars `<date>.recovery_<ns>.parquet`, but NOT
# atomic-write temp files `tmpXXXX.parquet` (which have no date prefix and would
# otherwise sort as the newest days and displace the size-cap protection floor).
_DAY_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.")
# Shard-layout day directory: `diff/YYYY-MM-DD/` or `checkpoint/YYYY-MM-DD/`
# holding one `{first_ts:013d}-{last_ts:013d}.{time_ns}.parquet` per flush.
# Legacy flat `YYYY-MM-DD.parquet` day files keep being read/counted/purged
# until they age out — no migration. W1: los sidecars `.recovery_*.parquet` NO
# los lee el reconstructor; el size-cap los cuenta pero JAMÁS los borra
# (pendientes de revisión manual del operador).
_DAY_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

DIFF_COLS = ["timestamp", "U", "u", "pu", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys"]
# G6: last_u = final_update_id (u) del ULTIMO diff aplicado antes de capturar
# este snapshot — sin esto, la reconstrucción no puede distinguir diffs
# same-ms ya plegados en el checkpoint de los que todavía hay que aplicar.
CHECKPOINT_COLS = ["timestamp", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys", "last_u"]
_LIST_COLS = ["bid_prices", "bid_qtys", "ask_prices", "ask_qtys"]
WRITER_MARKER_CORRUPT_GRACE_S = 5.0
PERIODIC_FLUSH_INTERVAL_S = 300  # 5 minutos — housekeeping, no decisión de indicadores

# C4: cap DURO de los buffers en memoria, distinto del `buffer_size` que
# dispara el flush por tamaño. Si la persistencia se cuelga (executor
# atascado, disco lleno) el buffer NO debe crecer sin límite — al llegar al
# cap se descartan las filas más viejas (drop oldest) con un warning
# rate-limited, nunca en silencio.
BUFFER_HARD_CAP_MULTIPLIER = 10
MIN_BUFFER_HARD_CAP = 20_000
BUFFER_DROP_LOG_INTERVAL_S = 5.0

# ── Size-cap purge (fixed disk budget) ───────────────────────────────────────
# Housekeeping: keep the total on-disk footprint (diff/ + checkpoint/) under a
# byte budget by dropping the OLDEST day-files first. Enforced from the periodic
# flush timer, throttled to SIZE_CAP_CHECK_INTERVAL_S. Preferred over date-based
# retention for a fixed disk budget: self-adjusts to volatile days (the diff file
# spikes) instead of guessing GB/day. The date-based delete_before() path stays
# for manual/ad-hoc cleans; retention_days is no longer the automatic mechanism.
DEFAULT_SIZE_CAP_GB = 90.0          # below a ~100GB budget → headroom for the live day
SIZE_CAP_CHECK_INTERVAL_S = 3600    # enforce at most hourly (cheap dir scan)
SIZE_CAP_MIN_KEEP_DAYS = 2          # never delete the 2 newest days (incl. the live one)
SIZE_CAP_TASK_TIMEOUT_S = 120       # bound the executor scan so a hung disk can't stall the timer
# W3: un `tmp*.parquet` huérfano (crash entre mkstemp y os.replace) dentro de
# un day-dir no se cuenta ni se borra por diseño — pero sin sweep bloquea el
# rmdir del día para siempre y acumula residuo fuera del presupuesto. El
# size-cap barre los tmp con mtime más viejo que esto (un write en vuelo dura
# segundos; 1 día de margen jamás toca un write vivo).
STALE_TMP_MAX_AGE_S = 86400


def _is_real_dir(path: str) -> bool:
    """True solo si `path` es un directorio REAL (ni symlink ni junction).

    W11: los paths DESTRUCTIVOS (size-cap / delete_before) no deben descender
    en un day-dir symlinkeado — el os.remove borraría el contenido del TARGET.

    F3 (JD r2): `os.path.isjunction` existe recién en 3.12 y el piso declarado
    del proyecto es 3.11, donde `os.path.islink()` da False para una junction
    (que es exactamente lo que un operador SIN elevación puede crear: `mklink
    /J` no pide admin). En Windows <3.12 se detecta el reparse point vía
    `st_file_attributes`. Fail-closed: si no puede determinarse, se trata la
    entrada como insegura (jamás borrar).

    JD r3: el gate del fallback es `os.stat_result.st_file_attributes` (solo
    existe en Windows), NO `stat.FILE_ATTRIBUTE_REPARSE_POINT` — esa constante
    la define `Lib/stat.py` en Python puro y está presente en TODAS las
    plataformas. Usarla como gate hacía que en POSIX+3.11 el `os.stat()` tirara
    AttributeError, el fail-closed devolviera False para CUALQUIER directorio
    real, y el size-cap dejara de purgar para siempre (disco lleno, en silencio).
    En POSIX no existen las junctions: `islink()` de arriba ya alcanza.
    """
    if not os.path.isdir(path) or os.path.islink(path):
        return False
    isjunction = getattr(os.path, "isjunction", None)  # Python 3.12+
    if isjunction is not None:
        try:
            return not isjunction(path)
        except OSError:
            return False  # fail-closed: indeterminable → no borrar
    if hasattr(os.stat_result, "st_file_attributes"):  # Windows <3.12
        try:
            attrs = os.stat(path, follow_symlinks=False).st_file_attributes
        except (OSError, AttributeError):
            return False  # fail-closed: indeterminable → no borrar
        if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
    return True


class _PartialFlushError(Exception):
    """W5: falla PARCIAL de un flush sharded — algunas fechas commitearon.

    Transporta SOLO las filas/entradas de las fechas fallidas para que
    `_flush_async()` re-encole exactamente eso (no el batch entero, que
    incluiría fechas ya persistidas y las duplicaría/reintentaría por siempre).
    """

    def __init__(self, failed_diff_rows: list[dict], failed_ckpt_entries: list[dict],
                 causes: list[Exception]) -> None:
        self.failed_diff_rows = failed_diff_rows
        self.failed_ckpt_entries = failed_ckpt_entries
        self.causes = causes
        summary = "; ".join(f"{type(c).__name__}: {c}" for c in causes[:3])
        super().__init__(
            f"flush parcial: {len(failed_diff_rows)} diffs / "
            f"{len(failed_ckpt_entries)} checkpoints sin persistir ({summary})"
        )


class DepthL2RawRecorder:
    """Graba diffs L2 crudos (con U/u/pu reales) + checkpoints periódicos del book.

    Formato de salida: Parquet snappy, nested list-columns, un shard por flush
    dentro de un directorio por día (ver `_write_rows_by_date`):
        data/{symbol}/depth_l2_raw/diff/YYYY-MM-DD/{first_ts}-{last_ts}.{ns}.parquet
        data/{symbol}/depth_l2_raw/checkpoint/YYYY-MM-DD/{first_ts}-{last_ts}.{ns}.parquet

    NO se inicia automáticamente con el backend.
    Requiere llamada explícita a start() (via API o CLI, ver Task 3).

    `checkpoint_interval_s` default = 5.0: el checkpoint es solo una SEMILLA para
    que el reconstructor no replaye el día entero — no aporta señal. Los diffs
    @depth@100ms llevan el order flow y NO dependen de esta cadencia: el book se
    reconstruye a 100ms tenga el checkpoint 1s o 5s. Bajar la cadencia recorta el
    piso de disco (el checkpoint domina el footprint) sin perder fidelidad; el
    único costo es que la ventana de libro no-confiable tras un gap de secuencia
    crece a ≤ checkpoint_interval_s (≪ CHECKPOINT_LOOKBACK_MS del reconstructor).
    Override por env de proceso: DEPTH_L2_RAW_CHECKPOINT_INTERVAL_S (ver
    backend/api/routes.py; NO se lee del .env). Detalle en docs/DEPTH_AND_SUPERVISOR.md.

    Uso:
        recorder = DepthL2RawRecorder()
        # Desde API/CLI: await recorder.start() / await recorder.stop()
        # En el hot path (backend/main.py):
        #   checkpoint_due = recorder.checkpoint_due(depth["timestamp"])
        #   snapshot = dom.copy_book_raw() if checkpoint_due else None
        #   recorder.on_depth(depth, snapshot)   # O(1) estricto -- el sort
        #                                         # del book (O(n log n)) se
        #                                         # difiere al flush/executor
        #                                         # (ver docstring de on_depth)
        # En shutdown: await recorder.shutdown()  # flush si hay datos
    """

    def __init__(
        self,
        data_dir: str = "data",
        symbol: str = "btcusdt",
        checkpoint_interval_s: float = 5.0,  # semilla, no señal — ver docstring
        retention_days: int = 7,
        level_cap: int = 0,
        max_gb: float = DEFAULT_SIZE_CAP_GB,  # disk budget; <=0 disables the purge
        buffer_size: int = 2000,
        fmt: str = "nested",
    ) -> None:
        if fmt != "nested":
            raise ValueError(f"DepthL2RawRecorder: formato no soportado '{fmt}' (solo 'nested')")
        self._data_dir = data_dir
        self._symbol = symbol.lower()
        self._checkpoint_interval_s = checkpoint_interval_s
        self._retention_days = retention_days
        self._level_cap = level_cap
        self._max_gb = max_gb
        self._buffer_size = buffer_size
        self._fmt = fmt

        # Size-cap purge bookkeeping (throttle + last-run observability + mutex).
        self._last_size_cap_check_s: float = 0.0
        self._last_size_cap_at: str | None = None
        self._last_size_cap_result: dict | None = None
        self._last_size_cap_error: str | None = None
        self._last_total_gb: float | None = None  # last measured on-disk total (GB)
        self._last_size_bucket: int = -1          # for 10-GB milestone logging
        # Serializes destructive purge runs (periodic timer vs manual endpoint vs
        # two manual calls) so overlapping runs can't over-purge from stale totals.
        self._size_cap_lock = threading.Lock()

        # C4: deque con maxlen = hard cap (>= buffer_size, ver constantes de
        # módulo) — bounded, drop-oldest O(1) si la persistencia no puede
        # seguir el ritmo. `buffer_size` sigue siendo el umbral que dispara
        # el flush por tamaño; el hard cap es una red de seguridad aparte.
        self._buffer_hard_cap: int = max(int(buffer_size * BUFFER_HARD_CAP_MULTIPLIER), MIN_BUFFER_HARD_CAP)
        self._diff_buffer: deque[dict] = deque(maxlen=self._buffer_hard_cap)
        self._checkpoint_buffer: deque[dict] = deque(maxlen=self._buffer_hard_cap)
        self._dropped_diff_count: int = 0
        self._dropped_checkpoint_count: int = 0
        self._last_buffer_drop_log_s: float = 0.0
        self._hard_cap_breach_logged: bool = False
        self._last_checkpoint_ts_ms: int | None = None

        self._running: bool = False
        self._recording_since: datetime | None = None
        self._session_diffs: int = 0
        self._session_checkpoints: int = 0

        self._flush_task: asyncio.Task | None = None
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
        # W1 (JD r2): nonce por INSTANCIA en el marker JSON — el reclaim de
        # "residuo propio" exige nonce match además del par (PID, flag). Ver
        # justificación completa en DepthHFRecorder.__init__. Markers del
        # código anterior (sin nonce) nunca califican ⇒ fail-closed.
        self._writer_marker_nonce: str = uuid.uuid4().hex

        # R4-4: compartida A PROPÓSITO entre el trigger oportunista de
        # on_depth() y el timer backstop de `_periodic_flush_timer()` (G5) --
        # ambos disparadores leen/escriben esta MISMA variable para
        # suprimirse entre sí (si uno flushea, el otro no re-dispara antes
        # del próximo intervalo). Darle al timer su propia variable
        # reintroduciría double-flush entre ambos triggers.
        self._last_periodic_flush_s: int = 0
        self._periodic_flush_task: asyncio.Task | None = None

        # G5 (timer-driven periodic flush, independiente de on_depth()):
        # ver docstring de _periodic_flush_timer().
        self._periodic_timer_task: asyncio.Task | None = None
        # G5 hang fix: señal explícita para despertar al timer YA, en vez de
        # depender de `task.cancel()` solo -- si el cancel llega mientras el
        # timer está a mitad de un flush (adentro del shield-retry de
        # `_run_write_parquet_in_executor()`, que protege el flush FINAL
        # explícito de stop() de un cancel externo), la CancelledError queda
        # swallowed y el timer vuelve a su loop sin haber sido cancelado. Sin
        # este event, el loop reentraba en un `asyncio.sleep(
        # PERIODIC_FLUSH_INTERVAL_S)` fresco (hasta 5 min) antes de volver a
        # chequear `_running` -- `stop()` quedaba colgado esperando la task.
        # Con el event, el próximo wakeup (aunque no haya sido por cancel)
        # ve el event ya seteado y retorna de inmediato.
        self._periodic_timer_stop_event: asyncio.Event = asyncio.Event()

        # G2 (C1 tap observability): el tap aislado en backend/main.py solo
        # logueaba rate-limited — un tap permanentemente roto seguía viendo
        # get_status() "sano" (running=True, dropped=0). El caller reporta
        # cada excepción del tap acá para que sea observable sin parsear logs.
        self._tap_error_count: int = 0
        self._last_tap_error: str | None = None

    @property
    def is_running(self) -> bool:
        """True mientras el recorder está activo (entre start() y stop()).

        Gate público de solo lectura para que el caller (backend/main.py)
        pueda decidir si el tap del hot path debe correr — incluye el costo
        de checkpoint_due()/copy_book_raw() que solo tiene sentido
        cuando el recorder está efectivamente grabando.
        """
        return self._running

    # ── Gate de checkpoint (sim-time / event-time, NO wall-clock) ──────────

    def checkpoint_due(self, event_timestamp_ms: int) -> bool:
        """O(1): decide si el próximo on_depth debe llevar snapshot de checkpoint.

        Usa el timestamp del EVENTO (mensaje @depth@100ms de Binance), no
        wall-clock — determinístico en backtest/replay, idéntico en live
        porque el timestamp del evento avanza con cada mensaje (regla de
        fidelity de CLAUDE.md: sim-time / trade-clock semantics).
        """
        ts = int(event_timestamp_ms or 0)
        if self._last_checkpoint_ts_ms is None:
            return True
        interval_ms = int(self._checkpoint_interval_s * 1000)
        return (ts - self._last_checkpoint_ts_ms) >= interval_ms

    # ── Callback del stream (HOT PATH — debe ser O(1), sin I/O) ────────────

    def on_depth(
        self, diff_message: dict[str, Any], book_snapshot: dict | None = None,
        *, aligned: bool = False, seed: bool = False,
    ) -> None:
        """Llamar desde el handler depth de main.py por cada diff APLICADO.

        `diff_message`: dict ya parseado/aplicado (parse_depth), con
        timestamp, first_update_id (U), final_update_id (u),
        prev_final_update_id (pu), bids, asks — IDs reales, no sintetizados.

        `book_snapshot`: solo cuando `checkpoint_due()` dio True (el caller
        decide y arma el snapshot solo en ese caso). B4: llega en forma CRUDA
        (`DOMProcessor.copy_book_raw()`, dicts {price: qty} congelados,
        copiados SÍNCRONOS en el loop justo después de aplicar el diff — el
        acople con `last_u` se preserva). En el carril alineado se preserva la
        precisión de los diffs; el redondeo legacy vive en `_checkpoint_row()`.
        `seed` guarda solo el checkpoint post-puente (sin diff duplicado ni
        predecesor sintético).

        Estrictamente O(1): solo appends a deques acotados en memoria (C4:
        `deque(maxlen=...)` — drop-oldest O(1) si el hard cap se alcanza,
        nunca shift/realloc). Ningún I/O, ningún acceso a disco, ningún
        trabajo de pandas/parquet en esta llamada.

        G1 fix: cuando `book_snapshot` no es None, esta llamada YA NO ordena
        el book (eso era O(n log n) sobre n = niveles del book, corriendo
        inline en el hot path). Se encola el snapshot CRUDO (sin ordenar) —
        el sort real (`_checkpoint_row()`) se difiere a
        `_materialize_and_write_parquet()`, que corre exclusivamente dentro
        del executor thread del flush. on_depth() queda O(1) estricto
        independientemente del tamaño del book o de la cadencia de
        checkpoints.
        """
        if not self._running:
            return

        if seed:
            if book_snapshot is None:
                raise ValueError("un segmento L2 requiere checkpoint inicial")
            # El puente ya está plegado en el checkpoint. Publicarlo como diff
            # podría conectar dos segmentos que no comparten la misma semilla.
        else:
            self._append_bounded(self._diff_buffer, self._diff_row(diff_message), "diff")
            self._session_diffs += 1

        if book_snapshot is not None:
            ts = int(diff_message.get("timestamp", 0) or 0)
            self._last_checkpoint_ts_ms = ts
            last_u = int(diff_message.get("final_update_id", 0) or 0)
            pending_entry = {"snapshot": book_snapshot, "timestamp": ts, "last_u": last_u}
            if aligned:
                pending_entry["exact"] = True
            self._append_bounded(self._checkpoint_buffer, pending_entry, "checkpoint")
            self._session_checkpoints += 1

        if len(self._diff_buffer) >= self._buffer_size or len(self._checkpoint_buffer) >= self._buffer_size:
            if self._flush_task is None or self._flush_task.done():
                self._flush_task = asyncio.create_task(
                    self._flush_async(), name="depth-l2-raw-flush"
                )

        # Flush periódico: red de seguridad ante crash, independiente del
        # tamaño del buffer. Portado de DepthHFRecorder.on_depth() — mismo
        # patrón: housekeeping (no decisión de indicadores), por eso wall-
        # clock acá es aceptable (ver fidelity carve-out de CLAUDE.md).
        # Usa _periodic_flush_task (separado de _flush_task por buffer lleno)
        # para que no compitan por la misma variable de task.
        #
        # Redundancia deliberada con el timer de `_periodic_flush_timer()`
        # (G5, ver su docstring): este bloque solo dispara si on_depth()
        # sigue siendo invocado; el timer G5 es el backstop que cubre el
        # caso en que el stream se cuelga y on_depth() deja de correr. Se
        # mantienen los DOS triggers (no se consolida en uno solo) porque
        # cada uno cubre un modo de falla distinto; ambos comparten
        # `_flush_async()` bajo `_flush_lock`, así que nunca hay dos writes
        # en paralelo ni doble-flush corruption si llegan a solaparse.
        now_s = int(time.time())
        if (now_s - self._last_periodic_flush_s) >= PERIODIC_FLUSH_INTERVAL_S:
            if (self._diff_buffer or self._checkpoint_buffer) and (
                self._periodic_flush_task is None or self._periodic_flush_task.done()
            ):
                # C6 fix: el timestamp de referencia solo avanza si
                # create_task() efectivamente programó el flush. Antes se
                # actualizaba ANTES de intentar el schedule — si create_task
                # fallaba (p.ej. sin event loop corriendo), el próximo intento
                # quedaba silenciosamente pospuesto hasta completar los 5 min
                # siguientes, en vez de reintentar en el próximo tick.
                coro = self._flush_async()
                try:
                    self._periodic_flush_task = asyncio.create_task(
                        coro, name="depth-l2-raw-periodic-flush"
                    )
                except Exception as exc:
                    coro.close()
                    logger.warning(
                        "DepthL2RawRecorder: no se pudo programar el flush periódico (%s) — "
                        "se reintenta en el próximo tick, timestamp NO avanzado", exc,
                    )
                else:
                    self._last_periodic_flush_s = now_s
                    logger.debug(
                        "DepthL2RawRecorder: flush periódico disparado (%d diffs, %d checkpoints en buffer)",
                        len(self._diff_buffer), len(self._checkpoint_buffer),
                    )

    def record_tap_error(self, exc: BaseException) -> None:
        """G2 fix: llamado por el caller (backend/main.py) desde el except
        aislado del tap del recorder, para que la excepción quede
        observable via get_status() — no solo un WARNING rate-limited que
        nadie poll-ea. Un tap permanentemente roto ahora se ve directamente
        en `tap_error_count`/`last_tap_error`."""
        self._tap_error_count += 1
        self._last_tap_error = str(exc)

    def _append_bounded(self, buffer: deque, row: dict, kind: str) -> None:
        """Append O(1) a un deque acotado. Si ya está en el hard cap, el
        próximo append descarta la fila más vieja (deque(maxlen=...) lo hace
        internamente en O(1)) — logueamos ANTES de que ocurra para no perder
        el conteo, con rate-limit para no saturar el log bajo backpressure
        sostenido.

        R2: drop-oldest es la elección deliberada acá (vs. bloquear el hot
        path o crecer sin límite) — pero para un stream de diffs L2 crudos
        cuyo valor es la continuidad ininterrumpida de U/u/pu, perder filas
        en silencio (o solo bajo un WARNING rate-limited que nadie poll-ea)
        es una red de seguridad débil. Persistir un row "gap marker" para
        detección determinística de huecos al reconstruir el book queda
        DIFERIDO — atado a P1.3 (consumo de L2 crudo, todavía no construido)
        y fuera de alcance de este fix (no cambia el schema del parquet)."""
        if len(buffer) >= buffer.maxlen:
            if kind == "diff":
                self._dropped_diff_count += 1
            else:
                self._dropped_checkpoint_count += 1
            if not self._hard_cap_breach_logged:
                self._hard_cap_breach_logged = True
                self._last_buffer_drop_log_s = time.time()
                logger.error(
                    "DepthL2RawRecorder: buffer '%s' alcanzó el hard cap (%d) por primera vez — "
                    "la persistencia no puede seguir el ritmo (executor atascado / disco lleno?), "
                    "descartando filas más viejas (dropped acumulado: diff=%d, checkpoint=%d)",
                    kind, buffer.maxlen, self._dropped_diff_count, self._dropped_checkpoint_count,
                )
            else:
                now_s = time.time()
                if now_s - self._last_buffer_drop_log_s >= BUFFER_DROP_LOG_INTERVAL_S:
                    self._last_buffer_drop_log_s = now_s
                    logger.warning(
                        "DepthL2RawRecorder: buffer '%s' alcanzó el hard cap (%d) — la persistencia "
                        "no puede seguir el ritmo, descartando filas más viejas "
                        "(dropped acumulado: diff=%d, checkpoint=%d)",
                        kind, buffer.maxlen, self._dropped_diff_count, self._dropped_checkpoint_count,
                    )
        buffer.append(row)

    # ── Construcción de rows (llamado solo desde on_depth, sigue siendo O(1)) ──

    @staticmethod
    def _diff_row(diff_message: dict[str, Any]) -> dict:
        bids = diff_message.get("bids") or []
        asks = diff_message.get("asks") or []
        pu_raw = diff_message.get("prev_final_update_id")
        return {
            "timestamp": int(diff_message.get("timestamp", 0) or 0),
            "U": int(diff_message.get("first_update_id", 0) or 0),
            "u": int(diff_message.get("final_update_id", 0) or 0),
            "pu": int(pu_raw) if pu_raw is not None else -1,
            "bid_prices": [float(p) for p, _ in bids],
            "bid_qtys": [float(q) for _, q in bids],
            "ask_prices": [float(p) for p, _ in asks],
            "ask_qtys": [float(q) for _, q in asks],
        }

    def _checkpoint_row(
        self, book_snapshot: dict, event_ts_ms: int, last_u: int = -1, *, exact: bool = False,
    ) -> dict:
        """Construye un row de checkpoint a partir de un book snapshot crudo.

        B4: el tap de main.py ahora entrega la forma CRUDA de
        `DOMProcessor.copy_book_raw()` — `bids`/`asks` como dict
        {price: qty} sin filtrar ni redondear. Acá se aplica el MISMO filtro
        `q > 0` y el MISMO `round(q, 4)` que aplicaba el
        `get_book_snapshot()` legacy (el round se movió acá junto con la
        materialización), así los bytes del parquet quedan idénticos a los
        de antes para callers legacy. Con `exact=True` no se redondea.
        También se acepta la forma lista legacy
        `[[price, qty], ...]` (tests/oráculo de paridad).

        C5 honestidad / G1 fix: NO es O(1) — acá se ordena el book completo:
        O(n log n) sobre n = niveles activos. Antes esto corría INLINE en
        on_depth() (hot path); ahora `_checkpoint_row()` solo se invoca desde
        `_materialize_and_write_parquet()`, dentro del executor thread del
        flush — nunca desde on_depth(). on_depth() solo encola el snapshot
        crudo sin ordenar (ver su docstring).

        `last_u` (G6): final_update_id (u) del último diff aplicado antes de
        capturar este snapshot — permite a la reconstrucción distinguir
        diffs same-ms ya plegados en el checkpoint de los pendientes de
        aplicar. Default -1 quedó reservado para callers legacy/tests que no
        lo proveen explícitamente (nunca es un `u` real de Binance).
        """
        bids_src = book_snapshot.get("bids") or []
        asks_src = book_snapshot.get("asks") or []
        if isinstance(bids_src, dict):
            bids_src = [[p, q if exact else round(q, 4)] for p, q in bids_src.items() if q > 0]
        if isinstance(asks_src, dict):
            asks_src = [[p, q if exact else round(q, 4)] for p, q in asks_src.items() if q > 0]
        bids = sorted(bids_src, key=lambda x: x[0], reverse=True)
        asks = sorted(asks_src, key=lambda x: x[0])
        if self._level_cap > 0:
            bids = bids[: self._level_cap]
            asks = asks[: self._level_cap]
        return {
            "timestamp": event_ts_ms,
            "bid_prices": [float(p) for p, _ in bids],
            "bid_qtys": [float(q) for _, q in bids],
            "ask_prices": [float(p) for p, _ in asks],
            "ask_qtys": [float(q) for _, q in asks],
            "last_u": int(last_u),
        }

    # ── Flush a disco ──────────────────────────────────────────────────────

    async def _flush_async(self, *, raise_on_error: bool = False) -> None:
        """Mueve ambos buffers a disco. Swap-then-write: nunca popleft-by-count.

        Protegido por `_flush_lock`: nunca dos flushes en paralelo sobre los
        mismos Parquet diarios.

        B1 fix: la implementación anterior snapshoteaba el buffer, esperaba
        el write async (`await`), y DESPUÉS descartaba las primeras `n_diff`
        filas del buffer LIVE (`popleft()` en loop) asumiendo que esas
        seguían siendo las filas recién escritas. Pero los buffers son
        `deque(maxlen=hard_cap)` (C4): si durante el `await` llegan
        `on_depth()` concurrentes y el buffer toca el hard cap, el deque
        expulsa en O(1) las filas más viejas — exactamente las que se
        acababan de escribir. El `popleft(n_diff)` post-await entonces
        borraba filas del head ACTUAL del deque, que ya no eran las
        escritas sino filas nuevas sin persistir — pérdida silenciosa bajo
        backpressure sostenido, la condición exacta que el hard cap debía
        sobrevivir.

        Fix: el swap a un buffer nuevo (vacío, mismo maxlen) ocurre de forma
        SÍNCRONA, en el mismo tick que el snapshot — no hay punto de
        `await` entre snapshotear y reemplazar, así que ningún append
        concurrente puede intercalarse. Las filas snapshoteadas quedan en
        variables locales (`diff_buf`/`ckpt_buf`) totalmente aisladas del
        buffer live; los appends que lleguen durante el `await` van al
        buffer NUEVO y nunca compiten por las mismas filas. Si el write
        falla, las filas snapshoteadas se re-encolan al FRENTE del buffer
        live (más viejas primero), preservando drop-oldest bajo el mismo
        hard cap.
        """
        async with self._flush_lock:
            if not self._diff_buffer and not self._checkpoint_buffer:
                return
            diff_buf = list(self._diff_buffer)
            ckpt_buf = list(self._checkpoint_buffer)
            self._diff_buffer = deque(maxlen=self._buffer_hard_cap)
            self._checkpoint_buffer = deque(maxlen=self._buffer_hard_cap)
            try:
                await self._run_write_parquet_in_executor(diff_buf, ckpt_buf)
            except _PartialFlushError as exc:
                # W5: falla PARCIAL — las fechas exitosas ya commitearon su
                # shard; re-encolar SOLO las filas de las fechas fallidas.
                # Re-encolar el batch entero duplicaría las fechas ya
                # persistidas y, con una fecha envenenada, reintentaría el
                # mismo batch para siempre sin drenar nunca.
                self._requeue_after_failed_write(exc.failed_diff_rows, exc.failed_ckpt_entries)
                logger.error(
                    "DepthL2RawRecorder flush parcial: %d diffs / %d checkpoints re-encolados "
                    "(el resto del batch commiteó): %s",
                    len(exc.failed_diff_rows), len(exc.failed_ckpt_entries), exc,
                )
                if raise_on_error:
                    raise
                return
            except Exception as exc:
                # Write falló: las filas swapeadas nunca se persistieron —
                # re-encolarlas al frente de lo que el buffer live haya
                # acumulado durante el intento fallido, respetando el hard
                # cap (drop-oldest sigue siendo las más viejas primero).
                self._requeue_after_failed_write(diff_buf, ckpt_buf)
                logger.error(
                    "DepthL2RawRecorder error en flush (%d diffs, %d checkpoints quedan en buffer): %s",
                    len(self._diff_buffer), len(self._checkpoint_buffer), exc,
                )
                if raise_on_error:
                    raise
                return
            # write-then-discard: las filas snapshoteadas ya salieron del
            # buffer live en el swap de arriba (antes del await) — nada que
            # descartar acá. Lo que se haya acumulado en el buffer NUEVO
            # durante el await nunca formó parte de este write, así que
            # queda intacto para el próximo flush.
            #
            # R4-1: re-armar la alerta ERROR del hard cap una vez que el
            # flush confirma que el buffer volvió a estar por debajo del
            # cap (recuperado del incidente) — sin esto, un SEGUNDO breach
            # independiente tras la recuperación solo loguearía WARNING.
            if (
                self._hard_cap_breach_logged
                and len(self._diff_buffer) < self._diff_buffer.maxlen
                and len(self._checkpoint_buffer) < self._checkpoint_buffer.maxlen
            ):
                self._hard_cap_breach_logged = False

    def _requeue_after_failed_write(self, diff_rows: list[dict], ckpt_rows: list[dict]) -> None:
        """Re-encola filas swapeadas que no se pudieron escribir al frente
        del buffer live (más viejas primero), preservando el hard cap.

        G2 fix: si la reconcatenación excede el hard cap, el `deque(...,
        maxlen=...)` trunca en silencio las filas más viejas del frente —
        antes esa truncación NO incrementaba `_dropped_diff_count`/
        `_dropped_checkpoint_count` ni logueaba, a diferencia del mismo caso
        en `_append_bounded()`. Ahora cuenta y loguea igual que el hot path,
        para que un requeue con overflow sea observable, no una pérdida
        silenciosa."""
        self._diff_buffer = self._requeue_bounded(self._diff_buffer, diff_rows, "diff")
        self._checkpoint_buffer = self._requeue_bounded(self._checkpoint_buffer, ckpt_rows, "checkpoint")

    def _requeue_bounded(self, live_buffer: deque, requeue_rows: list[dict], kind: str) -> deque:
        combined = requeue_rows + list(live_buffer)
        overflow = max(0, len(combined) - self._buffer_hard_cap)
        if overflow:
            if kind == "diff":
                self._dropped_diff_count += overflow
            else:
                self._dropped_checkpoint_count += overflow
            logger.warning(
                "DepthL2RawRecorder: requeue tras write fallido truncó %d fila(s) '%s' por hard cap "
                "(%d) — dropped acumulado: diff=%d, checkpoint=%d",
                overflow, kind, self._buffer_hard_cap, self._dropped_diff_count, self._dropped_checkpoint_count,
            )
        return deque(combined, maxlen=self._buffer_hard_cap)

    async def _run_write_parquet_in_executor(self, diff_rows: list[dict], ckpt_entries: list[dict]) -> None:
        """R4-4: el `asyncio.shield(future)` DOBLE es deliberado (shield-retry).

        `shield()` protege el executor future de ser cancelado si la
        coroutine que lo espera es cancelada -- pero el `await` en sí sigue
        siendo cancelable. Si el cancel llega justo cuando el flush FINAL
        explícito de `stop()` está en vuelo, el primer `await
        asyncio.shield(future)` lanza `CancelledError` (el await, no el
        future subyacente), que acá se atrapa y se re-hace `await
        asyncio.shield(future)` una segunda vez -- así el escritor del
        executor sigue corriendo hasta terminar y el flush final de stop()
        no se pierde por un cancel externo mal timeado.

        El timer backstop (`_periodic_flush_timer()`, G5) NO depende de este
        shield-retry para su propia cancelación limpia -- usa
        `_periodic_timer_stop_event` (ver su docstring) para despertar y
        salir del loop sin necesitar que un cancel externo golpee este
        método."""
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(None, self._materialize_and_write_parquet, diff_rows, ckpt_entries)
        self._inflight_executor_futures.add(future)
        try:
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                await asyncio.shield(future)
                return
        finally:
            self._inflight_executor_futures.discard(future)

    def _materialize_and_write_parquet(self, diff_rows: list[dict], ckpt_entries: list[dict]) -> None:
        """G1 fix: materializa (ordena) los checkpoint entries CRUDOS
        encolados por on_depth() — corre exclusivamente en el executor
        thread del flush, nunca en el hot path. `ckpt_entries` son dicts
        `{"snapshot", "timestamp", "last_u"}` sin ordenar; acá se convierten
        a rows finales (`_checkpoint_row()`, O(n log n) por entry) antes de
        delegar a `_write_parquet()`.

        W5: si alguna fecha falló su shard, traduce las filas de checkpoint
        fallidas (materializadas) de vuelta a sus entradas CRUDAS (por fecha,
        la granularidad real de la falla) y lanza `_PartialFlushError` para
        que `_flush_async()` re-encole SOLO eso."""
        ckpt_rows = [
            self._checkpoint_row(entry["snapshot"], entry["timestamp"], last_u=entry.get("last_u", -1),
                                 exact=entry.get("exact", False))
            for entry in ckpt_entries
        ]
        failed_diff_rows, failed_ckpt_rows, causes = self._write_parquet(diff_rows, ckpt_rows)
        if failed_diff_rows or failed_ckpt_rows:
            failed_dates = {self._date_str_of_ts(r["timestamp"]) for r in failed_ckpt_rows}
            failed_entries = [
                e for e in ckpt_entries
                if self._date_str_of_ts(e["timestamp"]) in failed_dates
            ]
            raise _PartialFlushError(failed_diff_rows, failed_entries, causes)

    def _write_parquet(
        self, diff_rows: list[dict], ckpt_rows: list[dict]
    ) -> tuple[list[dict], list[dict], list[Exception]]:
        """Write rows as one NEW shard per (day, flush) under diff/ and
        checkpoint/ — append-only, never reads existing data back.

        All writes: temp file + atomic replace, temp inside the day dir
        (same filesystem for `os.replace`).

        W5: NO lanza en falla por-fecha — retorna
        `(failed_diff_rows, failed_ckpt_rows, causes)` para que el caller
        decida qué re-encolar (las fechas exitosas ya quedaron commiteadas).
        """
        failed_diff_rows: list[dict] = []
        failed_ckpt_rows: list[dict] = []
        causes: list[Exception] = []
        if diff_rows:
            failed_diff_rows, diff_causes = self._write_rows_by_date(diff_rows, self._diff_dir, DIFF_COLS)
            causes.extend(diff_causes)
        if ckpt_rows:
            failed_ckpt_rows, ckpt_causes = self._write_rows_by_date(ckpt_rows, self._checkpoint_dir, CHECKPOINT_COLS)
            causes.extend(ckpt_causes)
        return failed_diff_rows, failed_ckpt_rows, causes

    @staticmethod
    def _date_str_of_ts(ts_ms: int) -> str:
        """Fecha UTC (YYYY-MM-DD) de un timestamp ms — clave de agrupación por día."""
        return datetime.fromtimestamp(int(ts_ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

    def _write_rows_by_date(
        self, rows: list[dict], out_dir: str, cols: list[str]
    ) -> tuple[list[dict], list[Exception]]:
        """One shard parquet per (date, flush):
        `{out_dir}/{YYYY-MM-DD}/{first_ts:013d}-{last_ts:013d}.{time_ns}.parquet`.

        HEAP-PEAK FIX (finding A): the previous implementation read the WHOLE
        existing day file back on every flush (read + concat + dedup + sort +
        atomic rewrite). With object-dtype list columns that transiently
        allocates ~4.4 MB per 1,000 rows already in the file, so the flush
        peak grew with hours-elapsed-in-the-UTC-day and a single flush late in
        the day crossed the supervisor's 2500 MB RSS recycle (plus multi-second
        GIL-holding pandas work = event-loop lag). No reader ever relied on
        on-disk global order/dedup — `DepthL2Reconstructor.load()` re-sorts
        and dedups everything in memory — so the write is now batch-bounded:

        - sort by (timestamp, U, u, pu) when present (C3: same-ms bursts in
          Binance sequence order), `kind="stable"` for determinism;
        - dedup WITHIN the batch on that same subset (C1: never on `timestamp`
          alone for diffs; list columns are unhashable — Engram #2330);
        - write a brand-new range-named shard; never touch existing files.

        Cross-flush duplicates (only possible via `_requeue_after_failed_write`
        re-flushing rows that a partially-failed write already persisted) are
        deduped at READ time by the reconstructor. The shard filename's
        [first_ts, last_ts] range lets readers prune by name without opening
        parquet footers; `time_ns` keeps names unique across restarts.
        Since no existing file is ever read, the old "existing file corrupt →
        recovery sidecar" branch is gone by construction. OJO (W1): los
        sidecars legacy `.recovery_*.parquet` que queden en disco NO los lee
        el reconstructor (solo matchea `{date}.parquet` y day-dirs); el
        size-cap los cuenta pero NUNCA los borra — quedan pendientes de
        revisión manual (se loguean al start).

        W5: la excepción de una fecha NO aborta las demás — cada fecha
        commitea o falla de forma aislada; las filas de las fechas fallidas
        se retornan para que el caller re-encole SOLO eso.

        Returns:
            (failed_rows, causes): filas de fechas cuyo shard no se pudo
            escribir + sus excepciones (vacías si todo commiteó).
        """
        by_date: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            by_date[self._date_str_of_ts(row["timestamp"])].append(row)

        failed_rows: list[dict] = []
        causes: list[Exception] = []
        for date_str, date_rows in by_date.items():
            try:
                day_dir = os.path.join(out_dir, date_str)
                os.makedirs(day_dir, exist_ok=True)
                new_df = pd.DataFrame(date_rows, columns=cols)
                # W10: para checkpoints el subset incluye `last_u` — misma
                # identidad que usa el reader ((ts, last_u)); dos checkpoints
                # same-ms con last_u distinto no deben colapsarse acá si el
                # reader los preservaría cross-shard.
                sort_cols = [c for c in ("timestamp", "U", "u", "pu", "last_u") if c in new_df.columns]
                new_df = (
                    new_df.sort_values(sort_cols, kind="stable")
                    .drop_duplicates(subset=sort_cols)
                    .reset_index(drop=True)
                )
                first_ts = int(new_df["timestamp"].iloc[0])
                last_ts = int(new_df["timestamp"].iloc[-1])
                shard_name = f"{first_ts:013d}-{last_ts:013d}.{time.time_ns()}.parquet"
                path = os.path.join(day_dir, shard_name)
                # W9: nunca pisar un shard existente — el invariante de todo
                # el layout es append-only ("jamás tocar un shard ya escrito")
                # y os.replace sobreescribe en silencio. El sufijo -{seq}
                # garantiza terminación aunque time_ns() no avance.
                seq = 0
                while os.path.exists(path):
                    seq += 1
                    shard_name = f"{first_ts:013d}-{last_ts:013d}.{time.time_ns()}-{seq}.parquet"
                    path = os.path.join(day_dir, shard_name)
                self._atomic_write(new_df, path, day_dir)
                logger.debug("DepthL2RawRecorder: %d rows in shard %s", len(new_df), path)
            except Exception as exc:
                failed_rows.extend(date_rows)
                causes.append(exc)
                logger.error(
                    "DepthL2RawRecorder: shard de la fecha %s falló (%d filas se re-encolan; "
                    "las demás fechas del batch commitean igual): %s",
                    date_str, len(date_rows), exc,
                )
        return failed_rows, causes

    @staticmethod
    def _atomic_write(df: pd.DataFrame, path: str, tmp_dir: str) -> None:
        fd, tmp = tempfile.mkstemp(suffix=".parquet", dir=tmp_dir)
        os.close(fd)
        try:
            df.to_parquet(tmp, compression="snappy", index=False)
            os.replace(tmp, path)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    @staticmethod
    def _read_parquet_normalized(path: str) -> pd.DataFrame:
        """Lee un Parquet nested y normaliza las list-columns.

        Gotcha 1 (Engram #2330): las columnas lista vuelven como
        `numpy.ndarray`, no `list` — se normalizan a `list` en TODAS las
        lecturas para mantener una convención consistente.
        """
        df = pd.read_parquet(path)
        for col in _LIST_COLS:
            if col in df.columns:
                df[col] = df[col].apply(lambda v: list(v) if v is not None else [])
        return df

    # ── Timer de flush periódico (backstop, independiente de on_depth) ─────

    async def _periodic_flush_timer(self) -> None:
        """G5 fix: backstop timer-driven, independiente de on_depth().

        El flush periódico disparado dentro de on_depth() (ver arriba) es
        OPORTUNISTA: solo corre cuando llegan eventos "depth" y ya pasó el
        intervalo. Si el stream de Binance se cuelga o desconecta (~24h,
        reconexión automática de WS_RECONNECT_DELAY), on_depth() deja de
        invocarse por completo mientras dura el stall — ese path nunca
        dispara y los últimos ~5 min de buffer quedan sin persistir hasta
        el reconnect.

        Esta tarea corre en background, iniciada en start() / cancelada en
        stop(), con su propio ciclo `asyncio.sleep(PERIODIC_FLUSH_INTERVAL_S)`
        — flushea el buffer SIN depender de ningún evento entrante. Reusa
        `_flush_async()` (protegido por `_flush_lock`), el mismo método que
        invoca el path de on_depth(): nunca hay dos flushes en paralelo
        sobre los mismos Parquet diarios, ninguna race entre ambos
        disparadores.

        Wall-clock (sleep de cadencia fija) es aceptable acá — housekeeping
        de un recorder LIVE (cadencia de persistencia, no decisión que
        afecte indicadores/señales), consistente con el carve-out de
        fidelity de CLAUDE.md.

        G5 hang fix: en vez de un `asyncio.sleep(PERIODIC_FLUSH_INTERVAL_S)`
        plano, espera sobre `_periodic_timer_stop_event` con ese mismo
        timeout. `stop()` setea el event ANTES de cancelar la task -- si el
        cancel llega mientras hay un flush en vuelo y termina swallowed por
        el shield-retry de `_run_write_parquet_in_executor()` (que protege
        el flush final explícito de stop()), el loop despierta igual en el
        próximo ciclo porque el event ya está seteado, sin esperar un
        intervalo completo nuevo, y el chequeo de `_running` de abajo corta
        el loop de inmediato.
        """
        try:
            while True:
                try:
                    await asyncio.wait_for(
                        self._periodic_timer_stop_event.wait(),
                        timeout=PERIODIC_FLUSH_INTERVAL_S,
                    )
                except asyncio.TimeoutError:
                    pass
                if not self._running:
                    return
                if self._diff_buffer or self._checkpoint_buffer:
                    try:
                        await self._flush_async()
                    except Exception as exc:
                        logger.warning(
                            "DepthL2RawRecorder: timer de flush periódico falló (%s) — "
                            "se reintenta en el próximo tick", exc,
                        )
                    else:
                        # R4-4: `_last_periodic_flush_s` es compartido A PROPÓSITO
                        # con el trigger oportunista de on_depth() (ver ese
                        # bloque) -- ambos disparadores se suprimen mutuamente vía
                        # esta misma variable. Darle al timer su propia variable
                        # ("cleanup" aparente) reintroduciría el doble-flush que
                        # este acoplamiento deliberado evita.
                        self._last_periodic_flush_s = int(time.time())
                # Size-cap housekeeping AFTER the flush — a hung scan can't defeat
                # the G5 flush backstop (bounded by a timeout in _maybe_enforce),
                # and it runs on EVERY tick incl. quiet ones (throttled to ~1h).
                await self._maybe_enforce_size_cap()
        except asyncio.CancelledError:
            raise

    # ── Control (start / stop / shutdown) ───────────────────────────────────

    def _normalize_writer_marker_metadata(self, metadata: object) -> tuple[dict | None, int | None]:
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

        Sección crítica entera (re-read → compare → remove → create O_EXCL)
        bajo ``reclaim_lock`` (``.writer_lock.reclaim``). Sin el lock, el
        compare-and-delete solo ANGOSTABA el TOCTOU: el perdedor podía borrar
        el marker fresco del ganador. Justificación completa y garantías en
        el método homónimo de DepthHFRecorder. Lock no adquirible ⇒
        fail-closed (False). ``expected_raw=None`` ⇒ solo avanzar si el
        marker ya no existe.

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
                    "DepthL2RawRecorder: reclaim lock de %s ocupado (otro reclaim "
                    "en curso) — fail-closed, no se reclama",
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

    def _marker_is_fresh(self, marker_path: str) -> bool:
        try:
            age_s = max(0.0, time.time() - os.path.getmtime(marker_path))
        except OSError:
            return False
        return age_s < WRITER_MARKER_CORRUPT_GRACE_S

    async def start(self) -> bool:
        """Inicia grabación. Retorna False si ya activo o writer_lock ocupado.

        Adquiere marker atómico propio (O_CREAT|O_EXCL) en
        depth_l2_raw/.writer_lock — independiente de los locks de
        DepthHFRecorder y DepthRecorder, no los toca ni los lee.
        """
        import json as _json

        if self._running:
            return False

        # R1 fix: un restart in-process exitoso no debe arrastrar un
        # `_stop_failure` de una sesión anterior — si no se limpia acá,
        # get_status() reporta running=True Y stop_failed=True al mismo
        # tiempo, una señal de salud stale y contradictoria.
        self._stop_failure = None

        os.makedirs(self._diff_dir, exist_ok=True)
        os.makedirs(self._checkpoint_dir, exist_ok=True)

        marker_path = self._writer_marker_path
        try:
            self._create_writer_marker(marker_path, _json)
        except FileExistsError:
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
                    # del proceso. self._running ya es False acá ⇒ residuo
                    # propio: re-adquirir. W1 (JD r2): el flag solo no alcanza
                    # (puede quedar stale si un release early-returneó) — el
                    # nonce por instancia debe TAMBIÉN matchear para no
                    # robarle el marker a una hermana del mismo proceso.
                    # Marker viejo sin nonce ⇒ nunca residuo propio.
                    logger.warning(
                        "DepthL2RawRecorder: writer marker residual del PID propio %d "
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
                            "DepthL2RawRecorder: writer marker %s cambió durante la "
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
                            "remedy": "python scripts/supervisor.py clear-l2-marker [--force]",
                        }
                        logger.error(
                            "DepthL2RawRecorder: liveness del PID holder %d INDETERMINADA — "
                            "fail-closed: se preserva el marker %s (started_at=%s) y se "
                            "rechaza start(). Causa concreta de la sonda: ver WARNING "
                            "previo de process_liveness. Si persiste (tasklist roto, PID "
                            "absurdo, PID reciclado), verificá a mano que no haya writer "
                            "y usá `python scripts/supervisor.py clear-l2-marker --force`.",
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
                            "DepthL2RawRecorder: writer marker %s ocupado por PID %d (vivo desde %s). "
                            "start() rechazado. Ojo PID reuse: si ese PID es de OTRO proceso "
                            "no-writer (el SO lo recicló), verificá a mano y usá "
                            "clear-l2-marker --force.",
                            marker_path, holder_pid, (existing or {}).get("started_at", "desconocido"),
                        )
                        return False
                    logger.warning(
                        "DepthL2RawRecorder: writer marker stale (PID %d muerto) — removiendo y adquiriendo",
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
                            "DepthL2RawRecorder: writer marker re-adquirido por otro proceso. start() rechazado."
                        )
                        return False
                else:
                    if self._marker_is_fresh(marker_path):
                        logger.warning(
                            "DepthL2RawRecorder: writer marker parcial/corrupto pero fresco — "
                            "preservando y rechazando start()"
                        )
                        self._last_start_error = {
                            "reason": "marker_corrupt_but_fresh",
                            "marker_path": marker_path,
                        }
                        return False
                    logger.warning("DepthL2RawRecorder: writer marker corrupto (sin PID) — removiendo")
                    if not self._replace_stale_writer_marker(
                        marker_path, _json, expected_raw=raw_marker_text
                    ):
                        self._last_start_error = self._reclaim_failure_start_error(
                            "marker_reacquired_by_other_process", marker_path,
                        )
                        logger.error(
                            "DepthL2RawRecorder: writer marker re-adquirido por otro proceso. start() rechazado."
                        )
                        return False
            except (OSError, ValueError, KeyError):
                if self._marker_is_fresh(marker_path):
                    logger.warning(
                        "DepthL2RawRecorder: writer marker parcial/corrupto pero fresco — "
                        "preservando y rechazando start()"
                    )
                    self._last_start_error = {
                        "reason": "marker_corrupt_but_fresh",
                        "marker_path": marker_path,
                    }
                    return False
                logger.warning("DepthL2RawRecorder: writer marker corrupto — removiendo")
                if not self._replace_stale_writer_marker(
                    marker_path, _json, expected_raw=raw_marker_text
                ):
                    self._last_start_error = self._reclaim_failure_start_error(
                        "marker_reacquired_by_other_process", marker_path,
                    )
                    logger.error(
                        "DepthL2RawRecorder: writer marker re-adquirido por otro proceso. start() rechazado."
                    )
                    return False

        self._last_start_error = None
        self._writer_marker_owned = True
        logger.info("DepthL2RawRecorder: writer marker adquirido (PID %d)", os.getpid())

        self._log_recovery_sidecars()

        self._running = True
        self._recording_since = datetime.now(timezone.utc)
        self._session_diffs = 0
        self._session_checkpoints = 0
        self._last_checkpoint_ts_ms = None
        self._last_periodic_flush_s = 0
        self._last_size_cap_check_s = 0.0  # enforce the cap on the first timer tick
        self._last_size_cap_error = None
        # R4-1: un restart in-process no debe heredar el "ya avisé ERROR"
        # de una sesión anterior — si no se limpia acá, un SEGUNDO incidente
        # de disco lleno tras un restart solo loguearía WARNING, nunca ERROR.
        self._hard_cap_breach_logged = False
        self._periodic_timer_stop_event.clear()
        self._periodic_timer_task = asyncio.create_task(
            self._periodic_flush_timer(), name="depth-l2-raw-periodic-timer"
        )
        logger.info(
            "DepthL2RawRecorder iniciado — diff/checkpoint_interval_s=%.1f → %s",
            self._checkpoint_interval_s, self._base_dir,
        )
        return True

    async def stop(self) -> dict:
        """Detiene grabación, flush final, libera writer marker. Retorna resumen."""
        if not self._running and not self._stop_failure:
            return {"status": "already_stopped"}
        self._running = False

        # G5: cancelar el timer de flush periódico ANTES de drenar los
        # flush tasks -- si sigue vivo, su próximo ciclo podría disparar
        # `_flush_async()` compitiendo (vía `_flush_lock`, no hay corrupción,
        # pero sí un flush redundante) con el flush final explícito de abajo.
        #
        # G5 hang fix: setear el stop-event ANTES de cancelar. Si el cancel
        # llega mientras el timer está a mitad de un flush, la
        # CancelledError puede quedar swallowed por el shield-retry de
        # `_run_write_parquet_in_executor()` -- en ese caso la task NO
        # termina cancelada, vuelve a su loop y hace un wakeup normal. Con
        # el event ya seteado, ese wakeup es inmediato (no espera un
        # PERIODIC_FLUSH_INTERVAL_S completo) y el chequeo de `_running`
        # (ya en False acá arriba) corta el loop al toque.
        self._periodic_timer_stop_event.set()
        if self._periodic_timer_task is not None and not self._periodic_timer_task.done():
            self._periodic_timer_task.cancel()
            try:
                await self._periodic_timer_task
            except asyncio.CancelledError:
                pass
        self._periodic_timer_task = None

        await self._drain_flush_tasks()
        self._flush_task = None
        self._periodic_flush_task = None

        try:
            await self._flush_async(raise_on_error=True)
        except Exception as exc:
            pending_diff = len(self._diff_buffer)
            pending_ckpt = len(self._checkpoint_buffer)
            # C2 fix: liberar el writer marker AUNQUE el flush final haya
            # fallado. Antes quedaba huérfano en el disco path de excepción
            # (solo se liberaba en el path exitoso ~línea 518) — el operador
            # tenía que borrarlo a mano y el buffer sucio se perdía igual al
            # reiniciar. Liberar el lock no descarta la falla: el buffer
            # dirty y el motivo del error siguen reportados en el dict.
            self._release_writer_marker()
            self._stop_failure = {
                "status": "stop_failed",
                "reason": "final_flush_failed",
                "error": str(exc),
                "pending_diff_count": pending_diff,
                "pending_checkpoint_count": pending_ckpt,
                "dirty_buffer": (pending_diff + pending_ckpt) > 0,
                "writer_lock_released": True,
            }
            logger.error(
                "DepthL2RawRecorder stop falló: flush final no persistió %d diffs / %d checkpoints: %s "
                "(writer marker liberado igual)",
                pending_diff, pending_ckpt, exc,
            )
            return dict(self._stop_failure)

        duration_min = 0.0
        if self._recording_since:
            duration_min = (datetime.now(timezone.utc) - self._recording_since).total_seconds() / 60

        self._release_writer_marker()
        self._stop_failure = None

        summary = {
            "status": "stopped",
            "session_duration_minutes": round(duration_min, 1),
            "session_diffs": self._session_diffs,
            "session_checkpoints": self._session_checkpoints,
            "diff_dir": self._diff_dir,
            "checkpoint_dir": self._checkpoint_dir,
        }
        logger.info(
            "DepthL2RawRecorder detenido: %d diffs, %d checkpoints (%.1f min)",
            self._session_diffs, self._session_checkpoints, duration_min,
        )
        return summary

    def _release_writer_marker(self) -> None:
        """Libera el writer marker en un stop ordenado.

        W1 (JD r2): todo path que determine que el marker ya no es
        verificablemente nuestro limpia ``_writer_marker_owned`` (ver
        justificación en DepthHFRecorder._release_writer_marker). Solo el
        path de excepción lo deja intacto.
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
                logger.warning("DepthL2RawRecorder: writer marker preservado — metadata inválida")
                return
            if marker_pid != os.getpid():
                self._writer_marker_owned = False
                logger.warning(
                    "DepthL2RawRecorder: writer marker preservado — pertenece al PID %d, no al actual %d",
                    marker_pid, os.getpid(),
                )
                return
            if (marker_data or {}).get("nonce") != self._writer_marker_nonce:
                # W1: mismo PID pero nonce de otra instancia (o formato viejo)
                self._writer_marker_owned = False
                logger.warning(
                    "DepthL2RawRecorder: writer marker preservado — mismo PID pero "
                    "nonce de otra instancia (no es nuestro marker)"
                )
                return
            os.remove(marker_path)
            self._writer_marker_owned = False
            logger.debug("DepthL2RawRecorder: writer marker liberado")
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            logger.warning("DepthL2RawRecorder: no se pudo verificar/liberar writer marker — %s", exc)

    async def _drain_flush_tasks(self) -> None:
        current = asyncio.current_task()
        for task in (self._flush_task, self._periodic_flush_task):
            if task is not None and not task.done() and task is not current:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    logger.warning("DepthL2RawRecorder: flush task falló durante el drenaje — %s", exc)

        if self._inflight_executor_futures:
            pending = tuple(self._inflight_executor_futures)
            await asyncio.gather(*(asyncio.shield(future) for future in pending), return_exceptions=True)

    async def shutdown(self) -> None:
        """Flush de seguridad al cerrar el backend."""
        if self._running or self._stop_failure:
            result = await self.stop()
            if result.get("status") == "stop_failed":
                raise RuntimeError(f"DepthL2RawRecorder shutdown failed: {result}")
        else:
            await self._drain_flush_tasks()
            self._flush_task = None
            self._periodic_flush_task = None
            if self._diff_buffer or self._checkpoint_buffer:
                logger.info(
                    "DepthL2RawRecorder shutdown: flushing %d diffs / %d checkpoints pendientes",
                    len(self._diff_buffer), len(self._checkpoint_buffer),
                )
                await self._flush_async(raise_on_error=True)

    # ── Retención / prune ────────────────────────────────────────────────────

    def enforce_size_cap_gb(self, max_gb: float | None = None,
                            min_keep_days: int = SIZE_CAP_MIN_KEEP_DAYS) -> dict:
        """Drop the OLDEST day-files (diff/ + checkpoint/) until the total
        on-disk footprint is under ``max_gb`` GB — fixed-budget retention,
        preferred over date-based for a disk cap because it self-adjusts to
        volatile days.

        W1: los sidecars legacy `.recovery_*.parquet` se CUENTAN en el
        presupuesto (contabilidad honesta) pero NUNCA se borran — el
        reconstructor no los lee, así que son data potencialmente
        irrecuperable pendiente de revisión manual (`preserved_sidecars`
        en el resultado). W3: los `tmp*.parquet` huérfanos (crash entre
        mkstemp y os.replace) con mtime > STALE_TMP_MAX_AGE_S se barren
        durante el scan; un tmp fresco (write en vuelo) nunca se toca.
        H7: el barrido cubre TANTO los tmp huérfanos dentro de day-dirs
        (shard layout) COMO los que quedaron en la RAÍZ de diff/checkpoint
        (residuo del layout pre-shard) — antes solo se escaneaba dentro de
        los day-dirs.

        Never deletes the ``min_keep_days`` newest days (the live day is always
        among them), so an over-budget spike can't wipe recent/active data; if the
        floor alone still exceeds the budget it logs and stops. A day is only
        reported in ``deleted_days`` when ALL its files were removed — a locked
        file lands it in ``failed_days`` instead (never a false "purged"). Held
        under a non-blocking mutex so overlapping runs can't over-purge from stale
        totals. Synchronous file I/O — call it via an executor from async code.
        """
        cap = self._max_gb if max_gb is None else max_gb
        if cap is None or not math.isfinite(cap) or cap <= 0:  # <=0/nan/inf → off
            return {"enabled": False, "max_gb": cap}
        if not self._size_cap_lock.acquire(blocking=False):
            return {"enabled": True, "max_gb": cap, "skipped": "already_running"}
        try:
            return self._enforce_size_cap_locked(cap, min_keep_days)
        finally:
            self._size_cap_lock.release()

    def _enforce_size_cap_locked(self, cap: float, min_keep_days: int) -> dict:
        max_bytes = cap * (1024 ** 3)

        # Agrupa TODOS los parquet con prefijo de fecha: los `<date>.parquet`
        # canónicos cuentan para el presupuesto y se purgan con su día; los
        # sidecars `<date>.recovery_*.parquet` cuentan pero JAMÁS se borran
        # (W1: data única de eventos de corrupción pendiente de revisión
        # manual del operador). `_DAY_PREFIX_RE` excluye los temp files del
        # atomic-write (sin prefijo de fecha), así un temp nunca se cuenta ni
        # desplaza el piso de protección de los días más nuevos.
        files_by_date: dict[str, list[tuple[str, int]]] = {}
        total = 0
        preserved_sidecars = 0
        stale_tmp_removed = 0
        now_s = time.time()
        for subdir in (self._diff_dir, self._checkpoint_dir):
            try:
                names = os.listdir(subdir)
            except OSError:
                continue  # subdir transiently inaccessible → skip it this run
            for fname in names:
                fpath = os.path.join(subdir, fname)
                if fname.endswith(".parquet"):
                    m = _DAY_PREFIX_RE.match(fname)
                    if not m:
                        # H7: tmp huérfano en la RAÍZ de diff/checkpoint (residuo
                        # del layout pre-shard) — el barrido de W3 de abajo solo
                        # escanea DENTRO de day-dirs, así que este nunca se
                        # tocaba. Mismo criterio de staleness: fresco (write en
                        # vuelo) se ignora, viejo se barre.
                        if fname.startswith("tmp"):
                            try:
                                if (now_s - os.path.getmtime(fpath)) > STALE_TMP_MAX_AGE_S:
                                    os.remove(fpath)
                                    stale_tmp_removed += 1
                                    logger.warning(
                                        "DepthL2RawRecorder: tmp huérfano barrido en "
                                        "raíz (crash de un write previo): %s", fpath,
                                    )
                            except OSError:
                                pass  # en vuelo/bloqueado → nunca forzar
                        continue
                    try:
                        size = os.path.getsize(fpath)
                    except OSError:
                        continue
                    if "recovery_" in fname:
                        # W1: cuenta para el presupuesto pero JAMÁS se borra —
                        # el reconstructor NO lee sidecars: son data única
                        # pendiente de revisión manual del operador.
                        total += size
                        preserved_sidecars += 1
                        continue
                    files_by_date.setdefault(m.group(1), []).append((fpath, size))
                    total += size
                elif _DAY_DIR_RE.fullmatch(fname) and _is_real_dir(fpath):
                    # Shard-layout day dir (W11: nunca descender en un day-dir
                    # symlink/junction — borraría el contenido del target).
                    # Los temp files frescos (`tmp*.parquet`, write en vuelo)
                    # se ignoran; los huérfanos viejos se barren (W3), si no
                    # quedan sin contar y bloquean el rmdir del día por siempre.
                    try:
                        shard_names = os.listdir(fpath)
                    except OSError:
                        continue
                    for shard in shard_names:
                        if not shard.endswith(".parquet"):
                            continue
                        spath = os.path.join(fpath, shard)
                        if shard.startswith("tmp"):
                            try:
                                if (now_s - os.path.getmtime(spath)) > STALE_TMP_MAX_AGE_S:
                                    os.remove(spath)
                                    stale_tmp_removed += 1
                                    logger.warning(
                                        "DepthL2RawRecorder: tmp huérfano barrido (crash "
                                        "de un write previo): %s", spath,
                                    )
                            except OSError:
                                pass  # en vuelo/bloqueado → nunca forzar
                            continue
                        try:
                            size = os.path.getsize(spath)
                        except OSError:
                            continue
                        files_by_date.setdefault(fname, []).append((spath, size))
                        total += size
        if preserved_sidecars:
            logger.warning(
                "DepthL2RawRecorder: %d sidecar(s) .recovery_* preservados (cuentan "
                "para el presupuesto pero NO se borran) — pendientes de revisión manual",
                preserved_sidecars,
            )

        before_gb = round(total / (1024 ** 3), 3)
        self._last_total_gb = before_gb
        # Progress visibility: log each time the total crosses a 10-GB boundary
        # (up while growing, down after a purge), louder within 10 GB of the cap.
        bucket = int(before_gb // 10)
        if bucket != self._last_size_bucket:
            self._last_size_bucket = bucket
            log = logger.warning if (cap - before_gb) <= 10 else logger.info
            log("DepthL2RawRecorder: L2 en disco ~%.1f GB / cap %.0f GB", before_gb, cap)
        dates_sorted = sorted(files_by_date)  # ascending → oldest first
        deleted_files = 0
        deleted_days: list[str] = []
        failed_days: list[str] = []
        floor_hit = False
        i = 0
        while total > max_bytes and i < len(dates_sorted):
            if len(dates_sorted) - i <= min_keep_days:
                floor_hit = True  # protect the newest min_keep_days (incl. live day)
                break
            day = dates_sorted[i]
            i += 1
            day_ok = True
            for fpath, size in files_by_date[day]:
                try:
                    os.remove(fpath)
                    total -= size
                    deleted_files += 1
                    logger.info("DepthL2RawRecorder: size-cap eliminó %s", fpath)
                except OSError as e:
                    day_ok = False  # locked/permission → don't claim this day purged
                    logger.warning("DepthL2RawRecorder: size-cap no pudo borrar %s: %s", fpath, e)
            # Best-effort removal of now-empty shard day dirs (fails silently
            # if anything — e.g. a live tmp file — is still inside).
            for subdir in (self._diff_dir, self._checkpoint_dir):
                day_dir = os.path.join(subdir, day)
                if os.path.isdir(day_dir):
                    try:
                        os.rmdir(day_dir)
                    except OSError:
                        pass
            (deleted_days if day_ok else failed_days).append(day)

        after_gb = round(total / (1024 ** 3), 3)
        result = {
            "enabled": True, "max_gb": cap, "before_gb": before_gb,
            "after_gb": after_gb, "deleted_files": deleted_files,
            "deleted_days": deleted_days, "failed_days": failed_days,
            "floor_hit": floor_hit,
            "preserved_sidecars": preserved_sidecars,   # W1: nunca se borran solos
            "stale_tmp_removed": stale_tmp_removed,     # W3: tmp huérfanos barridos
        }
        if failed_days:
            logger.error(
                "DepthL2RawRecorder: size-cap NO pudo borrar %d día(s) (%s) — archivos "
                "bloqueados/sin permiso; posibles pares diff/checkpoint huérfanos, revisar",
                len(failed_days), ", ".join(failed_days),
            )
        if floor_hit and total > max_bytes:
            logger.error(
                "DepthL2RawRecorder: size-cap NO pudo bajar de %.1f GB — piso de %d días "
                "en %.2f GB%s",
                cap, min_keep_days, after_gb,
                " (además hubo días no borrables)" if failed_days else "",
            )
        elif deleted_files:
            logger.warning(
                "DepthL2RawRecorder: size-cap purgó %d archivo(s) de %d día(s) viejos: "
                "%.2f → %.2f GB (cap %.1f GB)",
                deleted_files, len(deleted_days), before_gb, after_gb, cap,
            )
        return result

    def _record_size_cap_result(self, result: dict | None, error: str | None) -> None:
        """Persist the last size-cap outcome (success OR failure) for get_status()."""
        self._last_size_cap_at = datetime.now(timezone.utc).isoformat()
        self._last_size_cap_result = result
        self._last_size_cap_error = error

    async def _maybe_enforce_size_cap(self) -> None:
        """Throttled size-cap enforcement, driven by the periodic flush timer. Runs
        the blocking prune in an executor bounded by a timeout, so neither a hung
        disk nor a bug can stall the timer (which also drives the flush backstop).
        The throttle advances only on a COMPLETED run — a failure retries next tick,
        matching the log. No-op when disabled (max_gb <= 0 / non-finite)."""
        if self._max_gb is None or not math.isfinite(self._max_gb) or self._max_gb <= 0:
            return
        now_s = time.time()
        if (now_s - self._last_size_cap_check_s) < SIZE_CAP_CHECK_INTERVAL_S:
            return
        try:
            loop = asyncio.get_running_loop()
            result = await asyncio.wait_for(
                loop.run_in_executor(None, self.enforce_size_cap_gb),
                timeout=SIZE_CAP_TASK_TIMEOUT_S,
            )
            if result.get("skipped"):
                # W4: "skipped" NO es "completed" — si un run previo quedó
                # colgado sosteniendo el lock, avanzar el throttle acá
                # pospondría el enforcement real UNA HORA por tick, con el
                # disco sobre el cap y el status luciendo sano. No se avanza
                # el throttle (reintenta al próximo tick) ni se pisa el último
                # resultado real; el skip se surfacea en last_size_cap_error.
                self._last_size_cap_error = (
                    f"skipped: {result['skipped']} (un run previo aún sostiene el lock)"
                )
                logger.warning(
                    "DepthL2RawRecorder: size-cap salteado (%s) — reintenta al próximo tick",
                    result["skipped"],
                )
                return
            self._record_size_cap_result(result, error=None)
            self._last_size_cap_check_s = now_s  # advance only after a completed run
        except Exception as exc:  # noqa: BLE001 — housekeeping must not kill the timer
            self._record_size_cap_result(None, error=f"{type(exc).__name__}: {exc}")
            logger.warning(
                "DepthL2RawRecorder: size-cap falló (%s) — reintenta al próximo tick", exc
            )

    async def delete_before(self, before_date: str | None = None) -> dict:
        """Elimina archivos Parquet (diff/ + checkpoint/) anteriores a before_date.

        Args:
            before_date: Fecha límite exclusiva (YYYY-MM-DD). Si es None, se
                calcula desde `retention_days` (hoy - retention_days), UTC.

        Housekeeping de retención — NO afecta valores de indicadores
        publicados ni decisiones del signal_engine, por eso usar wall-clock
        acá (fecha de hoy) no viola la regla de fidelity (que aplica a
        decisiones que afectan la salida del pipeline de indicadores).

        Returns:
            {deleted_files, freed_mb, remaining_files} (agregado diff+checkpoint)
        """
        if before_date is None:
            from datetime import timedelta
            cutoff = datetime.now(timezone.utc) - timedelta(days=self._retention_days)
            before_date = cutoff.strftime("%Y-%m-%d")

        deleted = 0
        freed_bytes = 0
        remaining = 0
        for subdir in (self._diff_dir, self._checkpoint_dir):
            if not os.path.isdir(subdir):
                continue
            for fname in sorted(os.listdir(subdir)):
                fpath = os.path.join(subdir, fname)
                if self._is_canonical_day_parquet(fname):
                    date_str = fname.replace(".parquet", "")
                    if date_str < before_date:
                        freed_bytes += os.path.getsize(fpath)
                        os.remove(fpath)
                        deleted += 1
                        logger.info("DepthL2RawRecorder: eliminado %s", fpath)
                    else:
                        remaining += 1
                elif _DAY_DIR_RE.fullmatch(fname) and _is_real_dir(fpath):
                    # Shard-layout day dir (W11: nunca descender en un day-dir
                    # symlink/junction — borraría el contenido del target):
                    # purge per file, then drop the dir.
                    if fname < before_date:
                        try:
                            inner = os.listdir(fpath)
                        except OSError as exc:
                            logger.warning(
                                "DepthL2RawRecorder: no se pudo listar %s (%s)", fpath, exc
                            )
                            continue
                        for shard in inner:
                            spath = os.path.join(fpath, shard)
                            try:
                                freed_bytes += os.path.getsize(spath)
                                os.remove(spath)
                                deleted += 1
                            except OSError as exc:
                                logger.warning(
                                    "DepthL2RawRecorder: no se pudo borrar %s (%s)", spath, exc
                                )
                        try:
                            os.rmdir(fpath)
                            logger.info("DepthL2RawRecorder: eliminado %s", fpath)
                        except OSError:
                            pass  # something (e.g. a locked file) is still inside
                    else:
                        try:
                            remaining += sum(
                                1 for s in os.listdir(fpath)
                                if s.endswith(".parquet") and not s.startswith("tmp")
                            )
                        except OSError:
                            pass

        return {
            "deleted_files": deleted,
            "freed_mb": round(freed_bytes / 1024 / 1024, 2),
            "remaining_files": remaining,
        }

    # ── Status / Info ─────────────────────────────────────────────────────

    def get_status(self) -> dict:
        duration_min = 0.0
        if self._running and self._recording_since:
            duration_min = (datetime.now(timezone.utc) - self._recording_since).total_seconds() / 60

        writer_lock = os.path.exists(self._writer_marker_path)
        # R1 fix: `stop_failed` solo es una señal válida mientras NO está
        # corriendo — start() ya limpia `_stop_failure` en su reset, esto es
        # belt-and-suspenders para que get_status() nunca reporte
        # running=True y stop_failed=True simultáneamente.
        stop_failed = (not self._running) and self._stop_failure is not None
        status = "running" if self._running else ("stop_failed" if stop_failed else "stopped")

        return {
            "status": status,
            "running": self._running,
            "stop_failed": stop_failed,
            "stop_failure_reason": (self._stop_failure or {}).get("reason"),
            "recording_since": (
                self._recording_since.isoformat() if (self._running and self._recording_since) else None
            ),
            "current_session_diffs": self._session_diffs if self._running else 0,
            "current_session_checkpoints": self._session_checkpoints if self._running else 0,
            "current_session_duration_minutes": round(duration_min, 1),
            "writer_lock": writer_lock,
            # W3: motivo del último start() rechazado — un outage por
            # fail-closed no puede parecer salud verde en supervisor/API.
            "last_start_error": self._last_start_error,
            "pending_diff_count": len(self._diff_buffer),
            "pending_checkpoint_count": len(self._checkpoint_buffer),
            "dirty_buffer": (len(self._diff_buffer) + len(self._checkpoint_buffer)) > 0,
            "dropped_diff_count": self._dropped_diff_count,
            "dropped_checkpoint_count": self._dropped_checkpoint_count,
            "buffer_hard_cap": self._buffer_hard_cap,
            "tap_error_count": self._tap_error_count,
            "last_tap_error": self._last_tap_error,
            "config": {
                "checkpoint_interval_s": self._checkpoint_interval_s,
                "retention_days": self._retention_days,
                "level_cap": self._level_cap,
                "max_gb": self._max_gb,
                "buffer_size": self._buffer_size,
                "fmt": self._fmt,
            },
            "last_size_cap_at": self._last_size_cap_at,
            "last_size_cap": self._last_size_cap_result,
            "last_size_cap_error": self._last_size_cap_error,
            "disk_total_gb": self._last_total_gb,  # última medición del size-cap (GB)
            "diff_dir": self._diff_dir,
            "checkpoint_dir": self._checkpoint_dir,
        }

    @property
    def _base_dir(self) -> str:
        return os.path.join(self._data_dir, self._symbol, "depth_l2_raw")

    @property
    def _diff_dir(self) -> str:
        return os.path.join(self._base_dir, "diff")

    @property
    def _checkpoint_dir(self) -> str:
        return os.path.join(self._base_dir, "checkpoint")

    @property
    def _writer_marker_path(self) -> str:
        return os.path.join(self._base_dir, ".writer_lock")

    def _log_recovery_sidecars(self) -> None:
        if not os.path.isdir(self._base_dir):
            return
        sidecars_found = 0
        for subdir in (self._diff_dir, self._checkpoint_dir):
            if not os.path.isdir(subdir):
                continue
            for fname in sorted(os.listdir(subdir)):
                if "recovery_" not in fname or not fname.endswith(".parquet"):
                    continue
                logger.warning(
                    "DepthL2RawRecorder: recovery sidecar encontrado — %s. "
                    "Revisar y eliminar manualmente. NO se auto-mergea.",
                    os.path.join(subdir, fname),
                )
                sidecars_found += 1
        if sidecars_found:
            logger.warning(
                "DepthL2RawRecorder: %d recovery sidecar(s) pendientes de revisión manual",
                sidecars_found,
            )

    @staticmethod
    def _is_canonical_day_parquet(fname: str) -> bool:
        # STRICT: exactly `<YYYY-MM-DD>.parquet`. Excludes recovery sidecars AND
        # atomic-write temp files (`tmpXXXX.parquet`) — the latter would otherwise
        # pass and, sorting after real dates, displace the size-cap protection floor.
        return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}\.parquet", fname))
