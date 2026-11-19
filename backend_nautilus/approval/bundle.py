"""Codex-authored, provider-free admission into the P0-5 milestone."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
from typing import Any, Awaitable, Callable, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.generator.models import LLMRunConfig
from backend.generator.strategy_intent import StrategyIntent, StrategyRequest

from backend_nautilus.campaign.process_identity import ProbeError, SystemProcessProbe

from .contracts import sha256_json
from .store import ApprovalStore

logger = logging.getLogger(__name__)


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class AuthoredCandidate(_Frozen):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    yaml: str = Field(min_length=1)
    acceptance_examples: tuple[dict[str, Any], ...] = Field(min_length=1)


class CodexStrategyBundle(_Frozen):
    schema_version: Literal["1.0"] = "1.0"
    strategy_request: StrategyRequest
    campaign_brief: dict[str, Any]
    candidates: tuple[AuthoredCandidate, ...] = Field(min_length=2)

    @model_validator(mode="after")
    def _content_distinct(self) -> "CodexStrategyBundle":
        names = [candidate.name for candidate in self.candidates]
        hashes = [sha256_json(yaml.safe_load(candidate.yaml)) for candidate in self.candidates]
        if len(names) != len(set(names)) or len(hashes) != len(set(hashes)):
            raise ValueError("candidate names and YAMLs must be content-distinct")
        if len(self.candidates) > self.strategy_request.execution_constraints.max_iterations:
            raise ValueError("candidate count exceeds max_iterations")
        from backend_nautilus.campaign.authoring import StrategyBrief
        StrategyBrief(**self.campaign_brief).validate()
        return self

    @property
    def manifest_sha256(self) -> str:
        return sha256_json(self.model_dump(mode="json"))

    @property
    def run_id(self) -> str:
        key = re.sub(r"[^a-zA-Z0-9_-]", "_", self.strategy_request.idempotency_key)
        return f"codex_{key[:40]}_{self.manifest_sha256[:12]}"


class BundleWorkflow:
    """Persist authority first, then run deterministic semantic and SCREENING stages."""

    def __init__(
        self,
        storage: Any,
        approval_store: ApprovalStore,
        *,
        semantic_validator: Callable[[dict[str, Any]], Any] | None = None,
        screening_runner: Callable[[str, dict[str, Any]], Awaitable[None] | None] | None = None,
        clock: Callable[[], int] | None = None,
        probe: Any = None,
        lease_ms: int = 24 * 60 * 60 * 1000,
        screening_in_process: bool = False,
    ) -> None:
        self.storage = storage
        self.approval_store = approval_store
        self.semantic_validator = semantic_validator or self._validate_semantics
        self.screening_runner = screening_runner
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.probe = probe or SystemProcessProbe()
        if lease_ms <= 0:
            raise ValueError('lease must be positive')
        self.lease_ms = lease_ms
        self.screening_in_process = screening_in_process

    async def _heartbeat(self, stage_run_id: str) -> None:
        while True:
            await asyncio.sleep(self.lease_ms / 3000)
            self.approval_store.renew_stage_run(stage_run_id, self.clock(), self.lease_ms)

    @staticmethod
    def _validate_semantics(value: dict[str, Any]) -> bool:
        from backend.signals.semantic_validator import validate_strategy_semantics
        return validate_strategy_semantics(value).is_valid

    async def start(self, bundle: CodexStrategyBundle) -> dict[str, Any]:
        request = bundle.strategy_request
        run = LLMRunConfig(
            run_id=bundle.run_id,
            source="cli",
            strategy_brief=request.strategy_brief,
            direction=request.direction.value,
            trigger_timeframes=[item.value for item in request.trigger_timeframes],
            context_timeframes=[item.value for item in request.context_timeframes],
            backtest_mode=request.execution_constraints.backtest_mode,
            date_from=request.date_window.date_from.isoformat(),
            date_to=request.date_window.date_to.isoformat(),
            max_iterations=request.execution_constraints.max_iterations,
            initial_capital=request.economics.initial_capital,
            leverage=request.economics.leverage,
            slippage_pct=request.economics.slippage_pct,
            taker_fee=request.economics.taker_fee,
            maker_fee=request.economics.maker_fee,
            indicator_filters={"modules": [item.value for item in request.allowed_modules]},
            status="staged",
        )
        generated = [
            {"name": item.name, "yaml": item.yaml}
            for item in bundle.candidates
        ]
        runtime = {
            "generated_strategies": generated,
            "acceptance_examples": {
                item.name: list(item.acceptance_examples) for item in bundle.candidates
            },
            "campaign_brief": bundle.campaign_brief,
            "provider": "none",
            "bundle_source": "codex-tui",
            "fees_pct": request.economics.taker_fee * 100,
            "result_class": "SCREENING",
            "result_usage": "SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED",
        }
        intent = StrategyIntent.seal(request)
        run_id, intent_id, _created = await self.storage.admit_screening_milestone(
            run, intent, runtime
        )
        operation = self.approval_store.start_pending(
            request.idempotency_key, run_id, bundle.manifest_sha256
        )
        self.approval_store.record_receipt(
            operation.operation_id,
            "codex_bundle",
            bundle.manifest_sha256,
            {"run_id": run_id, "intent_id": intent_id, "candidate_count": len(generated)},
        )
        if operation.status in {"COMPLETE", "FAILED"} or operation.state != "BUNDLE_ADMITTED":
            return self._response(operation, run_id)

        for candidate in bundle.candidates:
            try:
                value = yaml.safe_load(candidate.yaml)
                valid = isinstance(value, dict) and bool(self.semantic_validator(value))
            except Exception:
                valid = False
            if not valid:
                failed = self.approval_store.advance(
                    operation.operation_id, operation.version, "FAILED", status="FAILED"
                )
                return self._response(
                    failed, run_id, reason=f"semantic_validation_failed:{candidate.name}"
                )
        screened = any(
            receipt["kind"] == "bundle_screening_completed"
            and receipt["subject_sha256"] == bundle.manifest_sha256
            for receipt in self.approval_store.receipts(operation.operation_id)
        )
        downstream_calls = 0
        if self.screening_runner is not None and not screened:
            try:
                pid, identity = self.probe.current_identity()
                if not identity.alive or identity.created_at is None:
                    raise ProbeError('current identity unavailable')
            except ProbeError:
                return self._response(self.approval_store.get(operation.operation_id), run_id,
                                      reason='bundle_screening_in_progress')
            stage, claimed = self.approval_store.claim_stage_run(
                operation.operation_id, operation.validated_candidate_id, "bundle_screening",
                bundle.manifest_sha256, bundle.manifest_sha256, "bundle_workflow",
                run_id, now_ms=self.clock(), lease_ms=self.lease_ms,
                owner=(pid, identity.created_at), probe=self.probe,
                screening_in_process=self.screening_in_process,
            )
            if not claimed:
                return self._response(self.approval_store.get(operation.operation_id), run_id,
                                      reason="bundle_screening_in_progress")
            try:
                # Completion may have committed between the initial receipt check and claim.
                screened = any(
                    receipt["kind"] == "bundle_screening_completed"
                    and receipt["subject_sha256"] == bundle.manifest_sha256
                    for receipt in self.approval_store.receipts(operation.operation_id)
                )
                if screened:
                    self.approval_store.release_stage_run(stage.stage_run_id)
                else:
                    downstream_calls = 1
                    heartbeat = asyncio.create_task(self._heartbeat(stage.stage_run_id))
                    try:
                        result = self.screening_runner(run_id, runtime)
                        if inspect.isawaitable(result):
                            await result
                    finally:
                        heartbeat.cancel()
                        try:
                            await heartbeat
                        except asyncio.CancelledError:
                            pass
                        except Exception:
                            logger.exception("Bundle screening heartbeat failed for %s", stage.stage_run_id)
                    self.approval_store.complete_stage_run(
                        stage.stage_run_id, bundle.manifest_sha256, now_ms=self.clock(),
                        receipt=("bundle_screening_completed", bundle.manifest_sha256, {"run_id": run_id}),
                    )
            except asyncio.CancelledError:
                # Cancellation of an awaitable does not prove underlying work (e.g.
                # a to_thread worker or subprocess) has stopped. Keep the claim.
                raise
            except BaseException:
                self.approval_store.release_stage_run(stage.stage_run_id)
                raise
        return self._response(self.approval_store.get(operation.operation_id), run_id,
                              downstream_calls=downstream_calls)

    @staticmethod
    def _response(operation, run_id: str, **extra: Any) -> dict[str, Any]:
        return operation.as_dict() | {
            "run_id": run_id,
            "evidence_class": "productive",
            "downstream_calls": 0,
            **extra,
        }
