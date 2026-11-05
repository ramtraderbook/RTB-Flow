"""CS-03: durabilidad del flush final de aggressive orders en el apagado.

Protocolo de verificación (dos capas, misma superficie de código):

1. **Unidad in-process**: el helper ``shutdown_flush_aggressive_orders``
   extraído del lifespan de ``backend/main.py`` corre contra una ``Database``
   REAL (aiosqlite, SQLite en tmp) y un ``AggressiveOrderTracker`` REAL con un
   aggTrade sintético sembrado. Se verifica la fila con una conexión
   independiente posterior. Casos negativos: insert que falla (schema hostil
   con CHECK constraint) y escritura bloqueada (lock EXCLUSIVE desde otra
   conexión).

2. **Subprocess end-to-end**: la app ASGI sintética (mismo patrón que
   ``test_cooperative_backend.py`` CS-02a) invoca EL MISMO helper del lifespan
   real dentro del wrapper cooperativo REAL de Uvicorn. El recibo limpio del
   protocolo CS-02a solo puede emitirse si el persist final tuvo éxito.

Aislamiento (heredado de CS-02a): loopback-only, puertos efímeros, DB/marker
en tmp de pytest, env del hijo por whitelist (sin credenciales del repo — las
claves BINANCE_* requeridas por ``backend.config.Settings`` se inyectan como
dummies explícitos y jamás se usan: la app sintética no abre WS ni REST).
Cleanup del hijo SIEMPRE test-owned (nunca tocar PIDs ajenos).
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WRAPPER_PATH = REPO_ROOT / "scripts" / "cooperative_backend.py"

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# La importación in-process de backend.main (helper CS-03) dispara
# backend.config.Settings, que exige claves Binance: dummies locales del
# proceso de test, jamás secretos reales (el hijo subprocess hace su propia
# neutralización por whitelist en _child_env).
os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

# Trade sintético: 0.25 BTC >= WHALE (0.1), is_buyer_maker=False → BUY.
SYNTH_TRADE = {
    "timestamp": 1700000000000,
    "price": 65000.5,
    "quantity": 0.25,
    "is_buyer_maker": False,
}
SYNTH_ROW = (
    SYNTH_TRADE["timestamp"],
    SYNTH_TRADE["price"],
    SYNTH_TRADE["quantity"],
    "BUY",
    "WHALE",
)

# busy_timeout fijado por Database.connect() (PRAGMA busy_timeout=10000):
# fuente de verdad del caso "blocked write timeout" — el insert bloqueado
# espera EXACTAMENTE ese presupuesto antes de fallar.
DB_BUSY_TIMEOUT_MS = 10_000

# Whitelist de env para el hijo: NUNCA os.environ.copy() (evita fugar
# credenciales del repo). BINANCE_API_KEY/SECRET se inyectan como DUMMIES
# explícitos porque backend.config.Settings los exige al importar; la app
# sintética no abre ninguna conexión (ni WS ni REST), así que nunca se usan.
_CHILD_ENV_ALLOWLIST = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
)

# App ASGI sintética: mismo contrato HTTP que la de CS-02a, pero su lifespan
# corre el helper REAL de shutdown de backend.main con Database + Tracker
# REALES. La fila se siembra en startup; el flush + cierre de DB ocurren
# SOLO vía el helper en shutdown. El marker solo se escribe DESPUÉS de que el
# helper retorna sin error: si el persist falla, no hay marker ni
# shutdown.complete.
SYNTH_APP_SOURCE = '''
import json
import os
import sys

_REPO_ROOT = os.environ["RTB_REPO_ROOT"]
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from backend.engine.aggressive_orders import AggressiveOrderTracker
from backend.main import shutdown_flush_aggressive_orders
from backend.storage.database import Database

_components = {}


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                db = Database(os.environ["RTB_TEST_DB_PATH"])
                await db.connect()
                tracker = AggressiveOrderTracker()
                seeded = tracker.add(
                    {
                        "timestamp": 1700000000000,
                        "price": 65000.5,
                        "quantity": 0.25,
                        "is_buyer_maker": False,
                    }
                )
                assert seeded is not None, "synthetic seed trade must register"
                _components["db"] = db
                _components["tracker"] = tracker
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                # MISMO helper que el lifespan de producción (CS-03).
                await shutdown_flush_aggressive_orders(
                    _components["db"], _components["tracker"]
                )
                marker = os.environ["RTB_TEST_SHUTDOWN_MARKER"]
                with open(marker, "w", encoding="utf-8") as fh:
                    json.dump({"graceful": True}, fh)
                await send({"type": "lifespan.shutdown.complete"})
        return
    if scope["type"] == "http":
        body = b"ok"
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
'''


# ── Helpers de DB ────────────────────────────────────────────────────────────


def _create_hostile_db(db_path: Path) -> None:
    """Pre-crea ``aggressive_orders`` con un CHECK imposible.

    ``Database.connect()`` usa CREATE TABLE IF NOT EXISTS y el índice de la
    tabla solo referencia ``timestamp`` (que sí existe), así que el startup
    del hijo es verde; el INSERT final revienta con IntegrityError en el
    CHECK — fallo de persistencia REAL, sin mocks.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE aggressive_orders (
                timestamp INTEGER NOT NULL,
                price REAL NOT NULL,
                quantity REAL NOT NULL,
                side TEXT NOT NULL,
                category TEXT NOT NULL CHECK (category = 'IMPOSSIBLE')
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def _read_aggressive_rows(db_path: Path) -> list[tuple]:
    """Lee la tabla con una conexión INDEPENDIENTE (post-mortem)."""
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT timestamp, price, quantity, side, category FROM aggressive_orders"
        ).fetchall()
    finally:
        conn.close()


# ── Capa 1: unidad in-process del helper ─────────────────────────────────────


@pytest.mark.asyncio
async def test_helper_persists_pending_trade_and_closes_db(tmp_path):
    """Happy path: flush final persiste el aggTrade pendiente y cierra la DB."""
    from backend.engine.aggressive_orders import AggressiveOrderTracker
    from backend.main import shutdown_flush_aggressive_orders
    from backend.storage.database import Database

    db_path = tmp_path / "unit_happy.db"
    db = Database(str(db_path))
    await db.connect()
    tracker = AggressiveOrderTracker()
    assert tracker.add(SYNTH_TRADE) is not None, "seed trade must register"

    await shutdown_flush_aggressive_orders(db, tracker)

    assert db._conn is None, "helper must close the DB on success"
    assert _read_aggressive_rows(db_path) == [SYNTH_ROW], (
        "the pending synthetic aggTrade must be durably persisted"
    )
    # Protocolo snapshot+ack: tras el ack exitoso el buffer queda vacío.
    assert tracker.snapshot_pending() == [], "acked entries must be drained"
    # flush_pending() se consumió: un segundo flush no duplica filas.
    second = Database(str(db_path))
    tracker2 = AggressiveOrderTracker()
    await second.connect()
    try:
        await shutdown_flush_aggressive_orders(second, tracker2)
        assert _read_aggressive_rows(db_path) == [SYNTH_ROW]
    finally:
        if second._conn is not None:
            await second.close()


@pytest.mark.asyncio
async def test_helper_propagates_insert_failure_and_still_closes_db(tmp_path):
    """Fallo de persist: la excepción SE PROPAGA y la DB igual queda cerrada.

    Este es el contrato que reemplaza al ``except Exception: pass`` viejo: un
    recibo limpio jamás puede emitirse sobre un persist final fallido.
    """
    from backend.engine.aggressive_orders import AggressiveOrderTracker
    from backend.main import shutdown_flush_aggressive_orders
    from backend.storage.database import Database

    db_path = tmp_path / "unit_failure.db"
    _create_hostile_db(db_path)
    db = Database(str(db_path))
    await db.connect()
    tracker = AggressiveOrderTracker()
    assert tracker.add(SYNTH_TRADE) is not None

    with pytest.raises(sqlite3.IntegrityError):
        await shutdown_flush_aggressive_orders(db, tracker)

    assert db._conn is None, "helper must close the DB even when the insert fails"
    assert _read_aggressive_rows(db_path) == [], "failed insert must not leave rows"
    assert tracker.snapshot_pending(), (
        "pending MUST be retained on final-flush failure (snapshot+ack protocol)"
    )


@pytest.mark.asyncio
async def test_helper_never_force_aborts_a_blocked_write(tmp_path):
    """Escritura bloqueada: el helper ESPERA (no fuerza cierre ni aborto).

    Mientras otra conexión retiene el lock de escritura, el insert queda
    bloqueado dentro del busy_timeout de SQLite; el helper no lo cancela ni
    cierra la DB por debajo. Al liberar el lock, el persist completo termina
    en fila duradera.
    """
    from backend.engine.aggressive_orders import AggressiveOrderTracker
    from backend.main import shutdown_flush_aggressive_orders
    from backend.storage.database import Database

    db_path = tmp_path / "unit_blocked.db"
    db = Database(str(db_path))
    await db.connect()
    tracker = AggressiveOrderTracker()
    assert tracker.add(SYNTH_TRADE) is not None

    holder = sqlite3.connect(str(db_path))
    try:
        holder.execute("BEGIN IMMEDIATE")  # lock de escritura del test
        task = asyncio.create_task(shutdown_flush_aggressive_orders(db, tracker))
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=1.5)
        assert not task.done(), "blocked write must NOT be force-aborted"
        assert db._conn is not None, "blocked helper must not have closed the DB"
    finally:
        holder.rollback()
        holder.close()

    await asyncio.wait_for(task, timeout=DB_BUSY_TIMEOUT_MS / 1000 + 15)
    assert db._conn is None
    assert _read_aggressive_rows(db_path) == [SYNTH_ROW]


# ── Snapshot + ack-after-success (blocker 2) ─────────────────────────


class TestSnapshotAckProtocol:
    """Contrato del buffer pending: snapshot NO drena; ack remove SOLO el lote
    ackeado; los appends del event loop durante el ``await`` del insert se
    preservan (no se pisan entradas más nuevas)."""

    @staticmethod
    def _trade(ts: int) -> dict:
        return {
            "timestamp": ts,
            "price": 65000.5,
            "quantity": 0.25,
            "is_buyer_maker": False,
        }

    def test_snapshot_does_not_drain_and_ack_removes_only_snapshot(self):
        from backend.engine.aggressive_orders import AggressiveOrderTracker

        tracker = AggressiveOrderTracker()
        first = tracker.add(self._trade(1))
        snapshot = tracker.snapshot_pending()
        assert snapshot == [first]
        assert tracker.snapshot_pending() == [first], "snapshot NO drena el buffer"

        tracker.ack_flushed(snapshot)
        assert tracker.snapshot_pending() == [], "ack remueve el lote ackeado"

    def test_appends_during_await_are_preserved_after_ack(self):
        from backend.engine.aggressive_orders import AggressiveOrderTracker

        tracker = AggressiveOrderTracker()
        first = tracker.add(self._trade(1))
        snapshot = tracker.snapshot_pending()
        # Simula un append del event loop durante el ``await`` del insert.
        second = tracker.add(self._trade(2))
        tracker.ack_flushed(snapshot)
        remaining = tracker.snapshot_pending()
        assert remaining == [second], (
            "la entrada agregada durante el await debe seguir pendiente"
        )
        assert first not in remaining and second is not first

    def test_ack_of_empty_batch_is_noop(self):
        from backend.engine.aggressive_orders import AggressiveOrderTracker

        tracker = AggressiveOrderTracker()
        tracker.ack_flushed([])
        assert tracker.snapshot_pending() == []

    @staticmethod
    def _rows(db_path):
        conn = sqlite3.connect(str(db_path))
        try:
            return conn.execute(
                "SELECT timestamp, price, quantity, side, category FROM aggressive_orders"
            ).fetchall()
        finally:
            conn.close()

    @staticmethod
    def _rows_or_missing(db_path):
        """Como ``_rows`` pero retorna [] si la tabla no existe (post-glitch)."""
        conn = sqlite3.connect(str(db_path))
        try:
            return conn.execute(
                "SELECT timestamp, price, quantity, side, category FROM aggressive_orders"
            ).fetchall()
        except sqlite3.OperationalError as exc:
            assert "no such table" in str(exc)
            return []
        finally:
            conn.close()

    @pytest.mark.asyncio
    async def test_periodic_flush_transient_failure_then_recovery_real_sqlite(
        self, tmp_path
    ):
        """Fallo TRANSIENTE real de SQLite: la tabla desaparece detrás de la
        conexión viva (glitch/rollback externo). El flush periódico falla, el
        buffer pending se RETIENE (nunca se drenó antes del insert) y un flush
        posterior sobre una conexión recuperada persiste las filas exactamente
        una vez."""
        from backend.engine.aggressive_orders import AggressiveOrderTracker
        from backend.main import flush_aggressive_orders_once
        from backend.storage.database import Database

        db_path = tmp_path / "transient.db"
        db = Database(str(db_path))
        try:
            await db.connect()
            tracker = AggressiveOrderTracker()
            assert tracker.add(self._trade(1)) is not None
            assert tracker.add(self._trade(2)) is not None

            # Glitch real: la tabla desaparece por debajo de la conexión viva.
            raw = sqlite3.connect(str(db_path))
            try:
                raw.execute("DROP TABLE aggressive_orders")
                raw.commit()
            finally:
                raw.close()

            with pytest.raises(sqlite3.OperationalError):
                await flush_aggressive_orders_once(db, tracker)

            assert len(tracker.snapshot_pending()) == 2, (
                "fallo de insert: el lote DEBE seguir pendiente (snapshot+ack)"
            )
            assert self._rows_or_missing(db_path) == [], (
                "insert fallido no deja filas"
            )

            # Recuperación: la conexión glitchada se recicla (close) y una
            # conexión fresca recrea el schema; el flush triunfa.
            await db.close()
            recovered = Database(str(db_path))
            await recovered.connect()
            try:
                inserted = await flush_aggressive_orders_once(recovered, tracker)
                assert inserted == 2
                assert self._rows(db_path) == [
                    (1, 65000.5, 0.25, "BUY", "WHALE"),
                    (2, 65000.5, 0.25, "BUY", "WHALE"),
                ]
                assert tracker.snapshot_pending() == [], "ack tras éxito drena el lote"
                # Un flush adicional sin pendientes no re-inserta nada.
                assert await flush_aggressive_orders_once(recovered, tracker) == 0
                assert len(self._rows(db_path)) == 2
            finally:
                await recovered.close()
        finally:
            if db._conn is not None:
                await db.close()
    @pytest.mark.asyncio
    async def test_cancellation_during_final_flush_retains_pending_and_closes_db(self):
        """Cancelación durante el insert final: CancelledError SE PROPAGA, el
        buffer pending se RETIENE y la DB igual se cierra."""
        import asyncio

        from backend.engine.aggressive_orders import AggressiveOrderTracker
        from backend.main import shutdown_flush_aggressive_orders

        class CancelledInsertDB:
            def __init__(self):
                self.closed = False

            async def insert_aggressive_orders(self, orders):
                raise asyncio.CancelledError()

            async def close(self):
                self.closed = True

        db = CancelledInsertDB()
        tracker = AggressiveOrderTracker()
        assert tracker.add(self._trade(1)) is not None

        with pytest.raises(asyncio.CancelledError):
            await shutdown_flush_aggressive_orders(db, tracker)

        assert db.closed, "la DB se cierra incluso ante cancelación"
        assert tracker.snapshot_pending(), (
            "cancelación: el lote DEBE seguir pendiente (snapshot+ack)"
        )

    @pytest.mark.asyncio
    async def test_commit_ambiguity_can_duplicate_documented(self, tmp_path):
        """HONESTIDAD del protocolo (at-least-once): si el insert COMITEA pero
        el proceso muere/cancela ANTES del ack, el lote sigue pendiente y un
        flush posterior re-inserta las MISMAS filas (duplicado). Este test
        DOCUMENTA la ambigüedad de commit — el protocolo NO afirma
        exactly-once; la deduplicación queda fuera de contrato."""
        from backend.engine.aggressive_orders import AggressiveOrderTracker
        from backend.main import flush_aggressive_orders_once
        from backend.storage.database import Database

        db_path = tmp_path / "ambiguity.db"
        db = Database(str(db_path))
        await db.connect()
        tracker = AggressiveOrderTracker()
        assert tracker.add(self._trade(1)) is not None
        batch = tracker.snapshot_pending()

        # El insert comitea... y "crasheamos" antes del ack (no llamamos
        # ack_flushed): el lote sigue pendiente.
        await db.insert_aggressive_orders(batch)
        assert tracker.snapshot_pending() == [batch[0]], "sin ack: sigue pendiente"

        # Un flush posterior (misma superficie) re-inserta el lote pendiente.
        inserted = await flush_aggressive_orders_once(db, tracker)
        assert inserted == 1
        rows = self._rows(db_path)
        assert len(rows) == 2, (
            "commit-ambiguity: el reintento DUPLICA la fila (at-least-once, "
            "documentado — nunca reclamar exactly-once en silencio)"
        )
        await db.close()


# ── Capa 2: subprocess end-to-end (wrapper real + helper real) ────────────────


def _load_wrapper_module():
    """Carga el módulo del wrapper por ruta (scripts/ no es package)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("cooperative_backend", WRAPPER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def wrapper():
    return _load_wrapper_module()


@pytest.fixture(scope="module")
def app_dir(tmp_path_factory) -> Path:
    """App ASGI sintética importable, escrita en tmp (fuera del repo)."""
    directory = tmp_path_factory.mktemp("cooperative_lifespan_app")
    (directory / "synth_persistence_app.py").write_text(
        SYNTH_APP_SOURCE, encoding="utf-8"
    )
    return directory


def _child_env(token: str, db_path: Path, marker: Path | None) -> dict[str, str]:
    env = {key: os.environ[key] for key in _CHILD_ENV_ALLOWLIST if key in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # Neutralización de Settings (requiere claves) SIN heredar secretos:
    env["BINANCE_API_KEY"] = "test-dummy"
    env["BINANCE_API_SECRET"] = "test-dummy"
    env["RTB_BACKEND_STOP_TOKEN"] = token
    env["RTB_TEST_DB_PATH"] = str(db_path)
    env["RTB_REPO_ROOT"] = str(REPO_ROOT)
    env["RTB_TEST_SHUTDOWN_MARKER"] = str(marker or (db_path.parent / "unused_marker.json"))
    return env


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _launch(
    app_dir: Path,
    module_name: str,
    port: int,
    control_dir: Path,
    token: str,
    db_path: Path,
    marker: Path | None = None,
) -> subprocess.Popen:
    # Sin redirector: el handle Popen posee exactamente el runtime sintético.
    # La limpieza con kill/wait no deja un servidor descendiente sin dueño.
    from scripts.supervisor import _backend_python_executable
    env = _child_env(token, db_path, marker)
    executable = _backend_python_executable(env)
    cmd = [
        executable, "-X", "utf8", str(WRAPPER_PATH),
        "--app", f"{module_name}:app",
        "--app-dir", str(app_dir),
        "--host", "127.0.0.1",
        "--port", str(port),
        "--control-dir", str(control_dir),
    ]
    return subprocess.Popen(
        cmd,
        cwd=str(app_dir),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
    )


def _wait_http_ready(port: int, proc: subprocess.Popen, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{port}/"
    last_exc: Exception | None = None
    while time.time() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=10)
            text = (out + err).decode("utf-8", "replace")
            raise AssertionError(f"synthetic server exited early:\n{text}")
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, OSError) as exc:  # connection refused, etc.
            last_exc = exc
        time.sleep(0.15)
    raise AssertionError(f"synthetic server never became ready on {url}: {last_exc}")


class _Child:
    """Wrapper de subprocess con cleanup test-owned (mata si sigue vivo)."""

    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc = proc

    @property
    def pid(self) -> int:
        return self.proc.pid

    def is_alive(self) -> bool:
        return self.proc.poll() is None

    def wait_exit(self, timeout: float = 30.0) -> int:
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise AssertionError(
                "cooperative backend did not exit after stop request"
            ) from exc

    def output(self) -> str:
        out, err = self.proc.communicate(timeout=10)
        return (out + err).decode("utf-8", "replace")

    def cleanup(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)
        if self.proc.stdout is not None:
            self.proc.stdout.close()
        if self.proc.stderr is not None:
            self.proc.stderr.close()


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_cooperative_stop_persists_pending_aggtrade_before_receipt(
    wrapper, app_dir, tmp_path
):
    """El recibo limpio SOLO se emite con la fila ya persistida en SQLite."""
    control_dir = tmp_path / "control"
    db_path = tmp_path / "durability.db"
    marker = tmp_path / "shutdown_marker.json"
    token = secrets.token_hex(16)
    port = _free_port()
    child = _Child(
        _launch(app_dir, "synth_persistence_app", port, control_dir, token, db_path, marker)
    )
    try:
        _wait_http_ready(port, child.proc)
        wrapper.write_stop_request(control_dir, child.pid, token)
        returncode = child.wait_exit(timeout=90)

        assert returncode == 0, f"expected clean exit, got {returncode}:\n{child.output()}"
        receipt = wrapper.receipt_path(control_dir, child.pid)
        assert receipt.exists(), "clean cooperative stop must produce a receipt"
        data = _read_json(receipt)
        assert data["pid"] == child.pid
        assert data["token"] == token

        # Durabilidad: fila verificada desde conexión INDEPENDIENTE.
        assert _read_aggressive_rows(db_path) == [SYNTH_ROW], (
            "pending synthetic aggTrade must be persisted before the receipt"
        )
        # El marker (post-helper) precede al recibo: orden persist → receipt.
        assert marker.exists(), "lifespan shutdown (post-helper) never completed"
        assert _read_json(marker) == {"graceful": True}
        assert (
            marker.stat().st_mtime <= receipt.stat().st_mtime
        ), "receipt must be written after the final persist completed"
    finally:
        child.cleanup()


def test_failed_final_persist_yields_no_clean_receipt(wrapper, app_dir, tmp_path):
    """Insert final que falla ⇒ SIN recibo, SIN marker, exit no-cero."""
    control_dir = tmp_path / "control"
    db_path = tmp_path / "failure.db"
    marker = tmp_path / "shutdown_marker_failure.json"
    _create_hostile_db(db_path)
    token = secrets.token_hex(16)
    port = _free_port()
    child = _Child(
        _launch(app_dir, "synth_persistence_app", port, control_dir, token, db_path, marker)
    )
    try:
        _wait_http_ready(port, child.proc)
        wrapper.write_stop_request(control_dir, child.pid, token)
        returncode = child.wait_exit(timeout=90)

        assert returncode != 0, "failed final persist must NOT exit cleanly"
        assert not wrapper.receipt_path(
            control_dir, child.pid
        ).exists(), "failed final persist must NEVER produce a receipt"
        assert not marker.exists(), (
            "shutdown marker must not be written when the final persist fails"
        )
    finally:
        child.cleanup()


def test_blocked_write_not_force_stopped_until_busy_timeout(wrapper, app_dir, tmp_path):
    """Lock de escritura retenido: sin force-stop y sin recibo.

    Mientras el lock está retenido el hijo sigue VIVO (el wrapper nunca
    fuerza la parada); al vencer el busy_timeout de SQLite el insert falla,
    el lifespan termina en error y no hay recibo. Cleanup test-owned.
    """
    control_dir = tmp_path / "control"
    db_path = tmp_path / "blocked.db"
    marker = tmp_path / "shutdown_marker_blocked.json"
    token = secrets.token_hex(16)
    port = _free_port()
    child = _Child(
        _launch(app_dir, "synth_persistence_app", port, control_dir, token, db_path, marker)
    )
    try:
        _wait_http_ready(port, child.proc)

        holder = sqlite3.connect(str(db_path))
        try:
            holder.execute("BEGIN IMMEDIATE")  # lock de escritura del test
            wrapper.write_stop_request(control_dir, child.pid, token)
            time.sleep(2.5)  # < busy_timeout: el insert sigue bloqueado
            assert child.is_alive(), "blocked write must NOT be force-stopped"
            assert not wrapper.receipt_path(control_dir, child.pid).exists(), (
                "no receipt while the final write is still blocked"
            )

            # Retener el lock hasta vencer el busy_timeout: el insert falla.
            returncode = child.wait_exit(timeout=DB_BUSY_TIMEOUT_MS / 1000 + 30)
            assert returncode != 0, "busy-timeout failure must NOT exit cleanly"
            assert not wrapper.receipt_path(
                control_dir, child.pid
            ).exists(), "timed-out final persist must NEVER produce a receipt"
            assert not marker.exists()
        finally:
            holder.rollback()
            holder.close()
    finally:
        child.cleanup()
