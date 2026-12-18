"""Public heatmap source selection, gap masking and recorder isolation."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.api import routes
from backend.recorder import depth_l2_providers
from backend.tests.test_depth_l2_reconstructor import _raw_dirs, _write_checkpoints
from backend.tests.test_depth_l2_report_gaps import cp, marker

BASE = int(datetime(2026, 6, 18, tzinfo=timezone.utc).timestamp() * 1000)
URL = "/api/dom/depth-history"
EMPTY = dict(columns=[], bucket_size=100, window="2m", sample_interval_ms=1000, available=False)
SOURCE = dict(provider="cryptohftdata", fidelity="uncertified")


@pytest.fixture
def sources(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(depth_l2_providers, "_REPO_ROOT", tmp_path)
    live = tmp_path / "data"
    archive = tmp_path / "results/data-recovery/historical/cryptohftdata"
    _, live_ckpt = _raw_dirs(str(live))
    _, archive_ckpt = _raw_dirs(str(archive))
    _write_checkpoints(live_ckpt, [cp(BASE, 10, 87)])
    _write_checkpoints(archive_ckpt, [cp(BASE, 20, 1), cp(BASE+3000, 40, 4)])
    marker(archive, BASE - 1, [])
    report = marker(archive, BASE, [(BASE+500, BASE+2000, {})])
    marker(archive, BASE + 86_400_000, [])
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app), report


def test_omitted_and_explicit_live_keep_native_data(sources):
    client, _ = sources
    end = BASE + 1000
    default = client.get(URL, params={"end": end})
    explicit = client.get(URL, params={"end": end, "provider": "live"})
    assert default.status_code == explicit.status_code == 200
    payload = default.json()
    assert set(payload) == set(EMPTY)
    assert payload["available"] is True
    assert payload["columns"][-1] == dict(ts=end, mid=150.5, gap=False, buckets={
        "100.0": {"bid": 87.0, "ask": 0.0}, "200.0": {"bid": 0.0, "ask": 2.0}})
    assert explicit.json() == dict(payload, provider="live", fidelity="native")
    assert client.get(URL).json() == EMPTY


def test_unknown_source_is_rejected(sources):
    client, _ = sources
    result = client.get(URL, params={"provider": "../data", "end": BASE})
    assert result.status_code == 400
    assert result.json() == {"detail": "Unknown raw-L2 depth provider: '../data'"}


@pytest.mark.parametrize(("first", "second"), [
    ("bad", "live"), ("live", "bad"),
    ("cryptohftdata", "live"), ("live", "cryptohftdata"),
])
def test_duplicate_depth_providers_fail_closed(sources, monkeypatch, first, second):
    client, report = sources
    original = report.read_bytes()
    resolve = Mock(wraps=depth_l2_providers.resolve)
    monkeypatch.setattr(depth_l2_providers, "resolve", resolve)

    result = client.get(URL, params=[("provider", first), ("provider", second), ("end", BASE+3000)])

    assert result.status_code == 400
    assert result.json() == {"detail": "Specify at most one raw-L2 depth provider"}
    resolve.assert_not_called()
    assert report.read_bytes() == original


@pytest.mark.parametrize("end", [None, BASE - 86_400_001,
                                 int(datetime(2026, 12, 14, tzinfo=timezone.utc).timestamp() * 1000)])
def test_archive_requires_end_within_consolidated_utc_dates(sources, end):
    client, _ = sources
    params = dict(provider="cryptohftdata")
    if end is not None:
        params["end"] = end
    result = client.get(URL, params=params)
    assert result.status_code == 400
    assert result.json() == {"detail": dict(SOURCE, error="historical_depth_end_out_of_range")}


def test_archive_only_and_declared_gap_stays_masked_until_reseed(sources):
    client, _ = sources
    response = client.get(URL, params=dict(provider="cryptohftdata", end=BASE+3000))
    assert response.status_code == 200
    payload = response.json()
    assert {key: payload[key] for key in SOURCE} == SOURCE
    assert payload["available"] is True
    before, during, after_cut, recovered = payload["columns"][-4:]
    assert before["buckets"]["100.0"]["bid"] == 1
    assert [during, after_cut] == [dict(ts=BASE+t, mid=None, buckets={}, gap=True) for t in (1000, 2000)]
    assert recovered["buckets"]["100.0"]["bid"] == 4
    assert recovered["gap"] is False


@pytest.mark.parametrize("kind", ["missing", "corrupt", "missing_next_day"])
def test_report_failure_is_not_an_empty_success_and_does_not_change_live(sources, kind):
    client, report = sources
    if kind == "corrupt":
        report.write_text("{", encoding="utf-8")
    else:
        missing = report if kind == "missing" else report.parent.parent / "2026-06-19" / report.name
        missing.rename(missing.with_suffix(".unavailable"))
    result = client.get(URL, params=dict(provider="cryptohftdata", end=BASE+3000))
    assert result.status_code == 503
    assert result.json() == {"detail": dict(SOURCE, error="historical_depth_unavailable")}
    live = client.get(URL, params=dict(end=BASE+3000))
    assert live.status_code == 200
    assert live.json()["columns"][-1]["buckets"]["100.0"]["bid"] == 87


@pytest.mark.parametrize("end", [BASE - 1_000, BASE + 86_400_000 + 1_000], ids=["next-day", "previous-day"])
def test_corrupt_neighbor_report_fails_closed(sources, end):
    client, report = sources
    report.write_bytes(b'{"gaps":')
    original = report.read_bytes()

    result = client.get(URL, params=dict(provider="cryptohftdata", end=end))

    assert result.status_code == 503
    assert result.json() == {"detail": dict(SOURCE, error="historical_depth_unavailable")}
    assert report.read_bytes() == original


def test_purge_still_calls_only_configured_live_recorder(sources, monkeypatch):
    client, report = sources
    original = report.read_bytes()
    recorder = SimpleNamespace(delete_before=AsyncMock(return_value={"deleted": 0}),
                               enforce_size_cap_gb=Mock(return_value={"deleted": 0}),
                               _record_size_cap_result=Mock())
    monkeypatch.setattr(routes, "_app_state", SimpleNamespace(depth_l2_raw_recorder=recorder))
    resolve = Mock(wraps=depth_l2_providers.resolve)
    monkeypatch.setattr(depth_l2_providers, "resolve", resolve)
    base = "/api/recorder/depth-l2-raw"
    clean = client.delete(f"{base}/clean", params=dict(provider="cryptohftdata", before="2026-06-19"))
    cap = client.delete(f"{base}/enforce-size-cap", params=dict(provider="cryptohftdata", max_gb=400))
    assert clean.status_code == cap.status_code == 200
    assert clean.json() == cap.json() == {"deleted": 0}
    recorder.delete_before.assert_awaited_once_with("2026-06-19")
    recorder.enforce_size_cap_gb.assert_called_once_with(400.0)
    resolve.assert_not_called()
    assert report.read_bytes() == original
