"""Validation tests for docs/ORDERFLOW_COVERAGE_MATRIX.md.

Tests:
  1. File exists and is non-empty.
  2. Required sections are present (Módulo 3.0, 3.1, 3.2, 3.3).
  3. Deferred redesign entries reference canonical-orderflow-semantics-redesign.
  4. All ported actors (liq_*, funding_*, net_*) are documented as ported.
  5. sweep_direction normalization contract is documented.
"""
from __future__ import annotations

from pathlib import Path


DOC_PATH = Path("docs/ORDERFLOW_COVERAGE_MATRIX.md")


def _read_doc() -> str:
    assert DOC_PATH.exists(), f"{DOC_PATH} does not exist"
    return DOC_PATH.read_text(encoding="utf-8")


class TestCoverageMatrixDocExists:
    """File existence and basic structure."""

    def test_file_exists(self):
        assert DOC_PATH.exists(), f"{DOC_PATH} does not exist"

    def test_file_is_non_empty(self):
        content = _read_doc()
        assert len(content) > 500, f"Doc is too short ({len(content)} chars)"

    def test_has_title(self):
        content = _read_doc()
        assert "# OrderFlow Coverage Matrix" in content, "Missing title"

    def test_last_updated_present(self):
        content = _read_doc()
        assert "Last updated" in content, "Missing 'Last updated' line"


class TestCoverageMatrixSections:
    """Required sections are present."""

    def test_modulo_3_0_section(self):
        content = _read_doc()
        assert "## Módulo 3.0 — General" in content, "Missing 3.0 section"

    def test_modulo_3_1_section(self):
        content = _read_doc()
        assert "## Módulo 3.1 — Order Flow" in content, "Missing 3.1 section"

    def test_modulo_3_2_section(self):
        content = _read_doc()
        assert "## Módulo 3.2 — Depth" in content, "Missing 3.2 section"

    def test_modulo_3_3_section(self):
        content = _read_doc()
        assert "## Módulo 3.3 — Technical" in content, "Missing 3.3 section"

    def test_sweep_direction_normalization_section(self):
        content = _read_doc()
        assert "sweep_direction Normalization" in content, "Missing sweep_direction normalization section"

    def test_deferral_section(self):
        content = _read_doc()
        assert "## Deferral: Semantics Redesign" in content, "Missing deferral section"

    def test_summary_section(self):
        content = _read_doc()
        assert "## Summary" in content, "Missing summary section"


class TestCoverageMatrixPortedActors:
    """Ported actors documented correctly."""

    def test_liquidation_actor_documented(self):
        content = _read_doc()
        assert "LiquidationActor" in content, "LiquidationActor not found in doc"
        assert "145-key" in content, "145-key parity note missing"

    def test_funding_actor_documented(self):
        content = _read_doc()
        assert "FundingActor" in content, "FundingActor not found in doc"
        assert "PR2" in content, "PR2 reference missing"

    def test_net_positions_actor_documented(self):
        content = _read_doc()
        assert "NetPositionsActor" in content, "NetPositionsActor not found in doc"
        assert "PR3" in content, "PR3 reference missing"
        assert "8-key" in content, "8-key parity note missing"

    def test_liq_not_marked_unsupported(self):
        content = _read_doc()
        # liq_* row should show "✅ ported" not "❌ not ported"
        lines = content.split("\n")
        liq_row = None
        for line in lines:
            if "`liq_*`" in line:
                liq_row = line
                break
        assert liq_row is not None, "liq_* row not found"
        assert "✅ ported" in liq_row, f"liq_* not marked as ported: {liq_row}"


class TestDeferralDocumentation:
    """Deferred redesign entries are properly documented."""

    def test_sweep_deferral(self):
        content = _read_doc()
        assert "canonical-orderflow-semantics-redesign" in content, (
            "Missing deferral reference"
        )
        # sweep row must reference the redesign
        lines = content.split("\n")
        sweep_row = None
        for line in lines:
            if "`sweep_*`" in line:
                sweep_row = line
                break
        assert sweep_row is not None, "sweep_* row not found"
        assert "redesign" in sweep_row.lower(), (
            f"sweep_* must reference redesign: {sweep_row}"
        )

    def test_trapped_deferral(self):
        content = _read_doc()
        lines = content.split("\n")
        trapped_row = None
        for line in lines:
            if "`trapped_*`" in line:
                trapped_row = line
                break
        assert trapped_row is not None, "trapped_* row not found"
        assert "redesign" in trapped_row.lower(), (
            f"trapped_* must reference redesign: {trapped_row}"
        )

    def test_absorption_deferral(self):
        content = _read_doc()
        lines = content.split("\n")
        abs_row = None
        for line in lines:
            if "`absorption_*`" in line:
                abs_row = line
                break
        assert abs_row is not None, "absorption_* row not found"
        assert "redesign" in abs_row.lower(), (
            f"absorption_* must reference redesign: {abs_row}"
        )

    def test_imbalance_deferral(self):
        content = _read_doc()
        lines = content.split("\n")
        imb_row = None
        for line in lines:
            if "`imbalance_*`" in line:
                imb_row = line
                break
        assert imb_row is not None, "imbalance_* row not found"
        assert "redesign" in imb_row.lower(), (
            f"imbalance_* must reference redesign: {imb_row}"
        )


class TestCoverageMatrixAbsentData:
    """Absent-data behavior is documented."""

    def test_absent_data_column_exists(self):
        content = _read_doc()
        assert "Absent Data" in content, "Missing 'Absent Data' column header"

    def test_none_behavior_documented(self):
        content = _read_doc()
        none_count = content.count("None")
        assert none_count >= 10, (
            f"Expected at least 10 'None' references for absent-data, got {none_count}"
        )
