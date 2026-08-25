from __future__ import annotations

import concurrent.futures

import pytest

from backend_nautilus.approval.contracts import BindingConflict
from backend_nautilus.approval.fallback_bundle import candidate_identity
from backend_nautilus.approval.store import ApprovalStore


BASE = """name: Alpha
direction: LONG
timeframes: [5m]
indicators: [cvd_5m]
entry:
  conditions: [cvd_5m > 0]
risk: {stop_loss_pct: 1}
exit: {take_profit_pct: 2}
"""


def _round(store: ApprovalStore) -> str:
    op = store.start("fallback-test", "original", "a" * 64)
    content, semantic = candidate_identity(BASE)
    store.register_original_identity(op.operation_id, "original", content, semantic)
    return store.create_fallback_round(
        operation_id=op.operation_id,
        trigger_candidate_id="original",
        wfo_gate_result_id=17,
        wfo_receipt_sha256="b" * 64,
        authorization_checkpoint_id="approved-checkpoint",
    )["round_id"]


def test_identity_rejects_rename_and_risk_only_change(tmp_path):
    store = ApprovalStore(tmp_path / "approval.db")
    round_id = _round(store)
    renamed = BASE.replace("Alpha", "Renamed").replace("stop_loss_pct: 1", "stop_loss_pct: 3")
    content, semantic = candidate_identity(renamed)

    with pytest.raises(BindingConflict, match="semantic"):
        store.allocate_fallback_candidate(
            round_id=round_id,
            bundle_manifest_sha256="c" * 64,
            content_sha256=content,
            semantic_sha256=semantic,
            governed_hashes={},
        )

    assert store.list_fallback_candidates(round_id) == []


def test_identity_accepts_distinct_signal_projection(tmp_path):
    store = ApprovalStore(tmp_path / "approval.db")
    round_id = _round(store)
    distinct = BASE.replace("cvd_5m > 0", "cvd_5m < -10").replace("LONG", "SHORT")
    content, semantic = candidate_identity(distinct)
    row = store.allocate_fallback_candidate(
        round_id=round_id,
        bundle_manifest_sha256="d" * 64,
        content_sha256=content,
        semantic_sha256=semantic,
        governed_hashes={"yaml": content},
    )

    assert row["ordinal"] == 1
    assert row["state"] == "ALLOCATED"
    assert row["p0_run_id"].startswith(f"fallback:{round_id}:1:")


def test_ordinal_is_permanent_and_infra_resumes_same_candidate(tmp_path):
    store = ApprovalStore(tmp_path / "approval.db")
    round_id = _round(store)
    content, semantic = candidate_identity(BASE.replace("LONG", "SHORT"))
    first = store.allocate_fallback_candidate(
        round_id=round_id,
        bundle_manifest_sha256="e" * 64,
        content_sha256=content,
        semantic_sha256=semantic,
        governed_hashes={},
    )
    blocked = store.set_fallback_disposition(first["candidate_id"], "INFRA_BLOCKED")

    assert blocked["ordinal"] == 1
    assert store.current_fallback_candidate(round_id)["candidate_id"] == first["candidate_id"]
    with pytest.raises(BindingConflict, match="current candidate"):
        store.allocate_fallback_candidate(
            round_id=round_id,
            bundle_manifest_sha256="f" * 64,
            content_sha256="1" * 64,
            semantic_sha256="2" * 64,
            governed_hashes={},
        )


def test_concurrent_fourth_ordinal_has_exactly_one_winner(tmp_path):
    path = tmp_path / "approval.db"
    store = ApprovalStore(path)
    round_id = _round(store)
    for index in range(1, 4):
        yaml_text = BASE.replace("cvd_5m > 0", f"cvd_5m > {index}")
        content, semantic = candidate_identity(yaml_text)
        row = store.allocate_fallback_candidate(
            round_id=round_id, bundle_manifest_sha256=str(index) * 64,
            content_sha256=content, semantic_sha256=semantic, governed_hashes={},
        )
        store.set_fallback_disposition(row["candidate_id"], "PRODUCT_REJECTED")

    def allocate(value: int):
        yaml_text = BASE.replace("cvd_5m > 0", f"cvd_5m > {value}")
        content, semantic = candidate_identity(yaml_text)
        return ApprovalStore(path).allocate_fallback_candidate(
            round_id=round_id, bundle_manifest_sha256=str(value) * 64,
            content_sha256=content, semantic_sha256=semantic, governed_hashes={},
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(allocate, value) for value in (40, 41)]
    successes = [future.result() for future in futures if future.exception() is None]

    assert [row["ordinal"] for row in successes] == [4]
    assert len(store.list_fallback_candidates(round_id)) == 4


def test_fourth_rejection_closes_round_and_second_round_is_refused(tmp_path):
    store = ApprovalStore(tmp_path / "approval.db")
    round_id = _round(store)
    for index in range(1, 5):
        text = BASE.replace("cvd_5m > 0", f"cvd_5m > {index}")
        content, semantic = candidate_identity(text)
        row = store.allocate_fallback_candidate(
            round_id=round_id, bundle_manifest_sha256=str(index) * 64,
            content_sha256=content, semantic_sha256=semantic, governed_hashes={},
        )
        store.set_fallback_disposition(row["candidate_id"], "PRODUCT_REJECTED")

    assert store.get_fallback_round(round_id)["state"] == "FALLBACK_EXHAUSTED"
    with pytest.raises(BindingConflict, match="one fallback round"):
        op = store.get_fallback_round(round_id)["operation_id"]
        store.create_fallback_round(
            operation_id=op, trigger_candidate_id="other", wfo_gate_result_id=18,
            wfo_receipt_sha256="9" * 64, authorization_checkpoint_id="another",
        )
