"""Campaign read views and the shared mutation-access dependency."""
import hmac
import json
import ntpath
import re
import stat
import os
import sqlite3
import tempfile
import time
import subprocess
import sys
import threading
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend_nautilus.campaign.errors import CampaignError, CampaignNotFound, CandidateNotFound
from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
from backend_nautilus.campaign.funnel import FunnelNotReady, FunnelStore
from backend_nautilus.campaign.intake import add_variant, create
from backend_nautilus.campaign.library import get_strategy_config, list_strategy_links
from backend_nautilus.approval.windows_process import WindowsJobProcess
from backend_nautilus.campaign.preflight import run_preflight, ADVISORY_MESSAGES
from backend_nautilus.campaign.store import CampaignStore, _open_db
from scripts.run_campaign import approve_checkpoint

router = APIRouter(prefix='/api/campaigns')


def require_campaign_mutation_access(request: Request):
    from backend.lab_app import LAB_CORS_ORIGINS

    if request.headers.get('X-RTB-Campaign-Action') != '1':
        raise HTTPException(403, 'campaign action header required')
    origin = request.headers.get('Origin')
    if origin is not None and origin not in LAB_CORS_ORIGINS:
        raise HTTPException(403, 'campaign origin not allowed')
    if request.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
        raise HTTPException(415, 'campaign mutations require application/json')
    token = os.environ.get('RTB_LIVE_API_TOKEN', '')
    if token:
        header = request.headers.get('X-RTB-Live-Token', '')
        authorization = request.headers.get('Authorization', '')
        scheme, _, bearer = authorization.partition(' ')
        candidates = (header, bearer if scheme.lower() == 'bearer' else '')
        if not any(hmac.compare_digest(value.encode(), token.encode()) for value in candidates):
            raise HTTPException(401, 'campaign mutation requires a valid live token')
    else:
        if request.client is None or request.client.host not in {'127.0.0.1', '::1'}:
            raise HTTPException(403, 'campaign mutations are loopback-only when RTB_LIVE_API_TOKEN is unset')
        import re
        host = request.headers.get('host', '')
        if not re.fullmatch(r'(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?|::1', host, re.IGNORECASE):
            raise HTTPException(403, 'campaign host must be loopback when RTB_LIVE_API_TOKEN is unset')


def _db_path():
    # Use the same request context and default as the existing campaign views.
    from backend_nautilus.api import campaign_routes
    return campaign_routes.lab_db_path.get() or campaign_routes._DB_PATH


def _has_table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


class _Body(BaseModel):
    model_config = ConfigDict(extra='forbid')


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_RESULTS_ROOT = Path(os.environ.get('RTB_NAUTILUS_RESULTS_ROOT') or _PROJECT_ROOT / 'results')


class RunBody(_Body):
    max_steps: int = Field(ge=1, le=20, strict=True)
    run_timeout_s: float = Field(gt=0, le=86400, allow_inf_nan=False)
    cleanup_timeout_s: float = Field(gt=0, le=3600, allow_inf_nan=False)
    staging_root: str
    examples: str
    smoke_from: str
    smoke_to: str
    actor: str = Field(default='web-operator', pattern=r'^[A-Za-z0-9_.@-]{1,64}$')
    cribado_results_dir: str | None = None
    replay_results_dir: str | None = None
    oos_results_dir: str | None = None
    wfo_json_path: str | None = None
    robustness_json_path: str | None = None
    scenarios_results_root: str | None = None
    latency_results_root: str | None = None
    wfo_max_fold_profit_share: float | None = Field(default=None, gt=0, le=1, allow_inf_nan=False)
    dsr_min: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    sensitivity_n_trials: int | None = Field(default=None, ge=2, strict=True)
    testnet_min_sessions: int | None = Field(default=None, ge=1, strict=True)
    testnet_max_age_days: int | None = Field(default=None, ge=0, strict=True)
    allow_real_approval_evidence: bool = False


_PATH_FIELDS = ('staging_root', 'examples', 'cribado_results_dir', 'replay_results_dir',
                'oos_results_dir', 'wfo_json_path', 'robustness_json_path',
                'scenarios_results_root', 'latency_results_root')


def _config_for_candidate(campaign_id, candidate_id):
    with CampaignStore(str(_db_path()), read_only=True) as store:
        links = [link for link in list_strategy_links(store)
                 if link['campaign_id'] == campaign_id and link['candidate_id'] == candidate_id]
    if len(links) != 1:
        raise HTTPException(422, 'config-id: candidate requires exactly one verified configuration link')
    return links[0]['config_id']


def _build_run_argv(db, campaign_id, candidate_id, config_id, body, paths):
    argv = [sys.executable, '-B', 'scripts/run_campaign.py', 'run', '--db', str(Path(db).resolve()),
            '--config-id', config_id, '--campaign-id', campaign_id, '--candidate-id', candidate_id,
            '--results-root', str(_RESULTS_ROOT.resolve()), '--smoke-from', body.smoke_from,
            '--smoke-to', body.smoke_to, '--actor', body.actor,
            '--max-steps', str(body.max_steps), '--run-timeout-s', str(body.run_timeout_s),
            '--cleanup-timeout-s', str(body.cleanup_timeout_s)]
    for name, value in paths.items():
        argv.extend(['--' + name.replace('_', '-'), str(value)])
    for name in ('wfo_max_fold_profit_share', 'dsr_min', 'sensitivity_n_trials', 'testnet_min_sessions', 'testnet_max_age_days'):
        value = getattr(body, name)
        if value is not None:
            argv.extend(['--' + name.replace('_', '-'), str(value)])
    if body.allow_real_approval_evidence:
        argv.append('--allow-real-approval-evidence')
    return argv


def _stamp():
    return datetime.now(timezone.utc).isoformat()


class CampaignJobRunner:
    def __init__(self, launcher=WindowsJobProcess):
        self.launcher = launcher
        self.lock = threading.Lock()
        self.records = {}

    def start(self, campaign_id, candidate_id, argv, body):
        job_id = uuid.uuid4().hex
        with self.lock:
            if any(r['campaign_id'] == campaign_id and r['candidate_id'] == candidate_id
                   and r['status'] in ('queued', 'running') for r in self.records.values()):
                raise HTTPException(409, 'candidate already running')
            self.records[job_id] = dict(job_id=job_id, campaign_id=campaign_id, candidate_id=candidate_id,
                                        status='queued', exit_code=None, result=None, started_at=None, ended_at=None)
        thread = threading.Thread(target=self._run, args=(job_id, argv, body), daemon=True)
        try:
            thread.start()
        except Exception:
            with self.lock:
                self.records[job_id].update(status='error', ended_at=_stamp())
            raise
        return job_id

    def _run(self, job_id, argv, body):
        with self.lock:
            self.records[job_id].update(status='running', started_at=_stamp())
        code, result, status = None, None, 'error'
        try:
            root = _RESULTS_ROOT.resolve()
            directory = root / 'campaign_web_jobs'
            directory.mkdir(parents=True, exist_ok=True)
            if not directory.resolve().is_relative_to(root):
                raise ValueError('job log directory outside results root')
            env = os.environ.copy()
            secret = env.pop('RTB_LIVE_API_TOKEN', '')
            with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
                try:
                    process = self.launcher(argv, cwd=str(_PROJECT_ROOT),
                                            # WindowsJobProcess requires a finite timeout; effectively
                                            # unbounded here, since the CLI owns process deadlines.
                                            run_timeout_s=1e100,
                                            cleanup_timeout_s=body.cleanup_timeout_s + 60,
                                            stdout=stdout, stderr=stderr, env=env)
                    code = process.wait()
                    status = 'done' if code == 0 else 'error'
                except subprocess.TimeoutExpired:
                    status = 'timeout'
                finally:
                    stdout.seek(0)
                    out = stdout.read().decode('utf-8', errors='replace')
                    stderr.seek(0)
                    err = stderr.read().decode('utf-8', errors='replace')
                    if secret:
                        out, err = out.replace(secret, '[redacted]'), err.replace(secret, '[redacted]')
                    (directory / (job_id + '.log')).write_text(out + err, encoding='utf-8')
                    for line in out.splitlines():
                        try:
                            value = json.loads(line)
                            if isinstance(value, dict):
                                result = value
                        except (ValueError, TypeError):
                            pass
        except Exception:
            status = 'error'
        finally:
            with self.lock:
                self.records[job_id].update(status=status, exit_code=code, result=result, ended_at=_stamp())

    def get(self, job_id):
        with self.lock:
            record = self.records.get(job_id)
            return dict(record) if record else None

    def list(self, campaign_id):
        with self.lock:
            return [dict(r) for r in self.records.values() if r['campaign_id'] == campaign_id]


job_runner = CampaignJobRunner()


def _public_job(record):
    from backend_nautilus.campaign.states import CampaignState
    result = record.get('result')
    if isinstance(result, dict):
        enums = {
            'status': {'BLOCKED', 'STOPPED', 'BUSY', 'PREFLIGHT_BLOCKED', 'AWAITING_EVIDENCE', 'AWAITING_OWNER', 'AWAITING_APPROVAL', 'ADVANCED', 'PRODUCT_REJECTED', 'CONTROL', 'OPTIMIZED', 'NO_PROGRESS', 'STEP_LIMIT'},
            'kind': {'paper', 'testnet'},
            'verdict': {'PASS', 'FAIL', 'INCONCLUSIVE', 'ENGINE_ERROR', 'WARNING', 'CAUTION'},
            'state': {state.value for state in CampaignState},
        }
        projected = {key: result[key] for key, allowed in enums.items()
                     if isinstance(result.get(key), str) and result[key] in allowed}
        config = result.get('config_id')
        if isinstance(config, str) and re.fullmatch(r'[0-9a-f]{64}', config):
            projected['config_id'] = config
        action = result.get('next_action')
        if not isinstance(action, str):
            action = None
        if projected.get('status') == 'OPTIMIZED' and 'config_id' in projected and action == f'rerun with --config-id {config}':
            projected['next_action'] = 'rerun_with_config'
        elif projected.get('status') == 'AWAITING_EVIDENCE' and projected.get('kind') in ('paper', 'testnet') and action == f"run_campaign.py ingest-evidence --kind {projected['kind']} ...":
            projected['next_action'] = 'ingest_evidence'
        elif projected.get('status') == 'AWAITING_OWNER' and action in {
            'review evidence; rerun with --allow-real-approval-evidence to record APPROVED_FOR_REAL evidence (never arms mainnet)',
            'review evidence; rerun with --allow-real-approval-evidence (never arms mainnet)',
        }:
            projected['next_action'] = 'review_evidence'
        for key in ('steps', 'count', 'downstream_calls'):
            value = result.get(key)
            if type(value) is int and 0 <= value <= 2**31 - 1:
                projected[key] = value
        advisories = result.get('advisories')
        if isinstance(advisories, list):
            projected['advisories'] = [
                {'id': item['id'], 'severity': 'advisory', 'message': ADVISORY_MESSAGES[item['id']]}
                for item in advisories if isinstance(item, dict)
                and isinstance(item.get('id'), str) and item['id'] in ADVISORY_MESSAGES
                and item.get('severity') == 'advisory'
                and item.get('message') == ADVISORY_MESSAGES[item['id']]
            ]
        result = projected
    else:
        result = None
    return {**record, 'result': result}


@router.get('/jobs')
def web_jobs(campaign_id: str):
    from backend_nautilus.api.campaign_routes import _store_session, _redact_campaign
    payload = [_public_job(record) for record in job_runner.list(campaign_id)]
    with _store_session() as store:
        conn = store._conn
        campaign = (conn.execute('SELECT 1 FROM campaigns WHERE campaign_id=?', (campaign_id,)).fetchone()
                    if _has_table(conn, 'campaigns') else None)
        if payload and campaign is None:
            raise HTTPException(409, 'Campaign evidence integrity check failed')
        return _redact_campaign(store, campaign_id, payload)


@router.get('/jobs/{job_id}')
def web_job(job_id: str):
    record = job_runner.get(job_id)
    if record is None:
        raise HTTPException(404, 'job not found')
    from backend_nautilus.api.campaign_routes import _store_session, _redact_campaign
    campaign_id = record.get('campaign_id') if isinstance(record, dict) else None
    if not isinstance(campaign_id, str):
        raise HTTPException(404, 'job not found')
    with _store_session() as store:
        conn = store._conn
        campaign = (conn.execute('SELECT 1 FROM campaigns WHERE campaign_id=?', (campaign_id,)).fetchone()
                    if _has_table(conn, 'campaigns') else None)
        if campaign is None:
            raise HTTPException(409, 'Campaign evidence integrity check failed')
        return _redact_campaign(store, campaign_id, _public_job(record))


def _validate_lexical_path(value, name):
    drive, tail = ntpath.splitdrive(value)
    parts = re.split(r'[\\/]+', tail)
    if (not value or '\x00' in value or value.startswith(('\\\\', '//'))
            or (drive and (not re.fullmatch(r'[A-Za-z]:', drive) or not tail.startswith(('\\', '/'))))
            or any(p in ('.', '..') or re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', p.rstrip(' .'), re.I)
                   for p in parts)):
        raise HTTPException(422, f'{name} has an invalid path')


def _reject_reparse(path, name, *, session_tree=False):
    def check(item):
        try:
            info = os.stat(item, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise HTTPException(422, f'{name} contains a link or reparse point')
        return info

    try:
        for part in reversed((path, *path.parents)):
            check(part)
        pending = [path]
        count = 0
        while pending:
            current = pending.pop()
            info = check(current)
            if info is None or not stat.S_ISDIR(info.st_mode):
                continue
            with os.scandir(current) as entries:
                for entry in entries:
                    count += 1
                    if count > 100000:
                        raise HTTPException(422, f'{name} directory is too large to validate')
                    child = Path(entry.path)
                    if session_tree and current == path and entry.name == 'snapshot.json.signing_error.json':
                        continue
                    child_info = check(child)
                    if child_info is not None and stat.S_ISDIR(child_info.st_mode):
                        pending.append(child)
    except OSError:
        raise HTTPException(422, f'{name} cannot be safely inspected') from None


@router.post('/{campaign_id}/candidates/{candidate_id}/run', status_code=202,
             dependencies=[Depends(require_campaign_mutation_access)])
def run_action(campaign_id: str, candidate_id: str, body: RunBody):
    try:
        dates = [date.fromisoformat(s) for s in (body.smoke_from, body.smoke_to)]
        if any(d.isoformat() != s for d, s in zip(dates, (body.smoke_from, body.smoke_to))) or dates[0] > dates[1]:
            raise ValueError()
    except ValueError:
        raise HTTPException(422, 'smoke_from and smoke_to must be ordered ISO dates') from None
    for name in _PATH_FIELDS:
        value = getattr(body, name)
        if value is not None:
            _validate_lexical_path(value, name)
    root = _RESULTS_ROOT.resolve()
    paths = {}
    for name in _PATH_FIELDS:
        value = getattr(body, name)
        if value is not None:
            path = Path(value)
            path = root / path if not path.is_absolute() else path
            normalized = os.path.normcase(os.path.normpath(str(path)))
            root_normalized = os.path.normcase(os.path.normpath(str(root)))
            try:
                inside = os.path.commonpath((root_normalized, normalized)) == root_normalized
            except ValueError:
                inside = False
            if not inside:
                raise HTTPException(422, f'{name} must resolve inside results root')
            paths[name] = Path(os.path.normpath(str(path)))
    for name, path in paths.items():
        _reject_reparse(path, name)
        path = path.resolve()
        if not path.is_relative_to(root):
            raise HTTPException(422, f'{name} must resolve inside results root')
        paths[name] = path
    _ensure_exists(campaign_id=campaign_id, candidate_id=candidate_id)
    config = _config_for_candidate(campaign_id, candidate_id)
    argv = _build_run_argv(_db_path(), campaign_id, candidate_id, config, body, paths)
    return {'job_id': job_runner.start(campaign_id, candidate_id, argv, body)}


class EvidenceBody(_Body):
    kind: Literal['paper', 'testnet']
    session_dir: str
    replay_dir: str | None = None
    supersede: str | None = None
    supersede_reason: str | None = None


def _evidence_path(value, name):
    _validate_lexical_path(value, name)
    roots = (_RESULTS_ROOT.resolve(), (_PROJECT_ROOT / 'logs' / 'sessions').resolve())
    path = Path(value)
    path = roots[0] / path if not path.is_absolute() else path
    path = Path(os.path.normpath(str(path)))
    normalized = os.path.normcase(str(path))
    def inside(root):
        try:
            return os.path.commonpath((os.path.normcase(str(root)), normalized)) == os.path.normcase(str(root))
        except ValueError:
            return False
    if not any(inside(root) for root in roots):
        raise HTTPException(422, f'{name} must resolve inside results or sessions root')
    _reject_reparse(path, name, session_tree=name == 'session_dir')
    resolved = path.resolve()
    if not any(resolved.is_relative_to(root) for root in roots):
        raise HTTPException(422, f'{name} must resolve inside results or sessions root')
    return resolved


@router.post('/{campaign_id}/candidates/{candidate_id}/evidence',
             dependencies=[Depends(require_campaign_mutation_access)])
def ingest_evidence(campaign_id: str, candidate_id: str, body: EvidenceBody):
    session = _evidence_path(body.session_dir, 'session_dir')
    replay = _evidence_path(body.replay_dir, 'replay_dir') if body.replay_dir is not None else None
    _ensure_exists(campaign_id=campaign_id, candidate_id=candidate_id)
    projected = []
    def project(conn, row):
        from backend_nautilus.campaign.public_redaction import redact_reserved
        _evidence_identity(conn, campaign_id, candidate_id, has_records=True)
        campaign = conn.execute('SELECT oos_from, oos_to FROM campaigns WHERE campaign_id=?', (campaign_id,)).fetchone()
        projected.append(redact_reserved(_public_evidence(row), campaign['oos_from'], campaign['oos_to']))
        return projected[-1]
    try:
        result = EvidenceIngestStore(_db_path()).ingest(body.kind, campaign_id, candidate_id, session,
                                                         _now_ms(), replay, evidence_root=_RESULTS_ROOT.resolve(),
                                                         supersede=body.supersede, supersede_reason=body.supersede_reason,
                                                         project=project)
        if projected:
            return projected[-1]
        # A later read cannot establish the window of the ingest transaction.
        raise HTTPException(409, 'Campaign evidence integrity check failed')
    except EvidenceRejected as exc:
        cause = exc.signing_cause
        allowed = {'key_unavailable', 'signing_failed', 'signing_disabled', 'signature_missing'}
        headers = None
        if exc.reason == 'unsigned' and cause in allowed:
            headers = {'X-RTB-Evidence-Signing-Cause': cause,
                       'Access-Control-Expose-Headers': 'X-RTB-Evidence-Signing-Cause'}
        raise HTTPException(409, exc.reason, headers=headers) from exc


def _public_evidence(row):
    def digest(value):
        return value if isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) else None
    session = row.get('session_id')
    return {
        'evidence_id': digest(row.get('evidence_id')),
        'kind': row.get('kind') if row.get('kind') in ('paper', 'testnet') else None,
        'session_id': session if isinstance(session, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', session) else None,
        'ingested_at_ms': row.get('ingested_at_ms') if type(row.get('ingested_at_ms')) is int and 0 <= row['ingested_at_ms'] <= 2**63 - 1 else None,
        'snapshot_sha256': digest(row.get('snapshot_sha256')),
        'superseded_by': digest(row.get('superseded_by')),
        'superseded': row.get('superseded_by') is not None,
    }


def _evidence_identity(conn, campaign_id, candidate_id, *, has_records):
    campaign = (conn.execute('SELECT 1 FROM campaigns WHERE campaign_id=?', (campaign_id,)).fetchone()
                if _has_table(conn, 'campaigns') else None)
    candidate = (conn.execute('SELECT 1 FROM campaign_candidates WHERE campaign_id=? AND candidate_id=?',
                              (campaign_id, candidate_id)).fetchone()
                 if _has_table(conn, 'campaign_candidates') else None)
    if not campaign or not candidate:
        if has_records:
            raise HTTPException(409, 'Campaign evidence integrity check failed')
        raise HTTPException(404, 'campaign not found' if not campaign else 'candidate not found')


@router.get('/{campaign_id}/candidates/{candidate_id}/evidence')
def list_evidence(campaign_id: str, candidate_id: str):
    from backend_nautilus.api.campaign_routes import _store_session, _redact_campaign
    with _store_session() as store:
        conn = store._conn
        rows = (conn.execute('SELECT * FROM campaign_ingested_evidence WHERE campaign_id=? AND candidate_id=? ORDER BY evidence_id',
                             (campaign_id, candidate_id)).fetchall()
                if _has_table(conn, 'campaign_ingested_evidence') else [])
        _evidence_identity(conn, campaign_id, candidate_id, has_records=bool(rows))
        return _redact_campaign(store, campaign_id, [_public_evidence(dict(row)) for row in rows])


class CreateBody(_Body):
    config_id: str
    campaign_id: str
    candidate_id: str


class VariantBody(_Body):
    config_id: str
    candidate_id: str


class ApprovalBody(_Body):
    config_id: str
    params: dict
    expected_yaml_sha256: str


class PreflightBody(_Body):
    stage: Literal['cribado', 'replay', 'wfo', 'sensitivity', 'scenarios', 'latency', 'oos', 'approved_for_paper'] | None = None


class OpenBody(_Body):
    k: int = Field(ge=1, strict=True)


class EmptyBody(_Body):
    pass


class DiscardBody(_Body):
    candidate_id: str
    reason: str = Field(min_length=1)


def _now_ms():
    return int(time.time() * 1000)


def _ensure_exists(*, campaign_id=None, candidate_id=None, config_id=None):
    db = _db_path()
    if not Path(db).is_file():
        raise HTTPException(404, 'campaign database not found')
    with CampaignStore(str(db), read_only=True) as store:
        if campaign_id is not None and store.get_campaign_full(campaign_id) is None:
            raise HTTPException(404, 'campaign not found')
        if candidate_id is not None:
            candidate = store.get_candidate(candidate_id)
            if candidate is None or candidate['campaign_id'] != campaign_id:
                raise HTTPException(404, 'candidate not found')
        if config_id is not None and get_strategy_config(store, config_id) is None:
            raise HTTPException(404, 'strategy configuration not found')


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except FunnelNotReady as exc:
        raise HTTPException(409, 'Cribado pending') from exc
    except (CampaignNotFound, CandidateNotFound, KeyError) as exc:
        raise HTTPException(404, str(exc)) from exc
    except (CampaignError, sqlite3.IntegrityError, ValueError, RuntimeError) as exc:
        message = str(exc)
        code = 422 if message in {'invalid campaign or candidate identity', 'reason required'} else 409
        raise HTTPException(code, message) from exc


def _funnel(campaign_id):
    _ensure_exists(campaign_id=campaign_id)
    return FunnelStore(str(_db_path()))


@router.post('/actions/create', dependencies=[Depends(require_campaign_mutation_access)])
def create_action(body: CreateBody):
    _ensure_exists(config_id=body.config_id)
    return _call(create, str(_db_path()), body.config_id, body.campaign_id, body.candidate_id, _now_ms())


@router.post('/{campaign_id}/variants', dependencies=[Depends(require_campaign_mutation_access)])
def variant_action(campaign_id: str, body: VariantBody):
    _ensure_exists(campaign_id=campaign_id, config_id=body.config_id)
    return _call(add_variant, str(_db_path()), body.config_id, campaign_id, body.candidate_id, _now_ms())


@router.post('/{campaign_id}/candidates/{candidate_id}/approve-parameters',
             dependencies=[Depends(require_campaign_mutation_access)],
             openapi_extra={'requestBody': {'required': True, 'content': {
                 'application/json': {'schema': ApprovalBody.model_json_schema()}}}})
async def approve_action(campaign_id: str, candidate_id: str, request: Request):
    from backend_nautilus.campaign.oos_policy import parse_params
    try:
        parsed = parse_params(await request.body())
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        body = ApprovalBody.model_validate(parsed)
    except ValidationError as exc:
        errors = [{**error, 'loc': ('body', *error['loc'])} for error in exc.errors()]
        raise RequestValidationError(errors) from exc
    _ensure_exists(campaign_id=campaign_id, candidate_id=candidate_id, config_id=body.config_id)
    try:
        raw = json.dumps(body.params, sort_keys=True, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    # The CLI checkpoint accepts a path, not a JSON string. Its private input file
    # is confined to the system temp directory and removed by its context manager.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'params.json'
        path.write_text(raw, encoding='utf-8')
        return _call(approve_checkpoint, str(_db_path()), body.config_id, campaign_id,
                     candidate_id, str(path), body.expected_yaml_sha256, _now_ms())


@router.post('/{campaign_id}/candidates/{candidate_id}/preflight', dependencies=[Depends(require_campaign_mutation_access)])
def preflight_action(campaign_id: str, candidate_id: str, body: PreflightBody):
    _ensure_exists(campaign_id=campaign_id, candidate_id=candidate_id)
    return _call(run_preflight, str(_db_path()), campaign_id, candidate_id, stage=body.stage)


@router.post('/{campaign_id}/funnel/open', dependencies=[Depends(require_campaign_mutation_access)])
def open_action(campaign_id: str, body: OpenBody):
    store = _funnel(campaign_id)
    _call(store.open_funnel, campaign_id, body.k)
    return funnel_status(campaign_id)


def _existing_funnel(campaign_id):
    _ensure_exists(campaign_id=campaign_id)
    status = funnel_status(campaign_id)
    if status['funnel'] is None:
        raise HTTPException(409, 'campaign funnel not found')
    return _funnel(campaign_id)


@router.post('/{campaign_id}/funnel/freeze', dependencies=[Depends(require_campaign_mutation_access)])
def freeze_action(campaign_id: str, body: EmptyBody):
    store = _existing_funnel(campaign_id)
    _call(store.freeze, campaign_id, _now_ms())
    return funnel_status(campaign_id)


@router.post('/{campaign_id}/funnel/discard', dependencies=[Depends(require_campaign_mutation_access)])
def discard_action(campaign_id: str, body: DiscardBody):
    _ensure_exists(campaign_id=campaign_id, candidate_id=body.candidate_id)
    store = _existing_funnel(campaign_id)
    _call(store.discard, campaign_id, body.candidate_id, body.reason, _now_ms())
    return funnel_status(campaign_id)


@router.get('/{campaign_id}/funnel')
def funnel_status(campaign_id: str):
    from backend_nautilus.api.campaign_routes import _store_session, _redact_campaign
    with _store_session() as campaign_store:
        conn = campaign_store._conn
        if not _has_table(conn, 'campaign_funnels'):
            return {'funnel': None, 'members': [], 'attempts': [], 'discards': []}
        store = FunnelStore.__new__(FunnelStore)
        payload = store.status(campaign_id, conn=conn)
        campaign = (conn.execute('SELECT 1 FROM campaigns WHERE campaign_id=?', (campaign_id,)).fetchone()
                    if _has_table(conn, 'campaigns') else None)
        if campaign is None and (payload['funnel'] or payload['members'] or payload['attempts'] or payload['discards']):
            raise HTTPException(409, 'Campaign evidence integrity check failed')
        if campaign is None:
            return payload
        def ident(value):
            return value if isinstance(value, str) and value not in ('.', '..') and re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', value) else None
        def number(value):
            return value if type(value) is int and 0 <= value <= 2**63 - 1 else None
        def digest(value):
            return value if isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) else None
        def project(row, fields):
            return {key: convert(row.get(key)) for key, convert in fields.items()}
        f = payload['funnel']
        payload['funnel'] = project(f, {
            'campaign_id': ident, 'policy_version': lambda v: v if v == 'funnel-v1' else None,
            'shortlist_k': number, 'status': lambda v: v if v in ('OPEN', 'FROZEN', 'WINNER', 'NONE_PASS') else None,
            'frozen_at_ms': number, 'winner_candidate_id': ident, 'version': number,
        }) if f else None
        payload['members'] = [project(row, {'campaign_id': ident, 'position': number, 'candidate_id': ident,
            'activity_trades': number, 'cribado_gate_result_id': number, 'cribado_artifact_sha256': digest}) for row in payload['members']]
        payload['attempts'] = [project(row, {'campaign_id': ident, 'position': number, 'candidate_id': ident,
            'replay_gate_result_id': number, 'verdict': lambda v: v if v in ('PASS', 'FAIL', 'INCONCLUSIVE', 'ENGINE_ERROR', 'SKIPPED', 'REJECTED_DOWNSTREAM') else None,
            'artifact_sha256': digest, 'recorded_at_ms': number}) for row in payload['attempts']]
        payload['discards'] = [project(row, {'campaign_id': ident, 'candidate_id': ident,
            'reason': lambda v: v if v in ('terminal rejected', 'unverifiable Cribado artifact') else 'Motivo registrado no público',
            'discarded_at_ms': number}) for row in payload['discards']]
        return _redact_campaign(campaign_store, campaign_id, payload)


@router.get('/{campaign_id}/observability')
def campaign_observability(campaign_id: str):
    """Read recorded history and open episodes; never evaluates or writes."""
    from backend_nautilus.api.campaign_routes import _redact_campaign
    with CampaignStore(str(_db_path()), read_only=True, create=False, sidecar_free=True) as store:
        if store.get_campaign(campaign_id) is None:
            raise HTTPException(404, 'campaign not found')
        if not store._has_events_table():
            from backend_nautilus.campaign.watchdog import evaluate
            alerts = evaluate(store, now_ms=_now_ms(), heartbeat_ms=None, budgets={},
                              campaign_id=campaign_id, record=False)
            return _redact_campaign(store, campaign_id,
                {'events': [], 'open_alerts': alerts, 'recorded': False,
                 'events_table': 'absent (database predates campaign events)'})
        events = store.list_events(campaign_id)
        open_alerts = {}
        for event in events:
            if event['kind'] == 'stall_detected':
                open_alerts[event['stage_run_id']] = event
            elif event['kind'] == 'stall_cleared':
                open_alerts.pop(event['stage_run_id'], None)
        return _redact_campaign(store, campaign_id,
                                {'events': events, 'open_alerts': list(open_alerts.values())})


@router.get('/{campaign_id}/stage-runs')
def stage_runs(campaign_id: str):
    from backend_nautilus.api.campaign_routes import _store_session, _redact_campaign
    with _store_session() as store:
        conn = store._conn
        if not _has_table(conn, 'campaign_stage_runs'):
            return []
        exists = conn.execute('SELECT 1 FROM campaign_stage_runs WHERE campaign_id=? LIMIT 1', (campaign_id,)).fetchone()
        campaign = (conn.execute('SELECT 1 FROM campaigns WHERE campaign_id=?', (campaign_id,)).fetchone()
                    if _has_table(conn, 'campaigns') else None)
        if exists and campaign is None:
            raise HTTPException(409, 'Campaign evidence integrity check failed')
        rows = conn.execute('''SELECT r.run_id, r.candidate_id, r.stage, r.status,
            r.attempt, r.heartbeat_at_ms, r.deadline_at_ms
            FROM campaign_stage_runs r JOIN campaign_candidates c
              ON c.campaign_id=r.campaign_id AND c.candidate_id=r.candidate_id
            WHERE c.campaign_id=? ORDER BY r.run_id''', (campaign_id,)).fetchall()
        return _redact_campaign(store, campaign_id, [dict(row) for row in rows])
