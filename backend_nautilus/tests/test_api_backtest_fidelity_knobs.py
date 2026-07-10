"""Tests for the fidelity/stress knobs exposed on POST /api/nautilus/backtest/run.

Before this change every run launched from the UI was silently pinned to the
zero-latency, taker-only, no-parity baseline: the CLI accepted these flags but
the HTTP layer never forwarded them. These tests pin the wiring, the validation
bounds, and the one place where forwarding a flag would be a lie (latency on the
Cribado path, which replays no venue).

Also covers GET /data-range, which reports the aggTrades days actually on disk.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("fastapi")

_BASE = "/api/nautilus/backtest"


def _make_test_app():
    from fastapi import FastAPI
    from backend_nautilus.api.backtest_routes import router

    app = FastAPI()
    app.include_router(router)
    return app


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    with TestClient(_make_test_app()) as c:
        yield c


def _body(**overrides):
    body = {
        "strategy": "momentum_long",
        "date_from": "2026-03-10",
        "date_to": "2026-03-10",
    }
    body.update(overrides)
    return body


def _run(client, tmp_path, **overrides):
    """POST /run with Popen patched; returns (response, cmd_list_or_None)."""
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=31337)
    mock_proc.poll.return_value = None

    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(f"{_BASE}/run", json=_body(**overrides))

    cmd = popen.call_args.args[0] if popen.call_args else None
    return resp, cmd


def _flag_value(cmd: list[str], flag: str) -> str:
    """Return the argument that follows `flag`, asserting the flag is present."""
    assert flag in cmd, f"{flag} missing from {cmd}"
    return cmd[cmd.index(flag) + 1]


# ── Defaults ──────────────────────────────────────────────────────────────────

def test_defaults_send_maker_fee_and_omit_optional_flags(client, tmp_path):
    """Maker fee is always forwarded; latency/parity/warmup stay off by default."""
    resp, cmd = _run(client, tmp_path)

    assert resp.status_code == 200, resp.text
    assert _flag_value(cmd, "--maker-fees-pct") == "0.02"
    assert "--latency-ms" not in cmd
    assert "--insert-latency-ms" not in cmd
    assert "--cancel-latency-ms" not in cmd
    assert "--imbalance-warmup-days" not in cmd
    assert "--parity-report" not in cmd


# ── Forwarding ────────────────────────────────────────────────────────────────

def test_latency_knobs_are_forwarded_on_fresh_replay(client, tmp_path):
    resp, cmd = _run(
        client,
        tmp_path,
        latency_ms=50.0,
        insert_latency_ms=5.0,
        cancel_latency_ms=7.5,
    )

    assert resp.status_code == 200, resp.text
    assert _flag_value(cmd, "--latency-ms") == "50.0"
    assert _flag_value(cmd, "--insert-latency-ms") == "5.0"
    assert _flag_value(cmd, "--cancel-latency-ms") == "7.5"


def test_maker_fee_override_is_forwarded(client, tmp_path):
    resp, cmd = _run(client, tmp_path, maker_fees_pct=0.015)

    assert resp.status_code == 200, resp.text
    assert _flag_value(cmd, "--maker-fees-pct") == "0.015"


def test_parity_report_forwards_bare_flag(client, tmp_path):
    resp, cmd = _run(client, tmp_path, parity_report=True)

    assert resp.status_code == 200, resp.text
    assert "--parity-report" in cmd


def test_imbalance_warmup_forwarded_when_positive(client, tmp_path):
    resp, cmd = _run(client, tmp_path, imbalance_warmup_days=14)

    assert resp.status_code == 200, resp.text
    assert _flag_value(cmd, "--imbalance-warmup-days") == "14"


def test_imbalance_warmup_zero_omits_flag(client, tmp_path):
    resp, cmd = _run(client, tmp_path, imbalance_warmup_days=0)

    assert resp.status_code == 200, resp.text
    assert "--imbalance-warmup-days" not in cmd


# ── The honest no-op: latency never reaches the Cribado path ──────────────────

def test_latency_is_not_forwarded_on_cribado_cache(client, tmp_path):
    """Cribado replays no venue, so a latency flag there would be a silent lie."""
    resp, cmd = _run(
        client,
        tmp_path,
        cache_mode="nautilus_native",
        execution_mode="compat_fixed_slippage",
        latency_ms=50.0,
        insert_latency_ms=5.0,
        cancel_latency_ms=5.0,
    )

    assert resp.status_code == 200, resp.text
    assert "--use-nautilus-cache" in cmd
    assert "--latency-ms" not in cmd
    assert "--insert-latency-ms" not in cmd
    assert "--cancel-latency-ms" not in cmd


def test_imbalance_warmup_still_forwarded_on_cribado(client, tmp_path):
    """Warmup must match the cache build setting, so it is NOT suppressed."""
    resp, cmd = _run(
        client,
        tmp_path,
        cache_mode="nautilus_native",
        execution_mode="compat_fixed_slippage",
        imbalance_warmup_days=7,
    )

    assert resp.status_code == 200, resp.text
    assert _flag_value(cmd, "--imbalance-warmup-days") == "7"


# ── Validation bounds ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", [-0.01, 1.5])
def test_maker_fee_out_of_range_is_400(client, tmp_path, value):
    resp, cmd = _run(client, tmp_path, maker_fees_pct=value)
    assert resp.status_code == 400
    assert "maker_fees_pct" in resp.text
    assert cmd is None


@pytest.mark.parametrize(
    "field", ["latency_ms", "insert_latency_ms", "cancel_latency_ms"]
)
@pytest.mark.parametrize("value", [-1.0, 60_001.0])
def test_latency_out_of_range_is_400(client, tmp_path, field, value):
    resp, cmd = _run(client, tmp_path, **{field: value})
    assert resp.status_code == 400
    assert field in resp.text
    assert cmd is None


@pytest.mark.parametrize("value", [-1, 366])
def test_imbalance_warmup_out_of_range_is_400(client, tmp_path, value):
    resp, cmd = _run(client, tmp_path, imbalance_warmup_days=value)
    assert resp.status_code == 400
    assert "imbalance_warmup_days" in resp.text
    assert cmd is None


def test_latency_boundary_values_are_accepted(client, tmp_path):
    """0 and 60000 are inclusive bounds, not rejections."""
    resp, cmd = _run(client, tmp_path, latency_ms=60_000.0)
    assert resp.status_code == 200, resp.text
    assert _flag_value(cmd, "--latency-ms") == "60000.0"


# ── FIX-4: non-finite (NaN / Infinity) must be rejected, not silently accepted ──


def _run_raw(client, tmp_path, field, token):
    """POST /run with a raw JSON body so we can smuggle a bare NaN/Infinity token.

    `json=` cannot emit these tokens; we build the body string by hand and post it
    with an explicit content-type. Returns (response, popen_mock).
    """
    import backend_nautilus.api.backtest_routes as routes_mod

    mock_proc = MagicMock(pid=31338)
    mock_proc.poll.return_value = None

    raw = (
        '{"strategy": "momentum_long", "date_from": "2026-03-10", '
        f'"date_to": "2026-03-10", "{field}": {token}}}'
    )
    with (
        patch.object(routes_mod, "_strategy_exists", return_value=True),
        patch.object(routes_mod, "_check_data_available", return_value=["2026-03-10"]),
        patch.object(routes_mod, "_RESULTS_DIR", tmp_path),
        patch.object(routes_mod, "_LOGS_DIR", tmp_path),
        patch("subprocess.Popen", return_value=mock_proc) as popen,
    ):
        resp = client.post(
            f"{_BASE}/run",
            content=raw,
            headers={"content-type": "application/json"},
        )
    return resp, popen


@pytest.mark.parametrize(
    "field",
    ["latency_ms", "insert_latency_ms", "cancel_latency_ms", "maker_fees_pct"],
)
@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_knob_rejected_with_400(client, tmp_path, field, token):
    """NaN passes `< 0 or > MAX` (NaN comparisons are False) — must be rejected."""
    resp, popen = _run_raw(client, tmp_path, field, token)
    assert resp.status_code == 400, resp.text
    popen.assert_not_called()


@pytest.mark.parametrize("field", ["capital", "slippage_pct", "fees_pct"])
@pytest.mark.parametrize("token", ["NaN", "Infinity"])
def test_non_finite_core_param_rejected_with_400(client, tmp_path, field, token):
    """The pre-existing core float bounds shared the same NaN-bypass flaw."""
    resp, popen = _run_raw(client, tmp_path, field, token)
    assert resp.status_code == 400, resp.text
    popen.assert_not_called()


# ── GET /data-range ───────────────────────────────────────────────────────────

def test_data_range_reports_days_with_internal_holes(client, tmp_path):
    """The endpoint must list every day, not just the envelope.

    A [min, max] range would report a gap as covered, letting the UI clamp a
    date picker onto a day with no data.
    """
    import backend_nautilus.api.backtest_routes as routes_mod

    agg = tmp_path / "btcusdt" / "aggTrades"
    agg.mkdir(parents=True)
    for day in ("2026-03-01", "2026-03-03"):
        (agg / f"{day}.parquet").touch()
    (agg / "not-a-date.parquet").touch()
    (agg / "2026-03-02.csv").touch()  # wrong extension: the CLI reads parquet

    with patch.object(routes_mod, "_DATA_DIR", tmp_path):
        resp = client.get(f"{_BASE}/data-range")

    assert resp.status_code == 200
    data = resp.json()
    assert data["min_date"] == "2026-03-01"
    assert data["max_date"] == "2026-03-03"
    assert data["available_days"] == 2
    assert data["days"] == ["2026-03-01", "2026-03-03"]


def test_data_range_without_directory_returns_empty(client, tmp_path):
    import backend_nautilus.api.backtest_routes as routes_mod

    with patch.object(routes_mod, "_DATA_DIR", tmp_path / "nope"):
        resp = client.get(f"{_BASE}/data-range")

    assert resp.status_code == 200
    assert resp.json() == {
        "min_date": None,
        "max_date": None,
        "available_days": 0,
        "days": [],
    }
