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

import hashlib
import json
import math
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType

from backend_nautilus.campaign.errors import (
    CampaignNotFound,
    CandidateNotFound,
    OosAlreadySpentError,
    OosNotRevealedError,
    OosRevealNotEligibleError,
    StaleStateError,
    StoreBusyError,
    UnrecognizedVerdict,
    WindowOverlapsReservedOos,
)
from backend_nautilus.campaign.schema import (
    CAMPAIGN_RECONCILE_TARGETS,
    CAMPAIGN_TABLES_DDL,
    CREATE_CAMPAIGN_EVENTS, CREATE_CAMPAIGN_EVENTS_NO_UPDATE, CREATE_CAMPAIGN_EVENTS_NO_DELETE, CREATE_CAMPAIGN_EVENTS_NO_REPLACE,
    CREATE_WFO_POLICY_SEALS, CREATE_WFO_POLICY_SEALS_NO_UPDATE,
    CREATE_WFO_POLICY_SEALS_NO_DELETE, CREATE_WFO_POLICY_SEALS_NO_REPLACE,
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


def _validate_wfo_policy_types(policy):
    """Validate the resolver and optional preflight envelope before sealing."""
    from backend_nautilus.campaign.optimization_policy import _civil_day

    def obj(value, required, optional=()):
        if type(value) is not dict or not set(required) <= value.keys() or value.keys() - set(required) - set(optional):
            raise ValueError('invalid WFO policy object')
    def text(value):
        if type(value) is not str:
            raise ValueError('invalid WFO policy text')
    def integer(value):
        if type(value) is not int or value < 0:
            raise ValueError('invalid WFO policy integer')
    def boolean(value):
        if type(value) is not bool:
            raise ValueError('invalid WFO policy boolean')
    def number(value):
        if type(value) not in (int, float) or not math.isfinite(value) or (value == 0 and math.copysign(1, value) < 0):
            raise ValueError('invalid WFO policy number')
    def day(value, nullable=False):
        if nullable and value is None:
            return
        if type(value) is not str or _civil_day(value) is None:
            raise ValueError('invalid WFO policy date')
    def dates(value):
        if type(value) is not list:
            raise ValueError('invalid WFO policy dates')
        for item in value:
            day(item)

    fields = ('version', 'timeframe', 'mode', 'n_folds', 'is_days', 'oos_days', 'purge', 'embargo',
              'thresholds', 'usable_from', 'usable_to', 'usable_is_days', 'fallback', 'reason')
    extras = ('override_reason', 'cribado_engine_selection', 'cribado_code_hash', 'coverage_gaps', 'warmup')
    obj(policy, fields, extras)
    for key in ('version', 'timeframe', 'mode', 'reason'):
        text(policy[key])
    if 'override_reason' in policy:
        text(policy['override_reason'])
    for key in ('n_folds', 'is_days', 'oos_days', 'purge', 'embargo', 'usable_is_days'):
        integer(policy[key])
    for key in ('usable_from', 'usable_to'):
        day(policy[key], nullable=True)
    boolean(policy['fallback'])
    thresholds = policy['thresholds']
    ints = ('pass_min_profitable_folds', 'warning_min_profitable_folds')
    nums = ('pass_median_decay_gt', 'warning_median_decay_gt', 'dsr_warning_max', 'dsr_hard_fail_max')
    obj(thresholds, (*ints, *nums, 'accept_warning', 'max_fold_profit_share'))
    for key in ints:
        integer(thresholds[key])
    for key in nums:
        number(thresholds[key])
    boolean(thresholds['accept_warning'])
    if thresholds['max_fold_profit_share'] is not None:
        number(thresholds['max_fold_profit_share'])
    if 'cribado_engine_selection' in policy:
        selection = policy['cribado_engine_selection']
        if type(selection) is not list:
            raise ValueError('invalid WFO engine selection')
        for item in selection:
            text(item)
    if 'cribado_code_hash' in policy:
        text(policy['cribado_code_hash'])
    if 'coverage_gaps' in policy:
        gaps = policy['coverage_gaps']
        obj(gaps, ('aggTrades', 'oi', 'cribado'))
        for value in gaps.values():
            dates(value)
    if 'warmup' in policy:
        warmup = policy['warmup']
        obj(warmup, ('required_days_by_leg', 'available_from_by_source', 'replay', 'cribado', 'ok', 'gaps'))
        required = warmup['required_days_by_leg']
        obj(required, ('replay_aggtrades', 'cribado_recommended'))
        for value in required.values(): integer(value)
        available = warmup['available_from_by_source']
        obj(available, ('klines_1m',))
        day(available['klines_1m'], nullable=True)
        replay = warmup['replay']
        obj(replay, ('aggtrades_preroll_days', 'kline_seeding', 'note', 'ok'))
        integer(replay['aggtrades_preroll_days']); text(replay['note']); boolean(replay['ok'])
        seed = replay['kline_seeding']
        obj(seed, ('available_from', 'exists', 'source', 'method'))
        day(seed['available_from'], nullable=True); boolean(seed['exists']); text(seed['source']); text(seed['method'])
        cribado = warmup['cribado']
        obj(cribado, ('recommended_days', 'days', 'gaps', 'ok'))
        integer(cribado['recommended_days']); dates(cribado['gaps']); boolean(cribado['ok'])
        if type(cribado['days']) is not dict:
            raise ValueError('invalid WFO warmup days')
        for key, entry in cribado['days'].items():
            day(key)
            if entry is None:
                continue
            obj(entry, ('warmup_days_requested', 'warmup_days_achieved', 'warmup_degraded', 'chunk_start_day'))
            for name in ('warmup_days_requested', 'warmup_days_achieved'):
                if entry[name] is not None: integer(entry[name])
            if entry['warmup_degraded'] is not None: boolean(entry['warmup_degraded'])
            day(entry['chunk_start_day'], nullable=True)
        boolean(warmup['ok']); dates(warmup['gaps'])


def _verify_wfo_gate_binding(conn, campaign_id, candidate_id, gate_id, details_json):
    if gate_id != 'wfo':
        return
    from backend_nautilus.campaign.stage_runs import _campaign_wfo_binding, _verified_wfo_recovery
    binding = _campaign_wfo_binding(conn, campaign_id, candidate_id)
    if binding is None or 'seal_sha256' not in binding:
        return
    candidate = conn.execute('SELECT yaml_sha256 FROM campaign_candidates WHERE campaign_id=? AND candidate_id=?',
                             (campaign_id, candidate_id)).fetchone()
    models = json.loads(details_json).get('exit_models')
    ref = 'dual-wfo-recovery-v1:' + json.dumps(models, sort_keys=True, separators=(',', ':'))
    if candidate is None or not _verified_wfo_recovery(ref, candidate['yaml_sha256'], binding):
        raise ValueError('WFO gate missing valid pinned evidence')


def _validate_dispatch_output_hashes(hashes):
    if (not isinstance(hashes, dict) or set(hashes) not in ({'metrics'}, {'metrics', 'trades'})
            or any(not isinstance(value, str) or len(value) != 64
                   or any(ch not in '0123456789abcdef' for ch in value) for value in hashes.values())):
        raise ValueError('invalid dispatch output hashes')
    return hashes


def _is_busy_error(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).lower()
    return any(marker in message for marker in _BUSY_MESSAGE_MARKERS)


def _open_db(db_path: str, *, busy_timeout_ms: int = _DEFAULT_BUSY_TIMEOUT_MS,
             read_only: bool = False, create: bool = True, sidecar_free: bool = False) -> sqlite3.Connection:
    """Abre una conexion sqlite3 con WAL + `busy_timeout` + `row_factory`.

    Modo autocommit (`isolation_level=None`): el store controla las
    transacciones explicitamente con `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK`
    en vez de dejar que el driver las infiera -- necesario para que el CAS
    (design.md D-2) sea una unica transaccion atomica de punta a punta.
    """
    if read_only or not create:
        mode = 'ro' if read_only else 'rw'
        uri = Path(db_path).resolve().as_uri() + '?mode=' + mode
        if read_only and sidecar_free and not Path(str(Path(db_path).resolve()) + '-wal').exists():
            uri += '&immutable=1'
        conn = sqlite3.connect(
            uri, uri=True,
            timeout=busy_timeout_ms / 1000.0, isolation_level=None,
        )
    else:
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

    def __init__(self, db_path: str, *, busy_timeout_ms: int = _DEFAULT_BUSY_TIMEOUT_MS,
                 read_only: bool = False, create: bool = True, sidecar_free: bool = False) -> None:
        self._db_path = db_path
        self._busy_timeout_ms = busy_timeout_ms
        self._read_only = read_only
        self._read_snapshot_active = False
        self._conn = _open_db(db_path, busy_timeout_ms=busy_timeout_ms, read_only=read_only, create=create, sidecar_free=sidecar_free)

    @contextmanager
    def read_snapshot(self):
        """Group public reads in one owned snapshot on a read-only store."""
        if not self._read_only or self._conn.in_transaction:
            raise ValueError('read snapshot requires an idle read-only store')
        self._conn.execute('BEGIN')
        self._read_snapshot_active = True
        try:
            yield self
        finally:
            self._read_snapshot_active = False
            self._conn.execute('ROLLBACK')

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
        """Crea las tablas compartidas (si faltan) + reconcilia columnas aditivas.

        Idempotente: correrlo dos veces es un no-op (`CREATE TABLE IF NOT
        EXISTS` + `ALTER TABLE ADD COLUMN` solo si la columna falta).
        """
        for ddl in CAMPAIGN_TABLES_DDL:
            self._conn.execute(ddl)
        for ddl in (CREATE_CAMPAIGN_EVENTS_NO_UPDATE, CREATE_CAMPAIGN_EVENTS_NO_DELETE, CREATE_CAMPAIGN_EVENTS_NO_REPLACE):
            self._conn.execute(ddl)
        for table, added_columns in CAMPAIGN_RECONCILE_TARGETS:
            self._reconcile_columns(table, added_columns)
        self._conn.commit()

    def append_event(self, *, campaign_id: str, candidate_id: str | None, kind: str,
                     stage: str | None, payload: dict, at_ms: int,
                     stage_run_id: str | None = None, dedup_key: str | None = None) -> int:
        """Append a versioned event using the caller's transaction, if any."""
        return self._append_event_on_connection(
            self._conn, campaign_id=campaign_id, candidate_id=candidate_id, kind=kind,
            stage=stage, payload=payload, at_ms=at_ms, stage_run_id=stage_run_id, dedup_key=dedup_key)

    @staticmethod
    def _append_event_on_connection(conn, *, campaign_id, candidate_id, kind, stage,
                                    payload, at_ms, stage_run_id=None, dedup_key=None):
        from backend_nautilus.campaign.events import validate_payload
        if type(at_ms) is not int:
            raise ValueError('invalid event timestamp')
        validate_payload(kind, payload)
        if dedup_key is not None and (not isinstance(dedup_key, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,256}', dedup_key)):
            raise ValueError('invalid event dedup key')
        encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False)
        for ddl in (CREATE_CAMPAIGN_EVENTS, CREATE_CAMPAIGN_EVENTS_NO_UPDATE, CREATE_CAMPAIGN_EVENTS_NO_DELETE, CREATE_CAMPAIGN_EVENTS_NO_REPLACE):
            conn.execute(ddl)
        cursor = conn.execute(
            'INSERT INTO campaign_events (campaign_id,candidate_id,stage_run_id,kind,stage,payload_json,at_ms,dedup_key) '
            'VALUES (?,?,?,?,?,?,?,?)',
            (campaign_id, candidate_id, stage_run_id, kind, stage, encoded, at_ms, dedup_key))
        return cursor.lastrowid

    def _has_events_table(self) -> bool:
        return self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_events'").fetchone() is not None

    def list_events(self, campaign_id: str) -> list[dict]:
        """List events in durable insertion order."""
        from backend_nautilus.campaign.events import project_payload
        rows = self._conn.execute('SELECT * FROM campaign_events WHERE campaign_id=? ORDER BY id', (campaign_id,))
        result = []
        for row in rows:
            event = dict(row)
            event.pop('dedup_key', None)
            raw = event.pop('payload_json')
            try:
                event['payload'] = project_payload(event['kind'], json.loads(raw))
            except (ValueError, TypeError):
                event['payload'] = None
                event['payload_error'] = 'malformed'
            result.append(event)
        return result

    def record_dispatch_started(self, campaign_id: str, candidate_id: str, stage: str,
                                dispatch_type: str, trial_identity: str, trial_class: str,
                                ts_ms: int) -> int:
        """Registra el inicio antes de despachar el proceso."""
        if trial_class not in ('selection', 'validation'):
            raise ValueError('invalid trial class')
        if any(not isinstance(value, str) or not value.strip() for value in
               (campaign_id, candidate_id, stage, dispatch_type, trial_identity)):
            raise ValueError('dispatch identity fields must be nonempty strings')
        if not isinstance(ts_ms, int) or isinstance(ts_ms, bool):
            raise ValueError('invalid dispatch timestamp')
        try:
            payload = json.loads(trial_identity)
        except (ValueError, TypeError):
            payload = None
        if isinstance(payload, dict):
            capital = payload.get('reference_capital')
            if type(capital) is float and not math.isfinite(capital):
                raise ValueError('dispatch economics must be finite')
            for key in ('execution_config', 'execution'):
                economics = payload.get(key)
                if isinstance(economics, dict):
                    try:
                        json.dumps(economics, allow_nan=False)
                    except (ValueError, OverflowError) as exc:
                        raise ValueError('dispatch economics must be finite') from exc
        cursor = self._conn.execute(
            'INSERT INTO campaign_dispatch_ledger '
            '(campaign_id, candidate_id, stage, dispatch_type, trial_identity, trial_class, started_at_ms) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (campaign_id, candidate_id, stage, dispatch_type, trial_identity, trial_class, ts_ms),
        )
        return cursor.lastrowid

    def record_dispatch_output_hashes(self, dispatch_id: int, hashes: dict) -> None:
        """Seal child outputs once without changing trial identity or legacy rows."""
        if type(dispatch_id) is not int:
            raise ValueError('invalid dispatch output hashes')
        _validate_dispatch_output_hashes(hashes)
        self._reconcile_columns('campaign_dispatch_ledger', {'output_hashes_json': 'TEXT'})
        encoded = json.dumps(hashes, sort_keys=True, separators=(',', ':'))
        cursor = self._conn.execute(
            "UPDATE campaign_dispatch_ledger SET output_hashes_json=? "
            "WHERE dispatch_id=? AND stage='true_wfo' AND outcome IS NULL AND output_hashes_json IS NULL",
            (encoded, dispatch_id))
        if cursor.rowcount != 1:
            raise ValueError('dispatch output hashes already sealed or dispatch unavailable')

    def get_dispatch_output_hashes(self, dispatch_id: int):
        """Return None for legacy rows or databases without output seals."""
        columns = {row['name'] for row in self._conn.execute('PRAGMA table_info(campaign_dispatch_ledger)')}
        if 'output_hashes_json' not in columns:
            return None
        row = self._conn.execute('SELECT output_hashes_json FROM campaign_dispatch_ledger WHERE dispatch_id=?',
                                 (dispatch_id,)).fetchone()
        if row is None or row['output_hashes_json'] is None:
            return None
        return _validate_dispatch_output_hashes(json.loads(row['output_hashes_json']))

    def record_dispatch_outcome(self, dispatch_id: int, outcome: str, ts_ms: int) -> None:
        """Fija el resultado una sola vez, incluso ante escritores concurrentes."""
        if not isinstance(outcome, str) or not outcome.strip():
            raise ValueError('invalid dispatch outcome')
        if not isinstance(ts_ms, int) or isinstance(ts_ms, bool):
            raise ValueError('invalid outcome timestamp')
        cursor = self._conn.execute(
            'UPDATE campaign_dispatch_ledger SET outcome=?, outcome_at_ms=? '
            'WHERE dispatch_id=? AND outcome IS NULL', (outcome, ts_ms, dispatch_id),
        )
        if cursor.rowcount != 1:
            raise ValueError('dispatch not found or outcome already recorded')

    def list_dispatches(self, campaign_id: str | None = None) -> list[sqlite3.Row]:
        """Lista los despachos en orden de insercion."""
        self._conn.create_function('_ledger_oos_digest', 1,
            lambda value: hashlib.sha256(value.encode('utf-8')).hexdigest())
        columns = ('dispatch_id, campaign_id, candidate_id, stage, dispatch_type, '
                   "CASE WHEN stage='oos' THEN _ledger_oos_digest(trial_identity) ELSE trial_identity END AS trial_identity, "
                   'trial_class, started, started_at_ms, outcome, outcome_at_ms')
        if campaign_id is None:
            return list(self._conn.execute(f'SELECT {columns} FROM campaign_dispatch_ledger ORDER BY dispatch_id'))
        return list(self._conn.execute(
            f'SELECT {columns} FROM campaign_dispatch_ledger WHERE campaign_id=? ORDER BY dispatch_id',
            (campaign_id,),
        ))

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

    def _import_strategy_version(self, strategy_id: str, yaml_bytes: bytes, version_id: str) -> str:
        """Persist verified bytes atomically; content belongs to one identity."""
        if (not isinstance(strategy_id, str) or not strategy_id.strip()
                or strategy_id != strategy_id.strip() or not isinstance(yaml_bytes, bytes)
                or hashlib.sha256(yaml_bytes).hexdigest() != version_id):
            raise ValueError("invalid strategy identity or YAML hash")
        nested = self._conn.in_transaction
        try:
            if not nested:
                self._conn.execute("BEGIN IMMEDIATE;")
        except sqlite3.OperationalError as exc:
            if _is_busy_error(exc):
                raise StoreBusyError("timeout importing strategy version") from exc
            raise
        try:
            existing = self._conn.execute(
                "SELECT strategy_id, yaml_bytes FROM campaign_strategy_versions WHERE version_id = ?",
                (version_id,),
            ).fetchone()
            if existing is not None:
                if existing["strategy_id"] != strategy_id or existing["yaml_bytes"] != yaml_bytes:
                    raise ValueError("strategy identity conflict or corrupt YAML")
            else:
                self._conn.execute(
                    "INSERT INTO campaign_strategy_versions (version_id, strategy_id, yaml_bytes) VALUES (?, ?, ?)",
                    (version_id, strategy_id, yaml_bytes),
                )
            if not nested:
                self._conn.execute("COMMIT;")
            return version_id
        except BaseException as exc:
            if not nested:
                self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError("error importing strategy version") from exc
            raise

    def _register_strategy_config(self, config_id: str, version_id: str, brief_json: str) -> str:
        """Inserta el request una sola vez bajo lock, o revierte sin cambios."""
        nested = self._conn.in_transaction
        try:
            if not nested:
                self._conn.execute("BEGIN IMMEDIATE;")
        except sqlite3.OperationalError as exc:
            if _is_busy_error(exc):
                raise StoreBusyError("timeout registrando configuracion") from exc
            raise
        try:
            if self.get_strategy_version(version_id) is None:
                raise ValueError("strategy version not found")
            row = self._conn.execute(
                "SELECT version_id, brief_json FROM campaign_strategy_configs WHERE config_id = ?",
                (config_id,),
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO campaign_strategy_configs (config_id, version_id, brief_json) VALUES (?, ?, ?)",
                    (config_id, version_id, brief_json),
                )
            elif row["version_id"] != version_id or row["brief_json"] != brief_json:
                raise ValueError("corrupt strategy configuration")
            if not nested:
                self._conn.execute("COMMIT;")
            return config_id
        except BaseException as exc:
            if not nested:
                self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError("error registrando configuracion") from exc
            raise

    def _get_strategy_config(self, config_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT config_id, version_id, brief_json FROM campaign_strategy_configs WHERE config_id = ?",
            (config_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def _list_strategy_configs(self) -> list[dict]:
        return [dict(row) for row in self._conn.execute(
            "SELECT config_id, version_id, brief_json FROM campaign_strategy_configs ORDER BY rowid"
        )]

    def _link_transaction(self, operation, *, write: bool):
        """Execute validation and link IO in one owned SQLite snapshot."""
        if self._read_snapshot_active:
            if write:
                raise ValueError('cannot write in a read snapshot')
            return operation()
        try:
            self._conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        except sqlite3.OperationalError as exc:
            if _is_busy_error(exc):
                raise StoreBusyError("timeout accessing strategy links") from exc
            raise
        try:
            result = operation()
            self._conn.execute("COMMIT")
            return result
        except BaseException as exc:
            self._conn.execute("ROLLBACK")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError("error accessing strategy links") from exc
            raise

    def _all_link_rows(self) -> list[dict]:
        """Enumera asociaciones incluso si su configuracion ya no existe."""
        return [dict(row) for row in self._conn.execute(
            "SELECT config_id, campaign_id, candidate_id FROM campaign_strategy_links ORDER BY rowid"
        )]

    def _link_rows(self, config_id: str, candidate_id: str | None = None) -> list[dict]:
        sql = "SELECT config_id, campaign_id, candidate_id FROM campaign_strategy_links WHERE config_id = ?"
        args = (config_id,)
        if candidate_id is not None:
            sql += " AND candidate_id = ?"
            args += (candidate_id,)
        return [dict(row) for row in self._conn.execute(sql + " ORDER BY rowid", args)]

    def _link_windows_match(self, campaign_id: str, brief: dict) -> bool:
        # Only a boolean leaves the store; reserved OOS dates are never exposed.
        return self._conn.execute(
            "SELECT 1 FROM campaigns WHERE campaign_id = ? AND symbol = ? "
            "AND is_from = ? AND is_to = ? AND oos_from = ? AND oos_to = ?",
            (campaign_id, brief['symbol'], brief['is_from'], brief['is_to'],
             brief['oos_from'], brief['oos_to']),
        ).fetchone() is not None

    def _promotion_link(self, campaign_id, candidate_id):
        row = self._conn.execute('SELECT * FROM campaign_strategy_links WHERE campaign_id=? AND candidate_id=?', (campaign_id, candidate_id)).fetchone()
        return dict(row) if row else None

    def _promotion_history(self, candidate_id):
        return [dict(row) for row in self._conn.execute('SELECT campaign_id, candidate_id, previous_config_id, config_id, expected_state, approved_params_sha256 FROM campaign_optimization_promotions WHERE candidate_id=? ORDER BY id', (candidate_id,))]

    def _promote_link(self, campaign_id, candidate_id, previous, new, state, approval):
        cursor = self._conn.execute('''UPDATE campaign_strategy_links SET config_id=?
            WHERE campaign_id=? AND candidate_id=? AND config_id=? AND EXISTS
            (SELECT 1 FROM campaign_candidates WHERE campaign_id=? AND candidate_id=?
             AND state=? AND state IN ('IDEA','GENERATED') AND yaml_sha256 IS NULL
             AND approved_params_sha256=?)''', (new, campaign_id, candidate_id, previous,
             campaign_id, candidate_id, state, approval))
        if cursor.rowcount != 1:
            raise StaleStateError('optimization promotion CAS failed')
        self._conn.execute('''INSERT INTO campaign_optimization_promotions
            (campaign_id,candidate_id,previous_config_id,config_id,expected_state,approved_params_sha256)
            VALUES (?,?,?,?,?,?)''', (campaign_id,candidate_id,previous,new,state,approval))

    def _attach_link(self, config_id: str, campaign_id: str, candidate_id: str) -> None:
        row = self._conn.execute(
            "SELECT config_id, campaign_id FROM campaign_strategy_links WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
        if row is None:
            self._conn.execute(
                "INSERT INTO campaign_strategy_links (config_id, campaign_id, candidate_id) VALUES (?, ?, ?)",
                (config_id, campaign_id, candidate_id),
            )
        elif row['config_id'] != config_id or row['campaign_id'] != campaign_id:
            raise ValueError("candidate already associated with another request")

    def select_campaign_page(self, *, results: bool, page: int, page_size: int,
                             q: str | None, state: str | None, sort: str):
        """Count and select index rows in the caller's read snapshot."""
        if not self._read_snapshot_active:
            raise ValueError('paged selection requires a read snapshot')
        if sort not in ('newest', 'oldest'):
            raise ValueError('invalid sort')
        self._conn.create_function('campaign_casefold', 1,
                                   lambda value: value.casefold() if isinstance(value, str) else '')
        filters = []
        args = []
        if state is not None:
            filters.append('c.state = ?')
            args.append(state)
        if q:
            filters.append('''(instr(campaign_casefold(c.campaign_id), ?) > 0
                OR instr(campaign_casefold(c.candidate_id), ?) > 0
                OR EXISTS (SELECT 1 FROM campaign_strategy_links l
                    JOIN campaign_strategy_configs cfg ON cfg.config_id = l.config_id
                    JOIN campaign_strategy_versions v ON v.version_id = cfg.version_id
                    WHERE l.candidate_id = c.candidate_id AND l.campaign_id = c.campaign_id
                    AND (instr(campaign_casefold(l.config_id), ?) > 0
                         OR instr(campaign_casefold(v.strategy_id), ?) > 0)))''')
            args.extend([q.casefold()] * 4)
        where = ' AND '.join(filters) if filters else '1'
        base = '''SELECT c.campaign_id, c.candidate_id, c.state, c.created_at_ms,
                         'candidate_result' AS kind, NULL AS gate_result_id,
                         NULL AS gate_id, NULL AS verdict
                  FROM campaign_candidates c JOIN campaigns p ON p.campaign_id = c.campaign_id
                  WHERE ''' + where
        if results:
            base += " AND c.state IN ('CANDIDATE_REJECTED','APPROVED_FOR_PAPER','APPROVED_FOR_REAL')"
            base += ''' UNION ALL SELECT c.campaign_id, c.candidate_id, c.state, c.created_at_ms,
                         'gate_attempt', g.id, g.gate_id, g.verdict
                  FROM campaign_candidates c JOIN campaigns p ON p.campaign_id = c.campaign_id
                  JOIN campaign_gate_results g ON g.candidate_id = c.candidate_id
                  WHERE ''' + where + " AND g.verdict = 'INCONCLUSIVE'"
            args = args * 2
        direction = 'DESC' if sort == 'newest' else 'ASC'
        total = self._conn.execute('SELECT count(*) FROM (' + base + ')', args).fetchone()[0]
        rows = self._conn.execute('SELECT * FROM (' + base + ') ORDER BY created_at_ms '
            + direction + ', campaign_id ' + direction + ', candidate_id ' + direction
            + ', kind ' + direction + ', gate_result_id ' + direction + ' LIMIT ? OFFSET ?',
            (*args, page_size, (page - 1) * page_size)).fetchall()
        return total, [dict(row) for row in rows]

    def first_invalid_index_metadata(self, *, gate_ids, verdicts, states, results):
        """Detecta metadata inválida sin materializar historiales ni sus payloads."""
        slots = lambda values: ','.join('?' for _ in values)
        latest = '' if results else """ AND g.id = (
            SELECT MAX(last.id) FROM campaign_gate_results last
            WHERE last.candidate_id = c.candidate_id)"""
        return self._conn.execute("""
            SELECT c.state, g.id, g.gate_id, g.verdict
            FROM campaign_candidates c JOIN campaigns p ON p.campaign_id = c.campaign_id
            LEFT JOIN campaign_gate_results g ON g.candidate_id = c.candidate_id
            """ + latest + """
            WHERE c.state IS NULL OR c.state NOT IN (""" + slots(states) + """)
               OR (g.id IS NOT NULL AND (
                   g.gate_id IS NULL OR g.gate_id NOT IN (""" + slots(gate_ids) + """)
                   OR g.verdict IS NULL OR g.verdict NOT IN (""" + slots(verdicts) + """)))
            ORDER BY c.created_at_ms, c.campaign_id, c.candidate_id, g.id LIMIT 1
            """, (*states, *gate_ids, *verdicts)).fetchone()

    def has_candidate_without_campaign(self) -> bool:
        """Indexes enumerate through campaigns; a candidate outside them would be hidden."""
        return self._conn.execute(
            "SELECT 1 FROM campaign_candidates c LEFT JOIN campaigns p "
            "ON p.campaign_id = c.campaign_id WHERE p.campaign_id IS NULL LIMIT 1"
        ).fetchone() is not None

    def latest_gate_metadata(self, candidate_id: str):
        """Lee sólo metadata del último intento, sin cargar detalles ni historial."""
        return self._conn.execute(
            "SELECT id, gate_id, verdict FROM campaign_gate_results "
            "WHERE candidate_id = ? ORDER BY id DESC LIMIT 1", (candidate_id,),
        ).fetchone()

    def list_strategies(self) -> list[str]:
        return [row[0] for row in self._conn.execute(
            "SELECT strategy_id FROM campaign_strategy_versions GROUP BY strategy_id ORDER BY MIN(rowid)"
        )]

    def list_strategy_versions(self, strategy_id: str) -> list[dict]:
        return [dict(row) for row in self._conn.execute(
            "SELECT strategy_id, version_id FROM campaign_strategy_versions WHERE strategy_id = ? ORDER BY rowid",
            (strategy_id,),
        )]

    def get_strategy_version(self, version_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT strategy_id, version_id, yaml_bytes FROM campaign_strategy_versions WHERE version_id = ?",
            (version_id,),
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        data = result["yaml_bytes"]
        if not isinstance(data, bytes) or hashlib.sha256(data).hexdigest() != result["version_id"]:
            raise ValueError("corrupt strategy YAML")
        return result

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
            self.append_event(campaign_id=campaign_id, candidate_id=candidate_id,
                              kind='stage_transition', stage=None,
                              payload={'from_state': from_state, 'to_state': to_state}, at_ms=ts_ms)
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
        before_commit=None,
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
            if before_commit is not None:
                before_commit(self._conn, cursor.lastrowid)
            _verify_wfo_gate_binding(self._conn, campaign_id, candidate_id, gate_id, details_json)
            self.append_event(campaign_id=campaign_id, candidate_id=candidate_id,
                              kind='engine_error' if verdict == 'ENGINE_ERROR' else 'verdict',
                              stage=gate_id, payload={'verdict': verdict if verdict in ('PASS', 'FAIL', 'INCONCLUSIVE', 'ENGINE_ERROR') else 'UNKNOWN',
                                                      'gate_result_id': cursor.lastrowid},
                              at_ms=produced_at_ms)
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
        expected_approved_params_sha256: str | None = None,
        expected_config_id: str | None = None,
        before_commit=None,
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
            if expected_config_id is not None:
                link = self._promotion_link(campaign_id, candidate_id)
                if link is None or link['config_id'] != expected_config_id:
                    raise StaleStateError(f"config link CAS failed for candidate_id={candidate_id!r}")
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
            if expected_approved_params_sha256 is None:
                cas_cursor = self._conn.execute(
                    "UPDATE campaign_candidates SET state = ?, updated_at_ms = ? "
                    "WHERE candidate_id = ? AND campaign_id = ? AND state = ?",
                    (to_state, ts_ms, candidate_id, campaign_id, from_state),
                )
            else:
                # JD-A-112: optional CAS on the approval the evaluated run was bound to.
                cas_cursor = self._conn.execute(
                    "UPDATE campaign_candidates SET state = ?, updated_at_ms = ? "
                    "WHERE candidate_id = ? AND campaign_id = ? AND state = ? "
                    "AND approved_params_sha256 = ?",
                    (to_state, ts_ms, candidate_id, campaign_id, from_state,
                     expected_approved_params_sha256),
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
            if before_commit is not None:
                before_commit(self._conn, gate_result_id)
            _verify_wfo_gate_binding(self._conn, campaign_id, candidate_id, gate_id, details_json)
            self.append_event(campaign_id=campaign_id, candidate_id=candidate_id,
                              kind='verdict', stage=gate_id,
                              payload={'verdict': verdict, 'gate_result_id': gate_result_id}, at_ms=produced_at_ms)
            self.append_event(campaign_id=campaign_id, candidate_id=candidate_id,
                              kind='stage_transition', stage=gate_id,
                              payload={'from_state': from_state, 'to_state': to_state}, at_ms=ts_ms)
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
            self.append_event(campaign_id=campaign_id, candidate_id=candidate_id,
                              kind='stage_transition', stage=None,
                              payload={'from_state': from_state, 'to_state': to_state}, at_ms=ts_ms)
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
        binding: tuple[str, str, str, bytes, str] | None = None,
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
            for ddl in (CREATE_WFO_POLICY_SEALS, CREATE_WFO_POLICY_SEALS_NO_UPDATE, CREATE_WFO_POLICY_SEALS_NO_DELETE, CREATE_WFO_POLICY_SEALS_NO_REPLACE):
                self._conn.execute(ddl)
            if binding is not None:
                config_id, version_id, strategy_id, yaml_bytes, snapshot = binding
                row = self._conn.execute(
                    "SELECT c.version_id, c.brief_json, v.strategy_id, v.yaml_bytes "
                    "FROM campaign_strategy_configs c JOIN campaign_strategy_versions v "
                    "ON c.version_id = v.version_id WHERE c.config_id = ?", (config_id,),
                ).fetchone()
                if row is None or tuple(row) != (version_id, snapshot, strategy_id, yaml_bytes) or brief_json != snapshot:
                    raise ValueError('strategy configuration changed')
            self._conn.execute(
                "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, "
                "brief_json, is_from, is_to, oos_from, oos_to) VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?)",
                (campaign_id, created_at_ms, symbol, brief_json, is_from, is_to, oos_from, oos_to),
            )
            # Preserve the sign of integer -0 until policy validation; json.loads
            # normally collapses it to the indistinguishable integer 0.
            policy = json.loads(brief_json, parse_int=lambda raw: -0.0 if raw == '-0' else int(raw)).get('wfo_policy')
            if policy is not None:
                from backend_nautilus.campaign.wfo_tf_policy import validate_pinned_policy, resolve_wfo_policy
                if not isinstance(policy, dict):
                    raise ValueError('invalid WFO policy')
                _validate_wfo_policy_types(policy)
                if policy['mode'] != 'rolling' or not (is_from <= policy['usable_from'] <= policy['usable_to'] <= is_to) or not (policy['usable_to'] < oos_from or policy['usable_from'] > oos_to):
                    raise ValueError('WFO policy bounds or mode invalid')
                recommendation = resolve_wfo_policy(policy['timeframe'], is_from=is_from, is_to=is_to,
                    coverage_from=policy['usable_from'], coverage_to=policy['usable_to'])
                if policy['usable_is_days'] != recommendation['usable_is_days']:
                    raise ValueError('WFO policy coverage length mismatch')
                recommendation.update({key: policy[key] for key in ('cribado_engine_selection', 'cribado_code_hash', 'coverage_gaps', 'warmup') if key in policy})
                # reason may describe additional preflight findings, not geometry.
                recommendation['reason'] = policy['reason']
                validate_pinned_policy(policy, recommendation)
            sealed = json.dumps({'policy': policy}, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
            self._conn.execute('INSERT INTO campaign_wfo_policy_seals VALUES (?, ?, ?, ?)',
                (campaign_id, sealed, hashlib.sha256(sealed.encode('utf-8')).hexdigest(), created_at_ms))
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
            if binding is not None:
                self._attach_link(config_id, campaign_id, candidate_id)
            self.append_event(campaign_id=campaign_id, candidate_id=candidate_id,
                              kind='campaign_started', stage=None, payload={}, at_ms=created_at_ms,
                              dedup_key='campaign_started:' + campaign_id)
            self._conn.execute("COMMIT;")
        except BaseException as exc:
            self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError(
                    f"error de sqlite3 creando campaign_id={campaign_id!r}"
                ) from exc
            raise

    def add_candidate(self, *, campaign_id: str, candidate_id: str, now_ms: int,
                      params_json: str | None = None, owner_approval_ts_ms: int | None = None,
                      approved_params_sha256: str | None = None, binding=None) -> None:
        """Add an IDEA and optional exact library binding under one write lock."""
        def operation():
            campaign = self._conn.execute('SELECT brief_json FROM campaigns WHERE campaign_id=?', (campaign_id,)).fetchone()
            if campaign is None:
                raise ValueError('campaign not found')
            if self._conn.execute('SELECT 1 FROM campaign_candidates WHERE candidate_id=?', (candidate_id,)).fetchone():
                raise ValueError('candidate already exists')
            if self._conn.execute('SELECT 1 FROM campaign_oos_looks WHERE campaign_id=?', (campaign_id,)).fetchone():
                raise ValueError('campaign OOS already reserved')
            if self._conn.execute("SELECT 1 FROM campaign_gate_results WHERE campaign_id=? AND gate_id='replay' LIMIT 1", (campaign_id,)).fetchone():
                raise ValueError('campaign already has Replay evidence')
            stage_table = self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_stage_runs'").fetchone()
            if stage_table and self._conn.execute("""SELECT 1 FROM campaign_stage_runs r
                JOIN campaign_candidates c ON c.campaign_id=r.campaign_id AND c.candidate_id=r.candidate_id
                WHERE c.campaign_id=? AND r.stage IN ('replay','oos')
                AND r.status IN ('SPAWNING','RUNNING') LIMIT 1""", (campaign_id,)).fetchone():
                raise ValueError('stage in flight')
            table = self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_funnels'").fetchone()
            if table:
                funnel = self._conn.execute('SELECT status FROM campaign_funnels WHERE campaign_id=?', (campaign_id,)).fetchone()
                if funnel is not None and funnel['status'] != 'OPEN':
                    raise ValueError('campaign funnel is frozen')
            if binding is not None:
                config_id, version_id, strategy_id, yaml_bytes, brief_json = binding
                row = self._conn.execute('SELECT c.version_id, c.brief_json, v.strategy_id, v.yaml_bytes FROM campaign_strategy_configs c JOIN campaign_strategy_versions v ON c.version_id=v.version_id WHERE c.config_id=?', (config_id,)).fetchone()
                if row is None or tuple(row) != (version_id, brief_json, strategy_id, yaml_bytes) or campaign['brief_json'] != brief_json or hashlib.sha256(yaml_bytes).hexdigest() != version_id:
                    raise ValueError('strategy configuration changed or campaign request differs')
                duplicate = self._conn.execute('SELECT 1 FROM campaign_candidates c LEFT JOIN campaign_strategy_links l ON l.candidate_id=c.candidate_id LEFT JOIN campaign_strategy_configs cfg ON cfg.config_id=l.config_id WHERE c.campaign_id=? AND (cfg.version_id=? OR c.yaml_sha256=?)', (campaign_id, version_id, version_id)).fetchone()
                if duplicate:
                    raise ValueError('duplicate campaign YAML')
            # Lazy DDL and funnel creation share the candidate insertion lock.
            from backend_nautilus.campaign.funnel import _DDL
            for ddl in _DDL:
                self._conn.execute(ddl)
            self._conn.execute("INSERT OR IGNORE INTO campaign_funnels VALUES (?, 'funnel-v1', 2, 'OPEN', NULL, NULL, 1)", (campaign_id,))
            self._conn.execute("INSERT INTO campaign_candidates (candidate_id, campaign_id, state, params_json, owner_approval_ts_ms, approved_params_sha256, created_at_ms, updated_at_ms) VALUES (?, ?, 'IDEA', ?, ?, ?, ?, ?)", (candidate_id, campaign_id, params_json, owner_approval_ts_ms, approved_params_sha256, now_ms, now_ms))
            if binding is not None:
                self._attach_link(config_id, campaign_id, candidate_id)
        self._link_transaction(operation, write=True)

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

    # ------------------------------------------------------------------
    # Extensiones Fase 3 (design.md D-4, `campaign/gates/*`) -- el mecanismo
    # OOS de una sola mirada por CAMPANA (spec `campaign-oos-onelook`): el
    # ÚNICO accessor que devuelve las fechas OOS (`reveal_oos_window`), el
    # bind one-shot del veredicto (`bind_oos_verdict`), el predicado
    # derivado de existencia+veredicto (`get_oos_status`), el accessor
    # dedicado in-sample que NUNCA expone las fechas OOS
    # (`get_in_sample_window`), y el guard estructural que usan los gates
    # in-sample (`assert_window_is_in_sample`). Ninguno de estos metodos
    # toca el CAS de estado del candidato (`compare_and_swap_transition` /
    # `apply_gate_evidence_and_transition` / `mint_candidate`) -- son
    # independientes, mismo patron transaccional del resto del modulo.
    # ------------------------------------------------------------------

    def get_in_sample_window(self, campaign_id: str) -> tuple[str, str]:
        """El UNICO accessor que toda etapa in-sample (todo lo que corre
        ANTES del gate OOS: authoring, SMOKE/CRIBADO/REPLAY/WFO/SENSITIVITY/
        SCENARIOS/LATENCY) puede usar para conocer la ventana de backtest
        (spec `campaign-oos-onelook`, "In-Sample Stages Are Structurally
        Unable To Read The OOS Window"). Lectura pura -- NUNCA toca
        `campaign_oos_looks`, NUNCA devuelve `oos_from`/`oos_to`. Es
        estructuralmente imposible alcanzar las fechas OOS por este camino:
        el SELECT ni siquiera proyecta esas columnas."""
        row = self._conn.execute(
            "SELECT is_from, is_to FROM campaigns WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchone()
        if row is None:
            raise CampaignNotFound(f"campaign_id={campaign_id!r} no existe")
        return row["is_from"], row["is_to"]

    def assert_window_is_in_sample(
        self, *, campaign_id: str, window_from: str, window_to: str
    ) -> None:
        """Guard estructural (spec `campaign-oos-onelook`, "In-Sample Stages
        Are Structurally Unable To Read The OOS Window", escenario "An
        in-sample gate's artifact overlapping the OOS window is refused"):
        todo gate de backtest in-sample (SMOKE/CRIBADO/REPLAY/WFO/
        SENSITIVITY/SCENARIOS) llama esto ANTES de aceptar el veredicto de
        su artefacto, pasandole
        la ventana de backtest QUE el artefacto declara haber corrido
        (`metrics.json["date_from"]`/`["date_to"]`, o el equivalente de
        `wfo.json`/`scenarios.json`) -- nunca la ventana in-sample de la
        campana (eso seria circular). Comparacion LEXICOGRAFICA de strings
        ISO `YYYY-MM-DD` (mismo principio que `authoring._validate_windows`:
        este paquete prohibe `datetime`, y un ISO date zero-padded ordena
        igual como texto que como fecha).

        Un `window_from`/`window_to` mal tipado o vacio se rehusa
        fail-closed (`WindowOverlapsReservedOos`) en vez de asumir que no
        hay overlap -- no se puede PROBAR que un artefacto sin ventana
        legible respeta la reserva OOS.

        CONTENCION EN IS (Finding I, judgment day round de fix -- WARNING):
        ademas de no solapar la reserva OOS, la ventana del artefacto debe
        caer ENTERAMENTE dentro de la ventana in-sample congelada
        (`is_from`/`is_to`) -- una ventana enteramente POSTERIOR a `oos_to`,
        o enteramente ANTERIOR a `is_from`, no solapa la reserva OOS pero
        tampoco es "in-sample": la spec exige que todo fold caiga ENTERO
        dentro de IS, no solo "no dentro de OOS".

        SEGURIDAD (Finding A, judgment day round de fix -- CRITICAL): NINGUN
        mensaje de excepcion levantado aca interpola `oos_from`/`oos_to`.
        Antes, ambos mensajes de `WindowOverlapsReservedOos` embebian las
        fechas OOS exactas -- cualquier llamada de un gate in-sample cuya
        ventana solapara (o que simplemente estuviera mal formada, ej.
        `window_from=None`) filtraba las fechas reservadas de la campana
        sin insertar ninguna fila en `campaign_oos_looks`, derrotando la
        garantia de la spec de que NO existe accessor alternativo capaz de
        devolver las fechas OOS sin dejar rastro del look revelado. Los
        mensajes de abajo solo interpolan `window_from`/`window_to` -- la
        ventana que el PROPIO caller declaro en su artefacto, nunca secreta
        -- y describen el solape sin revelar contra que fechas exactas se
        comparo."""
        row = self._conn.execute(
            "SELECT is_from, is_to, oos_from, oos_to FROM campaigns WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchone()
        if row is None:
            raise CampaignNotFound(f"campaign_id={campaign_id!r} no existe")
        is_from, is_to = row["is_from"], row["is_to"]
        oos_from, oos_to = row["oos_from"], row["oos_to"]
        if (
            not isinstance(window_from, str)
            or not isinstance(window_to, str)
            or not window_from
            or not window_to
        ):
            raise WindowOverlapsReservedOos(
                f"campaign_id={campaign_id!r}: window_from={window_from!r}/"
                f"window_to={window_to!r} no son fechas legibles -- rehusado "
                f"fail-closed, no se puede probar que respeta la reserva OOS "
                f"congelada de esta campana (las fechas OOS en si NUNCA se "
                f"exponen por esta via -- usar store.reveal_oos_window)"
            )
        # Contencion (Finding I): la ventana debe caer ENTERA dentro de IS,
        # no solo "no dentro de OOS" -- ver docstring.
        if window_from < is_from or window_to > is_to:
            raise WindowOverlapsReservedOos(
                f"campaign_id={campaign_id!r}: la ventana del artefacto "
                f"[{window_from}, {window_to}] no cae completamente dentro "
                f"de la ventana in-sample congelada de esta campana -- "
                f"rehusado, un gate in-sample solo puede aceptar veredictos "
                f"computados ENTERAMENTE dentro de IS (consultar la ventana "
                f"IS via store.get_in_sample_window)"
            )
        # Overlap si NO (window termina antes de que empiece oos, O window
        # empieza despues de que termina oos). Comparacion INCLUSIVA
        # (`<=`/`>=`, Finding B, judgment day round de fix -- CRITICAL): las
        # fechas de este repo son dia-granulares e INCLUSIVAS en ambos
        # extremos (`run_backtest_nautilus.py::_date_range_ms` itera `while
        # dt <= dt_end`; `authoring._validate_windows` ya usa `oos_from <=
        # is_to` con el mismo criterio) -- la version semi-abierta anterior
        # (`<`/`>`) dejaba pasar un artefacto cuyo `window_to == oos_from` (o
        # `window_from == oos_to`) habiendo replayado el DIA COMPLETO
        # reservado en ese extremo.
        if window_from <= oos_to and window_to >= oos_from:
            raise WindowOverlapsReservedOos(
                f"campaign_id={campaign_id!r}: la ventana del artefacto "
                f"[{window_from}, {window_to}] se solapa con la reserva OOS "
                f"congelada de esta campana -- rehusado, ningun gate "
                f"in-sample puede aceptar un veredicto computado "
                f"parcialmente sobre datos reservados (las fechas OOS en si "
                f"NUNCA se exponen por esta via -- usar "
                f"store.reveal_oos_window)"
            )

    # Estados MINTED-o-posterior (Finding J): mismo criterio literal-string
    # que `_OOS_CONSUMING_VERDICTS` de arriba y que los literales de estado
    # (`'IDEA'`, etc.) ya usados en `create_campaign` -- este archivo no
    # importa `campaign.states` (fuera de su regla de imports declarada,
    # "SOLO stdlib + campaign.errors + campaign.schema"), asi que la cadena
    # se espeja aca como literales, no como `CampaignState`. Deliberadamente
    # EXCLUYE `CANDIDATE_REJECTED`: un candidato rechazado (haya llegado a
    # mintear o no) es terminal, no tiene arista de salida, y no deberia
    # poder quemar la unica mirada OOS de la campana.
    _STATES_MINTED_OR_LATER = frozenset({
        "MINTED", "CRIBADO_PASSED", "REPLAY_PASSED", "WFO_PASSED", "TRUE_WFO_PASSED",
        "SENSITIVITY_PASSED", "MONTE_CARLO_PASSED", "SCENARIOS_PASSED", "LATENCY_PASSED",
        "OOS_PASSED", "APPROVED_FOR_PAPER", "PAPER_PASSED", "TESTNET_PASSED",
        "APPROVED_FOR_REAL",
    })

    def _assert_oos_funnel_eligible(self, campaign_id: str, candidate_id: str) -> None:
        """Called under the same write lock as OOS reservation or consumption."""
        table = self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_funnels'").fetchone()
        funnel = (self._conn.execute('SELECT status, winner_candidate_id FROM campaign_funnels WHERE campaign_id=?', (campaign_id,)).fetchone() if table else None)
        if funnel is not None:
            eligible = funnel['status'] == 'WINNER' and funnel['winner_candidate_id'] == candidate_id
        else:
            count = self._conn.execute('SELECT COUNT(*) FROM campaign_candidates WHERE campaign_id=?', (campaign_id,)).fetchone()[0]
            eligible = count <= 1
        if not eligible:
            raise OosRevealNotEligibleError('campaign funnel has no eligible winner')

    def reveal_oos_window(
        self,
        *,
        campaign_id: str,
        candidate_id: str,
        yaml_sha256: str,
        ts_ms: int,
    ) -> tuple[str, str]:
        """EL UNICO accessor de toda la capa que devuelve `(oos_from,
        oos_to)` (spec `campaign-oos-onelook`, "Reveal Is Reading, And
        Reading Is The Only Way To Consume The Look's Existence"). Llamarlo
        ES el acto de revelar -- la fila de `campaign_oos_looks` se INSERTa
        como efecto colateral inevitable de devolver las fechas, dentro de
        la MISMA transaccion que la lectura (nunca hay un camino que
        devuelva las fechas sin dejar rastro).

        Precondiciones del candidato (Finding J, judgment day round de fix
        -- WARNING), verificadas ANTES de tocar `campaign_oos_looks`:
        - `state` debe ser MINTED-o-posterior (`_STATES_MINTED_OR_LATER`) --
          un candidato `GENERATED` o `CANDIDATE_REJECTED` no tiene YAML
          congelado (o nunca llego a tenerlo) y no puede quemar la mirada.
        - El `yaml_sha256` declarado por el caller debe coincidir con el
          `yaml_sha256` YA persistido del candidato (estampado por
          `mint_candidate`) -- un reveal con un hash incorrecto dejaria el
          retry legitimo de `ENGINE_ERROR` (identidad+hash contra la fila ya
          persistida en `campaign_oos_looks`) rehusado para siempre.
        Ambas violaciones levantan `OosRevealNotEligibleError`.

        El PK de `campaign_oos_looks` es `campaign_id` (una mirada por
        CAMPANA, nunca por candidato -- design.md D-4): la PRIMERA llamada
        para una campana inserta la fila y devuelve las fechas. Toda llamada
        posterior se resuelve asi:

        - Mismo `candidate_id` Y mismo `yaml_sha256` que la fila existente,
          Y `verdict IS NULL` (el gate OOS previo termino en `ENGINE_ERROR`,
          nunca consumio la mirada) -> RETRY LEGITIMO: se devuelven las
          MISMAS fechas, sin re-insertar ni mutar la fila (spec "The same
          candidate can retry after an engine crash").
        - Cualquier otro caso (otro `candidate_id`, o `yaml_sha256`
          distinto, o `verdict` ya bindeado) -> `OosAlreadySpentError`: la
          identidad se verifica SIEMPRE, nunca "esta el verdict todavia en
          NULL" solo (spec "A different candidate cannot piggyback on an
          unconsumed reveal via 'retry'" -- candidate identity is checked,
          not merely is the verdict still NULL).

        Identidad (G1/G2, mismo orden que `machine._guard_identity`) se
        verifica ANTES de tocar `campaign_oos_looks`: `campaign_id` debe
        existir (`CampaignNotFound`) y `candidate_id` debe existir bajo ESA
        campana (`CandidateNotFound`, nunca un mismatch cross-campana
        tratado como otra cosa)."""
        try:
            self._conn.execute("BEGIN IMMEDIATE;")
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc):
                raise
            raise StoreBusyError(
                f"timeout esperando el write-lock revelando OOS de "
                f"campaign_id={campaign_id!r}"
            ) from exc

        try:
            campaign_row = self._conn.execute(
                "SELECT oos_from, oos_to FROM campaigns WHERE campaign_id = ?",
                (campaign_id,),
            ).fetchone()
            if campaign_row is None:
                raise CampaignNotFound(f"campaign_id={campaign_id!r} no existe")

            candidate_row = self._conn.execute(
                "SELECT candidate_id, campaign_id, state, yaml_sha256 FROM "
                "campaign_candidates WHERE candidate_id = ?",
                (candidate_id,),
            ).fetchone()
            if candidate_row is None or candidate_row["campaign_id"] != campaign_id:
                raise CandidateNotFound(
                    f"candidate_id={candidate_id!r} no existe bajo "
                    f"campaign_id={campaign_id!r}"
                )

            if candidate_row["state"] not in self._STATES_MINTED_OR_LATER:
                raise OosRevealNotEligibleError(
                    f"candidate_id={candidate_id!r}: state="
                    f"{candidate_row['state']!r} no es MINTED-o-posterior -- "
                    f"un candidato sin YAML congelado (o rechazado antes de "
                    f"mintear) no puede revelar la ventana OOS"
                )
            if candidate_row["yaml_sha256"] != yaml_sha256:
                raise OosRevealNotEligibleError(
                    f"candidate_id={candidate_id!r}: el yaml_sha256 "
                    f"declarado no coincide con el yaml_sha256 minteado y "
                    f"persistido del candidato -- rehusado, un reveal con "
                    f"hash incorrecto dejaria el retry legitimo de "
                    f"ENGINE_ERROR irrecuperable"
                )

            existing = self._conn.execute(
                "SELECT candidate_id, yaml_sha256, verdict FROM "
                "campaign_oos_looks WHERE campaign_id = ?",
                (campaign_id,),
            ).fetchone()

            if existing is None:
                self._assert_oos_funnel_eligible(campaign_id, candidate_id)
                self._conn.execute(
                    "INSERT INTO campaign_oos_looks (campaign_id, "
                    "candidate_id, yaml_sha256, revealed_at_ms, verdict, "
                    "gate_result_id) VALUES (?, ?, ?, ?, NULL, NULL)",
                    (campaign_id, candidate_id, yaml_sha256, ts_ms),
                )
            else:
                is_legitimate_retry = (
                    existing["verdict"] is None
                    and existing["candidate_id"] == candidate_id
                    and existing["yaml_sha256"] == yaml_sha256
                )
                if not is_legitimate_retry:
                    raise OosAlreadySpentError(
                        f"campaign_id={campaign_id!r}: el presupuesto OOS ya "
                        f"fue revelado (candidate_id={existing['candidate_id']!r}, "
                        f"verdict={existing['verdict']!r}) -- rehusado para "
                        f"candidate_id={candidate_id!r} (identidad y hash no "
                        f"matchean un retry legitimo)"
                    )
                self._assert_oos_funnel_eligible(campaign_id, candidate_id)
                # Retry legitimo: no se muta la fila, solo se re-devuelven
                # las mismas fechas ya congeladas de `campaigns`.

            self._conn.execute("COMMIT;")
            return campaign_row["oos_from"], campaign_row["oos_to"]
        except BaseException as exc:
            self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError(
                    f"error de sqlite3 revelando OOS de campaign_id={campaign_id!r}"
                ) from exc
            raise

    # Unicos dos veredictos que legitimamente CONSUMEN la mirada OOS (Finding
    # C, judgment day round de fix -- CRITICAL). `PASS`/`FAIL` son valores
    # `str` literales (no `campaign.contracts.Verdict` -- ese modulo no esta
    # en la regla de imports de este archivo, "SOLO stdlib + campaign.errors
    # + campaign.schema"), mismo patron que los literales de estado
    # (`'IDEA'`, etc.) ya usados en `create_campaign` de mas arriba.
    _OOS_CONSUMING_VERDICTS = frozenset({"PASS", "FAIL"})

    def bind_oos_verdict(
        self,
        *,
        campaign_id: str,
        candidate_id: str,
        verdict: str,
        gate_result_id: int | None,
    ) -> None:
        """Consume = bind one-shot del veredicto (spec `campaign-oos-onelook`,
        "Consume Is A One-Shot Verdict Bind"): `verdict` nace `NULL` en
        `reveal_oos_window`; este metodo lo bindea EXACTAMENTE una vez,
        condicionado a que siga `NULL` en el momento del bind (UPDATE
        condicional atomico scopeado a `campaign_id`). `ENGINE_ERROR` NUNCA
        debe pasar por aca (deja el `verdict` en `NULL` -- ver docstring de
        `reveal_oos_window`, retry legitimo); solo `PASS`/`FAIL` consumen la
        mirada.

        Guard de entrada (Finding C, judgment day round 1 de fix --
        CRITICAL, misma clase de defecto que `UnrecognizedVerdict` en
        `machine.apply_gate_result`): `verdict` se valida contra
        `_OOS_CONSUMING_VERDICTS` ANTES de tocar la fila. Antes, este metodo
        no validaba nada -- bindear `'ENGINE_ERROR'` consumia PERMANENTEMENTE
        la unica mirada de la campana (destruyendo el retry que la spec
        exige), y bindear `verdict=None` "tenia exito" en silencio (`UPDATE
        ... SET verdict=NULL WHERE verdict IS NULL` matchea, `rowcount=1`,
        COMMIT) dejando la mirada SIN consumir mientras el caller creia que
        si. `None`/`'ENGINE_ERROR'`/`'INCONCLUSIVE'`/cualquier valor no
        reconocido se rehusan con `UnrecognizedVerdict`, sin escritura
        alguna.

        Identidad del candidato (Finding E, judgment day round 2 de fix --
        WARNING): `candidate_id` es ahora OBLIGATORIO y se verifica contra
        el `candidate_id` YA persistido en la fila de `campaign_oos_looks`
        (el que `reveal_oos_window` grabo). Antes, este metodo solo recibia
        `campaign_id` + `verdict` + `gate_result_id` -- CUALQUIER caller en
        esta capa que conociera un `campaign_id` podia consumir PERMANENTE-
        MENTE la unica mirada de la campana con un veredicto y un
        `gate_result_id` ARBITRARIOS, sin que ningun gate OOS hubiera
        corrido siquiera, y sin que el candidato que efectivamente revelo
        tuviera nada que ver con el bind. Esto era asimetrico con
        `reveal_oos_window`, que SI verifica identidad+hash estrictamente
        (Finding J). Un `candidate_id` que no coincide con el de la fila se
        rehusa con `OosAlreadySpentError` -- reusa la misma clase que ya
        documenta "la mirada... ya fue consumida... por este mismo
        candidato u otro" (no se inventa una excepcion nueva): el
        presupuesto pertenece al candidato que revelo, y ningun OTRO
        candidato puede bindear un veredicto sobre esa mirada, tenga o no
        `verdict` todavia en `NULL`.

        - Fila inexistente para `campaign_id` (nunca se revelo) ->
          `OosNotRevealedError`: bindear un veredicto sin haber revelado
          primero es un uso invalido del entrypoint, no un intento de doble
          mirada.
        - Fila existe pero `candidate_id` no coincide con el que revelo ->
          `OosAlreadySpentError`: el presupuesto pertenece a OTRO candidato,
          sin importar si su `verdict` sigue `NULL`.
        - Fila existe, `candidate_id` coincide, pero `verdict` ya esta
          bindeado (no matchea el UPDATE condicional `WHERE verdict IS
          NULL`) -> `OosAlreadySpentError`: la mirada ya fue consumida --
          ningun segundo bind se acepta jamas."""
        if verdict not in self._OOS_CONSUMING_VERDICTS:
            raise UnrecognizedVerdict(
                f"campaign_id={campaign_id!r}: verdict={verdict!r} no es "
                f"'PASS' ni 'FAIL' -- bind_oos_verdict rehusa ANTES de "
                f"escribir nada (ENGINE_ERROR deja el verdict en NULL via el "
                f"retry legitimo de reveal_oos_window y NUNCA debe bindearse; "
                f"INCONCLUSIVE y cualquier otro valor tampoco consumen la "
                f"mirada)"
            )

        row = self._conn.execute(
            "SELECT candidate_id, verdict FROM campaign_oos_looks WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchone()
        if row is None:
            raise OosNotRevealedError(
                f"campaign_id={campaign_id!r}: no se puede bindear un "
                f"veredicto OOS antes de revelar la ventana (reveal_oos_window)"
            )
        if row["candidate_id"] != candidate_id:
            raise OosAlreadySpentError(
                f"campaign_id={campaign_id!r}: la mirada OOS pertenece a "
                f"candidate_id={row['candidate_id']!r} (quien la revelo), no "
                f"a candidate_id={candidate_id!r} -- rehusado, solo el "
                f"candidato que revelo puede bindear el veredicto"
            )
        if row["verdict"] is not None:
            raise OosAlreadySpentError(
                f"campaign_id={campaign_id!r}: el veredicto OOS ya fue "
                f"bindeado ({row['verdict']!r}) -- rehusado, un segundo bind "
                f"nunca se acepta"
            )

        try:
            self._conn.execute("BEGIN IMMEDIATE;")
        except sqlite3.OperationalError as exc:
            if not _is_busy_error(exc):
                raise
            raise StoreBusyError(
                f"timeout esperando el write-lock bindeando el veredicto OOS "
                f"de campaign_id={campaign_id!r}"
            ) from exc

        try:
            self._assert_oos_funnel_eligible(campaign_id, candidate_id)
            cursor = self._conn.execute(
                "UPDATE campaign_oos_looks SET verdict = ?, gate_result_id = ? "
                "WHERE campaign_id = ? AND candidate_id = ? AND verdict IS NULL",
                (verdict, gate_result_id, campaign_id, candidate_id),
            )
            if cursor.rowcount != 1:
                raise OosAlreadySpentError(
                    f"campaign_id={campaign_id!r}: el bind concurrente de otro "
                    f"caller ya consumio la mirada OOS, o candidate_id no "
                    f"coincide (carrera perdida o identidad invalida, "
                    f"rowcount={cursor.rowcount})"
                )
            self._conn.execute("COMMIT;")
        except BaseException as exc:
            self._conn.execute("ROLLBACK;")
            if isinstance(exc, sqlite3.OperationalError) and _is_busy_error(exc):
                raise StoreBusyError(
                    f"error de sqlite3 bindeando el veredicto OOS de "
                    f"campaign_id={campaign_id!r}"
                ) from exc
            raise

    # ------------------------------------------------------------------
    # Extensiones Fase 5 (design.md D-1, `campaign/reporting.py` +
    # `backend_nautilus/api/campaign_routes.py`) -- lecturas puras de solo
    # lectura para el reporte de estado, el reporte de run, y el listado
    # HTTP de solo-lectura. Ninguna toca el CAS de estado ni ninguna tabla
    # mutable -- son SELECTs planos, mismo patron de solo-lectura que
    # `get_campaign`/`get_candidate` (PR1b) y `get_in_sample_window`
    # (Fase 3): en modo autocommit (`isolation_level=None`) un SELECT no
    # necesita una transaccion explicita.
    # ------------------------------------------------------------------

    def get_campaign_full(self, campaign_id: str) -> sqlite3.Row | None:
        """Fila completa de `campaigns` (`reporting.py`: campaign_id, ventana
        in-sample, symbol, brief_json, status, created_at_ms) -- a diferencia
        de `get_campaign` (PR1b), que solo proyecta `campaign_id` para el
        guard de existencia G1.

        NUNCA proyecta `oos_from`/`oos_to` (Finding A, judgment day round de
        fix -- BLOCKER/CRITICAL): esta fila alimenta la superficie de
        lectura HTTP de solo-consulta (`api/campaign_routes.py`) y el
        reporte de run (`reporting.build_run_report`), ambos de alcance
        general -- exponer las fechas reservadas por esta via derrotaria la
        garantia de la spec `campaign-oos-onelook` de que
        `store.reveal_oos_window` es el UNICO accessor capaz de devolverlas
        (y el UNICO que deja rastro del reveal). Quien necesite las fechas
        OOS reservadas debe pasar por `reveal_oos_window`."""
        return self._conn.execute(
            "SELECT campaign_id, created_at_ms, symbol, brief_json, is_from, "
            "is_to, status FROM campaigns WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchone()

    def get_candidate_full(self, candidate_id: str) -> sqlite3.Row | None:
        """Fila completa de `campaign_candidates` (`reporting.py`: incluye
        `params_json`/`design_json`/`acceptance_examples_sha256`/
        `created_at_ms`/`updated_at_ms`, ausentes de `get_candidate` (PR1b),
        que solo proyecta las columnas que los guards G2/G5 necesitan)."""
        return self._conn.execute(
            "SELECT candidate_id, campaign_id, state, yaml_path, yaml_sha256, "
            "design_json, params_json, acceptance_examples_sha256, "
            "owner_approval_ts_ms, approved_params_sha256, created_at_ms, "
            "updated_at_ms FROM campaign_candidates WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()

    def list_transitions(self, candidate_id: str) -> list[sqlite3.Row]:
        """Historial COMPLETO de `campaign_transitions` de un candidato,
        ordenado por `id` (orden de escritura -- append-only, spec
        `campaign-state-machine`). Lectura pura, sin filtrar ni resumir --
        `reporting.py` decide que hacer con cada fila."""
        return list(
            self._conn.execute(
                "SELECT id, campaign_id, candidate_id, from_state, to_state, "
                "ts_ms, actor, reason, gate_result_id FROM campaign_transitions "
                "WHERE candidate_id = ? ORDER BY id",
                (candidate_id,),
            ).fetchall()
        )

    def list_gate_results(self, candidate_id: str) -> list[sqlite3.Row]:
        """Historial COMPLETO de `campaign_gate_results` de un candidato,
        ordenado por `id` -- incluye TODA evidencia persistida (PASS/FAIL/
        INCONCLUSIVE/ENGINE_ERROR, y reintentos), nunca solo la mas
        reciente: `reporting.py` decide cual fila es autoritativa para cada
        stage."""
        return list(
            self._conn.execute(
                "SELECT id, campaign_id, candidate_id, gate_id, verdict, "
                "artifact_path, artifact_sha256, details_json, produced_at_ms "
                "FROM campaign_gate_results WHERE candidate_id = ? ORDER BY id",
                (candidate_id,),
            ).fetchall()
        )

    def list_campaigns(self) -> list[sqlite3.Row]:
        """Todas las campanas, orden `created_at_ms` (mas antigua primero) --
        listado para el front-end/API de solo-lectura (`reporting.py` +
        `api/campaign_routes.py`, Fase 5). Lectura pura.

        NUNCA proyecta `oos_from`/`oos_to` (Finding A, judgment day round de
        fix -- BLOCKER/CRITICAL): este listado sirve `GET /api/campaigns`
        sin ningun reveal registrado, para CUALQUIER campana -- exponer las
        fechas reservadas aca serviria el canal de data-snooping que la capa
        entera existe para cerrar. Ver `get_campaign_full` (mismo criterio)
        y `reveal_oos_window` (el UNICO camino legitimo)."""
        return list(
            self._conn.execute(
                "SELECT campaign_id, created_at_ms, symbol, is_from, is_to, "
                "status FROM campaigns ORDER BY created_at_ms"
            ).fetchall()
        )

    def list_candidates_for_campaign(self, campaign_id: str) -> list[sqlite3.Row]:
        """Todos los candidatos de una campana, orden `created_at_ms` --
        listado para el front-end/API de solo-lectura. Lectura pura."""
        return list(
            self._conn.execute(
                "SELECT candidate_id, campaign_id, state, yaml_path, "
                "yaml_sha256, owner_approval_ts_ms, created_at_ms, "
                "updated_at_ms FROM campaign_candidates WHERE campaign_id = ? "
                "ORDER BY created_at_ms",
                (campaign_id,),
            ).fetchall()
        )

    def get_oos_status(self, campaign_id: str) -> tuple[bool, bool]:
        """Predicado `(revealed, consumed)` DERIVADO de la existencia de la
        fila y de su `verdict` -- NUNCA de una columna booleana/flag/estado
        persistida (spec `campaign-oos-onelook`, "'OOS Closed' Is Derived
        From Row Existence And Verdict, Never Persisted As A State"). No
        expone `oos_from`/`oos_to` -- solo el par booleano; el UNICO camino
        para las fechas sigue siendo `reveal_oos_window`."""
        row = self._conn.execute(
            "SELECT verdict FROM campaign_oos_looks WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchone()
        if row is None:
            return (False, False)
        return (True, row["verdict"] is not None)
