"""Live Exp2 2026-11-24: a shortlisted milestone candidate never reached Replay.

The worker receipt (backend_nautilus/signals/signal_observations.py) has no
``ledger_sha256``; build_screening_evidence required it, so no candidate ever got a
``signal_ledger``. The bounded preflight then raised on every recovery pass, forever.
"""
import asyncio
import types

import pytest

from backend.generator.screening_priority import build_screening_evidence

YAML_SHA = "a" * 64


def _receipt(count):
    return {
        "schema_version": "1.0",
        "strategy_yaml_sha256": YAML_SHA,
        "count": count,
        "observations": [{"side": "LONG", "timestamp_ms": 1_754_000_000_000 + i} for i in range(count)],
    }


def _metrics(**extra):
    base = {"result_class": "SCREENING", "eval_clean": True, "coverage_observed": 2, "coverage_expected": 2}
    base.update(extra)
    return base


def _evidence(metrics):
    return build_screening_evidence(metrics, semantic_valid=True, indicators_supported=True)


def test_worker_receipt_without_hash_becomes_the_signal_ledger():
    receipt = _receipt(3)
    evidence = _evidence(_metrics(entry_signal_count=3, entry_signal_observations=receipt))
    assert evidence["eligible"] is True
    assert evidence["signal_ledger"] == receipt


def test_receipt_with_an_explicit_hash_is_still_accepted():
    receipt = {**_receipt(2), "ledger_sha256": "b" * 64}
    assert _evidence(_metrics(entry_signal_count=2, entry_signal_observations=receipt))["signal_ledger"] == receipt


@pytest.mark.parametrize("receipt", [
    {**_receipt(3), "count": 2},                       # count disagrees with the observations
    {**_receipt(3), "observations": "x"},              # not a list
    {**_receipt(3), "strategy_yaml_sha256": None},     # not bound to a YAML
    {**_receipt(3), "ledger_sha256": 5},               # malformed explicit hash
])
def test_inconsistent_receipts_are_not_a_signal_ledger(receipt):
    assert "signal_ledger" not in _evidence(_metrics(entry_signal_count=3, entry_signal_observations=receipt))


def test_receipt_count_must_match_the_signal_count():
    assert "signal_ledger" not in _evidence(_metrics(entry_signal_count=4, entry_signal_observations=_receipt(3)))


def test_recovery_closes_a_milestone_whose_shortlist_lacks_a_ledger(monkeypatch):
    from backend.api import generator_routes
    from backend.generator import milestone_runtime

    calls = []

    class Storage:
        async def list_nonterminal_milestones(self):
            return ["stuck_run", "healthy_run"]

        async def mark_milestone_exhausted(self, run_id, reason):
            calls.append((run_id, reason))

    async def advance(coordinator, storage, run_id, owner):
        if run_id == "stuck_run":
            raise milestone_runtime.MissingSignalLedgerError("shortlisted candidate lacks a content-bound signal ledger")
        return {"run_id": run_id}

    monkeypatch.setattr(generator_routes, "_storage", Storage())
    monkeypatch.setattr(generator_routes, "_milestone_coordinator", types.SimpleNamespace())
    monkeypatch.setattr(milestone_runtime, "advance_owned_milestone", advance)
    recovered = asyncio.run(generator_routes.run_milestone_recovery_pass())
    assert calls == [("stuck_run", "missing_signal_ledger")]
    assert recovered == [{"run_id": "healthy_run"}]


def test_recovery_keeps_retrying_transient_errors(monkeypatch):
    from backend.api import generator_routes
    from backend.generator import milestone_runtime

    calls = []

    class Storage:
        async def list_nonterminal_milestones(self):
            return ["busy_run"]

        async def mark_milestone_exhausted(self, run_id, reason):
            calls.append((run_id, reason))

    async def advance(coordinator, storage, run_id, owner):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(generator_routes, "_storage", Storage())
    monkeypatch.setattr(generator_routes, "_milestone_coordinator", types.SimpleNamespace())
    monkeypatch.setattr(milestone_runtime, "advance_owned_milestone", advance)
    assert asyncio.run(generator_routes.run_milestone_recovery_pass()) == []
    assert calls == []


def test_missing_ledger_error_stays_a_type_error():
    from backend.generator.milestone_runtime import MissingSignalLedgerError
    assert issubclass(MissingSignalLedgerError, TypeError)
