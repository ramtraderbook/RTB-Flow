"""Tests del mecanismo OOS de una sola mirada (design.md D-4;
spec `campaign-oos-onelook`): `CampaignStore.reveal_oos_window`,
`bind_oos_verdict`, `get_oos_status`, `get_in_sample_window`,
`assert_window_is_in_sample`.

Prueba EXPLICITAMENTE los escenarios "at minimum" del launch prompt:
- un segundo candidato en la MISMA campana es rehusado el look incluso si
  el primero fue rechazado;
- un retry con `ENGINE_ERROR` (verdict NULL) con el MISMO candidate_id +
  yaml_sha256 es permitido;
- un retry con un candidato DISTINTO es rehusado;
- el veredicto se bindea EXACTAMENTE una vez;
- no existe ningun camino que devuelva las fechas OOS sin revelar."""

from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from backend_nautilus.campaign.errors import (
    CampaignNotFound,
    CandidateNotFound,
    OosAlreadySpentError,
    OosNotRevealedError,
    OosRevealNotEligibleError,
    UnrecognizedVerdict,
    WindowOverlapsReservedOos,
)
from backend_nautilus.campaign.store import CampaignStore

_IS_FROM, _IS_TO = "2026-01-01", "2026-04-30"
_OOS_FROM, _OOS_TO = "2026-05-01", "2026-05-31"


def _make_store(tmp_path, name: str = "campaign.db") -> tuple[str, CampaignStore]:
    db_path = str(tmp_path / name)
    store = CampaignStore(db_path)
    store.ensure_schema()
    return db_path, store


def _seed_campaign(
    db_path: str,
    campaign_id: str,
    *,
    is_from: str = _IS_FROM,
    is_to: str = _IS_TO,
    oos_from: str = _OOS_FROM,
    oos_to: str = _OOS_TO,
) -> None:
    """`is_from`/`is_to` (Finding C, judgment day round 2 de fix --
    WARNING): overridables para que los tests de boundary puedan sembrar
    una fila DIRECTA (bypasseando `authoring`, que normalmente prohibe un
    par IS/OOS solapado) cuya ventana IS deliberadamente CONTIENE el
    boundary bajo test -- `store.assert_window_is_in_sample` es la defensa
    de segunda capa que no debe confiar en que `authoring` ya lo evito."""
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, "
        "brief_json, is_from, is_to, oos_from, oos_to) VALUES "
        "(?, 0, 'BTCUSDT', '{}', ?, ?, ?, ?)",
        (campaign_id, is_from, is_to, oos_from, oos_to),
    )
    con.commit()
    con.close()


def _seed_candidate(
    db_path: str,
    campaign_id: str,
    candidate_id: str,
    state: str = "MINTED",
    *,
    yaml_sha256: str | None = None,
) -> None:
    """`yaml_sha256` (Finding J): `reveal_oos_window` ahora exige que el
    hash declarado por el caller coincida con el `yaml_sha256` YA persistido
    del candidato -- los tests que van a llamar `reveal_oos_window` deben
    sembrar el candidato con el MISMO hash que despues declaran."""
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "yaml_sha256, created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, 0, 0)",
        (candidate_id, campaign_id, state, yaml_sha256),
    )
    con.commit()
    con.close()


def _seed_winner(tmp_path, db_path, store):
    from backend_nautilus.campaign.funnel import FunnelStore

    funnel = FunnelStore(db_path)
    funnel.open_funnel("camp1", 1)
    artifact = tmp_path / "cribado.json"
    data = b'{"total_trades":2}'
    artifact.write_bytes(data)
    store.record_gate_evidence_only(campaign_id="camp1", candidate_id="candA", gate_id="cribado",
        verdict="PASS", artifact_path=str(artifact), artifact_sha256=hashlib.sha256(data).hexdigest(),
        details_json="{}", produced_at_ms=1)
    funnel.discard("camp1", "candB", "fixture non-finalist", 1)
    funnel.freeze("camp1", 2)
    member = funnel.next_decisive("camp1")
    boundary = funnel._boundary(store._conn, "camp1", member["position"])
    marker = {"funnel_decisive": {"position": member["position"], "frozen_after_gate_id": boundary}}
    gate = store.record_gate_evidence_only(campaign_id="camp1", candidate_id="candA", gate_id="replay",
        verdict="PASS", artifact_path=None, artifact_sha256="replay-hash", details_json=json.dumps(marker), produced_at_ms=3)
    store._conn.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,gate_result_id) VALUES (?,?,?,?,?,?,?)",
        ("camp1", "candA", "CRIBADO_PASSED", "REPLAY_PASSED", 3, "test", gate))
    funnel.record_attempt("camp1", gate, 3)
    assert funnel.status("camp1")["funnel"]["winner_candidate_id"] == "candA"


def _oos_row(db_path: str, campaign_id: str) -> sqlite3.Row | None:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    row = con.execute(
        "SELECT * FROM campaign_oos_looks WHERE campaign_id = ?", (campaign_id,)
    ).fetchone()
    con.close()
    return row


# ---------------------------------------------------------------------
# get_in_sample_window -- accessor dedicado in-sample, NUNCA expone OOS.
# ---------------------------------------------------------------------


class TestGetInSampleWindow:
    def test_returns_is_window_only(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        assert store.get_in_sample_window("camp1") == (_IS_FROM, _IS_TO)

    def test_unknown_campaign_raises(self, tmp_path):
        _, store = _make_store(tmp_path)
        with pytest.raises(CampaignNotFound):
            store.get_in_sample_window("nope")


# ---------------------------------------------------------------------
# assert_window_is_in_sample -- guard estructural in-sample.
# ---------------------------------------------------------------------


class TestAssertWindowIsInSample:
    def test_window_fully_inside_is_passes(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        store.assert_window_is_in_sample(
            campaign_id="camp1", window_from="2026-01-01", window_to="2026-01-15"
        )  # no raise

    def test_window_overlapping_oos_refused(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        with pytest.raises(WindowOverlapsReservedOos):
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from="2026-04-20", window_to="2026-05-10"
            )

    def test_window_fully_inside_oos_refused(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        with pytest.raises(WindowOverlapsReservedOos):
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from="2026-05-05", window_to="2026-05-10"
            )

    def test_malformed_window_refused_fail_closed(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        with pytest.raises(WindowOverlapsReservedOos):
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from=None, window_to="2026-01-15"
            )

    def test_unknown_campaign_raises(self, tmp_path):
        _, store = _make_store(tmp_path)
        with pytest.raises(CampaignNotFound):
            store.assert_window_is_in_sample(
                campaign_id="nope", window_from="2026-01-01", window_to="2026-01-02"
            )

    # -- Finding B (CRITICAL): semantica inclusiva en los bordes exactos. --

    def test_window_to_equals_oos_from_is_overlap(self, tmp_path):
        """window_to == oos_from replaya el DIA COMPLETO reservado en ese
        extremo -- debe rehusarse (antes, la comparacion semi-abierta
        `<`/`>` dejaba pasar exactamente este caso).

        NOTA HONESTA (Finding C, judgment day round 2 de fix -- WARNING):
        con el fixture ORDINARIO (is_to=_IS_TO, oos_from=_OOS_FROM), este
        caso YA es rehusado por el guard de CONTENCION (Finding I,
        `window_to > is_to`) ANTES de que la comparacion de overlap
        (`store.py` linea ~740) se alcance siquiera -- revertir el `<=`/
        `>=` inclusivo de vuelta a `<`/`>` NO haria fallar este test. Se
        deja tal cual (documenta el fixture "tipico"); el discriminador
        REAL del predicado de overlap es `test_overlap_predicate_is_
        inclusive_at_window_to_equals_oos_from` mas abajo."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        with pytest.raises(WindowOverlapsReservedOos):
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from="2026-04-01", window_to=_OOS_FROM
            )

    def test_window_from_equals_oos_to_is_overlap(self, tmp_path):
        """window_from == oos_to, simetrico al caso de arriba.

        Misma nota honesta que el test anterior: con el fixture ordinario,
        la CONTENCION (`window_from < is_from`) ya rehusa este caso antes
        de llegar al predicado de overlap. Ver `test_overlap_predicate_is_
        inclusive_at_window_from_equals_oos_to` mas abajo para el
        discriminador real."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        with pytest.raises(WindowOverlapsReservedOos):
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from=_OOS_TO, window_to="2026-06-15"
            )

    # -- Finding C (judgment day round 2 de fix -- WARNING): los dos tests
    # de arriba NUNCA ejercitan de verdad el predicado de overlap inclusivo
    # -- la contencion (Finding I) siempre gana primero con el fixture
    # ordinario. Estos dos tests sembran una fila DIRECTA (bypasseando
    # `authoring`, el caso de defensa-en-profundidad para el que existe
    # este guard de `store.py`) cuya ventana IS CONTIENE deliberadamente el
    # boundary bajo test, para que la contencion pase y el predicado de
    # overlap sea lo que efectivamente se ejercita.

    def test_overlap_predicate_is_inclusive_at_window_to_equals_oos_from(self, tmp_path):
        """IS deliberadamente extendida hasta `is_to == oos_from` (fila
        sembrada DIRECTO, nunca aceptable via `authoring`) para que la
        contencion PASE y el predicado de overlap de `store.py` sea el que
        decide. Verificado DIFERENCIALMENTE (ver reporte del fix): revertir
        el `<=`/`>=` inclusivo a `<`/`>` hace FALLAR este test (no se
        levanta `WindowOverlapsReservedOos`); restaurado, pasa."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1", is_from="2026-01-01", is_to=_OOS_FROM)
        with pytest.raises(WindowOverlapsReservedOos):
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from="2026-04-01", window_to=_OOS_FROM
            )

    def test_overlap_predicate_is_inclusive_at_window_from_equals_oos_to(self, tmp_path):
        """Simetrico: IS deliberadamente extendida desde `is_from ==
        oos_to`. Mismo discriminador diferencial que el test anterior."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1", is_from=_OOS_TO, is_to="2026-08-31")
        with pytest.raises(WindowOverlapsReservedOos):
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from=_OOS_TO, window_to="2026-06-15"
            )

    # -- Finding C: boundary POSITIVO faltante -- window_to == is_to debe
    # ACEPTARSE (nunca rehusado por contencion NI por overlap).

    def test_window_to_equals_is_to_is_accepted(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        store.assert_window_is_in_sample(
            campaign_id="camp1", window_from="2026-04-01", window_to=_IS_TO
        )  # no raise

    # -- Finding I (WARNING): contencion dentro de IS, no solo "no en OOS". --

    def test_window_entirely_after_oos_is_refused(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        with pytest.raises(WindowOverlapsReservedOos):
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from="2026-06-01", window_to="2026-06-10"
            )

    def test_window_entirely_before_is_is_refused(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        with pytest.raises(WindowOverlapsReservedOos):
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from="2025-11-01", window_to="2025-11-10"
            )

    # -- Finding A (CRITICAL): el mensaje de excepcion NUNCA filtra las
    # fechas OOS reservadas, sin importar el motivo del refuse. --

    def test_overlap_error_message_never_contains_oos_dates(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        with pytest.raises(WindowOverlapsReservedOos) as exc_info:
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from="2026-04-20", window_to="2026-05-10"
            )
        message = str(exc_info.value)
        assert _OOS_FROM not in message
        assert _OOS_TO not in message

    def test_malformed_window_error_message_never_contains_oos_dates(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        with pytest.raises(WindowOverlapsReservedOos) as exc_info:
            store.assert_window_is_in_sample(
                campaign_id="camp1", window_from=None, window_to="2026-01-15"
            )
        message = str(exc_info.value)
        assert _OOS_FROM not in message
        assert _OOS_TO not in message


# ---------------------------------------------------------------------
# reveal_oos_window -- el UNICO accessor que devuelve las fechas.
# ---------------------------------------------------------------------


class TestRevealOosWindow:
    def test_first_reveal_returns_dates_and_records_it(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")

        dates = store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
        )
        assert dates == (_OOS_FROM, _OOS_TO)

        row = _oos_row(db_path, "camp1")
        assert row is not None
        assert row["candidate_id"] == "candA"
        assert row["yaml_sha256"] == "hashA"
        assert row["verdict"] is None

    def test_no_accessor_other_than_reveal_returns_oos_dates(self, tmp_path):
        """Enumeracion de accessors de lectura: solo `reveal_oos_window`
        devuelve `(oos_from, oos_to)` -- `get_in_sample_window` y
        `get_oos_status` NUNCA lo hacen (spec, escenario "No accessor can
        return the dates without a trace")."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA")

        assert store.get_in_sample_window("camp1") == (_IS_FROM, _IS_TO)
        assert store.get_oos_status("camp1") == (False, False)
        # Ninguno de los dos anteriores dejo rastro en campaign_oos_looks.
        assert _oos_row(db_path, "camp1") is None

    def test_second_candidate_in_same_campaign_refused(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")
        _seed_candidate(db_path, "camp1", "candB", yaml_sha256="hashB")
        _seed_winner(tmp_path, db_path, store)

        store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
        )
        before = dict(_oos_row(db_path, "camp1"))
        with pytest.raises(OosAlreadySpentError):
            store.reveal_oos_window(
                campaign_id="camp1", candidate_id="candB", yaml_sha256="hashB", ts_ms=2000
            )
        assert dict(_oos_row(db_path, "camp1")) == before
        # candB nunca recibio fechas -- la fila sigue atribuida a candA.
        row = _oos_row(db_path, "camp1")
        assert row["candidate_id"] == "candA"

    def test_rejected_first_candidate_does_not_free_budget(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")
        _seed_candidate(db_path, "camp1", "candB", yaml_sha256="hashB")
        _seed_winner(tmp_path, db_path, store)

        store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
        )
        store.bind_oos_verdict(
            campaign_id="camp1", candidate_id="candA", verdict="FAIL", gate_result_id=None
        )

        before = dict(_oos_row(db_path, "camp1"))
        with pytest.raises(OosAlreadySpentError):
            store.reveal_oos_window(
                campaign_id="camp1", candidate_id="candB", yaml_sha256="hashB", ts_ms=3000
            )
        assert dict(_oos_row(db_path, "camp1")) == before
        assert store.get_oos_status("camp1") == (True, True)

    def test_different_campaigns_have_independent_budgets(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_campaign(db_path, "camp2", oos_from="2026-06-01", oos_to="2026-06-30")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="h1")
        _seed_candidate(db_path, "camp2", "candX", yaml_sha256="h2")

        d1 = store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="h1", ts_ms=1000
        )
        d2 = store.reveal_oos_window(
            campaign_id="camp2", candidate_id="candX", yaml_sha256="h2", ts_ms=1000
        )
        assert d1 == (_OOS_FROM, _OOS_TO)
        assert d2 == ("2026-06-01", "2026-06-30")

        store.bind_oos_verdict(
            campaign_id="camp1", candidate_id="candA", verdict="FAIL", gate_result_id=None
        )
        # camp2's budget is untouched by camp1's consumption.
        assert store.get_oos_status("camp2") == (True, False)
        store.bind_oos_verdict(
            campaign_id="camp2", candidate_id="candX", verdict="PASS", gate_result_id=None
        )
        assert store.get_oos_status("camp2") == (True, True)

    def test_unknown_campaign_raises(self, tmp_path):
        _, store = _make_store(tmp_path)
        with pytest.raises(CampaignNotFound):
            store.reveal_oos_window(
                campaign_id="nope", candidate_id="candA", yaml_sha256="h", ts_ms=1000
            )

    def test_candidate_not_under_campaign_raises_candidate_not_found(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_campaign(db_path, "camp2", oos_from="2026-06-01", oos_to="2026-06-30")
        _seed_candidate(db_path, "camp2", "candX")  # belongs to camp2, not camp1

        with pytest.raises(CandidateNotFound):
            store.reveal_oos_window(
                campaign_id="camp1", candidate_id="candX", yaml_sha256="h", ts_ms=1000
            )


# ---------------------------------------------------------------------
# Finding J (WARNING): reveal_oos_window preconditions -- MINTED-o-posterior
# + hash declarado == hash minteado persistido.
# ---------------------------------------------------------------------


class TestRevealOosWindowEligibility:
    def test_pre_mint_candidate_refused(self, tmp_path):
        """Un candidato GENERATED (sin YAML congelado todavia) no puede
        quemar la unica mirada OOS de la campana."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", state="GENERATED")
        with pytest.raises(OosRevealNotEligibleError):
            store.reveal_oos_window(
                campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
            )
        # Ningun rastro quedo en campaign_oos_looks -- el refuse fue ANTES
        # de tocar la tabla.
        assert _oos_row(db_path, "camp1") is None

    def test_rejected_candidate_refused(self, tmp_path):
        """Un candidato CANDIDATE_REJECTED (terminal) tampoco puede revelar,
        sin importar si llego a mintear antes de ser rechazado."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(
            db_path, "camp1", "candA", state="CANDIDATE_REJECTED", yaml_sha256="hashA"
        )
        with pytest.raises(OosRevealNotEligibleError):
            store.reveal_oos_window(
                campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
            )
        assert _oos_row(db_path, "camp1") is None

    def test_hash_mismatch_on_first_reveal_refused(self, tmp_path):
        """El hash declarado por el caller debe coincidir con el YA
        persistido -- un primer reveal con un hash incorrecto no puede
        gastar la mirada."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")
        with pytest.raises(OosRevealNotEligibleError):
            store.reveal_oos_window(
                campaign_id="camp1", candidate_id="candA", yaml_sha256="hashB-WRONG",
                ts_ms=1000,
            )
        assert _oos_row(db_path, "camp1") is None


# ---------------------------------------------------------------------
# Finding C (CRITICAL): bind_oos_verdict solo acepta PASS/FAIL.
# ---------------------------------------------------------------------


class TestBindOosVerdictRejectsNonConsumingVerdicts:
    @pytest.mark.parametrize("bad_verdict", [None, "ENGINE_ERROR", "INCONCLUSIVE", "GARBAGE"])
    def test_refused_before_any_write_and_look_stays_retryable(self, tmp_path, bad_verdict):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")
        store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
        )

        with pytest.raises(UnrecognizedVerdict):
            store.bind_oos_verdict(
                campaign_id="camp1", candidate_id="candA", verdict=bad_verdict,
                gate_result_id=None,
            )

        # El look sigue SIN consumir -- el retry legitimo de ENGINE_ERROR
        # (mismo candidato + mismo hash) sigue siendo posible.
        assert store.get_oos_status("camp1") == (True, False)
        again = store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=2000
        )
        assert again == (_OOS_FROM, _OOS_TO)


# ---------------------------------------------------------------------
# ENGINE_ERROR retry semantics -- spec "ENGINE_ERROR Does Not Burn The
# Look -- But A Retry Is Bound To The Identical Candidate And YAML Hash".
# ---------------------------------------------------------------------


class TestEngineErrorRetry:
    def test_same_candidate_can_retry_after_engine_crash(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")

        first = store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
        )
        # Simulates ENGINE_ERROR: no bind_oos_verdict call -- verdict stays NULL.
        assert store.get_oos_status("camp1") == (True, False)

        second = store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=5000
        )
        assert second == first

    def test_different_candidate_cannot_piggyback_on_unconsumed_reveal(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")
        # Same hash cannot bypass the funnel's candidate identity guard.
        _seed_candidate(db_path, "camp1", "candB", yaml_sha256="hashA")
        _seed_winner(tmp_path, db_path, store)

        store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
        )
        # verdict still NULL (ENGINE_ERROR simulated) -- candB tries the "retry".
        before = dict(_oos_row(db_path, "camp1"))
        with pytest.raises(OosAlreadySpentError):
            store.reveal_oos_window(
                campaign_id="camp1", candidate_id="candB", yaml_sha256="hashA", ts_ms=2000
            )
        assert dict(_oos_row(db_path, "camp1")) == before
        assert store.get_oos_status("camp1") == (True, False)

    def test_same_candidate_different_hash_is_refused_defensively(self, tmp_path):
        """Un yaml_sha256 distinto para el MISMO candidato no puede ocurrir
        legitimamente post-mint (el YAML esta congelado), pero el spec
        exige rehusarlo defensivamente si alguna vez se observa. Desde
        Finding J (judgment day round de fix), la precondicion de
        `reveal_oos_window` (hash declarado == hash minteado persistido)
        atrapa este caso ANTES incluso de llegar a la logica de retry --
        `OosRevealNotEligibleError`, no `OosAlreadySpentError`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")

        store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
        )
        with pytest.raises(OosRevealNotEligibleError):
            store.reveal_oos_window(
                campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA-EDITED", ts_ms=2000
            )


# ---------------------------------------------------------------------
# bind_oos_verdict -- consume = bind one-shot.
# ---------------------------------------------------------------------


class TestBindOosVerdict:
    def test_first_bind_succeeds(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")
        store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
        )
        store.bind_oos_verdict(
            campaign_id="camp1", candidate_id="candA", verdict="PASS", gate_result_id=42
        )
        row = _oos_row(db_path, "camp1")
        assert row["verdict"] == "PASS"
        assert row["gate_result_id"] == 42

    def test_second_bind_attempt_refused_regardless_of_value(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")
        store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
        )
        store.bind_oos_verdict(
            campaign_id="camp1", candidate_id="candA", verdict="PASS", gate_result_id=1
        )
        with pytest.raises(OosAlreadySpentError):
            store.bind_oos_verdict(
                campaign_id="camp1", candidate_id="candA", verdict="FAIL", gate_result_id=2
            )
        # The FIRST verdict is untouched.
        row = _oos_row(db_path, "camp1")
        assert row["verdict"] == "PASS"
        assert row["gate_result_id"] == 1

    def test_bind_before_reveal_raises_oos_not_revealed(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        with pytest.raises(OosNotRevealedError):
            store.bind_oos_verdict(
                campaign_id="camp1", candidate_id="candA", verdict="PASS", gate_result_id=None
            )

    def test_mismatched_candidate_id_refused(self, tmp_path):
        """Finding E (judgment day round 2 de fix -- WARNING): un
        `candidate_id` distinto del que revelo la ventana NUNCA puede
        bindear el veredicto, incluso mientras `verdict` sigue `NULL`
        (retryable) -- el presupuesto pertenece a quien revelo, no a
        cualquier caller que conozca el `campaign_id`."""
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="hashA")
        _seed_candidate(db_path, "camp1", "candB", yaml_sha256="hashB")
        _seed_winner(tmp_path, db_path, store)
        store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="hashA", ts_ms=1000
        )

        before = dict(_oos_row(db_path, "camp1"))
        with pytest.raises(OosAlreadySpentError):
            store.bind_oos_verdict(
                campaign_id="camp1", candidate_id="candB", verdict="PASS", gate_result_id=1
            )
        assert dict(_oos_row(db_path, "camp1")) == before

        # El look sigue SIN consumir -- candA (el que revelo) puede seguir
        # bindeando legitimamente despues del intento rehusado de candB.
        assert store.get_oos_status("camp1") == (True, False)
        store.bind_oos_verdict(
            campaign_id="camp1", candidate_id="candA", verdict="PASS", gate_result_id=2
        )
        row = _oos_row(db_path, "camp1")
        assert row["candidate_id"] == "candA"
        assert row["verdict"] == "PASS"
        assert row["gate_result_id"] == 2


# ---------------------------------------------------------------------
# get_oos_status -- derivado de existencia+verdict, NUNCA una columna flag.
# ---------------------------------------------------------------------


class TestGetOosStatus:
    def test_no_activity_reads_as_neither_revealed_nor_consumed(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        assert store.get_oos_status("camp1") == (False, False)

    def test_revealed_not_verdicted_reads_as_revealed_only(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="h")
        store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="h", ts_ms=1000
        )
        assert store.get_oos_status("camp1") == (True, False)

    def test_verdicted_reads_as_consumed(self, tmp_path):
        db_path, store = _make_store(tmp_path)
        _seed_campaign(db_path, "camp1")
        _seed_candidate(db_path, "camp1", "candA", yaml_sha256="h")
        store.reveal_oos_window(
            campaign_id="camp1", candidate_id="candA", yaml_sha256="h", ts_ms=1000
        )
        store.bind_oos_verdict(
            campaign_id="camp1", candidate_id="candA", verdict="PASS", gate_result_id=None
        )
        assert store.get_oos_status("camp1") == (True, True)

    def test_no_boolean_state_column_exists_in_schema(self, tmp_path):
        """Estructural (spec "'OOS Closed' Is Derived From Row Existence
        And Verdict, Never Persisted As A State"): la tabla no tiene ninguna
        columna booleana/flag de "spent"/"closed"."""
        db_path, _ = _make_store(tmp_path)
        con = sqlite3.connect(db_path)
        cols = {row[1] for row in con.execute("PRAGMA table_info(campaign_oos_looks)")}
        con.close()
        assert cols == {
            "campaign_id",
            "candidate_id",
            "yaml_sha256",
            "revealed_at_ms",
            "verdict",
            "gate_result_id",
        }
