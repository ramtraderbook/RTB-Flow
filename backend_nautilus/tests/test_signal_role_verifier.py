import pytest

from backend_nautilus.approval.signal_role_verifier import SignalRoleVerifier


def _yaml(required, optional=()):
    return {
        "required_conditions": [
            {"module": "orderflow", "indicator": name, "operator": "==", "value": value}
            for name, value in required
        ],
        "optional_conditions": {
            "min_required": 0,
            "conditions": [
                {"module": "orderflow", "indicator": name, "operator": "==", "value": value}
                for name, value in optional
            ],
        },
    }


def test_requires_mandatory_absorption_and_delta_5m():
    verifier = SignalRoleVerifier.productive()
    receipt = verifier.verify(_yaml([
        ("absorption_active_5m", True), ("delta_dominance_5m", "BUYERS")
    ]))
    assert receipt["accepted"] is True
    assert receipt["mandatory"] == {"absorption": "absorption_active_5m", "delta": "delta_dominance_5m"}

    with pytest.raises(ValueError, match="mandatory delta"):
        verifier.verify(_yaml([("absorption_active_5m", True)]))
    with pytest.raises(ValueError, match="mandatory absorption"):
        verifier.verify(_yaml([("delta_dominance_5m", "BUYERS")]))


def test_cvd_and_oi_are_optional_only_and_cvd_is_4h():
    verifier = SignalRoleVerifier.productive()
    base = [("absorption_active_5m", True), ("delta_dominance_5m", "BUYERS")]
    assert verifier.verify(_yaml(base, [("cvd_4h", 0), ("oi_alignment_4h", "BULLISH")]))["accepted"]
    assert verifier.verify(_yaml(base))["optional"] == {"cvd": None, "open_interest": None}
    with pytest.raises(ValueError, match="optional"):
        verifier.verify(_yaml(base + [("cvd_4h", 0)]))
    with pytest.raises(ValueError, match="4h"):
        verifier.verify(_yaml(base, [("cvd_5m", 0)]))
    with pytest.raises(ValueError, match="optional"):
        verifier.verify(_yaml(base + [("oi_alignment_4h", "BULLISH")]))


def test_names_containing_delta_or_absorption_are_not_capability_evidence():
    verifier = SignalRoleVerifier.productive()
    with pytest.raises(ValueError, match="mandatory absorption"):
        verifier.verify(_yaml([("fake_absorption_5m", True), ("fake_delta_5m", 1)]))
