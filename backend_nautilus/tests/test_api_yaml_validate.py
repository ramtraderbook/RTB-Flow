"""Smoke tests for POST /api/nautilus/backtest/validate-yaml.

Tests the static YAML validator via the FastAPI route — no subprocess,
no data files required. Pure import + HTTP level.

Run from project root (standard Python, no nautilus venv needed):
    pytest backend_nautilus/tests/test_api_yaml_validate.py -v

Or with nautilus venv (works either way):
    .venv-nautilus/Scripts/python.exe -m pytest \
        backend_nautilus/tests/test_api_yaml_validate.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# The API layer requires FastAPI, which lives in the main backend venv — not in
# .venv-nautilus. Skip this module cleanly when FastAPI is unavailable instead of
# erroring at runtime, so the Nautilus venv suite stays green.
pytest.importorskip("fastapi")

# ── Path setup ─────────────────────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# ── FastAPI test client ────────────────────────────────────────────────────────

try:
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    from backend_nautilus.api.backtest_routes import router

    _app = FastAPI()
    _app.include_router(router)
    client = TestClient(_app)
    _CLIENT_AVAILABLE = True
except Exception as _import_exc:
    _CLIENT_AVAILABLE = False
    _import_exc_msg = str(_import_exc)


# ── Fixtures / helpers ─────────────────────────────────────────────────────────

VALID_YAML = """\
name: test_valid_strategy
direction: LONG
required_conditions:
  - module: general
    indicator: vwap_position_5m
    operator: "=="
    value: "above"
    description: Price above VWAP
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
position_size:
  sizing_mode: fixed_usd
  fixed_usd_amount: 100
"""

INVALID_YAML_NO_NAME = """\
direction: LONG
required_conditions:
  - module: general
    indicator: vwap_position_5m
    operator: "=="
    value: "above"
    description: Price above VWAP
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
"""

INVALID_YAML_BAD_DIRECTION = """\
name: test_bad_dir
direction: SIDEWAYS
required_conditions:
  - module: general
    indicator: vwap_position_5m
    operator: "=="
    value: "above"
    description: Price above VWAP
exit_config:
  stop_loss:
    type: pct_from_entry
    value: 0.5
"""

MALFORMED_YAML = """\
name: broken
direction: LONG
  bad_indent: [unclosed
"""


# ── Tests ──────────────────────────────────────────────────────────────────────

@pytest.mark.skipif(not _CLIENT_AVAILABLE, reason=f"FastAPI client unavailable: {_import_exc_msg if not _CLIENT_AVAILABLE else ''}")
class TestValidateYamlEndpoint:

    def test_valid_yaml_returns_valid_true(self):
        """A structurally correct YAML should return valid=True."""
        resp = client.post("/api/nautilus/backtest/validate-yaml", json={"yaml_content": VALID_YAML})
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        data = resp.json()
        assert data["valid"] is True, f"Expected valid=True, got errors: {data.get('errors')}"
        assert data["strategy_name"] == "test_valid_strategy"
        assert isinstance(data["errors"], list)
        assert isinstance(data["warnings"], list)

    def test_missing_name_returns_invalid(self):
        """YAML without 'name' field should be invalid."""
        resp = client.post("/api/nautilus/backtest/validate-yaml", json={"yaml_content": INVALID_YAML_NO_NAME})
        assert resp.status_code == 200
        data = resp.json()
        assert data["valid"] is False
        assert any("name" in e for e in data["errors"]), f"Expected name error, got: {data['errors']}"

    def test_bad_direction_returns_invalid(self):
        """YAML with direction not in LONG/SHORT should be invalid."""
        resp = client.post("/api/nautilus/backtest/validate-yaml", json={"yaml_content": INVALID_YAML_BAD_DIRECTION})
        assert resp.status_code == 200
        data = resp.json()
        assert data["valid"] is False
        assert any("direction" in e.lower() or "SIDEWAYS" in e for e in data["errors"]), (
            f"Expected direction error, got: {data['errors']}"
        )

    def test_malformed_yaml_returns_parse_error(self):
        """Syntactically broken YAML should return a parse error."""
        resp = client.post("/api/nautilus/backtest/validate-yaml", json={"yaml_content": MALFORMED_YAML})
        assert resp.status_code == 200
        data = resp.json()
        assert data["valid"] is False
        assert any("parse" in e.lower() or "yaml" in e.lower() for e in data["errors"]), (
            f"Expected YAML parse error, got: {data['errors']}"
        )

    def test_empty_yaml_returns_400(self):
        """Empty yaml_content should be rejected with 400."""
        resp = client.post("/api/nautilus/backtest/validate-yaml", json={"yaml_content": ""})
        assert resp.status_code == 400

    def test_whitespace_only_yaml_returns_400(self):
        """Whitespace-only yaml_content should be rejected with 400."""
        resp = client.post("/api/nautilus/backtest/validate-yaml", json={"yaml_content": "   \n\t  "})
        assert resp.status_code == 400

    def test_response_schema_complete(self):
        """Response must always contain valid, errors, warnings, strategy_name."""
        resp = client.post("/api/nautilus/backtest/validate-yaml", json={"yaml_content": VALID_YAML})
        data = resp.json()
        for key in ("valid", "errors", "warnings", "strategy_name"):
            assert key in data, f"Missing key '{key}' in response: {data}"


# ── Unit test: validator helper (no HTTP) ──────────────────────────────────────

def test_validator_helper_valid_yaml():
    """_validate_yaml_content_static returns valid=True for a correct YAML."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    result = _validate_yaml_content_static(VALID_YAML)
    assert result["valid"] is True, f"Expected valid, got: {result}"
    assert result["strategy_name"] == "test_valid_strategy"


def test_validator_helper_invalid_yaml():
    """_validate_yaml_content_static returns valid=False for a bad YAML."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    result = _validate_yaml_content_static(INVALID_YAML_NO_NAME)
    assert result["valid"] is False
    assert len(result["errors"]) > 0
