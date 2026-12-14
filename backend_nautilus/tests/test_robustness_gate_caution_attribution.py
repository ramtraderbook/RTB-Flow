import json
import logging

import pytest

from backend_nautilus.live.robustness_gate import (
    RobustnessReceiptRejected,
    check_robustness_receipt,
)


@pytest.fixture
def receipt(tmp_path):
    path = tmp_path / "scenarios_example_run" / "scenarios.json"
    path.parent.mkdir()

    def write(verdict):
        path.write_text(json.dumps({
            "promotion_gate": verdict,
            "meta": {"strategy": "example", "generated_at": "2026-01-01T00:00:00+00:00", "strategy_yaml_sha256": "hash"},
        }), encoding="utf-8")
        return path

    return write


@pytest.mark.parametrize("env,arg,reason", [
    ("1", None, "ROBUSTNESS_GATE_ACCEPT_CAUTION is set"),
    (None, True, "explicit operator opt-in"),
    ("1", True, "explicit operator opt-in and ROBUSTNESS_GATE_ACCEPT_CAUTION is set"),
])
def test_caution_attribution(tmp_path, receipt, monkeypatch, caplog, env, arg, reason):
    if env is None:
        monkeypatch.delenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", raising=False)
    else:
        monkeypatch.setenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", env)
    path = receipt("CAUTION")
    with caplog.at_level(logging.WARNING):
        result = check_robustness_receipt(
            "example", str(tmp_path), accept_caution=arg, now=1767225600,
            strategy_yaml_sha256s=frozenset({"hash"}),
        )
    assert result is None
    assert [r.getMessage() for r in caplog.records] == [
        f"Paper-lane robustness-receipt gate: ACCEPTING a CAUTION receipt ({path}, age=0.0d) because {reason}. "
        "The edge may bleed 20-50% under stressed costs -- proceed deliberately."
    ]


@pytest.mark.parametrize("env,arg", [(None, None), ("1", None), (None, True), ("1", True), ("1", False)])
@pytest.mark.parametrize("verdict", ["CAUTION", "ROBUST", "REJECT", "INCONCLUSIVE"])
def test_verdict_policy_unchanged(tmp_path, receipt, monkeypatch, env, arg, verdict):
    if env is None:
        monkeypatch.delenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", raising=False)
    else:
        monkeypatch.setenv("ROBUSTNESS_GATE_ACCEPT_CAUTION", env)
    receipt(verdict)
    kwargs = dict(accept_caution=arg, now=1767225600, strategy_yaml_sha256s=frozenset({"hash"}))
    accepted = verdict == "ROBUST" or (verdict == "CAUTION" and (arg is True or (arg is None and env == "1")))
    if accepted:
        assert check_robustness_receipt("example", str(tmp_path), **kwargs) is None
    else:
        with pytest.raises(RobustnessReceiptRejected) as exc:
            check_robustness_receipt("example", str(tmp_path), **kwargs)
        assert exc.value.best_verdict == verdict
        assert exc.value.bound_fresh_verdicts == (verdict,)
