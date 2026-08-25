import json

import pytest

from backend_nautilus.approval.contracts import UnsafeArtifact
from backend_nautilus.approval.semantic_reproducer import read_signal_receipt


def test_read_signal_receipt_returns_bound_observation_summary(tmp_path):
    path = tmp_path / "signals.json"
    path.write_text(json.dumps({
        "window": {"from": "2026-01-01", "to": "2026-01-02"},
        "entry_signal_observations": {
            "strategy_yaml_sha256": "a" * 64,
            "observations": [{"side": "LONG"}, {"side": "SHORT"}],
            "count": 2,
        },
    }))

    observed = read_signal_receipt(path, "a" * 64, {"from": "2026-01-01", "to": "2026-01-02"})

    assert observed["count"] == 2
    assert observed["sides"] == ["LONG", "SHORT"]


def test_read_signal_receipt_rejects_mismatched_binding(tmp_path):
    path = tmp_path / "signals.json"
    path.write_text(json.dumps({
        "date_from": "2026-01-01", "date_to": "2026-01-02",
        "strategy_yaml_sha256": "b" * 64, "observations": [], "count": 0,
    }))

    with pytest.raises(UnsafeArtifact, match="not bound"):
        read_signal_receipt(path, "a" * 64, {"from": "2026-01-01", "to": "2026-01-02"})
