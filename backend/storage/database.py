"""Capa de persistencia SQLite async con aiosqlite."""

from __future__ import annotations



import asyncio
import contextvars
import itertools
from contextlib import asynccontextmanager, closing
import json
import sqlite3
import time
from pathlib import Path

import aiosqlite

from backend_nautilus.campaign.schema import (
    CAMPAIGN_RECONCILE_TARGETS,
    CAMPAIGN_TABLES_DDL,
)
from backend.utils.logger import get_logger

logger = get_logger(__name__)

DB_PATH = "rtbflow.db"

CREATE_METRICS = """
CREATE TABLE IF NOT EXISTS metrics_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timeframe TEXT NOT NULL,
    timestamp INTEGER NOT NULL,
    delta REAL,
    delta_cumulative REAL,
    vwap REAL,
    buy_volume REAL,
    sell_volume REAL,
    oi REAL,
    oi_change REAL
);
"""

CREATE_AGGRESSIVE_ORDERS = """
CREATE TABLE IF NOT EXISTS aggressive_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp INTEGER NOT NULL,
    price REAL NOT NULL,
    quantity REAL NOT NULL,
    side TEXT NOT NULL,
    category TEXT NOT NULL
);
"""

CREATE_LIQUIDATIONS = """
CREATE TABLE IF NOT EXISTS liquidations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp INTEGER NOT NULL,
    price REAL NOT NULL,
    quantity REAL NOT NULL,
    side TEXT NOT NULL,
    value_usd REAL
);
"""

CREATE_SIGNAL_HISTORY = """
CREATE TABLE IF NOT EXISTS signal_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp INTEGER NOT NULL,
    strategy_name TEXT NOT NULL,
    signal_type TEXT NOT NULL,
    convergence_score INTEGER,
    market_mode TEXT,
    entry_price REAL,
    stop_loss_price REAL,
    take_profit_price REAL,
    position_size_pct REAL,
    risk_reward REAL,
    reason TEXT,
    raw_json TEXT
);
"""

# Columns a legacy on-disk signal_history (from an older build, pre-dating this
# repo's history) may lack. CREATE TABLE IF NOT EXISTS never adds columns to an
# existing table → INSERTs fail ("no column named ...") and signals are lost.
# _reconcile_columns() ADDs any missing one (all nullable, so safe on old rows).
# DRIFT GUARD: any column added to CREATE_SIGNAL_HISTORY must be added here too;
# test_migrated_legacy_matches_fresh_schema fails if they drift apart.
SIGNAL_HISTORY_ADDED_COLUMNS = {
    "convergence_score": "INTEGER",
    "market_mode": "TEXT",
    "entry_price": "REAL",
    "stop_loss_price": "REAL",
    "take_profit_price": "REAL",
    "position_size_pct": "REAL",
    "risk_reward": "REAL",
    "reason": "TEXT",
    "raw_json": "TEXT",
}

CREATE_BACKTEST_RUNS = """
CREATE TABLE IF NOT EXISTS backtest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp INTEGER NOT NULL,
    strategy_name TEXT NOT NULL,
    date_from TEXT NOT NULL,
    date_to TEXT NOT NULL,
    mode TEXT NOT NULL,
    initial_capital REAL,
    leverage INTEGER,
    total_trades INTEGER,
    win_rate REAL,
    profit_factor REAL,
    total_pnl REAL,
    total_pnl_pct REAL,
    max_drawdown_pct REAL,
    sharpe_ratio REAL,
    sortino_ratio REAL,
    sqn REAL,
    metrics_json TEXT,
    report_path TEXT
);
"""

CREATE_BACKTEST_TRADES = """
CREATE TABLE IF NOT EXISTS backtest_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    backtest_run_id INTEGER NOT NULL,
    trade_num INTEGER,
    strategy_name TEXT,
    direction TEXT,
    entry_time INTEGER,
    entry_price REAL,
    exit_time INTEGER,
    exit_price REAL,
    exit_reason TEXT,
    pnl_net REAL,
    pnl_pct REAL,
    convergence_score INTEGER,
    market_mode TEXT,
    duration_seconds REAL,
    FOREIGN KEY (backtest_run_id) REFERENCES backtest_runs(id)
);
"""

CREATE_VWAP_KLINES = """
CREATE TABLE IF NOT EXISTS vwap_daily_klines (
    timestamp_ms INTEGER PRIMARY KEY,
    open  REAL NOT NULL,
    high  REAL NOT NULL,
    low   REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL
);
"""

CREATE_VP_BAR_PROFILES = """
CREATE TABLE IF NOT EXISTS vp_bar_profiles (
    tf TEXT NOT NULL,
    bar_start_ms INTEGER NOT NULL,
    vpoc REAL NOT NULL,
    vah REAL NOT NULL,
    val REAL NOT NULL,
    total_volume REAL NOT NULL,
    profile_json TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (tf, bar_start_ms)
);
"""

CREATE_VP_NAKED_VPOCS = """
CREATE TABLE IF NOT EXISTS vp_naked_vpocs (
    price REAL NOT NULL,
    timeframe TEXT NOT NULL,
    date_formed TEXT NOT NULL,
    volume REAL NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (price, timeframe)
);
"""

# Cuántas barras cerradas se conservan por timeframe
VP_BAR_LIMITS: dict[str, int] = {"1h": 168, "4h": 42, "1D": 30, "1W": 52}

CREATE_OPEN_POSITION = """
CREATE TABLE IF NOT EXISTS open_position (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    strategy_name TEXT NOT NULL,
    direction TEXT NOT NULL,
    entry_price REAL NOT NULL,
    entry_time_ms REAL NOT NULL,
    initial_sl REAL NOT NULL,
    current_sl REAL NOT NULL,
    tp1_price REAL NOT NULL,
    tp2_price REAL,
    position_size_pct REAL NOT NULL,
    convergence_score INTEGER NOT NULL,
    trailing_activated INTEGER NOT NULL DEFAULT 0,
    highest_price REAL NOT NULL,
    lowest_price REAL NOT NULL,
    tp1_hit INTEGER NOT NULL DEFAULT 0,
    remaining_pct REAL NOT NULL DEFAULT 100.0,
    exit_config_json TEXT,
    saved_at INTEGER NOT NULL
);
"""

CREATE_AI_ANALYSIS_HISTORY = """
CREATE TABLE IF NOT EXISTS ai_analysis_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generated_at TEXT NOT NULL,
    model TEXT NOT NULL,
    provider TEXT NOT NULL,
    direction TEXT,
    confidence_overall TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    estimated_cost_usd REAL,
    latency_ms REAL,
    temperature REAL,
    analysis_json TEXT NOT NULL
);
"""

CREATE_PROBABILITY_BOOKS = """
CREATE TABLE IF NOT EXISTS probability_books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id TEXT NOT NULL UNIQUE,
    study_id TEXT NOT NULL,
    study_version TEXT NOT NULL,
    symbol TEXT NOT NULL,
    built_at TEXT NOT NULL,
    data_range TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    feature_hash TEXT NOT NULL,
    min_n INTEGER NOT NULL,
    book_path TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
"""

# JD Round 1 FIX 1 — nullable index-level mirror of `ProbabilityBook.
# live_prior_day_vp` (the finalized D-1 VA `runner.build_book()` now
# resolves and stores on the book artifact itself). Added post-creation via
# `_reconcile_columns` (same forward-only migration pattern as
# SIGNAL_HISTORY_ADDED_COLUMNS) so existing `probability_books` tables gain
# the columns without a destructive migration.
PROBABILITY_BOOKS_ADDED_COLUMNS = {
    "live_prior_day_vp_vah": "REAL",
    "live_prior_day_vp_val": "REAL",
    "live_prior_day_vp_vpoc": "REAL",
    "live_prior_day_vp_source_date": "TEXT",
}

CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_metrics_tf_ts ON metrics_history(timeframe, timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_orders_ts ON aggressive_orders(timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_liqs_ts ON liquidations(timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_signals_ts ON signal_history(timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_bt_runs_ts ON backtest_runs(timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_bt_trades_run ON backtest_trades(backtest_run_id);",
    "CREATE INDEX IF NOT EXISTS idx_vp_bars_tf_ts ON vp_bar_profiles(tf, bar_start_ms);",
    "CREATE INDEX IF NOT EXISTS idx_vwap_klines_ts ON vwap_daily_klines(timestamp_ms);",
    "CREATE INDEX IF NOT EXISTS idx_probability_books_study ON probability_books(study_id, created_at);",
]

class _WriteState:
    """Turno de escritura de una conexión aiosqlite (compartido por sus wrappers)."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.warned_adoption = False
        self.run_on_worker = None  # unguarded aiosqlite worker submit, when installed


class _WriteUnit:
    """Una unidad de escritura abierta; las tareas hijas la heredan por contextvar."""

    def __init__(self, state: _WriteState) -> None:
        self.state = state
        self.active = True
        self.aborted = False
        self.started = False
        self.finalized = False  # set on the worker once its commit actually ran
        self.owner_task = asyncio.current_task()


class _SavepointScope:
    """A nested write (SAVEPOINT); child tasks created inside it inherit it."""

    def __init__(self, unit: _WriteUnit, parent: "_SavepointScope | None") -> None:
        self.unit = unit
        self.parent = parent
        self.failed = False

    def rolled_back(self, state: "_WriteState") -> bool:
        # Walk every ancestor: an inner scope may belong to another connection.
        scope = self
        while scope is not None:
            if scope.failed and scope.unit.state is state:
                return True
            scope = scope.parent
        return False


# One open unit per connection: a unit on another database must not hide this one.
_WRITE_UNIT: contextvars.ContextVar = contextvars.ContextVar("rtb_write_unit", default=None)


def _unit_for(state: "_WriteState") -> "_WriteUnit | None":
    units = _WRITE_UNIT.get()
    return units.get(state) if units else None
_WRITE_SCOPE: contextvars.ContextVar = contextvars.ContextVar("rtb_write_scope", default=None)
_SAVEPOINT_CONTROL: contextvars.ContextVar = contextvars.ContextVar("rtb_savepoint_control", default=False)
# A plain SQLITE_BUSY that spent at least this long inside SQLite already waited
# in the busy handler for another writer; a faster one is a reader-first conflict
# (SQLite skips the busy handler when a read is open on this connection).
_BUSY_HANDLER_WAITED_S = 1.0
_CURSOR_ONLY_OPERATIONS = ("close", "fetchone", "fetchmany", "fetchall")
_SAVEPOINT_ROLLED_BACK = "write from a rolled-back savepoint: its child task cannot write"
_SAVEPOINT_IDS = itertools.count(1)


def _write_state(conn) -> _WriteState:
    state = getattr(conn, "_rtb_write_state", None)
    if not isinstance(state, _WriteState):  # also ignores test doubles' auto-attributes
        state = _WriteState()
        setattr(conn, "_rtb_write_state", state)
        if isinstance(conn, aiosqlite.Connection):
            _guard_worker_operations(conn, state)
    return state


def _guard_worker_operations(conn, state: _WriteState) -> None:
    # Check on the worker, atomically with the queued statement. Cursor and
    # connection calls share this hook; SQL prefix classification is not needed.
    original = conn._execute
    state.run_on_worker = original

    async def execute(fn, *args, **kwargs):
        def timed():
            # Record the time spent inside SQLite (not in the queue) for BEGIN retries.
            started = time.monotonic()  # I/O pacing only; never reaches indicator output
            try:
                return fn(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                exc.rtb_sqlite_seconds = time.monotonic() - started
                raise

        scope = _WRITE_SCOPE.get()
        # Fail closed: every operation but reading or closing an existing *cursor*
        # (not the connection) is checked: execute, execute_insert, execute_fetchall, ...
        cursor_only = (getattr(fn, "__name__", "") in _CURSOR_ONLY_OPERATIONS
                       and isinstance(getattr(fn, "__self__", None), sqlite3.Cursor))
        may_write = not cursor_only
        if may_write and scope is not None and not _SAVEPOINT_CONTROL.get() and scope.rolled_back(state):
            # Checked at enqueue time: a statement queued before ROLLBACK TO is
            # undone by it (FIFO); one queued after must not join the outer unit.
            raise RuntimeError(_SAVEPOINT_ROLLED_BACK)
        unit = _unit_for(state)
        if unit is None or not unit.started:
            return await original(timed)

        # Every statement of a task that inherited the unit (owner or child, while
        # the body runs or after it) is decided here, on the worker, in FIFO order
        # with the unit's own statements, commit and rollback. Event-loop flags can
        # lag behind a cancelled statement that is still queued.
        def guarded():
            if cursor_only:  # reading or closing a cursor cannot write; it must not mask an error
                return timed()
            if unit.aborted:
                raise RuntimeError("write unit aborted: SQLite rolled back the transaction")
            if unit.finalized:  # committed: a child that outlives it runs on its own
                return timed()
            if not conn.in_transaction:
                unit.aborted = True
                raise RuntimeError("write unit aborted: SQLite rolled back the transaction")
            try:
                return timed()
            finally:
                if not conn.in_transaction:
                    unit.aborted = True

        return await original(guarded)

    conn._execute = execute


async def _busy_timeout_s(conn) -> float | None:
    """The connection's configured busy timeout in seconds (None for test doubles)."""
    if not isinstance(conn, aiosqlite.Connection):
        return None
    try:
        cursor = await conn.execute("PRAGMA busy_timeout")
        try:
            row = await cursor.fetchone()
        finally:
            await cursor.close()
        value = next(iter(row.values())) if isinstance(row, dict) else row[0]
        return float(value) / 1000.0
    except asyncio.CancelledError:
        raise
    except Exception:  # any row factory or lookup failure: keep the fixed threshold
        return None


def _busy_handler_waited(spent_s: float, timeout_s: float | None) -> bool:
    """Whether a plain SQLITE_BUSY already spent the connection's busy wait.

    With no busy handler (timeout 0) nothing was waited, so a retry only costs
    the short backoff. Otherwise half the configured timeout (capped at
    _BUSY_HANDLER_WAITED_S) separates a full wait from an immediate reader-first BUSY.
    """
    if timeout_s is None:
        return spent_s >= _BUSY_HANDLER_WAITED_S
    if timeout_s <= 0:
        return False
    return spent_s >= min(_BUSY_HANDLER_WAITED_S, timeout_s / 2)


async def _begin_immediate(conn) -> None:
    # Retry only conflicts SQLite's busy handler did not wait for, before any part
    # of the write body has run: a stale WAL read snapshot, a same-connection
    # table lock, or a BUSY returned at once because a read is open on this
    # connection (SQLite skips the busy handler then). A BUSY that took the busy
    # timeout already waited for another writer: fail instead of waiting again.
    timeout_s: float | None = None
    timeout_read = False
    for delay in (0.02, 0.05, 0.10, None):
        started = time.monotonic()  # fallback only: I/O pacing, never indicator output
        try:
            await conn.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0)
            primary = code & 0xff
            # Prefer the time measured on the worker: queue time is not busy waiting.
            in_sqlite = getattr(exc, "rtb_sqlite_seconds", None)
            spent = in_sqlite if in_sqlite is not None else time.monotonic() - started
            if primary == sqlite3.SQLITE_BUSY and code != sqlite3.SQLITE_BUSY_SNAPSHOT and not timeout_read:
                timeout_s, timeout_read = await _busy_timeout_s(conn), True
            waited = _busy_handler_waited(spent, timeout_s)
            retryable = (code == sqlite3.SQLITE_BUSY_SNAPSHOT or primary == sqlite3.SQLITE_LOCKED
                         or (primary == sqlite3.SQLITE_BUSY and not waited))
            if delay is None or not retryable or conn.in_transaction:
                raise
            await asyncio.sleep(delay)


async def _commit_unless_aborted(conn, state: _WriteState, unit: _WriteUnit) -> None:
    """Commit on the worker after every queued statement, including cancelled ones.

    A cancelled await does not cancel its queued statement: a rollback it causes
    is only visible once the worker reaches the commit, so check there.
    """
    if state.run_on_worker is None:  # test doubles without the aiosqlite worker
        await conn.commit()
        unit.finalized = True
        return

    def commit():
        if unit.aborted or not conn.in_transaction:
            unit.aborted = True
            raise RuntimeError("write unit aborted: SQLite rolled back the transaction")
        conn._conn.commit()
        unit.finalized = True

    await state.run_on_worker(commit)


async def _rollback_unguarded(conn, state: _WriteState) -> None:
    # _finish runs this in a task that inherits the failed unit; bypass the child guard.
    if state.run_on_worker is None:
        await conn.rollback()
    else:
        await state.run_on_worker(conn._conn.rollback)


async def _rollback_to(conn, name: str) -> None:
    token = _SAVEPOINT_CONTROL.set(True)  # this task only: the scope is already marked failed
    try:
        await conn.execute(f"ROLLBACK TO {name}")
        await conn.execute(f"RELEASE {name}")
    finally:
        _SAVEPOINT_CONTROL.reset(token)


def _is_closed_error(exc: BaseException) -> bool:
    return (isinstance(exc, ValueError) and str(exc) == "no active connection") or (
        isinstance(exc, sqlite3.ProgrammingError) and str(exc) == "Cannot operate on a closed database."
    )


async def _finish(operation, *, closed_ok: bool = False) -> None:
    """Termina commit/rollback aunque la tarea se cancele en el medio."""
    cleanup = asyncio.create_task(operation())
    cancelled = False
    while not cleanup.done():
        try:
            # wait() never raises the cleanup's own error: it is inspected below.
            await asyncio.wait({cleanup})
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        # Cancellation wins: the caller's rollback still runs, and a cleanup
        # error must not turn a cancelled task into a failed one.
        if not cleanup.cancelled():
            cleanup.exception()
        raise asyncio.CancelledError
    try:
        cleanup.result()
    except BaseException as exc:
        if not (closed_ok and _is_closed_error(exc)):
            raise


@asynccontextmanager
async def shared_write_transaction(conn):
    """Camino único de escritura de una conexión aiosqlite (ver Database.write_transaction)."""
    state = _write_state(conn)
    unit = _unit_for(state)
    inherited = unit
    if inherited is not None and inherited.aborted:
        raise RuntimeError("write unit aborted: SQLite rolled back the transaction")
    inherited_scope = _WRITE_SCOPE.get()
    if inherited_scope is not None and inherited_scope.rolled_back(state):
        raise RuntimeError(_SAVEPOINT_ROLLED_BACK)
    if unit is not None and unit.state is state and unit.active:
        if unit.aborted:
            raise RuntimeError("write unit aborted: SQLite rolled back the transaction")
        if asyncio.current_task() is not unit.owner_task:
            raise RuntimeError("write from a child task while its parent holds the write unit; await it outside the unit")
        name = f"rtb_sp_{next(_SAVEPOINT_IDS)}"
        await conn.execute(f"SAVEPOINT {name}")
        scope = _SavepointScope(unit, _WRITE_SCOPE.get())
        scope_token = _WRITE_SCOPE.set(scope)
        try:
            try:
                yield conn
            except BaseException:
                scope.failed = True  # before ROLLBACK TO is queued (see the guard)
                if not conn.in_transaction:
                    unit.aborted = True
                if unit.aborted:
                    raise
                try:
                    await _finish(lambda: _rollback_to(conn, name), closed_ok=True)
                except sqlite3.OperationalError as exc:
                    if "no such savepoint" not in str(exc).lower():
                        raise
                    unit.aborted = True
                except RuntimeError:
                    # A statement still queued when the body failed aborted the unit
                    # first: the outer unit fails anyway, keep the body's original error.
                    if not unit.aborted:
                        raise
                raise
            if unit.aborted or not conn.in_transaction:
                unit.aborted = True
                raise RuntimeError("write unit aborted: SQLite rolled back the transaction")
            try:
                await _finish(lambda: conn.execute(f"RELEASE {name}"))
            except BaseException:
                # The nested unit reported failure: its writes must not be committed
                # later by the outer unit. Fail the whole unit closed.
                scope.failed = True
                unit.aborted = True
                raise
        finally:
            _WRITE_SCOPE.reset(scope_token)
        return
    async with state.lock:
        # A child that outlived its unit waited for this lock: if that unit
        # failed, it must not start a fresh one and commit on its own.
        if inherited is not None and inherited.aborted:
            raise RuntimeError("write unit aborted: SQLite rolled back the transaction")
        unit = _WriteUnit(state)
        token = _WRITE_UNIT.set({**(_WRITE_UNIT.get() or {}), state: unit})
        try:
            try:
                if not conn.in_transaction:
                    await _begin_immediate(conn)
                elif not state.warned_adoption:
                    logger.warning("Adopting an already open shared-connection write transaction")
                    state.warned_adoption = True
                unit.started = True
                try:
                    yield conn
                finally:
                    unit.active = False
                if unit.aborted:
                    raise RuntimeError("write unit aborted: SQLite rolled back the transaction") from None
                await _finish(lambda: _commit_unless_aborted(conn, state, unit))
            except BaseException:
                unit.active = False
                if not unit.finalized:  # cancellation after a real commit is not a failure
                    unit.aborted = True  # children that outlive a failed unit must not autocommit
                # FIFO on the worker: even a cancelled queued statement runs
                # before this rollback, regardless of in_transaction now.
                await _finish(lambda: _rollback_unguarded(conn, state), closed_ok=True)
                raise
        finally:
            unit.active = False
            _WRITE_UNIT.reset(token)


class Database:
    """Gestiona la conexión y operaciones sobre SQLite de forma asíncrona."""

    def __init__(self, db_path: str = DB_PATH) -> None:
        self._path = db_path
        self._conn: aiosqlite.Connection | None = None

    @property
    def _write_lock(self) -> asyncio.Lock | None:
        """Candado de escritura de la conexión actual (compartido por sus wrappers)."""
        if self._conn is not None:
            self._last_write_state = _write_state(self._conn)
        state = getattr(self, "_last_write_state", None)
        return None if state is None else state.lock

    @asynccontextmanager
    async def write_transaction(self):
        """Serializa escrituras de la conexión compartida y garantiza commit o rollback.

        - Un candado por conexión: todos los Database que envuelven la misma conexión
          (p. ej. el worker del Generator) comparten turno.
        - La unidad externa abre con BEGIN IMMEDIATE y hace COMMIT al final; si falla o
          se cancela, encola un ROLLBACK (FIFO detrás de cualquier sentencia en cola).
        - Una escritura anidada en la misma tarea usa SAVEPOINT. Una tarea hija que
          escribe mientras la unidad está abierta falla; después espera su turno.
        """
        if self._conn is None:
            raise RuntimeError("Database no conectada")
        self._last_write_state = _write_state(self._conn)
        async with shared_write_transaction(self._conn) as conn:
            yield conn

    async def connect(self) -> None:
        """Abre la conexión y crea las tablas si no existen."""
        self._conn = await aiosqlite.connect(self._path)
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        # Piso de 10000ms compartido con el lado sqlite3 sincrono de
        # `backend_nautilus/campaign/store.py` -- ambos runtimes escriben el
        # mismo `rtbflow.db`; spec campaign-persistence "Both connection
        # paths use WAL and a busy timeout" (design.md D-6).
        #
        # OJO -- efecto TRANSVERSAL deliberado: esta PRAGMA se aplica a la
        # UNICA conexion aiosqlite compartida por TODO `backend/` (metrics,
        # signal_history, backtest_runs, etc.), no solo a las tablas de
        # campana. Antes de esto, cualquier escritor bajo contencion fallaba
        # RAPIDO con `OperationalError("database is locked")`; ahora puede
        # bloquear hasta 10s. Es intencional y requerido por la spec de
        # arriba -- ahora que `CampaignStore` (otro runtime, otro proceso)
        # tambien escribe este archivo, fail-fast ya no es seguro. No es un
        # accidente ni una regresion de latencia no vista.
        await self._conn.execute("PRAGMA busy_timeout=10000;")
        await self._create_tables()
        logger.info("SQLite conectado: %s", self._path)

    async def connect_existing(self) -> None:
        """Open Data's existing schema without creating or migrating tables."""
        path = Path(self._path).resolve()
        if not path.is_file():
            raise RuntimeError(f"Lab database does not exist: {path}; initialize with Data")
        uri = path.as_uri() + "?mode=rw"
        try:
            self._conn = await aiosqlite.connect(uri, uri=True)
            await self._conn.execute("PRAGMA busy_timeout=10000;")
            # Inspect Data-owned schema before allowing Generator migrations.
            required = {
                "ai_analysis_history": set("id generated_at model provider direction confidence_overall input_tokens output_tokens estimated_cost_usd latency_ms temperature analysis_json".split()),
                "signal_history": set("id timestamp strategy_name signal_type".split()) | set(SIGNAL_HISTORY_ADDED_COLUMNS),
                "probability_books": set("id book_id study_id study_version symbol built_at data_range code_hash feature_hash min_n book_path created_at".split()) | set(PROBABILITY_BOOKS_ADDED_COLUMNS),
            }
            # Let SQLite interpret the trusted canonical DDL, including multiple
            # columns per line and table constraints, in a private database.
            with closing(sqlite3.connect(':memory:')) as canonical:
                for ddl in CAMPAIGN_TABLES_DDL:
                    canonical.execute(ddl)
                tables = canonical.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
                ).fetchall()
                for (table,) in tables:
                    # StageRunStore creates this table lazily on older Data DBs.
                    if table != 'campaign_stage_runs':
                        required[table] = {
                            row[1] for row in canonical.execute(f'PRAGMA table_info("{table}")')
                        }
            for table, added in CAMPAIGN_RECONCILE_TARGETS:
                if table != 'campaign_stage_runs':
                    required[table].update(added)
            for table, columns in required.items():
                async with self._conn.execute(
                    "SELECT type FROM sqlite_master WHERE name = ?", (table,)
                ) as cursor:
                    obj = await cursor.fetchone()
                if obj is None or obj[0] != 'table':
                    raise RuntimeError(f"Lab database schema incomplete: {table} must be a table; initialize with Data")
                async with self._conn.execute(f"PRAGMA table_info({table})") as cursor:
                    actual = {row[1] for row in await cursor.fetchall()}
                missing = sorted(columns - actual)
                if missing:
                    raise RuntimeError(f"Lab database schema incomplete: {table} missing columns: {', '.join(missing)}; initialize with Data")
            await self._conn.execute("PRAGMA journal_mode=WAL;")
            logger.info("SQLite Lab conectado: %s", self._path)
        except BaseException:
            await self.close()
            raise

    async def _create_tables(self) -> None:
        """Crea tablas e índices si no existen."""
        assert self._conn is not None
        # Startup schema reconciliation runs before this connection is shared.
        for stmt in [
            CREATE_METRICS, CREATE_AGGRESSIVE_ORDERS, CREATE_LIQUIDATIONS,
            CREATE_SIGNAL_HISTORY, CREATE_BACKTEST_RUNS, CREATE_BACKTEST_TRADES,
            CREATE_VWAP_KLINES, CREATE_VP_BAR_PROFILES, CREATE_VP_NAKED_VPOCS,
            CREATE_OPEN_POSITION, CREATE_AI_ANALYSIS_HISTORY,
            CREATE_PROBABILITY_BOOKS,
            *CAMPAIGN_TABLES_DDL,
        ]:
            await self._conn.execute(stmt)
        # Reconcile columns for tables whose schema grew after first creation.
        await self._reconcile_columns("signal_history", SIGNAL_HISTORY_ADDED_COLUMNS)
        await self._reconcile_columns("probability_books", PROBABILITY_BOOKS_ADDED_COLUMNS)
        # Capa de gobierno de campanas (design.md D-6, spec campaign-persistence
        # "Additive-Only Table Creation") -- fuente unica de DDL en
        # `backend_nautilus/campaign/schema.py`, ejecutada identica aca.
        for table, added_columns in CAMPAIGN_RECONCILE_TARGETS:
            await self._reconcile_columns(table, added_columns)
        for idx in CREATE_INDEXES:
            await self._conn.execute(idx)
        await self._conn.commit()

    async def _reconcile_columns(self, table: str, expected: dict[str, str]) -> None:
        """Add any missing (nullable) column to an existing table — lightweight
        forward-only migration. ``table``/``expected`` are code constants, never
        user input, so the f-string interpolation carries no injection risk."""
        assert self._conn is not None
        async with self._conn.execute(f"PRAGMA table_info({table})") as cur:
            existing = {row[1] for row in await cur.fetchall()}  # row[1] = name
        for col, coltype in expected.items():
            if col not in existing:
                try:
                    await self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {col} {coltype}"
                    )
                except sqlite3.OperationalError as e:
                    # Another connection migrating the same file first (rare race
                    # on concurrent first-connect). Tolerate the duplicate only;
                    # re-raise anything else.
                    if "duplicate column" not in str(e).lower():
                        raise
                    continue
                logger.info("Migración DB: +columna %s.%s (%s)", table, col, coltype)

    async def close(self) -> None:
        """Cierra la conexión a la base de datos."""
        if self._conn:
            await self._conn.close()
            self._conn = None
            logger.info("SQLite desconectado")

    async def insert_metrics(self, timeframe: str, data: dict) -> None:
        """Inserta métricas de un periodo cerrado.

        Args:
            timeframe: Clave del timeframe (ej. '5m').
            data: Diccionario con los campos del periodo.
        """
        assert self._conn is not None
        async with self.write_transaction() as conn:
            await conn.execute(
                """
                INSERT INTO metrics_history
                    (timeframe, timestamp, delta, delta_cumulative, vwap,
                     buy_volume, sell_volume, oi, oi_change)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timeframe,
                    data.get("timestamp", 0),
                    data.get("delta"),
                    data.get("delta_cumulative"),
                    data.get("vwap"),
                    data.get("buy_volume"),
                    data.get("sell_volume"),
                    data.get("oi"),
                    data.get("oi_change"),
                ),
            )

    async def insert_aggressive_orders(self, orders: list[dict]) -> None:
        """Inserta lote de órdenes agresivas.

        Args:
            orders: Lista de dicts con campos timestamp, price, quantity, side, category.
        """
        if not orders:
            return
        assert self._conn is not None
        async with self.write_transaction() as conn:
            await conn.executemany(
                "INSERT INTO aggressive_orders (timestamp, price, quantity, side, category) VALUES (?, ?, ?, ?, ?)",
                [
                    (o["timestamp"], o["price"], o["quantity"], o["side"], o["category"])
                    for o in orders
                ],
            )

    async def insert_liquidations(self, liqs: list[dict]) -> None:
        """Inserta lote de liquidaciones.

        Args:
            liqs: Lista de dicts con campos timestamp, price, quantity, side, value_usd.
        """
        if not liqs:
            return
        assert self._conn is not None
        async with self.write_transaction() as conn:
            await conn.executemany(
                "INSERT INTO liquidations (timestamp, price, quantity, side, value_usd) VALUES (?, ?, ?, ?, ?)",
                [
                    (l["timestamp"], l["price"], l["quantity"], l["side"], l["value_usd"])
                    for l in liqs
                ],
            )

    async def insert_signal(self, signal) -> None:
        """Guarda una señal de trading en la base de datos."""

        raw = {}
        if signal.evaluation:
            raw = {
                "required_met": signal.evaluation.required_met,
                "optional_met": signal.evaluation.optional_met,
            }
        async with self.write_transaction() as conn:
            await conn.execute(
                """
                INSERT INTO signal_history (
                    timestamp, strategy_name, signal_type, convergence_score,
                    market_mode, entry_price, stop_loss_price, take_profit_price,
                    position_size_pct, risk_reward, reason, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(signal.timestamp),
                    signal.strategy_name,
                    signal.type.value,
                    signal.convergence_score,
                    signal.market_mode,
                    signal.entry_price,
                    signal.stop_loss,
                    signal.take_profit,
                    signal.position_size_pct,
                    signal.risk_reward,
                    signal.evaluation.reason if signal.evaluation else None,
                    json.dumps(raw, default=str),
                ),
            )

    async def get_signal_history(self, limit: int = 50) -> list:
        """Retorna el historial de señales."""
        async with self._conn.execute(
            "SELECT * FROM signal_history ORDER BY timestamp DESC LIMIT ?", (limit,)
        ) as cursor:
            rows = await cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [dict(zip(cols, row)) for row in rows]

    async def insert_backtest_run(self, config, metrics: dict, report_path: str) -> int:
        """Guarda los resultados de un backtest. Retorna el ID del run."""

        assert self._conn is not None
        async with self.write_transaction() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO backtest_runs (
                    timestamp, strategy_name, date_from, date_to, mode,
                    initial_capital, leverage, total_trades, win_rate, profit_factor,
                    total_pnl, total_pnl_pct, max_drawdown_pct, sharpe_ratio,
                    sortino_ratio, sqn, metrics_json, report_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(time.time() * 1000),
                    config.strategy_name or "unknown",
                    config.date_from,
                    config.date_to,
                    config.mode,
                    config.initial_capital,
                    config.leverage,
                    metrics.get("total_trades", 0),
                    metrics.get("win_rate", 0),
                    metrics.get("profit_factor", 0),
                    metrics.get("total_pnl", 0),
                    metrics.get("total_pnl_pct", 0),
                    metrics.get("max_drawdown_pct", 0),
                    metrics.get("sharpe_ratio", 0),
                    metrics.get("sortino_ratio", 0),
                    metrics.get("sqn", 0),
                    json.dumps(metrics, default=str),
                    report_path,
                ),
            )
        return cursor.lastrowid

    async def insert_backtest_trades(self, run_id: int, trades: list) -> None:
        """Guarda los trades de un backtest."""
        if not trades:
            return
        assert self._conn is not None
        rows = []
        for t in trades:
            rows.append((
                run_id,
                t.id,
                t.strategy_name,
                t.direction,
                int(t.entry_time) if t.entry_time else None,
                t.entry_price,
                int(t.exit_time) if t.exit_time else None,
                t.exit_price,
                t.exit_reason,
                t.pnl_net,
                t.pnl_pct,
                t.convergence_score,
                t.market_mode,
                t.duration_seconds,
            ))
        async with self.write_transaction() as conn:
            await conn.executemany(
                """
                INSERT INTO backtest_trades (
                    backtest_run_id, trade_num, strategy_name, direction,
                    entry_time, entry_price, exit_time, exit_price, exit_reason,
                    pnl_net, pnl_pct, convergence_score, market_mode, duration_seconds
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

    async def get_backtest_runs(self, limit: int = 20) -> list:
        """Retorna historial de backtest runs."""
        assert self._conn is not None
        async with self._conn.execute(
            """
            SELECT id, timestamp, strategy_name, date_from, date_to, mode,
                   initial_capital, leverage, total_trades, win_rate, profit_factor,
                   total_pnl, total_pnl_pct, max_drawdown_pct, sharpe_ratio, sqn, report_path
            FROM backtest_runs ORDER BY timestamp DESC LIMIT ?
            """,
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [dict(zip(cols, row)) for row in rows]

    async def get_backtest_run(self, run_id: int) -> dict | None:
        """Retorna un backtest run completo con métricas."""
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT * FROM backtest_runs WHERE id = ?", (run_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cursor.description]
            result = dict(zip(cols, row))
    
            if result.get("metrics_json"):
                result["metrics"] = json.loads(result["metrics_json"])
            return result

    async def get_backtest_trades(self, run_id: int) -> list:
        """Retorna todos los trades de un backtest run."""
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT * FROM backtest_trades WHERE backtest_run_id = ? ORDER BY trade_num",
            (run_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [dict(zip(cols, row)) for row in rows]

    # ── VWAP daily klines cache ─────────────────────────────────────────────

    async def save_vwap_klines(self, klines: list[dict]) -> None:
        """Guarda klines diarias en bulk (INSERT OR REPLACE por timestamp_ms)."""
        if not klines:
            return
        assert self._conn is not None
        async with self.write_transaction() as conn:
            await conn.executemany(
                """
                INSERT OR REPLACE INTO vwap_daily_klines
                    (timestamp_ms, open, high, low, close, volume)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (k["timestamp_ms"], k["open"], k["high"], k["low"], k["close"], k["volume"])
                    for k in klines
                ],
            )

    async def save_vwap_kline(self, kline: dict) -> None:
        """Guarda una sola kline diaria (al cierre de barra 1D)."""
        await self.save_vwap_klines([kline])

    async def load_vwap_klines(self, limit: int = 365) -> list[dict]:
        """Carga las últimas N klines diarias, ordenadas de más antigua a más reciente."""
        assert self._conn is not None
        async with self._conn.execute(
            """
            SELECT timestamp_ms, open, high, low, close, volume
            FROM vwap_daily_klines
            ORDER BY timestamp_ms DESC LIMIT ?
            """,
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
        # Revertir para tener orden ASC (más antigua primero)
        return [
            {"timestamp_ms": r[0], "open": r[1], "high": r[2],
             "low": r[3], "close": r[4], "volume": r[5]}
            for r in reversed(rows)
        ]

    async def cleanup_vwap_klines(self) -> None:
        """Mantiene solo las últimas 365 klines diarias."""
        assert self._conn is not None
        async with self.write_transaction() as conn:
            await conn.execute(
                """
                DELETE FROM vwap_daily_klines
                WHERE timestamp_ms NOT IN (
                    SELECT timestamp_ms FROM vwap_daily_klines
                    ORDER BY timestamp_ms DESC LIMIT 365
                )
                """
            )

    # ── Volume Profile persistence ──────────────────────────────────────────

    async def save_vp_bar(self, bar: dict) -> None:
        """Guarda o actualiza el perfil de una barra cerrada."""

        assert self._conn is not None
        async with self.write_transaction() as conn:
            await conn.execute(
                """
                INSERT OR REPLACE INTO vp_bar_profiles
                    (tf, bar_start_ms, vpoc, vah, val, total_volume, profile_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bar["tf"],
                    bar["bar_start_ms"],
                    bar["vpoc"],
                    bar["vah"],
                    bar["val"],
                    bar["total_volume"],
                    json.dumps(bar.get("profile", [])),
                    int(time.time() * 1000),
                ),
            )

    async def cleanup_vp_bars(self) -> None:
        """Elimina barras antiguas manteniendo solo los últimos N por timeframe."""
        assert self._conn is not None
        async with self.write_transaction() as conn:
            for tf, limit in VP_BAR_LIMITS.items():
                await conn.execute(
                    """
                    DELETE FROM vp_bar_profiles
                    WHERE tf = ? AND bar_start_ms NOT IN (
                        SELECT bar_start_ms FROM vp_bar_profiles
                        WHERE tf = ? ORDER BY bar_start_ms DESC LIMIT ?
                    )
                    """,
                    (tf, tf, limit),
                )

    async def load_vp_bar_profiles(self) -> list[dict]:
        """Carga los perfiles de barras cerradas para restaurar el estado del VP."""

        assert self._conn is not None
        rows: list[dict] = []
        for tf, limit in VP_BAR_LIMITS.items():
            async with self._conn.execute(
                """
                SELECT tf, bar_start_ms, vpoc, vah, val, total_volume, profile_json
                FROM vp_bar_profiles
                WHERE tf = ?
                ORDER BY bar_start_ms DESC LIMIT ?
                """,
                (tf, limit),
            ) as cursor:
                for row in await cursor.fetchall():
                    rows.append({
                        "tf": row[0],
                        "bar_start_ms": row[1],
                        "vpoc": row[2],
                        "vah": row[3],
                        "val": row[4],
                        "total_volume": row[5],
                        "profile": json.loads(row[6]),
                    })
        return rows

    async def save_vp_naked_vpoc(self, vpoc: dict) -> None:
        """Persiste un nuevo naked VPOC."""

        assert self._conn is not None
        async with self.write_transaction() as conn:
            await conn.execute(
                """
                INSERT OR IGNORE INTO vp_naked_vpocs
                    (price, timeframe, date_formed, volume, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    vpoc["price"],
                    vpoc["timeframe"],
                    vpoc["date_formed"],
                    vpoc["volume"],
                    int(time.time() * 1000),
                ),
            )

    async def delete_vp_naked_vpocs(self, entries: list[dict]) -> None:
        """Elimina naked VPOCs que fueron tocados por el precio."""
        if not entries:
            return
        assert self._conn is not None
        async with self.write_transaction() as conn:
            await conn.executemany(
                "DELETE FROM vp_naked_vpocs WHERE price = ? AND timeframe = ?",
                [(e["price"], e["timeframe"]) for e in entries],
            )

    async def load_vp_naked_vpocs(self) -> list[dict]:
        """Carga todos los naked VPOCs activos."""
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT price, timeframe, date_formed, volume FROM vp_naked_vpocs"
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            {"price": r[0], "timeframe": r[1], "date_formed": r[2], "volume": r[3]}
            for r in rows
        ]

    # ── Persistencia de posición abierta (crash recovery) ──────────────────────

    async def save_open_position(self, position) -> None:
        """Persiste el estado completo de la posición abierta en SQLite.

        Usa id=1 siempre (solo puede haber una posición activa a la vez).
        Si ya existía una fila, la reemplaza (INSERT OR REPLACE).

        Args:
            position: Instancia de OpenPosition del exit_manager.
        """


        assert self._conn is not None

        exit_config_json = None
        if position.exit_config is not None:
            try:
                from dataclasses import asdict
                exit_config_json = json.dumps(asdict(position.exit_config))
            except Exception:
                exit_config_json = None

        async with self.write_transaction() as conn:
            await conn.execute(
                """
                INSERT OR REPLACE INTO open_position (
                    id, strategy_name, direction, entry_price, entry_time_ms,
                    initial_sl, current_sl, tp1_price, tp2_price,
                    position_size_pct, convergence_score,
                    trailing_activated, highest_price, lowest_price,
                    tp1_hit, remaining_pct, exit_config_json, saved_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    position.strategy_name,
                    position.direction,
                    position.entry_price,
                    position.entry_time_ms,
                    position.initial_sl,
                    position.current_sl,
                    position.tp1_price,
                    position.tp2_price,
                    position.position_size_pct,
                    position.convergence_score,
                    int(position.trailing_activated),
                    position.highest_price,
                    position.lowest_price,
                    int(position.tp1_hit),
                    position.remaining_pct,
                    exit_config_json,
                    int(time.time() * 1000),
                ),
            )

    async def clear_open_position(self) -> None:
        """Elimina la posición persistida (llamar al cerrarla)."""
        assert self._conn is not None
        async with self.write_transaction() as conn:
            await conn.execute("DELETE FROM open_position WHERE id = 1")

    async def load_open_position(self) -> dict | None:
        """Carga la posición persistida al arrancar el backend.

        Returns:
            Dict con todos los campos de OpenPosition, o None si no había posición.
        """


        assert self._conn is not None
        async with self._conn.execute(
            "SELECT * FROM open_position WHERE id = 1"
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return None
            cols = [d[0] for d in cursor.description]
            data = dict(zip(cols, row))

        # Convertir enteros de vuelta a bool
        data["trailing_activated"] = bool(data["trailing_activated"])
        data["tp1_hit"] = bool(data["tp1_hit"])

        # Deserializar exit_config si existe
        if data.get("exit_config_json"):
            try:
                data["exit_config"] = json.loads(data["exit_config_json"])
            except Exception:
                data["exit_config"] = None
        else:
            data["exit_config"] = None
        data.pop("exit_config_json", None)

        return data

    async def get_metrics_history(
        self, timeframe: str, limit: int = 100
    ) -> list[dict]:
        """Recupera historial de métricas para un timeframe.

        Args:
            timeframe: Clave del timeframe.
            limit: Número máximo de registros.

        Returns:
            Lista de dicts con los datos históricos.
        """
        assert self._conn is not None
        async with self._conn.execute(
            """
            SELECT timeframe, timestamp, delta, delta_cumulative, vwap,
                   buy_volume, sell_volume, oi, oi_change
            FROM metrics_history
            WHERE timeframe = ?
            ORDER BY timestamp DESC
            LIMIT ?
            """,
            (timeframe, limit),
        ) as cursor:
            rows = await cursor.fetchall()

        keys = [
            "timeframe", "timestamp", "delta", "delta_cumulative",
            "vwap", "buy_volume", "sell_volume", "oi", "oi_change",
        ]
        return [dict(zip(keys, row)) for row in rows]

    # ── AI Analysis History ─────────────────────────────────────────────────

    async def save_ai_analysis(self, analysis: dict) -> int:
        """Persiste un análisis AI en SQLite (solo INSERT, sin prune).

        El recorte del historial se delega a :meth:`prune_ai_analysis_history`,
        que el caller debe invocar SOLO después de validar que el análisis es
        aceptado (post-save token check). Esto evita que un prune prematuro
        elimine filas válidas cuando la fila insertada resulta stale y se
        rollbackea.

        Args:
            analysis: Dict completo del análisis (resultado de AIAnalysisModule).

        Returns:
            El ``lastrowid`` de la fila insertada, útil para rollback selectivo
            via :meth:`delete_ai_analysis_by_id` si el resultado queda stale.
        """
        if self._conn is None:
            raise RuntimeError("Database no conectada — llama connect() antes de save_ai_analysis()")
        usage = analysis.get("llm_usage", {})
        executive = analysis.get("executive", {})
        confidence_metadata = analysis.get("confidence_metadata", {})
        # Excluir campos pesados del JSON persistido (snapshot ~750 indicadores, dom_analysis,
        # persistent_walls con las listas completas de muros del historial de profundidad).
        # Se reconstruyen en memoria al cargar desde el módulo; no son necesarios en historial.
        # Mantener sincronizado con `AIAnalysisModule.get_analysis_history()`: si un campo
        # pesado se excluye del listado en memoria pero no de acá, la vista persistida y la
        # vista en memoria divergen en tamaño sin que nada lo advierta.
        #
        # NO agregar `scorecard_anchor` a esta lista. Es el reemplazo deliberado y
        # liviano de `snapshot` (dos campos: precio de referencia y timestamp) y es lo
        # ÚNICO que le permite al scorecard emitir un veredicto después de un reinicio
        # del backend. Excluirlo devuelve el bug de "SIN_DATOS tras cada restart".
        slim = {
            k: v for k, v in analysis.items()
            if k not in (
                "snapshot", "dom_analysis", "persistent_walls",
                "used_indicators", "omitted_indicators",
            )
        }
        async with self.write_transaction() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO ai_analysis_history (
                    generated_at, model, provider, direction, confidence_overall,
                    input_tokens, output_tokens, estimated_cost_usd, latency_ms,
                    temperature, analysis_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    analysis.get("generated_at", ""),
                    usage.get("model", ""),
                    usage.get("provider", ""),
                    executive.get("direction"),
                    confidence_metadata.get("overall"),
                    usage.get("input_tokens"),
                    usage.get("output_tokens"),
                    usage.get("estimated_cost_usd"),
                    usage.get("latency_ms"),
                    usage.get("temperature"),
                    json.dumps(slim, default=str),
                ),
            )
            inserted_id: int = cursor.lastrowid
        return inserted_id

    async def prune_ai_analysis_history(self, limit: int = 10) -> int:
        """Recorta ai_analysis_history conservando solo las últimas ``limit`` filas.

        Debe llamarse SOLO después de que el caller haya validado que la fila
        recién insertada es aceptada (post-save token check). Si se llama antes
        y la fila insertada resulta stale, se perderían filas válidas.

        Args:
            limit: Cantidad de filas más recientes a conservar (default 10).

        Returns:
            Cantidad de filas eliminadas.
        """
        if self._conn is None:
            raise RuntimeError("Database no conectada — llama connect() antes de prune_ai_analysis_history()")
        async with self.write_transaction() as conn:
            cursor = await conn.execute(
                """
                DELETE FROM ai_analysis_history
                WHERE id NOT IN (
                    SELECT id FROM ai_analysis_history
                    ORDER BY id DESC LIMIT ?
                )
                """,
                (limit,),
            )
            deleted: int = cursor.rowcount
        return deleted

    async def delete_ai_analysis_by_id(self, row_id: int) -> None:
        """Elimina una fila específica de ai_analysis_history por su ID.

        Uso: rollback selectivo cuando un análisis se persistió pero el token
        de generación fue invalidado antes de actualizar el estado en memoria.

        Args:
            row_id: El ``lastrowid`` retornado por :meth:`save_ai_analysis`.
        """
        if self._conn is None:
            raise RuntimeError("Database no conectada — llama connect() antes de delete_ai_analysis_by_id()")
        async with self.write_transaction() as conn:
            await conn.execute(
                "DELETE FROM ai_analysis_history WHERE id = ?", (row_id,)
            )

    async def load_ai_analysis_history(self) -> list[dict]:
        """Carga los últimos 10 análisis AI ordenados del más reciente al más antiguo."""
        if self._conn is None:
            raise RuntimeError("Database no conectada — llama connect() antes de load_ai_analysis_history()")
        async with self._conn.execute(
            """
            SELECT id, generated_at, model, provider, direction,
                   confidence_overall, input_tokens, output_tokens,
                   estimated_cost_usd, latency_ms, temperature, analysis_json
            FROM ai_analysis_history
            ORDER BY id DESC LIMIT 10
            """
        ) as cursor:
            rows = await cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            result = []
            for row in rows:
                entry = dict(zip(cols, row))
                if entry.get("analysis_json"):
                    try:
                        entry["analysis"] = json.loads(entry["analysis_json"])
                    except Exception:
                        entry["analysis"] = None
                entry.pop("analysis_json", None)
                result.append(entry)
            return result

    # ── Probability Books index (Setup Probability Engine) ─────────────────
    # Mirrors the `ai_analysis_history` save/load/prune shape above. The JSON
    # artifact itself is owned by `backend/probability/book_store.py` (pure
    # stdlib, never imports nautilus_trader) — this table is only a
    # cheap/queryable metadata INDEX over those files (design.md Decision F).
    # Previous books are NEVER pruned by this table; `prune_probability_books`
    # exists for symmetry with `ai_analysis_history` but callers keep the
    # default `limit` generous (books stay comparable across data ranges/code
    # versions — locked product decision, spec.md "Manual On-Demand Book
    # Builds").

    async def save_probability_book_index(self, entry: dict) -> int:
        """Persiste una fila de índice para un Probability Book ya escrito
        en disco por `book_store.save_book()` (solo INSERT).

        Args:
            entry: dict con `book_id, study_id, study_version, symbol,
                built_at, data_range, code_hash, feature_hash, min_n,
                book_path`, y opcionalmente `live_prior_day_vp` (dict con
                `vah, val, vpoc, source_date` — `ProbabilityBook.
                live_prior_day_vp.to_dict()`, `None` si el book no lo trae).

        Returns:
            El ``lastrowid`` de la fila insertada.
        """
        if self._conn is None:
            raise RuntimeError(
                "Database no conectada — llama connect() antes de save_probability_book_index()"
            )
        live_vp = entry.get("live_prior_day_vp") or {}
        async with self.write_transaction() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO probability_books (
                    book_id, study_id, study_version, symbol, built_at,
                    data_range, code_hash, feature_hash, min_n, book_path,
                    created_at, live_prior_day_vp_vah, live_prior_day_vp_val,
                    live_prior_day_vp_vpoc, live_prior_day_vp_source_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(book_id) DO NOTHING
                """,
                (
                    entry["book_id"],
                    entry["study_id"],
                    entry["study_version"],
                    entry["symbol"],
                    entry["built_at"],
                    entry["data_range"],
                    entry["code_hash"],
                    entry["feature_hash"],
                    entry["min_n"],
                    entry["book_path"],
                    int(entry.get("created_at") or int(time.time() * 1000)),
                    live_vp.get("vah"),
                    live_vp.get("val"),
                    live_vp.get("vpoc"),
                    live_vp.get("source_date"),
                ),
            )
            inserted_id: int = cursor.lastrowid
        return inserted_id

    @staticmethod
    def _row_to_probability_book_index_dict(cols: list[str], row: tuple) -> dict:
        """R2-6: reconstructs the nested `live_prior_day_vp` dict from the
        4 flat `live_prior_day_vp_*` columns — mirrors `_index_entry_from_book`
        (`backend/api/research_routes.py`) so the DB-index path of
        `GET /api/research/books` carries `live_prior_day_vp` consistently
        with the filesystem fallback, instead of silently omitting it."""
        d = dict(zip(cols, row))
        vah = d.pop("live_prior_day_vp_vah", None)
        val = d.pop("live_prior_day_vp_val", None)
        vpoc = d.pop("live_prior_day_vp_vpoc", None)
        source_date = d.pop("live_prior_day_vp_source_date", None)
        d["live_prior_day_vp"] = (
            {"vah": vah, "val": val, "vpoc": vpoc, "source_date": source_date}
            if vah is not None and val is not None and vpoc is not None
            else None
        )
        return d

    async def load_probability_books_index(self, study_id: str | None = None) -> list[dict]:
        """Lista el índice de Probability Books, más reciente primero.
        `study_id=None` devuelve todos los studies.

        JD Round 1 FIX 7: ordena por ``built_at`` (derivado de ``date_to``,
        NUNCA wall-clock — `runner.py`), NO ``id DESC`` (orden de inserción).
        El fallback de filesystem (`research_routes._list_books_for_study`)
        ya ordena por ``built_at`` — con ``id DESC`` ambos paths podían
        discrepar sobre cuál es el book "más reciente" (ej. un book con
        ``date_to`` más nuevo indexado ANTES que uno más viejo, por orden de
        llegada de los build jobs).

        R2-6: el SELECT incluye las 4 columnas ``live_prior_day_vp_*`` que
        ``save_probability_book_index`` ya escribe — antes se omitían acá,
        así que este path (a diferencia del fallback de filesystem) nunca
        exponía ``live_prior_day_vp`` en ``GET /api/research/books``."""
        if self._conn is None:
            raise RuntimeError(
                "Database no conectada — llama connect() antes de load_probability_books_index()"
            )
        query = """
            SELECT id, book_id, study_id, study_version, symbol, built_at,
                   data_range, code_hash, feature_hash, min_n, book_path,
                   created_at, live_prior_day_vp_vah, live_prior_day_vp_val,
                   live_prior_day_vp_vpoc, live_prior_day_vp_source_date
            FROM probability_books
        """
        params: tuple = ()
        if study_id is not None:
            query += " WHERE study_id = ?"
            params = (study_id,)
        query += " ORDER BY built_at DESC, id DESC"
        async with self._conn.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            cols = [d[0] for d in cursor.description]
            return [self._row_to_probability_book_index_dict(cols, row) for row in rows]

    async def get_probability_book_index(self, book_id: str) -> dict | None:
        """Fila de índice de un `book_id` puntual, o `None` si no existe
        (mirrors spec.md "Unknown book_id returns 404" at the API layer).

        R2-6: incluye las mismas 4 columnas ``live_prior_day_vp_*`` que
        `load_probability_books_index` — ver docstring de arriba."""
        if self._conn is None:
            raise RuntimeError(
                "Database no conectada — llama connect() antes de get_probability_book_index()"
            )
        async with self._conn.execute(
            """
            SELECT id, book_id, study_id, study_version, symbol, built_at,
                   data_range, code_hash, feature_hash, min_n, book_path,
                   created_at, live_prior_day_vp_vah, live_prior_day_vp_val,
                   live_prior_day_vp_vpoc, live_prior_day_vp_source_date
            FROM probability_books
            WHERE book_id = ?
            """,
            (book_id,),
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return None
            cols = [d[0] for d in cursor.description]
            return self._row_to_probability_book_index_dict(cols, row)

    async def prune_probability_books_index(self, study_id: str, limit: int = 200) -> int:
        """Recorta el índice de `probability_books` para un `study_id`,
        conservando solo las últimas ``limit`` filas más recientes.

        NO borra los archivos JSON en disco (esos los administra
        `book_store.py`/el operador) — solo el índice SQLite. Default
        generoso (200): los books previos deben seguir siendo comparables
        (spec.md "Manual On-Demand Book Builds").
        """
        if self._conn is None:
            raise RuntimeError(
                "Database no conectada — llama connect() antes de prune_probability_books_index()"
            )
        async with self.write_transaction() as conn:
            cursor = await conn.execute(
                """
                DELETE FROM probability_books
                WHERE study_id = ? AND id NOT IN (
                    SELECT id FROM probability_books
                    WHERE study_id = ?
                    ORDER BY id DESC LIMIT ?
                )
                """,
                (study_id, study_id, limit),
            )
            deleted: int = cursor.rowcount
        return deleted
