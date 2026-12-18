"""DepthL2Reconstructor — Reconstruye el order book L2 a partir de los
diffs + checkpoints crudos grabados por `DepthL2RawRecorder`.

Consume los Parquet en DUAL-READ por día (ambos layouts se mergean sin flag
de formato — en el día del deploy conviven):

    # Layout sharded (actual): un shard por flush dentro de un day-dir
    data/{symbol}/depth_l2_raw/diff/YYYY-MM-DD/{first_ts}-{last_ts}.{ns}.parquet
    data/{symbol}/depth_l2_raw/checkpoint/YYYY-MM-DD/{first_ts}-{last_ts}.{ns}.parquet
    # Layout plano legacy (pre-shard): un archivo por día, hasta expirar
    data/{symbol}/depth_l2_raw/diff/YYYY-MM-DD.parquet
    data/{symbol}/depth_l2_raw/checkpoint/YYYY-MM-DD.parquet

El orden/dedup GLOBAL vive acá (el writer solo ordena/dedupea dentro del
batch): `load()` re-ordena y dedupea todo en memoria. Los sidecars legacy
`.recovery_*.parquet` NO se leen — quedan pendientes de revisión manual.

Es PURO y DETERMINÍSTICO: mismas entradas → misma salida, bit a bit. No usa
wall-clock en la lógica (solo el campo `timestamp` grabado). Sirve para que un
heatmap de liquidez pueda backfillear el book histórico (Fase 1 del roadmap
DOM profesional).

Semántica Binance @depth (respetada al pie de la letra):

- Cada (price, qty) de un diff es la cantidad ABSOLUTA nueva en ese precio.
  qty == 0 → eliminar el nivel; qty > 0 → set/update.
- Regla de secuencia: para diffs consecutivos `diff.pu == prev_diff.u`. Un
  quiebre (pu != prev.u, con pu != -1) es un GAP: el estado del book es poco
  confiable hasta que el próximo checkpoint lo re-siembra.
- Un checkpoint es un snapshot COMPLETO del book, con `last_u` = final_update_id
  (u) del último diff ya plegado en él. Los diffs con `u <= last_u` al mismo ms
  ya están incluidos en el checkpoint y NO deben re-aplicarse (evita
  doble-conteo).

Reconstrucción del book en `target_ts_ms`:
  1. Tomar el último checkpoint con `timestamp <= target_ts_ms` (semilla).
  2. Aplicar los diffs posteriores al checkpoint (guarda `u > last_u`) hasta
     `target_ts_ms`, en orden ascendente (timestamp, u).
  3. Marcar gap si algún diff aplicado rompe la secuencia respecto del anterior.
"""
from __future__ import annotations

import bisect
import logging
import math
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from typing import Any

import pandas as pd

from backend.recorder.depth_l2_gaps import DeclaredDepthCuts

logger = logging.getLogger(__name__)

_LIST_COLS = ("bid_prices", "bid_qtys", "ask_prices", "ask_qtys")

# Shard filename written by DepthL2RawRecorder (one file per flush):
# `{first_ts_ms:013d}-{last_ts_ms:013d}.{time_ns}.parquet`. The embedded
# [first, last] event-ts range lets the reader prune whole shards by name
# without opening parquet footers. Unparseable names are read anyway (the
# per-file predicate pushdown still bounds their rows).
_SHARD_RANGE_RE = re.compile(r"^(\d{13})-(\d{13})\.")

# Cuánto hacia atrás de `start_ts_ms` se busca el checkpoint-semilla más
# reciente. Un checkpoint más viejo que esto se considera STALE (el recorder
# dejó de grabar) y NO se carga — evita servir un book día-viejo como si
# fuera fresco (FIX W1). También acota el read de checkpoints (FIX W2).
# 2× el PERIODIC_FLUSH_INTERVAL_S (300s) del recorder: con margen 1× un flush
# demorado (retry-on-error) dejaría el checkpoint más nuevo justo en el borde
# y devolvería `available:false` transitoriamente. 2× elimina esa flakiness
# manteniendo la cota de staleness holgada (10 min ≪ un book día-viejo).
CHECKPOINT_LOOKBACK_MS = 600_000  # 10 min (2× flush interval)


def _floor_to_bucket(price: float, bucket_size: float) -> float:
    """Agrupa un precio al piso del bucket (convención del frontend)."""
    return math.floor(price / bucket_size) * bucket_size


def compute_mid(bids: dict[float, float], asks: dict[float, float]) -> float | None:
    """Mid = (best_bid + best_ask) / 2 sobre el book CRUDO (sin bucketizar).

    best_bid = precio máximo del lado bid; best_ask = precio mínimo del lado
    ask. Si falta algún lado, retorna None.
    """
    if not bids or not asks:
        return None
    best_bid = max(bids)
    best_ask = min(asks)
    return (best_bid + best_ask) / 2.0


def bucket_book(
    bids: dict[float, float],
    asks: dict[float, float],
    bucket_size: float,
) -> dict[float, dict[str, float]]:
    """Agrupa el book crudo en buckets `floor(price/bucket)*bucket`.

    Suma la cantidad por lado dentro de cada bucket. Las claves salen ordenadas
    ascendente para determinismo (no se depende del orden de inserción del dict).
    """
    acc: dict[float, dict[str, float]] = {}
    for price, qty in bids.items():
        b = _floor_to_bucket(price, bucket_size)
        slot = acc.get(b)
        if slot is None:
            slot = {"bid": 0.0, "ask": 0.0}
            acc[b] = slot
        slot["bid"] += qty
    for price, qty in asks.items():
        b = _floor_to_bucket(price, bucket_size)
        slot = acc.get(b)
        if slot is None:
            slot = {"bid": 0.0, "ask": 0.0}
            acc[b] = slot
        slot["ask"] += qty
    return {k: acc[k] for k in sorted(acc)}


def _empty_book_result(ts: int, checkpoint_ts: int | None = -1, gap: bool = False) -> dict:
    return {"bids": {}, "asks": {}, "ts": int(ts), "gap": gap, "checkpoint_ts": checkpoint_ts}


# Only Replay opts in. Bind to the resolved provider root; no process env,
# heatmap grid changes, or leakage to concurrent callers or later runs.
_REPLAY_DEPTH: ContextVar[tuple[Path, int] | None] = ContextVar("replay_depth", default=None)


@contextmanager
def replay_depth_projection(root: str | Path, levels: int) -> Iterator[None]:
    """Project point snapshots from this provider while constructing Replay readers."""
    token = _REPLAY_DEPTH.set((Path(root).resolve(), levels))
    try:
        yield
    finally:
        _REPLAY_DEPTH.reset(token)


class _SortedBookSide:
    """Keep price-ordered blocks so a new level only requires a local sort."""

    _BLOCK_SIZE = 512

    def __init__(self, levels: dict[float, float], *, reverse: bool) -> None:
        # Preserve insertion order for the original sort's behavior on NaN prices.
        self._levels = dict(levels)
        self._reverse = reverse
        self._dirty: set[int] = set()
        keys = sorted(levels)
        self._starts = keys[self._BLOCK_SIZE::self._BLOCK_SIZE]
        self._blocks: list[dict[float, float]] | None = None
        if not any(k != k for k in keys):
            self._blocks = []
            for i in range(0, len(keys), self._BLOCK_SIZE):
                part = keys[i:i + self._BLOCK_SIZE]
                self._blocks.append({k: levels[k] for k in (reversed(part) if reverse else part)})
            if not self._blocks:
                self._blocks.append({})

    def __setitem__(self, price: float, qty: float) -> None:
        self._levels[price] = qty
        if self._blocks is None:
            return
        if price != price:
            self._blocks = None
            return
        index = bisect.bisect_right(self._starts, price)
        block = self._blocks[index]
        if price not in block:
            self._dirty.add(index)
        block[price] = qty

    def pop(self, price: float, default: None) -> None:
        self._levels.pop(price, default)
        if self._blocks is not None and price == price:
            self._blocks[bisect.bisect_right(self._starts, price)].pop(price, default)

    def snapshot(self, limit: int | None = None) -> dict[float, float]:
        blocks = self._blocks
        if blocks is None:
            keys = sorted(self._levels, reverse=self._reverse)
            return {k: self._levels[k] for k in (keys if limit is None else keys[:limit])}
        result: dict[float, float] = {}
        if limit is None:
            for index in self._dirty:
                self._sort_block(blocks, index)
            self._dirty.clear()
            for block in (reversed(blocks) if self._reverse else blocks):
                result.update(block)
            return result

        # Keep the full state for diffs: removing a near-touch level can expose
        # a previously hidden price. Only visit/sort blocks needed for output.
        indices = range(len(blocks))
        for index in (reversed(indices) if self._reverse else indices):
            if index in self._dirty:
                self._sort_block(blocks, index)
                self._dirty.remove(index)
            block = blocks[index]
            remaining = limit - len(result)
            if remaining >= len(block):
                result.update(block)
            else:
                result.update(islice(block.items(), remaining))
            if len(result) == limit:
                break
        return result

    def _sort_block(self, blocks: list[dict[float, float]], index: int) -> None:
        block = blocks[index]
        blocks[index] = {k: block[k] for k in sorted(block, reverse=self._reverse)}


class _PointWalk:
    """Private state for consecutive point queries on one loaded checkpoint."""

    def __init__(self, index: int, checkpoint: dict) -> None:
        self.index = index
        self.ts: int | None = None
        self.bids = _SortedBookSide(checkpoint["bids"], reverse=True)
        self.asks = _SortedBookSide(checkpoint["asks"], reverse=False)
        self.prev_u = checkpoint["last_u"] if checkpoint["last_u"] >= 0 else None
        self.gap = False


class DepthL2Reconstructor:
    """Reconstructor determinístico del order book L2 desde diff + checkpoints.

    Uso:
        r = DepthL2Reconstructor(data_dir="data", symbol="btcusdt")
        r.load(start_ts_ms, end_ts_ms)            # carga el rango a memoria
        book = r.reconstruct_book_at(target_ts)    # snapshot puntual
        grid = r.iter_reconstructed_grid(a, b, 1000, 100)

    Si los directorios/archivos no existen, `load()` deja estructuras vacías y
    todas las consultas degradan a book vacío (nunca lanza excepción).
    """

    def __init__(self, data_dir: str = "data", symbol: str = "btcusdt") -> None:
        self._data_dir = data_dir
        self._symbol = symbol.lower()
        projection = _REPLAY_DEPTH.get()
        self._point_limit = (
            projection[1] if projection is not None and Path(data_dir).resolve() == projection[0] else None
        )
        # diffs: list de dicts {ts, U, u, pu, bids:[(p,q)...], asks:[(p,q)...]}
        # ordenados ascendente por (ts, u).
        self._diffs: list[dict] = []
        # checkpoints: list de dicts {ts, last_u, bids:{p:q}, asks:{p:q}}
        # ordenados ascendente por ts.
        self._checkpoints: list[dict] = []
        # timestamps de checkpoints (para bisect) y de diffs (para bisect).
        self._ckpt_ts: list[int] = []
        self._diff_ts: list[int] = []
        self._reference_changes: dict[int, bool] = {}
        self._declared: DeclaredDepthCuts | None = None
        self._point_walk: _PointWalk | None = None

    # ── Rutas ──────────────────────────────────────────────────────────────

    @property
    def checkpoint_count(self) -> int:
        """Cantidad de checkpoints cargados (>0 ⇒ hay datos reconstruibles)."""
        return len(self._checkpoints)

    @property
    def diff_count(self) -> int:
        return len(self._diffs)

    @property
    def last_data_ts(self) -> int:
        """Timestamp (ms) del último dato en disco cargado (diff o checkpoint);
        -1 si no hay. Sirve para no servir columnas reconstruidas más allá del
        último dato real (evita el 'frozen tail')."""
        # _diff_ts y _ckpt_ts quedan ordenados ascendente en load() → el último
        # elemento es el máximo (O(1)).
        last_diff = self._diff_ts[-1] if self._diff_ts else -1
        last_ckpt = self._ckpt_ts[-1] if self._ckpt_ts else -1
        return max(last_diff, last_ckpt)

    @property
    def _base_dir(self) -> str:
        return os.path.join(self._data_dir, self._symbol, "depth_l2_raw")

    @property
    def _diff_dir(self) -> str:
        return os.path.join(self._base_dir, "diff")

    @property
    def _checkpoint_dir(self) -> str:
        return os.path.join(self._base_dir, "checkpoint")

    # ── Carga ──────────────────────────────────────────────────────────────

    def load(self, start_ts_ms: int, end_ts_ms: int) -> None:
        """Carga diffs + checkpoints que cubren [start_ts_ms, end_ts_ms].

        Lee los Parquet diarios desde (fecha de start - 1 día) hasta la fecha
        de end, para garantizar que el checkpoint-semilla anterior a `start`
        (que puede caer en el día previo, cerca de medianoche) quede incluido.
        Degrada a estructuras vacías si no hay archivos.
        """
        start_ts_ms = int(start_ts_ms)
        end_ts_ms = int(end_ts_ms)
        dates = self._dates_for_range(start_ts_ms, end_ts_ms)

        # Bounds para predicate pushdown (FIX W2 — no leer el día entero a
        # memoria). Los checkpoints usan un lookback extra hacia atrás para
        # poder encontrar la semilla más reciente sin traer el día completo;
        # ver CHECKPOINT_LOOKBACK_MS (también resuelve FIX W1: un checkpoint
        # más viejo que el lookback queda afuera → se trata como STALE).
        # Los diffs necesitan el mismo piso que los checkpoints: si la semilla
        # cae hasta `CHECKPOINT_LOOKBACK_MS` antes de `start_ts_ms`, hacen
        # falta los diffs entre esa semilla y `start_ts_ms` para reconstruir
        # el book correctamente en el primer sample de la ventana.
        ckpt_lo = start_ts_ms - CHECKPOINT_LOOKBACK_MS

        diffs: list[dict] = []
        checkpoints: list[dict] = []
        for date_str in dates:
            # Dual-read per day: legacy `{date}.parquet` (if present) PLUS every
            # shard under `{date}/` (the recorder's per-flush layout). On deploy
            # day a frozen partial legacy file coexists with a growing shard
            # dir — both are merged seamlessly, no format flag.
            for path in self._candidate_files(self._diff_dir, date_str, ckpt_lo, end_ts_ms):
                diffs.extend(self._read_diff_file(path, ckpt_lo, end_ts_ms))
            for path in self._candidate_files(self._checkpoint_dir, date_str, ckpt_lo, end_ts_ms):
                checkpoints.extend(self._read_checkpoint_file(path, ckpt_lo, end_ts_ms))

        # Deterministic TOTAL order: diffs by (ts, u, U, pu) — `u` is Binance-
        # unique, so for real data this matches the previous (ts, u) order
        # bit-exact; extending the key only removes ties for degenerate/legacy
        # rows. Checkpoints by (ts, last_u), unchanged.
        diffs.sort(key=lambda d: (d["ts"], d["u"], d["U"], d["pu"]))
        checkpoints.sort(key=lambda c: (c["ts"], c["last_u"]))

        # Read-time dedup (adjacent after sort): the sharded writer may leave
        # duplicate rows across shards after a requeue caused by a partially
        # failed write. A duplicated diff is idempotent for book state
        # (absolute quantities) but would break the pu/prev_u sequence and
        # falsely raise `gap` — it is filtered here, not in the writer.
        diffs = self._drop_adjacent_duplicates(
            diffs,
            key=lambda d: (d["ts"], d["U"], d["u"], d["pu"]),
            payload=lambda d: (d["bids"], d["asks"]),
            label="diff",
        )
        checkpoints = self._drop_adjacent_duplicates(
            checkpoints,
            key=lambda c: (c["ts"], c["last_u"]),
            payload=lambda c: (c["bids"], c["asks"]),
            label="checkpoint",
        )

        checkpoint_times = [c["ts"] for c in checkpoints]
        # L21 puts the full interval straddling midnight in the arriving
        # report. Look ahead one report only; don't load future Parquet.
        next_day = (datetime.fromtimestamp(end_ts_ms / 1000, tz=timezone.utc).date()
                    + timedelta(days=1)).isoformat()
        declared = DeclaredDepthCuts(self._base_dir, [*dates, next_day], checkpoint_times)
        self._diffs = diffs
        self._reference_changes.clear()
        self._declared = declared if declared else None
        self._checkpoints = checkpoints
        self._ckpt_ts = checkpoint_times
        self._diff_ts = [d["ts"] for d in diffs]
        self._point_walk = None

    @staticmethod
    def _drop_adjacent_duplicates(rows: list[dict], key, payload=None,
                                  label: str = "") -> list[dict]:
        """Drop rows whose key equals the previous row's (list already sorted).

        W14: la semántica es keep-first SIEMPRE, pero un duplicado descartado
        cuyo `payload` difiere del conservado ya no es el caso benigno del
        requeue exacto — se cuenta y se loguea UNA sola vez por load()
        (rate-limit natural), sin cambiar qué fila se conserva.
        """
        out: list[dict] = []
        prev_key = None
        divergent = 0
        for row in rows:
            k = key(row)
            if k == prev_key:
                if payload is not None and out and payload(row) != payload(out[-1]):
                    divergent += 1
                continue
            prev_key = k
            out.append(row)
        if divergent:
            logger.warning(
                "DepthL2Reconstructor: %d duplicado(s) '%s' descartados con payload distinto "
                "al conservado (misma identidad, contenido divergente) — keep-first se mantiene, "
                "pero esto NO es un requeue exacto benigno; revisar la fuente",
                divergent, label,
            )
        return out

    def _candidate_files(self, base_dir: str, date_str: str,
                         lo_ts_ms: int, hi_ts_ms: int) -> list[str]:
        """Files to read for one day: legacy `{date}.parquet` + shards under
        `{date}/` whose filename timestamp range overlaps the query window.

        Shards with unparseable names are read anyway (the per-file predicate
        pushdown still bounds their rows); atomic-write temp files (`tmp*`)
        are always ignored.
        """
        paths: list[str] = []
        legacy = os.path.join(base_dir, f"{date_str}.parquet")
        if os.path.isfile(legacy):
            paths.append(legacy)
        day_dir = os.path.join(base_dir, date_str)
        if os.path.isdir(day_dir):
            try:
                names = sorted(os.listdir(day_dir))
            except OSError as exc:
                logger.warning(
                    "DepthL2Reconstructor: could not list %s (%s) — skipped", day_dir, exc
                )
                names = []
            for name in names:
                if not name.endswith(".parquet") or name.startswith("tmp"):
                    continue
                m = _SHARD_RANGE_RE.match(name)
                if m:
                    first_ts, last_ts = int(m.group(1)), int(m.group(2))
                    if last_ts < lo_ts_ms or first_ts > hi_ts_ms:
                        continue  # disjoint range → prune without opening the file
                paths.append(os.path.join(day_dir, name))
        return paths

    @staticmethod
    def _dates_for_range(start_ts_ms: int, end_ts_ms: int) -> list[str]:
        if end_ts_ms < start_ts_ms:
            start_ts_ms, end_ts_ms = end_ts_ms, start_ts_ms
        start_day = datetime.fromtimestamp(start_ts_ms / 1000, tz=timezone.utc).date() - timedelta(days=1)
        end_day = datetime.fromtimestamp(end_ts_ms / 1000, tz=timezone.utc).date()
        out: list[str] = []
        d = start_day
        while d <= end_day:
            out.append(d.strftime("%Y-%m-%d"))
            d += timedelta(days=1)
        return out

    def _read_diff_file(self, path: str, lo_ts_ms: int, hi_ts_ms: int) -> list[dict]:
        filters = [[("timestamp", ">=", lo_ts_ms), ("timestamp", "<=", hi_ts_ms)]]
        df = self._read_parquet_safe(path, filters=filters, lo_ts_ms=lo_ts_ms, hi_ts_ms=hi_ts_ms)
        if df is None or df.empty:
            return []
        rows: list[dict] = []
        for row in df.itertuples(index=False):
            m = row._asdict()
            bids = self._zip_levels(m.get("bid_prices"), m.get("bid_qtys"))
            asks = self._zip_levels(m.get("ask_prices"), m.get("ask_qtys"))
            pu = m.get("pu")
            rows.append({
                "ts": int(m.get("timestamp", 0) or 0),
                "U": int(m.get("U", 0) or 0),
                "u": int(m.get("u", 0) or 0),
                "pu": int(pu) if pu is not None and not pd.isna(pu) else -1,
                "bids": bids,
                "asks": asks,
            })
        return rows

    def _read_checkpoint_file(self, path: str, lo_ts_ms: int, hi_ts_ms: int) -> list[dict]:
        filters = [[("timestamp", ">=", lo_ts_ms), ("timestamp", "<=", hi_ts_ms)]]
        df = self._read_parquet_safe(path, filters=filters, lo_ts_ms=lo_ts_ms, hi_ts_ms=hi_ts_ms)
        if df is None or df.empty:
            return []
        rows: list[dict] = []
        for row in df.itertuples(index=False):
            m = row._asdict()
            bids = {p: q for p, q in self._zip_levels(m.get("bid_prices"), m.get("bid_qtys"))}
            asks = {p: q for p, q in self._zip_levels(m.get("ask_prices"), m.get("ask_qtys"))}
            last_u = m.get("last_u")
            rows.append({
                "ts": int(m.get("timestamp", 0) or 0),
                "last_u": int(last_u) if last_u is not None and not pd.isna(last_u) else -1,
                "bids": bids,
                "asks": asks,
            })
        return rows

    @staticmethod
    def _zip_levels(prices: Any, qtys: Any) -> list[tuple[float, float]]:
        if prices is None or qtys is None:
            return []
        return [(float(p), float(q)) for p, q in zip(list(prices), list(qtys))]

    @staticmethod
    def _read_parquet_safe(
        path: str,
        filters: list | None = None,
        lo_ts_ms: int | None = None,
        hi_ts_ms: int | None = None,
    ) -> pd.DataFrame | None:
        """Lee un Parquet diario con predicate pushdown acotado a [lo, hi].

        FIX W2: lee SOLO las filas dentro del rango (pyarrow filters) en vez
        del día entero (~864k diff rows / ~86k checkpoints) — evita
        multi-GB RAM + bloquear el event loop en una ventana de ≤20 min.
        Si el kwarg `filters` falla por cualquier motivo (versión de pyarrow,
        engine distinto, etc.), degrada graciosamente al read completo +
        filtro en memoria a los mismos bounds — nunca lanza excepción.
        """
        if not os.path.isfile(path):
            return None
        df: pd.DataFrame | None = None
        if filters is not None:
            try:
                df = pd.read_parquet(path, filters=filters)
            except Exception as exc:
                logger.debug(
                    "DepthL2Reconstructor: predicate pushdown falló en %s (%s) — fallback a read completo",
                    path, exc,
                )
                df = None
        if df is None:
            try:
                df = pd.read_parquet(path)
            except Exception as exc:  # archivo corrupto / ilegible → se saltea
                logger.warning("DepthL2Reconstructor: no se pudo leer %s (%s) — se ignora", path, exc)
                return None
            if lo_ts_ms is not None and hi_ts_ms is not None and "timestamp" in df.columns:
                df = df[(df["timestamp"] >= lo_ts_ms) & (df["timestamp"] <= hi_ts_ms)]
        for col in _LIST_COLS:
            if col in df.columns:
                df[col] = df[col].apply(lambda v: list(v) if v is not None else [])
        return df

    # ── Reconstrucción puntual ───────────────────────────────────────────────

    def _seed_checkpoint_index(self, target_ts_ms: int) -> int:
        """Índice del último checkpoint con ts <= target_ts_ms, o -1 si no hay."""
        # bisect_right sobre ts ordenados: primer índice con ts > target.
        idx = bisect.bisect_right(self._ckpt_ts, target_ts_ms) - 1
        return idx

    def _declared_availability(self, ts: int, checkpoint_index: int) -> tuple[int, bool]:
        """Return the eligible seed and whether a report masks this sample."""
        if self._declared is None:
            return checkpoint_index, False
        checkpoint_ts = self._ckpt_ts[checkpoint_index] if checkpoint_index >= 0 else -1
        # Explicit intervals remain meaningful even without a loaded seed.
        if self._declared.gap_at(ts, -1):
            return checkpoint_index, True
        if self._declared.cold_at(ts, checkpoint_ts):
            return -1, False
        return checkpoint_index, self._declared.gap_at(ts, checkpoint_ts)

    def has_reference_boundary(self, start_ts_ms: int, end_ts_ms: int) -> bool:
        """Detecta referencias discontinuas en (start, end], sin alterar el book.

        Opt-in para consumidores temporales. Una foto que no puede derivarse
        de la anterior mediante diffs completos corta la comparación, cualquiera
        sea la causa. No atribuye REST ni inventa cancelaciones del mercado.
        """
        if end_ts_ms <= start_ts_ms:
            return False
        if self._declared is not None and self._declared.crosses_boundary(start_ts_ms, end_ts_ms):
            return True
        first = self._seed_checkpoint_index(start_ts_ms)
        last = self._seed_checkpoint_index(end_ts_ms)
        if first == last:
            return False
        if first < 0:
            return False  # Primera referencia: no hay book previo para comparar.
        for index in range(first + 1, last + 1):
            checkpoint_ts = self._ckpt_ts[index]
            if self._declared is not None and self._declared.gap_at(checkpoint_ts, checkpoint_ts):
                continue  # Una referencia oculta (p. ej. carry a medianoche) no reinicia el book.
            if index not in self._reference_changes:
                self._reference_changes[index] = self._checkpoint_reference_changed(index)
            if self._reference_changes[index]:
                return True
        return False

    def _checkpoint_reference_changed(self, index: int) -> bool:
        previous, current = self._checkpoints[index - 1:index + 1]
        last_u = previous["last_u"]
        if last_u < 0 or current["last_u"] < last_u:
            return True  # Sin identidad suficiente, no probar continuidad.
        bids, asks = dict(previous["bids"]), dict(previous["asks"])
        for diff in self._iter_applicable_diffs(previous, current["ts"]):
            # Un diff posterior al checkpoint puede compartir su milisegundo.
            if diff["u"] > current["last_u"]:
                continue
            if diff["pu"] != last_u:
                return True
            self._apply_diff(bids, asks, diff)
            last_u = diff["u"]
        return (last_u != current["last_u"]
                or bids != current["bids"] or asks != current["asks"])

    def reconstruct_book_at(self, target_ts_ms: int) -> dict:
        """Reconstruye el book en `target_ts_ms`.

        Returns dict {bids, asks, ts, gap, checkpoint_ts}. bids/asks son dicts
        {price: qty} con claves ordenadas (determinismo). Si no hay checkpoint
        semilla, retorna book vacío con checkpoint_ts=-1. Un gap declarado
        también retorna book vacío, con checkpoint_ts=None si no hay checkpoint
        cargado: -1 se reserva para no_data en el consumidor Nautilus.
        """
        target_ts_ms = int(target_ts_ms)
        ci, declared_gap = self._declared_availability(target_ts_ms, self._seed_checkpoint_index(target_ts_ms))
        walk = self._point_walk
        self._point_walk = None  # Don't retain a partially advanced book on failure.
        if declared_gap:
            return _empty_book_result(target_ts_ms, self._ckpt_ts[ci] if ci >= 0 else None, gap=True)
        if ci < 0:
            return _empty_book_result(target_ts_ms, checkpoint_ts=-1, gap=False)

        cp = self._checkpoints[ci]
        if walk is None or walk.index != ci or (walk.ts is not None and target_ts_ms < walk.ts):
            walk = _PointWalk(ci, cp)
        # Keep the checkpoint's last_u filter even when resuming later in the
        # stream. prev_u checks continuity; it is not the eligibility filter.
        for d in self._iter_applicable_diffs(cp, target_ts_ms, after_ts=walk.ts):
            if walk.prev_u is not None and d["pu"] != -1 and d["pu"] != walk.prev_u:
                walk.gap = True
            self._apply_diff(walk.bids, walk.asks, d)
            walk.prev_u = d["u"]

        result = {
            "bids": walk.bids.snapshot(self._point_limit),
            "asks": walk.asks.snapshot(self._point_limit),
            "ts": target_ts_ms,
            "gap": walk.gap,
            "checkpoint_ts": int(cp["ts"]),
        }
        walk.ts = target_ts_ms
        self._point_walk = walk
        return result

    def _iter_applicable_diffs(self, cp: dict, target_ts_ms: int, *, after_ts: int | None = None):
        """Diffs a aplicar sobre el checkpoint `cp` hasta target, en orden.

        Guarda de secuencia: si el checkpoint trae `last_u >= 0`, se aplica todo
        diff con `u > last_u` (así los diffs same-ms ya plegados en el
        checkpoint se saltean por id, no por timestamp). Con `last_u == -1`
        (legacy/sin info) se cae al filtro por timestamp estricto (> cp.ts).
        En ambos casos el límite superior es `timestamp <= target_ts_ms`.
        """
        last_u = cp["last_u"]
        cp_ts = cp["ts"]
        # Ventana candidata por timestamp: [cp_ts, target]. Los diffs están
        # ordenados por (ts, u); recortamos por ts para no escanear todo.
        lo = (bisect.bisect_left(self._diff_ts, cp_ts) if after_ts is None
              else bisect.bisect_right(self._diff_ts, after_ts))
        hi = bisect.bisect_right(self._diff_ts, target_ts_ms)
        for i in range(lo, hi):
            d = self._diffs[i]
            if last_u >= 0:
                if d["u"] <= last_u:
                    continue
            else:
                if d["ts"] <= cp_ts:
                    continue
            yield d

    @staticmethod
    def _apply_diff(
        bids: dict[float, float] | _SortedBookSide,
        asks: dict[float, float] | _SortedBookSide,
        diff: dict,
    ) -> None:
        for price, qty in diff["bids"]:
            if qty == 0:
                bids.pop(price, None)
            else:
                bids[price] = qty
        for price, qty in diff["asks"]:
            if qty == 0:
                asks.pop(price, None)
            else:
                asks[price] = qty

    # ── Grilla reconstruida (walk-forward incremental) ───────────────────────

    def iter_reconstructed_grid(
        self,
        start_ts_ms: int,
        end_ts_ms: int,
        sample_interval_ms: int,
        bucket_size: float,
    ) -> list[dict]:
        """Reconstruye el book en una grilla temporal y lo bucketiza por lado.

        Cada columna = {"ts", "mid", "buckets": {bucket_price: {"bid","ask"}},
        "gap"}. Camina hacia adelante: siembra una vez desde el checkpoint más
        cercano y aplica diffs incrementalmente a medida que `ts` avanza,
        re-sembrando SOLO cuando cruza un checkpoint posterior (para que cada
        columna sea idéntica a un `reconstruct_book_at` independiente en ese ts).

        `mid` se computa desde el book CRUDO (best_bid/best_ask), no del
        bucketizado.
        """
        start_ts_ms = int(start_ts_ms)
        end_ts_ms = int(end_ts_ms)
        interval = int(sample_interval_ms)
        if interval <= 0:
            raise ValueError("sample_interval_ms debe ser > 0")
        if end_ts_ms < start_ts_ms:
            return []

        samples = list(range(start_ts_ms, end_ts_ms + 1, interval))
        columns: list[dict] = []

        bids: dict[float, float] = {}
        asks: dict[float, float] = {}
        seed_ci = -2          # -2 = aún no sembrado; -1 = sin checkpoint semilla
        diff_cursor = 0       # próximo índice de diff a considerar
        prev_u: int | None = None
        gap = False

        for sample_ts in samples:
            ci, declared_gap = self._declared_availability(sample_ts, self._seed_checkpoint_index(sample_ts))
            if declared_gap:
                columns.append({"ts": sample_ts, "mid": None, "buckets": {}, "gap": True})
                seed_ci = -2  # Nunca conservar el cursor/book de un segmento cortado.
                continue
            if ci != seed_ci:
                # Cruzamos a un checkpoint distinto → re-sembrar.
                seed_ci = ci
                gap = False
                if ci < 0:
                    prev_u = None
                    bids, asks = {}, {}
                    diff_cursor = bisect.bisect_left(self._diff_ts, start_ts_ms)
                else:
                    cp = self._checkpoints[ci]
                    bids = dict(cp["bids"])
                    asks = dict(cp["asks"])
                    # Sembrar prev_u con el last_u del checkpoint (si es
                    # válido) — mismo razonamiento que en `reconstruct_book_at`
                    # (FIX C1): sin esto, el primer diff aplicado tras el
                    # re-seed nunca se gap-checkea contra la secuencia del
                    # checkpoint.
                    prev_u = cp["last_u"] if cp["last_u"] >= 0 else None
                    # Cursor: primer diff con ts >= cp.ts (recorte grueso; la
                    # guarda fina por u/ts se aplica en el loop de abajo).
                    diff_cursor = bisect.bisect_left(self._diff_ts, cp["ts"])

            if ci >= 0:
                cp = self._checkpoints[ci]
                last_u = cp["last_u"]
                cp_ts = cp["ts"]
                n = len(self._diffs)
                while diff_cursor < n and self._diffs[diff_cursor]["ts"] <= sample_ts:
                    d = self._diffs[diff_cursor]
                    diff_cursor += 1
                    if last_u >= 0:
                        if d["u"] <= last_u:
                            continue
                    else:
                        if d["ts"] <= cp_ts:
                            continue
                    if prev_u is not None and d["pu"] != -1 and d["pu"] != prev_u:
                        gap = True
                    self._apply_diff(bids, asks, d)
                    prev_u = d["u"]

            mid = compute_mid(bids, asks)
            buckets = bucket_book(bids, asks, bucket_size)
            columns.append({
                "ts": int(sample_ts),
                "mid": mid,
                "buckets": buckets,
                "gap": bool(gap and ci >= 0),
            })

        return columns
