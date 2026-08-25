from pathlib import Path


def test_skill_documents_honest_terminal_and_same_binding_recovery():
    skill = Path("skills/create-bitcoin-strategy/SKILL.md").read_text(encoding="utf-8")

    assert "project validation, not edge search" in skill.lower()
    assert "APPROVED_FOR_PAPER" in skill
    assert "PRODUCT_REJECTED" in skill
    assert "same-binding recovery" in skill.lower()
    assert "PRODUCTIVE" in skill
    assert "INJECTED" in skill
    assert "INFRASTRUCTURE_ERROR" in skill
    assert "downstream_calls=0" in skill


def test_skill_keeps_historical_fallback_non_authoritative():
    skill = Path("skills/create-bitcoin-strategy/SKILL.md").read_text(encoding="utf-8")

    assert "CodexFallbackBundle" in skill
    assert "provider=none" in skill
    assert "maximum four" in skill.lower()
    assert "second round" in skill.lower()
    assert "must not" in skill.lower()
