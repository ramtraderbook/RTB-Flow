"""Tests de `backend_nautilus/campaign/authoring.py` (design.md D-7; spec
`strategy-authoring-frontend`): `StrategyBrief` fail-closed, `create_campaign`
+ echo de ventanas, checkpoint `approve_parameters` -> `machine.mint()`, el
seam de inversion de dependencias de `StaticValidationGate`, y el contrato
NUEVO `acceptance_examples.json` + `SemanticVerificationGate`."""

from __future__ import annotations

import json
import sqlite3

import pytest

from backend_nautilus.campaign import authoring, machine
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.errors import (
    AcceptanceExamplesContentMismatch,
    AcceptanceExamplesInvalid,
    AcceptanceExamplesNotFound,
    ApprovalNotAllowedInState,
    ApprovedParametersStale,
    CampaignNotFound,
    CandidateNotFound,
    InvalidApprovedParametersError,
    InvalidBriefSectionTypeError,
    InvalidMinTradesError,
    InvalidWindowsError,
    MissingBriefSectionError,
    OwnerApprovalMissing,
    ReproductionOutcomeMismatch,
    UnsupportedDirectionsError,
    UnsupportedSymbolError,
)
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore

# ---------------------------------------------------------------------
# Fixtures / helpers locales (mismo patron que test_campaign_machine_guards.py)
# ---------------------------------------------------------------------


def _make_store(tmp_path, name: str) -> tuple[str, CampaignStore]:
    db_path = str(tmp_path / name)
    store = CampaignStore(db_path)
    store.ensure_schema()
    return db_path, store


def _count_rows(db_path: str, table: str) -> int:
    con = sqlite3.connect(db_path)
    count = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    con.close()
    return count


def _read_campaign_row(db_path: str, campaign_id: str) -> sqlite3.Row:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    row = con.execute(
        "SELECT * FROM campaigns WHERE campaign_id = ?", (campaign_id,)
    ).fetchone()
    con.close()
    return row


def _read_candidate_row(db_path: str, candidate_id: str) -> sqlite3.Row:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    row = con.execute(
        "SELECT * FROM campaign_candidates WHERE candidate_id = ?", (candidate_id,)
    ).fetchone()
    con.close()
    return row


def _seed_candidate_at(
    db_path: str,
    campaign_id: str,
    candidate_id: str,
    state: str,
    *,
    owner_approval_ts_ms: int | None = None,
    approved_params_sha256: str | None = None,
) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, "
        "is_from, is_to, oos_from, oos_to) VALUES (?, 0, 'BTCUSDT', '{}', "
        "'2026-01-01', '2026-04-30', '2026-05-01', '2026-05-31')",
        (campaign_id,),
    )
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "owner_approval_ts_ms, approved_params_sha256, created_at_ms, "
        "updated_at_ms) VALUES (?, ?, ?, ?, ?, 0, 0)",
        (candidate_id, campaign_id, state, owner_approval_ts_ms, approved_params_sha256),
    )
    con.commit()
    con.close()


def _valid_brief(**overrides) -> authoring.StrategyBrief:
    fields = dict(
        symbol="BTCUSDT",
        timeframe="5m",
        directions="both",
        reference_capital=1000.0,
        sizing={"mode": "convergence_pct", "base_pct": 1.0, "per_extra_optional": 0.25, "max_pct": 2.5},
        execution={"evaluation_moment": "closed_bar", "max_simultaneous_positions": 1},
        is_from="2026-01-01",
        is_to="2026-04-30",
        oos_from="2026-05-01",
        oos_to="2026-05-31",
        parameters={},
        logic="Entrar en LONG cuando delta_5m > 0 y absorption_buy_cluster activo.",
    )
    fields.update(overrides)
    return authoring.StrategyBrief(**fields)


# ---------------------------------------------------------------------
# StrategyBrief.validate() -- fail-closed
# ---------------------------------------------------------------------


def test_unsupported_symbol_refuses_fail_closed():
    brief = _valid_brief(symbol="EURUSD")
    with pytest.raises(UnsupportedSymbolError):
        brief.validate()


def test_missing_section_refuses_with_taxonomy_error():
    brief = _valid_brief(logic=None)
    with pytest.raises(MissingBriefSectionError):
        brief.validate()


def test_empty_parameters_section_is_a_valid_explicit_value():
    brief = _valid_brief(parameters={})
    brief.validate()  # no debe lanzar -- (7) vacio explicito es valido


def test_overlapping_windows_refuse():
    brief = _valid_brief(oos_from="2026-04-15", oos_to="2026-05-31")  # solapa IS
    with pytest.raises(InvalidWindowsError):
        brief.validate()


def test_oos_preceding_is_refuses():
    brief = _valid_brief(
        is_from="2026-05-01", is_to="2026-05-31",
        oos_from="2026-01-01", oos_to="2026-04-30",
    )
    with pytest.raises(InvalidWindowsError):
        brief.validate()


def test_inverted_in_sample_window_refuses():
    brief = _valid_brief(is_from="2026-04-30", is_to="2026-01-01")
    with pytest.raises(InvalidWindowsError):
        brief.validate()


def test_malformed_date_format_refuses():
    brief = _valid_brief(is_from="2026/01/01")
    with pytest.raises(InvalidWindowsError):
        brief.validate()


def test_supported_symbol_creates_no_error():
    _valid_brief(symbol="BTCUSDT").validate()


# ---------------------------------------------------------------------
# Finding E (WARNING, judgment day round 1): `_DATE_RE` antes solo validaba
# FORMATO -- fechas no-calendario (`2026-04-31`, `2026-13-01`, `2026-00-00`)
# pasaban y se congelaban en la fila de la campana.
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_date",
    ["2026-04-31", "2026-13-01", "2026-00-00", "2025-02-29", "1900-02-29"],
)
def test_non_calendar_date_refuses(bad_date):
    brief = _valid_brief(is_from=bad_date)
    with pytest.raises(InvalidWindowsError):
        brief.validate()


def test_leap_year_february_29_is_valid():
    brief = _valid_brief(is_from="2024-02-29", is_to="2024-03-01")
    brief.validate()  # 2024 SI es bisiesto -- no debe lanzar


# ---------------------------------------------------------------------
# Finding E (WARNING, judgment day round 2 -- test coverage): la regla de
# siglo (`% 100` / `% 400`) de `_is_leap_year` estaba implementada
# correctamente pero SIN test que la ejercitara -- solo 2024 (regla simple
# `% 4`) y 2025-02-29 (no bisiesto simple) tenian cobertura. Un regresion
# que rompiera o invirtiera la rama `% 100`/`% 400` no se hubiera detectado.
# ---------------------------------------------------------------------


def test_century_year_not_divisible_by_400_is_not_leap():
    """1900 es divisible por 100 pero NO por 400 -- NO es bisiesto pese a
    ser divisible por 4 (regla de siglo). Ya cubierto arriba en el
    parametrize de `test_non_calendar_date_refuses`; este test lo deja
    explicito e independiente para que un cambio futuro en ese parametrize
    no le quite cobertura en silencio a la regla de siglo."""
    brief = _valid_brief(is_from="1900-02-29")
    with pytest.raises(InvalidWindowsError):
        brief.validate()


def test_century_year_divisible_by_400_is_leap():
    """2000 es divisible por 100 Y por 400 -- SI es bisiesto (regla de
    siglo, caso que la revierte)."""
    brief = _valid_brief(is_from="2000-02-29", is_to="2000-03-01")
    brief.validate()  # 2000 SI es bisiesto -- no debe lanzar


# ---------------------------------------------------------------------
# Task 9.1 (`campaign-governance-layer`): `StrategyBrief.min_trades` --
# fail-closed when declared, valid omission when absent, persisted verbatim.
# ---------------------------------------------------------------------


def test_min_trades_defaults_to_none_and_is_a_valid_omission():
    brief = _valid_brief()
    assert brief.min_trades is None
    brief.validate()  # no debe lanzar -- omitir min_trades es valido


def test_min_trades_positive_int_is_valid():
    brief = _valid_brief(min_trades=30)
    brief.validate()  # no debe lanzar


@pytest.mark.parametrize("bad_min_trades", [0, -5, 3.5, "30", True, False])
def test_min_trades_non_positive_int_refuses(bad_min_trades):
    brief = _valid_brief(min_trades=bad_min_trades)
    with pytest.raises(InvalidMinTradesError):
        brief.validate()


def test_min_trades_is_persisted_verbatim_in_brief_json(tmp_path):
    db_path, store = _make_store(tmp_path, "campaign.db")
    brief = _valid_brief(min_trades=25)
    authoring.create_campaign(
        store, brief, campaign_id="camp_min_trades", candidate_id="cand_min_trades", ts_ms=1000,
    )
    row = _read_campaign_row(db_path, "camp_min_trades")
    persisted_brief = json.loads(row["brief_json"])
    assert persisted_brief["min_trades"] == 25


def test_min_trades_absent_persists_as_null(tmp_path):
    db_path, store = _make_store(tmp_path, "campaign.db")
    brief = _valid_brief()
    authoring.create_campaign(
        store, brief, campaign_id="camp_no_min_trades", candidate_id="cand_no_min_trades",
        ts_ms=1000,
    )
    row = _read_campaign_row(db_path, "camp_no_min_trades")
    persisted_brief = json.loads(row["brief_json"])
    assert persisted_brief["min_trades"] is None


# ---------------------------------------------------------------------
# Finding G (WARNING, judgment day round 1): `validate()` debe type-checkear
# las secciones, no solo verificar `is None`/membresia de frozenset.
# ---------------------------------------------------------------------


def test_wrongly_typed_sizing_raises_taxonomy_error_not_raw_typeerror():
    brief = _valid_brief(sizing=[1, 2, 3])
    with pytest.raises(InvalidBriefSectionTypeError):
        brief.validate()


def test_wrongly_typed_execution_raises_taxonomy_error():
    brief = _valid_brief(execution="not a mapping")
    with pytest.raises(InvalidBriefSectionTypeError):
        brief.validate()


def test_wrongly_typed_parameters_raises_taxonomy_error():
    brief = _valid_brief(parameters=["a", "b"])
    with pytest.raises(InvalidBriefSectionTypeError):
        brief.validate()


def test_non_json_serializable_parameters_value_raises_taxonomy_error():
    """Finding H (SUGGESTION, judgment day round 2): un `parameters` que
    pasa `isinstance(Mapping)` pero contiene un valor no JSON-serializable
    (un `set`) antes crasheaba con un `TypeError` crudo de stdlib en
    `json.dumps` (via `to_json()`/`create_campaign()`), nunca en
    `validate()`."""
    brief = _valid_brief(parameters={"a": {1, 2}})
    with pytest.raises(InvalidBriefSectionTypeError):
        brief.validate()


def test_non_string_keys_parameters_raises_taxonomy_error():
    """Mismo Finding H: claves no-str mezcladas con otras claves rompen
    `json.dumps(..., sort_keys=True)` (comparacion `int` vs `str`)."""
    brief = _valid_brief(parameters={1: "x", "y": 2})
    with pytest.raises(InvalidBriefSectionTypeError):
        brief.validate()


def test_unhashable_symbol_raises_taxonomy_error_not_raw_typeerror():
    """Antes del fix, `self.symbol not in SUPPORTED_SYMBOLS` con un `symbol`
    no hasheable (ej. una lista) crasheaba con un `TypeError` crudo de
    stdlib en vez de `UnsupportedSymbolError`."""
    brief = _valid_brief(symbol=["BTCUSDT"])
    with pytest.raises(UnsupportedSymbolError):
        brief.validate()


def test_invalid_directions_value_refuses():
    brief = _valid_brief(directions="sideways")
    with pytest.raises(UnsupportedDirectionsError):
        brief.validate()


def test_wrongly_typed_directions_refuses():
    brief = _valid_brief(directions=123)
    with pytest.raises(UnsupportedDirectionsError):
        brief.validate()


@pytest.mark.parametrize("valid_direction", ["long", "short", "both"])
def test_valid_directions_pass(valid_direction):
    _valid_brief(directions=valid_direction).validate()


# ---------------------------------------------------------------------
# create_campaign() -- persistencia + echo de ventanas
# ---------------------------------------------------------------------


def test_create_campaign_echoes_exactly_the_persisted_windows(tmp_path):
    db_path, store = _make_store(tmp_path, "create.db")
    brief = _valid_brief()
    echo = authoring.create_campaign(
        store, brief, campaign_id="camp1", candidate_id="cand1", ts_ms=1000,
    )
    assert echo.campaign_id == "camp1"
    assert echo.candidate_id == "cand1"
    assert (echo.is_from, echo.is_to, echo.oos_from, echo.oos_to) == (
        "2026-01-01", "2026-04-30", "2026-05-01", "2026-05-31",
    )
    row = _read_campaign_row(db_path, "camp1")
    assert row is not None
    assert (row["is_from"], row["is_to"], row["oos_from"], row["oos_to"]) == (
        echo.is_from, echo.is_to, echo.oos_from, echo.oos_to,
    )
    assert row["symbol"] == "BTCUSDT"
    candidate_row = _read_candidate_row(db_path, "cand1")
    assert candidate_row["state"] == "IDEA"
    store.close()


def test_create_campaign_invalid_brief_persists_no_row(tmp_path):
    db_path, store = _make_store(tmp_path, "no_row.db")
    brief = _valid_brief(symbol="EURUSD")
    with pytest.raises(UnsupportedSymbolError):
        authoring.create_campaign(
            store, brief, campaign_id="camp_bad", candidate_id="cand_bad", ts_ms=1000,
        )
    assert _count_rows(db_path, "campaigns") == 0
    assert _count_rows(db_path, "campaign_candidates") == 0
    store.close()


def test_create_campaign_with_empty_parameters_leaves_approval_null(tmp_path):
    db_path, store = _make_store(tmp_path, "empty_params.db")
    authoring.create_campaign(
        store, _valid_brief(parameters={}),
        campaign_id="camp2", candidate_id="cand2", ts_ms=500,
    )
    row = _read_candidate_row(db_path, "cand2")
    assert row["owner_approval_ts_ms"] is None
    assert row["params_json"] is None
    assert row["approved_params_sha256"] is None
    store.close()


def test_create_campaign_with_explicit_parameters_auto_approves(tmp_path):
    db_path, store = _make_store(tmp_path, "explicit_params.db")
    from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
    params = {"lookback": {"min": 5, "max": 20, "step": 5}, "campaign_oos_policy": DEFAULT_OOS_POLICY}
    authoring.create_campaign(
        store, _valid_brief(parameters=params),
        campaign_id="camp3", candidate_id="cand3", ts_ms=777,
    )
    row = _read_candidate_row(db_path, "cand3")
    assert row["owner_approval_ts_ms"] == 777
    assert json.loads(row["params_json"]) == params
    expected_hash = authoring.compute_params_sha256(row["params_json"])
    assert row["approved_params_sha256"] == expected_hash
    store.close()


def test_create_campaign_auto_approved_content_unblocks_mint(tmp_path):
    """Finding A end-to-end: spec "Non-empty section 7 skips the inference
    checkpoint" -- el atajo de auto-aprobacion de `create_campaign()` deja
    un `approved_params_sha256` que SI desbloquea `mint()` cuando el YAML
    embebe exactamente esos parametros."""
    db_path, store = _make_store(tmp_path, "explicit_params_mint.db")
    from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
    params = {"lookback": {"min": 5, "max": 20, "step": 5}, "campaign_oos_policy": DEFAULT_OOS_POLICY}
    authoring.create_campaign(
        store, _valid_brief(parameters=params),
        campaign_id="camp4", candidate_id="cand4", ts_ms=777,
    )
    # Avanzar manualmente hasta SEMANTIC_VERIFIED via SQL crudo -- este test
    # ejercita solo el wiring de aprobacion, no la cadena de gates completa.
    con = sqlite3.connect(db_path)
    con.execute(
        "UPDATE campaign_candidates SET state='SEMANTIC_VERIFIED' "
        "WHERE candidate_id='cand4'"
    )
    con.commit()
    con.close()

    matching_hash = authoring.compute_params_sha256(json.dumps(params))
    yaml_sha256 = machine.mint(
        store, campaign_id="camp4", candidate_id="cand4",
        from_state=CampaignState.SEMANTIC_VERIFIED,
        yaml_bytes=b"name: test_auto_approved\n", params_sha256=matching_hash,
        ts_ms=800, actor="owner",
    )
    row = _read_candidate_row(db_path, "cand4")
    assert row["state"] == "MINTED"
    assert row["yaml_sha256"] == yaml_sha256
    store.close()


# ---------------------------------------------------------------------
# approve_parameters() -- checkpoint pre-MINTED, wired a machine.mint()
# ---------------------------------------------------------------------


def test_mint_refuses_without_approval(tmp_path):
    db_path, store = _make_store(tmp_path, "mint_refuse.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED")
    with pytest.raises(OwnerApprovalMissing):
        machine.mint(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=CampaignState.SEMANTIC_VERIFIED,
            yaml_bytes=b"name: test\n", params_sha256="irrelevant",
            ts_ms=10, actor="owner",
        )
    row = _read_candidate_row(db_path, "cand1")
    assert row["state"] == "SEMANTIC_VERIFIED"
    store.close()


def test_approve_parameters_then_mint_succeeds(tmp_path):
    db_path, store = _make_store(tmp_path, "mint_ok.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED")
    from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
    approved_params_json = json.dumps({"lookback": {"min": 5, "max": 20, "step": 5}, "campaign_oos_policy": DEFAULT_OOS_POLICY})
    authoring.approve_parameters(
        store, campaign_id="camp1", candidate_id="cand1",
        params_json=approved_params_json,
        ts_ms=42,
    )
    row_before = _read_candidate_row(db_path, "cand1")
    assert row_before["owner_approval_ts_ms"] == 42
    expected_hash = authoring.compute_params_sha256(approved_params_json)
    assert row_before["approved_params_sha256"] == expected_hash
    yaml_sha256 = machine.mint(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=CampaignState.SEMANTIC_VERIFIED,
        yaml_bytes=b"name: test\n", params_sha256=expected_hash,
        ts_ms=43, actor="owner",
    )
    row_after = _read_candidate_row(db_path, "cand1")
    assert row_after["state"] == "MINTED"
    assert row_after["yaml_sha256"] == yaml_sha256
    store.close()


# ---------------------------------------------------------------------
# Finding A (CRITICAL, judgment day round 1): la aprobacion debe atarse al
# CONTENIDO de la propuesta que aprueba -- una aprobacion valida para V1 no
# debe desbloquear el mint de un V2 silenciosamente revisado despues (spec
# `strategy-authoring-frontend`, escenario "Approval bound to a stale
# proposal does not unblock a changed one").
# ---------------------------------------------------------------------


def test_mint_refuses_when_minted_content_differs_from_approved(tmp_path):
    """Escenario concreto del finding: el owner aprueba el espacio V1: el
    asistente lo revisa a V2 y autorea el YAML embebiendo V2 -- `mint()`
    debe rehusarse, nunca congelar V2 bajo la aprobacion de V1."""
    db_path, store = _make_store(tmp_path, "stale_approval.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED")

    from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
    params_v1 = json.dumps({"lookback": {"min": 5, "max": 20, "step": 5}, "campaign_oos_policy": DEFAULT_OOS_POLICY})
    authoring.approve_parameters(
        store, campaign_id="camp1", candidate_id="cand1",
        params_json=params_v1, ts_ms=42,
    )

    # El asistente revisa el espacio a V2 -- nada en este slice registra V2
    # como una nueva propuesta automaticamente (ese es exactamente el
    # defecto que este test prueba que ya no puede colarse): el hash de V2
    # simplemente no coincide con el `approved_params_sha256` persistido.
    params_v2 = json.dumps({"lookback": {"min": 5, "max": 40, "step": 5}, "campaign_oos_policy": DEFAULT_OOS_POLICY})
    params_v2_hash = authoring.compute_params_sha256(params_v2)

    with pytest.raises(ApprovedParametersStale):
        machine.mint(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=CampaignState.SEMANTIC_VERIFIED,
            yaml_bytes=b"name: test_v2\n", params_sha256=params_v2_hash,
            ts_ms=43, actor="owner",
        )
    row = _read_candidate_row(db_path, "cand1")
    assert row["state"] == "SEMANTIC_VERIFIED"  # sin avance, YAML V2 nunca congelado
    assert row["yaml_sha256"] is None
    store.close()


def test_mint_succeeds_when_content_matches_current_proposal(tmp_path):
    """Contraparte del test anterior (spec, escenario "Approval matching
    the current proposal unblocks minting"): si lo que se mintea es
    EXACTAMENTE lo aprobado, procede."""
    db_path, store = _make_store(tmp_path, "fresh_approval.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED")

    from backend_nautilus.campaign.oos_policy import DEFAULT_OOS_POLICY
    params_v1 = json.dumps({"lookback": {"min": 5, "max": 20, "step": 5}, "campaign_oos_policy": DEFAULT_OOS_POLICY})
    authoring.approve_parameters(
        store, campaign_id="camp1", candidate_id="cand1",
        params_json=params_v1, ts_ms=42,
    )
    matching_hash = authoring.compute_params_sha256(params_v1)

    yaml_sha256 = machine.mint(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=CampaignState.SEMANTIC_VERIFIED,
        yaml_bytes=b"name: test_v1\n", params_sha256=matching_hash,
        ts_ms=43, actor="owner",
    )
    row = _read_candidate_row(db_path, "cand1")
    assert row["state"] == "MINTED"
    assert row["yaml_sha256"] == yaml_sha256
    store.close()


# ---------------------------------------------------------------------
# Finding B (CRITICAL, judgment day round 1): `approve_parameters` debe
# rehusarse en estados donde aprobar no tiene sentido (MINTED en adelante,
# y estados terminales) -- ninguna fila mutada al rehusar.
# ---------------------------------------------------------------------


def test_approve_parameters_refuses_on_minted_candidate(tmp_path):
    db_path, store = _make_store(tmp_path, "approve_minted.db")
    _seed_candidate_at(
        db_path, "camp1", "cand1", "MINTED",
        owner_approval_ts_ms=1, approved_params_sha256="original_hash",
    )
    with pytest.raises(ApprovalNotAllowedInState):
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1",
            params_json=json.dumps({"lookback": {"min": 1, "max": 2, "step": 1}}),
            ts_ms=999,
        )
    row = _read_candidate_row(db_path, "cand1")
    assert row["owner_approval_ts_ms"] == 1  # sin overwrite
    assert row["approved_params_sha256"] == "original_hash"  # sin overwrite
    store.close()


def test_approve_parameters_refuses_on_terminal_candidate(tmp_path):
    db_path, store = _make_store(tmp_path, "approve_terminal.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "CANDIDATE_REJECTED")
    with pytest.raises(ApprovalNotAllowedInState):
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1",
            params_json=json.dumps({"lookback": {"min": 1, "max": 2, "step": 1}}),
            ts_ms=999,
        )
    row = _read_candidate_row(db_path, "cand1")
    assert row["owner_approval_ts_ms"] is None  # nada mutado
    assert row["approved_params_sha256"] is None
    store.close()


def test_approve_parameters_allowed_before_minted(tmp_path):
    """Contraparte: cualquier estado ANTES de `MINTED` sigue permitido."""
    db_path, store = _make_store(tmp_path, "approve_allowed.db")
    for state in ("IDEA", "GENERATED", "STATIC_VALIDATED", "SMOKE_PASSED", "SEMANTIC_VERIFIED"):
        candidate_id = f"cand_{state}"
        _seed_candidate_at(db_path, f"camp_{state}", candidate_id, state)
        authoring.approve_parameters(
            store, campaign_id=f"camp_{state}", candidate_id=candidate_id,
            params_json=json.dumps({"x": 1, "campaign_oos_policy": {"version": 1, "min_trades": 10, "min_total_pnl_haircut_exclusive": 0}}), ts_ms=1,
        )
        row = _read_candidate_row(db_path, candidate_id)
        assert row["owner_approval_ts_ms"] == 1
    store.close()


# ---------------------------------------------------------------------
# Finding G (SUGGESTION, judgment day round 2): un `state` persistido
# corrupto (fuera del enum de 18 miembros) debe reportarse como
# `CorruptPersistedState` -- la MISMA taxonomia que `machine.py` usa para
# la identica condicion (`_resolve_persisted_state`) -- nunca como
# `ApprovalNotAllowedInState`, que implica una fila valida en un estado
# donde aprobar no tiene sentido, distinto de una fila corrupta.
# ---------------------------------------------------------------------


def test_approve_parameters_corrupt_persisted_state_raises_corrupt_persisted_state(tmp_path):
    from backend_nautilus.campaign.errors import CorruptPersistedState

    db_path, store = _make_store(tmp_path, "approve_corrupt_state.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "BOGUS_STATE_NOT_IN_ENUM")
    with pytest.raises(CorruptPersistedState):
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1",
            params_json=json.dumps({"x": 1}), ts_ms=1,
        )
    row = _read_candidate_row(db_path, "cand1")
    assert row["owner_approval_ts_ms"] is None  # nada mutado
    store.close()


# ---------------------------------------------------------------------
# Finding F (WARNING, judgment day round 1): `approve_parameters` debe
# validar/serializar `params_json` en vez de estampar un string arbitrario
# verbatim.
# ---------------------------------------------------------------------


def test_approve_parameters_rejects_invalid_json(tmp_path):
    db_path, store = _make_store(tmp_path, "approve_bad_json.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED")
    with pytest.raises(InvalidApprovedParametersError):
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1",
            params_json="not json at all", ts_ms=1,
        )
    row = _read_candidate_row(db_path, "cand1")
    assert row["owner_approval_ts_ms"] is None  # nunca se persistio basura
    assert row["params_json"] is None
    store.close()


def test_approve_parameters_rejects_non_object_json_root(tmp_path):
    db_path, store = _make_store(tmp_path, "approve_bad_root.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "SEMANTIC_VERIFIED")
    with pytest.raises(InvalidApprovedParametersError):
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="cand1",
            params_json="[1, 2, 3]", ts_ms=1,
        )
    row = _read_candidate_row(db_path, "cand1")
    assert row["owner_approval_ts_ms"] is None
    store.close()


def test_approve_parameters_unknown_campaign_raises(tmp_path):
    _, store = _make_store(tmp_path, "approve_unknown_camp.db")
    with pytest.raises(CampaignNotFound):
        authoring.approve_parameters(
            store, campaign_id="ghost_camp", candidate_id="ghost_cand",
            params_json="{}", ts_ms=1,
        )
    store.close()


def test_approve_parameters_unknown_candidate_raises(tmp_path):
    db_path, store = _make_store(tmp_path, "approve_unknown_cand.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "IDEA")
    with pytest.raises(CandidateNotFound):
        authoring.approve_parameters(
            store, campaign_id="camp1", candidate_id="ghost_cand",
            params_json="{}", ts_ms=1,
        )
    store.close()


def test_approve_parameters_cross_campaign_mismatch_raises_candidate_not_found(tmp_path):
    db_path, store = _make_store(tmp_path, "approve_cross.db")
    _seed_candidate_at(db_path, "camp_a", "cand1", "IDEA")
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, "
        "is_from, is_to, oos_from, oos_to) VALUES ('camp_b', 0, 'BTCUSDT', '{}', "
        "'2026-01-01', '2026-04-30', '2026-05-01', '2026-05-31')"
    )
    con.commit()
    con.close()
    with pytest.raises(CandidateNotFound):
        authoring.approve_parameters(
            store, campaign_id="camp_b", candidate_id="cand1",
            params_json="{}", ts_ms=1,
        )
    store.close()


# ---------------------------------------------------------------------
# StaticValidationGate -- seam de inversion de dependencias
# ---------------------------------------------------------------------


class _FakeValidator:
    """Fake que satisface `StaticValidatorProtocol` sin importar
    `backend/signals/semantic_validator.py` -- prueba el seam sin cruzar la
    frontera prohibida."""

    def __init__(self, *, is_valid: bool, errors: tuple[str, ...] = ()) -> None:
        self._is_valid = is_valid
        self._errors = errors
        self.received_yaml_dict: dict | None = None

    def __call__(self, yaml_dict: dict) -> authoring.StaticValidationOutcome:
        self.received_yaml_dict = yaml_dict
        return authoring.StaticValidationOutcome(is_valid=self._is_valid, errors=self._errors)


def test_static_validation_gate_pass_maps_to_verdict_pass():
    fake = _FakeValidator(is_valid=True)
    gate = authoring.StaticValidationGate(fake)
    yaml_dict = {"name": "test_strategy"}
    result = gate.evaluate(
        campaign_id="camp1", candidate_id="cand1", yaml_dict=yaml_dict, produced_at_ms=100,
    )
    assert isinstance(result, GateResult)
    assert result.verdict is Verdict.PASS
    assert result.gate_id == "static_validation"
    assert fake.received_yaml_dict is yaml_dict


def test_static_validation_gate_fail_maps_to_verdict_fail_with_errors():
    fake = _FakeValidator(is_valid=False, errors=("R01: trigger mezclado con otros required",))
    gate = authoring.StaticValidationGate(fake)
    result = gate.evaluate(
        campaign_id="camp1", candidate_id="cand1", yaml_dict={"name": "x"}, produced_at_ms=100,
    )
    assert result.verdict is Verdict.FAIL
    assert result.to_plain_dict()["errors"] == ["R01: trigger mezclado con otros required"]


def test_injected_validator_rejection_blocks_static_validated_via_apply_gate_result(tmp_path):
    """'the injected-validator seam works and a validator rejection blocks
    STATIC_VALIDATED' (launch prompt, cobertura minima)."""
    db_path, store = _make_store(tmp_path, "gate_wired.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "GENERATED")

    fake = _FakeValidator(is_valid=False, errors=("R03: sin horizon rapido",))
    gate = authoring.StaticValidationGate(fake)
    gate_result = gate.evaluate(
        campaign_id="camp1", candidate_id="cand1", yaml_dict={"name": "x"}, produced_at_ms=200,
    )
    machine.apply_gate_result(store, gate_result, ts_ms=201)

    row = _read_candidate_row(db_path, "cand1")
    assert row["state"] == "CANDIDATE_REJECTED"
    evidence_count = _count_rows(db_path, "campaign_gate_results")
    assert evidence_count == 1
    store.close()


def test_injected_validator_pass_advances_to_static_validated(tmp_path):
    db_path, store = _make_store(tmp_path, "gate_wired_pass.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "GENERATED")

    fake = _FakeValidator(is_valid=True)
    gate = authoring.StaticValidationGate(fake)
    gate_result = gate.evaluate(
        campaign_id="camp1", candidate_id="cand1", yaml_dict={"name": "x"}, produced_at_ms=200,
    )
    machine.apply_gate_result(store, gate_result, ts_ms=201)

    row = _read_candidate_row(db_path, "cand1")
    assert row["state"] == "STATIC_VALIDATED"
    store.close()


# ---------------------------------------------------------------------
# acceptance_examples.json -- contrato NUEVO, fail-closed
# ---------------------------------------------------------------------


def _fake_read_bytes(files: dict[str, bytes]):
    def _read(path: str) -> bytes:
        if path not in files:
            raise FileNotFoundError(path)
        return files[path]
    return _read


_YAML_SHA = "a" * 64


def _valid_examples_payload(yaml_sha: str = _YAML_SHA) -> dict:
    return {
        "schema_version": 1,
        "meta": {"strategy_yaml_sha256": yaml_sha, "generated_at": "2026-08-05T00:00:00Z"},
        "examples": [
            {
                "example_id": "ex1",
                "description": "Absorcion en soporte",
                "window": {"from": "2026-02-01T00:00:00", "to": "2026-02-01T01:00:00"},
                "expectation": "signal_emitted",
                "side": "long",
            },
            {
                "example_id": "ex2",
                "description": "Mercado plano, sin senal esperada",
                "window": {"from": "2026-02-02T00:00:00", "to": "2026-02-02T01:00:00"},
                "expectation": "no_signal",
            },
        ],
    }


def test_missing_acceptance_examples_file_refuses():
    read_bytes = _fake_read_bytes({})
    with pytest.raises(AcceptanceExamplesNotFound):
        authoring.load_acceptance_examples(
            "acceptance_examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_unparseable_json_refuses():
    read_bytes = _fake_read_bytes({"examples.json": b"{not valid json"})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_hash_mismatch_refuses():
    payload = _valid_examples_payload(yaml_sha="b" * 64)
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesContentMismatch):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_zero_examples_refuses():
    payload = _valid_examples_payload()
    payload["examples"] = []
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_example_missing_expectation_refuses():
    payload = _valid_examples_payload()
    del payload["examples"][0]["expectation"]
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_missing_meta_block_refuses():
    payload = _valid_examples_payload()
    del payload["meta"]
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_valid_acceptance_examples_file_passes():
    payload = _valid_examples_payload()
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    parsed = authoring.load_acceptance_examples(
        "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
    )
    assert parsed.strategy_yaml_sha256 == _YAML_SHA
    assert len(parsed.examples) == 2
    assert parsed.examples[0].example_id == "ex1"
    assert parsed.examples[0].expectation == "signal_emitted"
    assert parsed.examples[1].expectation == "no_signal"


def test_duplicate_example_id_refuses():
    """Finding J, judgment day round 1: un `example_id` repetido deja
    ambigua la evidencia de que ejemplo especifico mismatcheo."""
    payload = _valid_examples_payload()
    duplicate = dict(payload["examples"][1])
    duplicate["example_id"] = payload["examples"][0]["example_id"]  # "ex1" repetido
    payload["examples"].append(duplicate)
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


@pytest.mark.parametrize(
    "bad_window",
    [
        {"from": "2026-02-31T00:00:00", "to": "2026-02-31T01:00:00"},  # dia invalido
        {"from": "2026-02-01T00:00:00", "to": "2026/02/01T01:00:00"},  # formato invalido
        {"from": "2026-02-01T01:00:00", "to": "2026-02-01T00:00:00"},  # invertida
    ],
)
def test_example_window_validation_refuses(bad_window):
    """Finding J, judgment day round 1: `window.from`/`window.to` antes solo
    verificaban `isinstance(str)` -- sin formato, sin calendario valido, sin
    orden (a diferencia de las ventanas IS/OOS del brief, Finding E)."""
    payload = _valid_examples_payload()
    payload["examples"][0]["window"] = bad_window
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


# ---------------------------------------------------------------------
# Finding C (WARNING, judgment day round 2): `_EXAMPLE_WINDOW_RE` validaba
# la porcion de FECHA contra el calendario pero aceptaba cualquier par de
# digitos para hora/minuto/segundo -- `'2026-02-01T99:99:99'` pasaba el
# formato y se trataba como evidencia valida.
# ---------------------------------------------------------------------


def test_example_window_out_of_range_time_of_day_refuses():
    payload = _valid_examples_payload()
    payload["examples"][0]["window"] = {
        "from": "2026-02-01T99:99:99", "to": "2026-02-01T23:59:59",
    }
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_example_window_boundary_time_of_day_is_valid():
    """Caso limite: `23:59:59` (el ultimo segundo del dia) SI es una hora
    valida -- solo valores fuera de HH 0-23 / MM-SS 0-59 deben rehusarse."""
    payload = _valid_examples_payload()
    payload["examples"][0]["window"] = {
        "from": "2026-02-01T00:00:00", "to": "2026-02-01T23:59:59",
    }
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    parsed = authoring.load_acceptance_examples(
        "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
    )
    assert parsed.examples[0].window_to == "2026-02-01T23:59:59"


# ---------------------------------------------------------------------
# SemanticVerificationGate -- reproduccion inyectada
# ---------------------------------------------------------------------


def _load_valid_examples() -> authoring.AcceptanceExamplesFile:
    payload = _valid_examples_payload()
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    return authoring.load_acceptance_examples(
        "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
    )


def test_semantic_verification_gate_all_match_passes():
    examples = _load_valid_examples()
    # ex1 declara side="long" en el fixture -- debe reportarse matching side
    # para que el ejemplo pase (Finding C).
    expected = {
        "ex1": authoring.ReproducedOutcome(example_id="ex1", actual="signal_emitted", side="long"),
        "ex2": authoring.ReproducedOutcome(example_id="ex2", actual="no_signal"),
    }

    def reproduce(example: authoring.AcceptanceExample) -> authoring.ReproducedOutcome:
        return expected[example.example_id]

    gate = authoring.SemanticVerificationGate(reproduce)
    result = gate.evaluate(
        campaign_id="camp1", candidate_id="cand1", examples=examples, produced_at_ms=500,
    )
    assert result.verdict is Verdict.PASS
    assert result.gate_id == "semantic_verification"


def test_semantic_verification_gate_one_mismatch_fails_with_evidence():
    examples = _load_valid_examples()
    # ex1 esperaba signal_emitted, el motor reporta no_signal -> mismatch.
    wrong = {
        "ex1": authoring.ReproducedOutcome(example_id="ex1", actual="no_signal"),
        "ex2": authoring.ReproducedOutcome(example_id="ex2", actual="no_signal"),
    }

    def reproduce(example: authoring.AcceptanceExample) -> authoring.ReproducedOutcome:
        return wrong[example.example_id]

    gate = authoring.SemanticVerificationGate(reproduce)
    result = gate.evaluate(
        campaign_id="camp1", candidate_id="cand1", examples=examples, produced_at_ms=500,
    )
    assert result.verdict is Verdict.FAIL
    comparisons = result.to_plain_dict()["examples"]
    mismatched = [c for c in comparisons if not c["matched"]]
    assert len(mismatched) == 1
    assert mismatched[0]["example_id"] == "ex1"
    assert mismatched[0]["expectation"] == "signal_emitted"
    assert mismatched[0]["actual"] == "no_signal"


def test_semantic_verification_gate_wired_into_apply_gate_result(tmp_path):
    db_path, store = _make_store(tmp_path, "semantic_wired.db")
    _seed_candidate_at(db_path, "camp1", "cand1", "SMOKE_PASSED")
    examples = _load_valid_examples()
    expected = {
        "ex1": authoring.ReproducedOutcome(example_id="ex1", actual="signal_emitted", side="long"),
        "ex2": authoring.ReproducedOutcome(example_id="ex2", actual="no_signal"),
    }

    def reproduce(example: authoring.AcceptanceExample) -> authoring.ReproducedOutcome:
        return expected[example.example_id]

    gate = authoring.SemanticVerificationGate(reproduce)
    gate_result = gate.evaluate(
        campaign_id="camp1", candidate_id="cand1", examples=examples, produced_at_ms=600,
    )
    machine.apply_gate_result(store, gate_result, ts_ms=601)
    row = _read_candidate_row(db_path, "cand1")
    assert row["state"] == "SEMANTIC_VERIFIED"
    store.close()


# ---------------------------------------------------------------------
# Finding C (CRITICAL, judgment day round 1): `side`/`count_min`/
# `count_max` deben enforzarse, no solo parsearse y nunca releerse.
# ---------------------------------------------------------------------


def test_semantic_verification_gate_direction_mismatch_refuses():
    """Escenario concreto del finding: ex1 declara `side='long'`, el motor
    emite una senal SHORT (`actual='signal_emitted'` pero `side='short'`) --
    antes de Finding C, esto pasaba porque solo se comparaba `actual`."""
    examples = _load_valid_examples()

    def reproduce(example: authoring.AcceptanceExample) -> authoring.ReproducedOutcome:
        if example.example_id == "ex1":
            return authoring.ReproducedOutcome(
                example_id="ex1", actual="signal_emitted", side="short",
            )
        return authoring.ReproducedOutcome(example_id="ex2", actual="no_signal")

    gate = authoring.SemanticVerificationGate(reproduce)
    result = gate.evaluate(
        campaign_id="camp1", candidate_id="cand1", examples=examples, produced_at_ms=500,
    )
    assert result.verdict is Verdict.FAIL
    comparisons = {c["example_id"]: c for c in result.to_plain_dict()["examples"]}
    assert comparisons["ex1"]["matched"] is False
    assert comparisons["ex1"]["side_expected"] == "long"
    assert comparisons["ex1"]["side_actual"] == "short"


def test_semantic_verification_gate_count_bound_violation_refuses():
    """`count_min=3` con solo 1 emision reportada debe rehusar."""
    payload = _valid_examples_payload()
    payload["examples"][0]["count_min"] = 3
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    examples = authoring.load_acceptance_examples(
        "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
    )

    def reproduce(example: authoring.AcceptanceExample) -> authoring.ReproducedOutcome:
        if example.example_id == "ex1":
            return authoring.ReproducedOutcome(
                example_id="ex1", actual="signal_emitted", side="long", count=1,
            )
        return authoring.ReproducedOutcome(example_id="ex2", actual="no_signal")

    gate = authoring.SemanticVerificationGate(reproduce)
    result = gate.evaluate(
        campaign_id="camp1", candidate_id="cand1", examples=examples, produced_at_ms=500,
    )
    assert result.verdict is Verdict.FAIL
    comparisons = {c["example_id"]: c for c in result.to_plain_dict()["examples"]}
    assert comparisons["ex1"]["matched"] is False
    assert comparisons["ex1"]["count_expected_min"] == 3
    assert comparisons["ex1"]["count_actual"] == 1


def test_semantic_verification_gate_count_within_bounds_passes():
    payload = _valid_examples_payload()
    payload["examples"][0]["count_min"] = 1
    payload["examples"][0]["count_max"] = 5
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    examples = authoring.load_acceptance_examples(
        "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
    )

    def reproduce(example: authoring.AcceptanceExample) -> authoring.ReproducedOutcome:
        if example.example_id == "ex1":
            return authoring.ReproducedOutcome(
                example_id="ex1", actual="signal_emitted", side="long", count=3,
            )
        return authoring.ReproducedOutcome(example_id="ex2", actual="no_signal")

    gate = authoring.SemanticVerificationGate(reproduce)
    result = gate.evaluate(
        campaign_id="camp1", candidate_id="cand1", examples=examples, produced_at_ms=500,
    )
    assert result.verdict is Verdict.PASS


# ---------------------------------------------------------------------
# Finding D (WARNING, judgment day round 1): el GATE mismo debe rehusar
# cero ejemplos, defensa en profundidad contra construir `AcceptanceExamplesFile`
# directo (bypaseando `load_acceptance_examples()`).
# ---------------------------------------------------------------------


def test_semantic_verification_gate_refuses_zero_examples_constructed_directly():
    empty_file = authoring.AcceptanceExamplesFile(
        schema_version=1, strategy_yaml_sha256=_YAML_SHA,
        generated_at="2026-08-05T00:00:00Z", examples=(),
    )

    def reproduce(example: authoring.AcceptanceExample) -> authoring.ReproducedOutcome:
        raise AssertionError("no deberia invocarse -- cero ejemplos rehusa antes")

    gate = authoring.SemanticVerificationGate(reproduce)
    with pytest.raises(AcceptanceExamplesInvalid):
        gate.evaluate(
            campaign_id="camp1", candidate_id="cand1", examples=empty_file, produced_at_ms=500,
        )


# ---------------------------------------------------------------------
# Finding J (judgment day round 1): un runner que devuelve el
# `ReproducedOutcome` de OTRO ejemplo debe detectarse, no pasar
# desapercibido como un mismatch semantico normal.
# ---------------------------------------------------------------------


def test_semantic_verification_gate_reproduced_outcome_id_mismatch_raises():
    examples = _load_valid_examples()

    def buggy_reproduce(example: authoring.AcceptanceExample) -> authoring.ReproducedOutcome:
        # Siempre devuelve el resultado de "ex2", sin importar el ejemplo
        # que se le paso -- bug de runner.
        return authoring.ReproducedOutcome(example_id="ex2", actual="no_signal")

    gate = authoring.SemanticVerificationGate(buggy_reproduce)
    with pytest.raises(ReproductionOutcomeMismatch):
        gate.evaluate(
            campaign_id="camp1", candidate_id="cand1", examples=examples, produced_at_ms=500,
        )


# ---------------------------------------------------------------------
# Finding A (WARNING, judgment day round 2 -- FIX FIRST): `side` antes solo
# se enforzaba `if example.side is not None`, asi que un ejemplo POSITIVO
# (`expectation='signal_emitted'`) que OMITE `side` pasaba la verificacion
# semantica sin importar la direccion real emitida por el motor -- el mismo
# defeat que Finding C (round 1) cerro para ejemplos que SI declaraban
# `side`, reapareciendo en silencio para los que no. Judge B ademas
# encontro el TEST BLIND SPOT que lo dejaba pasar desapercibido: todo test
# existente que omite `side` en el ejemplo TAMBIEN provee `ReproducedOutcome
# (side=None)`, asi que `None == None` pasaba con o sin el guard.
# ---------------------------------------------------------------------


def test_signal_emitted_example_without_side_refuses_at_load_time():
    """La correccion principal: un ejemplo positivo sin `side` se rehusa en
    LOAD TIME (`AcceptanceExamplesInvalid`), antes de que pueda llegar al
    gate -- nunca se asume que la direccion no importa."""
    payload = _valid_examples_payload()
    del payload["examples"][0]["side"]  # ex1: expectation="signal_emitted"
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_sideless_positive_example_paired_with_concrete_side_outcome_refuses_at_gate():
    """El blind spot exacto que senalo judge B: un ejemplo positivo
    SIN `side` (construido directo, bypaseando `load_acceptance_examples()`
    -- el mismo patron de defensa en profundidad que Finding D) emparejado
    con un `ReproducedOutcome` que SI reporta una direccion concreta debe
    REHUSAR, no pasar. Antes de este fix, `example.side is not None` era
    `False` y la comparacion de direccion se saltaba enteramente --
    `matched` solo dependia de `actual == expectation`, que aca es True."""
    sideless_example = authoring.AcceptanceExample(
        example_id="ex_sideless",
        description="ejemplo positivo sin side, construido directo",
        window_from="2026-02-01T00:00:00",
        window_to="2026-02-01T01:00:00",
        expectation="signal_emitted",
        side=None,
    )
    examples = authoring.AcceptanceExamplesFile(
        schema_version=1, strategy_yaml_sha256=_YAML_SHA,
        generated_at="2026-08-05T00:00:00Z", examples=(sideless_example,),
    )

    def reproduce(example: authoring.AcceptanceExample) -> authoring.ReproducedOutcome:
        # El motor SI reporta una direccion concreta -- justo el escenario
        # que el guard debe atrapar.
        return authoring.ReproducedOutcome(
            example_id="ex_sideless", actual="signal_emitted", side="short",
        )

    gate = authoring.SemanticVerificationGate(reproduce)
    with pytest.raises(AcceptanceExamplesInvalid):
        gate.evaluate(
            campaign_id="camp1", candidate_id="cand1", examples=examples, produced_at_ms=500,
        )


# ---------------------------------------------------------------------
# Finding B (WARNING, judgment day round 2): `side`/`count_min`/`count_max`
# se leian con `item.get(...)` crudo y se almacenaban verbatim, sin tipo ni
# dominio validados -- `count_min="3"` (string JSON) cargaba y crasheaba
# despues con un `TypeError` crudo en `SemanticVerificationGate.evaluate()`;
# `side=123`/`side="LONG"` cargaba y despues NUNCA podia matchear (FAIL
# silencioso y permanente sin diagnostico).
# ---------------------------------------------------------------------


def test_example_invalid_side_value_refuses_at_load_time():
    payload = _valid_examples_payload()
    payload["examples"][0]["side"] = "LONG"  # fuera del dominio (validas: minusculas)
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_example_non_string_side_refuses_at_load_time():
    payload = _valid_examples_payload()
    payload["examples"][0]["side"] = 123
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_example_non_int_count_bound_refuses_at_load_time():
    """`count_min="3"` (string JSON, no int) debe rehusarse en LOAD TIME en
    vez de crashear con un `TypeError` crudo mas tarde en el gate."""
    payload = _valid_examples_payload()
    payload["examples"][0]["count_min"] = "3"
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_example_negative_count_bound_refuses_at_load_time():
    payload = _valid_examples_payload()
    payload["examples"][0]["count_min"] = -1
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


def test_example_inverted_count_bounds_refuses_at_load_time():
    payload = _valid_examples_payload()
    payload["examples"][0]["count_min"] = 5
    payload["examples"][0]["count_max"] = 2
    read_bytes = _fake_read_bytes({"examples.json": json.dumps(payload).encode("utf-8")})
    with pytest.raises(AcceptanceExamplesInvalid):
        authoring.load_acceptance_examples(
            "examples.json", expected_yaml_sha256=_YAML_SHA, read_bytes=read_bytes,
        )


# ---------------------------------------------------------------------
# No reloj / no fuente aleatoria -- ver test_campaign_states.py
# ---------------------------------------------------------------------


def test_no_clock_or_random_scan_covers_authoring_module():
    """`test_campaign_states.py::test_no_clock_or_random_imports_in_campaign_package_source`
    escanea `campaign/` entero via `rglob` -- este test solo prueba que
    `authoring.py` esta efectivamente bajo ese arbol (si algun refactor lo
    moviera fuera del paquete, ese escaneo dejaria de cubrirlo en silencio)."""
    import backend_nautilus.campaign.authoring as authoring_module
    from pathlib import Path

    module_path = Path(authoring_module.__file__).resolve()
    package_dir = Path(__file__).resolve().parents[1] / "campaign"
    assert package_dir in module_path.parents
