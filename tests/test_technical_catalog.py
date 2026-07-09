"""Tests for Módulo 3.3 technical-indicator keys in the semantic catalog —
RTB-Flow v1.0 (change: module-33-technical-audit-hardening, finding #10).

The TechnicalIndicatorsActor (backend_nautilus/indicators/technical/) publishes
26 keys × 5 TFs = 130 registry keys. They are net-new to the Nautilus engine
(no legacy IndicatorRegistry counterpart), so — like VPIN / flow_ema /
changepoint — they must be advertised in semantic_catalog.yaml to be reachable
by the LLM Generator and the manual catalog-validation path.

NOTE: the three newest keys per TF — adx_{tf}, macd_signal_{tf}, macd_hist_{tf}
(Módulo 3.3.1) — are now advertised in semantic_catalog.yaml AND bridged into the
LLM catalog (change: indicator-debt). adx_{tf} carries the technical_trend family
(trend STRENGTH, direction-agnostic); macd_signal_{tf} / macd_hist_{tf} carry
technical_momentum. They are covered by the representative-key checks below.

Only the single genuinely-unreachable high-TF long-period MA — ema_1D_200
(~200 days of warmup) — is deliberately OMITTED from the catalog: advertising a
permanently-dead key as freely usable would be dishonest (finding #7).

ema_4h_200 (~33d), sma_1D_50 / ema_1D_50 (~50d) DO initialize and converge in a
realistic 2-6 month Replay Nautilus window (the repo has ~516 contiguous days),
so they are ADVERTISED with an explicit long-warmup caveat (MED-1).
"""
from __future__ import annotations

import pytest

from backend.signals.semantic_validator import (
    load_semantic_catalog,
    load_semantic_catalog_module_map,
)
from backend.signals.strategy_validator import validate_strategy_dict_with_catalog

TFS = ["5m", "15m", "1h", "4h", "1D"]

# Representative reliably-usable keys spanning every technical family.
REPRESENTATIVE_KEYS = [
    "atr_5m", "atr_1h",
    "bb_5m_upper", "bb_5m_middle", "bb_5m_lower", "bb_5m_width",
    "donchian_5m_upper", "donchian_1h_lower",
    "keltner_5m_upper", "keltner_4h_lower",
    "rsi_5m", "rsi_15m", "rsi_1h", "rsi_4h", "rsi_1D",
    "stoch_5m_k", "stoch_5m_d",
    "roc_5m", "roc_1D",
    "macd_5m", "macd_1h",
    "macd_signal_5m", "macd_signal_1h", "macd_hist_5m", "macd_hist_1D",
    "adx_5m", "adx_1h", "adx_1D",
    "ema_5m_20", "ema_5m_50", "ema_5m_200", "ema_1h_200",
    "sma_5m_50",
    "wma_5m_20",
    "dmi_plus_5m", "dmi_minus_5m", "dmi_plus_4h",
]

# Genuinely never-init in a realistic window (finding #7): must be ABSENT.
FLAGGED_NEVER_INIT_KEYS = ["ema_1D_200"]

# Long-warmup but reachable in multi-month windows (MED-1): ADVERTISED with a
# caveat. Must be PRESENT and carry a warmup note in their description.
LONG_WARMUP_ADVERTISED_KEYS = ["ema_4h_200", "sma_1D_50", "ema_1D_50"]


@pytest.fixture(scope="module")
def catalog() -> dict:
    return load_semantic_catalog()


@pytest.fixture(scope="module")
def catalog_names(catalog) -> set:
    return set(catalog.keys())


@pytest.fixture(scope="module")
def module_map() -> dict:
    return load_semantic_catalog_module_map()


def _cond(indicator: str, operator: str = ">", value: object = 0) -> dict:
    return {
        "module": "technical",
        "indicator": indicator,
        "operator": operator,
        "value": value,
        "description": f"test {indicator}",
    }


def _minimal_strategy(indicator: str) -> dict:
    return {
        "name": "test_technical_strategy",
        "direction": "LONG",
        "required_conditions": [_cond(indicator)],
        "exit_config": {"stop_loss": {"type": "pct_from_entry", "value": 0.5}},
    }


# ═══════════════════════════════════════════════════════════════════════════════
# Discoverability — technical families present
# ═══════════════════════════════════════════════════════════════════════════════


class TestTechnicalFamiliesPresent:
    @pytest.mark.parametrize("key", REPRESENTATIVE_KEYS)
    def test_representative_key_present(self, catalog_names: set, key: str) -> None:
        assert key in catalog_names, (
            f"'{key}' must be advertised in semantic_catalog.yaml (finding #10)."
        )

    @pytest.mark.parametrize("key", REPRESENTATIVE_KEYS)
    def test_key_nested_under_technical_module(self, module_map: dict, key: str) -> None:
        assert module_map.get(key) == "technical", (
            f"'{key}' must live under the 'technical:' top-level section, "
            f"got module={module_map.get(key)!r}."
        )

    @pytest.mark.parametrize("key", REPRESENTATIVE_KEYS)
    def test_key_data_type_is_float(self, catalog: dict, key: str) -> None:
        assert catalog[key].get("data_type") == "float"

    def test_all_five_tfs_of_rsi_present(self, catalog_names: set) -> None:
        for tf in TFS:
            assert f"rsi_{tf}" in catalog_names, f"rsi_{tf} missing"

    def test_family_and_horizon_are_valid_schema_values(self, catalog: dict) -> None:
        """Every technical entry uses a valid closed family/horizon/role_hint,
        so the semantic validator's R0x rules apply cleanly."""
        from backend.signals.semantic_validator import (
            VALID_FAMILIES, VALID_HORIZONS, VALID_ROLE_HINTS,
        )
        for key in REPRESENTATIVE_KEYS:
            e = catalog[key]
            assert e.get("family") in VALID_FAMILIES, f"{key}: bad family {e.get('family')!r}"
            assert e.get("horizon") in VALID_HORIZONS, f"{key}: bad horizon {e.get('horizon')!r}"
            assert e.get("role_hint") in VALID_ROLE_HINTS, f"{key}: bad role_hint"

    def test_family_matches_indicator_type(self, catalog: dict) -> None:
        """Technical keys must carry a type-specific technical_* family (never the
        orderflow 'market_structure' family) so the combinator treats them as
        diverse convergence families. Mapping is by key prefix.
        """
        prefix_to_family = {
            "technical_momentum": ("rsi_", "stoch_", "roc_", "macd_"),
            "technical_volatility": ("atr_", "bb_", "donchian_", "keltner_"),
            "technical_trend": ("ema_", "sma_", "wma_", "dmi_", "adx_"),
        }

        def expected_family(key: str) -> str:
            for fam, prefixes in prefix_to_family.items():
                if key.startswith(prefixes):
                    return fam
            raise AssertionError(f"{key}: no technical family mapping for prefix")

        for key in REPRESENTATIVE_KEYS:
            actual = catalog[key].get("family")
            assert actual != "market_structure", (
                f"{key}: technical keys must not reuse orderflow 'market_structure'"
            )
            assert actual == expected_family(key), (
                f"{key}: expected family {expected_family(key)!r}, got {actual!r}"
            )


# ═══════════════════════════════════════════════════════════════════════════════
# Honesty — never-init high-TF long-period keys are NOT advertised
# ═══════════════════════════════════════════════════════════════════════════════


class TestNeverInitKeysNotAdvertised:
    @pytest.mark.parametrize("key", FLAGGED_NEVER_INIT_KEYS)
    def test_flagged_key_absent(self, catalog_names: set, key: str) -> None:
        assert key not in catalog_names, (
            f"'{key}' never initializes in a realistic window "
            f"(finding #7) — it must NOT be advertised as freely usable."
        )

    @pytest.mark.parametrize("key", LONG_WARMUP_ADVERTISED_KEYS)
    def test_long_warmup_key_present(self, catalog_names: set, key: str) -> None:
        assert key in catalog_names, (
            f"'{key}' converges in a realistic multi-month window (MED-1) — it "
            f"must be advertised (re-added to the catalog)."
        )

    @pytest.mark.parametrize("key", LONG_WARMUP_ADVERTISED_KEYS)
    def test_long_warmup_key_has_caveat(self, catalog: dict, key: str) -> None:
        desc = (catalog[key].get("semantic_description") or "").lower()
        assert "warmup" in desc or "warm-up" in desc or "dias de ventana" in desc, (
            f"'{key}' must carry an explicit long-warmup caveat in its "
            f"description (MED-1). Got: {catalog[key].get('semantic_description')!r}"
        )

    @pytest.mark.parametrize("key", LONG_WARMUP_ADVERTISED_KEYS)
    def test_long_warmup_key_family_is_trend(self, catalog: dict, key: str) -> None:
        assert catalog[key].get("family") == "technical_trend"


# ═══════════════════════════════════════════════════════════════════════════════
# Validation path — a technical condition passes catalog-based validation
# ═══════════════════════════════════════════════════════════════════════════════


class TestTechnicalValidationPath:
    @pytest.mark.parametrize("key", ["rsi_5m", "ema_5m_20", "macd_1h", "atr_4h", "roc_5m"])
    def test_technical_condition_passes_catalog_validation(
        self, catalog: dict, catalog_names: set, key: str,
    ) -> None:
        """END-TO-END guard (HIGH-1 + HIGH-3): a `module: technical` condition
        must produce ZERO validation errors — not merely no 'no existe' error.

        The prior version filtered only errors containing 'no existe', so the
        poison-pill `module='technical' inválido` error (VALID_MODULES lacked
        'technical') slipped through and the test stayed green while validation
        actually REJECTED every technical condition. Assert full validity."""
        yaml_dict = _minimal_strategy(key)
        errors = validate_strategy_dict_with_catalog(
            yaml_dict, allowed_names=catalog_names, catalog=catalog,
        )
        assert errors == [], (
            f"'{key}' (module: technical) must pass validate_strategy_dict_with_catalog "
            f"with NO errors after VALID_MODULES includes 'technical'. Errors: {errors}"
        )

    def test_flagged_never_init_key_does_not_validate(
        self, catalog: dict, catalog_names: set,
    ) -> None:
        """A flagged never-init key must fail name validation (it is absent) —
        the LLM cannot silently author a permanently-dead ema_1D_200 condition."""
        yaml_dict = _minimal_strategy("ema_1D_200")
        errors = validate_strategy_dict_with_catalog(
            yaml_dict, allowed_names=catalog_names, catalog=catalog,
        )
        assert any("ema_1D_200" in e for e in errors), (
            "ema_1D_200 is omitted from the catalog and must not validate as a "
            f"known indicator. Errors: {errors}"
        )
