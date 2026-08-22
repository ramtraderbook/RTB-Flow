def test_skill_documents_server_owned_bounded_fallback():
    assert \"second round\" in skill.lower() and \"must not\" in skill.lower()


def test_skill_and_operator_contract_validate_project_not_edge():
    skill = Path(\"skills/create-bitcoin-strategy/SKILL.md\").read_text(encoding=\"utf-8\")
    operator = Path(
        \"skills/create-bitcoin-strategy/references/operator-contract.md\"
    ).read_text(encoding=\"utf-8\")
    combined = f\"{skill}\

    assert \"project validation, not edge search\" in combined.lower()
    assert \"PRODUCT_REJECTED\" in combined
    assert \"APPROVED_FOR_PAPER\" in combined
    assert \"same-binding recovery\" in combined.lower()
    assert \"PRODUCTIVE\" in combined and \"INJECTED\" in combined
    assert \"INFRASTRUCTURE_ERROR\" in combined
    assert \"do not generate a replacement\" in combined.lower()
    assert \"downstream_calls=0\" in combined
@@
    assert len(skill.split()) < 700


def test_skill_documents_server_owned_bounded_fallback():
    skill = Path("skills/create-bitcoin-strategy/SKILL.md").read_text(encoding="utf-8")
    assert "CodexFallbackBundle" in skill
    assert "provider=none" in skill
    assert "maximum four" in skill.lower()
    assert "infrastructure" in skill.lower() and "same ordinal" in skill.lower()
    assert "second round" in skill.lower() and "must not" in skill.lower()


def test_skill_documents_server_owned_bounded_fallback():
    skill = Path(\"skills/create-bitcoin-strategy/SKILL.md\").read_text(encoding=\"utf-8\")
    assert \"CodexFallbackBundle\" in skill
    assert \"provider=none\" in skill
    assert \"maximum four\" in skill.lower()
    assert \"infrastructure\" in skill.lower() and \"same ordinal\" in skill.lower()
    assert \"second round\" in skill.lower() and \"must not\" in skill.lower()
