from pathlib import Path

from backend_nautilus.approval.evidence_classifier import (
    EvidenceBinding,
    EvidenceClass,
    EvidenceClassifier,
)


def _binding(tmp_path: Path, **changes) -> EvidenceBinding:
    artifact = tmp_path / "wfo.json"
    artifact.write_text('{"verdict":"FAIL"}', encoding="utf-8")
    values = dict(
        producer_id="scripts/run_wfo.py",
        argv=("python", "scripts/run_wfo.py", "--strategy", "strategy.yaml"),
        strategy_sha256="a" * 64,
        window_sha256="b" * 64,
        economics_sha256="c" * 64,
        cache_mode="none",
        evidence_scope="bounded_demo",
        artifact_path=artifact,
        artifact_sha256="",
        coverage_verified=True,
        independently_verified=True,
        returncode=0,
    )
    values.update(changes)
    return EvidenceBinding(**values)


def test_real_allowlisted_verified_artifact_is_productive(tmp_path):
    binding = _binding(tmp_path)
    binding = binding.with_computed_artifact_sha256()

    result = EvidenceClassifier().classify(binding)

    assert result.evidence_class is EvidenceClass.PRODUCTIVE
    assert result.binding_sha256 == binding.binding_sha256


def test_fixture_or_injected_marker_is_never_productive(tmp_path):
    binding = _binding(tmp_path, injected=True).with_computed_artifact_sha256()

    result = EvidenceClassifier().classify(binding)

    assert result.evidence_class is EvidenceClass.INJECTED
    assert result.reason == "nonproductive evidence marker"


def test_hash_or_coverage_failure_is_infrastructure_error(tmp_path):
    binding = _binding(
        tmp_path, artifact_sha256="d" * 64, coverage_verified=False
    )

    result = EvidenceClassifier().classify(binding)

    assert result.evidence_class is EvidenceClass.INFRASTRUCTURE_ERROR
    assert "artifact hash" in result.reason
    assert "coverage" in result.reason


def test_document_like_or_unknown_producer_is_infrastructure_error(tmp_path):
    binding = _binding(
        tmp_path, producer_id="docs/run_wfo.md"
    ).with_computed_artifact_sha256()

    result = EvidenceClassifier().classify(binding)

    assert result.evidence_class is EvidenceClass.INFRASTRUCTURE_ERROR
    assert result.reason == "producer is not allowlisted"
