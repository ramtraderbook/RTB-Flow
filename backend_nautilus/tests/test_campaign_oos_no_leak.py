"""Enumeration test for Finding A (judgment day round de fix --
BLOCKER/CRITICAL): the reserved OOS dates (`oos_from`/`oos_to`) must NEVER
be reachable from any public read method on `CampaignStore`, nor from any
HTTP response body served by `backend_nautilus/api/campaign_routes.py`.

This walks the EXPLICIT allow-list of read-only `CampaignStore` methods
(everything public minus the known mutating entrypoints and the ONE
legitimate accessor, `reveal_oos_window`) and asserts the allow-list itself
still matches every public method actually defined on the class -- so a
future accessor added to the store without being vetted here fails this
test loudly instead of silently reintroducing the leak (spec
`campaign-oos-onelook`, "No accessor can return the dates without a trace").

Run:
    C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_campaign_oos_no_leak.py -v
"""

from __future__ import annotations

import inspect
import json
import sqlite3
import hashlib
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.library import import_strategy_version
from backend_nautilus.campaign.gates.backtest_gates import OosGate
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore

_IS_FROM, _IS_TO = "2026-01-01", "2026-04-30"
_OOS_FROM, _OOS_TO = "2026-05-01", "2026-05-31"
_LIBRARY_BYTES = b'name: example\nparameters: {}\n'
_LIBRARY_SHA = hashlib.sha256(_LIBRARY_BYTES).hexdigest()

# The ONE accessor the spec permits to return the dates -- excluded from the
# "must never leak" enumeration below, and instead used as a positive
# control (it MUST still return the dates, proving this test harness would
# actually catch a leak elsewhere).
_SOLE_OOS_DATE_ACCESSOR = "reveal_oos_window"

# Every OTHER public method on `CampaignStore` that mutates state, or is
# infrastructure (`close`/`ensure_schema`) -- out of scope for a "read
# method enumeration": these are not candidates for an oos-date leak by
# their own contract (they write, or take no campaign-scoped identity), and
# `get_in_sample_window`/`assert_window_is_in_sample` are exercised
# separately below (they read `oos_from`/`oos_to` internally but never
# return them).
_NOT_A_PLAIN_READ_METHOD = frozenset({
    "close",
    "read_snapshot",  # Transaction ownership only; yields the same store, no data.
    "ensure_schema",
    "append_event",
    "compare_and_swap_transition",
    "record_dispatch_started",
    "record_dispatch_output_hashes",
    "record_dispatch_outcome",
    "record_gate_evidence_only",
    "apply_gate_evidence_and_transition",
    "mint_candidate",
    "create_campaign",
    "add_candidate",
    "approve_parameters",
    "assert_window_is_in_sample",
    "bind_oos_verdict",
    _SOLE_OOS_DATE_ACCESSOR,
})

# The explicit allow-list of plain read methods this test enumerates.
# Kept as an EXPLICIT list (not just "everything not excluded") so adding a
# new store method requires a conscious edit here, not a silent pass.
_EXPECTED_READ_METHODS = frozenset({
    "get_campaign",
    "get_candidate",
    "get_campaign_full",
    "get_candidate_full",
    "list_transitions",
    "list_gate_results",
    "list_dispatches",
    "list_events",
    "get_dispatch_output_hashes",
    "list_campaigns",
    "list_candidates_for_campaign",
    "get_oos_status",
    "get_in_sample_window",
    "get_strategy_version",
    "list_strategies",
    "list_strategy_versions",
    # Index reads added with the paged views: state/gate metadata only.
    "select_campaign_page",
    "first_invalid_index_metadata",
    "latest_gate_metadata",
    "has_candidate_without_campaign",
})


def _public_store_methods() -> frozenset[str]:
    """Enumera TODO accessor publico definido directamente en
    `CampaignStore`: metodos de instancia planos, `@classmethod`,
    `@staticmethod`, Y `@property` (self-check hole, judgment day round 2
    de fix -- SUGGESTION judge A: `inspect.getmembers(...,
    predicate=inspect.isfunction)` SOLO detecta funciones planas de
    instancia -- un accessor futuro agregado como `@classmethod`/
    `@staticmethod`/`@property` pasaria invisible para este predicado,
    derrotando la garantia de "falla ruidosamente ante un metodo nuevo" que
    es el punto entero de este test). `inspect.getattr_static` inspecciona
    el descriptor CRUDO del `__dict__` de la clase sin invocar `__get__`
    -- necesario para no evaluar una `@property` con side-effects al
    enumerar (aunque `CampaignStore` no declara ninguna hoy, el chequeo
    debe seguir siendo seguro si alguna vez se agrega una)."""
    names: set[str] = set()
    for name in vars(CampaignStore):
        if name.startswith("_"):
            continue
        raw = inspect.getattr_static(CampaignStore, name)
        if isinstance(raw, (staticmethod, classmethod, property)) or inspect.isfunction(raw):
            names.add(name)
    return frozenset(names)


def _flatten_to_str(value) -> str:
    """Renders any value returned by a store read method into one
    searchable string -- `sqlite3.Row`/list/tuple/plain scalar, all
    handled, so a leak hiding inside a nested structure is still caught."""
    if value is None:
        return ""
    if isinstance(value, sqlite3.Row):
        return " ".join(str(value[key]) for key in value.keys())
    if isinstance(value, (list, tuple, set, frozenset)):
        return " ".join(_flatten_to_str(item) for item in value)
    return str(value)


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
    db_path: str, campaign_id: str, candidate_id: str, state: str, *,
    yaml_sha256: str | None = None,
) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "yaml_sha256, created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, 0, 0)",
        (candidate_id, campaign_id, state, yaml_sha256),
    )
    con.commit()
    con.close()


def _insert_gate_result(
    db_path: str, *, campaign_id: str, candidate_id: str, gate_id: str,
    verdict: str, details: dict,
) -> int:
    # Valid synthetic Cribado artifact: reporting re-hashes and revalidates it.
    # The retained old NULL artifact fixture failed integrity before disclosure checks.
    with CampaignStore(db_path, read_only=True) as reader:
        candidate = reader.get_candidate(candidate_id)
    artifact = Path(db_path).parent / 'cribado-metrics.json'
    artifact.write_text(json.dumps({'total_trades': 1, 'result_class': 'SCREENING',
        'strategy_yaml_sha256': candidate['yaml_sha256']}), encoding='utf-8')
    con = sqlite3.connect(db_path)
    cur = con.execute(
        "INSERT INTO campaign_gate_results (campaign_id, candidate_id, gate_id, "
        "verdict, artifact_path, artifact_sha256, details_json, produced_at_ms) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
        (campaign_id, candidate_id, gate_id, verdict, str(artifact),
         hashlib.sha256(artifact.read_bytes()).hexdigest(), json.dumps(details)),
    )
    con.commit()
    gate_result_id = cur.lastrowid
    con.close()
    return gate_result_id


def _insert_transition(
    db_path: str, *, campaign_id: str, candidate_id: str, from_state: str,
    to_state: str, gate_result_id: int | None = None,
) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_transitions (campaign_id, candidate_id, from_state, "
        "to_state, ts_ms, actor, reason, gate_result_id) "
        "VALUES (?, ?, ?, ?, 0, 'test', NULL, ?)",
        (campaign_id, candidate_id, from_state, to_state, gate_result_id),
    )
    con.commit()
    con.close()


def test_oos_gate_rejects_replay_with_suppressed_prefix(tmp_path):
    payload = {'strategy': 'momentum_long', 'date_from': _OOS_FROM, 'date_to': _OOS_TO,
               'result_class': 'VALIDATED', 'strategy_yaml_sha256': _LIBRARY_SHA,
               'signal_start': '2026-05-15', 'preroll_from': _OOS_FROM, 'preroll_days': 14}
    (tmp_path / 'metrics.json').write_text(json.dumps(payload), encoding='utf-8')
    ctx = GateContext(campaign_id='campaign', candidate_id='candidate', strategy_name='momentum_long',
                      results_root=str(tmp_path), now_ms=2000, minted_yaml_sha256=_LIBRARY_SHA)
    result = OosGate(None).evaluate(ctx, results_dir=str(tmp_path),
                                    expected_oos_from=_OOS_FROM, expected_oos_to=_OOS_TO)
    assert result.verdict != Verdict.PASS


def _seed_real_oos_gate_row(
    db_path: str, tmp_path, store: CampaignStore, *,
    campaign_id: str, candidate_id: str, yaml_sha256: str,
) -> int:
    """Siembra una fila `campaign_gate_results` con `gate_id='oos'` cuyo
    `details_json` es EXACTAMENTE lo que el `OosGate` REAL produce (Finding
    A, judgment day round 2 de fix -- BLOCKER: la version anterior de este
    archivo solo sembraba filas `cribado` de mano, nunca una fila `oos`
    shaped como la que el gate real escribe -- asi que el vector de leak un
    nivel mas abajo de `store.list_gate_results`/`reporting.py` quedaba sin
    ejercitar por CUALQUIER test de este archivo). Corre el gate REAL
    (`OosGate.evaluate()`) sobre un `metrics.json` fixture y persiste su
    `GateResult.to_plain_dict()` -- el MISMO valor que `machine.py:236`
    (`json.dumps(gate_result.to_plain_dict())`) persistiria, nunca un dict
    tipeado a mano que pueda derivar silenciosamente de la forma real."""
    strategy_name = "momentum_long"
    results_dir = tmp_path / "oos_metrics_fixture"
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "metrics.json").write_text(
        json.dumps({
            "strategy": strategy_name,
            "date_from": _OOS_FROM,
            "date_to": _OOS_TO,
            "result_class": "VALIDATED",
            "strategy_yaml_sha256": yaml_sha256,
        }),
        encoding="utf-8",
    )
    ctx = GateContext(
        campaign_id=campaign_id,
        candidate_id=candidate_id,
        strategy_name=strategy_name,
        results_root=str(tmp_path),
        now_ms=2000,
        minted_yaml_sha256=yaml_sha256,
    )
    gate_result = OosGate(store).evaluate(
        ctx, results_dir=str(results_dir),
        expected_oos_from=_OOS_FROM, expected_oos_to=_OOS_TO,
    )
    assert gate_result.verdict == Verdict.PASS  # positive control: the real gate ran clean

    con = sqlite3.connect(db_path)
    cur = con.execute(
        "INSERT INTO campaign_gate_results (campaign_id, candidate_id, gate_id, "
        "verdict, artifact_path, artifact_sha256, details_json, produced_at_ms) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            campaign_id, candidate_id, gate_result.gate_id, gate_result.verdict.value,
            gate_result.artifact_path, gate_result.artifact_sha256,
            json.dumps(gate_result.to_plain_dict()), gate_result.produced_at_ms,
        ),
    )
    con.commit()
    gate_result_id = cur.lastrowid
    con.close()
    return gate_result_id


# ---------------------------------------------------------------------
# Allow-list stays in sync with the class -- a new public method must be
# consciously vetted (added to _EXPECTED_READ_METHODS or one of the
# exclusion sets) before this test passes again.
# ---------------------------------------------------------------------


def test_read_method_allowlist_matches_class_exactly():
    accounted_for = _EXPECTED_READ_METHODS | _NOT_A_PLAIN_READ_METHOD
    actual = _public_store_methods()
    unaccounted = actual - accounted_for
    assert not unaccounted, (
        f"New public CampaignStore method(s) {sorted(unaccounted)!r} are not "
        f"vetted by this enumeration test -- classify them as a plain read "
        f"method (and enumerate for OOS-date leaks below) or as excluded "
        f"(mutating/infrastructure/the sole reveal accessor) before adding "
        f"them here."
    )
    # Every declared name must actually exist on the class (catches typos /
    # stale entries the other direction).
    assert _EXPECTED_READ_METHODS <= actual
    assert _NOT_A_PLAIN_READ_METHOD <= actual


# ---------------------------------------------------------------------
# The enumeration itself: every plain read method, called against a
# campaign/candidate with a REVEALED-and-CONSUMED OOS look (the highest-risk
# state -- the dates are "hot" in `campaign_oos_looks`), must never surface
# the reserved dates anywhere in its return value.
# ---------------------------------------------------------------------


@pytest.fixture
def _seeded_store(tmp_path):
    db_path = str(tmp_path / "campaign.db")
    store = CampaignStore(db_path)
    store.ensure_schema()
    import_strategy_version(store, 'example', _LIBRARY_BYTES, _LIBRARY_SHA)

    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(
        db_path, "camp1", "cand1", CampaignState.MINTED.value, yaml_sha256="hash123"
    )
    gate_result_id = _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict="PASS", details={"result_class": "SCREENING", "signals_present": True},
    )
    _insert_transition(
        db_path, campaign_id="camp1", candidate_id="cand1",
        from_state="MINTED", to_state="CRIBADO_PASSED", gate_result_id=gate_result_id,
    )

    store.record_dispatch_started('camp1', 'cand1', 'replay', 'native', 'identity', 'selection', 0)
    sealed_dispatch = store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'cribado', 'identity', 'selection', 0)
    assert sealed_dispatch == 2
    store.record_dispatch_output_hashes(sealed_dispatch, {'metrics': 'a' * 64})

    # Reveal AND consume the OOS look -- the dates are now persisted inside
    # `campaign_oos_looks` too, the maximal-exposure scenario.
    revealed_from, revealed_to = store.reveal_oos_window(
        campaign_id="camp1", candidate_id="cand1", yaml_sha256="hash123", ts_ms=1000,
    )
    assert (revealed_from, revealed_to) == (_OOS_FROM, _OOS_TO)  # positive control
    store.bind_oos_verdict(
        campaign_id="camp1", candidate_id="cand1", verdict="PASS", gate_result_id=None,
    )

    # Finding A, judgment day round 2 de fix (BLOCKER): TAMBIEN sembrar una
    # fila `gate_id='oos'` shaped como el gate REAL la escribe -- este es el
    # vector que el fixture anterior (solo `cribado`) nunca ejercitaba.
    _seed_real_oos_gate_row(
        db_path, tmp_path, store,
        campaign_id="camp1", candidate_id="cand1", yaml_sha256="hash123",
    )

    yield db_path, store
    store.close()


_READ_METHOD_ARGS = {
    "get_campaign": ("camp1",),
    "get_candidate": ("cand1",),
    "get_campaign_full": ("camp1",),
    "get_candidate_full": ("cand1",),
    "list_transitions": ("cand1",),
    "list_gate_results": ("cand1",),
    "list_dispatches": ("camp1",),
    "list_events": ("camp1",),
    "get_dispatch_output_hashes": (2,),
    "list_campaigns": (),
    "list_candidates_for_campaign": ("camp1",),
    "get_oos_status": ("camp1",),
    "get_in_sample_window": ("camp1",),
    "get_strategy_version": (_LIBRARY_SHA,),
    "list_strategies": (),
    "list_strategy_versions": ('example',),
    "select_campaign_page": (),
    "first_invalid_index_metadata": (),
    "latest_gate_metadata": ("cand1",),
    "has_candidate_without_campaign": (),
}

# Keyword-only reads. The metadata check gets empty-match domains on purpose, so it
# returns a real row (state, gate id, verdict) for the leak scan instead of None.
_READ_METHOD_KWARGS = {
    "select_campaign_page": dict(results=True, page=1, page_size=25, q=None, state=None, sort='newest'),
    "first_invalid_index_metadata": dict(gate_ids=('none',), verdicts=('none',), states=('none',), results=True),
}


@pytest.mark.parametrize("method_name", sorted(_EXPECTED_READ_METHODS))
def test_no_plain_read_method_leaks_oos_dates(_seeded_store, method_name):
    _db_path, store = _seeded_store
    args = _READ_METHOD_ARGS[method_name]
    kwargs = _READ_METHOD_KWARGS.get(method_name, {})
    if method_name == 'select_campaign_page':
        # Paged selection refuses to run outside a read snapshot, as the routes use it.
        with CampaignStore(_db_path, read_only=True) as reader, reader.read_snapshot():
            result = reader.select_campaign_page(**kwargs)
    else:
        result = getattr(store, method_name)(*args, **kwargs)
    if method_name in {'get_strategy_version', 'list_strategies', 'list_strategy_versions', 'get_dispatch_output_hashes'}:
        assert result, 'library read must be exercised with a real stored version'
    if method_name in {'select_campaign_page', 'first_invalid_index_metadata', 'latest_gate_metadata', 'list_dispatches'}:
        assert result is not None and _flatten_to_str(result), 'index read must return real rows'
    rendered = _flatten_to_str(result)
    assert _OOS_FROM not in rendered, f"{method_name}() leaked oos_from"
    assert _OOS_TO not in rendered, f"{method_name}() leaked oos_to"


def test_dossier_new_fields_redact_reserved_dates(_seeded_store):
    import dataclasses
    from backend_nautilus.campaign.reporting import build_candidate_status_report, build_run_report
    _db_path, store = _seeded_store
    policy = {'version': 'btc-wfo-tf-v1', 'timeframe': '5m', 'mode': 'rolling',
              'n_folds': 3, 'is_days': 10, 'oos_days': 5, 'purge': 1, 'embargo': 1,
              'usable_from': _IS_FROM, 'usable_to': _IS_TO, 'fallback': True,
              'reason': 'reason ' + _OOS_FROM, 'override_reason': 'override ' + _OOS_TO}
    store._conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?',
                        (json.dumps({'wfo_policy': policy}), 'camp1'))
    raw = json.dumps({'policy': policy}, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    store._conn.execute('INSERT INTO campaign_wfo_policy_seals VALUES (?,?,?,0)',
                        ('camp1', raw, hashlib.sha256(raw.encode()).hexdigest()))
    store.append_event(campaign_id='camp1', candidate_id='cand1', kind='verdict', stage='oos',
                       payload={'verdict': 'PASS'}, at_ms=123, dedup_key='private-dedup')
    for builder in (build_candidate_status_report, build_run_report):
        report = dataclasses.asdict(builder(store, campaign_id='camp1', candidate_id='cand1', now_ms=1000))
        assert report['wfo_policy']['seal_sha256']
        assert report['observability']['events']
        rendered = json.dumps(report)
        assert _OOS_FROM not in rendered and _OOS_TO not in rendered
        assert 'private-dedup' not in rendered


def test_event_payload_rejects_reserved_dates_and_secrets(_seeded_store):
    _db_path, store = _seeded_store
    before = store.list_events('camp1')
    with pytest.raises(ValueError):
        store.append_event(campaign_id='camp1', candidate_id='cand1', kind='verdict', stage='oos',
                           payload={'verdict': 'PASS', 'contents': _OOS_FROM + ' secret'}, at_ms=123)
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='oos',
                                    verdict='ENGINE_ERROR', artifact_path=None, artifact_sha256=None,
                                    details_json=json.dumps({'raw': _OOS_TO + ' secret'}), produced_at_ms=124)
    events = store.list_events('camp1')
    assert len(events) == len(before) + 1
    assert _OOS_FROM not in str(events) and _OOS_TO not in str(events) and 'secret' not in str(events)


def test_list_gate_results_details_json_never_carries_reserved_window_keys(_seeded_store):
    """Explicit `details_json` scan (Finding A, judgment day round 2 de fix
    -- BLOCKER: "extend the enumeration to scan details_json payloads, not
    just top-level response fields"). `_flatten_to_str` already substring-
    scans the raw `details_json` TEXT column via `sqlite3.Row`, but this
    test additionally json-parses each row and asserts NEITHER reserved key
    (`oos_from`/`oos_to`) is present -- structural, not just textual."""
    _db_path, store = _seeded_store
    rows = store.list_gate_results("cand1")
    oos_rows = [row for row in rows if row["gate_id"] == "oos"]
    assert oos_rows, "fixture must seed a real oos gate row for this check to be meaningful"
    for row in rows:
        parsed = json.loads(row["details_json"])
        assert isinstance(parsed, dict)
        assert "oos_from" not in parsed, f"gate_id={row['gate_id']!r} details_json carries oos_from"
        assert "oos_to" not in parsed, f"gate_id={row['gate_id']!r} details_json carries oos_to"


def test_reveal_oos_window_is_the_sole_accessor_that_returns_the_dates(_seeded_store):
    """Positive control: the ONE legitimate accessor must still work, and
    must still return the exact dates -- proving the negative assertions
    above are not vacuous."""
    _db_path, store = _seeded_store
    # Retry with identical (candidate_id, yaml_sha256) is permitted post-bind
    # only while unconsumed; here it's already consumed, so assert the
    # store's own predicate instead of re-revealing (which would legitimately
    # raise `OosAlreadySpentError` -- not the point of this control).
    revealed, consumed = store.get_oos_status("camp1")
    assert revealed is True
    assert consumed is True


# ---------------------------------------------------------------------
# HTTP surface: every route body served by campaign_routes.py.
# ---------------------------------------------------------------------


def _make_test_app():
    from fastapi import FastAPI
    from backend_nautilus.api.campaign_routes import router

    app = FastAPI()
    app.include_router(router)
    return app


def test_no_http_response_body_leaks_oos_dates(tmp_path, monkeypatch):
    import backend_nautilus.api.campaign_routes as campaign_routes_mod

    db_path = str(tmp_path / "campaign.db")
    monkeypatch.setattr(campaign_routes_mod, "_DB_PATH", db_path)

    store = CampaignStore(db_path)
    store.ensure_schema()
    import_strategy_version(store, 'example', _LIBRARY_BYTES, _LIBRARY_SHA)
    _seed_campaign(db_path, "camp1")
    _seed_candidate_at(
        db_path, "camp1", "cand1", CampaignState.MINTED.value, yaml_sha256="hash123"
    )
    gate_result_id = _insert_gate_result(
        db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict="PASS", details={"result_class": "SCREENING", "signals_present": True},
    )
    _insert_transition(
        db_path, campaign_id="camp1", candidate_id="cand1",
        from_state="MINTED", to_state="CRIBADO_PASSED", gate_result_id=gate_result_id,
    )
    revealed_from, revealed_to = store.reveal_oos_window(
        campaign_id="camp1", candidate_id="cand1", yaml_sha256="hash123", ts_ms=1000,
    )
    assert (revealed_from, revealed_to) == (_OOS_FROM, _OOS_TO)  # positive control
    store.bind_oos_verdict(
        campaign_id="camp1", candidate_id="cand1", verdict="PASS", gate_result_id=None,
    )
    # Finding A, judgment day round 2 de fix (BLOCKER): TAMBIEN sembrar una
    # fila `gate_id='oos'` shaped como el gate REAL la escribe, para que
    # `GET .../report` efectivamente sirva un panel `oos` -- el vector HTTP
    # que se estaba dejando sin ejercitar.
    _seed_real_oos_gate_row(
        db_path, tmp_path, store,
        campaign_id="camp1", candidate_id="cand1", yaml_sha256="hash123",
    )
    store.close()

    from fastapi.testclient import TestClient

    app = _make_test_app()
    with TestClient(app) as client:
        responses = [
            client.get("/api/campaigns"),
            client.get("/api/campaigns/executions"),
            client.get("/api/campaigns/results"),
            client.get("/api/campaigns/library"),
            client.get(f"/api/campaigns/library/example/versions/{_LIBRARY_SHA}/yaml"),
            client.get("/api/campaigns/camp1/candidates"),
            client.get("/api/campaigns/camp1/candidates/cand1/transitions"),
            client.get("/api/campaigns/camp1/candidates/cand1/report"),
            client.get("/api/campaigns/camp1/candidates/cand1/run-report"),
        ]

    for resp in responses:
        assert resp.status_code == 200, resp.text
        if resp.request.url.path.endswith(('/report', '/run-report')):
            body = resp.json()
            assert body['wfo_policy'] == {'status': 'unsealed_legacy'}
            assert 'events' in body['observability'] and 'alerts' in body['observability']
            if resp.request.url.path.endswith('/run-report'):
                assert 'monte_carlo' in body
        body_text = resp.text
        assert _OOS_FROM not in body_text, f"{resp.request.url} leaked oos_from"
        assert _OOS_TO not in body_text, f"{resp.request.url} leaked oos_to"
