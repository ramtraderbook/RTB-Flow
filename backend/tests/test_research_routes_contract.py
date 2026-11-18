"""Contract/smoke tests for `backend/api/research_routes.py` (Batch 3).

FastAPI `TestClient` against a minimal app with ONLY `research_router`
mounted — no live server, no real subprocess, no real nautilus venv, no
real cache/data. `_app_state` is a plain `SimpleNamespace`/mock double
(mirrors `backend/tests/test_depth_l2_raw_routes.py`'s established pattern).

Covers spec.md "Research API Contract" (documented envelope keys on every
probability-bearing response) and "Live Scenario Classification and
Freshness" (honest degrade when app state/registry snapshot is
stale/unavailable) — without requiring nautilus_trader or real data.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.api.research_routes as research_routes_mod
from backend.api.research_routes import router as research_router
from backend.probability import book_store
from backend.probability.types import (
    Cell,
    CellDescriptives,
    OutcomeStats,
    PriorDayVP,
    ProbabilityBook,
)

STUDY_ID = "B"


def _today_expected_d1_str() -> str:
    """Today's true D-1 (UTC), matching `live_context._expected_prior_day_str`
    — JD Round 1 FIX 1: the live board now classifies against a book's OWN
    `live_prior_day_vp.source_date`, which must equal this for the book to
    be considered fresh (non-degraded)."""
    return (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()


@pytest.fixture()
def app() -> FastAPI:
    _app = FastAPI()
    _app.include_router(research_router)
    return _app


@pytest.fixture()
def client(app: FastAPI):
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture(autouse=True)
def reset_research_components():
    yield
    research_routes_mod.set_research_components(None)


@pytest.fixture(autouse=True)
def isolate_books_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate `book_store`'s DEFAULT_BOOKS_DIR (a CWD-relative Path) under a
    throwaway tmp dir for every test — never touch the real
    `data/probability_books/` on disk."""
    monkeypatch.chdir(tmp_path)
    yield


def _make_book(
    book_id_suffix: str = "aaaaaaaa",
    *,
    live_prior_day_vp: PriorDayVP | None = "DEFAULT",  # sentinel: "today's real D-1", vah=100/val=90/vpoc=95
) -> ProbabilityBook:
    """A minimal, real Study B-shaped book: one OK cell (unconditional,
    ABOVE_PRIOR_VAH) + one stratified OK cell (volume_z=high) + one
    INSUFFICIENT_DATA cell — enough to exercise full-disclosure + matching.

    JD Round 1 FIX 1: `live_prior_day_vp` defaults to a FRESH (today's real
    D-1) VA matching `_fresh_live_state`'s intended ABOVE_PRIOR_VAH
    classification (vah=100/val=90/vpoc=95) — pass `None` explicitly to
    build a book with NO `live_prior_day_vp` (pre-fix book), or a custom
    `PriorDayVP` to test staleness."""
    if live_prior_day_vp == "DEFAULT":
        live_prior_day_vp = PriorDayVP(
            vah=100.0, val=90.0, vpoc=95.0, source_date=_today_expected_d1_str()
        )
    ok_cell = Cell(
        cell_key="ABOVE_PRIOR_VAH::break_only_one_va_extreme",
        filters={"opening_context": "ABOVE_PRIOR_VAH", "outcome_key": "break_only_one_va_extreme"},
        n=60,
        outcomes=OutcomeStats(p_hat=0.62, ci_low=0.49, ci_high=0.74, method="wilson", n_success=37),
        descriptives=CellDescriptives.empty(),
        status="OK",
    )
    stratified_cell = Cell(
        cell_key="ABOVE_PRIOR_VAH::break_only_one_va_extreme::volume_z=high",
        filters={
            "opening_context": "ABOVE_PRIOR_VAH",
            "outcome_key": "break_only_one_va_extreme",
            "volume_z_bucket": "high",
        },
        n=55,
        outcomes=OutcomeStats(p_hat=0.71, ci_low=0.58, ci_high=0.82, method="wilson", n_success=39),
        descriptives=CellDescriptives.empty(),
        status="OK",
    )
    thin_cell = Cell(
        cell_key="BELOW_PRIOR_VAL::break_both",
        filters={"opening_context": "BELOW_PRIOR_VAL", "outcome_key": "break_both"},
        n=5,
        outcomes=OutcomeStats.insufficient(),
        descriptives=CellDescriptives.empty(),
        status="INSUFFICIENT_DATA",
    )
    return ProbabilityBook(
        book_id=f"{STUDY_ID}__2026-01-01_2026-03-31__{book_id_suffix}",
        study_id=STUDY_ID,
        study_version="1.0.0",
        symbol="BTCUSDT",
        built_at="2026-03-31T23:59:59+00:00",
        data_range="2026-01-01_2026-03-31",
        code_hash="deadbeefcafefeed",
        feature_hash="feedfacefeedface",
        calendar_config={"ib_minutes": 60, "overnight_minutes": 480, "gap_reference": "prior_utc_close"},
        min_n=50,
        cells=[ok_cell, stratified_cell, thin_cell],
        global_notes=[],
        live_prior_day_vp=live_prior_day_vp,
    )


def _fresh_live_state(*, opening_price: float, volume_z: float | None = 1.2) -> SimpleNamespace:
    """A fake runtime State exposing exactly what `_build_live_context`
    reads: `signal_engine.freshness`, `indicator_registry`, `last_price`.

    JD Round 1 FIX 1: `vah_1D`/`val_1D`/`vpoc_1D` are NO LONGER read by
    `classify_live_context` (that was the CRITICAL bug) — the prior-day VA
    now comes from a saved `ProbabilityBook.live_prior_day_vp` instead (see
    `_make_book`'s default). Kept here (unused) only as a regression
    tripwire — if a future change starts reading them again, these stale
    registry values would silently corrupt the classification."""
    general_module = MagicMock()
    general_module.get_all_values.return_value = {
        "vah_1D": 100.0, "val_1D": 90.0, "vpoc_1D": 95.0,
        "volume_5m_zscore": volume_z,
    }
    orderflow_module = MagicMock()
    orderflow_module.get_all_values.return_value = {"delta_history_5m": []}

    registry = MagicMock()
    registry.get_module.side_effect = lambda name: {
        "general": general_module, "orderflow": orderflow_module,
    }.get(name)

    freshness = MagicMock()
    freshness.has_critical_stale.return_value = (False, [])

    return SimpleNamespace(
        symbol="btcusdt",
        last_price=opening_price,
        signal_engine=SimpleNamespace(freshness=freshness),
        indicator_registry=registry,
        db=None,
    )


# ── /studies ─────────────────────────────────────────────────────────────

def test_studies_lists_registered_study_b(client):
    resp = client.get("/api/research/studies")
    assert resp.status_code == 200
    body = resp.json()
    assert "disclaimer" in body and body["disclaimer"]
    ids = [s["id"] for s in body["studies"]]
    assert STUDY_ID in ids


# ── /books (honest empty + roundtrip) ───────────────────────────────────

def test_books_list_honest_empty_without_db_or_books(client):
    resp = client.get("/api/research/books", params={"study_id": STUDY_ID})
    assert resp.status_code == 200
    body = resp.json()
    assert body["books"] == []
    assert "disclaimer" in body


def test_books_get_unknown_book_id_returns_404(client):
    resp = client.get(f"/api/research/books/{STUDY_ID}__unknown__deadbeef")
    assert resp.status_code == 404


def test_books_latest_returns_404_when_none_built(client):
    resp = client.get("/api/research/books/latest", params={"study_id": STUDY_ID})
    assert resp.status_code == 404


def test_books_roundtrip_get_and_latest(client):
    book = _make_book()
    book_store.save_book(book)

    resp = client.get(f"/api/research/books/{book.book_id}")
    assert resp.status_code == 200
    body = resp.json()
    for key in ("book_id", "study_id", "study_version", "data_range", "cells", "pagination", "disclaimer"):
        assert key in body
    assert body["book_id"] == book.book_id
    assert body["pagination"]["total_cells"] == 3

    resp_latest = client.get("/api/research/books/latest", params={"study_id": STUDY_ID})
    assert resp_latest.status_code == 200
    assert resp_latest.json()["book_id"] == book.book_id

    resp_list = client.get("/api/research/books", params={"study_id": STUDY_ID})
    assert resp_list.status_code == 200
    listed_ids = [e["book_id"] for e in resp_list.json()["books"]]
    assert book.book_id in listed_ids


def test_books_get_pagination(client):
    book = _make_book()
    book_store.save_book(book)

    resp = client.get(f"/api/research/books/{book.book_id}", params={"page": 1, "page_size": 2})
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["cells"]) == 2
    assert body["pagination"] == {"page": 1, "page_size": 2, "total_cells": 3}


def test_books_list_uses_db_index_when_available(client):
    class _FakeDB:
        async def load_probability_books_index(self, study_id):
            return [
                {
                    "book_id": "B__2026-01-01_2026-01-31__11112222",
                    "study_id": study_id, "study_version": "1.0.0", "symbol": "BTCUSDT",
                    "built_at": "2026-01-31T23:59:59+00:00", "data_range": "2026-01-01_2026-01-31",
                    "code_hash": "11112222", "feature_hash": "aaaa", "min_n": 50,
                    "book_path": "data/probability_books/B/x.json", "created_at": 1,
                }
            ]

    research_routes_mod.set_research_components(SimpleNamespace(db=_FakeDB()))
    resp = client.get("/api/research/books", params={"study_id": STUDY_ID})
    assert resp.status_code == 200
    books = resp.json()["books"]
    assert len(books) == 1
    assert books[0]["book_id"] == "B__2026-01-01_2026-01-31__11112222"


# ── /cells/{study_id}/{cell_key} ────────────────────────────────────────

def test_cell_endpoint_full_disclosure_envelope(client):
    book = _make_book()
    book_store.save_book(book)

    resp = client.get(f"/api/research/cells/{STUDY_ID}/ABOVE_PRIOR_VAH::break_only_one_va_extreme")
    assert resp.status_code == 200
    body = resp.json()
    for key in ("p_hat", "n", "n_success", "ci", "status", "study_version", "data_range", "disclaimer"):
        assert key in body, f"missing {key!r} in cell envelope: {body}"
    assert body["p_hat"] == pytest.approx(0.62)
    assert body["n"] == 60
    # JD (spe-ui-upgrade) FIX U3 — n_success used to be entirely absent from
    # this flat shape, so the "179 de 538" breakdown never rendered live.
    assert body["n_success"] == 37
    assert body["ci"]["low"] == pytest.approx(0.49)
    assert body["status"] == "OK"


def test_cell_endpoint_insufficient_data_never_fabricates_p_hat(client):
    book = _make_book()
    book_store.save_book(book)

    resp = client.get(f"/api/research/cells/{STUDY_ID}/BELOW_PRIOR_VAL::break_both")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "INSUFFICIENT_DATA"
    assert body["p_hat"] is None
    assert body["n_success"] is None


# ── Path traversal sanitization (JD Round 1 FIX 2) ──────────────────────

@pytest.mark.parametrize(
    "book_id",
    [
        "..%2F..%2Fetc%2Fpasswd",  # URL-encoded slash — stays ONE path segment, reaches our validator
        "C%3A%5CWindows%5Cwin.ini",  # encoded "C:\Windows\win.ini"
        "..",
    ],
)
def test_books_get_rejects_path_traversal_book_id(client, book_id):
    resp = client.get(f"/api/research/books/{book_id}")
    # httpx/starlette may normalize a raw "/" or ".." segment before this
    # route is even matched (404) — either way traversal never reaches the
    # filesystem; when it DOES reach our handler it's a 400 from the guard.
    assert resp.status_code in (400, 404)
    if resp.status_code == 400:
        assert "path traversal" in resp.json()["detail"].lower()


def test_books_latest_rejects_path_traversal_study_id(client):
    resp = client.get("/api/research/books/latest", params={"study_id": "../../etc"})
    assert resp.status_code == 400


def test_books_list_rejects_path_traversal_study_id(client):
    resp = client.get("/api/research/books", params={"study_id": "..\\..\\secrets"})
    assert resp.status_code == 400


def test_cell_endpoint_rejects_path_traversal_study_id(client):
    # httpx normalizes %2F-decoded dot-segments before the request is even
    # sent, so this may resolve to a route mismatch (404) instead of
    # reaching our handler's 400 — either way the traversal never succeeds.
    resp = client.get("/api/research/cells/..%2F..%2Fetc/some_cell_key")
    assert resp.status_code in (400, 404)
    if resp.status_code == 400:
        assert "path traversal" in resp.json()["detail"].lower()


def test_cell_endpoint_rejects_path_traversal_cell_key(client):
    resp = client.get(f"/api/research/cells/{STUDY_ID}/..%2F..%2Fetc%2Fpasswd")
    assert resp.status_code in (400, 404)
    if resp.status_code == 400:
        assert "disallowed path characters" in resp.json()["detail"].lower()


def test_cell_endpoint_404_no_book(client):
    resp = client.get(f"/api/research/cells/{STUDY_ID}/anything")
    assert resp.status_code == 404


def test_cell_endpoint_404_unknown_cell_key(client):
    book = _make_book()
    book_store.save_book(book)
    resp = client.get(f"/api/research/cells/{STUDY_ID}/does_not_exist")
    assert resp.status_code == 404


# ── /live/context, /live/scenarios ──────────────────────────────────────

def test_live_context_503_when_app_state_unset(client):
    resp = client.get("/api/research/live/context")
    assert resp.status_code == 503


def test_live_scenarios_503_when_app_state_unset(client):
    resp = client.get("/api/research/live/scenarios")
    assert resp.status_code == 503


def test_live_context_degrades_honestly_when_stale(client):
    freshness = MagicMock()
    freshness.has_critical_stale.return_value = (True, ["aggTrade"])
    state = SimpleNamespace(
        symbol="btcusdt", last_price=101.0,
        signal_engine=SimpleNamespace(freshness=freshness),
        indicator_registry=MagicMock(), db=None,
    )
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is True
    assert body["opening_context"] is None
    assert "disclaimer" in body


def test_live_context_fresh_classification_above_vah(client):
    book_store.save_book(_make_book())  # fresh live_prior_day_vp — JD Round 1 FIX 1
    state = _fresh_live_state(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is False
    assert body["opening_context"] == "ABOVE_PRIOR_VAH"
    assert body["price"] == pytest.approx(101.0)


def test_live_context_degrades_honestly_without_a_book(client):
    """JD Round 1 FIX 1: no Study B book at all -> honest degrade, never a
    guessed classification against the (no-longer-trusted) forming vah_1D."""
    state = _fresh_live_state(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is True
    assert body["opening_context"] is None
    assert "live_prior_day_vp" in body["degraded_reason"] or "Probability Book" in body["degraded_reason"]


def test_live_context_degrades_honestly_when_book_prior_vp_is_stale(client):
    """JD Round 1 FIX 1: the book's `live_prior_day_vp.source_date` is NOT
    today's true D-1 (a book that hasn't been refreshed) -> honest degrade
    instead of presenting a mismatched classification/P̂."""
    stale_book = _make_book(
        live_prior_day_vp=PriorDayVP(vah=100.0, val=90.0, vpoc=95.0, source_date="2020-01-01")
    )
    book_store.save_book(stale_book)
    state = _fresh_live_state(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is True
    assert body["opening_context"] is None
    assert "stale" in body["degraded_reason"].lower()


def test_live_context_ignores_forming_vah_1d_registry_key(client):
    """Regression guard for the JD Round 1 CRITICAL bug: even when the
    registry publishes a DIFFERENT (wrong/forming) vah_1D than the book's
    live_prior_day_vp, the live board must classify against the BOOK's
    value, never the registry's."""
    book_store.save_book(_make_book())  # book VA: vah=100/val=90/vpoc=95
    state = _fresh_live_state(opening_price=101.0)
    # Registry publishes a DIFFERENT (forming, TODAY's) VA — must be ignored.
    state.indicator_registry.get_module("general").get_all_values.return_value = {
        "vah_1D": 500.0, "val_1D": 400.0, "vpoc_1D": 450.0, "volume_5m_zscore": 1.2,
    }
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is False
    assert body["prior_vah"] == pytest.approx(100.0)
    assert body["prior_val"] == pytest.approx(90.0)
    assert body["prior_vpoc"] == pytest.approx(95.0)
    assert body["opening_context"] == "ABOVE_PRIOR_VAH"


def test_live_scenarios_matches_saved_book_cell(client):
    book = _make_book()
    book_store.save_book(book)

    state = _fresh_live_state(opening_price=101.0, volume_z=1.2)  # -> "high" bucket
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/scenarios")
    assert resp.status_code == 200
    body = resp.json()
    assert body["context"]["opening_context"] == "ABOVE_PRIOR_VAH"
    assert "disclaimer" in body

    cell_keys = {s["cell_key"]: s for s in body["scenarios"]}
    assert "ABOVE_PRIOR_VAH::break_only_one_va_extreme" in cell_keys
    unconditional = cell_keys["ABOVE_PRIOR_VAH::break_only_one_va_extreme"]
    assert unconditional["confirmation"] == "confirmation-pending"
    for key in ("p_hat", "n", "ci", "status", "study_id", "study_version", "data_range", "disclaimer"):
        assert key in unconditional

    stratified_key = "ABOVE_PRIOR_VAH::break_only_one_va_extreme::volume_z=high"
    assert stratified_key in cell_keys
    assert cell_keys[stratified_key]["confirmation"] == "confirmed"

    # BELOW_PRIOR_VAL cell must NOT show up for an ABOVE_PRIOR_VAH live context.
    assert "BELOW_PRIOR_VAL::break_both" not in cell_keys


def test_live_scenarios_reuses_the_selected_study_b_book(client, monkeypatch):
    book = _make_book()
    calls = []

    async def select(study_id):
        calls.append(study_id)
        return book if len(calls) == 1 else _make_book("different")

    monkeypatch.setattr(research_routes_mod, "_freshest_data_book_for_study", select)
    research_routes_mod.set_research_components(_fresh_live_state(opening_price=101.0))
    response = client.get("/api/research/live/scenarios")
    assert response.status_code == 200
    body = response.json()
    assert body["context"]["prior_vah"] == 100.0
    assert calls == ["B"]
    assert body["scenarios"]
    assert all(entry["book_id"] == book.book_id for entry in body["scenarios"] if entry["study_id"] == "B")


def test_live_scenarios_empty_when_no_book_built(client):
    state = _fresh_live_state(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/scenarios")
    assert resp.status_code == 200
    assert resp.json()["scenarios"] == []


# ── Live board anchor: freshest-DATA book, not most-recently-BUILT/indexed
# (spe-ui-explainers bug repro) ─────────────────────────────────────────────
#
# The CLI miner (`scripts/build_probability_book.py`) and the daily
# `scripts/refresh_probability_books.py` refresh write books straight to
# disk WITHOUT updating the SQLite index — only the API's `POST /books/build`
# job does. A short, stale, API-built demo book that IS indexed used to
# SHADOW a fresh full-range book sitting on disk but never indexed, so the
# live board degraded to STALE even though a current book existed. These
# tests reproduce that exact scenario end-to-end through the router.

def _make_book_variant(
    *,
    book_id_suffix: str,
    data_range: str,
    built_at: str,
    live_prior_day_vp: PriorDayVP | None,
) -> ProbabilityBook:
    """Same minimal single-cell Study B shape as `_make_book`, but with a
    caller-controlled `data_range`/`built_at`/`live_prior_day_vp` — needed to
    build two DISTINCT real on-disk books (a short/stale one and a fresh
    full-range one) for the same `study_id`."""
    ok_cell = Cell(
        cell_key="ABOVE_PRIOR_VAH::break_only_one_va_extreme",
        filters={"opening_context": "ABOVE_PRIOR_VAH", "outcome_key": "break_only_one_va_extreme"},
        n=60,
        outcomes=OutcomeStats(p_hat=0.62, ci_low=0.49, ci_high=0.74, method="wilson", n_success=37),
        descriptives=CellDescriptives.empty(),
        status="OK",
    )
    return ProbabilityBook(
        book_id=f"{STUDY_ID}__{data_range}__{book_id_suffix}",
        study_id=STUDY_ID,
        study_version="1.0.0",
        symbol="BTCUSDT",
        built_at=built_at,
        data_range=data_range,
        code_hash="deadbeefcafefeed",
        feature_hash="feedfacefeedface",
        calendar_config={"ib_minutes": 60, "overnight_minutes": 480, "gap_reference": "prior_utc_close"},
        min_n=50,
        cells=[ok_cell],
        global_notes=[],
        live_prior_day_vp=live_prior_day_vp,
    )


def _fake_db_indexing_only(book: ProbabilityBook):
    """A fake DB whose index carries ONLY `book` — mirrors the real gap: the
    CLI/daily-refresh path never calls `save_probability_book_index`, so
    only API-built books are ever indexed."""
    class _FakeDB:
        async def load_probability_books_index(self, study_id):
            return [
                {
                    "book_id": book.book_id,
                    "study_id": study_id,
                    "study_version": book.study_version,
                    "symbol": book.symbol,
                    "built_at": book.built_at,
                    "data_range": book.data_range,
                    "code_hash": book.code_hash,
                    "feature_hash": book.feature_hash,
                    "min_n": book.min_n,
                    "book_path": str(book_store.book_path(STUDY_ID, book.book_id)),
                    "created_at": 1,
                    "live_prior_day_vp": book.live_prior_day_vp.to_dict(),
                }
            ]

    return _FakeDB()


def test_live_context_freshest_data_book_not_shadowed_by_stale_db_indexed_book(client):
    """The core bug repro: a stale, short, DB-INDEXED demo book must not
    shadow a fresh full-range book that exists ONLY on disk (never
    indexed) — the live board must pick the fresh one and NOT degrade."""
    today_d1 = _today_expected_d1_str()

    stale_demo_book = _make_book_variant(
        book_id_suffix="11112222",
        data_range="2026-05-01_2026-05-31",
        built_at="2026-05-31T23:59:59+00:00",
        live_prior_day_vp=PriorDayVP(vah=500.0, val=400.0, vpoc=450.0, source_date="2026-05-31"),
    )
    book_store.save_book(stale_demo_book)  # real books are always on disk too

    fresh_full_range_book = _make_book_variant(
        book_id_suffix="33334444",
        data_range=f"2020-01-01_{today_d1}",
        built_at=f"{today_d1}T23:59:59+00:00",
        live_prior_day_vp=PriorDayVP(vah=100.0, val=90.0, vpoc=95.0, source_date=today_d1),
    )
    book_store.save_book(fresh_full_range_book)  # on-disk ONLY — never indexed (the bug)

    state = _fresh_live_state(opening_price=101.0)
    state.db = _fake_db_indexing_only(stale_demo_book)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is False
    assert body["prior_vah"] == pytest.approx(100.0)
    assert body["prior_val"] == pytest.approx(90.0)
    assert body["prior_vpoc"] == pytest.approx(95.0)
    assert body["opening_context"] == "ABOVE_PRIOR_VAH"

    # `/books` must ALSO surface the unindexed on-disk book (union fix).
    resp_list = client.get("/api/research/books", params={"study_id": STUDY_ID})
    listed_ids = {e["book_id"] for e in resp_list.json()["books"]}
    assert fresh_full_range_book.book_id in listed_ids
    assert stale_demo_book.book_id in listed_ids


def test_live_scenarios_matches_freshest_book_not_stale_shadow(client):
    """Same repro as above, through `/live/scenarios`: matched cells must
    come from the FRESH book, never the stale DB-indexed one."""
    today_d1 = _today_expected_d1_str()

    stale_demo_book = _make_book_variant(
        book_id_suffix="55556666",
        data_range="2026-05-01_2026-05-31",
        built_at="2026-05-31T23:59:59+00:00",
        live_prior_day_vp=PriorDayVP(vah=500.0, val=400.0, vpoc=450.0, source_date="2026-05-31"),
    )
    book_store.save_book(stale_demo_book)

    fresh_full_range_book = _make_book_variant(
        book_id_suffix="77778888",
        data_range=f"2020-01-01_{today_d1}",
        built_at=f"{today_d1}T23:59:59+00:00",
        live_prior_day_vp=PriorDayVP(vah=100.0, val=90.0, vpoc=95.0, source_date=today_d1),
    )
    book_store.save_book(fresh_full_range_book)

    state = _fresh_live_state(opening_price=101.0, volume_z=1.2)
    state.db = _fake_db_indexing_only(stale_demo_book)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/scenarios")
    assert resp.status_code == 200
    body = resp.json()
    assert body["context"]["opening_context"] == "ABOVE_PRIOR_VAH"

    cell_keys = {s["cell_key"] for s in body["scenarios"]}
    assert "ABOVE_PRIOR_VAH::break_only_one_va_extreme" in cell_keys
    book_ids = {s["book_id"] for s in body["scenarios"]}
    assert fresh_full_range_book.book_id in book_ids
    assert stale_demo_book.book_id not in book_ids


def test_live_context_freshest_data_book_all_stale_still_degrades_honestly(client):
    """Honesty preserved: with MULTIPLE on-disk candidates but NONE reaching
    today's true D-1, the live board must still degrade — proves the
    "pick freshest among stale" selection is never mistaken for "found a
    current book"."""
    older_book = _make_book_variant(
        book_id_suffix="99990000",
        data_range="2026-01-01_2026-01-31",
        built_at="2026-01-31T23:59:59+00:00",
        live_prior_day_vp=PriorDayVP(vah=100.0, val=90.0, vpoc=95.0, source_date="2026-01-31"),
    )
    book_store.save_book(older_book)

    newer_but_still_stale_book = _make_book_variant(
        book_id_suffix="aaaabbbb",
        data_range="2026-05-01_2026-05-31",
        built_at="2026-05-31T23:59:59+00:00",
        live_prior_day_vp=PriorDayVP(vah=500.0, val=400.0, vpoc=450.0, source_date="2026-05-31"),
    )
    book_store.save_book(newer_but_still_stale_book)

    state = _fresh_live_state(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is True
    assert body["opening_context"] is None
    assert "stale" in body["degraded_reason"].lower()
    # Must report the FRESHEST of the stale candidates (max source_date),
    # never an arbitrary/older one.
    assert "2026-05-31" in body["degraded_reason"]


# ── Book-vintage freshness TOLERANCE (spe-ui-explainers usability fix) ──────
#
# A book's `live_prior_day_vp.source_date` MILDLY behind today's true D-1
# (0 < stale_days <= LIVE_BOOK_MAX_STALE_DAYS) must no longer hard-degrade
# the board to empty — the exact daily bug: right after UTC midnight (or
# whenever the daily refresh hasn't finished/failed yet), the freshest book
# on disk is 1 day behind, and the OLD equality check blanked the entire
# board for hours every single day.

def test_live_scenarios_mildly_stale_book_still_returns_scenarios_with_warning(client):
    today_d1 = _today_expected_d1_str()
    one_day_before_d1 = (
        datetime.strptime(today_d1, "%Y-%m-%d") - timedelta(days=1)
    ).strftime("%Y-%m-%d")

    mildly_stale_book = _make_book(live_prior_day_vp=PriorDayVP(
        vah=100.0, val=90.0, vpoc=95.0, source_date=one_day_before_d1,
    ))
    book_store.save_book(mildly_stale_book)

    state = _fresh_live_state(opening_price=101.0, volume_z=1.2)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/scenarios")
    assert resp.status_code == 200
    body = resp.json()

    # NOT hard-degraded: the context classifies normally.
    assert body["context"]["degraded"] is False
    assert body["context"]["opening_context"] == "ABOVE_PRIOR_VAH"
    assert body["context"]["book_stale"] is True
    assert body["context"]["book_stale_days"] == 1
    assert body["context"]["book_source_date"] == one_day_before_d1
    assert body["context"]["book_stale_note"]

    # Scenarios still populate the board — the whole point of the fix.
    cell_keys = {s["cell_key"] for s in body["scenarios"]}
    assert "ABOVE_PRIOR_VAH::break_only_one_va_extreme" in cell_keys


def test_live_context_mildly_stale_book_not_hard_degraded(client):
    today_d1 = _today_expected_d1_str()
    two_days_before_d1 = (
        datetime.strptime(today_d1, "%Y-%m-%d") - timedelta(days=2)
    ).strftime("%Y-%m-%d")

    book_store.save_book(_make_book(live_prior_day_vp=PriorDayVP(
        vah=100.0, val=90.0, vpoc=95.0, source_date=two_days_before_d1,
    )))
    state = _fresh_live_state(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is False
    assert body["opening_context"] == "ABOVE_PRIOR_VAH"
    assert body["book_stale"] is True
    assert body["book_stale_days"] == 2
    assert body["book_source_date"] == two_days_before_d1
    assert "2 día" in body["book_stale_note"]


def test_live_context_too_stale_book_degrades_to_empty(client):
    """Beyond LIVE_BOOK_MAX_STALE_DAYS -> still hard-degrades honestly (the
    months-old demo book case must correctly keep hiding)."""
    book_store.save_book(_make_book(live_prior_day_vp=PriorDayVP(
        vah=100.0, val=90.0, vpoc=95.0, source_date="2026-01-31",
    )))
    state = _fresh_live_state(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is True
    assert body["opening_context"] is None
    assert body["book_stale"] is False
    assert body["book_stale_days"] is None

    resp_scenarios = client.get("/api/research/live/scenarios")
    assert resp_scenarios.status_code == 200
    assert resp_scenarios.json()["scenarios"] == []


def test_live_context_exact_d1_book_carries_no_staleness_flags(client):
    book_store.save_book(_make_book())  # DEFAULT sentinel -> today's real D-1
    state = _fresh_live_state(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is False
    assert body["book_stale"] is False
    assert body["book_stale_days"] is None
    assert body["book_source_date"] is None
    assert body["book_stale_note"] is None


def test_live_context_ws_stale_still_hard_degrades_even_with_fresh_book(client):
    """The SEPARATE hard-degrade for registry-stale/WS-reconnecting must stay
    untouched by the book-vintage tolerance — a perfectly fresh (D-1) book
    must not rescue it."""
    book_store.save_book(_make_book())  # fresh D-1 book
    freshness = MagicMock()
    freshness.has_critical_stale.return_value = (True, ["aggTrade"])
    state = SimpleNamespace(
        symbol="btcusdt", last_price=101.0,
        signal_engine=SimpleNamespace(freshness=freshness),
        indicator_registry=MagicMock(), db=None,
    )
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/context")
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is True
    assert "registry snapshot is stale" in body["degraded_reason"]
    assert body["book_stale"] is False


# ── JD B2 (spe-ui-explainers Judgment Day): tie-break by widest data_range,
# never max(book_id) ──────────────────────────────────────────────────────

def test_full_history_book_not_shadowed_by_same_source_date_short_book(client):
    """The OLD tie-break picked `max(book_id)` — because `book_id` embeds
    `data_range` right after `study_id`, that directly favors the LATER
    `date_from` (the SHORTER-history book) whenever two candidates share the
    same `source_date`. The full-history (widest data_range) book must win
    instead."""
    today_d1 = _today_expected_d1_str()

    short_book = _make_book_variant(
        book_id_suffix="11112222",
        data_range=f"2026-05-01_{today_d1}",
        built_at=f"{today_d1}T23:59:59+00:00",
        live_prior_day_vp=PriorDayVP(vah=100.0, val=90.0, vpoc=95.0, source_date=today_d1),
    )
    book_store.save_book(short_book)

    full_history_book = _make_book_variant(
        book_id_suffix="33334444",
        data_range=f"2020-01-01_{today_d1}",
        built_at=f"{today_d1}T23:59:59+00:00",
        live_prior_day_vp=PriorDayVP(vah=100.0, val=90.0, vpoc=95.0, source_date=today_d1),
    )
    book_store.save_book(full_history_book)

    state = _fresh_live_state(opening_price=101.0, volume_z=1.2)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/scenarios")
    assert resp.status_code == 200
    book_ids = {s["book_id"] for s in resp.json()["scenarios"]}
    assert full_history_book.book_id in book_ids
    assert short_book.book_id not in book_ids


# ── JD B1 (spe-ui-explainers Judgment Day, CRITICAL fix): non-B studies
# select by DATA RECENCY, never gated on live_prior_day_vp ────────────────

def _make_conditional_book(
    *,
    study_id: str,
    book_id_suffix: str,
    data_range: str,
    live_prior_day_vp: PriorDayVP | None,
) -> ProbabilityBook:
    """A minimal "on"-family conditional-cell book (Study A shape) — proves
    a non-B study's live selection works independently of whether ITS OWN
    `live_prior_day_vp` resolved (JD B1)."""
    cell = Cell(
        cell_key="on::onh_first::break_only_one",
        filters={
            "conditional": True, "context": "on", "precondition": "onh_first",
            "outcome_key": "break_only_one", "unconditional": None,
        },
        n=60,
        outcomes=OutcomeStats(p_hat=0.55, ci_low=0.4, ci_high=0.7, method="wilson", n_success=33),
        descriptives=CellDescriptives.empty(),
        status="OK",
    )
    return ProbabilityBook(
        book_id=f"{study_id}__{data_range}__{book_id_suffix}",
        study_id=study_id,
        study_version="1.0.0",
        symbol="BTCUSDT",
        built_at=f"{data_range.split('_')[-1]}T23:59:59+00:00",
        data_range=data_range,
        code_hash="deadbeefcafefeed",
        feature_hash="feedfacefeedface",
        calendar_config={"ib_minutes": 60, "overnight_minutes": 480, "gap_reference": "prior_utc_close"},
        min_n=50,
        cells=[cell],
        global_notes=[],
        live_prior_day_vp=live_prior_day_vp,
    )


def _live_state_with_on_precondition(*, opening_price: float) -> SimpleNamespace:
    """`_fresh_live_state` extended with ONH/ONL + today's running high/low
    so `context.on_precondition` resolves to `"onh_first"` — needed to
    exercise Study A's conditional-cell matching end to end."""
    state = _fresh_live_state(opening_price=opening_price)
    general_module = state.indicator_registry.get_module("general")
    general_module.get_all_values.return_value = {
        "vah_1D": 100.0, "val_1D": 90.0, "vpoc_1D": 95.0,
        "volume_5m_zscore": 1.2,
        "price_prev_high_daily": 110.0, "price_prev_low_daily": 90.0,
        "price_high_daily": 111.0, "price_low_daily": 95.0,
    }
    return state


def test_live_scenarios_non_b_study_with_null_live_prior_day_vp_does_not_vanish(client):
    """JD B1 CRITICAL fix — a valid, cell-rich non-B (Study A) book whose
    OWN `live_prior_day_vp` never resolved must NOT be silently dropped from
    `/live/scenarios` (the old B-oriented selector excluded it outright);
    its conditional cell must still surface."""
    book_store.save_book(_make_book())  # Study B anchor -> non-degraded context

    today_d1 = _today_expected_d1_str()
    study_a_book = _make_conditional_book(
        study_id="A", book_id_suffix="aaaaaaaa",
        data_range=f"2020-01-01_{today_d1}",
        live_prior_day_vp=None,  # <-- the exact case JD B1 fixes
    )
    book_store.save_book(study_a_book)

    state = _live_state_with_on_precondition(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/scenarios")
    assert resp.status_code == 200
    body = resp.json()
    assert body["context"]["on_precondition"] == "onh_first"

    study_a_entries = [s for s in body["scenarios"] if s["study_id"] == "A"]
    assert study_a_entries, "Study A's conditional cell must not vanish just because live_prior_day_vp is None"
    assert study_a_entries[0]["book_id"] == study_a_book.book_id
    assert study_a_entries[0]["confirmation"] == "conditional-only"
    assert study_a_entries[0]["book_stale"] is False  # exactly D-1 -> fresh


def test_live_scenarios_stale_non_b_book_carries_disclosure_not_shown_as_fresh(client):
    """JD B1 — a non-B book whose OWN data is mildly behind D-1 (within
    tolerance) must carry an honest staleness disclosure, never be rendered
    as if it were fresh."""
    book_store.save_book(_make_book())

    today_d1 = _today_expected_d1_str()
    two_days_before_d1 = (
        datetime.strptime(today_d1, "%Y-%m-%d") - timedelta(days=2)
    ).strftime("%Y-%m-%d")
    study_a_book = _make_conditional_book(
        study_id="A", book_id_suffix="bbbbbbbb",
        data_range=f"2020-01-01_{two_days_before_d1}",
        live_prior_day_vp=None,
    )
    book_store.save_book(study_a_book)

    state = _live_state_with_on_precondition(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/scenarios")
    assert resp.status_code == 200
    study_a_entries = [s for s in resp.json()["scenarios"] if s["study_id"] == "A"]
    assert study_a_entries
    assert study_a_entries[0]["book_stale"] is True
    assert study_a_entries[0]["book_stale_days"] == 2
    assert study_a_entries[0]["book_source_date"] == two_days_before_d1


def test_live_scenarios_too_stale_non_b_book_is_hidden_not_shown_as_fresh(client):
    """JD B1 — a non-B book beyond `LIVE_BOOK_MAX_STALE_DAYS` must be HIDDEN
    entirely (never shown with or without a warning) — the "months-old
    demo book stays hidden" invariant, extended to non-B studies."""
    book_store.save_book(_make_book())

    study_a_book = _make_conditional_book(
        study_id="A", book_id_suffix="cccccccc",
        data_range="2020-01-01_2026-01-31",  # months old
        live_prior_day_vp=None,
    )
    book_store.save_book(study_a_book)

    state = _live_state_with_on_precondition(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/scenarios")
    assert resp.status_code == 200
    study_a_entries = [s for s in resp.json()["scenarios"] if s["study_id"] == "A"]
    assert study_a_entries == []


# ── JD B4 (spe-ui-explainers Judgment Day): a corrupt book file never 500s
# the board ────────────────────────────────────────────────────────────────

def test_books_list_skips_corrupt_book_file_without_500(client):
    good_book = _make_book()
    book_store.save_book(good_book)

    corrupt_path = book_store.book_path(STUDY_ID, f"{STUDY_ID}__corrupt__deadbeef")
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("{not valid json", encoding="utf-8")

    resp = client.get("/api/research/books", params={"study_id": STUDY_ID})
    assert resp.status_code == 200
    listed_ids = {e["book_id"] for e in resp.json()["books"]}
    assert good_book.book_id in listed_ids


def test_live_scenarios_skips_corrupt_non_b_book_file_without_500(client):
    """Same guarantee through the live board itself — a corrupt file for a
    NON-B study must not 500 `/live/scenarios`."""
    book_store.save_book(_make_book())  # Study B anchor

    corrupt_path = book_store.book_path("A", "A__corrupt__deadbeef")
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("{not valid json", encoding="utf-8")

    state = _fresh_live_state(opening_price=101.0)
    research_routes_mod.set_research_components(state)

    resp = client.get("/api/research/live/scenarios")
    assert resp.status_code == 200


# ── POST /books/build (job dict, stubbed subprocess — no real venv/spawn) ──

def test_build_book_returns_job_dict(client, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(research_routes_mod, "_resolve_nautilus_python", lambda: "C:/fake/python.exe")

    fake_proc = MagicMock()
    fake_proc.pid = 4242
    fake_proc.wait.return_value = 0
    fake_proc.poll.return_value = None

    captured_cmd: list = []

    def _fake_popen(cmd, **kwargs):
        captured_cmd.extend(cmd)
        return fake_proc

    monkeypatch.setattr(research_routes_mod.subprocess, "Popen", _fake_popen)

    resp = client.post(
        "/api/research/books/build",
        json={"study_id": STUDY_ID, "date_from": "2026-01-01", "date_to": "2026-01-31", "seed": 1},
    )
    assert resp.status_code == 200
    body = resp.json()
    for key in ("job_id", "status", "study_id", "date_from", "date_to", "log_path"):
        assert key in body
    assert body["study_id"] == STUDY_ID
    assert body["status"] in ("queued", "running")

    # Threat Matrix §7: assembled cmd is list-form, no shell, contains the script path.
    assert captured_cmd[0] == "C:/fake/python.exe"
    assert "scripts/build_probability_book.py" in captured_cmd
    assert "--study" in captured_cmd and STUDY_ID in captured_cmd
    # R2-7 default source is reachable/passed through even when omitted.
    assert "--source" in captured_cmd
    assert captured_cmd[captured_cmd.index("--source") + 1] == "klines"
    assert body["source"] == "klines"


def test_build_book_source_param_reaches_the_subprocess_cmd(client, monkeypatch: pytest.MonkeyPatch):
    """R2-7: `source` (previously CLI-only) is now reachable via
    `POST /books/build`, so `klines+flow`/`cache` modes are not stuck
    behind a hand-run CLI invocation."""
    monkeypatch.setattr(research_routes_mod, "_resolve_nautilus_python", lambda: "C:/fake/python.exe")

    fake_proc = MagicMock()
    fake_proc.pid = 4243
    fake_proc.wait.return_value = 0
    fake_proc.poll.return_value = None

    captured_cmd: list = []

    def _fake_popen(cmd, **kwargs):
        captured_cmd.extend(cmd)
        return fake_proc

    monkeypatch.setattr(research_routes_mod.subprocess, "Popen", _fake_popen)

    resp = client.post(
        "/api/research/books/build",
        json={
            "study_id": STUDY_ID, "date_from": "2026-01-01", "date_to": "2026-01-31",
            "seed": 1, "source": "klines+flow",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["source"] == "klines+flow"
    assert captured_cmd[captured_cmd.index("--source") + 1] == "klines+flow"


def test_build_book_400_bad_source(client, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(research_routes_mod, "_resolve_nautilus_python", lambda: "C:/fake/python.exe")
    resp = client.post(
        "/api/research/books/build",
        json={
            "study_id": STUDY_ID, "date_from": "2026-01-01", "date_to": "2026-01-31",
            "source": "not_a_real_source",
        },
    )
    assert resp.status_code == 400


def test_build_book_400_unknown_study(client, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(research_routes_mod, "_resolve_nautilus_python", lambda: "C:/fake/python.exe")
    resp = client.post(
        "/api/research/books/build",
        json={"study_id": "NOT_A_STUDY", "date_from": "2026-01-01", "date_to": "2026-01-31"},
    )
    assert resp.status_code == 400


def test_build_book_400_bad_date_range(client, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(research_routes_mod, "_resolve_nautilus_python", lambda: "C:/fake/python.exe")
    resp = client.post(
        "/api/research/books/build",
        json={"study_id": STUDY_ID, "date_from": "2026-03-01", "date_to": "2026-01-01"},
    )
    assert resp.status_code == 400


def test_build_book_400_no_nautilus_venv(client, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(research_routes_mod.backend_config, "NAUTILUS_VENV_PATH", "")
    resp = client.post(
        "/api/research/books/build",
        json={"study_id": STUDY_ID, "date_from": "2026-01-01", "date_to": "2026-01-31"},
    )
    assert resp.status_code == 400


def test_jobs_list_and_get_404(client):
    resp = client.get("/api/research/jobs")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)

    resp404 = client.get("/api/research/jobs/does-not-exist")
    assert resp404.status_code == 404
