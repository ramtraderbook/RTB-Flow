"""Campaign read views and the shared mutation-access dependency."""
import hmac
import json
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
from pydantic import BaseModel, ConfigDict, Field

from backend_nautilus.campaign.errors import CampaignError, CampaignNotFound, CandidateNotFound
from backend_nautilus.campaign.funnel import FunnelStore
from backend_nautilus.campaign.intake import add_variant, create
from backend_nautilus.campaign.library import get_strategy_config, list_strategy_links
from backend_nautilus.approval.windows_process import WindowsJobProcess
from backend_nautilus.campaign.preflight import run_preflight
from backend_nautilus.campaign.store import CampaignStore, _open_db
from scripts.run_campaign import approve_checkpoint

router = APIRouter(prefix='/api/campaigns')


def require_campaign_mutation_access(request: Request):
    token = os.environ.get('RTB_LIVE_API_TOKEN', '')
    if token:
        header = request.headers.get('X-RTB-Live-Token', '')
        authorization = request.headers.get('Authorization', '')
        scheme, _, bearer = authorization.partition(' ')
        candidates = (header, bearer if scheme.lower() == 'bearer' else '')
        if not any(hmac.compare_digest(value.encode(), token.encode()) for value in candidates):
            raise HTTPException(401, 'campaign mutation requires a valid live token')
    elif request.client is None or request.client.host not in {'127.0.0.1', '::1'}:
        raise HTTPException(403, 'campaign mutations are loopback-only when RTB_LIVE_API_TOKEN is unset')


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
            '--smoke-to', body.smoke_to, '--actor', body.actor, '--ts-ms', str(_now_ms()),
            '--max-steps', str(body.max_steps), '--run-timeout-s', str(body.run_timeout_s),
            '--cleanup-timeout-s', str(body.cleanup_timeout_s)]
    for name, value in paths.items():
        argv.extend(['--' + name.replace('_', '-'), str(value)])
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
                    process = self.launcher(argv, cwd=str(_PROJECT_ROOT), run_timeout_s=body.run_timeout_s,
                                            cleanup_timeout_s=body.cleanup_timeout_s,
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


@router.get('/jobs')
def web_jobs(campaign_id: str):
    return job_runner.list(campaign_id)


@router.get('/jobs/{job_id}')
def web_job(job_id: str):
    record = job_runner.get(job_id)
    if record is None:
        raise HTTPException(404, 'job not found')
    return record


@router.post('/{campaign_id}/candidates/{candidate_id}/run', status_code=202,
             dependencies=[Depends(require_campaign_mutation_access)])
def run_action(campaign_id: str, candidate_id: str, body: RunBody):
    try:
        dates = [date.fromisoformat(s) for s in (body.smoke_from, body.smoke_to)]
        if any(d.isoformat() != s for d, s in zip(dates, (body.smoke_from, body.smoke_to))) or dates[0] > dates[1]:
            raise ValueError()
    except ValueError:
        raise HTTPException(422, 'smoke_from and smoke_to must be ordered ISO dates') from None
    root = _RESULTS_ROOT.resolve()
    paths = {}
    for name in _PATH_FIELDS:
        value = getattr(body, name)
        if value is not None:
            path = Path(value)
            path = (root / path).resolve() if not path.is_absolute() else path.resolve()
            if not path.is_relative_to(root):
                raise HTTPException(422, f'{name} must resolve inside results root')
            paths[name] = path
    _ensure_exists(campaign_id=campaign_id, candidate_id=candidate_id)
    config = _config_for_candidate(campaign_id, candidate_id)
    argv = _build_run_argv(_db_path(), campaign_id, candidate_id, config, body, paths)
    return {'job_id': job_runner.start(campaign_id, candidate_id, argv, body)}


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


@router.post('/{campaign_id}/candidates/{candidate_id}/approve-parameters', dependencies=[Depends(require_campaign_mutation_access)])
def approve_action(campaign_id: str, candidate_id: str, body: ApprovalBody):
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
    return store.status(campaign_id)


def _existing_funnel(campaign_id):
    _ensure_exists(campaign_id=campaign_id)
    status = funnel_status(campaign_id)
    if status['funnel'] is None:
        raise HTTPException(409, 'campaign funnel not found')
    return _funnel(campaign_id)


@router.post('/{campaign_id}/funnel/freeze', dependencies=[Depends(require_campaign_mutation_access)])
def freeze_action(campaign_id: str, body: EmptyBody = EmptyBody()):
    store = _existing_funnel(campaign_id)
    _call(store.freeze, campaign_id, _now_ms())
    return store.status(campaign_id)


@router.post('/{campaign_id}/funnel/discard', dependencies=[Depends(require_campaign_mutation_access)])
def discard_action(campaign_id: str, body: DiscardBody):
    _ensure_exists(campaign_id=campaign_id, candidate_id=body.candidate_id)
    store = _existing_funnel(campaign_id)
    _call(store.discard, campaign_id, body.candidate_id, body.reason, _now_ms())
    return store.status(campaign_id)


@router.get('/{campaign_id}/funnel')
def funnel_status(campaign_id: str):
    db = _db_path()
    conn = _open_db(db, read_only=True)
    try:
        if not _has_table(conn, 'campaign_funnels'):
            return {'funnel': None, 'members': [], 'attempts': [], 'discards': []}
    finally:
        conn.close()
    # The constructor runs DDL; status itself is explicitly read-only.
    store = FunnelStore.__new__(FunnelStore)
    store.db_path = str(db)
    return store.status(campaign_id)


@router.get('/{campaign_id}/stage-runs')
def stage_runs(campaign_id: str):
    conn = _open_db(_db_path(), read_only=True)
    try:
        if not _has_table(conn, 'campaign_stage_runs'):
            return []
        rows = conn.execute('''SELECT r.run_id, r.candidate_id, r.stage, r.status,
            r.attempt, r.heartbeat_at_ms, r.deadline_at_ms
            FROM campaign_stage_runs r JOIN campaign_candidates c
              ON c.campaign_id=r.campaign_id AND c.candidate_id=r.candidate_id
            WHERE c.campaign_id=? ORDER BY r.run_id''', (campaign_id,)).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()
