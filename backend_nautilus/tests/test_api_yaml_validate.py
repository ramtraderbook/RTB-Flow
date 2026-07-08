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


# ── FIX 1: API pre-flight agrees with the runtime loader ────────────────────────
# The /validate-yaml endpoint (and the inline-backtest pre-flight) must reject
# anything the canonical loader (load_strategies → validate_and_normalize_strategy)
# rejects, and accept what it accepts. Regression guard for the drift where the
# API only ran the LEGACY structural validator.

import tempfile
from pathlib import Path as _Path


def _api_valid(yaml_str: str) -> bool:
    from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    return _validate_yaml_content_static(yaml_str)["valid"]


def _loader_accepts(yaml_str: str, name: str) -> bool:
    """True if load_strategies loads the YAML without raising."""
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.signals.strategy_validator import StrategyValidationError
    with tempfile.TemporaryDirectory() as d:
        (_Path(d) / f"{name}.yaml").write_text(yaml_str, encoding="utf-8")
        try:
            loaded = load_strategies(d, strategy_name=name)
        except (StrategyValidationError, ValueError):
            return False
        return name in loaded


# A YAML that violates a NEW canonical rule but would pass the legacy structural
# check. Each must be flagged invalid by BOTH the API and the loader.
_YAML_BAD_OPERATOR = """\
name: bad_op
direction: LONG
required_conditions:
  - module: general
    indicator: ohlcv_close
    operator: "=>"
    value: 1.0
    description: p
stop_loss:
  type: fixed_pct
  value: 0.5
"""

_YAML_BAD_SL_TYPE = """\
name: bad_sl
direction: LONG
required_conditions:
  - module: general
    indicator: ohlcv_close
    operator: ">"
    value: 1.0
    description: p
stop_loss:
  type: teleport
  value: 0.5
"""

_YAML_MIN_REQUIRED_OOR = """\
name: bad_minreq
direction: LONG
required_conditions:
  - module: general
    indicator: ohlcv_close
    operator: ">"
    value: 1.0
    description: p
optional_conditions:
  min_required: 5
  conditions:
    - module: general
      indicator: vwap_position_5m
      operator: "=="
      value: "above"
      description: q
stop_loss:
  type: fixed_pct
  value: 0.5
"""

_YAML_VALID_CANONICAL = """\
name: good_canonical
direction: LONG
required_conditions:
  - module: general
    indicator: ohlcv_close
    operator: ">"
    value: 1.0
    description: p
exit_config:
  stop_loss:
    type: fixed_pct
    value: 0.5
"""


def test_fix1_api_agrees_valid():
    """A valid YAML: API says valid AND the loader loads it."""
    try:
        import backend_nautilus.api.backtest_routes  # noqa: F401
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")
    assert _api_valid(_YAML_VALID_CANONICAL) is True
    assert _loader_accepts(_YAML_VALID_CANONICAL, "good_canonical") is True


@pytest.mark.parametrize(
    "yaml_str,name",
    [
        (_YAML_BAD_OPERATOR, "bad_op"),
        (_YAML_BAD_SL_TYPE, "bad_sl"),
        (_YAML_MIN_REQUIRED_OOR, "bad_minreq"),
    ],
)
def test_fix1_api_rejects_what_loader_rejects(yaml_str, name):
    """A YAML that violates a NEW canonical rule must be invalid in the API AND
    rejected by the loader — the two must agree."""
    try:
        import backend_nautilus.api.backtest_routes  # noqa: F401
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")
    loader_ok = _loader_accepts(yaml_str, name)
    api_ok = _api_valid(yaml_str)
    assert loader_ok is False, "precondition: the loader must reject this YAML"
    assert api_ok is False, (
        "API disagreed with loader — /validate-yaml accepted a YAML the loader rejects"
    )


def test_fix1_missing_stop_loss_rejected_by_api():
    """A YAML that omits stop_loss (new FIX 2a rule) is rejected by the API."""
    try:
        import backend_nautilus.api.backtest_routes  # noqa: F401
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")
    no_sl = """\
name: no_sl
direction: LONG
required_conditions:
  - module: general
    indicator: ohlcv_close
    operator: ">"
    value: 1.0
    description: p
exit_config:
  max_hold_seconds: 300
"""
    assert _loader_accepts(no_sl, "no_sl") is False
    assert _api_valid(no_sl) is False


def test_malformed_shapes_return_invalid_not_500():
    """Regression: a legacy-valid YAML whose position_size/allowed_market_modes
    is the wrong SHAPE must return valid=False from the API pre-flight, NEVER
    raise (which would 500 the /validate-yaml endpoint). The canonical validator
    layer added by the validator-unification only caught StrategyValidationError;
    a scalar position_size / non-list allowed_market_modes raised
    AttributeError/TypeError and crashed the endpoint. Fixed via precheck shape
    checks + a broad except in _validate_yaml_content_static.
    """
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    bad_position_size = VALID_YAML.replace(
        "position_size:\n  sizing_mode: fixed_usd\n  fixed_usd_amount: 100\n",
        "position_size: big\n",
    )
    bad_market_modes = VALID_YAML + "allowed_market_modes: 5\n"

    for label, doc in (("position_size", bad_position_size),
                       ("allowed_market_modes", bad_market_modes)):
        # Must not raise (no 500) and must report invalid.
        res = _validate_yaml_content_static(doc)
        assert res["valid"] is False, f"{label}: expected invalid, got {res}"
        assert res["errors"], f"{label}: expected an error message"


def test_position_size_without_sizing_mode_is_valid_via_api():
    """Inverse-drift regression: the canonical loader DEFAULTS
    position_size.sizing_mode to 'convergence', so a YAML that omits it (e.g.
    absorption_fade_short.yaml) loads fine at runtime. The API must therefore
    report it valid=True (the legacy 'sizing_mode requerido' complaint is demoted
    to a warning), instead of the pre-existing inverse drift where /validate-yaml
    rejected a strategy the loader accepts. Real strategies without an explicit
    sizing_mode must NOT be false-rejected.
    """
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    no_sizing_mode = """\
name: t_no_sizing_mode
direction: LONG
required_conditions:
  - module: general
    indicator: vwap_position_5m
    operator: "=="
    value: "above"
    description: p
stop_loss:
  type: fixed_pct
  value: 0.5
exit_config:
  max_hold_seconds: 300
position_size:
  base_pct: 5
  per_extra_optional: 2
  max_pct: 10.0
"""
    res = _validate_yaml_content_static(no_sizing_mode)
    assert res["valid"] is True, f"expected valid, got {res}"
    # the legacy strictness is surfaced as a warning, not an error
    assert any("sizing_mode" in w for w in res["warnings"])
    # and the loader agrees it is loadable
    assert _loader_accepts(no_sizing_mode, "t_no_sizing_mode") is True


def test_sizing_mode_demotion_does_not_over_demote_name_or_module_errors():
    """Guard against over-demotion: the sizing_mode reconciliation must match the
    EXACT legacy message ('position_size.sizing_mode: ...') by prefix, NOT a
    substring — otherwise a legacy name/module/timeframe error whose interpolated
    user string merely contains 'sizing_mode' would be wrongly demoted, re-opening
    the name-safe guard (incl. a path-traversal name that flows into a file write).
    """
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    def _doc(name: str) -> str:
        return f"""\
name: "{name}"
direction: LONG
required_conditions:
  - module: general
    indicator: x
    operator: ">"
    value: 1
    description: d
stop_loss:
  type: fixed_pct
  value: 0.5
exit_config:
  max_hold_seconds: 300
position_size:
  base_pct: 5
  per_extra_optional: 2
  max_pct: 10.0
"""

    # A name containing the token 'sizing_mode' (incl. a path-traversal attempt)
    # must STILL be rejected — the name-safe legacy guard is not sizing_mode and
    # must not be demoted.
    for bad_name in ("../../sizing_mode", "bad sizing_mode!"):
        res = _validate_yaml_content_static(_doc(bad_name))
        assert res["valid"] is False, f"name {bad_name!r} should be invalid, got {res}"


# ── A2: empty required_conditions + optional-only + stop_loss is VALID ───────────
# The canonical loader treats empty required_conditions as vacuously True (an
# N-of-M-only strategy gates on optional_conditions). The legacy validator is
# STRICTER — it emits both "required_conditions: debe ser una lista no vacía" AND
# "falta exit_config ... o exit_conditions ..." (this YAML uses a TOP-LEVEL
# stop_loss, no exit_config). Both must be demoted to warnings when the canonical
# layer accepts, so the API agrees with the loader.

_YAML_A2_OPTIONAL_ONLY = """\
name: a2_optional_only
direction: LONG
required_conditions: []
optional_conditions:
  min_required: 1
  conditions:
    - module: general
      indicator: vwap_position_5m
      operator: "=="
      value: "above"
      description: q
stop_loss:
  type: fixed_pct
  value: 0.5
"""


def test_a2_empty_required_optional_only_is_valid_via_api():
    """required_conditions: [] + valid optional + stop_loss → API valid=True,
    matching the loader (both legacy strict errors demoted to warnings)."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    res = _validate_yaml_content_static(_YAML_A2_OPTIONAL_ONLY)
    assert res["valid"] is True, f"expected valid, got {res}"
    # The loader must agree (proves the demotion is safe, not a false-accept).
    assert _loader_accepts(_YAML_A2_OPTIONAL_ONLY, "a2_optional_only") is True
    # Both legacy strictness messages surface as warnings, not errors.
    assert any("required_conditions" in w for w in res["warnings"]), res["warnings"]
    assert any("exit_config" in w for w in res["warnings"]), res["warnings"]


def test_a2_no_name_still_invalid():
    """A2 demotion must NOT loosen unrelated legacy checks: a no-name YAML with
    empty required_conditions is STILL invalid (the name error is not demotable)."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    no_name = _YAML_A2_OPTIONAL_ONLY.replace("name: a2_optional_only\n", "")
    res = _validate_yaml_content_static(no_name)
    assert res["valid"] is False, f"no-name YAML must stay invalid, got {res}"
    assert any("name" in e for e in res["errors"]), res["errors"]


# ── FIX 1: always-fire hole (empty required + min_required 0) is REJECTED ─────────

_YAML_ALWAYS_FIRE = """\
name: always_fire
direction: LONG
required_conditions: []
optional_conditions:
  min_required: 0
  conditions:
    - module: general
      indicator: vwap_position_5m
      operator: "=="
      value: "above"
      description: q
stop_loss:
  type: fixed_pct
  value: 0.5
"""


def test_fix1_always_fire_rejected_by_api_and_loader():
    """empty required + min_required=0 has NO effective entry gate → both the API
    and the loader must reject it (fires every cycle with zero signal basis)."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    res = _validate_yaml_content_static(_YAML_ALWAYS_FIRE)
    assert res["valid"] is False, f"always-fire strategy must be invalid, got {res}"
    assert any("gate de entrada" in e for e in res["errors"]), res["errors"]
    assert _loader_accepts(_YAML_ALWAYS_FIRE, "always_fire") is False


def test_fix1_empty_required_min1_still_valid_via_api():
    """The legit N-of-M case (empty required + min_required>=1) stays VALID."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    res = _validate_yaml_content_static(_YAML_A2_OPTIONAL_ONLY)  # min_required: 1
    assert res["valid"] is True, f"empty required + min_required 1 must be valid, got {res}"


# ── FIX 5: typo'd module name is REJECTED by the API ─────────────────────────────

_YAML_TYPO_MODULE = """\
name: typo_mod
direction: LONG
required_conditions:
  - module: geenral
    indicator: ohlcv_close
    operator: ">"
    value: 1.0
    description: p
stop_loss:
  type: fixed_pct
  value: 0.5
"""


def test_fix5_typo_module_rejected_by_api_and_loader():
    """A condition on a typo'd module NAME ('geenral') is invalid in the API AND
    rejected by the loader."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    res = _validate_yaml_content_static(_YAML_TYPO_MODULE)
    assert res["valid"] is False, f"typo'd module must be invalid, got {res}"
    assert any("desconocido" in e for e in res["errors"]), res["errors"]
    assert _loader_accepts(_YAML_TYPO_MODULE, "typo_mod") is False


# ── allowed_market_modes: explicit [] is REJECTED (dead strategy); null → default ──

_YAML_EMPTY_AMM = """\
name: empty_amm
direction: LONG
required_conditions:
  - module: general
    indicator: ohlcv_close
    operator: ">"
    value: 1.0
    description: p
allowed_market_modes: []
stop_loss:
  type: fixed_pct
  value: 0.5
"""


def test_fix6a_empty_allowed_market_modes_is_rejected():
    """JD follow-up: an explicit empty allowed_market_modes is a DEAD strategy (the
    entry gate requires context.market_mode in the list, so [] never matches → never
    enters). It is now a HARD REJECT in the canonical validator (superseding the old,
    WRONG 'empty = sin restricción' warning), and the loader rejects it too."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    res = _validate_yaml_content_static(_YAML_EMPTY_AMM)
    assert res["valid"] is False, f"empty allowed_market_modes must be invalid, got {res}"
    assert any("allowed_market_modes" in e for e in res["errors"]), res["errors"]
    # And the loader rejects it too (fail-closed at the source).
    assert _loader_accepts(_YAML_EMPTY_AMM, "empty_amm") is False


def test_fix6a_absent_allowed_market_modes_no_warning():
    """Absent allowed_market_modes (defaults to the 4-mode set) → valid, and no
    stale empty-list warning is emitted (the old warning was removed; empty is now
    a hard reject, absent is unrestricted)."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    res = _validate_yaml_content_static(_YAML_VALID_CANONICAL)  # no allowed_market_modes
    assert not any("sin restricción de modo" in w for w in res["warnings"]), res["warnings"]


_YAML_NULL_AMM = """\
name: null_amm
direction: LONG
required_conditions:
  - module: general
    indicator: ohlcv_close
    operator: ">"
    value: 1.0
    description: p
allowed_market_modes:
stop_loss:
  type: fixed_pct
  value: 0.5
"""


def test_null_allowed_market_modes_defaults_not_crash():
    """`allowed_market_modes:` with a null value (YAML None) must behave like an
    ABSENT field = unrestricted (the 4-mode default), NOT like an explicit []. The
    loader coerces present-None → default, so it never reaches the `for mode in
    allowed_market_modes` loop as a raw None (which would TypeError and get silently
    swallowed by load_strategies' generic except → a fail-OPEN silent skip)."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    res = _validate_yaml_content_static(_YAML_NULL_AMM)
    assert res["valid"] is True, f"null allowed_market_modes must be valid (= absent), got {res}"
    # The loader must ACCEPT it (no silent skip) and populate the 4-mode default.
    assert _loader_accepts(_YAML_NULL_AMM, "null_amm") is True

    from backend_nautilus.signals.strategy_loader import load_strategies
    with tempfile.TemporaryDirectory() as d:
        (_Path(d) / "null_amm.yaml").write_text(_YAML_NULL_AMM, encoding="utf-8")
        loaded = load_strategies(d, strategy_name="null_amm")
    strat = loaded["null_amm"]
    assert strat.allowed_market_modes == [
        "TRENDING_BULLISH",
        "TRENDING_BEARISH",
        "RANGE",
        "TRANSITION",
    ], strat.allowed_market_modes


def test_a2_empty_required_without_optional_still_rejected():
    """Empty required AND no optional → canonical rejects ('sin condiciones') →
    canonical_errors non-empty → NO demotion → API invalid (the demotion only
    fires when the canonical layer actually accepts)."""
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    doc = """\
name: a2_no_conditions
direction: LONG
required_conditions: []
stop_loss:
  type: fixed_pct
  value: 0.5
"""
    res = _validate_yaml_content_static(doc)
    assert res["valid"] is False, f"a strategy with no conditions must be invalid, got {res}"


# ── A-LOW1: canonical validator ImportError fails CLOSED ─────────────────────────

def test_a_low1_canonical_import_failure_fails_closed(monkeypatch):
    """If the canonical validator import fails, the endpoint must NOT green-light
    the strategy — it fails closed (valid=False), even for a legacy-clean YAML.

    (Both modules are always importable in practice; this only exercises the
    degraded-import path.)"""
    import sys
    import types as _types

    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    # Inject a fake strategy_loader module WITHOUT parse_strategy_dict so the
    # in-function `from ... import parse_strategy_dict` raises ImportError.
    fake = _types.ModuleType("backend_nautilus.signals.strategy_loader")
    monkeypatch.setitem(sys.modules, "backend_nautilus.signals.strategy_loader", fake)

    res = _validate_yaml_content_static(_YAML_VALID_CANONICAL)
    assert res["valid"] is False, (
        "canonical validator ImportError must fail closed (valid=False), got "
        f"{res}"
    )
    assert any("canónico" in e or "canonical" in e.lower() for e in res["errors"]), res["errors"]


def test_empty_allowed_market_modes_is_rejected_dead_strategy():
    """JD follow-up (Fable LOW): an explicitly-empty allowed_market_modes is a DEAD
    strategy — the entry gate requires context.market_mode in allowed_market_modes,
    so [] never matches and the strategy NEVER enters. Must be REJECTED (symmetric
    with the always-fire 'no entry gate' reject), NOT warned as 'sin restricción'.
    Absent (defaults to all 4 modes) stays valid.
    """
    try:
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
    except ImportError:
        pytest.skip("backtest_routes not importable in this environment")

    base = """\
name: t_amm
direction: LONG
required_conditions:
  - module: general
    indicator: vwap_position_5m
    operator: "=="
    value: above
    description: r
stop_loss:
  type: fixed_pct
  value: 0.5
"""
    empty = _validate_yaml_content_static(base + "allowed_market_modes: []\n")
    assert empty["valid"] is False, f"empty allowed_market_modes must be invalid, got {empty}"
    assert any("allowed_market_modes" in e for e in empty["errors"])
    # legit: one mode, and absent (defaults to all 4) both valid
    assert _validate_yaml_content_static(base + "allowed_market_modes: [RANGE]\n")["valid"] is True
    assert _validate_yaml_content_static(base)["valid"] is True
