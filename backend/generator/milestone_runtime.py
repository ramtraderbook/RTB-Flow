"""Productive composition for the bounded milestone coordinator."""

from __future__ import annotations

import hashlib
import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Response

from backend.generator.milestone_coordinator import (
    TERMINAL_STATES,
    MilestoneCoordinator,
    TransientPriceEvidenceError,
)
from backend_nautilus.api.backtest_routes import RunBody, run_backtest
from backend_nautilus.api.fresh_run_artifacts import (
    FreshDispatchOrphaned,
    recover_fresh_dispatch,
    verify_fresh_artifacts,
)


def fidelity_summary_sha256(project_root: Path) -> str:
    path = Path(os.environ.get("RTB_FIDELITY_GATES_SUMMARY", project_root / "fidelity_gates_summary.json"))
    if not path.is_file():
        raise RuntimeError("fidelity_gates_summary.json is required for fresh validation")
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Fourteen UTC days provide the bounded replay's deterministic indicator pre-roll.
FRESH_PREROLL_DAYS = 14


async def launch_fresh(binding: dict[str, Any], yaml_content: str) -> dict[str, Any]:
    economics = binding["economics"]
    signal_start = binding["date_from"]
    preroll_from = (date.fromisoformat(signal_start) - timedelta(days=FRESH_PREROLL_DAYS)).isoformat()
    date_to = binding["date_to"]
    if binding.get("window_semantics") == "exclusive_end":
        date_to = (date.fromisoformat(date_to) - timedelta(days=1)).isoformat()
    try:
        launched = await run_backtest(
            RunBody(
                yaml_content=yaml_content,
                date_from=preroll_from, date_to=date_to, signal_start=signal_start,
                capital=economics["capital_e8"] / 100_000_000,
                leverage=economics["leverage"],
                slippage_pct=economics["slippage_rate_ppb"] / 1_000_000_000 * 100,
                fees_pct=economics["taker_fee_rate_ppb"] / 1_000_000_000 * 100,
                maker_fees_pct=economics["maker_fee_rate_ppb"] / 1_000_000_000 * 100,
                cache_mode="none", execution_mode=binding["execution_mode"],
                planner_mode=binding["planner_mode"], parity_report=True,
                expected_binding=binding,
            ),
            Response(),
        )
    except HTTPException as exc:
        # Public API retains its 409; this in-process port restores the typed
        # cause so a dispatch orphan consumes the durable transient budget.
        if exc.status_code == 409 and isinstance(exc.__cause__, FreshDispatchOrphaned):
            raise exc.__cause__ from None
        raise
    return {
        "nautilus_run_id": launched["run_id"],
        "artifact_dir": launched["fresh_artifact_dir"],
    }


def recover_fresh_attempt(attempt: dict[str, Any]) -> dict[str, Any] | None:
    """Classify a durable Fresh attempt before verification mutates its lifecycle."""
    artifact_dir = attempt.get("artifact_dir")
    nautilus_run_id = attempt.get("nautilus_run_id")
    if not artifact_dir or not nautilus_run_id:
        dispatch_id = attempt.get("dispatch_id")
        if not dispatch_id:
            return None
        # Use the same result root and deterministic identity as run_backtest.
        from backend_nautilus.api import backtest_routes

        nautilus_run_id = f"naut_{dispatch_id}"
        artifact_dir = backtest_routes._RESULTS_DIR / "fresh-artifacts" / nautilus_run_id
    run_dir = Path(artifact_dir)
    recovered = recover_fresh_dispatch(
        run_dir.parent,
        str(nautilus_run_id),
        dict(attempt["expected_binding"]),
    )
    if recovered is not None:
        recovered["terminal"] = (run_dir / "completion.json").is_file()
    return recovered


class MissingSignalLedgerError(TypeError):
    """Persisted shortlist evidence can never pass the bounded preflight: not transient."""


def build_productive_coordinator(storage: Any, project_root: Path, *, fresh_ready=None) -> MilestoneCoordinator:
    def bounded_preflight(row: dict[str, Any], intent: Any, windows: dict[str, Any] | None = None) -> dict[str, Any]:
        import yaml

        from backend.generator.fresh_window import (
            select_bounded_fresh_window,
            verify_sealed_window,
            select_fixed_holdout_window,
            verify_fixed_holdout_window,
            split_design_holdout_window,
        )
        from backend_nautilus.data.price_evidence import (
            build_price_evidence,
            verify_price_evidence,
        )
        from backend_nautilus.execution.economics import (
            InstrumentRules,
            check_executable_order_interval,
            verify_executable_order_receipt,
        )

        ledger = (row.get("evidence") or {}).get("signal_ledger")
        if not isinstance(ledger, dict) or ledger.get("strategy_yaml_sha256") != row.get("yaml_sha256"):
            raise MissingSignalLedgerError("shortlisted candidate lacks a content-bound signal ledger")
        exclusive_is_end = intent.date_window.date_to + timedelta(days=1)
        holdout = (windows or {}).get("holdout_window")
        if holdout is not None:
            design_dates, holdout_dates = split_design_holdout_window(
                intent.date_window.date_from, intent.date_window.date_to)
            expected_design = {"date_from": design_dates[0].isoformat(), "date_to": design_dates[1].isoformat()}
            expected_holdout = {"date_from": holdout_dates[0].isoformat(), "date_to": holdout_dates[1].isoformat()}
            if holdout != expected_holdout or windows.get("design_window") != expected_design:
                raise ValueError("stored design and holdout windows do not match admission")
            from datetime import datetime, timezone
            observations = ledger.get("observations")
            if not isinstance(observations, list) or not observations:
                raise ValueError("accepted signal ledger is empty")
            try:
                signal_days = [datetime.fromtimestamp(int(item["timestamp_ms"]) / 1000, tz=timezone.utc).date()
                               for item in observations]
            except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
                raise ValueError("invalid design signal timestamp") from exc
            if any(not design_dates[0] <= day <= design_dates[1] for day in signal_days):
                raise ValueError("signal ledger contains observations outside design window")
            proposed_window = select_fixed_holdout_window(
                ledger=ledger, holdout=holdout, coverage_start=holdout_dates[0],
                coverage_exclusive_end=exclusive_is_end)
        else:
            proposed_window = select_bounded_fresh_window(
                ledger=ledger, is_start=intent.date_window.date_from,
                is_exclusive_end=exclusive_is_end,
                coverage_start=intent.date_window.date_from,
                coverage_exclusive_end=exclusive_is_end,
            )
        data_root = Path(os.environ.get("RTB_NAUTILUS_DATA_ROOT", project_root / "data"))
        raw_root = data_root / "BTCUSDT" / "aggTrades"
        try:
            evidence = build_price_evidence(
                raw_root, symbol="BTCUSDT", date_from=intent.date_window.date_from.__class__.fromisoformat(proposed_window["date_from"]),
                date_to=intent.date_window.date_from.__class__.fromisoformat(proposed_window["date_to"]),
                expected_yaml_sha256=row["yaml_sha256"],
                required_days=7,
            )
        except TransientPriceEvidenceError:
            raise
        except RuntimeError as exc:
            # Path.resolve(strict=True) raises RuntimeError on a symlink loop
            # (Python 3.11-3.12): a filesystem condition, retried within budget.
            raise TransientPriceEvidenceError(str(exc)) from exc
        try:
            verify_price_evidence(
                evidence,
                raw_root,
                expected_yaml_sha256=row["yaml_sha256"],
                required_days=7,
            )
        except TransientPriceEvidenceError:
            raise
        except (ValueError, RuntimeError) as exc:
            # Evidence was just built with the same binding. A verification failure
            # can reflect raw files changing between reads, not a bad candidate.
            raise TransientPriceEvidenceError(str(exc)) from exc
        coverage_start = intent.date_window.date_from.__class__.fromisoformat(
            evidence["date_from"]
        )
        coverage_exclusive_end = intent.date_window.date_from.__class__.fromisoformat(
            evidence["date_to"]
        )
        if holdout is not None:
            window = select_fixed_holdout_window(
                ledger=ledger, holdout=holdout, coverage_start=coverage_start,
                coverage_exclusive_end=coverage_exclusive_end)
            verify_fixed_holdout_window(
                window, ledger, holdout=holdout, coverage_start=coverage_start,
                coverage_exclusive_end=coverage_exclusive_end)
        else:
            window = select_bounded_fresh_window(
                ledger=ledger, is_start=intent.date_window.date_from,
                is_exclusive_end=exclusive_is_end, coverage_start=coverage_start,
                coverage_exclusive_end=coverage_exclusive_end)
            verify_sealed_window(
                window, ledger, is_start=intent.date_window.date_from,
                is_exclusive_end=exclusive_is_end, coverage_start=coverage_start,
                coverage_exclusive_end=coverage_exclusive_end)
        parsed = yaml.safe_load(row["yaml_content"]) or {}
        if not isinstance(parsed, dict):
            raise ValueError("strategy YAML must be a mapping")
        # Key presence, not truthiness: `position_size: false` or `0` must not
        # silently fall back to the default sizing.
        if "position_size" in parsed:
            sizing = parsed["position_size"]
        elif "position_sizing" in parsed:
            sizing = parsed["position_sizing"]
        else:
            sizing = {}
        if sizing is None:  # an empty `position_size:` key declares no overrides
            sizing = {}
        if not isinstance(sizing, dict):
            # Deterministic candidate defect: reject this rank instead of retrying it forever.
            raise ValueError(f"position_size must be a mapping, got {type(sizing).__name__}")
        mode = str(sizing.get("sizing_mode") or sizing.get("mode") or "convergence")
        if mode == "fixed_usd":
            allocation_mode, allocation = "fixed_usd", Decimal(str(sizing.get("fixed_usd_amount") or 100))
        else:
            allocation_mode = "fraction"
            allocation = Decimal(str(sizing.get("base_pct") or 5)) / Decimal(100)
        receipt = check_executable_order_interval(
            capital=Decimal(str(intent.economics.initial_capital)),
            leverage=Decimal(str(intent.economics.leverage)), allocation=allocation,
            allocation_mode=allocation_mode, min_price=Decimal(evidence["min_price"]),
            max_price=Decimal(evidence["max_price"]),
            rules=InstrumentRules(Decimal("0.001"), Decimal("0.001"), Decimal(100)),
        )
        verify_executable_order_receipt(receipt)
        if not receipt["accepted"]:
            raise ValueError(f"Fresh economics preflight rejected: {receipt['reason']}")
        return {"sealed_window": window, "price_evidence": evidence, "economics_preflight": receipt}

    return MilestoneCoordinator(
        storage,
        launcher=launch_fresh,
        verifier=verify_fresh_artifacts,
        fidelity_gate_sha256=fidelity_summary_sha256(project_root),
        fidelity_gate_sha256_provider=lambda: fidelity_summary_sha256(project_root),
        fresh_ready=fresh_ready,
        planner_mode="strict",
        bounded_profile=True,
        bounded_preflight=bounded_preflight,
        recovery=recover_fresh_attempt,
    )


async def advance_owned_milestone(
    coordinator: MilestoneCoordinator, storage: Any, run_id: str, owner: str
) -> dict[str, Any]:
    if not await storage.claim_milestone(run_id, owner, lease_seconds=30):
        return (await storage.get_milestone(run_id)) or {}
    try:
        state: dict[str, Any] = {}
        for _ in range(3):
            state = await coordinator.tick(run_id)
            if state.get("state") in TERMINAL_STATES or state.get("state") == "VALIDATING":
                return state
        return state
    finally:
        await storage.release_milestone(run_id, owner)
