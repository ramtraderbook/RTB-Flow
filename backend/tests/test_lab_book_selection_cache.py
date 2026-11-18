"""Lab scenario polling caches filesystem selections without changing responses."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from backend.api import lab_research_context as consumer
from backend.probability import book_store
from backend.tests.test_lab_research_context import book, get, lab, payload


@pytest.mark.asyncio
async def test_scenario_selection_cache_invalidation(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    today = datetime.now(timezone.utc).date()
    yesterday = (today - timedelta(days=1)).isoformat()
    b = book("B__test", yesterday, "2020-01-01", 100.0)
    a = replace(b, book_id="A__test", study_id="A", live_prior_day_vp=None)
    book_store.save_book(b)
    book_store.save_book(a)
    loads = []
    original = consumer._safe_load_book

    def load(study, book_id):
        loads.append((study, book_id))
        return original(study, book_id)

    monkeypatch.setattr(consumer, "_safe_load_book", load)
    class Clock(datetime):
        day_offset = 0

        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=cls.day_offset)

    monkeypatch.setattr(consumer, "datetime", Clock, raising=False)
    app = lab(httpx.MockTransport(lambda request: httpx.Response(200, json=payload())))
    path = "/api/research/live/scenarios"
    first = await get(app, path)
    assert first.status_code == 200
    assert set(loads) == {("A", "A__test"), ("B", "B__test")}
    second = await get(app, path)
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(loads) == 2

    book_store.save_book(replace(a, book_id="A__new", built_at="2025-01-01T00:00:00+00:00"))
    changed = await get(app, path)
    assert changed.status_code == 200
    assert loads.count(("A", "A__test")) == 2
    assert loads.count(("B", "B__test")) == 1

    Clock.day_offset = 1
    next_day = await get(app, path)
    assert next_day.status_code == 200
    assert loads.count(("A", "A__test")) == 3
    assert loads.count(("A", "A__new")) == 2
    assert loads.count(("B", "B__test")) == 2
