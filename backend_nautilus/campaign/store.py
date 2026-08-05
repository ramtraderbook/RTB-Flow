"""Persistencia sincrona (sqlite3) de la capa de gobierno de campanas
(design.md D-6; spec `campaign-persistence`).

Corre bajo AMBOS runtimes de Python del repo: el runtime legacy (donde
`aiosqlite` esta instalado, ver `backend/storage/database.py`), y
`.venv-nautilus` (`aiosqlite` NO esta instalado ahi) -- mismo precedente que
`backend_nautilus/generator/nautilus_batch_worker.py:52-57`. `_open_db`
replica ese patron: WAL + `busy_timeout>=10000ms` + `row_factory`.

`CampaignStore.compare_and_swap_transition` es el primitivo CAS (G6, design.md
D-2) que `machine.py` (fuera del alcance de este slice) usara para cada
entrypoint que muta estado: UPDATE condicional atomico + INSERT del log
append-only en la MISMA transaccion, o `StaleStateError` sin escritura
parcial si el snapshot ya no matchea. Un timeout de lock bajo WAL se traduce
a `StoreBusyError`; cualquier otro `OperationalError` (ej. schema sin
inicializar) se propaga crudo -- `StoreBusyError` esta reservado a la
condicion transitoria que su contrato documenta (errors.py), nunca a un
fallo permanente. Cualquier excepcion dentro de la transaccion revierte el
`BEGIN IMMEDIATE` antes de propagar (nunca queda una transaccion abierta).

REGLA DE IMPORTS (design.md, tabla de capas): SOLO stdlib + `campaign.errors`
+ `campaign.schema` -- nunca fastapi, aiosqlite, nautilus_trader ni `backend/`.

Este modulo no lee reloj ni fuente aleatoria: `ts_ms` SIEMPRE lo provee el
caller (spec `campaign-state-machine` "No Clock, No Random Source").
"""

from __future__ import annotations

import sqlite3
from types import TracebackType

from backend_nautilus.campaign.errors import StaleStateError, StoreBusyError
from backend_nautilus.campaign.schema import (
    CAMPAIGN_RECONCILE_TARGETS,
    CAMPAIGN_TABLES_DDL,
)

_DEFAULT_BUSY_TIMEOUT_MS = 10000

# Substrings del mensaje de `sqlite3.OperationalError` que identifican una
# condicion de lock/busy genuina y transitoria (candidata a `StoreBusyError`).
# Cualquier otro `OperationalError` (ej. "no such table" por schema sin
# inicializar) es un error PERMANENTE y NO debe mapearse a `StoreBusyError`
# -- cuyo contrato documentado (errors.py) es estrictamente busy_timeout
# expirado; un driver con politica de retry-on-busy reintentaria un error de
# schema para siempre si lo mal-tipamos aca.
_BUSY_MESSAGE_MARKERS = ("database is locked", "database is busy")


def _is_busy_error(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).lower()
    return any(marker in message for marker in _BUSY_MESSAGE_MARKERS)


def _open_db(db_path: str, *, busy_timeout_ms: int = _DEFAULT_BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    """Abre una conexion sqlite3 con WAL + `busy_timeout` + `row_factory`.

    Modo autocommit (`isolation_level=None`): el store controla las
    transacciones explicitamente con `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK`
    en vez de dejar que el driver las infiera -- necesario para que el CAS
    (design.md D-2) sea una unica transaccion atomica de punta a punta.
    """
    conn = sqlite3.connect(
        db_path, timeout=busy_timeout_ms / 1000.0, isolation_level=None
    )
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)};")
    conn.row_factory = sqlite3.Row
    return conn


class CampaignStore:
    """Acceso sincrono a las tablas de campana sobre `rtbflow.db`.

    `busy_timeout_ms` acepta override SOLO por testabilidad (los tests de
    `StoreBusyError` necesitan un timeout corto para no bloquear varios
    segundos); el default (10000ms) cumple el piso de la spec.
    """

    def __init__(self, db_path: str, *, busy_timeout_ms: int = _DEFAULT_BUSY_TIMEOUT_MS) -> None:
        self._db_path = db_path
        self._busy_timeout_ms = busy_timeout_ms
        self._conn = _open_db(db_path, busy_timeout_ms=busy_timeout_ms)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "CampaignStore":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def ensure_schema(self) -> None:
        """Crea las 5 tablas (si faltan) + reconcilia columnas aditivas.

        Idempotente: correrlo dos veces es un no-op (`CREATE TABLE IF NOT
        EXISTS` + `ALTER TABLE ADD COLUMN` solo si la columna falta).
        """
        for ddl in CAMPAIGN_TABLES_DDL:
            self._conn.execute(ddl)
        for table, added_columns in CAMPAIGN_RECONCILE_TARGETS:
            self._reconcile_columns(table, added_columns)
        self._conn.commit()

    def _reconcile_columns(self, table: str, expected: dict[str, str]) -> None:
        """Espejo sincrono de `Database._reconcile_columns` (aiosqlite,
        `backend/storage/database.py:305-324`), incluida la tolerancia a la
        carrera de "duplicate column" -- otra conexion migrando el MISMO
        archivo en su primer connect (rara, pero el mismo archivo `rtbflow.db`
        se comparte entre el runtime legacy y `.venv-nautilus`). Espejo
        deliberado 1:1 de `database.py:314-324`, no una decision independiente.
        `table`/`expected` son constantes de codigo, nunca input de usuario --
        la interpolacion no arriesga inyeccion."""
        existing = {
            row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")
        }
        for col, coltype in expected.items():
            if col not in existing:
                try:
                    self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {col} {coltype}"
                    )
                except sqlite3.OperationalError as exc:
                    # Otra conexion gano la carrera de migrar esta columna
                    # primero. Tolerar SOLO el duplicate column; cualquier
                    # otro OperationalError es un fallo real y se relanza.
                    if "duplicate column" not in str(exc).lower():
                        raise
                    continue

    def compare_and_swap_transition(
        self,
        *,
        campaign_id: str,
        candidate_id: str,
        from_state: str,
        to_state: str,
        ts_ms: int,
        actor: str,
        reason: str | None = None,
        gate_result_id: int | None = None,
    ) -> None:
        """Primitivo CAS (G6, design.md D-2): UPDATE condicional del estado
        del candidato + INSERT del log de transiciones, atomico en una unica
        transaccion `BEGIN IMMEDIATE` ... `COMMIT`.

        `BEGIN IMMEDIATE` toma el write-lock al inicio (evita el deadlock de
        upgrade read->write bajo WAL con dos escritores, design.md D-2). Si
        el UPDATE no matchea exactamente una fila (`rowcount != 1` -- el
        snapshot del caller ya no coincide con el estado on-disk, o
        `campaign_id`/`candidate_id` no matchean), la transaccion se
        revierte y se levanta `StaleStateError`: nunca hay un overwrite
        silencioso. `ts_ms` es SIEMPRE del caller -- este metodo no lee reloj.
        """
        try:
            self._conn.execute("BEGIN IMMEDIATE;")
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc):
                # Fallo PERMANENTE al intentar tomar el write-lock (ej.
                # "attempt to write a readonly database", "disk I/O error",
                # "database disk image is malformed"): no es la condicion
                # transitoria que documenta `StoreBusyError` -- se propaga
                # crudo, igual que en el bloque transaccional de abajo.
                raise
            raise StoreBusyError(
                f"timeout esperando el write-lock de campaign_candidates "
                f"(candidate_id={candidate_id!r}, busy_timeout_ms="
                f"{self._busy_timeout_ms})"
            ) from exc

        try:
            cursor = self._conn.execute(
                """
                UPDATE campaign_candidates
                   SET state = ?, updated_at_ms = ?
                 WHERE candidate_id = ? AND campaign_id = ? AND state = ?
                """,
                (to_state, ts_ms, candidate_id, campaign_id, from_state),
            )
            if cursor.rowcount != 1:
                raise StaleStateError(
                    f"CAS fallo para candidate_id={candidate_id!r} "
                    f"campaign_id={campaign_id!r}: esperaba state="
                    f"{from_state!r}, la fila ya no matchea "
                    f"(rowcount={cursor.rowcount})"
                )
            self._conn.execute(
                """
                INSERT INTO campaign_transitions
                    (campaign_id, candidate_id, from_state, to_state, ts_ms,
                     actor, reason, gate_result_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    campaign_id,
                    candidate_id,
                    from_state,
                    to_state,
                    ts_ms,
                    actor,
                    reason,
                    gate_result_id,
                ),
            )
            self._conn.execute("COMMIT;")
        except BaseException as exc:
            # CUALQUIER excepcion durante el cuerpo transaccional -- incluido
            # `StaleStateError` levantado arriba, pero tambien
            # `sqlite3.IntegrityError`/`DatabaseError` (SIBLINGS de
            # `OperationalError`, no subclases, ej. un NOT NULL/CHECK
            # violado en el INSERT) -- debe revertir el `BEGIN IMMEDIATE`
            # antes de propagar. Dejar la transaccion abierta retiene el
            # write-lock WAL indefinidamente en `rtbflow.db` (bloqueando a
            # los demas escritores del runtime legacy) y deja el UPDATE
            # aplicado-pero-no-commiteado visible a lecturas de esta MISMA
            # conexion, y todo CAS subsiguiente sobre ella fallaria con
            # "cannot start a transaction within a transaction" (spec
            # campaign-state-machine "Interrupted write leaves neither
            # state nor log changed").
            self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError(
                    f"error de sqlite3 durante el CAS de candidate_id={candidate_id!r}"
                ) from exc
            raise

    # ------------------------------------------------------------------
    # Extensiones PR1b (design.md D-3, `machine.py`) -- lecturas puras para
    # los guards G1/G2/G5 y los dos entrypoints fusionados adicionales que
    # `machine.py` necesita (`apply_gate_result`, `mint`). Ninguna toca ni
    # reordena el CAS generico de arriba (`compare_and_swap_transition`,
    # ya cubierto por la suite de PR1a) -- son metodos NUEVOS e
    # independientes, mismo patron transaccional documentado arriba.
    # ------------------------------------------------------------------

    def get_campaign(self, campaign_id: str) -> sqlite3.Row | None:
        """G1 (design.md D-2) -- existencia de la fila de campana. Lectura
        pura; el modo autocommit (`isolation_level=None`) no requiere una
        transaccion explicita para un solo SELECT."""
        return self._conn.execute(
            "SELECT campaign_id FROM campaigns WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchone()

    def get_candidate(self, candidate_id: str) -> sqlite3.Row | None:
        """G2/G5 (design.md D-2) -- fila completa del candidato: estado
        actual, campana duena, y las columnas que alimentan las
        precondiciones especificas del target (`owner_approval_ts_ms`,
        `approved_params_sha256` -- este ultimo desde Finding A, judgment
        day round 1: `machine.mint()` lo necesita para comparar contra el
        espacio de parametros que el caller declara estar minteando)."""
        return self._conn.execute(
            "SELECT candidate_id, campaign_id, state, yaml_path, yaml_sha256, "
            "owner_approval_ts_ms, approved_params_sha256 FROM "
            "campaign_candidates WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()

    def record_gate_evidence_only(
        self,
        *,
        campaign_id: str,
        candidate_id: str,
        gate_id: str,
        verdict: str,
        artifact_path: str | None,
        artifact_sha256: str | None,
        details_json: str,
        produced_at_ms: int,
    ) -> int:
        """Evidencia SOLA, sin transicion -- verdicts `INCONCLUSIVE`/
        `ENGINE_ERROR` (design.md D-3): no consumen presupuesto ni rechazan,
        pero se persisten igual para auditoria. Una unica sentencia INSERT ya
        es atomica por si sola -- no necesita el CAS de las otras tres
        escrituras -- pero AUN ASI toma el write-lock via `BEGIN IMMEDIATE`
        explicito y mapea busy->`StoreBusyError` con el mismo
        `_is_busy_error()`/`ROLLBACK` que `compare_and_swap_transition`,
        `apply_gate_evidence_and_transition` y `mint_candidate`: sin esto,
        un timeout de lock en este INSERT escapaba como
        `sqlite3.OperationalError` crudo, violando el contrato documentado
        de `errors.py` para un driver con politica de retry-on-busy
        (`machine.apply_gate_result` enruta CADA verdict INCONCLUSIVE/
        ENGINE_ERROR por aca, `machine.py:227-233`)."""
        try:
            self._conn.execute("BEGIN IMMEDIATE;")
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc):
                raise
            raise StoreBusyError(
                f"timeout esperando el write-lock de evidencia sola "
                f"(candidate_id={candidate_id!r}, gate_id={gate_id!r}, "
                f"busy_timeout_ms={self._busy_timeout_ms})"
            ) from exc

        try:
            cursor = self._conn.execute(
                "INSERT INTO campaign_gate_results (campaign_id, candidate_id, "
                "gate_id, verdict, artifact_path, artifact_sha256, details_json, "
                "produced_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    campaign_id, candidate_id, gate_id, verdict, artifact_path,
                    artifact_sha256, details_json, produced_at_ms,
                ),
            )
            self._conn.execute("COMMIT;")
            return cursor.lastrowid
        except BaseException as exc:
            self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError(
                    f"error de sqlite3 durante evidencia-sola de "
                    f"candidate_id={candidate_id!r}"
                ) from exc
            raise

    def apply_gate_evidence_and_transition(
        self,
        *,
        campaign_id: str,
        candidate_id: str,
        gate_id: str,
        verdict: str,
        artifact_path: str | None,
        artifact_sha256: str | None,
        details_json: str,
        produced_at_ms: int,
        from_state: str,
        to_state: str,
        ts_ms: int,
        actor: str,
        reason: str | None = None,
    ) -> int:
        """Entrypoint fusionado de `machine.apply_gate_result` (design.md
        D-3): INSERT de evidencia + CAS del estado + INSERT del log de
        transiciones, LAS TRES en una unica transaccion `BEGIN IMMEDIATE`
        ... `COMMIT`. `rowcount != 1` en el CAS revierte TODO -- evidencia
        incluida -- y levanta `StaleStateError`: un intento sobre un
        candidato que ya avanzo (o nunca estuvo donde el caller creia) no
        debe dejar una fila de evidencia huerfana de un verdict que nunca
        llego a aplicarse."""
        try:
            self._conn.execute("BEGIN IMMEDIATE;")
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc):
                raise
            raise StoreBusyError(
                f"timeout esperando el write-lock (candidate_id={candidate_id!r}, "
                f"gate_id={gate_id!r})"
            ) from exc

        try:
            cursor = self._conn.execute(
                "INSERT INTO campaign_gate_results (campaign_id, candidate_id, "
                "gate_id, verdict, artifact_path, artifact_sha256, details_json, "
                "produced_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    campaign_id, candidate_id, gate_id, verdict, artifact_path,
                    artifact_sha256, details_json, produced_at_ms,
                ),
            )
            gate_result_id = cursor.lastrowid
            cas_cursor = self._conn.execute(
                "UPDATE campaign_candidates SET state = ?, updated_at_ms = ? "
                "WHERE candidate_id = ? AND campaign_id = ? AND state = ?",
                (to_state, ts_ms, candidate_id, campaign_id, from_state),
            )
            if cas_cursor.rowcount != 1:
                raise StaleStateError(
                    f"CAS fallo para candidate_id={candidate_id!r} via gate "
                    f"{gate_id!r}: esperaba state={from_state!r} "
                    f"(rowcount={cas_cursor.rowcount})"
                )
            self._conn.execute(
                "INSERT INTO campaign_transitions (campaign_id, candidate_id, "
                "from_state, to_state, ts_ms, actor, reason, gate_result_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    campaign_id, candidate_id, from_state, to_state, ts_ms,
                    actor, reason, gate_result_id,
                ),
            )
            self._conn.execute("COMMIT;")
            return gate_result_id
        except BaseException as exc:
            self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError(
                    f"error de sqlite3 durante apply_gate_result de "
                    f"candidate_id={candidate_id!r}"
                ) from exc
            raise

    def mint_candidate(
        self,
        *,
        campaign_id: str,
        candidate_id: str,
        from_state: str,
        to_state: str,
        yaml_sha256: str,
        ts_ms: int,
        actor: str,
        reason: str | None = None,
    ) -> None:
        """CAS dedicado de `machine.mint()` (design.md D-3/D-7): identico en
        forma a `compare_and_swap_transition`, pero ADEMAS estampa
        `yaml_sha256` en la MISMA transaccion -- el hash congelado nunca
        queda separado del cambio de estado que lo vuelve autoritativo para
        todo gate downstream."""
        try:
            self._conn.execute("BEGIN IMMEDIATE;")
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc):
                raise
            raise StoreBusyError(
                f"timeout esperando el write-lock de mint (candidate_id="
                f"{candidate_id!r})"
            ) from exc

        try:
            cursor = self._conn.execute(
                "UPDATE campaign_candidates SET state = ?, yaml_sha256 = ?, "
                "updated_at_ms = ? WHERE candidate_id = ? AND campaign_id = ? "
                "AND state = ?",
                (
                    to_state, yaml_sha256, ts_ms, candidate_id, campaign_id,
                    from_state,
                ),
            )
            if cursor.rowcount != 1:
                raise StaleStateError(
                    f"CAS de mint fallo para candidate_id={candidate_id!r}: "
                    f"esperaba state={from_state!r} (rowcount={cursor.rowcount})"
                )
            self._conn.execute(
                "INSERT INTO campaign_transitions (campaign_id, candidate_id, "
                "from_state, to_state, ts_ms, actor, reason, gate_result_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                (campaign_id, candidate_id, from_state, to_state, ts_ms, actor, reason),
            )
            self._conn.execute("COMMIT;")
        except BaseException as exc:
            self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError(
                    f"error de sqlite3 durante mint de candidate_id={candidate_id!r}"
                ) from exc
            raise

    # ------------------------------------------------------------------
    # Extensiones Fase 2 (design.md D-7, `campaign/authoring.py`) -- las
    # dos escrituras que el front-end de authoring necesita: crear la
    # campana + su candidato inicial en `IDEA`, y registrar el checkpoint
    # de aprobacion del owner sobre el espacio de parametros inferido.
    # Ninguna toca el CAS de estado (`compare_and_swap_transition` /
    # `apply_gate_evidence_and_transition` / `mint_candidate`) -- son
    # metodos NUEVOS e independientes, mismo patron transaccional de
    # arriba (BEGIN IMMEDIATE / COMMIT / ROLLBACK + mapeo de busy_timeout).
    # ------------------------------------------------------------------

    def create_campaign(
        self,
        *,
        campaign_id: str,
        candidate_id: str,
        created_at_ms: int,
        symbol: str,
        brief_json: str,
        is_from: str,
        is_to: str,
        oos_from: str,
        oos_to: str,
        params_json: str | None = None,
        owner_approval_ts_ms: int | None = None,
        approved_params_sha256: str | None = None,
    ) -> None:
        """INSERT de la fila `campaigns` + su candidato inicial en `IDEA`,
        atomico en una unica transaccion (design.md D-7 paso 1: "Candidato
        nace IDEA"). `params_json`/`owner_approval_ts_ms` permiten que
        `authoring.create_campaign()` pre-apruebe el candidato en el mismo
        INSERT cuando el brief §7 (parametros) llego con valores explicitos
        -- "the owner already supplied the parameters directly in the
        brief" (spec "Non-empty section 7 skips the inference checkpoint").
        `approved_params_sha256` (Finding A, judgment day round 1) acompana
        SIEMPRE a ese atajo de auto-aprobacion -- el hash de contenido de la
        MISMA seccion (7) que se acaba de auto-aprobar, para que `machine.
        mint()` tenga algo contra que comparar mas tarde (nunca queda un
        `owner_approval_ts_ms` sin su hash de contenido correspondiente).

        Ambos IDs son SIEMPRE del caller (design.md D-1: "sin reloj: todo
        timestamp lo provee el caller"; misma convencion se extiende a los
        identificadores -- este modulo no genera UUIDs ni lee reloj). Una
        colision de PK (`campaign_id`/`candidate_id` ya usados) propaga
        `sqlite3.IntegrityError` cruda -- no es la condicion transitoria que
        documenta `StaleStateError` (que exige un `from_state` previo real),
        sino un error de uso del caller (IDs no unicos).
        """
        try:
            self._conn.execute("BEGIN IMMEDIATE;")
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc):
                raise
            raise StoreBusyError(
                f"timeout esperando el write-lock creando campaign_id={campaign_id!r}"
            ) from exc

        try:
            self._conn.execute(
                "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, "
                "brief_json, is_from, is_to, oos_from, oos_to) VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?)",
                (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to),
            )
            self._conn.execute(
                "INSERT INTO campaign_candidates (candidate_id, campaign_id, "
                "state, params_json, owner_approval_ts_ms, "
                "approved_params_sha256, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, 'IDEA', ?, ?, ?, ?, ?)",
                (
                    candidate_id, campaign_id, params_json, owner_approval_ts_ms,
                    approved_params_sha256, created_at_ms, created_at_ms,
                ),
            )
            self._conn.execute("COMMIT;")
        except BaseException as exc:
            self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError(
                    f"error de sqlite3 creando campaign_id={campaign_id!r}"
                ) from exc
            raise

    def approve_parameters(
        self,
        *,
        campaign_id: str,
        candidate_id: str,
        params_json: str,
        approved_params_sha256: str,
        expected_state: str,
        ts_ms: int,
    ) -> None:
        """Checkpoint pre-`MINTED` (design.md D-7 paso 6, spec "Owner
        Checkpoint On The Inferred Parameter Space Before MINTED"): estampa
        `params_json` (el espacio propuesto que el owner esta aprobando),
        `approved_params_sha256` (su hash de contenido -- Finding A,
        judgment day round 1: lo que `machine.mint()` compara mas tarde
        contra el espacio realmente minteado) Y `owner_approval_ts_ms` en la
        MISMA transaccion -- nunca queda un `owner_approval_ts_ms` sin su
        `params_json`/hash correspondiente.

        `expected_state` (Finding B, judgment day round 1 -- CRITICAL): el
        UPDATE es CAS sobre el `state` que el caller (`authoring.
        approve_parameters`) acaba de leer y ya valido como "estado donde la
        aprobacion tiene sentido" -- antes este UPDATE no tenia NINGUN
        predicado de estado y era replayable/retroactivamente mutable en
        CUALQUIER estado, incluidos `MINTED` y terminales, destruyendo en
        silencio la aprobacion previa. La identidad (campana/candidato
        existen) ya la verifico el caller via `get_campaign`/`get_candidate`
        momentos antes; `rowcount != 1` aca es ahora una carrera CAS genuina
        (la fila desaparecio, o su `state` cambio, entre esa lectura y este
        UPDATE) y se mapea a `StaleStateError` -- mismo patron CAS que
        `compare_and_swap_transition`/`apply_gate_evidence_and_transition`/
        `mint_candidate`, no a `CandidateNotFound` (que exigiria no poder
        distinguir "no existe" de "existe pero cambio de estado bajo
        nosotros", y esto ultimo SI se puede distinguir ahora que hay un
        predicado de estado explicito)."""
        try:
            self._conn.execute("BEGIN IMMEDIATE;")
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc):
                raise
            raise StoreBusyError(
                f"timeout esperando el write-lock aprobando parametros de "
                f"candidate_id={candidate_id!r}"
            ) from exc

        try:
            cursor = self._conn.execute(
                "UPDATE campaign_candidates SET params_json = ?, "
                "approved_params_sha256 = ?, owner_approval_ts_ms = ?, "
                "updated_at_ms = ? WHERE candidate_id = ? AND campaign_id = ? "
                "AND state = ?",
                (
                    params_json, approved_params_sha256, ts_ms, ts_ms,
                    candidate_id, campaign_id, expected_state,
                ),
            )
            if cursor.rowcount != 1:
                raise StaleStateError(
                    f"CAS de approve_parameters fallo para "
                    f"candidate_id={candidate_id!r}: esperaba "
                    f"state={expected_state!r} (identidad ya verificada por "
                    f"el caller momentos antes -- rowcount="
                    f"{cursor.rowcount} indica que la fila desaparecio o su "
                    f"state cambio bajo nosotros)"
                )
            self._conn.execute("COMMIT;")
        except BaseException as exc:
            self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError(
                    f"error de sqlite3 aprobando parametros de "
                    f"candidate_id={candidate_id!r}"
                ) from exc
            raise
