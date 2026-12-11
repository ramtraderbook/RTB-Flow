"""Endpoints API de SOLO LECTURA para la capa de gobierno de campanas
(`backend_nautilus/campaign/`, Fase 5 de `campaign-governance-layer`).

Routes:
- GET /api/campaigns/executions — state-only execution index and config links.
- GET /api/campaigns/results — terminal states and historical INCONCLUSIVE attempts.
- GET /api/campaigns/library — immutable versions, request metadata and links.
- GET /api/campaigns/library/{strategy_id}/versions/{yaml_sha256}/yaml
      Exact stored bytes; identifiers are URL-encoded, not filesystem paths.
      404 missing pair; 409 corrupt binding. See docs/CAMPAIGN_LIBRARY_API.md.
      All routes use existing-only read-only connections and owned snapshots.
- GET /api/campaigns
      Lista todas las campanas conocidas (`campaigns`), orden `created_at_ms`.

- GET /api/campaigns/{campaign_id}/candidates
      Lista los candidatos de UNA campana (`campaign_candidates`), orden
      `created_at_ms`. 404 si `campaign_id` no existe.

- GET /api/campaigns/{campaign_id}/candidates/{candidate_id}/transitions
      Historial COMPLETO de `campaign_transitions` de un candidato, orden de
      escritura (append-only). 404 si campana/candidato no existen.

- GET /api/campaigns/{campaign_id}/candidates/{candidate_id}/report
      Reporte de estado fail-closed (`campaign.reporting.
      build_candidate_status_report`) -- un panel por cada gate_id conocido,
      ausente reportado como tal, nunca inventado. 404 si campana/candidato
      no existen; 409 si el reporte detecta una evidencia persistida
      inconsistente (`ReportIntegrityError`) y se rehusa a renderizar.

- GET /api/campaigns/{campaign_id}/candidates/{candidate_id}/run-report
      Reporte de run autoria-hasta-backtest (`campaign.reporting.
      build_run_report`) -- la ventana in-sample, `oos_status` (SOLO el
      estado "reserved"/"revealed"/"consumed", NUNCA `oos_from`/`oos_to`,
      Finding A), metricas IS del ultimo SMOKE, `unsatisfiable_risk_skips`
      (SIEMPRE `"not_modeled"`), parametros inferidos/aprobacion, hash
      minteado. Mismos codigos de error que `/report` arriba.

**GUARDRAIL DURO DE ESTE SLICE (launch prompt, Fase 5 tarea 5.2): SOLO
LECTURA.** Ningun endpoint de este router muta el estado de una campana,
arma nada, ni gasta la mirada OOS -- todos delegan EXCLUSIVAMENTE en
lecturas de `CampaignStore` (listados directos) o en
`campaign.reporting.build_*` (que a su vez son puramente de lectura, ver
docstring de modulo de `reporting.py`). Las acciones mutantes viven separadas en `campaign_actions.py` y usan
`require_campaign_mutation_access`; las lecturas permanecen GET-only.

**No solo no gasta la mirada -- tampoco la revela (Finding A, judgment day
round de fix -- BLOCKER/CRITICAL).** Ningun endpoint de este router expone
`oos_from`/`oos_to` (ni datos suficientes para derivarlos): `list_campaigns`
sirve `status`, no las fechas reservadas; `/run-report` sirve `oos_status`
("reserved"/"revealed"/"consumed"), nunca las fechas. `store.
reveal_oos_window` sigue siendo el UNICO camino a esas fechas, y solo es
alcanzable desde el gate OOS, jamas desde este router HTTP.

Notas de implementacion:
- Mismo patron de exposicion que los routers hermanos de solo-consulta
  (`robustness_routes.py`, `wfo_routes.py`, `scenarios_routes.py`): un
  `APIRouter` importado y registrado en `backend/main.py` bajo el mismo
  guard `try/except ImportError`, sin autenticacion adicional a la que esos
  routers ya tienen (ninguna, salvo el propio binding de red del backend --
  `RTB_LIVE_API_TOKEN` tambien protege las acciones mutantes de campana
  cuando esta configurado; estas lecturas no requieren token).
- `CampaignStore` abre una conexion sqlite3 sincrona por request (mismo
  costo marginal que cualquier conexion sqlite3 local; no hay pool porque
  ningun otro modulo de `campaign/` lo usa tampoco). **Este router NO llama
  `ensure_schema()`** (Finding G, judgment day round de fix -- SUGGESTION:
  antes, CADA GET corria `CREATE TABLE`/`ALTER TABLE` + `COMMIT` sobre
  `rtbflow.db` -- un archivo COMPARTIDO con el runtime legacy en caliente --
  antes de cualquier lectura; ademas, sobre un filesystem read-only, ese DDL
  hace que un endpoint de "solo lectura" falle con un 500 en vez de servir
  la lectura). El schema se asume YA CREADO (por `backend/storage/
  database.py` o por el path de escritura de `campaign/`, ambos corren
  `ensure_schema()`/`_reconcile_columns` antes de mutar); si la tabla no
  existe todavia, `sqlite3.OperationalError` ("no such table") se traduce a
  un 503 limpio (`_translate_missing_schema`) en vez de un 500 crudo. Los
  tests de este router (`test_campaign_routes.py`) siguen pre-creando el
  schema en su fixture ANTES de golpear el router, mismo patron previo.
- Lab puede suministrar su ruta compartida por contexto de request; el
  default sigue usando `PROJECT_ROOT` sin depender del cwd.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import re
import sqlite3
from typing import Any, Iterator, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response

from backend_nautilus.api._subprocess_job import PROJECT_ROOT
from backend_nautilus.campaign import reporting, execution_views, library_views, paged_views, performance
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.errors import (
    CampaignNotFound,
    CandidateNotFound,
    ReportIntegrityError,
)
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.public_redaction import redact_reserved


class _PublicRedactionError(ReportIntegrityError):
    pass


def _redact_campaign(store, campaign_id, payload):
    try:
        try:
            campaign = store._conn.execute(
                'SELECT oos_from, oos_to FROM campaigns WHERE campaign_id = ?', (campaign_id,)
            ).fetchone()
        except sqlite3.OperationalError as exc:
            # A database without the campaigns table holds no reserved window.
            if 'no such table: campaigns' not in str(exc):
                raise
            campaign = None
        if campaign is None:
            # No campaign row means no reserved window exists to protect.
            return payload
        return redact_reserved(payload, campaign['oos_from'], campaign['oos_to'])
    except Exception as exc:
        raise _PublicRedactionError('public redaction failed') from exc


def _redact_items(store, items):
    return [_redact_campaign(store, item['campaign_id'], item) for item in items]

router = APIRouter(prefix="/api/campaigns")

# Mismo archivo que `backend/storage/database.py::DB_PATH = "rtbflow.db"`
# (design.md D-6, "Single Shared Database") -- resuelto a ruta absoluta via
# `PROJECT_ROOT` (mismo precedente que `campaign/driver.py`'s `_BACKTEST_CLI`/
# `_WFO_CLI`) para no depender del cwd del proceso que sirve este router.
_DB_PATH = str(PROJECT_ROOT / "rtbflow.db")
lab_db_path = contextvars.ContextVar("campaign_lab_db_path", default=None)


def _open_store() -> CampaignStore:
    """Abre una conexion de solo-consulta. NUNCA llama `ensure_schema()`
    (Finding G, judgment day round de fix -- SUGGESTION): un GET de solo
    lectura no debe correr DDL sobre un archivo compartido con el runtime
    legacy en caliente -- el schema se asume ya creado por el path de
    escritura. Ver `_translate_missing_schema` para el fallo limpio cuando
    no lo esta."""
    return CampaignStore(lab_db_path.get() or _DB_PATH, read_only=True)


_MISSING_SCHEMA_MARKERS = ("no such table", "no such column")


def _translate_missing_schema(exc: sqlite3.OperationalError) -> HTTPException:
    """Traduce un `sqlite3.OperationalError` de schema ausente O
    parcialmente migrado a un 503 limpio -- NUNCA un 500 crudo (Finding G,
    y Finding D del round 2, WARNING). Cualquier OTRO `OperationalError`
    (disco corrupto, filesystem read-only sobre una tabla que SI existe,
    etc.) se re-propaga tal cual: este router no inventa un codigo de
    estado para fallos que no reconoce.

    "no such column" (Finding D, judgment day round 2 de fix -- WARNING):
    `approved_params_sha256` NUNCA esta en el `CREATE TABLE` de
    `campaign_candidates` -- solo existe como target aditivo de
    `_reconcile_columns` (`schema.py::CAMPAIGN_CANDIDATES_ADDED_COLUMNS` vs
    `CREATE_CAMPAIGN_CANDIDATES`). Sobre una `rtbflow.db` parcialmente
    migrada (tabla creada, columna aditiva todavia no reconciliada),
    `get_candidate_full`/`get_candidate` -- que SIEMPRE proyectan esa
    columna -- levantaban `"no such column"` en vez de `"no such table"`,
    y ese mensaje NO estaba cubierto: `/report`/`/run-report` fallaban con
    un 500 crudo en cada lectura, donde antes de Finding G el
    `ensure_schema()` per-request se auto-sanaba en silencio. La senal
    limpia (503, "el schema no esta listo") es identica para ambos casos --
    el punto es nunca dejar escapar el stack trace, no distinguir cual
    reconciliacion falta."""
    return HTTPException(
        status_code=503,
        detail=(
            "campaign schema not initialized (or not fully migrated) on "
            "rtbflow.db -- this read-only router never runs DDL; run the "
            "write-path ensure_schema() first"
        ),
    )


@contextlib.contextmanager
def _store_session() -> Iterator[CampaignStore]:
    """Abre y cierra una sesion de solo-lectura, traduciendo un schema
    ausente O parcialmente migrado a un 503 limpio (Finding G + Finding D
    del round 2) sin importar en QUE punto del cuerpo de la ruta se dispare
    el `sqlite3.OperationalError` -- primer SELECT del guard de existencia,
    o un SELECT posterior dentro de `campaign.reporting.build_*`."""
    try:
        with _open_store() as store:
            with store.read_snapshot():
                yield store
    except _PublicRedactionError as exc:
        raise HTTPException(status_code=409, detail="public redaction failed") from exc
    except ReportIntegrityError as exc:
        safe_categories = {'invalid library integrity', 'invalid gate identifier',
                           'invalid gate verdict', 'invalid candidate campaign'}
        detail = str(exc) if str(exc) in safe_categories else 'Campaign evidence integrity check failed'
        raise HTTPException(status_code=409, detail=detail) from exc
    except sqlite3.OperationalError as exc:
        message = str(exc).lower()
        if (getattr(exc, 'sqlite_errorcode', None) == sqlite3.SQLITE_CANTOPEN
                or any(marker in message for marker in _MISSING_SCHEMA_MARKERS)):
            raise _translate_missing_schema(exc) from exc
        raise


@router.get('/executions')
def execution_index():
    """Candidate state metadata; use existing reports for validated evidence."""
    with _store_session() as store:
        return _redact_items(store, execution_views.list_executions(store))


@router.get('/results')
def result_index():
    """Terminal states and historical attempts without invented currentness."""
    with _store_session() as store:
        return _redact_items(store, execution_views.list_results(store))


@router.get('/executions/page')
@router.get('/results/page')
def paged_index(
    request: Request,
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(25, ge=1, le=100),
    q: str | None = Query(None, max_length=128),
    state: CampaignState | None = None,
    sort: Literal['newest', 'oldest'] = 'newest',
):
    with _store_session() as store:
        result = paged_views.page_index(store, results=request.url.path.endswith('/results/page'),
            page=page, page_size=page_size, q=q, state=state.value if state else None, sort=sort)
        result['items'] = _redact_items(store, result['items'])
        return result


@router.get('/library')
def library_index():
    """Immutable versions and request links, not a promotion or arming path."""
    with _store_session() as store:
        return library_views.list_library(store)


@router.get('/library/{strategy_id:path}/versions/{yaml_sha256}/yaml')
def library_yaml(strategy_id: str, yaml_sha256: str):
    """Export stored exact bytes, never resolve a caller-provided filesystem path."""
    with _store_session() as store:
        try:
            data = library_views.read_library_yaml(
                store, strategy_id=strategy_id, yaml_sha256=yaml_sha256)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail='strategy version not found') from exc
        return Response(content=data, media_type='application/yaml', headers={
            'Content-Disposition': f'attachment; filename="{yaml_sha256}.yaml"',
        })


def _row_to_campaign_dict(row: Any) -> dict[str, Any]:
    # NUNCA proyecta `oos_from`/`oos_to` (Finding A, judgment day round de
    # fix -- BLOCKER/CRITICAL): `row` viene de `CampaignStore.list_campaigns`/
    # `get_campaign`, cuyos SELECTs ya no proyectan esas columnas -- pero
    # este dict tampoco las agregaria aunque el SELECT las trajera. Las
    # fechas reservadas SOLO se obtienen via `store.reveal_oos_window`
    # (sin superficie HTTP), nunca por este listado de solo-lectura.
    return {
        "campaign_id": row["campaign_id"],
        "created_at_ms": row["created_at_ms"],
        "symbol": row["symbol"],
        "is_from": row["is_from"],
        "is_to": row["is_to"],
        "status": row["status"],
    }


def _public_timestamp(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def _public_state(value: Any) -> str | None:
    return value if isinstance(value, str) and value in {state.value for state in CampaignState} else None


def _row_to_candidate_dict(row: Any) -> dict[str, Any]:
    return {
        "candidate_id": row["candidate_id"],
        "campaign_id": row["campaign_id"],
        "state": row["state"],
        "yaml_path": None,
        "yaml_sha256": row["yaml_sha256"] if isinstance(row["yaml_sha256"], str) and re.fullmatch(r'[0-9a-f]{64}', row["yaml_sha256"]) else None,
        "owner_approval_ts_ms": _public_timestamp(row["owner_approval_ts_ms"]),
        "created_at_ms": _public_timestamp(row["created_at_ms"]),
        "updated_at_ms": _public_timestamp(row["updated_at_ms"]),
    }


def _public_transition_reason(reason):
    if reason is None:
        return None
    if reason in {"terminal rejected", "unverifiable Cribado artifact"}:
        return reason
    return "Motivo registrado no público"


def _public_actor(actor: Any) -> bool:
    """Human actors match the validated pattern; machine actors are `gate:<known gate>`."""
    from backend_nautilus.campaign.contracts import GATE_TARGETS
    if not isinstance(actor, str):
        return False
    if actor.startswith("gate:"):
        return actor[5:] in GATE_TARGETS
    return re.fullmatch(r'[A-Za-z0-9_.@-]{1,64}', actor) is not None


def _row_to_transition_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "from_state": _public_state(row["from_state"]),
        "to_state": _public_state(row["to_state"]),
        "ts_ms": row["ts_ms"],
        "actor": row["actor"] if _public_actor(row["actor"]) else None,
        "reason": _public_transition_reason(row["reason"]),
        "gate_result_id": row["gate_result_id"],
    }


@router.get("")
@router.get("/")
def list_campaigns() -> list[dict[str, Any]]:
    """Lista todas las campanas conocidas, orden `created_at_ms`."""
    with _store_session() as store:
        return _redact_items(store, [_row_to_campaign_dict(row) for row in store.list_campaigns()])


@router.get("/{campaign_id}/candidates")
def list_candidates(campaign_id: str) -> list[dict[str, Any]]:
    """Lista los candidatos de una campana. 404 si `campaign_id` no existe."""
    with _store_session() as store:
        if store.get_campaign(campaign_id) is None:
            raise HTTPException(status_code=404, detail="campaign not found")
        return _redact_campaign(store, campaign_id, [
            {**_row_to_candidate_dict(row),
             'inferred_parameters_approved': reporting._approved_parameters(store.get_candidate_full(row['candidate_id']))[0]}
            for row in store.list_candidates_for_campaign(campaign_id)
        ])


@router.get("/{campaign_id}/candidates/{candidate_id}/transitions")
def get_transition_log(campaign_id: str, candidate_id: str) -> list[dict[str, Any]]:
    """Historial completo de transiciones de un candidato. 404 si campana/
    candidato no existen (o el candidato pertenece a OTRA campana)."""
    with _store_session() as store:
        if store.get_campaign(campaign_id) is None:
            raise HTTPException(status_code=404, detail="campaign not found")
        candidate_row = store.get_candidate(candidate_id)
        if candidate_row is None or candidate_row["campaign_id"] != campaign_id:
            raise HTTPException(
                status_code=404,
                detail="candidate not found",
            )
        return _redact_campaign(store, campaign_id, [
            _row_to_transition_dict(row) for row in store.list_transitions(candidate_id)
        ])


@router.get("/{campaign_id}/candidates/{candidate_id}/report")
def get_candidate_report(campaign_id: str, candidate_id: str) -> dict[str, Any]:
    """Reporte de estado fail-closed. 404 si campana/candidato no existen;
    409 si la evidencia persistida es internamente inconsistente
    (`ReportIntegrityError` -- el reporte se rehusa a renderizar).
    Incluye politica WFO sellada y observabilidad diagnostica de solo lectura."""
    from backend_nautilus.api.campaign_actions import _now_ms
    with _store_session() as store:
        try:
            report = reporting.build_candidate_status_report(
                store, campaign_id=campaign_id, candidate_id=candidate_id, now_ms=_now_ms()
            )
        except (CampaignNotFound, CandidateNotFound) as exc:
            raise HTTPException(status_code=404, detail='campaign not found' if isinstance(exc, CampaignNotFound) else 'candidate not found') from exc
        except ReportIntegrityError as exc:
            gate_id = getattr(exc, 'public_gate_id', None)
            detail = 'Campaign evidence integrity check failed'
            if isinstance(gate_id, str) and gate_id in reporting._STAGE_ORDER:
                detail += f" (gate_id='{gate_id}')"
            raise HTTPException(status_code=409, detail=detail) from exc
        return _redact_campaign(store, campaign_id, dataclasses.asdict(report))


@router.get("/{campaign_id}/candidates/{candidate_id}/performance")
def get_candidate_performance(campaign_id: str, candidate_id: str) -> dict[str, Any]:
    """Read-only performance projection with the same error mapping as report."""
    with _store_session() as store:
        try:
            return _redact_campaign(store, campaign_id, performance.build_performance(store, campaign_id=campaign_id, candidate_id=candidate_id))
        except (CampaignNotFound, CandidateNotFound) as exc:
            raise HTTPException(status_code=404, detail='campaign not found' if isinstance(exc, CampaignNotFound) else 'candidate not found') from exc


@router.get("/{campaign_id}/candidates/{candidate_id}/run-report")
def get_run_report(campaign_id: str, candidate_id: str) -> dict[str, Any]:
    """Reporte de run con politica WFO, eventos, alertas y stress MC verificado.
    Proyeccion diagnostica de solo lectura; mismos errores que `/report`."""
    from backend_nautilus.api.campaign_actions import _now_ms
    with _store_session() as store:
        try:
            report = reporting.build_run_report(
                store, campaign_id=campaign_id, candidate_id=candidate_id, now_ms=_now_ms()
            )
        except (CampaignNotFound, CandidateNotFound) as exc:
            raise HTTPException(status_code=404, detail='campaign not found' if isinstance(exc, CampaignNotFound) else 'candidate not found') from exc
        except ReportIntegrityError as exc:
            raise HTTPException(status_code=409, detail="Campaign evidence integrity check failed") from exc
        payload = dataclasses.asdict(report)
        payload['inferred_parameters_json'] = reporting.public_parameters_json(report.inferred_parameters_json)
        digest = report.minted_yaml_sha256
        payload['minted_yaml_sha256'] = digest if isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest) else None
        return _redact_campaign(store, campaign_id, payload)


# Both component routers already own the full campaign prefix.
from backend_nautilus.api.campaign_actions import router as actions_router

_combined_router = APIRouter()
_combined_router.include_router(router)
_combined_router.include_router(actions_router)
router = _combined_router
