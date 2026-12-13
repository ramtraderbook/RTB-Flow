"""Tests de `backend_nautilus/campaign/gates/*` (design.md D-5; spec
`campaign-gate-contract`): mapeo artefacto->veredicto por fixture
(presente/ausente/corrupto), `ENGINE_ERROR` nunca rechaza, content-bind
contra el hash minteado, CRIBADO ignora PnL, `SensitivityThresholds`
fail-closed, `PAPER_PASSED`/`TESTNET_PASSED` se rehusan incondicionalmente.
Espejo de `test_scenarios_report_verdict.py` (matematica de veredicto por
fixture, sin subprocess)."""

from __future__ import annotations

import json
import sqlite3
import hashlib

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.errors import (
    ContentMismatchError,
    GateContractNotDefined,
    InvalidMinTradesError,
    ThresholdsNotConfigured,
    WindowOverlapsReservedOos,
)

from backend_nautilus.campaign.gates.analysis_gates import (
    DSR_MIN,
    LatencyGate,
    ScenariosGate,
    SensitivityGate,
    SensitivityThresholds,
    WfoGate,
)
from backend_nautilus.campaign.gates.backtest_gates import (
    CribadoGate,
    OosGate,
    ReplayGate,
    SmokeGate,
)
from backend_nautilus.campaign.gates.base import (
    GateContext,
    assert_content_bound,
    engine_error_result,
)
from backend_nautilus.campaign.gates.live_gates import (
    ApprovedForRealGate,
    ApprovedForPaperGate,
    PaperParityGate,
    TestnetEvidenceGate,
)
from backend_nautilus.campaign.store import CampaignStore

_IS_FROM, _IS_TO = "2026-01-01", "2026-04-30"
_OOS_FROM, _OOS_TO = "2026-05-01", "2026-05-31"
_STRATEGY = "momentum_long"
_MINTED_HASH = "deadbeef"


def _make_store(tmp_path, name: str = "campaign.db") -> tuple[str, CampaignStore]:
    db_path = str(tmp_path / name)
    store = CampaignStore(db_path)
    store.ensure_schema()
    return db_path, store


def _seed_campaign(db_path: str, campaign_id: str) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, "
        "brief_json, is_from, is_to, oos_from, oos_to) VALUES "
        "(?, 0, 'BTCUSDT', '{}', ?, ?, ?, ?)",
        (campaign_id, _IS_FROM, _IS_TO, _OOS_FROM, _OOS_TO),
    )
    con.commit()
    con.close()


def _ctx(*, results_root="results", now_ms=1735689600000, minted_yaml_sha256=None) -> GateContext:
    return GateContext(
        campaign_id="camp1",
        candidate_id="cand1",
        strategy_name=_STRATEGY,
        results_root=results_root,
        now_ms=now_ms,
        minted_yaml_sha256=minted_yaml_sha256,
    )


def _candidate_evidence(tmp_path, *, session_id="s1", heartbeat_ts=1_000, **snapshot_overrides):
    root = tmp_path / "sessions"
    path = root / session_id / "snapshot.json"
    path.parent.mkdir(parents=True)
    snapshot = {
        "status": "offline", "mode": "testnet", "campaign_id": "camp1",
        "candidate_id": "cand1", "strategy": _STRATEGY,
        "strategy_yaml_sha256": _MINTED_HASH,
        "session_id": session_id,
        "gate_status": {"enabled": True, "dry_run": False},
        "trade_history": [{"status": "CLOSED"}], "heartbeat_ts": heartbeat_ts,
        **snapshot_overrides,
    }
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    evidence = tmp_path / "candidate-evidence.json"
    evidence.write_text(json.dumps({"sessions": [{
        "session_id": session_id, "snapshot_path": f"{session_id}/snapshot.json",
        "snapshot_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "campaign_id": "camp1", "candidate_id": "cand1", "strategy": _STRATEGY,
        "strategy_yaml_sha256": _MINTED_HASH,
    }]}), encoding="utf-8")
    return evidence, root


def _write_wfo(
    path,
    *,
    strategy: str = _STRATEGY,
    date_from: str = _IS_FROM,
    date_to: str = _IS_TO,
    verdict: str = "PASS",
    folds: list | None = None,
    strategy_yaml_sha256: str | None = _MINTED_HASH,
) -> None:
    """`strategy_yaml_sha256` (Finding D) se auto-inyecta salvo que el
    caller lo pise a `None` explicitamente (tests de content-bind)."""
    payload: dict = {
        "run": {"strategy": strategy, "date_from": date_from, "date_to": date_to},
        "verdict": verdict,
        "folds": folds if folds is not None else [],
    }
    if strategy_yaml_sha256 is not None:
        payload["strategy_yaml_sha256"] = strategy_yaml_sha256
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_metrics(path, payload: dict) -> None:
    """`"strategy"` (Finding H) se auto-inyecta como `_STRATEGY` salvo que
    el caller lo pise explicitamente (tests de mismatch de identidad) --
    evita repetir el campo en CADA fixture existente."""
    payload = {"strategy": _STRATEGY, **payload}
    path.mkdir(parents=True, exist_ok=True)
    (path / "metrics.json").write_text(json.dumps(payload), encoding="utf-8")


# ---------------------------------------------------------------------
# base.py -- shared uniform shape + ENGINE_ERROR/content-bind helpers.
# ---------------------------------------------------------------------


class TestBaseHelpers:
    def test_engine_error_result_has_uniform_shape(self):
        ctx = _ctx()
        result = engine_error_result(
            gate_id="smoke", ctx=ctx, artifact_path="x.json", artifact_sha256=None,
            reason="boom",
        )
        assert result.verdict == Verdict.ENGINE_ERROR
        assert result.gate_id == "smoke"
        assert result.campaign_id == "camp1"
        assert result.candidate_id == "cand1"
        assert result.produced_at_ms == ctx.now_ms
        assert result.details["reason"] == "boom"

    def test_content_bind_missing_hash_refused(self):
        with pytest.raises(ContentMismatchError):
            assert_content_bound(
                artifact_path="x.json", stored_hash=None, expected_yaml_sha256="abc"
            )

    def test_content_bind_empty_string_hash_refused(self):
        with pytest.raises(ContentMismatchError):
            assert_content_bound(
                artifact_path="x.json", stored_hash="", expected_yaml_sha256="abc"
            )

    def test_content_bind_mismatched_hash_refused(self):
        with pytest.raises(ContentMismatchError):
            assert_content_bound(
                artifact_path="x.json", stored_hash="other", expected_yaml_sha256="abc"
            )

    def test_content_bind_matching_hash_accepted(self):
        assert_content_bound(
            artifact_path="x.json", stored_hash="abc", expected_yaml_sha256="abc"
        )  # no raise


# ---------------------------------------------------------------------
# backtest_gates.py -- SMOKE / CRIBADO / REPLAY / OOS.
# ---------------------------------------------------------------------


@pytest.mark.parametrize("gate_cls", [SmokeGate, CribadoGate])
@pytest.mark.parametrize("count", [True, False, 1.5, "1", None])
def test_activity_count_requires_integer(tmp_path, gate_cls, count):
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, "camp1")
    results = tmp_path / "metrics"
    payload = {"date_from": _IS_FROM, "date_to": _IS_TO,
               "gate_status": "passed", "validation_status": "OK",
               "result_class": "SCREENING", "strategy_yaml_sha256": _MINTED_HASH}
    if count is not None:
        payload["total_trades"] = count
    _write_metrics(results, payload)
    before_db = hashlib.sha256((tmp_path / "campaign.db").read_bytes()).hexdigest()
    before_metrics = hashlib.sha256((results / "metrics.json").read_bytes()).hexdigest()
    result = gate_cls(store).evaluate(_ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results))
    assert result.verdict == Verdict.ENGINE_ERROR
    assert result.details["reason"] == f"total_trades ausente o mal tipado: {count!r}"
    assert hashlib.sha256((tmp_path / "campaign.db").read_bytes()).hexdigest() == before_db
    assert hashlib.sha256((results / "metrics.json").read_bytes()).hexdigest() == before_metrics


class TestSmokeGate:
    def test_pass_when_loaded_and_trades_present(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_smoke_pass"
        _write_metrics(
            results_dir,
            {
                "date_from": "2026-01-01", "date_to": "2026-01-05",
                "total_trades": 3, "gate_status": "passed", "validation_status": "OK",
            },
        )
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(results_dir))
        assert result.verdict == Verdict.PASS

    def test_zero_trades_is_engine_error_not_fail(self, tmp_path):
        """Finding E (judgment day round de fix -- CRITICAL): cero trades en
        la ventana smoke es RUTINA para una estrategia conservadora, no
        evidencia de fallo -- ENGINE_ERROR (no transiciona, no consume
        presupuesto), NUNCA Verdict.FAIL (que en machine.apply_gate_result
        mapea a CANDIDATE_REJECTED, terminal). Este test antes se llamaba
        test_fail_when_zero_trades y CODIFICABA el falso negativo."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_smoke_zero"
        _write_metrics(
            results_dir,
            {
                "date_from": "2026-01-01", "date_to": "2026-01-05",
                "total_trades": 0, "gate_status": "passed", "validation_status": "OK",
            },
        )
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(results_dir))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_engine_error_when_status_fields_absent(self, tmp_path):
        """Finding E: `gate_status`/`validation_status` ausentes NO se
        asumen "cargo bien" -- fail-closed, ENGINE_ERROR."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_smoke_no_status"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-01-05", "total_trades": 3},
        )
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(results_dir))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_warning_validation_status_is_not_load_failure(self, tmp_path):
        """Finding E: `validation_status == "WARNING"` es mapeo de indicador
        aproximado (run_backtest_nautilus.py), NUNCA un fallo de carga."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_smoke_warning"
        _write_metrics(
            results_dir,
            {
                "date_from": "2026-01-01", "date_to": "2026-01-05",
                "total_trades": 2, "gate_status": "passed", "validation_status": "WARNING",
            },
        )
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(results_dir))
        assert result.verdict == Verdict.PASS

    def test_repo_wide_gate_status_failed_never_fails_the_candidate(self, tmp_path):
        """Finding B (judgment day round 2 de fix -- CRITICAL): esta era
        `test_fail_when_load_explicitly_failed`, que CODIFICABA la premisa
        falsa de que `gate_status == 'failed'` es evidencia EXPLICITA de
        que la carga del CANDIDATO fallo. `gate_status` es en realidad el
        resumen REPO-WIDE de fidelity-gates CI (`get_gate_status()` en
        `run_backtest_nautilus.py`, valores `passed`/`failed`/`untested`),
        estampado IGUAL sin importar si esta estrategia particular cargo o
        no -- `metrics.json` no trae NINGUN campo per-strategy de estado de
        carga. Con evidencia REAL de evaluacion (`total_trades >= 1`) y
        `gate_status == 'failed'` (el resumen de CI del repo, no de este
        candidato), el gate debe seguir dando `PASS` -- `gate_status` se
        registra en `details` para auditoria pero NUNCA decide el
        veredicto."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_smoke_repo_gate_failed"
        _write_metrics(
            results_dir,
            {
                "date_from": "2026-01-01", "date_to": "2026-01-05",
                "total_trades": 2, "gate_status": "failed", "validation_status": "OK",
            },
        )
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(results_dir))
        assert result.verdict == Verdict.PASS
        assert result.details["gate_status"] == "failed"

    def test_engine_error_when_strategy_mismatches(self, tmp_path):
        """Finding H (judgment day round de fix -- CRITICAL): `results_dir`
        es caller-suplied, no verificado por si solo -- un metrics.json de
        OTRA estrategia debe rehusarse via ENGINE_ERROR, nunca pasar SMOKE
        (que ademas es PRE-MINTED, sin content-bind como red de seguridad)."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_smoke_wrong_strategy"
        _write_metrics(
            results_dir,
            {
                "strategy": "some_other_strategy",
                "date_from": "2026-01-01", "date_to": "2026-01-05",
                "total_trades": 3, "gate_status": "passed", "validation_status": "OK",
            },
        )
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(results_dir))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_engine_error_when_metrics_missing(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(tmp_path / "nowhere"))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_engine_error_when_metrics_corrupt(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_smoke_corrupt"
        results_dir.mkdir()
        (results_dir / "metrics.json").write_text("{not valid json", encoding="utf-8")
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(results_dir))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_engine_error_never_transitions_never_burns_budget(self, tmp_path):
        """spec 'ENGINE_ERROR Never Rejects A Candidate Or Consumes
        Budget' -- probado a nivel gate: el veredicto es ENGINE_ERROR, no
        FAIL, y el caller (machine.apply_gate_result) es quien decide no
        transicionar en base a ESE veredicto."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(tmp_path / "nowhere"))
        assert result.verdict not in (Verdict.PASS, Verdict.FAIL)

    def test_window_overlapping_oos_refused(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_smoke_overlap"
        _write_metrics(
            results_dir,
            {"date_from": "2026-04-20", "date_to": "2026-05-10", "total_trades": 1},
        )
        gate = SmokeGate(store)
        with pytest.raises(WindowOverlapsReservedOos):
            gate.evaluate(_ctx(), results_dir=str(results_dir))

    def test_engine_error_when_window_fields_malformed_not_window_overlap(self, tmp_path):
        """Finding G (judgment day round 2 de fix -- SUGGESTION): un
        `metrics.json` con `date_from`/`date_to` ausente o `None` es un
        artefacto MALFORMADO, no evidencia de solape con la reserva OOS --
        antes, este caso escapaba `evaluate()` como `WindowOverlapsReserved
        Oos` (el guard fail-closed de `assert_window_is_in_sample` para
        fechas no-legibles), taxonomicamente enganoso. Ahora se valida la
        FORMA de la ventana ANTES de delegar al store, y un campo faltante
        se rehusa con `Verdict.ENGINE_ERROR` -- misma categoria que
        `total_trades`/`gate_status` mal tipados."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_smoke_malformed_window"
        _write_metrics(
            results_dir,
            {"date_from": None, "date_to": "2026-01-05", "total_trades": 1},
        )
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(results_dir))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_never_content_binds_before_mint(self, tmp_path):
        """SMOKE es PRE-MINTED -- ctx.minted_yaml_sha256=None -- el gate
        nunca levanta ContentMismatchError sin importar que campo trae
        metrics.json (ninguno lo trae hoy de cualquier forma)."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_smoke_no_bind"
        _write_metrics(
            results_dir,
            {
                "date_from": "2026-01-01", "date_to": "2026-01-05", "total_trades": 1,
                "gate_status": "passed", "validation_status": "OK",
            },
        )
        gate = SmokeGate(store)
        result = gate.evaluate(_ctx(minted_yaml_sha256=None), results_dir=str(results_dir))
        assert result.verdict == Verdict.PASS


class TestCribadoGate:
    def test_pass_requires_screening_and_signals(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_cribado_pass"
        _write_metrics(
            results_dir,
            {
                "date_from": "2026-01-01", "date_to": "2026-04-30",
                "result_class": "SCREENING", "total_trades": 4,
                "total_pnl": 999999.0,  # attractive-looking but MUST be ignored
                "strategy_yaml_sha256": _MINTED_HASH,
            },
        )
        gate = CribadoGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir)
        )
        assert result.verdict == Verdict.PASS

    def test_never_reads_pnl_wr_as_pass_fail_input(self, tmp_path):
        """spec, escenario 'Cribado gate never reads PnL/WR'."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_cribado_pnl"
        _write_metrics(
            results_dir,
            {
                "date_from": "2026-01-01", "date_to": "2026-04-30",
                "result_class": "SCREENING", "total_trades": 1,
                "total_pnl": 500000.0, "win_rate": 99.0,
                "strategy_yaml_sha256": _MINTED_HASH,
            },
        )
        gate = CribadoGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir)
        )
        assert "total_pnl" not in result.details
        assert "win_rate" not in result.details

    def test_fail_when_not_screening(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_cribado_notscreening"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "EXPERIMENTAL", "total_trades": 4,
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = CribadoGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir)
        )
        assert result.verdict == Verdict.FAIL

    def test_fail_when_zero_signals_even_if_screening(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_cribado_zero"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "SCREENING", "total_trades": 0,
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = CribadoGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir)
        )
        assert result.verdict == Verdict.FAIL

    def test_content_mismatch_when_minted_but_hash_is_none(self, tmp_path):
        """Finding D (judgment day round de fix -- CRITICAL): un
        `ctx.minted_yaml_sha256 is None` en un gate downstream de MINTED se
        trata IGUAL que un hash ausente en el artefacto -- NUNCA "sin
        chequeo" (antes, el `if ctx.minted_yaml_sha256 is not None:` que
        envolvia el content-bind desactivaba el chequeo ENTERO en este
        caso, dejando pasar PASS un artefacto de cualquier estrategia)."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_cribado_none_hash"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "SCREENING", "total_trades": 3},
        )
        gate = CribadoGate(store)
        with pytest.raises(ContentMismatchError):
            gate.evaluate(_ctx(minted_yaml_sha256=None), results_dir=str(results_dir))

    def test_engine_error_when_strategy_mismatches(self, tmp_path):
        """Finding H (judgment day round de fix -- CRITICAL)."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_cribado_wrong_strategy"
        _write_metrics(
            results_dir,
            {
                "strategy": "some_other_strategy",
                "date_from": "2026-01-01", "date_to": "2026-04-30",
                "result_class": "SCREENING", "total_trades": 4,
                "strategy_yaml_sha256": _MINTED_HASH,
            },
        )
        gate = CribadoGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir)
        )
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_content_mismatch_when_minted_but_artifact_has_no_hash(self, tmp_path):
        """Limitacion conocida y documentada: metrics.json HOY nunca trae
        strategy_yaml_sha256 -- downstream de MINTED, CRIBADO se rehusa."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_cribado_postmint"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "SCREENING", "total_trades": 3},
        )
        gate = CribadoGate(store)
        with pytest.raises(ContentMismatchError):
            gate.evaluate(
                _ctx(minted_yaml_sha256="deadbeef"), results_dir=str(results_dir)
            )


@pytest.mark.parametrize('changes,expected', [
    ({'gate_status': 'untested'}, Verdict.INCONCLUSIVE),
    ({'historical_feed_coverage_validation_status': 'WARNING'}, Verdict.INCONCLUSIVE),
    ({'days_missing': ['2026-01-02']}, Verdict.INCONCLUSIVE),
    ({'max_ticks': 1}, Verdict.INCONCLUSIVE),
    ({'validation_status': 'WARNING'}, Verdict.FAIL),
    ({'is_promotable': False}, Verdict.FAIL),
])
@pytest.mark.parametrize('gate_cls', [ReplayGate, OosGate])
def test_nonvalidated_cause_and_reporting(tmp_path, gate_cls, changes, expected):
    from backend_nautilus.campaign.reporting import _recompute_verdict
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, 'camp1')
    store.add_candidate(campaign_id='camp1', candidate_id='cand1', now_ms=0)
    is_oos = gate_cls is OosGate
    results = tmp_path / 'result'
    payload = {'date_from': _OOS_FROM if is_oos else _IS_FROM,
               'date_to': _OOS_TO if is_oos else _IS_TO,
               'result_class': 'EXPERIMENTAL', 'strategy_yaml_sha256': _MINTED_HASH,
               'gate_status': 'passed', 'validation_status': 'VALIDATED',
               'historical_feed_coverage_validation_status': 'VALIDATED',
               'days_missing': [], 'max_ticks': 0, 'is_promotable': True, **changes}
    _write_metrics(results, payload)
    kwargs = {'expected_oos_from': _OOS_FROM, 'expected_oos_to': _OOS_TO} if is_oos else {}
    result = gate_cls(store).evaluate(_ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results), **kwargs)
    assert result.verdict == expected
    assert result.details.get('reason')
    assert _recompute_verdict(result.gate_id, result.details, candidate_id='cand1') == expected


@pytest.mark.parametrize('gate_cls', [ReplayGate, OosGate])
@pytest.mark.parametrize('changes', [
    {'validation_status': 'WARNING'}, {'is_promotable': False},
    {'gate_status': 'failed'},
])
def test_contradictory_validated_is_inconclusive(tmp_path, gate_cls, changes):
    from backend_nautilus.campaign.reporting import _recompute_verdict
    db_path, store = _make_store(tmp_path)
    _seed_campaign(db_path, 'camp1')
    store.add_candidate(campaign_id='camp1', candidate_id='cand1', now_ms=0)
    is_oos = gate_cls is OosGate
    results = tmp_path / 'result'
    payload = {'date_from': _OOS_FROM if is_oos else _IS_FROM,
               'date_to': _OOS_TO if is_oos else _IS_TO,
               'result_class': 'VALIDATED', 'strategy_yaml_sha256': _MINTED_HASH,
               'gate_status': 'passed', 'validation_status': 'VALIDATED',
               'is_promotable': True, **changes}
    _write_metrics(results, payload)
    kwargs = {'expected_oos_from': _OOS_FROM, 'expected_oos_to': _OOS_TO} if is_oos else {}
    result = gate_cls(store).evaluate(_ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results), **kwargs)
    assert result.verdict == Verdict.INCONCLUSIVE
    assert result.details['reason'] == 'contradictory classification'
    assert _recompute_verdict(result.gate_id, result.details, candidate_id='cand1') == Verdict.INCONCLUSIVE


class TestReplayGate:
    def test_pass_requires_validated(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_pass"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "VALIDATED", "execution_mode": "nautilus_trade_fill",
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = ReplayGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir)
        )
        assert result.verdict == Verdict.PASS

    def test_fail_when_experimental(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_experimental"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "EXPERIMENTAL", "execution_mode": "nautilus_l2_fill",
             "l2_experimental_audit": {"promotion_allowed": False},
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = ReplayGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir)
        )
        assert result.verdict == Verdict.INCONCLUSIVE
        assert result.details["execution_mode"] == "nautilus_l2_fill"

    def test_engine_error_unparseable_artifact_never_pass(self, tmp_path):
        """spec, escenario 'Exit code 0 with an unparseable Replay artifact
        is ENGINE_ERROR, not PASS'."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_corrupt"
        results_dir.mkdir()
        (results_dir / "metrics.json").write_text("not json at all", encoding="utf-8")
        gate = ReplayGate(store)
        result = gate.evaluate(_ctx(), results_dir=str(results_dir))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_content_mismatch_when_minted_but_hash_is_none(self, tmp_path):
        """Finding D."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_none_hash"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "VALIDATED", "execution_mode": "nautilus_trade_fill"},
        )
        gate = ReplayGate(store)
        with pytest.raises(ContentMismatchError):
            gate.evaluate(_ctx(minted_yaml_sha256=None), results_dir=str(results_dir))

    def test_engine_error_when_strategy_mismatches(self, tmp_path):
        """Finding H."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_wrong_strategy"
        _write_metrics(
            results_dir,
            {
                "strategy": "some_other_strategy",
                "date_from": "2026-01-01", "date_to": "2026-04-30",
                "result_class": "VALIDATED", "strategy_yaml_sha256": _MINTED_HASH,
            },
        )
        gate = ReplayGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir)
        )
        assert result.verdict == Verdict.ENGINE_ERROR

    # -- Task 9.1 (`campaign-governance-layer`): `min_trades` enforcement --

    def test_min_trades_none_is_a_no_op(self, tmp_path):
        """Default behavior (no min_trades passed) is UNCHANGED."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_min_trades_noop"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "VALIDATED", "total_trades": 1,
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = ReplayGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir),
        )
        assert result.verdict == Verdict.PASS
        assert "min_trades_check" not in result.details

    def test_min_trades_satisfied_still_passes(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_min_trades_ok"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "VALIDATED", "total_trades": 10,
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = ReplayGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir),
            min_trades=5,
        )
        assert result.verdict == Verdict.PASS
        assert result.details["min_trades_check"]["below_min"] is False

    def test_min_trades_downgrades_a_would_be_pass_to_fail(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_min_trades_short"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "VALIDATED", "total_trades": 2,
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = ReplayGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir),
            min_trades=10,
        )
        assert result.verdict == Verdict.FAIL
        assert result.details["min_trades_check"] == {
            "min_trades": 10, "total_trades": 2, "below_min": True,
        }

    def test_min_trades_never_promotes_an_already_failing_result(self, tmp_path):
        """min_trades only DOWNGRADES a would-be PASS -- it never flips an
        already-failing result_class to PASS."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_min_trades_already_failing"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "EXPERIMENTAL", "total_trades": 20,
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = ReplayGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir),
            min_trades=1,
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_min_trades_configured_but_total_trades_missing_is_engine_error(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_min_trades_missing_total"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "VALIDATED", "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = ReplayGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir),
            min_trades=5,
        )
        assert result.verdict == Verdict.ENGINE_ERROR

    # -- Finding G (judgment day round 1 -- SUGGESTION): the gate must
    # validate its OWN `min_trades` kwarg, not just the artifact's
    # `total_trades` field. --

    @pytest.mark.parametrize("bad_min_trades", [True, False, -1, 0, 1.5])
    def test_min_trades_kwarg_itself_is_validated(self, tmp_path, bad_min_trades):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_replay_min_trades_bad_kwarg"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-04-30",
             "result_class": "VALIDATED", "total_trades": 10,
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = ReplayGate(store)
        with pytest.raises(InvalidMinTradesError):
            gate.evaluate(
                _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir),
                min_trades=bad_min_trades,
            )


class TestOosGate:
    def test_pass_requires_validated_over_revealed_window(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        store.add_candidate(campaign_id='camp1', candidate_id='cand1', now_ms=0)
        results_dir = tmp_path / "results_oos_pass"
        _write_metrics(
            results_dir,
            {"date_from": _OOS_FROM, "date_to": _OOS_TO, "result_class": "VALIDATED",
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = OosGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir),
            expected_oos_from=_OOS_FROM, expected_oos_to=_OOS_TO,
        )
        assert result.verdict == Verdict.PASS

    def test_engine_error_when_artifact_window_does_not_match_revealed_window(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_oos_wrong_window"
        _write_metrics(
            results_dir,
            {"date_from": "2026-01-01", "date_to": "2026-01-31", "result_class": "VALIDATED",
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = OosGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir),
            expected_oos_from=_OOS_FROM, expected_oos_to=_OOS_TO,
        )
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_fail_when_experimental_over_correct_window(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        store.add_candidate(campaign_id='camp1', candidate_id='cand1', now_ms=0)
        results_dir = tmp_path / "results_oos_fail"
        _write_metrics(
            results_dir,
            {"date_from": _OOS_FROM, "date_to": _OOS_TO, "result_class": "EXPERIMENTAL",
             "strategy_yaml_sha256": _MINTED_HASH},
        )
        gate = OosGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir),
            expected_oos_from=_OOS_FROM, expected_oos_to=_OOS_TO,
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_content_mismatch_when_minted_but_hash_is_none(self, tmp_path):
        """Finding D."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_oos_none_hash"
        _write_metrics(
            results_dir,
            {"date_from": _OOS_FROM, "date_to": _OOS_TO, "result_class": "VALIDATED"},
        )
        gate = OosGate(store)
        with pytest.raises(ContentMismatchError):
            gate.evaluate(
                _ctx(minted_yaml_sha256=None), results_dir=str(results_dir),
                expected_oos_from=_OOS_FROM, expected_oos_to=_OOS_TO,
            )

    def test_engine_error_when_strategy_mismatches(self, tmp_path):
        """Finding H."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_dir = tmp_path / "results_oos_wrong_strategy"
        _write_metrics(
            results_dir,
            {
                "strategy": "some_other_strategy",
                "date_from": _OOS_FROM, "date_to": _OOS_TO, "result_class": "VALIDATED",
                "strategy_yaml_sha256": _MINTED_HASH,
            },
        )
        gate = OosGate(store)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_dir=str(results_dir),
            expected_oos_from=_OOS_FROM, expected_oos_to=_OOS_TO,
        )
        assert result.verdict == Verdict.ENGINE_ERROR


# ---------------------------------------------------------------------
# analysis_gates.py -- WFO / SENSITIVITY / SCENARIOS / LATENCY.
# ---------------------------------------------------------------------


class TestWfoGate:
    def test_pass_verdict(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        wfo_path = tmp_path / "wfo.json"
        _write_wfo(wfo_path, verdict="PASS")
        gate = WfoGate(store, accept_warning=False)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), wfo_json_path=str(wfo_path)
        )
        assert result.verdict == Verdict.PASS

    def test_fail_verdict(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        wfo_path = tmp_path / "wfo.json"
        _write_wfo(wfo_path, verdict="FAIL")
        gate = WfoGate(store, accept_warning=False)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), wfo_json_path=str(wfo_path)
        )
        assert result.verdict == Verdict.FAIL

    def test_warning_without_opt_in_is_inconclusive(self, tmp_path):
        """spec, escenario 'WFO WARNING without opt-in is INCONCLUSIVE'."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        wfo_path = tmp_path / "wfo.json"
        _write_wfo(wfo_path, verdict="WARNING")
        gate = WfoGate(store, accept_warning=False)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), wfo_json_path=str(wfo_path)
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_warning_with_opt_in_is_pass(self, tmp_path):
        """spec, escenario 'WFO WARNING with explicit opt-in is PASS'."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        wfo_path = tmp_path / "wfo.json"
        _write_wfo(wfo_path, verdict="WARNING")
        gate = WfoGate(store, accept_warning=True)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), wfo_json_path=str(wfo_path)
        )
        assert result.verdict == Verdict.PASS
        assert result.details["accept_warning_opt_in"] is True

    def test_engine_error_when_run_strategy_mismatches(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        wfo_path = tmp_path / "wfo.json"
        _write_wfo(wfo_path, strategy="some_other_strategy", verdict="PASS")
        gate = WfoGate(store, accept_warning=False)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), wfo_json_path=str(wfo_path)
        )
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_fold_window_outside_is_refused(self, tmp_path):
        """spec, escenario 'Every WFO/robustness/scenario fold stays
        within the IS window'."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        wfo_path = tmp_path / "wfo.json"
        _write_wfo(
            wfo_path, verdict="PASS",
            folds=[{"is_window": ["2026-04-20", "2026-05-10"], "oos_window": ["2026-01-01", "2026-01-05"]}],
        )
        gate = WfoGate(store, accept_warning=False)
        with pytest.raises(WindowOverlapsReservedOos):
            gate.evaluate(_ctx(minted_yaml_sha256=_MINTED_HASH), wfo_json_path=str(wfo_path))

    def test_malformed_fold_is_engine_error_not_silently_skipped(self, tmp_path):
        """Finding D (judgment day round 2 de fix -- WARNING): un fold que
        no es un objeto se rehusa con `ENGINE_ERROR` -- antes se SALTEABA
        en silencio (`continue`), asimetrico con la convencion fail-closed
        del resto del paquete: un `wfo.json` con folds de forma invalida
        bypaseaba el guard per-fold mientras su veredicto seguia
        consumiendose."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        wfo_path = tmp_path / "wfo.json"
        _write_wfo(wfo_path, verdict="PASS", folds=["not-a-dict"])
        gate = WfoGate(store, accept_warning=False)
        result = gate.evaluate(_ctx(minted_yaml_sha256=_MINTED_HASH), wfo_json_path=str(wfo_path))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_malformed_fold_window_is_engine_error_not_silently_skipped(self, tmp_path):
        """Finding D: mismo caso, pero la ventana DENTRO de un fold valido
        no es una lista de 2 elementos (ej. 1 elemento, o un dict) -- antes
        tampoco se chequeaba (`if isinstance(window, list) and len(window)
        == 2:` sin rama `else`), dejando pasar el fold sin validar su
        ventana."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        wfo_path = tmp_path / "wfo.json"
        _write_wfo(
            wfo_path, verdict="PASS",
            folds=[{"is_window": ["2026-01-01"], "oos_window": ["2026-01-01", "2026-01-05"]}],
        )
        gate = WfoGate(store, accept_warning=False)
        result = gate.evaluate(_ctx(minted_yaml_sha256=_MINTED_HASH), wfo_json_path=str(wfo_path))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_disagreement_missing_artifact_is_engine_error(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        gate = WfoGate(store, accept_warning=False)
        result = gate.evaluate(_ctx(), wfo_json_path=str(tmp_path / "nope.json"))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_content_mismatch_when_minted_but_hash_is_none(self, tmp_path):
        """Finding D."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        wfo_path = tmp_path / "wfo.json"
        _write_wfo(wfo_path, verdict="PASS", strategy_yaml_sha256=None)
        gate = WfoGate(store, accept_warning=False)
        with pytest.raises(ContentMismatchError):
            gate.evaluate(_ctx(minted_yaml_sha256=None), wfo_json_path=str(wfo_path))

    def test_content_mismatch_when_minted_but_artifact_has_no_hash(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        wfo_path = tmp_path / "wfo.json"
        wfo_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO},
            "verdict": "PASS", "folds": [],
        }), encoding="utf-8")
        gate = WfoGate(store, accept_warning=False)
        with pytest.raises(ContentMismatchError):
            gate.evaluate(_ctx(minted_yaml_sha256="deadbeef"), wfo_json_path=str(wfo_path))


class TestSensitivityGate:
    """Phase 7 (calibracion del seam): DSR es el UNICO criterio de gating,
    alineado con `DSR_MIN` de `robustnessVerdict.ts` -- ver
    `test_campaign_sensitivity_dsr_threshold.py` para el test de drift
    dedicado. Bootstrap CI / Monte Carlo p-value / PBO son diagnosticos
    (`status="DIAGNOSTIC"`), nunca gatean.

    Finding A (judgment day round 1 de fix -- WARNING): `SensitivityGate`
    ahora toma un `CampaignStore` y valida `robustness.json["run"]` contra
    la reserva OOS -- cada fixture de abajo estampa un bloque `"run"` con
    `date_from`/`date_to` dentro de `_IS_FROM`/`_IS_TO`, y cada test que
    llega a evaluar el veredicto siembra la campana (`_seed_campaign`)."""

    @pytest.mark.parametrize("field,value", [
        ("execution_mode", "compat_fixed_slippage"),
        ("validation_status", "SCREENING"),
        ("strategy", "other-candidate"),
    ])
    def test_rejects_non_replay_or_wrong_strategy(self, tmp_path, field, value):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        run = {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO,
               "execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"}
        run[field] = value
        path = tmp_path / "robustness.json"
        path.write_text(json.dumps({"run": run, "strategy_yaml_sha256": _MINTED_HASH,
                                    "overfit_stats": {"dsr": 0.8}}), encoding="utf-8")
        result = SensitivityGate(store, SensitivityThresholds(dsr_min=0.7)).evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), robustness_json_path=str(path))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_missing_thresholds_refuses(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        gate = SensitivityGate(store, None)
        with pytest.raises(ThresholdsNotConfigured):
            gate.evaluate(_ctx(), robustness_json_path="whatever.json")

    def test_none_dsr_min_refuses(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        gate = SensitivityGate(store, SensitivityThresholds(dsr_min=None))
        with pytest.raises(ThresholdsNotConfigured):
            gate.evaluate(_ctx(), robustness_json_path="whatever.json")

    def test_fully_configured_deterministic_pass(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        robustness_path = tmp_path / "robustness.json"
        robustness_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO, "execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"},
            "bootstrap": {"pnl_ci_low": -5.0},  # diagnostic-only: negative, never gates
            "montecarlo": {"p_value": 0.9},  # diagnostic-only: high, never gates
            "overfit_stats": {"dsr": 0.7, "pbo": 0.9},  # pbo diagnostic-only, never gates
            "strategy_yaml_sha256": _MINTED_HASH,
        }), encoding="utf-8")
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        ctx = _ctx(minted_yaml_sha256=_MINTED_HASH)
        r1 = gate.evaluate(ctx, robustness_json_path=str(robustness_path))
        r2 = gate.evaluate(ctx, robustness_json_path=str(robustness_path))
        assert r1.verdict == Verdict.PASS == r2.verdict
        assert r1.details == r2.details
        assert r1.details["criteria"]["dsr"] == {
            "status": "PASS", "value": 0.7, "bound": DSR_MIN,
        }
        for diagnostic_key in ("bootstrap_pnl_ci_low", "mc_p_value", "pbo"):
            assert r1.details["criteria"][diagnostic_key]["status"] == "DIAGNOSTIC"

    def test_dsr_at_threshold_is_reject_not_pass(self, tmp_path):
        """Boundary: DSR == DSR_MIN is FAIL, not PASS -- mirrors
        `robustnessVerdict.ts::verdict()`'s `dsr > DSR_MIN` (strictly
        greater; the threshold itself falls to REJECT)."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        robustness_path = tmp_path / "robustness.json"
        robustness_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO, "execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"},
            "overfit_stats": {"dsr": DSR_MIN},
            "strategy_yaml_sha256": _MINTED_HASH,
        }), encoding="utf-8")
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), robustness_json_path=str(robustness_path)
        )
        assert result.verdict == Verdict.FAIL

    def test_diagnostics_never_dominate_verdict(self, tmp_path):
        """A FAILING-looking bootstrap/MC/PBO reading must NOT flip a
        PASSing DSR to FAIL/INCONCLUSIVE -- Phase 7's whole point."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        robustness_path = tmp_path / "robustness.json"
        robustness_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO, "execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"},
            "bootstrap": {"pnl_ci_low": -999.0},
            "montecarlo": {"p_value": 0.99},
            "overfit_stats": {"dsr": 0.9, "pbo": 1.0},
            "strategy_yaml_sha256": _MINTED_HASH,
        }), encoding="utf-8")
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), robustness_json_path=str(robustness_path)
        )
        assert result.verdict == Verdict.PASS

    def test_dsr_fail_dominates(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        robustness_path = tmp_path / "robustness.json"
        robustness_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO, "execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"},
            "bootstrap": {"pnl_ci_low": 10.0},
            "montecarlo": {"p_value": 0.01},
            "overfit_stats": {"dsr": 0.1, "pbo": 0.2},
            "strategy_yaml_sha256": _MINTED_HASH,
        }), encoding="utf-8")
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), robustness_json_path=str(robustness_path)
        )
        assert result.verdict == Verdict.FAIL

    def test_missing_dsr_is_inconclusive_not_fail(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        robustness_path = tmp_path / "robustness.json"
        robustness_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO, "execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"},
            "bootstrap": {"pnl_ci_low": 10.0},
            "montecarlo": {"p_value": 0.01},
            "overfit_stats": {"dsr": None, "pbo": None},  # e.g. n_trades < 3
            "strategy_yaml_sha256": _MINTED_HASH,
        }), encoding="utf-8")
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), robustness_json_path=str(robustness_path)
        )
        assert result.verdict == Verdict.INCONCLUSIVE
        assert result.details["criteria"]["dsr"]["status"] == "INCONCLUSIVE"

    def test_bool_dsr_is_inconclusive_not_pass(self, tmp_path):
        """Finding G (judgment day round 1 de fix -- SUGGESTION):
        `isinstance(True, (int, float))` es `True` en Python -- un `dsr`
        JSON `true` no debe gatear como `True > DSR_MIN` (`PASS`), sino
        rehusarse igual que cualquier otro valor no-numerico. Inalcanzable
        con artefactos genuinos (`OverfitStats.dsr` es `float | None`), pero
        el contrato de 'no-numerico -> INCONCLUSIVE' debe ser literal."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        robustness_path = tmp_path / "robustness.json"
        robustness_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO, "execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"},
            "overfit_stats": {"dsr": True},
            "strategy_yaml_sha256": _MINTED_HASH,
        }), encoding="utf-8")
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), robustness_json_path=str(robustness_path)
        )
        assert result.verdict == Verdict.INCONCLUSIVE
        assert result.details["criteria"]["dsr"]["status"] == "INCONCLUSIVE"

    def test_nan_dsr_is_inconclusive_not_fail(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        robustness_path = tmp_path / "robustness.json"
        robustness_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO, "execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"},
            "overfit_stats": {"dsr": float("nan")},
            "strategy_yaml_sha256": _MINTED_HASH,
        }), encoding="utf-8")
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), robustness_json_path=str(robustness_path)
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_engine_error_when_artifact_missing(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        result = gate.evaluate(_ctx(), robustness_json_path=str(tmp_path / "nope.json"))
        assert result.verdict == Verdict.ENGINE_ERROR

    def test_content_mismatch_when_minted_but_hash_is_none(self, tmp_path):
        """Finding D."""
        db_path, store = _make_store(tmp_path)
        robustness_path = tmp_path / "robustness.json"
        robustness_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO},
            "bootstrap": {"pnl_ci_low": 10.0},
            "montecarlo": {"p_value": 0.01},
            "overfit_stats": {"dsr": 0.7, "pbo": 0.2},
        }), encoding="utf-8")
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        with pytest.raises(ContentMismatchError):
            gate.evaluate(
                _ctx(minted_yaml_sha256=None), robustness_json_path=str(robustness_path)
            )

    def test_content_mismatch_when_minted_but_artifact_has_no_hash(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        robustness_path = tmp_path / "robustness.json"
        robustness_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": _IS_FROM, "date_to": _IS_TO},
            "bootstrap": {"pnl_ci_low": 10.0},
            "montecarlo": {"p_value": 0.01},
            "overfit_stats": {"dsr": 0.7, "pbo": 0.2},
        }), encoding="utf-8")
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        with pytest.raises(ContentMismatchError):
            gate.evaluate(
                _ctx(minted_yaml_sha256="deadbeef"), robustness_json_path=str(robustness_path)
            )

    def test_window_overlapping_oos_is_refused(self, tmp_path):
        """spec, escenario 'Every WFO/robustness/scenario fold stays within
        the IS window' -- la lista normativa del requerimiento ("In-Sample
        Stages Are Structurally Unable To Read The OOS Window") nombra
        explicitamente 'sensitivity' junto a smoke/Cribado/Replay/WFO/
        scenarios (corregido en judgment day round 2 de fix, Finding A: la
        version anterior de este docstring afirmaba que el spec ya habia
        sido editado cuando en realidad no lo estaba). Un `robustness.json`
        cuya ventana declarada se solapa con la reserva OOS nunca debe poder
        rendir un veredicto, sin importar que tan favorable sea el DSR."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        robustness_path = tmp_path / "robustness.json"
        robustness_path.write_text(json.dumps({
            "run": {"strategy": _STRATEGY, "date_from": "2026-04-20", "date_to": _OOS_TO, "execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"},
            "overfit_stats": {"dsr": 0.9},
            "strategy_yaml_sha256": _MINTED_HASH,
        }), encoding="utf-8")
        thresholds = SensitivityThresholds(dsr_min=DSR_MIN)
        gate = SensitivityGate(store, thresholds)
        with pytest.raises(WindowOverlapsReservedOos):
            gate.evaluate(
                _ctx(minted_yaml_sha256=_MINTED_HASH), robustness_json_path=str(robustness_path)
            )


class TestScenariosGate:
    def test_inconclusive_when_no_receipt_found(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        gate = ScenariosGate(store, accept_caution=False)
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_root=str(tmp_path / "nowhere")
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_refuses_when_minted_hash_is_none_even_with_matching_artifact_present(
        self, tmp_path
    ):
        """Finding A (judgment day round 2 de fix -- CRITICAL): la ronda 1
        quito el `if ctx.minted_yaml_sha256 is not None:` de los otros
        cinco gates downstream de MINTED pero dejo `ScenariosGate` intacto
        -- con `strategy_yaml_sha256s=None`, `check_robustness_receipt`
        desactivaba el content-bind ENTERO, asi que un `scenarios.json` que
        matcheara SOLO por `meta.strategy` (sin importar su hash) decidia
        el veredicto. Este test prueba el caso REAL que importa: con
        `ctx.minted_yaml_sha256=None` Y un artefacto PRESENTE en disco que
        matchea por nombre de estrategia (incluso con `promotion_gate=
        ROBUST`, que ANTES hubiera producido `Verdict.PASS`), el gate debe
        REHUSAR con `ContentMismatchError` -- nunca `INCONCLUSIVE` por
        ausencia de evidencia (el artefacto SI existe) ni `PASS`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_root = tmp_path / "results"
        run_dir = results_root / f"scenarios_{_STRATEGY}_20260101"
        run_dir.mkdir(parents=True)
        (run_dir / "scenarios.json").write_text(json.dumps({
            "promotion_gate": "ROBUST",
            "run": {"date_from": _IS_FROM, "date_to": _IS_TO},
            "meta": {
                "strategy": _STRATEGY,
                "strategy_yaml_sha256": "deadbeef",
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")
        gate = ScenariosGate(store, accept_caution=False)
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256=None)
        with pytest.raises(ContentMismatchError):
            gate.evaluate(ctx, results_root=str(results_root))

    def test_pass_mirrors_check_robustness_receipt(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_root = tmp_path / "results"
        run_dir = results_root / f"scenarios_{_STRATEGY}_20260101"
        run_dir.mkdir(parents=True)
        (run_dir / "scenarios.json").write_text(json.dumps({
            "promotion_gate": "ROBUST",
            "run": {"date_from": _IS_FROM, "date_to": _IS_TO},
            "meta": {
                "strategy": _STRATEGY,
                "strategy_yaml_sha256": "deadbeef",
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")
        gate = ScenariosGate(store, accept_caution=False)
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256="deadbeef")  # 2026-01-01T00:00:00Z
        result = gate.evaluate(ctx, results_root=str(results_root))
        assert result.verdict == Verdict.PASS

    def test_fail_when_fresh_receipt_rejected(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_root = tmp_path / "results"
        run_dir = results_root / f"scenarios_{_STRATEGY}_20260101"
        run_dir.mkdir(parents=True)
        (run_dir / "scenarios.json").write_text(json.dumps({
            "promotion_gate": "REJECT",
            "run": {"date_from": _IS_FROM, "date_to": _IS_TO},
            "meta": {
                "strategy": _STRATEGY,
                "strategy_yaml_sha256": "deadbeef",
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")
        gate = ScenariosGate(store, accept_caution=False)
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256="deadbeef")
        result = gate.evaluate(ctx, results_root=str(results_root))
        assert result.verdict == Verdict.FAIL

    def test_window_inside_oos_reserve_refused(self, tmp_path):
        """Finding G (judgment day round de fix -- CRITICAL): un artefacto
        de scenarios cuya ventana cae ENTERA dentro de la reserva OOS
        congelada debe rehusarse -- antes, ScenariosGate NUNCA llamaba
        `assert_window_is_in_sample`, asi que un scenarios.json corrido
        DENTRO de OOS podia igual satisfacer SCENARIOS_PASSED."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        results_root = tmp_path / "results"
        run_dir = results_root / f"scenarios_{_STRATEGY}_20260101"
        run_dir.mkdir(parents=True)
        (run_dir / "scenarios.json").write_text(json.dumps({
            "promotion_gate": "ROBUST",
            "run": {"date_from": _OOS_FROM, "date_to": _OOS_TO},
            "meta": {
                "strategy": _STRATEGY,
                "strategy_yaml_sha256": "deadbeef",
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")
        gate = ScenariosGate(store, accept_caution=False)
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256="deadbeef")
        with pytest.raises(WindowOverlapsReservedOos):
            gate.evaluate(ctx, results_root=str(results_root))


class TestLatencyGate:
    def test_inconclusive_when_no_receipt_found(self, tmp_path):
        gate = LatencyGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH), results_root=str(tmp_path / "nowhere")
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_refuses_when_minted_hash_is_none_even_with_matching_artifact_present(
        self, tmp_path
    ):
        """Finding A (judgment day round 2 de fix -- CRITICAL): espejo del
        test homonimo de `TestScenariosGate` -- `LatencyGate` tambien
        envolvia su UNICA llamada a `assert_content_bound` en `if ctx.
        minted_yaml_sha256 is not None:`, asi que un `summary.json`
        matcheado SOLO por `meta.strategy` (con `passes_latency_gate=True`,
        que ANTES hubiera producido `Verdict.PASS`) decidia el veredicto
        sin importar su hash. Con `ctx.minted_yaml_sha256=None` Y un
        artefacto PRESENTE que matchea por nombre, el gate debe REHUSAR con
        `ContentMismatchError`."""
        results_root = tmp_path / "results" / "latency_stress"
        run_dir = results_root / f"{_STRATEGY}_20260101_20260201"
        run_dir.mkdir(parents=True)
        (run_dir / "summary.json").write_text(json.dumps({
            "verdict": {"passes_latency_gate": True},
            "meta": {
                "strategy": _STRATEGY,
                "strategy_yaml_sha256": "deadbeef",
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")
        gate = LatencyGate()
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256=None)
        with pytest.raises(ContentMismatchError):
            gate.evaluate(ctx, results_root=str(results_root))

    def test_pass_when_fresh_passing_receipt_found(self, tmp_path):
        results_root = tmp_path / "results" / "latency_stress"
        run_dir = results_root / f"{_STRATEGY}_20260101_20260201"
        run_dir.mkdir(parents=True)
        (run_dir / "summary.json").write_text(json.dumps({
            "verdict": {"passes_latency_gate": True},
            "meta": {
                "strategy": _STRATEGY,
                "strategy_yaml_sha256": "deadbeef",
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")
        gate = LatencyGate()
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256="deadbeef")
        result = gate.evaluate(ctx, results_root=str(results_root))
        assert result.verdict == Verdict.PASS

    def test_fail_when_matched_receipt_does_not_pass(self, tmp_path):
        """Finding F (judgment day round 1 de fix -- CRITICAL): `FAIL` es
        legitimo SOLO para un receipt GENUINAMENTE bindeado (meta-match +
        content-bind + fresco) que aun asi no pasa `passes_latency_gate`.

        Desde Finding A (judgment day round 2 de fix -- CRITICAL), `ctx.
        minted_yaml_sha256=None` ahora rehusa el gate ENTERO ANTES de leer
        ningun receipt (ver `test_refuses_when_minted_hash_is_none_...`
        arriba) -- asi que este test, que ejercita el camino "GENUINAMENTE
        bindeado pero no pasa", necesita un hash minteado REAL y un
        receipt cuyo `meta.strategy_yaml_sha256` coincida con el."""
        results_root = tmp_path / "results" / "latency_stress"
        run_dir = results_root / f"{_STRATEGY}_20260101_20260201"
        run_dir.mkdir(parents=True)
        (run_dir / "summary.json").write_text(json.dumps({
            "verdict": {"passes_latency_gate": False},
            "meta": {
                "strategy": _STRATEGY,
                "strategy_yaml_sha256": _MINTED_HASH,
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")
        gate = LatencyGate()
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256=_MINTED_HASH)  # 2026-01-01T00:00:00Z
        result = gate.evaluate(ctx, results_root=str(results_root))
        assert result.verdict == Verdict.FAIL

    def test_expired_receipt_treated_as_no_evidence(self, tmp_path):
        """Finding F: un receipt meta-matcheado pero EXPIRADO nunca es
        evidencia de fallo -- es "no evidencia" (INCONCLUSIVE). Antes,
        `any_meta_matched` se marcaba con solo el match de nombre y este
        caso mapeaba (incorrectamente) a FAIL -- el nombre del test ya
        describia el comportamiento correcto, pero el assert codificaba el
        defecto."""
        results_root = tmp_path / "results" / "latency_stress"
        run_dir = results_root / f"{_STRATEGY}_20260101_20260201"
        run_dir.mkdir(parents=True)
        (run_dir / "summary.json").write_text(json.dumps({
            "verdict": {"passes_latency_gate": True},
            "meta": {
                "strategy": _STRATEGY,
                "strategy_yaml_sha256": "deadbeef",
                "generated_at": "2020-01-01T00:00:00Z",
            },
        }), encoding="utf-8")
        gate = LatencyGate(max_age_days=30.0)
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256="deadbeef")  # 2026-01-01
        result = gate.evaluate(ctx, results_root=str(results_root))
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_fail_when_content_bind_mismatches_never_swallows_wrong_exception(self, tmp_path):
        """Finding F: un receipt cuyo hash NO coincide con el minteado es
        "no evidencia" (INCONCLUSIVE), nunca FAIL -- y el mismatch se
        captura via `ContentMismatchError` especifico, no un `except
        Exception` desnudo."""
        results_root = tmp_path / "results" / "latency_stress"
        run_dir = results_root / f"{_STRATEGY}_20260101_20260201"
        run_dir.mkdir(parents=True)
        (run_dir / "summary.json").write_text(json.dumps({
            "verdict": {"passes_latency_gate": True},
            "meta": {
                "strategy": _STRATEGY,
                "strategy_yaml_sha256": "some-other-hash",
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")
        gate = LatencyGate()
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256="deadbeef")
        result = gate.evaluate(ctx, results_root=str(results_root))
        assert result.verdict == Verdict.INCONCLUSIVE


# ---------------------------------------------------------------------
# live_gates.py -- APPROVED_FOR_PAPER + PAPER/TESTNET seams.
# ---------------------------------------------------------------------


class TestApprovedForPaperGate:
    def test_pass_only_when_both_underlying_checks_pass(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        scenarios_root = tmp_path / "scenarios_results"
        run_dir = scenarios_root / f"scenarios_{_STRATEGY}_20260101"
        run_dir.mkdir(parents=True)
        (run_dir / "scenarios.json").write_text(json.dumps({
            "promotion_gate": "ROBUST",
            "run": {"date_from": _IS_FROM, "date_to": _IS_TO},
            "meta": {
                "strategy": _STRATEGY, "strategy_yaml_sha256": "deadbeef",
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")

        latency_root = tmp_path / "latency_results"
        lat_dir = latency_root / f"{_STRATEGY}_20260101_20260201"
        lat_dir.mkdir(parents=True)
        (lat_dir / "summary.json").write_text(json.dumps({
            "verdict": {"passes_latency_gate": True},
            "meta": {
                "strategy": _STRATEGY, "strategy_yaml_sha256": "deadbeef",
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")

        gate = ApprovedForPaperGate(
            scenarios_gate=ScenariosGate(store, accept_caution=False),
            latency_gate=LatencyGate(),
        )
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256="deadbeef")
        result = gate.evaluate(
            ctx, scenarios_results_root=str(scenarios_root), latency_results_root=str(latency_root)
        )
        assert result.verdict == Verdict.PASS

    def test_fail_dominates_when_one_side_fails(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        scenarios_root = tmp_path / "scenarios_results"
        run_dir = scenarios_root / f"scenarios_{_STRATEGY}_20260101"
        run_dir.mkdir(parents=True)
        (run_dir / "scenarios.json").write_text(json.dumps({
            "promotion_gate": "REJECT",
            "run": {"date_from": _IS_FROM, "date_to": _IS_TO},
            "meta": {
                "strategy": _STRATEGY, "strategy_yaml_sha256": "deadbeef",
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }), encoding="utf-8")

        latency_root = tmp_path / "latency_results_empty"

        gate = ApprovedForPaperGate(
            scenarios_gate=ScenariosGate(store, accept_caution=False),
            latency_gate=LatencyGate(),
        )
        ctx = _ctx(now_ms=1767225600000, minted_yaml_sha256="deadbeef")
        result = gate.evaluate(
            ctx, scenarios_results_root=str(scenarios_root), latency_results_root=str(latency_root)
        )
        assert result.verdict == Verdict.FAIL

    def test_inconclusive_when_neither_side_has_evidence(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        gate = ApprovedForPaperGate(
            scenarios_gate=ScenariosGate(store, accept_caution=False),
            latency_gate=LatencyGate(),
        )
        # Finding A (judgment day round 2 de fix): ambos sub-gates son
        # downstream de MINTED -- `_ctx()` (hash `None`) ahora rehusa
        # ANTES de escanear disco, asi que este test (que ejercita "ningun
        # lado tiene evidencia" con un hash minteado REAL) necesita
        # `minted_yaml_sha256` explicito.
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            scenarios_results_root=str(tmp_path / "nope1"),
            latency_results_root=str(tmp_path / "nope2"),
        )
        assert result.verdict == Verdict.INCONCLUSIVE


class TestTestnetSeam:
    """Testnet requires policy; valid candidate-bound sessions can pass."""

    def test_testnet_passed_refuses_without_policy(self):
        with pytest.raises(GateContractNotDefined):
            TestnetEvidenceGate().evaluate(_ctx())

    @pytest.mark.parametrize("change", [
        {"candidate_id": "other"}, {"gate_status": {"enabled": True, "dry_run": True}},
        {"status": "running"}, {"mode": "paper"}, {"trade_history": []},
    ])
    def test_candidate_evidence_invalid_or_stale_is_inconclusive(self, tmp_path, change):
        evidence, root = _candidate_evidence(tmp_path, **change)
        result = TestnetEvidenceGate(min_sessions=1, max_age_days=1).evaluate(
            _ctx(now_ms=1_000, minted_yaml_sha256=_MINTED_HASH),
            evidence_path=str(evidence), sessions_root=str(root),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_candidate_evidence_rehashes_and_accepts_exact_recent_session(self, tmp_path):
        evidence, root = _candidate_evidence(tmp_path)
        gate = TestnetEvidenceGate(min_sessions=1, max_age_days=1)
        assert gate.evaluate(_ctx(now_ms=1_000, minted_yaml_sha256=_MINTED_HASH), evidence_path=str(evidence), sessions_root=str(root)).verdict == Verdict.PASS
        (root / "s1" / "snapshot.json").write_text("{}", encoding="utf-8")
        assert gate.evaluate(_ctx(now_ms=1_000, minted_yaml_sha256=_MINTED_HASH), evidence_path=str(evidence), sessions_root=str(root)).verdict == Verdict.INCONCLUSIVE

    def test_candidate_evidence_records_policy_and_accepted_snapshot_references(self, tmp_path):
        evidence, root = _candidate_evidence(tmp_path)
        result = TestnetEvidenceGate(min_sessions=1, max_age_days=1).evaluate(
            _ctx(now_ms=1_000, minted_yaml_sha256=_MINTED_HASH),
            evidence_path=str(evidence), sessions_root=str(root),
        )
        assert result.details["policy"] == {"min_sessions": 1, "max_age_days": 1, "now_ms": 1_000}
        assert result.details["accepted_sessions"][0]["snapshot_sha256"]

    def test_duplicate_session_references_do_not_satisfy_minimum(self, tmp_path):
        evidence, root = _candidate_evidence(tmp_path)
        payload = json.loads(evidence.read_text(encoding="utf-8"))
        payload["sessions"].append(dict(payload["sessions"][0]))
        evidence.write_text(json.dumps(payload), encoding="utf-8")
        result = TestnetEvidenceGate(min_sessions=2, max_age_days=1).evaluate(
            _ctx(now_ms=1_000, minted_yaml_sha256=_MINTED_HASH),
            evidence_path=str(evidence), sessions_root=str(root),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_snapshot_session_id_and_identity_must_be_distinct(self, tmp_path):
        evidence, root = _candidate_evidence(tmp_path)
        snapshot = root / "s1" / "snapshot.json"
        payload = json.loads(snapshot.read_text(encoding="utf-8"))
        payload["session_id"] = "other"
        snapshot.write_text(json.dumps(payload), encoding="utf-8")
        refs = json.loads(evidence.read_text(encoding="utf-8"))
        refs["sessions"][0]["snapshot_sha256"] = hashlib.sha256(snapshot.read_bytes()).hexdigest()
        evidence.write_text(json.dumps(refs), encoding="utf-8")
        ctx = _ctx(now_ms=1_000, minted_yaml_sha256=_MINTED_HASH)
        assert TestnetEvidenceGate(min_sessions=1, max_age_days=1).evaluate(
            ctx, evidence_path=str(evidence), sessions_root=str(root)).verdict == Verdict.INCONCLUSIVE
        evidence, root = _candidate_evidence(tmp_path, session_id="s2")
        payload = json.loads(evidence.read_text(encoding="utf-8"))
        payload["sessions"].append(dict(payload["sessions"][0], session_id="alias"))
        evidence.write_text(json.dumps(payload), encoding="utf-8")
        assert TestnetEvidenceGate(min_sessions=2, max_age_days=1).evaluate(
            ctx, evidence_path=str(evidence), sessions_root=str(root)).verdict == Verdict.INCONCLUSIVE

    @pytest.mark.parametrize("kwargs", [
        {"min_sessions": 0, "max_age_days": 1}, {"min_sessions": 1, "max_age_days": -1},
    ])
    def test_invalid_policy_is_rejected(self, kwargs):
        with pytest.raises(ValueError):
            TestnetEvidenceGate(**kwargs)


def test_approved_for_real_requires_exact_passing_evidence_links():
    gate = ApprovedForRealGate()
    result = gate.evaluate(_ctx(minted_yaml_sha256=_MINTED_HASH), evidence_links={
        "replay": {"id": 1, "sha256": "a", "verdict": "PASS"},
        "paper": {"id": 2, "sha256": "b", "verdict": "PASS"},
        "testnet": {"id": 3, "sha256": "c", "verdict": "PASS"},
    })
    assert result.verdict == Verdict.PASS
    assert result.details["evidence_links"]["testnet"]["id"] == 3


def test_approved_for_real_has_no_execution_dependency(monkeypatch):
    import builtins

    original_import = builtins.__import__
    def refusing_execution_import(name, *args, **kwargs):
        if "execution_gate" in name or "run_live_nautilus" in name:
            raise AssertionError("approval gate must not import execution")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", refusing_execution_import)
    result = ApprovedForRealGate().evaluate(_ctx(), evidence_links={
        "replay": {"id": 1, "sha256": "a", "verdict": "PASS"},
        "paper": {"id": 2, "sha256": "b", "verdict": "PASS"},
        "testnet": {"id": 3, "sha256": "c", "verdict": "PASS"},
    })
    assert result.verdict == Verdict.PASS


# ---------------------------------------------------------------------
# live_gates.py -- PaperParityGate (Task 9.2, `campaign-governance-layer`).
# ---------------------------------------------------------------------

_BAR_MS = 300_000  # 5m bar, same constant as backend_nautilus/tests/test_paper_parity.py


def _write_replay(results_dir, *, trades: list[dict], strategy_yaml_sha256=_MINTED_HASH,
                   strategy: str = _STRATEGY, total_trades: int | None = None,
                   result_class: str = "VALIDATED",
                   date_from: str = "1970-01-01", date_to: str = "1970-02-01") -> None:
    """Writes metrics.json + trades.json into `results_dir`, mirroring
    `scripts/run_backtest_nautilus.py::_save_outputs` (metrics.json carries
    strategy/strategy_yaml_sha256/total_trades/date_from/date_to;
    trades.json's root is the trade LIST itself).

    `date_from`/`date_to` (Finding D, judgment day round 1) default to a
    wide window (1970-01-01..1970-02-01) that comfortably covers every
    `entry_time` constant used across this test class (all on the order of
    ~1e9 ms, i.e. mid-January 1970) -- callers testing the window-binding
    check itself override these explicitly."""
    results_dir.mkdir(parents=True, exist_ok=True)
    metrics = {
        "strategy": strategy,
        "result_class": result_class,
        "total_trades": total_trades if total_trades is not None else len(trades),
        "date_from": date_from,
        "date_to": date_to,
    }
    if strategy_yaml_sha256 is not None:
        metrics["strategy_yaml_sha256"] = strategy_yaml_sha256
    (results_dir / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    (results_dir / "trades.json").write_text(json.dumps(trades), encoding="utf-8")


def _write_snapshot(path, *, trades: list[dict], strategy: str = _STRATEGY,
                     status: str = "offline", **overrides) -> None:
    """Writes a `snapshot.json` fixture -- same shape `_PublisherThread.
    _build_snapshot` (`scripts/run_live_nautilus.py`) writes: `status` +
    `strategy` + `trade_history` (list of per-trade dicts with direction/
    exit_reason/entry_time/status). `status="offline"` by default (Finding
    B-d, judgment day round 1) -- only the FINAL snapshot write sets that;
    callers testing the mid-session-capture refusal override it."""
    path.write_text(
        json.dumps({"status": status, "campaign_id": "camp1", "candidate_id": "cand1",
                    "strategy": strategy, "strategy_yaml_sha256": _MINTED_HASH,
                    "trade_history": trades, **overrides}),
        encoding="utf-8",
    )


def _trade(direction: str, exit_reason: str, entry_time: int, *, status: str = "CLOSED") -> dict:
    """`status="CLOSED"` by default (Finding B-a/b, judgment day round 1) --
    `PaperParityGate` filters the live side to `status == "CLOSED"` trades
    before comparing; callers testing the OPEN/ABANDONED_ON_RESTART
    exclusion override it explicitly."""
    return {
        "direction": direction, "exit_reason": exit_reason, "entry_time": entry_time,
        "status": status,
    }


class TestPaperParityGate:
    """Task 9.2: `PAPER_PASSED` structural parity, per
    `docs/STRATEGY_PROMOTION_WORKFLOW.md` § "Replay the capture (paper/
    replay parity gate)" and CI-covered by `test_paper_parity.py` -- both
    import `bar_index`/`BAR_WINDOW_TOLERANCE` from the PRODUCTION module
    `campaign/gates/bar_window.py` (judgment day round 1, GRUPO A fix)."""

    def test_pass_when_structurally_identical(self, tmp_path):
        live_trades = [
            _trade("LONG", "take_profit_1", 1_000_000_000),
            _trade("SHORT", "stop_loss", 1_050_000_000),
        ]
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=live_trades)
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=live_trades)

        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.PASS
        assert result.details["trade_count"] == 2
        assert result.details["live_content_bound"] is False
        assert set(result.details["artifact_refs"]) == {"metrics", "trades", "snapshot"}

    def test_snapshot_provenance_must_match_context(self, tmp_path):
        trades = [_trade("LONG", "take_profit_1", 1_000_000_000)]
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=trades)
        snapshot_path = tmp_path / "snapshot.json"
        ctx = _ctx(minted_yaml_sha256=_MINTED_HASH)
        for field in ("campaign_id", "candidate_id", "strategy", "strategy_yaml_sha256"):
            _write_snapshot(snapshot_path, trades=trades, **{field: "other"})
            assert PaperParityGate().evaluate(
                ctx, session_snapshot_path=str(snapshot_path), replay_results_dir=str(replay_dir),
            ).verdict == Verdict.INCONCLUSIVE

    def test_pass_within_one_bar_tolerance(self, tmp_path):
        live_trades = [_trade("LONG", "take_profit_1", 1_000_000_000)]
        replay_trades = [_trade("LONG", "take_profit_1", 1_000_000_000 + _BAR_MS)]
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=replay_trades)
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=live_trades)

        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.PASS

    def test_fail_on_trade_count_mismatch(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(
            snapshot_path,
            trades=[
                _trade("LONG", "take_profit_1", 1_000_000_000),
                _trade("SHORT", "stop_loss", 1_050_000_000),
            ],
        )

        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.FAIL
        assert result.details["reason"] == "trade_count_mismatch"

    def test_fail_on_direction_flip(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("SHORT", "take_profit_1", 1_000_000_000)])

        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.FAIL
        assert result.details["comparisons"][0]["matched"] is False

    def test_fail_on_exit_reason_difference(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("LONG", "stop_loss", 1_000_000_000)])

        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.FAIL

    def test_fail_on_two_bar_shift(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(
            replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000 + 2 * _BAR_MS)]
        )
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])

        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.FAIL

    def test_never_compares_pnl_or_tick_timestamps(self, tmp_path):
        """`details["comparisons"]` entries must never carry pnl/tick-
        timestamp fields (doc: "WS jitter is non-deterministic" --
        comparing them would manufacture false divergences). Checks the
        per-comparison keys directly, NOT a blunt substring search over the
        whole serialized payload -- `session_snapshot_path` legitimately
        contains the pytest tmp_path, which can itself contain arbitrary
        substrings depending on the test name."""
        trades = [_trade("LONG", "take_profit_1", 1_000_000_000)]
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=trades)
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=trades)

        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        for comparison in result.details["comparisons"]:
            keys = set(comparison.keys())
            assert not any("pnl" in k.lower() for k in keys)
            assert not any("timestamp" in k.lower() for k in keys)

    def test_inconclusive_when_replay_metrics_missing(self, tmp_path):
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[])
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(tmp_path / "nope"),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_inconclusive_when_session_snapshot_missing(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(tmp_path / "nope.json"),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_inconclusive_when_session_trade_history_missing(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        snapshot_path = tmp_path / "snapshot.json"
        snapshot_path.write_text(json.dumps({"strategy": _STRATEGY}), encoding="utf-8")

        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_inconclusive_when_session_strategy_mismatches(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(
            snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)],
            strategy="other_strategy",
        )
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_inconclusive_when_replay_strategy_mismatches(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(
            replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)],
            strategy="other_strategy",
        )
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_inconclusive_when_replay_trades_json_missing(self, tmp_path):
        replay_dir = tmp_path / "replay"
        replay_dir.mkdir(parents=True)
        (replay_dir / "metrics.json").write_text(
            json.dumps({
                "strategy": _STRATEGY, "result_class": "VALIDATED",
                "total_trades": 1, "strategy_yaml_sha256": _MINTED_HASH,
            }),
            encoding="utf-8",
        )
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_inconclusive_on_malformed_trade_entry(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[{"direction": "LONG"}])  # missing exit_reason/entry_time
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_content_mismatch_raises_never_a_verdict(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(
            replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)],
            strategy_yaml_sha256="some_other_hash",
        )
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        gate = PaperParityGate()
        with pytest.raises(ContentMismatchError):
            gate.evaluate(
                _ctx(minted_yaml_sha256=_MINTED_HASH),
                session_snapshot_path=str(snapshot_path),
                replay_results_dir=str(replay_dir),
            )

    def test_content_mismatch_when_replay_omits_hash(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(
            replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)],
            strategy_yaml_sha256=None,
        )
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        gate = PaperParityGate()
        with pytest.raises(ContentMismatchError):
            gate.evaluate(
                _ctx(minted_yaml_sha256=_MINTED_HASH),
                session_snapshot_path=str(snapshot_path),
                replay_results_dir=str(replay_dir),
            )

    # -- Finding B (judge A -- CRITICAL): routine live-side conditions must
    # never terminally FAIL a structurally-perfect session. --

    def test_pass_when_live_session_still_holds_a_position(self, tmp_path):
        """(a) Live never synthesizes an END_OF_DATA close -- the trailing
        OPEN row must be excluded from the comparison, not counted against
        it."""
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(
            snapshot_path,
            trades=[
                _trade("LONG", "take_profit_1", 1_000_000_000),
                _trade("SHORT", "", 1_050_000_000, status="OPEN"),
            ],
        )
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.PASS
        assert result.details["trade_count"] == 1

    def test_pass_when_live_has_abandoned_on_restart_row(self, tmp_path):
        """(b) ABANDONED_ON_RESTART rows are excluded from promotion
        statistics (docs/STRATEGY_PROMOTION_WORKFLOW.md) -- they can never
        appear in a continuous replay, so they must not count against
        parity."""
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(
            snapshot_path,
            trades=[
                _trade("LONG", "take_profit_1", 1_000_000_000),
                _trade("SHORT", "", 1_050_000_000, status="ABANDONED_ON_RESTART"),
            ],
        )
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.PASS
        assert result.details["trade_count"] == 1

    def test_inconclusive_when_live_trade_history_is_cap_truncated(self, tmp_path):
        """(c) `trade_history` capped at `_LIVE_TRADE_HISTORY_CAP` (2000,
        mirror of `_PublisherThread._MAX_TRADE_HISTORY`) cannot prove no
        earlier trades were dropped -- INCONCLUSIVE, never compared."""
        from backend_nautilus.campaign.gates.live_gates import _LIVE_TRADE_HISTORY_CAP

        live_trades = [
            _trade("LONG", "take_profit_1", 1_000_000_000 + i * 1000)
            for i in range(_LIVE_TRADE_HISTORY_CAP)
        ]
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=live_trades)
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=live_trades)

        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_inconclusive_when_live_session_still_running(self, tmp_path):
        """(d) A snapshot whose `status` is not `"offline"` is a
        mid-session capture, never comparable to a full-window replay."""
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(
            snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)],
            status="running",
        )
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    # -- Finding C (BOTH judges -- CRITICAL): zero trades on both sides is
    # never proof of parity. --

    def test_inconclusive_when_zero_trades_on_both_sides(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[])
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[])
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    # -- Finding D (judge A -- CRITICAL): the replay's window must bind to
    # the live session's traded dates. --

    def test_inconclusive_when_replay_window_does_not_cover_live_trades(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(
            replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)],
            date_from="2099-01-01", date_to="2099-01-02",
        )
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    def test_inconclusive_when_replay_date_window_malformed(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(
            replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)],
            date_from="not-a-date", date_to="1970-02-01",
        )
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    # -- Finding E (judge B -- WARNING): a compat/baseline replay is never
    # accepted as paper evidence. --

    def test_inconclusive_when_replay_is_compat_lane(self, tmp_path):
        replay_dir = tmp_path / "replay"
        _write_replay(
            replay_dir, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)],
            result_class="COMPAT",
        )
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[_trade("LONG", "take_profit_1", 1_000_000_000)])
        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.INCONCLUSIVE

    # -- Finding I (judge A -- SUGGESTION): the PnL/timestamp non-comparison
    # claim must be proven by DIVERGENT values still passing, not just by
    # inspecting the comparison dict's keys. --

    def test_pass_despite_divergent_pnl_and_tick_timestamps(self, tmp_path):
        """Structurally identical trades (direction/exit_reason/bar-window)
        with genuinely DIFFERENT pnl_net/exit_time/entry_price on each side
        must still PASS -- proving PnL/tick-timestamps are not silently
        part of the comparison (doc: "WS jitter is non-deterministic")."""
        replay_trade = {
            "direction": "LONG", "exit_reason": "take_profit_1", "entry_time": 1_000_000_000,
            "pnl_net": 42.5, "exit_time": 1_100_000_000, "entry_price": 50_000.0,
        }
        live_trade = {
            "direction": "LONG", "exit_reason": "take_profit_1", "entry_time": 1_000_000_000,
            "status": "CLOSED",
            "pnl_net": -13.7, "exit_time": 1_250_000_000, "entry_price": 51_234.56,
        }
        replay_dir = tmp_path / "replay"
        _write_replay(replay_dir, trades=[replay_trade])
        snapshot_path = tmp_path / "snapshot.json"
        _write_snapshot(snapshot_path, trades=[live_trade])

        gate = PaperParityGate()
        result = gate.evaluate(
            _ctx(minted_yaml_sha256=_MINTED_HASH),
            session_snapshot_path=str(snapshot_path),
            replay_results_dir=str(replay_dir),
        )
        assert result.verdict == Verdict.PASS
        for comparison in result.details["comparisons"]:
            keys = set(comparison.keys())
            assert not any("pnl" in k.lower() for k in keys)
            assert not any("timestamp" in k.lower() for k in keys)
