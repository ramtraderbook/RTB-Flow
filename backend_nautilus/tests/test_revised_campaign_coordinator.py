import hashlib

import yaml

from backend_nautilus.approval.revised_campaign import (
    RevisedCampaignContext,
    RevisedCampaignCoordinator,
    candidate_parameter_vector,
)
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.store import CampaignStore


class _PassGate:
    def __init__(self, gate_id):
        self.gate_id = gate_id

    def evaluate(self, *args, **kwargs):
        campaign_id = kwargs.get("campaign_id") or args[0].campaign_id
        candidate_id = kwargs.get("candidate_id") or args[0].candidate_id
        return GateResult(
            self.gate_id, campaign_id, candidate_id, Verdict.PASS,
            None, None, {"proved": True}, kwargs.get("produced_at_ms", args[0].now_ms if args else 1),
        )


def _brief():
    return StrategyBrief(
        symbol="BTCUSDT", timeframe="5m", directions="both",
        reference_capital=5000, sizing={"mode": "convergence"},
        execution={"leverage": 2}, is_from="2026-01-01", is_to="2026-06-15",
        oos_from="2026-06-16", oos_to="2026-06-30", parameters={}, logic="signal",
    )


def _context(tmp_path, operation_id):
    raw = b"name: revised\
