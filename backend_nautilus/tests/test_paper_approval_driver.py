from backend_nautilus.approval.paper_approval_driver import PaperApprovalDriver
from backend_nautilus.approval.store import ApprovalStore


def test_terminal_classification_returns_zero_downstream_calls():
    result = PaperApprovalDriver().classify("APPROVED_FOR_PAPER", "PASS")

    assert result == {
        "status": "TARGET_REACHED",
        "state": "APPROVED_FOR_PAPER",
        "downstream_calls": 0,
    }


def test_post_mint_driver_claim_returns_existing_live_owner(tmp_path):
    store = ApprovalStore(tmp_path / "approval.db")
    operation = store.start("key", "candidate-1", "a" * 64)

    first, owns_first = PaperApprovalDriver.claim_post_mint_stage(
        store, operation.operation_id, "candidate-1", "wfo", "plan", "input",
        "run_wfo_nautilus.py", "artifacts/wfo.json", now_ms=1, lease_ms=100,
    )
    second, owns_second = PaperApprovalDriver.claim_post_mint_stage(
        store, operation.operation_id, "candidate-1", "wfo", "plan", "input",
        "run_wfo_nautilus.py", "artifacts/wfo.json", now_ms=2, lease_ms=100,
    )

    assert owns_first is True
    assert owns_second is False
    assert second.stage_run_id == first.stage_run_id
