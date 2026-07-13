"""
Tests de observabilidad RA01 — RTB-Flow v1.0

Cubre:
  1. test_ra01_error_payload_has_candidates      — payload RA01 tiene available_candidates y missing slot
  2. test_rejected_strategy_is_persisted         — save_rejected_strategy persiste con accepted=0, rejection_layer='archetype'
  3. test_ra01_log_includes_candidates_summary   — el log INFO de RA01 incluye available_candidates_count
  4. test_required_role_missing_is_enum          — required_role_missing es None o valor de enum válido
  5. test_rejection_details_persisted_as_json    — rejection_details se almacena como JSON estructurado y se deserializa
  6. test_get_rejected_strategies_returns_enriched — get_rejected_strategies retorna lista enriquecida con campos esperados
"""

from __future__ import annotations

import asyncio
import json
import logging

import aiosqlite
import pytest

from backend.generator.llm_designer.archetypes import (
    RA01ObservabilityPayload,
    validate_strategy_for_archetype,
)
from backend.generator.storage import GeneratorStorage
from backend.signals.semantic_validator import load_semantic_catalog


# ─── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def catalog() -> dict:
    """Catálogo semántico real cargado desde disco."""
    return load_semantic_catalog()


@pytest.fixture
def strategy_missing_required_family() -> dict:
    """Estrategia que falla RA01: no tiene ningún indicador de 'orderflow_momentum'
    en scalping/intraday — slot obligatorio de momentum_continuation.

    Solo incluye un indicador de vwap_position (valid) que no satisface el
    primer slot requerido del arquetipo.
    """
    return {
        "name": "strat_fail_ra01",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "general",
                "indicator": "price_above_vwap_session",
                "operator": "==",
                "value": True,
                "description": "Precio sobre VWAP — no satisface orderflow_momentum",
            }
        ],
        "optional_conditions": {"min_required": 1, "conditions": []},
        "exit_config": {
            "stop_loss": {"type": "pct_from_entry", "value": 0.5}
        },
    }


def _make_inmemory_storage_conn():
    """Helper: crea la DDL mínima para llm_iterations en memoria.

    Incluye llm_audit_json (columna v9) porque save_rejected_strategy la
    INSERTA — sin ella el INSERT fallaba con OperationalError y el rechazo se
    perdía (el broad-except lo tragaba). El fixture debe reflejar el schema
    real que produce initialize() en producción, no el v7 histórico.
    """
    CREATE_TABLE = """
    CREATE TABLE IF NOT EXISTS llm_iterations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT NOT NULL,
        iteration INTEGER NOT NULL,
        strategy_name TEXT NOT NULL,
        yaml_path TEXT,
        yaml_content TEXT,
        raw_yaml TEXT,
        elapsed_seconds REAL,
        passes_filters INTEGER NOT NULL DEFAULT 0,
        filter_failures TEXT,
        fitness_score REAL,
        profit_factor REAL,
        win_rate REAL,
        max_drawdown_pct REAL,
        total_trades INTEGER,
        net_profit REAL,
        exit_reasons_json TEXT,
        fitness_breakdown_json TEXT,
        created_at TEXT NOT NULL,
        outcome TEXT,
        cost_usd REAL,
        latency_ms REAL,
        tokens_in INTEGER,
        tokens_out INTEGER,
        rejection_layer TEXT,
        rejection_details TEXT,
        accepted INTEGER DEFAULT 1,
        llm_audit_json TEXT DEFAULT '',
        UNIQUE(run_id, iteration)
    );
    """
    return CREATE_TABLE


# ─── Test 1: payload RA01 tiene available_candidates ─────────────────────────


def test_ra01_error_payload_has_candidates(catalog, strategy_missing_required_family):
    """RA01: el issue tiene details con available_candidates y missing_slot válidos."""
    result = validate_strategy_for_archetype(
        yaml_dict=strategy_missing_required_family,
        archetype_name="momentum_continuation",
        catalog=catalog,
    )

    assert not result.is_valid, "La estrategia debería fallar RA01"

    ra01_issues = [i for i in result.issues if i.rule_id == "RA01"]
    assert ra01_issues, "Debe haber al menos un issue RA01"

    first_issue = ra01_issues[0]

    # details debe estar presente
    assert first_issue.details is not None, "SemanticIssue.details debe ser non-None para RA01"

    # available_candidates debe ser un dict con al menos una entrada
    candidates = first_issue.details.get("available_candidates")
    assert isinstance(candidates, dict), "available_candidates debe ser un dict"
    assert len(candidates) >= 1, "Debe haber al menos un slot en available_candidates"

    # El count de candidatos debe ser int >= 0
    for slot_key, count in candidates.items():
        assert isinstance(count, int) and count >= 0, (
            f"available_candidates['{slot_key}'] debe ser int >= 0, got {count!r}"
        )

    # required_family_missing debe estar presente
    missing_family = first_issue.details.get("required_family_missing")
    assert isinstance(missing_family, str) and missing_family, (
        "required_family_missing debe ser un str no vacío"
    )

    # required_horizon_missing debe ser list
    missing_horizons = first_issue.details.get("required_horizon_missing")
    assert isinstance(missing_horizons, list), "required_horizon_missing debe ser una lista"


# ─── Test 2: estrategia rechazada se persiste con rejected fields ─────────────


def test_rejected_strategy_is_persisted():
    """save_rejected_strategy persiste con accepted=0, rejection_layer='archetype', raw_yaml no None."""

    async def _run():
        async with aiosqlite.connect(":memory:") as conn:
            await conn.execute(_make_inmemory_storage_conn())
            await conn.commit()

            class _FakeDB:
                def __init__(self, c):
                    self._conn = c

            storage = GeneratorStorage(_FakeDB(conn))

            raw = "---\nname: strat_fail_ra01\n"
            await storage.save_rejected_strategy(
                run_id="test_run_001",
                iteration_number=1,
                strategy_name="strat_fail_ra01",
                raw_yaml=raw,
                rejection_layer="archetype",
                rejection_details="[RA01] falta orderflow_momentum",
                outcome="FAIL_VALIDATE",
                cost_usd=0.001,
            )

            async with conn.execute(
                "SELECT raw_yaml, rejection_layer, rejection_details, accepted, passes_filters "
                "FROM llm_iterations WHERE run_id='test_run_001' AND iteration=1"
            ) as cur:
                row = await cur.fetchone()

        return row

    row = asyncio.run(_run())

    assert row is not None, "La fila debe existir en llm_iterations"
    raw_yaml_stored, layer, details, accepted, passes_filters = row

    assert raw_yaml_stored is not None, "raw_yaml debe estar guardado"
    assert layer == "archetype", f"rejection_layer debe ser 'archetype', got {layer!r}"
    assert details is not None, "rejection_details debe ser non-None"
    assert accepted == 0, f"accepted debe ser 0, got {accepted!r}"
    assert passes_filters == 0, "passes_filters debe ser 0 para rechazos"


# ─── Test 3: log RA01 incluye available_candidates_count ─────────────────────


def test_ra01_log_includes_candidates_summary(catalog, strategy_missing_required_family, caplog):
    """El log INFO emitido por validate_strategy_for_archetype incluye available_candidates_count."""
    with caplog.at_level(logging.INFO, logger="generator.llm_designer.archetypes"):
        validate_strategy_for_archetype(
            yaml_dict=strategy_missing_required_family,
            archetype_name="momentum_continuation",
            catalog=catalog,
        )

    # Buscar el mensaje de log con la clave que necesitamos
    matching_records = [
        r for r in caplog.records
        if "available_candidates_count" in r.getMessage()
    ]

    assert matching_records, (
        "El log de validate_strategy_for_archetype debe incluir 'available_candidates_count' "
        "cuando hay issues RA01. Records encontrados: "
        + str([r.getMessage() for r in caplog.records if "RA01" in r.getMessage() or "arquetipo" in r.getMessage().lower()])
    )

    # Verificar que el count es un número >= 0 en el mensaje
    log_msg = matching_records[0].getMessage()
    assert "available_candidates_count=" in log_msg, (
        f"Mensaje de log debe contener 'available_candidates_count=', got: {log_msg!r}"
    )


# ─── Test 4: required_role_missing es None o valor de enum válido ─────────────


def test_required_role_missing_is_enum(catalog, strategy_missing_required_family):
    """required_role_missing en RA01ObservabilityPayload debe ser None o enum cerrado válido."""
    _VALID_ROLES = frozenset({"trigger", "filter", "context", "either"})

    result = validate_strategy_for_archetype(
        yaml_dict=strategy_missing_required_family,
        archetype_name="momentum_continuation",
        catalog=catalog,
    )

    ra01_issues = [i for i in result.issues if i.rule_id == "RA01"]
    assert ra01_issues, "Debe haber al menos un issue RA01"

    for issue in ra01_issues:
        assert issue.details is not None
        role_missing = issue.details.get("required_role_missing")
        assert role_missing is None or role_missing in _VALID_ROLES, (
            f"required_role_missing debe ser None o uno de {sorted(_VALID_ROLES)}, "
            f"got {role_missing!r}"
        )

    # Verificar que required_slot_description preserva la descripción humana
    first = ra01_issues[0]
    slot_desc = first.details.get("required_slot_description")
    assert slot_desc is None or isinstance(slot_desc, str), (
        "required_slot_description debe ser str o None"
    )
    # Para momentum_continuation, el primer slot tiene una descripción no vacía
    assert slot_desc, "required_slot_description debe tener la descripción del slot"

    # Verificar que RA01ObservabilityPayload rechaza roles inválidos
    with pytest.raises(ValueError, match="required_role_missing debe ser"):
        RA01ObservabilityPayload(
            archetype_name="test",
            required_role_missing="orderflow_momentum",  # descripción, no rol enum
        )


# ─── Test 5: rejection_details se almacena como JSON estructurado ─────────────


def test_rejection_details_persisted_as_json():
    """rejection_details se almacena como JSON {layer, summary, payload} y se deserializa."""

    async def _run():
        async with aiosqlite.connect(":memory:") as conn:
            await conn.execute(_make_inmemory_storage_conn())
            await conn.commit()

            class _FakeDB:
                def __init__(self, c):
                    self._conn = c

            storage = GeneratorStorage(_FakeDB(conn))

            # Caso A: pasar string plano (legacy) → debe normalizarse a JSON
            await storage.save_rejected_strategy(
                run_id="test_run_json",
                iteration_number=1,
                strategy_name="strat_a",
                raw_yaml="---\nname: strat_a\n",
                rejection_layer="syntactic",
                rejection_details="Error de sintaxis: indicador desconocido",
                outcome="FAIL_VALIDATE",
            )

            # Caso B: pasar JSON pre-estructurado (de _persist_rejected)
            pre_built = json.dumps({
                "layer": "archetype",
                "summary": "[RA01] falta orderflow_momentum",
                "payload": [{"archetype_name": "momentum_continuation",
                             "required_family_missing": "orderflow_momentum",
                             "required_role_missing": None,
                             "required_slot_description": "Delta acumulado o ratio en timeframe rápido",
                             "required_horizon_missing": ["scalping", "intraday"],
                             "available_candidates": {"orderflow_momentum:scalping,intraday": 12},
                             "proposed_names": [],
                             "proposed_families": [],
                             "proposed_roles": []}],
            })
            await storage.save_rejected_strategy(
                run_id="test_run_json",
                iteration_number=2,
                strategy_name="strat_b",
                raw_yaml="---\nname: strat_b\n",
                rejection_layer="archetype",
                rejection_details=pre_built,
                outcome="FAIL_VALIDATE",
            )

            # Leer los valores crudos de la tabla
            async with conn.execute(
                "SELECT iteration, rejection_details FROM llm_iterations "
                "WHERE run_id='test_run_json' ORDER BY iteration ASC"
            ) as cur:
                rows = await cur.fetchall()

        return rows

    rows = asyncio.run(_run())

    assert len(rows) == 2, "Deben existir 2 filas"

    # Caso A: string plano normalizado a JSON
    iter1, raw_details_1 = rows[0]
    assert iter1 == 1
    parsed_1 = json.loads(raw_details_1)
    assert parsed_1["layer"] == "syntactic"
    assert "Error de sintaxis" in parsed_1["summary"]
    assert "payload" in parsed_1  # puede ser None

    # Caso B: JSON pre-estructurado correcto
    iter2, raw_details_2 = rows[1]
    assert iter2 == 2
    parsed_2 = json.loads(raw_details_2)
    assert parsed_2["layer"] == "archetype"
    assert "[RA01]" in parsed_2["summary"]
    payload = parsed_2["payload"]
    assert isinstance(payload, list) and len(payload) == 1
    p0 = payload[0]
    assert p0["required_family_missing"] == "orderflow_momentum"
    assert p0["required_role_missing"] is None
    assert p0["required_slot_description"] == "Delta acumulado o ratio en timeframe rápido"
    assert isinstance(p0["available_candidates"], dict)


# ─── Test 6: get_rejected_strategies retorna lista enriquecida ────────────────


def test_get_rejected_strategies_returns_enriched():
    """get_rejected_strategies retorna list[dict] enriquecida con rejection_details deserializado."""

    async def _run():
        async with aiosqlite.connect(":memory:") as conn:
            await conn.execute(_make_inmemory_storage_conn())
            await conn.commit()

            class _FakeDB:
                def __init__(self, c):
                    self._conn = c

            storage = GeneratorStorage(_FakeDB(conn))

            # Persistir 3 rechazos en el mismo run
            for i, (layer, detail) in enumerate([
                ("parse", json.dumps({"layer": "parse", "summary": "YAML inválido", "payload": {"error": "YAML inválido"}})),
                ("syntactic", json.dumps({"layer": "syntactic", "summary": "indicador desconocido", "payload": {"errors": ["ind_x no existe"]}})),
                ("archetype", json.dumps({"layer": "archetype", "summary": "[RA01] falta orderflow_momentum",
                                          "payload": [{"archetype_name": "momentum_continuation",
                                                       "required_family_missing": "orderflow_momentum",
                                                       "required_role_missing": None,
                                                       "required_slot_description": "Delta acumulado o ratio en timeframe rápido",
                                                       "required_horizon_missing": ["scalping"],
                                                       "available_candidates": {"orderflow_momentum:scalping,intraday": 5},
                                                       "proposed_names": ["delta_accum_24bars_5m"],
                                                       "proposed_families": ["orderflow_momentum"],
                                                       "proposed_roles": ["trigger"]}]})),
            ], 1):
                await storage.save_rejected_strategy(
                    run_id="run_enrich",
                    iteration_number=i,
                    strategy_name=f"strat_{i}",
                    raw_yaml=f"---\nname: strat_{i}\n",
                    rejection_layer=layer,
                    rejection_details=detail,
                    outcome="FAIL_VALIDATE",
                    cost_usd=0.001 * i,
                    tokens_in=100 * i,
                    tokens_out=50 * i,
                )

            # Añadir una iteración NO rechazada (accepted=1) — no debe aparecer
            await conn.execute("""
                INSERT INTO llm_iterations
                    (run_id, iteration, strategy_name, yaml_content, passes_filters, created_at, accepted)
                VALUES ('run_enrich', 99, 'passed_strat', '', 1, '2026-01-01T00:00:00+00:00', 1)
            """)
            await conn.commit()

            rejected = await storage.get_rejected_strategies("run_enrich")

        return rejected

    rejected = asyncio.run(_run())

    # Solo 3 rechazos, no el accepted=1
    assert len(rejected) == 3, f"Esperados 3 rechazos, got {len(rejected)}"

    for item in rejected:
        # Campos obligatorios presentes
        assert "raw_yaml" in item
        assert "rejection_layer" in item
        assert "rejection_details" in item
        assert "attempt_number" in item
        assert "timestamp" in item
        # Campos que pueden ser None sin crashear
        assert "archetype_assigned" in item  # None por defecto
        assert "llm_provider" in item        # None por defecto

        # rejection_details debe estar deserializado (dict), no string
        details = item["rejection_details"]
        assert isinstance(details, dict), (
            f"rejection_details debe ser dict, got {type(details).__name__!r}: {details!r}"
        )
        assert "layer" in details
        assert "summary" in details
        assert "payload" in details

    # Verificar contenido del rechazo archetype (ítem 2, iteration=2)
    archetype_item = next(x for x in rejected if x["rejection_layer"] == "archetype")
    d = archetype_item["rejection_details"]
    assert d["layer"] == "archetype"
    assert "[RA01]" in d["summary"]
    payload = d["payload"]
    assert isinstance(payload, list)
    p0 = payload[0]
    assert p0["required_family_missing"] == "orderflow_momentum"
    assert p0["required_role_missing"] is None
    assert p0["required_slot_description"] == "Delta acumulado o ratio en timeframe rápido"

    # Verificar que accepted=1 no está en la lista
    accepted_items = [x for x in rejected if x.get("accepted", 0) == 1]
    assert not accepted_items, "La iteración aceptada no debe aparecer en get_rejected_strategies"

    # Ejemplo real deserialized para documentación
    print("\n─── Ejemplo rejection_details deserialized (archetype) ───")
    import json as _json
    print(_json.dumps(archetype_item, indent=2, default=str))

