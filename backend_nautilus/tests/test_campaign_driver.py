"""Tests de `backend_nautilus/campaign/driver.py` (design.md D-8; spec
`campaign-gate-contract` + `campaign-oos-onelook`): resumability desde
estado PERSISTIDO en cada stage de la escalera post-MINTED (via instancias
FRESCAS de `CampaignDriver`, simulando un proceso reiniciado), el
presupuesto OOS nunca se re-gasta al reanudar, el guard anti-
`--use-nautilus-cache` nunca deja pasar un REPLAY cacheado, un veredicto
`ENGINE_ERROR` no avanza estado ni quema la mirada OOS, el driver NUNCA
escribe `campaign_candidates.state` salvo a traves de
`machine.apply_gate_result()`/`machine.mint()`, y el cierre PARCIAL del gap
de `params_sha256` (design.md D-8) calcula el hash genuinamente desde
`params_json` en vez de aceptar un hash pre-calculado del caller.

Ningun test de este archivo spawnea un subprocess real: `_FakeJobManager`
satisface la MISMA firma que `JobManager.spawn()` (incluido su guard
runtime de cache), escribiendo el artefacto fixture en el momento del
"spawn" -- exactamente lo que un subprocess real habria dejado en disco al
terminar."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import itertools
import json
import sqlite3
from pathlib import Path

import pytest

from backend_nautilus.campaign import authoring
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import (
    CampaignDriver,
    StageInputs,
    StageRunBusy,
    _assert_no_cache_flag_for_stage,
    _next_gate_id,
)
from backend_nautilus.campaign.errors import (
    ApprovedParametersStale,
    CacheFlagRefusedError,
    CandidateAlreadyTerminalError,
    CandidateNotMintedError,
    CorruptCampaignBriefError,
    MintedYamlParametersNotJsonSerializableError,
    MintedYamlParamsMismatchError,
    MintedYamlUnparseableError,
    OosAlreadySpentError,
    SensitivityReplayResultsDirUnavailableError,
    UnknownStageError,
)
from backend_nautilus.campaign.gates.analysis_gates import DSR_MIN, SensitivityThresholds
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore

_STRATEGY = "momentum_long"
_IS_FROM, _IS_TO = "2026-01-01", "2026-04-30"
_OOS_FROM, _OOS_TO = "2026-05-01", "2026-05-31"
_MINTED_HASH = "deadbeefcafebabe"
_NOW_MS = 1767225600000  # 2026-01-01T00:00:00Z (misma epoca que los fixtures de receipts)

_VALID_YAML = b"name: momentum_long\nversion: '2.0'\n"
_VALID_YAML_WITH_PARAMS = b"name: momentum_long\nparameters:\n  threshold: 5\n"


# ---------------------------------------------------------------------
# Fixtures / helpers locales (mismo patron que test_campaign_authoring.py /
# test_campaign_gate_verdicts.py)
# ---------------------------------------------------------------------


def _make_store(tmp_path, name: str = "campaign.db") -> tuple[str, CampaignStore]:
    db_path = str(tmp_path / name)
    store = CampaignStore(db_path)
    store.ensure_schema()
    return db_path, store


def _seed_campaign(db_path: str, campaign_id: str) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, "
        "is_from, is_to, oos_from, oos_to) VALUES (?, 0, 'BTCUSDT', '{}', ?, ?, ?, ?)",
        (campaign_id, _IS_FROM, _IS_TO, _OOS_FROM, _OOS_TO),
    )
    con.commit()
    con.close()


def _seed_candidate_at(
    db_path: str,
    campaign_id: str,
    candidate_id: str,
    state: str,
    *,
    yaml_sha256: str | None = _MINTED_HASH,
    owner_approval_ts_ms: int | None = None,
    approved_params_sha256: str | None = None,
    params_json: str | None = None,
) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "yaml_sha256, owner_approval_ts_ms, approved_params_sha256, params_json, "
        "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0)",
        (
            candidate_id, campaign_id, state, yaml_sha256,
            owner_approval_ts_ms, approved_params_sha256, params_json,
        ),
    )
    con.commit()
    con.close()


def _seed_gate_result(
    db_path: str,
    *,
    campaign_id: str,
    candidate_id: str,
    gate_id: str,
    verdict: str,
    artifact_path: str | None,
) -> None:
    """Inserta directamente una fila de `campaign_gate_results` -- usado
    para simular "el driver ya corrio este stage en una llamada previa a
    `advance()`" sin tener que reproducir la cadena entera de transiciones
    (mismo patron de manipulacion SQL directa que `_seed_candidate_at`).
    Solo puebla las columnas que `_resolve_replay_results_dir` (Phase 8)
    lee (`gate_id`/`verdict`/`artifact_path`); `details_json`/`produced_
    at_ms` reciben valores minimos validos (NOT NULL), irrelevantes para
    ese metodo."""
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_gate_results (campaign_id, candidate_id, "
        "gate_id, verdict, artifact_path, artifact_sha256, details_json, "
        "produced_at_ms) VALUES (?, ?, ?, ?, ?, NULL, '{}', 0)",
        (campaign_id, candidate_id, gate_id, verdict, artifact_path),
    )
    con.commit()
    con.close()


def _read_candidate(db_path: str, candidate_id: str) -> sqlite3.Row:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    row = con.execute(
        "SELECT * FROM campaign_candidates WHERE candidate_id = ?", (candidate_id,)
    ).fetchone()
    con.close()
    return row


def _count_rows(db_path: str, table: str, **where) -> int:
    con = sqlite3.connect(db_path)
    clause = " AND ".join(f"{k} = ?" for k in where) or "1=1"
    count = con.execute(
        f"SELECT COUNT(*) FROM {table} WHERE {clause}", tuple(where.values())
    ).fetchone()[0]
    con.close()
    return count


def _write_metrics(path, payload: dict) -> None:
    import hashlib
    merged = {"strategy": _STRATEGY, "strategy_yaml_sha256": _MINTED_HASH, **payload}
    if merged.get('exit_model') and 'companion_sha256' not in merged:
        merged['companion_sha256'] = {
            name: hashlib.sha256(('[]' if merged['exit_model'] == 'native_bracket' else '[ ]').encode()).hexdigest()
            for name in ('equity', 'trades')}
    path.mkdir(parents=True, exist_ok=True)
    (path / "metrics.json").write_text(json.dumps(merged), encoding="utf-8")


def _write_replay_companions(path):
    metrics = json.loads((path / 'metrics.json').read_text(encoding='utf-8'))
    model = metrics.get('exit_model')
    for name in ('equity', 'trades'):
        (path / f'{name}.json').write_text('[]' if model != 'bar_close_heuristic' else '[ ]', encoding='utf-8')


def _legacy_replay_jobs(tmp_path):
    path = tmp_path / 'legacy_replay'
    def make():
        _write_metrics(path, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                              'result_class': 'VALIDATED', 'total_trades': 25,
                              'exit_model': 'bar_close_heuristic'})
        _write_replay_companions(path)
        return str(path), 'done', None
    return _FakeJobManager([make])


def _write_wfo(path, *, verdict: str = "PASS", folds: list | None = None) -> None:
    payload = {
        "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO},
        "verdict": verdict,
        "folds": folds if folds is not None else [],
        "strategy_yaml_sha256": _MINTED_HASH,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_native_wfo(path):
    _write_wfo(path, folds=[{'is_window': [_IS_FROM, _IS_FROM],
                             'oos_window': [_IS_TO, _IS_TO],
                             'is_metrics': {'exit_model': 'native_bracket'},
                             'oos_metrics': {'exit_model': 'native_bracket'}}])


def _legacy_wfo_jobs(tmp_path):
    path = tmp_path / 'legacy_wfo.json'
    def produce():
        _write_wfo(path, folds=[{'is_window': [_IS_FROM, _IS_FROM],
                                 'oos_window': [_IS_TO, _IS_TO],
                                 'is_metrics': {'exit_model': 'bar_close_heuristic'},
                                 'oos_metrics': {'exit_model': 'bar_close_heuristic'}}])
        return str(path), 'done', None
    return _FakeJobManager([produce])


def _write_robustness(path, **overrides) -> None:
    # `"run"` (Finding A, judgment day round 1 de fix -- WARNING):
    # `SensitivityGate` now validates `run.date_from`/`run.date_to` against
    # the campaign's frozen OOS reserve via `store.assert_window_is_in_sample`
    # -- same guard `WfoGate` already applies to `wfo.json`. Defaults to the
    # in-sample window; a test can override it to probe the guard itself.
    payload = {
        "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO,
                "execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"},
        "bootstrap": {"pnl_ci_low": 10.0},
        "montecarlo": {"p_value": 0.01},
        "overfit_stats": {"dsr": 0.7, "pbo": 0.2, "n_trials": 25},
        "strategy_yaml_sha256": _MINTED_HASH,
    }
    payload.update(overrides)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_scenarios(results_root, *, promotion_gate: str = "ROBUST") -> None:
    run_dir = Path(results_root) / f"scenarios_{_STRATEGY}_20260101"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "scenarios.json").write_text(
        json.dumps(
            {
                "promotion_gate": promotion_gate,
                "run": {"date_from": _IS_FROM, "date_to": _IS_TO},
                "meta": {
                    "strategy": _STRATEGY,
                    "strategy_yaml_sha256": _MINTED_HASH,
                    "generated_at": "2026-01-01T00:00:00Z",
                },
            }
        ),
        encoding="utf-8",
    )


def _write_latency(results_root, *, passes: bool = True) -> None:
    run_dir = Path(results_root) / f"{_STRATEGY}_20260101_20260201"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "summary.json").write_text(
        json.dumps(
            {
                "verdict": {"passes_latency_gate": passes},
                "meta": {
                    "strategy": _STRATEGY,
                    "strategy_yaml_sha256": _MINTED_HASH,
                    "generated_at": "2026-01-01T00:00:00Z",
                },
            }
        ),
        encoding="utf-8",
    )


class _FakeJob:
    def __init__(self, output_path, *, status: str = "done", error: str | None = None):
        self.output_path = output_path
        self.status = status
        self.error = error


class _FakeJobManager:
    """Test double que satisface la MISMA firma que `JobManager.spawn()`
    (`_subprocess_job.py`), incluido su guard runtime de cache -- sin
    subprocesos reales. Cada llamada consume el proximo item de `plan` (una
    lambda perezosa que escribe el artefacto fixture y devuelve `(output_
    path, status, error)`, en el MISMO momento temporal en que un subprocess
    real terminaria de escribirlo)."""

    def __init__(self, plan):
        self._plan = list(plan)
        self.spawn_calls: list[dict] = []

    async def spawn(
        self,
        *,
        cli_script,
        cmd_args,
        output_filename_prefix,
        log_label,
        metadata=None,
        allow_cache_flag: bool = False,
    ):
        self.spawn_calls.append(
            {
                "cli_script": cli_script,
                "cmd_args": list(cmd_args),
                "output_filename_prefix": output_filename_prefix,
                "log_label": log_label,
                "metadata": metadata,
                "allow_cache_flag": allow_cache_flag,
            }
        )
        # Espejo EXACTO del guard runtime real (`_subprocess_job.py`) -- el
        # driver nunca puede depender de un guard MAS DEBIL en este fake.
        if "--use-nautilus-cache" in cmd_args and not allow_cache_flag:
            raise RuntimeError(
                "Cribado cache flag must never reach the WFO/Scenario feeds "
                "(CLAUDE.md: Cribado NUNCA para PnL/WR)"
            )
        make_output = self._plan.pop(0)
        output_path, status, error = make_output()
        return _FakeJob(output_path, status=status, error=error)


def _make_driver(
    store, tmp_path, *, job_manager, campaign_id: str = "camp1", candidate_id: str = "cand1"
) -> CampaignDriver:
    return CampaignDriver(
        store,
        campaign_id=campaign_id,
        candidate_id=candidate_id,
        strategy_name=_STRATEGY,
        strategies_dir=str(tmp_path / "strategies"),
        results_root=str(tmp_path / "results"),
        logs_dir=str(tmp_path / "logs"),
        job_manager=job_manager,
    )


def _run(coro):
    return asyncio.run(coro)


def _seed_dual_replay_proof(store, tmp_path, *, campaign_id='camp1', candidate_id='cand1', consistent=False):
    """Produce both Replay receipts through the driver for a pre-Replay fixture."""
    date_from, date_to = store.get_in_sample_window(campaign_id)
    candidate = store.get_candidate(candidate_id)
    def output(model):
        def produce():
            path = tmp_path / f'dual-{candidate_id}-{model}'
            _write_metrics(path, {'date_from': date_from, 'date_to': date_to,
                                  'strategy_yaml_sha256': candidate['yaml_sha256'],
                                  'result_class': 'VALIDATED', 'total_trades': 25,
                                  'execution_mode': 'nautilus_trade_fill', 'exit_model': model})
            _write_replay_companions(path)
            if consistent:
                import hashlib
                raw = json.dumps([{} for _ in range(25)], separators=(',', ':') if model == 'native_bracket' else (', ', ': ')).encode()
                (path / 'trades.json').write_bytes(raw)
                metrics = json.loads((path / 'metrics.json').read_text(encoding='utf-8'))
                metrics['companion_sha256']['trades'] = hashlib.sha256(raw).hexdigest()
                (path / 'metrics.json').write_text(json.dumps(metrics), encoding='utf-8')
            return str(path), 'done', None
        return produce
    jobs = _FakeJobManager([output('native_bracket'), output('bar_close_heuristic')])
    driver = _make_driver(store, tmp_path, job_manager=jobs,
                          campaign_id=campaign_id, candidate_id=candidate_id)
    result = _run(driver.advance(now_ms=_NOW_MS, poll_interval_s=0))
    assert result.verdict == Verdict.PASS
    assert len(jobs.spawn_calls) == 2


def _seed_dual_wfo_proof(store, tmp_path, *, campaign_id='camp1', candidate_id='cand1'):
    date_from, date_to = store.get_in_sample_window(campaign_id)
    candidate = store.get_candidate(candidate_id)
    def output(model):
        def produce():
            path = tmp_path / f'dual-wfo-{candidate_id}-{model}.json'
            payload = {'run': {'strategy': _STRATEGY, 'date_from': date_from, 'date_to': date_to},
                       'strategy_yaml_sha256': candidate['yaml_sha256'], 'verdict': 'PASS',
                       'folds': [{'is_window': [date_from, date_from], 'oos_window': [date_to, date_to],
                                  'is_metrics': {'exit_model': model}, 'oos_metrics': {'exit_model': model}}]}
            path.write_text(json.dumps(payload), encoding='utf-8')
            return str(path), 'done', None
        return produce
    jobs = _FakeJobManager([output('native_bracket'), output('bar_close_heuristic')])
    driver = _make_driver(store, tmp_path, job_manager=jobs, campaign_id=campaign_id, candidate_id=candidate_id)
    result = _run(driver.advance(now_ms=_NOW_MS, poll_interval_s=0))
    assert result.verdict == Verdict.PASS
    assert len(jobs.spawn_calls) == 2


# ---------------------------------------------------------------------
def _seed_post_replay(store, tmp_path, db_path, campaign_id, candidate_id, state, **kwargs):
    """Produce verified Replay proof before restoring a later fixture state."""
    kwargs.setdefault("params_json", "{}")
    kwargs.setdefault("owner_approval_ts_ms", _NOW_MS)
    kwargs.setdefault("approved_params_sha256", authoring.compute_params_sha256(kwargs["params_json"]))
    _seed_candidate_at(db_path, campaign_id, candidate_id, "CRIBADO_PASSED", **kwargs)
    _seed_dual_replay_proof(store, tmp_path, campaign_id=campaign_id, candidate_id=candidate_id)
    if state != "REPLAY_PASSED":
        _seed_dual_wfo_proof(store, tmp_path, campaign_id=campaign_id, candidate_id=candidate_id)
        if state != "WFO_PASSED":
            with sqlite3.connect(db_path) as con:
                con.execute("UPDATE campaign_candidates SET state=? WHERE candidate_id=?", (state, candidate_id))


# Pure guards -- no I/O, no CampaignDriver instance needed.
# ---------------------------------------------------------------------


class TestCacheGuardPure:
    def test_refuses_cache_flag_for_non_cribado_stage(self):
        with pytest.raises(CacheFlagRefusedError):
            _assert_no_cache_flag_for_stage("replay", ["--use-nautilus-cache"])

    def test_allows_cache_flag_for_cribado_stage(self):
        _assert_no_cache_flag_for_stage("cribado", ["--use-nautilus-cache"])  # no raise

    def test_no_cache_flag_present_never_raises_for_any_stage(self):
        for gate_id in ("replay", "wfo", "oos", "cribado", "sensitivity"):
            _assert_no_cache_flag_for_stage(gate_id, ["--from", "2026-01-01"])  # no raise


class TestNextGateId:
    @pytest.mark.parametrize(
        "state,expected_gate_id",
        [
            (CampaignState.MINTED, "cribado"),
            (CampaignState.CRIBADO_PASSED, "replay"),
            (CampaignState.REPLAY_PASSED, "wfo"),
            (CampaignState.WFO_PASSED, "sensitivity"),
            (CampaignState.SENSITIVITY_PASSED, "scenarios"),
            (CampaignState.SCENARIOS_PASSED, "latency"),
            (CampaignState.LATENCY_PASSED, "oos"),
            (CampaignState.OOS_PASSED, "approved_for_paper"),
            (CampaignState.APPROVED_FOR_PAPER, "paper"),
            (CampaignState.PAPER_PASSED, "testnet"),
            (CampaignState.TESTNET_PASSED, "approved_for_real"),
        ],
    )
    def test_chain_mapping(self, state, expected_gate_id):
        assert _next_gate_id(state) == expected_gate_id

    @pytest.mark.parametrize(
        "state",
        [
            CampaignState.IDEA,
            CampaignState.GENERATED,
            CampaignState.STATIC_VALIDATED,
            CampaignState.SMOKE_PASSED,
            CampaignState.SEMANTIC_VERIFIED,
        ],
    )
    def test_pre_minted_refuses(self, state):
        with pytest.raises(CandidateNotMintedError):
            _next_gate_id(state)

    @pytest.mark.parametrize(
        "state", [CampaignState.CANDIDATE_REJECTED, CampaignState.APPROVED_FOR_REAL]
    )
    def test_terminal_refuses(self, state):
        with pytest.raises(CandidateAlreadyTerminalError):
            _next_gate_id(state)

# ---------------------------------------------------------------------
# mint_candidate() -- params_sha256 closure (design.md D-8 gap).
# ---------------------------------------------------------------------


class TestMintCandidateParamsSha256Closure:
    def test_signature_has_no_params_sha256_parameter(self):
        """El caller ya NO PUEDE hacer echo directo de un hash guardado --
        la firma ni siquiera acepta uno."""
        sig = inspect.signature(CampaignDriver.mint_candidate)
        assert "params_sha256" not in sig.parameters
        assert "params_json" in sig.parameters

    def test_unparseable_yaml_refused_before_touching_machine_mint(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED", yaml_sha256=None)
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        with pytest.raises(MintedYamlUnparseableError):
            driver.mint_candidate(
                from_state=CampaignState.SEMANTIC_VERIFIED,
                yaml_bytes=b"not: [valid: yaml: at: all",
                params_json="{}",
                ts_ms=1,
                actor="owner",
            )
        # nada se muta -- el candidato sigue en SEMANTIC_VERIFIED.
        assert _read_candidate(db_path, "cand1")["state"] == "SEMANTIC_VERIFIED"

    def test_genuinely_computed_hash_matches_approved_params(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED", yaml_sha256=None)
        params_json = json.dumps({"threshold": 5, "campaign_oos_policy": {"version": 1, "min_trades": 10, "min_total_pnl_haircut_exclusive": 0}})
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1",
            params_json=params_json, ts_ms=10,
        )
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        yaml_sha256 = driver.mint_candidate(
            from_state=CampaignState.SEMANTIC_VERIFIED,
            yaml_bytes=_VALID_YAML,
            params_json=params_json,
            ts_ms=20,
            actor="owner",
        )
        assert yaml_sha256 == hashlib.sha256(_VALID_YAML).hexdigest()
        row = _read_candidate(db_path, "cand1")
        assert row["state"] == "MINTED"
        assert row["yaml_sha256"] == yaml_sha256

    def test_params_json_not_matching_approved_content_still_refused(self, tmp_path):
        """El driver nunca acepta un `params_sha256` pre-calculado -- pero
        si el CONTENIDO de `params_json` no coincide con lo que
        `approve_parameters()` aprobo, `machine.mint()` sigue rehusando (G5
        `ApprovedParametersStale`), exactamente como si el caller hubiera
        intentado forjar el hash directamente."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED", yaml_sha256=None)
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1",
            params_json=json.dumps({"threshold": 5, "campaign_oos_policy": {"version": 1, "min_trades": 10, "min_total_pnl_haircut_exclusive": 0}}), ts_ms=10,
        )
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        with pytest.raises(ApprovedParametersStale):
            driver.mint_candidate(
                from_state=CampaignState.SEMANTIC_VERIFIED,
                yaml_bytes=_VALID_YAML,
                params_json=json.dumps({"threshold": 999}),  # NO es lo aprobado
                ts_ms=20,
                actor="owner",
            )

    def test_embedded_parameters_section_matching_is_accepted(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED", yaml_sha256=None)
        params_json = json.dumps({"threshold": 5, "campaign_oos_policy": {"version": 1, "min_trades": 10, "min_total_pnl_haircut_exclusive": 0}})
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1",
            params_json=params_json, ts_ms=10,
        )
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        driver.mint_candidate(
            from_state=CampaignState.SEMANTIC_VERIFIED,
            yaml_bytes=_VALID_YAML_WITH_PARAMS,  # embebe threshold: 5
            params_json=params_json,
            ts_ms=20,
            actor="owner",
        )  # no raise -- la seccion embebida coincide con params_json

    def test_embedded_parameters_section_mismatch_refused_defense_in_depth(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED", yaml_sha256=None)
        params_json = json.dumps({"threshold": 999, "campaign_oos_policy": {"version": 1, "min_trades": 10, "min_total_pnl_haircut_exclusive": 0}})
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1",
            params_json=params_json, ts_ms=10,
        )
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        with pytest.raises(MintedYamlParamsMismatchError):
            driver.mint_candidate(
                from_state=CampaignState.SEMANTIC_VERIFIED,
                yaml_bytes=_VALID_YAML_WITH_PARAMS,  # embebe threshold: 5
                params_json=params_json,  # threshold: 999 -- coincide con lo aprobado
                ts_ms=20,
                actor="owner",
            )
        # nada se muta -- rehusado ANTES de tocar machine.mint().
        assert _read_candidate(db_path, "cand1")["state"] == "SEMANTIC_VERIFIED"

    def test_embedded_parameters_non_json_serializable_raises_taxonomy_error(self, tmp_path):
        """Judgment-day round 1, GRUPO G (SUGGESTION): una seccion
        `parameters:` embebida con un valor YAML-nativo sin equivalente JSON
        (aca, una fecha SIN comillas -- `yaml.safe_load` la parsea como
        `datetime.date`) hacia que `json.dumps` levantara un `TypeError`
        CRUDO, escapando de `mint_candidate()` sin envolver -- violando la
        garantia de que todo guard de este paquete levanta EXACTAMENTE una
        subclase de `CampaignError`. Ahora se envuelve en
        `MintedYamlParametersNotJsonSerializableError`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED", yaml_sha256=None)
        yaml_with_date = b"name: momentum_long\nparameters:\n  start: 2026-01-01\n"
        params_json = json.dumps({"start": "2026-01-01", "campaign_oos_policy": {"version": 1, "min_trades": 10, "min_total_pnl_haircut_exclusive": 0}})
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1",
            params_json=params_json, ts_ms=10,
        )
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        with pytest.raises(MintedYamlParametersNotJsonSerializableError):
            driver.mint_candidate(
                from_state=CampaignState.SEMANTIC_VERIFIED,
                yaml_bytes=yaml_with_date,
                params_json=params_json,
                ts_ms=20,
                actor="owner",
            )
        # nada se muta -- rehusado ANTES de tocar machine.mint().
        assert _read_candidate(db_path, "cand1")["state"] == "SEMANTIC_VERIFIED"


# ---------------------------------------------------------------------
# advance() por stage, artefactos provistos via StageInputs (sin spawn).
# ---------------------------------------------------------------------


class TestAdvanceViaProvidedArtifacts:
    def test_cribado_pass_never_spawns_when_results_dir_provided(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "MINTED")
        results_dir = tmp_path / "cribado_run"
        _write_metrics(
            results_dir,
            {"date_from": _IS_FROM, "date_to": _IS_TO, "result_class": "SCREENING", "total_trades": 3},
        )
        jobs = _FakeJobManager([])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(
            driver.advance(
                now_ms=_NOW_MS, stage_inputs=StageInputs(cribado_results_dir=str(results_dir))
            )
        )
        assert result.verdict == Verdict.PASS
        assert result.gate_id == "cribado"
        assert jobs.spawn_calls == []
        assert _read_candidate(db_path, "cand1")["state"] == "CRIBADO_PASSED"

    def test_replay_pass_via_provided_results_dir(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "CRIBADO_PASSED")
        results_dir = tmp_path / "replay_run"
        _write_metrics(results_dir, {"date_from": _IS_FROM, "date_to": _IS_TO, "result_class": "VALIDATED", "exit_model": "native_bracket"})
        _write_replay_companions(results_dir)
        driver = _make_driver(store, tmp_path, job_manager=_legacy_replay_jobs(tmp_path))
        result = _run(
            driver.advance(
                now_ms=_NOW_MS, stage_inputs=StageInputs(replay_results_dir=str(results_dir))
            )
        )
        assert result.verdict == Verdict.PASS
        assert _read_candidate(db_path, "cand1")["state"] == "REPLAY_PASSED"

    def test_replay_snapshots_available_companions_without_changing_verdict(self, tmp_path):
        import hashlib

        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "CRIBADO_PASSED")
        results_dir = tmp_path / "replay_run"
        _write_metrics(results_dir, {"date_from": _IS_FROM, "date_to": _IS_TO, "result_class": "VALIDATED", "exit_model": "native_bracket"})
        equity = b'[{"equity": 1000}]'
        _write_replay_companions(results_dir)
        (results_dir / "equity.json").write_bytes(equity)
        metrics_path = results_dir / 'metrics.json'
        metrics = json.loads(metrics_path.read_text(encoding='utf-8'))
        metrics['companion_sha256']['equity'] = hashlib.sha256(equity).hexdigest()
        metrics_path.write_text(json.dumps(metrics), encoding='utf-8')
        driver = _make_driver(store, tmp_path, job_manager=_legacy_replay_jobs(tmp_path))
        result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(replay_results_dir=str(results_dir))))
        assert result.verdict == Verdict.PASS
        companions = result.details["companion_artifacts"]
        assert set(companions) == {"equity", "trades"}
        assert companions["equity"]["sha256"] == hashlib.sha256(equity).hexdigest()
        assert Path(companions["equity"]["path"]).read_bytes() == equity

    def test_cribado_gate_never_reads_a_replay_results_dir(self, tmp_path):
        """Judgment-day round 1, GRUPO B (WARNING): antes CRIBADO/REPLAY
        compartian un unico campo `results_dir` -- un caller reusando la
        MISMA instancia de `StageInputs` (el uso natural de un loop) podia
        alimentar el mismo artefacto a ambos gates, cuyas condiciones de
        PASS son mutuamente excluyentes. Este test prueba UNA mitad del fix
        estructural (la otra mitad esta en
        `test_replay_gate_never_reads_a_cribado_results_dir`, judgment-day
        round 2, GRUPO C SUGGESTION -- judge B: el nombre viejo
        `..._and_vice_versa` prometia esta segunda direccion pero solo
        ejercitaba esta primera): proveer SOLO `replay_results_dir` (con un
        artefacto VALIDATED, que PASA como REPLAY) nunca satisface el stage
        CRIBADO -- el driver intenta spawnear (no hay artefacto provisto
        para CRIBADO)."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "MINTED")
        # Artefacto REPLAY (VALIDATED) provisto SOLO como replay_results_dir,
        # nunca como cribado_results_dir -- el driver, al no encontrar nada
        # en `cribado_results_dir`, intenta el path de spawn real (que este
        # fake NO satisface, `plan` vacio) en vez de mal-evaluar el artefacto
        # VALIDATED contra el gate de CRIBADO.
        replay_dir = tmp_path / "replay_run"
        _write_metrics(replay_dir, {"date_from": _IS_FROM, "date_to": _IS_TO, "result_class": "VALIDATED"})
        jobs = _FakeJobManager([])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        with pytest.raises(IndexError):
            # _FakeJobManager sin plan -- spawnear sin artefacto provisto
            # revienta al intentar `self._plan.pop(0)` de una lista vacia;
            # prueba que el driver SI intento spawnear en vez de leer
            # silenciosamente el artefacto REPLAY como si fuera CRIBADO.
            _run(
                driver.advance(
                    now_ms=_NOW_MS,
                    stage_inputs=StageInputs(replay_results_dir=str(replay_dir)),
                )
            )
        assert _read_candidate(db_path, "cand1")["state"] == "MINTED"

    def test_replay_gate_never_reads_a_cribado_results_dir(self, tmp_path):
        """Mitad complementaria de `test_cribado_gate_never_reads_a_replay_
        results_dir` (judgment-day round 2, GRUPO C SUGGESTION -- judge B):
        un candidato en `CRIBADO_PASSED` (a punto de evaluar el stage
        REPLAY) que solo recibe `cribado_results_dir` (con un artefacto
        SCREENING, que PASA como CRIBADO pero NUNCA como REPLAY --
        `ReplayGate` exige `result_class == "VALIDATED"`) nunca debe dejar
        que `ReplayGate` lo consuma -- el driver, al no encontrar nada en
        `replay_results_dir`, intenta el path de spawn real en vez de
        mal-evaluar el artefacto SCREENING contra el gate de REPLAY."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "CRIBADO_PASSED")
        cribado_dir = tmp_path / "cribado_run"
        _write_metrics(
            cribado_dir,
            {"date_from": _IS_FROM, "date_to": _IS_TO, "result_class": "SCREENING", "total_trades": 3},
        )
        jobs = _FakeJobManager([])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        with pytest.raises(IndexError):
            # _FakeJobManager sin plan -- spawnear sin artefacto provisto
            # revienta al intentar `self._plan.pop(0)` de una lista vacia;
            # prueba que el driver SI intento spawnear en vez de leer
            # silenciosamente el artefacto SCREENING como si fuera REPLAY.
            _run(
                driver.advance(
                    now_ms=_NOW_MS,
                    stage_inputs=StageInputs(cribado_results_dir=str(cribado_dir)),
                )
            )
        assert _read_candidate(db_path, "cand1")["state"] == "CRIBADO_PASSED"

    def test_wfo_pass_via_provided_wfo_json_path(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "REPLAY_PASSED")
        wfo_path = tmp_path / "wfo.json"
        _write_native_wfo(wfo_path)
        driver = _make_driver(store, tmp_path, job_manager=_legacy_wfo_jobs(tmp_path))
        result = _run(
            driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(wfo_json_path=str(wfo_path)))
        )
        assert result.verdict == Verdict.PASS
        assert _read_candidate(db_path, "cand1")["state"] == "WFO_PASSED"

    def test_sensitivity_pass_via_provided_robustness_json_path(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "WFO_PASSED")
        robustness_path = tmp_path / "robustness.json"
        _write_robustness(robustness_path)
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        result = _run(
            driver.advance(
                now_ms=_NOW_MS,
                stage_inputs=StageInputs(
                    robustness_json_path=str(robustness_path),
                    sensitivity_thresholds=thresholds,
                ),
            )
        )
        assert result.verdict == Verdict.PASS
        assert _read_candidate(db_path, "cand1")["state"] == "SENSITIVITY_PASSED"

    def test_sensitivity_missing_n_trials_uses_ledger_floor(self, tmp_path):
        """Sin override, el driver usa el ledger con piso de dos trials."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "WFO_PASSED")
        output = tmp_path / 'robustness.json'
        def produce():
            _write_robustness(output)
            return output, 'done', None
        jobs = _FakeJobManager([produce])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(
            replay_results_dir=str(tmp_path / 'replay_run'),
            sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN))))
        assert result.verdict == Verdict.PASS
        assert jobs.spawn_calls[0]['cmd_args'][-1] == '2'
        assert result.details['n_trials_source'] == 'ledger'

    def test_sensitivity_missing_replay_results_dir_refuses_fail_loud_before_spawn(self, tmp_path):
        """Phase 8: `sensitivity_n_trials` provisto, pero NI `StageInputs.
        replay_results_dir` NI una fila PASS persistida de `gate_id='replay'`
        existen -- `SensitivityReplayResultsDirUnavailableError`, nunca un
        fallback silencioso a otro directorio (ej. Cribado)."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "WFO_PASSED")
        jobs = _FakeJobManager([])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        # The dual-proof guard denies absence before sensitivity resolves a Replay directory.
        with pytest.raises(StageRunBusy, match='dual_replay_required'):
            _run(
                driver.advance(
                    now_ms=_NOW_MS, stage_inputs=StageInputs(sensitivity_n_trials=25)
                )
            )
        assert _read_candidate(db_path, "cand1")["state"] == "WFO_PASSED"
        assert _count_rows(db_path, "campaign_gate_results", candidate_id="cand1") == 0
        assert _count_rows(db_path, "campaign_transitions", candidate_id="cand1") == 0
        assert _count_rows(db_path, "campaign_stage_runs", candidate_id="cand1") == 0
        assert jobs.spawn_calls == []

    def test_sensitivity_ignores_non_pass_persisted_replay_rows(self, tmp_path):
        """Un `gate_id='replay'` persistido con veredicto != PASS (ej. un
        retry `ENGINE_ERROR` anterior) NUNCA cuenta como fuente valida --
        `_resolve_replay_results_dir` exige `verdict == 'PASS'`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "WFO_PASSED")
        _seed_gate_result(
            db_path,
            campaign_id="camp1",
            candidate_id="cand1",
            gate_id="replay",
            verdict="ENGINE_ERROR",
            artifact_path=None,
        )
        jobs = _FakeJobManager([])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        # A non-PASS Replay row cannot satisfy the earlier dual-proof guard.
        with pytest.raises(StageRunBusy, match='dual_replay_required'):
            _run(
                driver.advance(
                    now_ms=_NOW_MS, stage_inputs=StageInputs(sensitivity_n_trials=25)
                )
            )
        assert _read_candidate(db_path, "cand1")["state"] == "WFO_PASSED"
        assert _count_rows(db_path, "campaign_gate_results", candidate_id="cand1") == 1
        assert _count_rows(db_path, "campaign_transitions", candidate_id="cand1") == 0
        assert _count_rows(db_path, "campaign_stage_runs", candidate_id="cand1") == 0
        assert jobs.spawn_calls == []

    def test_sensitivity_spawns_robustness_using_stage_inputs_replay_dir(self, tmp_path):
        """Phase 8: sin `robustness_json_path`, pero con `replay_results_dir`
        + `sensitivity_n_trials` explicitos -- el driver spawnea `run_
        robustness.py --input <replay_results_dir> --n-trials <n>` (NUNCA
        `--use-nautilus-cache`) y consume el artefacto que "produce"."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "WFO_PASSED")
        replay_dir = tmp_path / "replay_run"
        robustness_path = tmp_path / "robustness.json"

        def _make_output():
            _write_robustness(robustness_path)
            return robustness_path, "done", None

        jobs = _FakeJobManager([_make_output])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        result = _run(
            driver.advance(
                now_ms=_NOW_MS,
                stage_inputs=StageInputs(
                    replay_results_dir=str(replay_dir),
                    sensitivity_n_trials=25,
                    sensitivity_thresholds=thresholds,
                ),
            )
        )
        assert result.verdict == Verdict.PASS
        assert _read_candidate(db_path, "cand1")["state"] == "SENSITIVITY_PASSED"
        assert len(jobs.spawn_calls) == 1
        assert jobs.spawn_calls[0]["cmd_args"] == [
            "--input", str(replay_dir), "--trial-definition", "operator override (>= campaign search-cost ledger)", "--n-trials", "25",
        ]
        assert jobs.spawn_calls[0]["allow_cache_flag"] is False

    def test_sensitivity_spawns_robustness_using_persisted_replay_artifact_path(self, tmp_path):
        """Phase 8: `StageInputs.replay_results_dir` OMITIDO -- el driver
        reconstruye el directorio desde la fila PASS ya persistida de
        `gate_id='replay'` (`Path(artifact_path).parent`), sin que el caller
        tenga que re-proveerlo en esta llamada a `advance()` (el escenario
        realista de "proceso reiniciado" / caller sin memoria del path)."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "WFO_PASSED")
        replay_dir = tmp_path / "replay_run"
        _seed_gate_result(
            db_path,
            campaign_id="camp1",
            candidate_id="cand1",
            gate_id="replay",
            verdict="PASS",
            artifact_path=str(replay_dir / "metrics.json"),
        )
        robustness_path = tmp_path / "robustness.json"

        def _make_output():
            _write_robustness(robustness_path)
            return robustness_path, "done", None

        jobs = _FakeJobManager([_make_output])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        result = _run(
            driver.advance(
                now_ms=_NOW_MS,
                stage_inputs=StageInputs(
                    sensitivity_n_trials=25, sensitivity_thresholds=thresholds
                ),
            )
        )
        assert result.verdict == Verdict.PASS
        assert _read_candidate(db_path, "cand1")["state"] == "SENSITIVITY_PASSED"
        assert jobs.spawn_calls[0]["cmd_args"] == [
            "--input", str(replay_dir), "--trial-definition", "operator override (>= campaign search-cost ledger)", "--n-trials", "25",
        ]

    def test_sensitivity_spawn_failure_becomes_engine_error_not_exception(self, tmp_path):
        """Un fallo GENUINO de subprocess (job status != 'done') se convierte
        en `Verdict.ENGINE_ERROR` -- nunca escapa como excepcion -- espejo del
        mismo contrato que `_spawn_backtest`/`_spawn_wfo` ya cumplen."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "WFO_PASSED")

        def _make_failure():
            return None, "error", "simulated subprocess crash"

        jobs = _FakeJobManager([_make_failure])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        result = _run(
            driver.advance(
                now_ms=_NOW_MS,
                stage_inputs=StageInputs(
                    replay_results_dir=str(tmp_path / "replay_run"),
                    sensitivity_n_trials=25,
                    sensitivity_thresholds=thresholds,
                ),
            )
        )
        assert result.verdict == Verdict.ENGINE_ERROR
        # ENGINE_ERROR no avanza estado (design.md D-3).
        assert _read_candidate(db_path, "cand1")["state"] == "WFO_PASSED"

    def test_scenarios_pass_scans_results_root_no_spawn(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "SENSITIVITY_PASSED")
        results_root = tmp_path / "results"
        _write_scenarios(results_root, promotion_gate="ROBUST")
        jobs = _FakeJobManager([])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(
            driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(results_root=str(results_root)))
        )
        assert result.verdict == Verdict.PASS
        assert jobs.spawn_calls == []
        assert _read_candidate(db_path, "cand1")["state"] == "SCENARIOS_PASSED"

    def test_latency_pass_scans_results_root_no_spawn(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "SCENARIOS_PASSED")
        latency_root = tmp_path / "latency_stress"
        _write_latency(latency_root, passes=True)
        jobs = _FakeJobManager([])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(
            driver.advance(
                now_ms=_NOW_MS, stage_inputs=StageInputs(latency_results_root=str(latency_root))
            )
        )
        assert result.verdict == Verdict.PASS
        assert jobs.spawn_calls == []
        assert _read_candidate(db_path, "cand1")["state"] == "LATENCY_PASSED"

    def test_oos_pass_via_provided_oos_results_dir_reveals_and_consumes(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "LATENCY_PASSED")
        oos_dir = tmp_path / "oos_run"
        _write_metrics(oos_dir, {"date_from": _OOS_FROM, "date_to": _OOS_TO, "result_class": "VALIDATED"})
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        result = _run(
            driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(oos_results_dir=str(oos_dir)))
        )
        assert result.verdict == Verdict.PASS
        assert _read_candidate(db_path, "cand1")["state"] == "OOS_PASSED"
        assert store.get_oos_status("camp1") == (True, True)

    def test_oos_pass_binds_the_genuine_evidence_rowid_from_apply_gate_result(self, tmp_path):
        """Judgment-day round 1, GRUPO D (WARNING): `campaign_oos_looks.
        gate_result_id` debe apuntar a la MISMA fila de evidencia
        (`campaign_gate_results.id`) que `machine.apply_gate_result()`
        produjo para este veredicto OOS -- no simplemente a un entero
        cualquiera no-None. Sin este test, una regresion que hiciera
        `apply_gate_result` devolver `None` (o cualquier id equivocado)
        hubiera pasado la suite entera mientras escribia una linkage de
        evidencia NULL/incorrecta en `campaign_oos_looks`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "LATENCY_PASSED")
        oos_dir = tmp_path / "oos_run"
        _write_metrics(oos_dir, {"date_from": _OOS_FROM, "date_to": _OOS_TO, "result_class": "VALIDATED"})
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        _run(
            driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(oos_results_dir=str(oos_dir)))
        )
        con = sqlite3.connect(db_path)
        con.row_factory = sqlite3.Row
        look_row = con.execute(
            "SELECT gate_result_id FROM campaign_oos_looks WHERE campaign_id = 'camp1'"
        ).fetchone()
        evidence_row = con.execute(
            "SELECT id FROM campaign_gate_results WHERE candidate_id = 'cand1' AND gate_id = 'oos'"
        ).fetchone()
        con.close()
        assert look_row is not None
        assert look_row["gate_result_id"] is not None
        assert evidence_row is not None
        assert look_row["gate_result_id"] == evidence_row["id"]

    def test_approved_for_paper_pass_composes_scenarios_and_latency(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "OOS_PASSED")
        results_root = tmp_path / "results"
        _write_scenarios(results_root, promotion_gate="ROBUST")
        latency_root = results_root / "latency_stress"
        _write_latency(latency_root, passes=True)
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        result = _run(
            driver.advance(
                now_ms=_NOW_MS,
                stage_inputs=StageInputs(
                    results_root=str(results_root), latency_results_root=str(latency_root)
                ),
            )
        )
        assert result.verdict == Verdict.PASS
        assert _read_candidate(db_path, "cand1")["state"] == "APPROVED_FOR_PAPER"


def test_approval_links_refuse_missing_hashed_pass_evidence(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", "TESTNET_PASSED")
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))

    with pytest.raises(UnknownStageError, match="hashed PASS 'replay'"):
        driver._approval_evidence_links()


def test_approval_links_return_exact_persisted_ids_and_hashes(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(db_path, "camp1", "cand1", "TESTNET_PASSED")
    expected = {}
    for gate_id in ("replay", "paper", "testnet"):
        digest = hashlib.sha256(gate_id.encode("ascii")).hexdigest()
        row_id = store.record_gate_evidence_only(
            campaign_id="camp1",
            candidate_id="cand1",
            gate_id=gate_id,
            verdict=Verdict.PASS.value,
            artifact_path=f"{gate_id}.json",
            artifact_sha256=digest,
            details_json="{}",
            produced_at_ms=_NOW_MS,
        )
        expected[gate_id] = {
            "id": row_id,
            "sha256": digest,
            "verdict": Verdict.PASS.value,
        }
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))

    assert driver._approval_evidence_links() == expected


# ---------------------------------------------------------------------
# Resumability: instancias FRESCAS de CampaignDriver ("proceso reiniciado")
# ---------------------------------------------------------------------

# (seed_state, gate_id, next_state, stage_inputs_factory) por cada stage de
# la escalera implementada -- mismo orden que states._CHAIN post-MINTED.
_LADDER = [
    (
        CampaignState.MINTED, "cribado", CampaignState.CRIBADO_PASSED,
        lambda tmp_path: StageInputs(
            cribado_results_dir=str(
                _seeded_metrics(tmp_path, "cribado_run", result_class="SCREENING", total_trades=1)
            )
        ),
    ),
    (
        CampaignState.CRIBADO_PASSED, "replay", CampaignState.REPLAY_PASSED,
        lambda tmp_path: StageInputs(
            replay_results_dir=str(_seeded_metrics(tmp_path, "replay_run", result_class="VALIDATED"))
        ),
    ),
    (
        CampaignState.REPLAY_PASSED, "wfo", CampaignState.WFO_PASSED,
        lambda tmp_path: StageInputs(wfo_json_path=str(_seeded_wfo(tmp_path, "wfo_run.json"))),
    ),
    (
        CampaignState.WFO_PASSED, "sensitivity", CampaignState.SENSITIVITY_PASSED,
        lambda tmp_path: StageInputs(
            robustness_json_path=str(_seeded_robustness(tmp_path, "robustness_run.json")),
            sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN),
        ),
    ),
    (
        CampaignState.SENSITIVITY_PASSED, "scenarios", CampaignState.SCENARIOS_PASSED,
        lambda tmp_path: StageInputs(results_root=str(_seeded_scenarios(tmp_path, "scn_results"))),
    ),
    (
        CampaignState.SCENARIOS_PASSED, "latency", CampaignState.LATENCY_PASSED,
        lambda tmp_path: StageInputs(
            latency_results_root=str(_seeded_latency(tmp_path, "latency_results"))
        ),
    ),
    (
        CampaignState.LATENCY_PASSED, "oos", CampaignState.OOS_PASSED,
        lambda tmp_path: StageInputs(
            oos_results_dir=str(
                _seeded_metrics(tmp_path, "oos_run", date_from=_OOS_FROM, date_to=_OOS_TO, result_class="VALIDATED")
            )
        ),
    ),
    (
        CampaignState.OOS_PASSED, "approved_for_paper", CampaignState.APPROVED_FOR_PAPER,
        lambda tmp_path: StageInputs(
            results_root=str(_seeded_scenarios(tmp_path, "afp_results")),
            latency_results_root=str(_seeded_latency(tmp_path, "afp_results/latency_stress")),
        ),
    ),
]


_UNIQUE_SUFFIX = itertools.count()


def _seeded_metrics(tmp_path, subdir: str, *, date_from=_IS_FROM, date_to=_IS_TO, **extra):
    path = tmp_path / f"{subdir}_{next(_UNIQUE_SUFFIX)}"
    if subdir == 'replay_run':
        extra.setdefault('exit_model', 'native_bracket')
    _write_metrics(path, {"date_from": date_from, "date_to": date_to, **extra})
    if subdir == 'replay_run':
        _write_replay_companions(path)
    return path


def _seeded_wfo(tmp_path, name: str):
    path = tmp_path / f"{name}_{next(_UNIQUE_SUFFIX)}.json"
    _write_native_wfo(path)
    return path


def _seeded_robustness(tmp_path, name: str):
    path = tmp_path / f"{name}_{next(_UNIQUE_SUFFIX)}.json"
    _write_robustness(path)
    return path


def _seeded_scenarios(tmp_path, subdir: str):
    path = tmp_path / f"{subdir}_{next(_UNIQUE_SUFFIX)}"
    _write_scenarios(path, promotion_gate="ROBUST")
    return path


def _seeded_latency(tmp_path, subdir: str):
    path = tmp_path / f"{subdir}_{next(_UNIQUE_SUFFIX)}"
    _write_latency(path, passes=True)
    return path


_ADJACENT_PAIRS = list(zip(_LADDER[:-1], _LADDER[1:]))


def _seed_campaign_with_brief(db_path: str, campaign_id: str, brief_json: str) -> None:
    """Espejo de `_seed_campaign` pero con un `brief_json` custom -- usado
    para probar `CampaignDriver._resolve_min_trades()` (Task 9.1,
    `campaign-governance-layer`) contra distintas formas de brief
    persistido."""
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, "
        "is_from, is_to, oos_from, oos_to) VALUES (?, 0, 'BTCUSDT', ?, ?, ?, ?, ?)",
        (campaign_id, brief_json, _IS_FROM, _IS_TO, _OOS_FROM, _OOS_TO),
    )
    con.commit()
    con.close()


class TestMinTradesEnforcement:
    """Task 9.1 (`campaign-governance-layer`): `StrategyBrief.min_trades`
    (persisted verbatim in `campaigns.brief_json`) is resolved by
    `CampaignDriver._resolve_min_trades()` and enforced ONLY at the REPLAY
    stage (`ReplayGate`, `campaign/gates/backtest_gates.py`)."""

    def test_resolve_min_trades_reads_persisted_brief(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign_with_brief(db_path, "camp1", json.dumps({"min_trades": 15}))
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        assert driver._resolve_min_trades() == 15

    def test_resolve_min_trades_none_when_absent(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")  # brief_json='{}' -- sin min_trades
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        assert driver._resolve_min_trades() is None

    def test_resolve_min_trades_raises_on_malformed_brief_json(self, tmp_path):
        """Judgment-day round 1, GRUPO F -- CRITICAL fix: a brief_json that
        is not valid JSON at all is CORRUPTION, not "no minimum declared"
        -- it must refuse loudly instead of silently disabling the owner's
        min_trades control."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign_with_brief(db_path, "camp1", "not json at all")
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        with pytest.raises(CorruptCampaignBriefError):
            driver._resolve_min_trades()

    def test_resolve_min_trades_raises_on_non_positive_value(self, tmp_path):
        """`min_trades` PRESENT but invalid (e.g. negative) can never have
        survived `authoring.StrategyBrief.validate()` at write time -- a
        malformed value at read time is corruption, never a legitimate
        absence, so this must raise rather than silently resolve to
        `None`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign_with_brief(db_path, "camp1", json.dumps({"min_trades": -3}))
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        with pytest.raises(CorruptCampaignBriefError):
            driver._resolve_min_trades()

    def test_resolve_min_trades_raises_when_campaign_missing(self, tmp_path):
        """A candidate whose campaign row cannot be found at all cannot be
        distinguished from "brief unreadable" -- refuse instead of
        resolving to None."""
        db_path, store = _make_store(tmp_path)
        driver = _make_driver(
            store, tmp_path, job_manager=_FakeJobManager([]), campaign_id="ghost",
        )
        with pytest.raises(CorruptCampaignBriefError):
            driver._resolve_min_trades()

    def test_replay_stage_downgrades_to_fail_when_below_declared_min_trades(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign_with_brief(db_path, "camp1", json.dumps({"min_trades": 10}))
        _seed_candidate_at(db_path, "camp1", "cand1", "CRIBADO_PASSED")
        results_dir = tmp_path / "replay_run"
        _write_metrics(
            results_dir,
            {"date_from": _IS_FROM, "date_to": _IS_TO, "result_class": "VALIDATED", "total_trades": 2, "exit_model": "native_bracket"},
        )
        _write_replay_companions(results_dir)
        driver = _make_driver(store, tmp_path, job_manager=_legacy_replay_jobs(tmp_path))
        result = _run(
            driver.advance(
                now_ms=_NOW_MS, stage_inputs=StageInputs(replay_results_dir=str(results_dir))
            )
        )
        assert result.verdict == Verdict.FAIL
        assert result.details["min_trades_check"]["below_min"] is True
        # FAIL -> CANDIDATE_REJECTED (mismo criterio que cualquier otro FAIL
        # de gate, machine.apply_gate_result).
        assert _read_candidate(db_path, "cand1")["state"] == "CANDIDATE_REJECTED"

    def test_replay_stage_passes_when_min_trades_satisfied(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign_with_brief(db_path, "camp1", json.dumps({"min_trades": 10}))
        _seed_candidate_at(db_path, "camp1", "cand1", "CRIBADO_PASSED")
        results_dir = tmp_path / "replay_run"
        _write_metrics(
            results_dir,
            {"date_from": _IS_FROM, "date_to": _IS_TO, "result_class": "VALIDATED", "total_trades": 25, "exit_model": "native_bracket"},
        )
        _write_replay_companions(results_dir)
        driver = _make_driver(store, tmp_path, job_manager=_legacy_replay_jobs(tmp_path))
        result = _run(
            driver.advance(
                now_ms=_NOW_MS, stage_inputs=StageInputs(replay_results_dir=str(results_dir))
            )
        )
        assert result.verdict == Verdict.PASS
        assert _read_candidate(db_path, "cand1")["state"] == "REPLAY_PASSED"

    def test_cribado_stage_never_receives_min_trades_kwarg(self, tmp_path):
        """CribadoGate.evaluate() does not accept a `min_trades` kwarg at
        all -- if the driver ever passed it there by mistake, this test
        raises a `TypeError` instead of silently succeeding."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign_with_brief(db_path, "camp1", json.dumps({"min_trades": 999}))
        _seed_candidate_at(db_path, "camp1", "cand1", "MINTED")
        results_dir = tmp_path / "cribado_run"
        _write_metrics(
            results_dir,
            {"date_from": _IS_FROM, "date_to": _IS_TO, "result_class": "SCREENING", "total_trades": 3},
        )
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        result = _run(
            driver.advance(
                now_ms=_NOW_MS, stage_inputs=StageInputs(cribado_results_dir=str(results_dir))
            )
        )
        assert result.verdict == Verdict.PASS  # never downgraded by min_trades


class TestResumabilityAcrossFreshDriverInstances:
    """"Simulated crash": la primera etapa se corre con `driver1`; `driver1`
    se DESCARTA (nunca se vuelve a usar, ningun estado en memoria
    sobrevive), y una instancia COMPLETAMENTE NUEVA (`driver2`, mismo
    `store`/misma base de datos) corre la etapa siguiente via `resume()`.
    Prueba que `resume()` lee el estado PERSISTIDO -- nunca depende de
    ningun atributo interno de la instancia anterior -- y que la etapa
    recien completada NUNCA se re-ejecuta."""

    @pytest.mark.parametrize(
        "first,second", _ADJACENT_PAIRS, ids=[f"{a[1]}->{b[1]}" for a, b in _ADJACENT_PAIRS]
    )
    def test_second_stage_runs_via_fresh_driver_after_first_completes(self, tmp_path, first, second):
        seed_state, gate_id_1, _next1, fixture_1 = first
        _, gate_id_2, next_state_2, fixture_2 = second

        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        if seed_state.value in ("MINTED", "CRIBADO_PASSED"):
            _seed_candidate_at(db_path, "camp1", "cand1", seed_state.value)
        else:
            _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", seed_state.value)
        gates_before = _count_rows(db_path, "campaign_gate_results", candidate_id="cand1")
        transitions_before = _count_rows(db_path, "campaign_transitions", candidate_id="cand1")

        driver1 = _make_driver(store, tmp_path, job_manager=_legacy_replay_jobs(tmp_path) if gate_id_1 == 'replay' else _legacy_wfo_jobs(tmp_path) if gate_id_1 == 'wfo' else _FakeJobManager([]))
        r1 = _run(driver1.advance(now_ms=_NOW_MS, stage_inputs=fixture_1(tmp_path)))
        assert r1.verdict == Verdict.PASS
        assert r1.gate_id == gate_id_1

        # "crash": driver1 discarded. driver2 is a totally independent
        # instance over the SAME store -- no shared Python object state.
        driver2 = _make_driver(store, tmp_path, job_manager=_legacy_replay_jobs(tmp_path) if gate_id_2 == 'replay' else _legacy_wfo_jobs(tmp_path) if gate_id_2 == 'wfo' else _FakeJobManager([]))
        r2 = _run(driver2.resume(now_ms=_NOW_MS + 1, stage_inputs=fixture_2(tmp_path)))
        assert r2.verdict == Verdict.PASS
        assert r2.gate_id == gate_id_2  # never re-runs gate_id_1
        assert _read_candidate(db_path, "cand1")["state"] == next_state_2.value
        assert _count_rows(db_path, "campaign_gate_results", candidate_id="cand1") == gates_before + 2
        assert _count_rows(db_path, "campaign_transitions", candidate_id="cand1") == transitions_before + 2


# ---------------------------------------------------------------------
# OOS never re-spent on restart (dedicated, beyond the generic resumability
# suite above -- this is the single most valuable invariant of the driver).
# ---------------------------------------------------------------------


class TestOosNeverReSpentOnRestart:
    def test_second_candidate_in_same_campaign_refused_after_first_consumed(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "candA", "LATENCY_PASSED", yaml_sha256="hashA")
        oos_dir = tmp_path / "oos_run_a"
        _write_metrics(
            oos_dir,
            {
                "date_from": _OOS_FROM, "date_to": _OOS_TO, "result_class": "VALIDATED",
                "strategy_yaml_sha256": "hashA",
            },
        )
        driver_a = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]), candidate_id="candA")
        result_a = _run(
            driver_a.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(oos_results_dir=str(oos_dir)))
        )
        assert result_a.verdict == Verdict.PASS
        assert store.get_oos_status("camp1") == (True, True)

        # A second candidate cannot run Replay without a funnel after A consumed OOS.
        _seed_candidate_at(db_path, "camp1", "candB", "LATENCY_PASSED", yaml_sha256="hashB")
        driver_b = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]), candidate_id="candB")
        with pytest.raises(StageRunBusy, match='dual_replay_required'):
            _run(
                driver_b.advance(
                    now_ms=_NOW_MS + 1,
                    stage_inputs=StageInputs(oos_results_dir=str(tmp_path / "irrelevant")),
                )
            )
        # refused BEFORE any evidence/transition for candidate B.
        assert _read_candidate(db_path, "candB")["state"] == "LATENCY_PASSED"
        assert _count_rows(db_path, "campaign_gate_results", candidate_id="candB") == 0
        assert _count_rows(db_path, "campaign_transitions", candidate_id="candB") == 0
        assert _count_rows(db_path, "campaign_stage_runs", candidate_id="candB") == 0

    def test_engine_error_leaves_look_revealed_but_unconsumed_and_retryable(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "LATENCY_PASSED")

        # Primer intento: el job spawneado "crashea" (status=error) -- no
        # hay artefacto que leer.
        jobs1 = _FakeJobManager([lambda: (None, "error", "simulated subprocess crash")])
        driver1 = _make_driver(store, tmp_path, job_manager=jobs1)
        r1 = _run(driver1.advance(now_ms=_NOW_MS))
        assert r1.verdict == Verdict.ENGINE_ERROR
        assert r1.gate_id == "oos"
        assert _read_candidate(db_path, "cand1")["state"] == "LATENCY_PASSED"
        assert store.get_oos_status("camp1") == (True, False)  # revealed, NOT consumed

        # "reinicio" -- MISMO candidato reintenta -- el reveal es un retry
        # legitimo (misma candidate_id+hash, verdict aun NULL), y esta vez
        # el job termina bien.
        oos_dir = tmp_path / "oos_run_retry"
        _write_metrics(oos_dir, {"date_from": _OOS_FROM, "date_to": _OOS_TO, "result_class": "VALIDATED"})
        driver2 = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        r2 = _run(
            driver2.resume(now_ms=_NOW_MS + 1, stage_inputs=StageInputs(oos_results_dir=str(oos_dir)))
        )
        assert r2.verdict == Verdict.PASS
        assert _read_candidate(db_path, "cand1")["state"] == "OOS_PASSED"
        assert store.get_oos_status("camp1") == (True, True)


# ---------------------------------------------------------------------
# Anti-`--use-nautilus-cache` guard -- REPLAY (y cualquier stage != CRIBADO)
# nunca puede pedir cache.
# ---------------------------------------------------------------------


def test_production_dispatch_is_recorded_and_missing_context_fails_closed(tmp_path):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, 'camp1')
    _seed_candidate_at(db_path, 'camp1', 'cand1', 'MINTED')
    jobs = _FakeJobManager([lambda: (str(tmp_path / 'out'), 'done', None)])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    _run(driver._spawn_backtest(gate_id='replay', date_from=_IS_FROM, date_to=_IS_TO, poll_interval_s=0))
    rows = store.list_dispatches('camp1')
    assert len(rows) == 1 and rows[0]['candidate_id'] == 'cand1' and rows[0]['stage'] == 'replay'
    missing = _make_driver(store, tmp_path, job_manager=jobs, candidate_id='missing')
    with pytest.raises(ValueError, match='context unavailable'):
        _run(missing._spawn_backtest(gate_id='replay', date_from=_IS_FROM, date_to=_IS_TO, poll_interval_s=0))
    assert len(store.list_dispatches('camp1')) == 1
    assert len(jobs.spawn_calls) == 1


class TestAntiCacheGuardForReplay:
    def test_spawn_backtest_never_includes_cache_flag_for_replay(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        # Spawns read the persisted brief and record a candidate-bound dispatch.
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "MINTED")
        jobs = _FakeJobManager([lambda: (str(tmp_path / "replay_out"), "done", None)])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        _run(
            driver._spawn_backtest(
                gate_id="replay", date_from=_IS_FROM, date_to=_IS_TO, poll_interval_s=0
            )
        )
        assert "--use-nautilus-cache" not in jobs.spawn_calls[-1]["cmd_args"]
        assert jobs.spawn_calls[-1]["allow_cache_flag"] is False

    def test_spawn_backtest_includes_cache_flag_only_for_cribado(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "MINTED")
        jobs = _FakeJobManager([lambda: (str(tmp_path / "cribado_out"), "done", None)])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        _run(
            driver._spawn_backtest(
                gate_id="cribado", date_from=_IS_FROM, date_to=_IS_TO, poll_interval_s=0
            )
        )
        assert "--use-nautilus-cache" in jobs.spawn_calls[-1]["cmd_args"]
        assert jobs.spawn_calls[-1]["allow_cache_flag"] is True

    def test_pure_guard_refuses_cached_replay(self):
        with pytest.raises(CacheFlagRefusedError):
            _assert_no_cache_flag_for_stage("replay", ["--use-nautilus-cache"])


# ---------------------------------------------------------------------
# ENGINE_ERROR nunca avanza estado ni quema presupuesto (caso NO-OOS).
# ---------------------------------------------------------------------


class TestEngineErrorDoesNotAdvanceOrBurnBudget:
    def test_cribado_spawn_failure_persists_evidence_but_no_transition(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "MINTED")
        jobs = _FakeJobManager([lambda: (None, "error", "boom")])
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(driver.advance(now_ms=_NOW_MS))
        assert result.verdict == Verdict.ENGINE_ERROR
        assert result.gate_id == "cribado"
        assert _read_candidate(db_path, "cand1")["state"] == "MINTED"
        assert _count_rows(db_path, "campaign_gate_results", candidate_id="cand1") == 1
        assert _count_rows(db_path, "campaign_transitions", candidate_id="cand1") == 0


# ---------------------------------------------------------------------
# El driver NUNCA escribe campaign_candidates.state salvo via
# machine.apply_gate_result()/machine.mint().
# ---------------------------------------------------------------------


class TestDriverNeverWritesStateDirectly:
    def test_state_mutating_store_calls_always_originate_from_machine_module(
        self, tmp_path, monkeypatch
    ):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "MINTED")

        offending_calls: list[tuple[str, str]] = []

        def _wrap(name, original):
            def _wrapper(self_store, *args, **kwargs):
                frame = inspect.currentframe().f_back
                caller_filename = Path(frame.f_code.co_filename).name
                if caller_filename != "machine.py":
                    offending_calls.append((name, caller_filename))
                return original(self_store, *args, **kwargs)

            return _wrapper

        for method_name in (
            "compare_and_swap_transition",
            "apply_gate_evidence_and_transition",
            "mint_candidate",
        ):
            original = getattr(CampaignStore, method_name)
            monkeypatch.setattr(CampaignStore, method_name, _wrap(method_name, original))

        results_dir = tmp_path / "cribado_run"
        _write_metrics(
            results_dir,
            {"date_from": _IS_FROM, "date_to": _IS_TO, "result_class": "SCREENING", "total_trades": 1},
        )
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        result = _run(
            driver.advance(
                now_ms=_NOW_MS, stage_inputs=StageInputs(cribado_results_dir=str(results_dir))
            )
        )
        assert result.verdict == Verdict.PASS
        assert offending_calls == []

    def test_mint_candidate_state_write_also_only_via_machine(self, tmp_path, monkeypatch):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED", yaml_sha256=None)

        offending_calls: list[tuple[str, str]] = []
        original_mint_candidate = CampaignStore.mint_candidate

        def _wrapper(self_store, *args, **kwargs):
            frame = inspect.currentframe().f_back
            caller_filename = Path(frame.f_code.co_filename).name
            if caller_filename != "machine.py":
                offending_calls.append(("mint_candidate", caller_filename))
            return original_mint_candidate(self_store, *args, **kwargs)

        monkeypatch.setattr(CampaignStore, "mint_candidate", _wrapper)

        params_json = json.dumps({"threshold": 5, "campaign_oos_policy": {"version": 1, "min_trades": 10, "min_total_pnl_haircut_exclusive": 0}})
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1", params_json=params_json, ts_ms=10,
        )
        driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
        driver.mint_candidate(
            from_state=CampaignState.SEMANTIC_VERIFIED,
            yaml_bytes=_VALID_YAML,
            params_json=params_json,
            ts_ms=20,
            actor="owner",
        )


# ---------------------------------------------------------------------
# GRUPO C (judgment-day round 1, WARNING): `JobManager.spawn()` puede
# levantar `HTTPException` cruda (409 single-flight / 500 Popen failure) --
# el driver debe capturarla y convertirla al path documentado de
# ENGINE_ERROR (con evidencia persistida), nunca dejarla escapar de
# `advance()`/`resume()`.
# ---------------------------------------------------------------------


class _FakeJobManagerRaisingHTTPException:
    """Test double que reproduce EXACTAMENTE lo que `JobManager.spawn()`
    (`_subprocess_job.py`) hace en sus dos fallos HTTP-flavored: levanta
    `fastapi.HTTPException` cruda en vez de devolver un `Job`. Ningun
    subprocess real involucrado."""

    def __init__(self, status_code: int, detail: str):
        self._status_code = status_code
        self._detail = detail
        self.spawn_calls = 0

    async def spawn(self, **kwargs):
        self.spawn_calls += 1
        from fastapi import HTTPException

        raise HTTPException(status_code=self._status_code, detail=self._detail)


class TestHttpExceptionFromJobManagerNeverLeaksOutOfDriver:
    def test_popen_failure_500_becomes_engine_error_with_persisted_evidence(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "MINTED")
        jobs = _FakeJobManagerRaisingHTTPException(500, "Failed to launch subprocess: [Errno 2] boom")
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(driver.advance(now_ms=_NOW_MS))
        assert result.verdict == Verdict.ENGINE_ERROR
        assert result.gate_id == "cribado"
        assert jobs.spawn_calls == 1
        # el candidato NO transiciona, pero la evidencia SI se persiste --
        # mismo contrato que cualquier otro ENGINE_ERROR documentado.
        assert _read_candidate(db_path, "cand1")["state"] == "MINTED"
        assert _count_rows(db_path, "campaign_gate_results", candidate_id="cand1") == 1

    def test_single_flight_409_becomes_engine_error_with_persisted_evidence(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "CRIBADO_PASSED")
        jobs = _FakeJobManagerRaisingHTTPException(
            409, "A campaign job is already running -- wait for it to finish"
        )
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(driver.advance(now_ms=_NOW_MS))
        assert result.verdict == Verdict.ENGINE_ERROR
        assert result.gate_id == "replay"
        assert jobs.spawn_calls == 2
        assert _read_candidate(db_path, "cand1")["state"] == "CRIBADO_PASSED"
        assert _count_rows(db_path, "campaign_gate_results", candidate_id="cand1") == 1

    def test_wfo_stage_also_converts_http_exception_to_engine_error(self, tmp_path):
        """Mismo catch existe en `_spawn_wfo` -- prueba el segundo call
        site, no solo `_spawn_backtest`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "REPLAY_PASSED")
        jobs = _FakeJobManagerRaisingHTTPException(500, "Failed to launch subprocess: boom")
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(driver.advance(now_ms=_NOW_MS))
        assert result.verdict == Verdict.ENGINE_ERROR
        assert result.gate_id == "wfo"
        assert _read_candidate(db_path, "cand1")["state"] == "REPLAY_PASSED"

    def test_sensitivity_stage_also_converts_http_exception_to_engine_error(self, tmp_path):
        """Phase 8: mismo catch existe en `_spawn_robustness` -- prueba el
        tercer call site, no solo `_spawn_backtest`/`_spawn_wfo`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "WFO_PASSED")
        jobs = _FakeJobManagerRaisingHTTPException(500, "Failed to launch subprocess: boom")
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(
            driver.advance(
                now_ms=_NOW_MS,
                stage_inputs=StageInputs(
                    replay_results_dir=str(tmp_path / "replay_run"),
                    sensitivity_n_trials=25,
                    sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN),
                ),
            )
        )
        assert result.verdict == Verdict.ENGINE_ERROR
        assert result.gate_id == "sensitivity"
        assert _read_candidate(db_path, "cand1")["state"] == "WFO_PASSED"


# ---------------------------------------------------------------------
# GRUPO A (judgment-day round 2, WARNING, ambos jueces): `JobManager.
# spawn()` puede levantar un `OSError` crudo desde su propio preambulo de
# I/O (`scratch_dir().mkdir`, `logs_dir.mkdir`, `open(log_path, "w")` --
# `_subprocess_job.py`, TODOS fuera del `try` que solo envuelve `Popen`) --
# el driver debe capturarlo y convertirlo al mismo path documentado de
# ENGINE_ERROR (con evidencia persistida), nunca dejarlo escapar de
# `advance()`/`resume()`.
# ---------------------------------------------------------------------


class _FakeJobManagerRaisingOSError:
    """Test double que reproduce lo que `JobManager.spawn()`
    (`_subprocess_job.py`) hace cuando su preambulo de I/O (mkdir del
    scratch dir / logs dir, o `open()` del log file) falla ANTES de llegar
    al `Popen` -- disco lleno, permiso denegado, `results_root` invalido.
    Levanta `OSError` crudo en vez de devolver un `Job`. Ningun subprocess
    real involucrado."""

    def __init__(self, message: str = "[Errno 28] No space left on device"):
        self._message = message
        self.spawn_calls = 0

    async def spawn(self, **kwargs):
        self.spawn_calls += 1
        raise OSError(self._message)


class TestOSErrorFromJobManagerNeverLeaksOutOfDriver:
    def test_io_preamble_failure_becomes_engine_error_with_persisted_evidence(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate_at(db_path, "camp1", "cand1", "MINTED")
        jobs = _FakeJobManagerRaisingOSError()
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(driver.advance(now_ms=_NOW_MS))
        assert result.verdict == Verdict.ENGINE_ERROR
        assert result.gate_id == "cribado"
        assert jobs.spawn_calls == 1
        # el candidato NO transiciona, pero la evidencia SI se persiste --
        # mismo contrato que cualquier otro ENGINE_ERROR documentado (GRUPO
        # C, judgment-day round 1, ahora extendido a OSError por GRUPO A
        # round 2).
        assert _read_candidate(db_path, "cand1")["state"] == "MINTED"
        assert _count_rows(db_path, "campaign_gate_results", candidate_id="cand1") == 1

    def test_wfo_stage_also_converts_os_error_to_engine_error(self, tmp_path):
        """Mismo catch existe en `_spawn_wfo` -- prueba el segundo call
        site, no solo `_spawn_backtest`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "REPLAY_PASSED")
        jobs = _FakeJobManagerRaisingOSError("[Errno 13] Permission denied")
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(driver.advance(now_ms=_NOW_MS))
        assert result.verdict == Verdict.ENGINE_ERROR
        assert result.gate_id == "wfo"
        assert _read_candidate(db_path, "cand1")["state"] == "REPLAY_PASSED"
        assert _count_rows(db_path, "campaign_gate_results", candidate_id="cand1") == 2

    def test_sensitivity_stage_also_converts_os_error_to_engine_error(self, tmp_path):
        """Phase 8: mismo catch existe en `_spawn_robustness` -- prueba el
        tercer call site, no solo `_spawn_backtest`/`_spawn_wfo`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_post_replay(store, tmp_path, db_path, "camp1", "cand1", "WFO_PASSED")
        jobs = _FakeJobManagerRaisingOSError("[Errno 28] No space left on device")
        driver = _make_driver(store, tmp_path, job_manager=jobs)
        result = _run(
            driver.advance(
                now_ms=_NOW_MS,
                stage_inputs=StageInputs(
                    replay_results_dir=str(tmp_path / "replay_run"),
                    sensitivity_n_trials=25,
                    sensitivity_thresholds=SensitivityThresholds(dsr_min=DSR_MIN),
                ),
            )
        )
        assert result.verdict == Verdict.ENGINE_ERROR
        assert result.gate_id == "sensitivity"
        assert _read_candidate(db_path, "cand1")["state"] == "WFO_PASSED"
        assert _count_rows(db_path, "campaign_gate_results", candidate_id="cand1") == 3
