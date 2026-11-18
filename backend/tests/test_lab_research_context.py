"""T8: opt-in Lab context consumes only the private Data input contract.

Run in an isolated checkout: Data's legacy presenter has process-global state.
"""
import asyncio
import importlib
import json
import time
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from backend.api import research_routes
from backend.probability import book_store
from backend.probability.types import Cell, CellDescriptives, OutcomeStats, PriorDayVP, ProbabilityBook

CONTEXT = "/api/research/live/context"
INPUTS = "/api/data/v1/research/live-inputs"


class Module:
    def __init__(self, values):
        self.values = values

    def get_all_values(self):
        return self.values


def state():
    modules = {
        "general": Module({"volume_5m_zscore": 0.0, "price_prev_high_daily": 110,
                           "price_prev_low_daily": 90, "price_high_daily": 105,
                           "price_low_daily": 95}),
        "orderflow": Module({"delta_history_5m": [{"delta": 2.0}, {"delta": -1.0}]}),
    }
    return SimpleNamespace(symbol="btcusdt", last_price=102.0,
                           indicator_registry=SimpleNamespace(get_module=modules.get),
                           signal_engine=SimpleNamespace(freshness=SimpleNamespace(
                               has_critical_stale=lambda now: (False, []))))


def payload():
    return {"symbol": "BTCUSDT", "is_stale": False, "captured_at_ms": int(time.time() * 1000),
            "price": 102.0, "general_values": {}, "orderflow_values": {}}


def lab(transport, port="8000"):
    # Proposed explicit dependency seam: no process-global remote client.
    from backend.api.lab_research_context import create_lab_research_context_router
    app = FastAPI()
    app.include_router(create_lab_research_context_router(port, transport=transport))
    return app


async def get(app, path=CONTEXT):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://lab") as client:
        return await client.get(path)


def book(book_id, source_date, start, vah):
    return ProbabilityBook(
        book_id=book_id, study_id="B", study_version="1.0.0", symbol="BTCUSDT",
        built_at=source_date + "T23:59:59+00:00", data_range=f"{start}_{source_date}",
        code_hash="deadbeef", feature_hash="feedface", calendar_config={}, min_n=50,
        cells=[], global_notes=[], live_prior_day_vp=PriorDayVP(
            vah=vah, val=90.0, vpoc=95.0, source_date=source_date))


@pytest.mark.asyncio
async def test_default_lab_has_no_research_context_or_scenarios(monkeypatch):
    monkeypatch.delenv("RTB_LAB_RESEARCH_DATA_PORT", raising=False)
    from backend.lab_app import app
    assert (await get(app)).status_code == 404
    assert (await get(app, "/api/research/live/scenarios")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("with_book", [False, True])
async def test_actual_data_roundtrip_matches_existing_context(monkeypatch, tmp_path, with_book):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RTB_DATA_RESEARCH_INPUTS", "1")
    monkeypatch.setattr(research_routes, "_app_state", state())
    monkeypatch.setattr(research_routes, "_get_db", lambda: None)
    research_routes._SELECTION_CACHE.clear()
    if with_book:
        yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        book_store.save_book(book("B__short", yesterday, "2024-01-01", 99.0))
        book_store.save_book(book("B__wide", yesterday, "2020-01-01", 101.0))
    data = FastAPI()
    research_routes.mount_data_research_inputs(data)
    data.include_router(research_routes.router)
    transport = httpx.ASGITransport(app=data, client=("127.0.0.1", 1234))
    actual = await get(lab(transport))
    expected = await get(data)
    assert expected.status_code == 200
    assert actual.status_code == 200
    assert actual.headers["cache-control"] == "no-store"
    assert actual.json() == expected.json()


@pytest.mark.asyncio
async def test_scenarios_match_data_with_study_b_and_conditional_study_a(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RTB_DATA_RESEARCH_INPUTS", "1")
    live_state = state()
    live_state.indicator_registry.get_module("general").values["price_high_daily"] = 111
    monkeypatch.setattr(research_routes, "_app_state", live_state)
    monkeypatch.setattr(research_routes, "_get_db", lambda: None)
    research_routes._SELECTION_CACHE.clear()
    yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    outcome = OutcomeStats(p_hat=0.55, ci_low=0.4, ci_high=0.7, method="wilson", n_success=33)
    b_cell = Cell("ABOVE_PRIOR_VAH::break_only_one_va_extreme",
                  {"opening_context": "ABOVE_PRIOR_VAH", "outcome_key": "break_only_one_va_extreme"},
                  60, outcome, CellDescriptives.empty(), "OK")
    a_cell = Cell("on::onh_first::break_only_one",
                  {"conditional": True, "context": "on", "precondition": "onh_first",
                   "outcome_key": "break_only_one", "unconditional": None},
                  60, outcome, CellDescriptives.empty(), "OK")
    b_book = replace(book("B__wide", yesterday, "2020-01-01", 100.0), cells=[b_cell])
    a_book = replace(b_book, book_id="A__wide", study_id="A", cells=[a_cell], live_prior_day_vp=None)
    book_store.save_book(b_book)
    book_store.save_book(a_book)
    data = FastAPI()
    research_routes.mount_data_research_inputs(data)
    data.include_router(research_routes.router)
    transport = httpx.ASGITransport(app=data, client=("127.0.0.1", 1234))
    path = "/api/research/live/scenarios"
    expected = await get(data, path)
    actual = await get(lab(transport), path)
    assert expected.status_code == 200
    body = expected.json()
    assert body["context"]["opening_context"] == "ABOVE_PRIOR_VAH"
    assert body["context"]["on_precondition"] == "onh_first"
    assert {entry["study_id"] for entry in body["scenarios"]} == {"A", "B"}
    assert {entry["book_id"] for entry in body["scenarios"]} == {a_book.book_id, b_book.book_id}
    assert actual.status_code == 200
    assert actual.headers["cache-control"] == "no-store"
    assert actual.json() == body


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["aged", "unavailable"])
async def test_scenarios_refuse_aged_or_unavailable_capture(monkeypatch, tmp_path, failure):
    monkeypatch.chdir(tmp_path)
    def respond(request):
        if failure == "unavailable":
            raise httpx.ConnectError("unavailable", request=request)
        return httpx.Response(200, json={**payload(), "captured_at_ms": int(time.time() * 1000) - 60_000})
    response = await get(lab(httpx.MockTransport(respond)), "/api/research/live/scenarios")
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert "scenarios" not in response.json()


@pytest.mark.asyncio
async def test_scenarios_invalid_input_does_not_scan_books(monkeypatch, tmp_path):
    from backend.api import lab_research_context as consumer
    monkeypatch.chdir(tmp_path)
    def fail_scan():
        pytest.fail("invalid inputs must not trigger book selection")
    monkeypatch.setattr(consumer, "_select_filesystem_book", fail_scan)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"symbol": "BTCUSDT"}))
    response = await get(lab(transport), "/api/research/live/scenarios")
    assert response.status_code == 503
    assert "scenarios" not in response.json()


@pytest.mark.asyncio
async def test_scenarios_capture_expires_during_assembly(monkeypatch, tmp_path):
    from backend.api import lab_research_context as consumer
    monkeypatch.chdir(tmp_path)
    captured_ms = 1_700_000_000_000
    now_ms = captured_ms + 29_999
    monkeypatch.setattr(consumer, "time", SimpleNamespace(time=lambda: now_ms / 1000))
    monkeypatch.setattr(consumer, "_select_filesystem_book", lambda: None)
    async def assemble(context, book, selector):
        nonlocal now_ms
        now_ms = captured_ms + 30_001
        return {"context": context.to_dict(), "scenarios": [{"unexpected": True}]}
    monkeypatch.setattr(consumer, "_assemble_live_scenarios", assemble)
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, json={**payload(), "captured_at_ms": captured_ms}))
    response = await get(lab(transport), "/api/research/live/scenarios")
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "Research market inputs unavailable"}


@pytest.mark.asyncio
async def test_fixed_loopback_request_target_and_no_redirect(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(302, headers={"location": "http://example.invalid/redirect"})
    response = await get(lab(httpx.MockTransport(respond), "12345"))
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert len(requests) == 1
    assert str(requests[0].url) == "http://127.0.0.1:12345" + INPUTS


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    {"symbol": "BTCUSDT"},
    {**payload(), "unexpected": 1},
    {**payload(), "is_stale": 0},
    {**payload(), "price": True},
    {**payload(), "price": float("nan")},
    {**payload(), "general_values": {"unknown": 1}},
    {**payload(), "orderflow_values": {"delta_history_5m": [{"delta": 1, "extra": 2}]}},
    {**payload(), "captured_at_ms": 0},
    {**payload(), "captured_at_ms": 999999999999999},
])
async def test_invalid_or_stale_wire_payload_is_unavailable(monkeypatch, tmp_path, bad):
    monkeypatch.chdir(tmp_path)
    bad = dict(bad)
    if 0 < bad.get("captured_at_ms", 0) < 999999999999999:
        bad["captured_at_ms"] = int(time.time() * 1000)
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, content=json.dumps(bad).encode(), headers={"content-type": "application/json"}))
    response = await get(lab(transport))
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert "context" not in response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["unavailable", "invalid_json", "oversized", "error_status"])
async def test_transport_failure_never_falls_back(monkeypatch, tmp_path, failure):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(research_routes, "_app_state", state())
    def respond(request):
        if failure == "unavailable":
            raise httpx.ConnectError("unavailable", request=request)
        if failure == "invalid_json":
            return httpx.Response(200, content=b"not-json")
        if failure == "oversized":
            return httpx.Response(200, content=b" " * (2 * 1024 * 1024))
        return httpx.Response(503, json={"detail": "unavailable"})
    response = await get(lab(httpx.MockTransport(respond)))
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert "context" not in response.json()


@pytest.mark.asyncio
async def test_lab_process_flag_mounts_context_and_scenarios(monkeypatch):
    from backend import lab_app
    monkeypatch.setenv("RTB_LAB_RESEARCH_DATA_PORT", "8000")
    try:
        enabled = importlib.reload(lab_app).app
        assert CONTEXT in enabled.openapi()["paths"]
        assert "/api/research/live/scenarios" in enabled.openapi()["paths"]
    finally:
        monkeypatch.delenv("RTB_LAB_RESEARCH_DATA_PORT", raising=False)
        importlib.reload(lab_app)


@pytest.mark.asyncio
async def test_capture_expires_during_book_selection(monkeypatch):
    from backend.api import lab_research_context as consumer

    captured_ms = 1_700_000_000_000
    now_ms = captured_ms + 29_999
    monkeypatch.setattr(consumer, "time", SimpleNamespace(time=lambda: now_ms / 1000))

    def select_book():
        nonlocal now_ms
        now_ms = captured_ms + 30_001
        return None

    monkeypatch.setattr(consumer, "_select_filesystem_book", select_book)
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, json={**payload(), "captured_at_ms": captured_ms},
    ))
    response = await get(lab(transport))
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "Research market inputs unavailable"}


@pytest.mark.asyncio
async def test_wall_clock_deadline_covers_slow_stream(monkeypatch, tmp_path):
    from backend.api import lab_research_context
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lab_research_context, "_REQUEST_DEADLINE_S", 0.05)
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"{"
            await asyncio.sleep(1)
            yield b"}"
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=SlowStream()))
    response = await asyncio.wait_for(get(lab(transport)), timeout=0.5)
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_stream_stops_when_body_limit_is_exceeded(monkeypatch, tmp_path):
    from backend.api import lab_research_context
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lab_research_context, "_MAX_BODY_BYTES", 8)
    chunks = []
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for chunk in (b"12345", b"67890", b"must not read"):
                chunks.append(chunk)
                yield chunk
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=Stream()))
    response = await get(lab(transport))
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert chunks == [b"12345", b"67890"]


@pytest.mark.parametrize("port", ["", "0", "65536", "-1", "+80", " 80", "80.0", "localhost:80"])
def test_invalid_explicit_port_rejected(port):
    with pytest.raises(ValueError):
        lab(httpx.MockTransport(lambda request: httpx.Response(500)), port)
