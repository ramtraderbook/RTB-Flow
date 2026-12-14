"""DDL unica para las tablas de la capa de gobierno de campanas (design.md D-6).

Fuente unica de verdad: tanto `backend/storage/database.py::_create_tables`
(aiosqlite) como `CampaignStore.ensure_schema()` (`store.py`, sqlite3
sincrono bajo `.venv-nautilus`) ejecutan EXACTAMENTE estos strings -- ningun
lado define su propia copia de la DDL (spec `campaign-persistence` "Single
Shared Database, No New Database File").

Los mapas `*_ADDED_COLUMNS` nacen vacios y siguen la misma convencion
aditiva que `SIGNAL_HISTORY_ADDED_COLUMNS`
(`backend/storage/database.py:80-90`): cualquier columna nueva que agregue
un cambio futuro se declara aca, nunca editando el `CREATE TABLE` de una
tabla ya en produccion (spec "Additive-Only Table Creation, No
Down-Migrations").

SOLO stdlib -- design.md D-1, tabla de imports: ni siquiera `sqlite3` (solo
strings DDL; `store.py` y `database.py` son quienes los ejecutan).
"""

from __future__ import annotations

CREATE_CAMPAIGNS = """
CREATE TABLE IF NOT EXISTS campaigns (
    campaign_id TEXT PRIMARY KEY,
    created_at_ms INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    brief_json TEXT NOT NULL,
    is_from TEXT NOT NULL,
    is_to TEXT NOT NULL,
    oos_from TEXT NOT NULL,
    oos_to TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
);
"""

CREATE_CAMPAIGN_CANDIDATES = """
CREATE TABLE IF NOT EXISTS campaign_candidates (
    candidate_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    state TEXT NOT NULL,
    yaml_path TEXT,
    yaml_sha256 TEXT,
    design_json TEXT,
    params_json TEXT,
    acceptance_examples_sha256 TEXT,
    owner_approval_ts_ms INTEGER,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);
"""

CREATE_CAMPAIGN_TRANSITIONS = """
CREATE TABLE IF NOT EXISTS campaign_transitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT,
    gate_result_id INTEGER
);
"""

CREATE_CAMPAIGN_GATE_RESULTS = """
CREATE TABLE IF NOT EXISTS campaign_gate_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    gate_id TEXT NOT NULL,
    verdict TEXT NOT NULL,
    artifact_path TEXT,
    artifact_sha256 TEXT,
    details_json TEXT NOT NULL,
    produced_at_ms INTEGER NOT NULL
);
"""

CREATE_CAMPAIGN_OOS_LOOKS = """
CREATE TABLE IF NOT EXISTS campaign_oos_looks (
    campaign_id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL,
    yaml_sha256 TEXT NOT NULL,
    revealed_at_ms INTEGER NOT NULL,
    verdict TEXT,
    gate_result_id INTEGER
);
"""

CREATE_CAMPAIGN_STRATEGY_VERSIONS = """
CREATE TABLE IF NOT EXISTS campaign_strategy_versions (
    version_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    yaml_bytes BLOB NOT NULL
);
"""

CREATE_CAMPAIGN_STRATEGY_CONFIGS = """
CREATE TABLE IF NOT EXISTS campaign_strategy_configs (
    config_id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL,
    brief_json TEXT NOT NULL
);
"""

CREATE_CAMPAIGN_STRATEGY_LINKS = """
CREATE TABLE IF NOT EXISTS campaign_strategy_links (
    candidate_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    config_id TEXT NOT NULL
);
"""

CREATE_CAMPAIGN_OPTIMIZATION_PROMOTIONS = """
CREATE TABLE IF NOT EXISTS campaign_optimization_promotions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, campaign_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL, previous_config_id TEXT NOT NULL,
    config_id TEXT NOT NULL, expected_state TEXT NOT NULL,
    approved_params_sha256 TEXT NOT NULL
);
"""

CREATE_CAMPAIGN_STAGE_RUNS = """
CREATE TABLE IF NOT EXISTS campaign_stage_runs (
    run_id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
    stage TEXT NOT NULL, plan_sha256 TEXT NOT NULL, input_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('SPAWNING','RUNNING','COMPLETE','FAILED','RELEASED','ABANDONED')),
    owner_id TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_created_at REAL NOT NULL,
    child_pid INTEGER, child_created_at REAL, heartbeat_at_ms INTEGER NOT NULL,
    lease_expires_at_ms INTEGER NOT NULL, deadline_at_ms INTEGER, attempt INTEGER NOT NULL,
    created_at_ms INTEGER NOT NULL, completed_at_ms INTEGER, evidence_ref TEXT,
    recovery_proof_json TEXT
);
"""

CREATE_CAMPAIGN_STAGE_RUNS_ACTIVE_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS campaign_stage_runs_active
ON campaign_stage_runs(candidate_id, stage) WHERE status IN ('SPAWNING', 'RUNNING');
"""

CREATE_CAMPAIGN_DISPATCH_LEDGER = """
CREATE TABLE IF NOT EXISTS campaign_dispatch_ledger (
    dispatch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
    stage TEXT NOT NULL, dispatch_type TEXT NOT NULL, trial_identity TEXT NOT NULL,
    trial_class TEXT NOT NULL CHECK (trial_class IN ('selection', 'validation')),
    started INTEGER NOT NULL DEFAULT 1 CHECK (started = 1),
    started_at_ms INTEGER NOT NULL, outcome TEXT, outcome_at_ms INTEGER,
    CHECK ((outcome IS NULL AND outcome_at_ms IS NULL) OR
           (outcome IS NOT NULL AND outcome_at_ms IS NOT NULL))
);
"""

CREATE_CAMPAIGN_EVENTS = """
CREATE TABLE IF NOT EXISTS campaign_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version INTEGER NOT NULL DEFAULT 1,
    campaign_id TEXT NOT NULL,
    candidate_id TEXT,
    stage_run_id TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('campaign_started','stage_started','stage_transition',
        'verdict','engine_error','stall_detected','stall_cleared')),
    stage TEXT,
    payload_json TEXT NOT NULL,
    at_ms INTEGER NOT NULL,
    dedup_key TEXT UNIQUE
);
"""

CREATE_CAMPAIGN_EVENTS_NO_UPDATE = """
CREATE TRIGGER IF NOT EXISTS campaign_events_no_update BEFORE UPDATE ON campaign_events
BEGIN SELECT RAISE(ABORT, 'campaign events are append-only'); END;
"""
CREATE_CAMPAIGN_EVENTS_NO_DELETE = """
CREATE TRIGGER IF NOT EXISTS campaign_events_no_delete BEFORE DELETE ON campaign_events
BEGIN SELECT RAISE(ABORT, 'campaign events are append-only'); END;
"""

# Trusted DB boundary: a principal able to DROP TRIGGER can bypass these guards.
CREATE_CAMPAIGN_EVENTS_NO_REPLACE = """
CREATE TRIGGER IF NOT EXISTS campaign_events_no_replace BEFORE INSERT ON campaign_events
WHEN EXISTS (SELECT 1 FROM campaign_events WHERE id = NEW.id OR
             (NEW.dedup_key IS NOT NULL AND dedup_key = NEW.dedup_key))
BEGIN SELECT RAISE(ABORT, 'campaign events are append-only'); END;
"""

# Orden de creacion: sin FKs declaradas (mismo estilo que el resto de
# `database.py`), asi que el orden es cosmetico -- se conserva el orden
# logico del DDL de design.md D-6.
CREATE_WFO_POLICY_SEALS = """
CREATE TABLE IF NOT EXISTS campaign_wfo_policy_seals (
    campaign_id TEXT PRIMARY KEY, sealed_json TEXT NOT NULL,
    sha256 TEXT NOT NULL, created_at_ms INTEGER NOT NULL
);
"""
CREATE_WFO_POLICY_SEALS_NO_UPDATE = """
CREATE TRIGGER IF NOT EXISTS campaign_wfo_seal_no_update BEFORE UPDATE ON campaign_wfo_policy_seals
BEGIN SELECT RAISE(ABORT, 'WFO policy seal is immutable'); END;
"""
CREATE_WFO_POLICY_SEALS_NO_DELETE = """
CREATE TRIGGER IF NOT EXISTS campaign_wfo_seal_no_delete BEFORE DELETE ON campaign_wfo_policy_seals
BEGIN SELECT RAISE(ABORT, 'WFO policy seal is immutable'); END;
"""

CREATE_WFO_POLICY_SEALS_NO_REPLACE = """
CREATE TRIGGER IF NOT EXISTS campaign_wfo_seal_no_replace BEFORE INSERT ON campaign_wfo_policy_seals
WHEN EXISTS (SELECT 1 FROM campaign_wfo_policy_seals WHERE campaign_id = NEW.campaign_id)
BEGIN SELECT RAISE(ABORT, 'WFO policy seal is immutable'); END;
"""

CAMPAIGN_TABLES_DDL: tuple[str, ...] = (
    CREATE_CAMPAIGNS,
    CREATE_CAMPAIGN_CANDIDATES,
    CREATE_CAMPAIGN_TRANSITIONS,
    CREATE_CAMPAIGN_GATE_RESULTS,
    CREATE_CAMPAIGN_OOS_LOOKS,
    CREATE_CAMPAIGN_STRATEGY_VERSIONS,
    CREATE_CAMPAIGN_STRATEGY_CONFIGS,
    CREATE_CAMPAIGN_STRATEGY_LINKS,
    CREATE_CAMPAIGN_STAGE_RUNS,
    CREATE_CAMPAIGN_STAGE_RUNS_ACTIVE_INDEX,
    CREATE_CAMPAIGN_OPTIMIZATION_PROMOTIONS,
    CREATE_CAMPAIGN_DISPATCH_LEDGER,
    CREATE_CAMPAIGN_EVENTS,
    CREATE_WFO_POLICY_SEALS,
    CREATE_WFO_POLICY_SEALS_NO_UPDATE,
    CREATE_WFO_POLICY_SEALS_NO_DELETE,
    CREATE_WFO_POLICY_SEALS_NO_REPLACE,
)

# Mapas aditivos (convencion `_reconcile_columns`, ver docstring de modulo).
# Cualquier columna nueva futura se declara aca, nunca en el `CREATE TABLE`
# de una tabla ya en produccion.
CAMPAIGNS_ADDED_COLUMNS: dict[str, str] = {"evidence_profile": "TEXT"}

# `approved_params_sha256` (judgment day round 1, Finding A -- CRITICAL):
# hash de contenido del espacio de parametros que el owner efectivamente
# aprobo (estampado por `CampaignStore.approve_parameters()` y por
# `CampaignStore.create_campaign()` en el atajo de auto-aprobacion cuando el
# brief trae la seccion (7) no vacia). `machine.mint()` lo compara contra el
# hash del espacio de parametros que el caller declara estar minteando --
# antes, `mint()` no leia `params_json` en absoluto, asi que el checkpoint
# del owner quedaba "presence-only" y nunca atado al contenido especifico
# que aprobaba (spec `strategy-authoring-frontend`, escenario "Approval
# bound to a stale proposal does not unblock a changed one").
CAMPAIGN_CANDIDATES_ADDED_COLUMNS: dict[str, str] = {
    "approved_params_sha256": "TEXT",
}
CAMPAIGN_TRANSITIONS_ADDED_COLUMNS: dict[str, str] = {}
CAMPAIGN_GATE_RESULTS_ADDED_COLUMNS: dict[str, str] = {
    "evidence_profile": "TEXT",
    "evidence_scope": "TEXT",
    "full_is_performance_claim": "INTEGER",
    "producer_id": "TEXT",
    "cache_mode": "TEXT",
}
CAMPAIGN_OOS_LOOKS_ADDED_COLUMNS: dict[str, str] = {}

# Tabla de reconciliacion: (nombre_de_tabla, mapa_de_columnas_agregadas).
# `database.py::_create_tables` y `CampaignStore.ensure_schema()` iteran esta
# tupla para llamar su respectivo `_reconcile_columns` por cada tabla --
# fuente unica tambien para el PAR (tabla, mapa), no solo para la DDL.
CAMPAIGN_RECONCILE_TARGETS: tuple[tuple[str, dict[str, str]], ...] = (
    ("campaigns", CAMPAIGNS_ADDED_COLUMNS),
    ("campaign_candidates", CAMPAIGN_CANDIDATES_ADDED_COLUMNS),
    ("campaign_transitions", CAMPAIGN_TRANSITIONS_ADDED_COLUMNS),
    ("campaign_gate_results", CAMPAIGN_GATE_RESULTS_ADDED_COLUMNS),
    ("campaign_oos_looks", CAMPAIGN_OOS_LOOKS_ADDED_COLUMNS),
    ("campaign_stage_runs", {}),
)
