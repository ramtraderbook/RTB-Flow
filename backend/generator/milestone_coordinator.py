"""Durable coordinator for the SCREENING-bounded Generator milestone."""

from __future__ import annotations

import inspect
import math
import time
from datetime import date
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from backend.generator.fitness import effective_llm_fitness_targets
from backend.generator.screening_gates import ScreeningGateConfig, activity_trade_bounds
from backend.generator.screening_priority import rank_screening_candidates
from backend.generator.strategy_intent import canonical_economics_binding

TERMINAL_STATES = {"VALIDATED", "COMPLETED_NO_VALIDATED_CANDIDATE", "FAILED"}
FORBIDDEN_TRANSITIONS = {"SAVE", "CAMPAIGN", "PAPER", "TESTNET", "MAINNET"}
PREFLIGHT_RETRY_MAX_ATTEMPTS = 50
PREFLIGHT_RETRY_MAX_SECONDS = 15 * 60


class TransientPriceEvidenceError(RuntimeError):
    """Fresh price evidence could not be reproduced."""


class DownstreamTransitionRejected(ValueError):
    pass


async def _resolve(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class MilestoneCoordinator:
    """Advance at most one durable transition per tick.

    This class intentionally accepts only fresh launch/verify ports. There is no
    dependency capable of saving strategies or entering an execution campaign.
    """

    def __init__(
        self,
        storage: Any,
        *,
        launcher: Callable[[dict[str, Any], str], Awaitable[dict[str, Any]]] | None,
        verifier: Callable[[str, dict[str, Any]], Any] | None,
        fidelity_gate_sha256: str = "0" * 64,
        fidelity_gate_sha256_provider: Callable[[], str] | None = None,
        fresh_ready: Callable[[], Any] | None = None,
        planner_mode: str = "strict",
        bounded_profile: bool = False,
        bounded_preflight: Callable[[dict[str, Any], Any], Any] | None = None,
        recovery: Callable[[dict[str, Any]], Any] | None = None,
        dispatch_owner: str | None = None,
        dispatch_lease_seconds: int = 30,
    ) -> None:
        self._storage = storage
        self._launcher = launcher
        self._verifier = verifier
        self._fidelity_gate_sha256 = fidelity_gate_sha256
        self._fidelity_gate_sha256_provider = fidelity_gate_sha256_provider
        self._fresh_ready = fresh_ready
        self._planner_mode = planner_mode
        self._bounded_profile = bounded_profile
        self._bounded_preflight = bounded_preflight
        self._recovery = recovery
        self._dispatch_owner = dispatch_owner or f"coordinator_{uuid4().hex}"
        self._dispatch_lease_seconds = dispatch_lease_seconds
        # Process-local by design: restarting Lab resets the retry budget.
        self._preflight_failures: dict[tuple[str, int], tuple[float, int]] = {}

    async def _dispatch_attempt(
        self, run_id: str, attempt: dict[str, Any], yaml_content: str
    ) -> dict[str, Any]:
        if not attempt.get("dispatch_claimed"):
            current = (await self._storage.get_milestone(run_id)) or {}
            current["strategy_id"] = attempt["strategy_id"]
            current["attempt_id"] = attempt["attempt_id"]
            return current
        if self._launcher is None:
            raise RuntimeError("fresh launcher is unavailable")
        try:
            launched = await _resolve(
                self._launcher(attempt["expected_binding"], yaml_content)
            )
        except Exception as exc:  # noqa: BLE001 - external launch must fail closed durably
            if type(exc).__name__ in {"FreshReplayInterrupted", "FreshDispatchOrphaned"}:
                await self._storage.interrupt_validation_attempt(
                    attempt, {"interrupted": True, "message": str(exc)}
                )
                return (await self._storage.get_milestone(run_id)) or {}
            await self._storage.reject_validation_attempt(
                attempt,
                {"accepted": False, "error": type(exc).__name__, "message": str(exc)},
            )
            return (await self._storage.get_milestone(run_id)) or {}
        await self._storage.record_attempt_dispatch(
            attempt["attempt_id"],
            launched["nautilus_run_id"],
            launched["artifact_dir"],
        )
        current = (await self._storage.get_milestone(run_id)) or {}
        current["strategy_id"] = attempt["strategy_id"]
        current["attempt_id"] = attempt["attempt_id"]
        return current

    async def tick(self, run_id: str) -> dict[str, Any]:
        milestone = await self._storage.get_milestone(run_id)
        if milestone is None:
            raise KeyError(run_id)
        state = milestone["state"]
        if state in TERMINAL_STATES:
            return milestone

        if state == "GENERATING":
            run_config = await self._storage.get_llm_run_config(run_id)
            if run_config.status not in {"completed", "stopped", "error"}:
                return milestone
            if run_config.status in {"stopped", "error"}:
                await self._storage.mark_milestone_exhausted(
                    run_id, f"generator_{run_config.status}"
                )
                return (await self._storage.get_milestone(run_id)) or {}
            if await self._storage.count_distinct_canonical_screening_yamls(run_id) < 2:
                reason = ("repeated_abstention" if getattr(run_config, "stop_reason", None) == "repeated_abstention"
                          else "insufficient_distinct_canonical_yamls")
                await self._storage.mark_milestone_exhausted(run_id, reason)
                return (await self._storage.get_milestone(run_id)) or {}
            candidates = await self._storage.list_screening_candidates(run_id)
            ranked = rank_screening_candidates(candidates)
            return await self._storage.persist_shortlist(run_id, ranked)

        # Recovery may reconcile old work with stale evidence, but must not
        # claim or dispatch a new Fresh attempt until the authority is current.
        if state in {"SHORTLISTED", "DISPATCHING"} and self._fresh_ready is not None:
            if not await _resolve(self._fresh_ready()):
                if state != "DISPATCHING" or self._recovery is None:
                    return milestone
                attempt = await self._storage.get_active_validation_attempt(run_id)
                if not isinstance(attempt, dict):
                    return milestone
                try:
                    recovered = await _resolve(self._recovery(attempt))
                except Exception as exc:
                    if type(exc).__name__ in {"FreshReplayInterrupted", "FreshDispatchOrphaned"}:
                        await self._storage.interrupt_validation_attempt(
                            attempt, {"interrupted": True, "message": str(exc)}
                        )
                        return (await self._storage.get_milestone(run_id)) or {}
                    raise
                if recovered is None:
                    return milestone
                claimed = await self._storage.claim_active_validation_dispatch(
                    run_id, owner=self._dispatch_owner,
                    lease_seconds=self._dispatch_lease_seconds,
                )
                if not claimed or not claimed.get("dispatch_claimed"):
                    return milestone
                if claimed["attempt_id"] != attempt["attempt_id"]:
                    raise RuntimeError("active Fresh dispatch changed during recovery")
                await self._storage.record_attempt_dispatch(
                    claimed["attempt_id"], recovered["nautilus_run_id"], recovered["artifact_dir"]
                )
                return (await self._storage.get_milestone(run_id)) or {}

        if state == "SHORTLISTED":
            shortlist = await self._storage.get_shortlist(run_id)
            next_rank = int(milestone["next_rank"])
            row = next((item for item in shortlist if int(item["rank"]) == next_rank), None)
            if row is None:
                await self._storage.mark_milestone_exhausted(run_id, "shortlist_exhausted")
                return (await self._storage.get_milestone(run_id)) or {}
            intent = await self._storage.get_strategy_intent(run_id)
            binding = {
                "schema_version": "1.0",
                "intent_id": intent.request_id,
                "run_id": run_id,
                "strategy_id": int(row["strategy_id"]),
                "yaml_sha256": row["yaml_sha256"],
                "date_from": intent.date_window.date_from.isoformat(),
                "date_to": intent.date_window.date_to.isoformat(),
                "economics": canonical_economics_binding(intent),
                "cache_mode": "none",
                "execution_mode": "nautilus_trade_fill",
                "planner_mode": self._planner_mode,
                "fidelity_gate_sha256": (self._fidelity_gate_sha256_provider()
                                         if self._fidelity_gate_sha256_provider
                                         else self._fidelity_gate_sha256),
            }
            if self._bounded_profile:
                if self._bounded_preflight is None:
                    raise RuntimeError("bounded Fresh preflight is unavailable")
                retry_key = (run_id, next_rank)
                try:
                    run_config = await self._storage.get_llm_run_config(run_id)
                    if run_config.holdout_window is not None:
                        windows = {"design_window": run_config.design_window,
                                   "holdout_window": run_config.holdout_window}
                        bounded = await _resolve(self._bounded_preflight(row, intent, windows))
                    else:
                        bounded = await _resolve(self._bounded_preflight(row, intent))
                except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
                    await self._storage.reject_bounded_preflight(
                        run_id, row, binding,
                        {"accepted": False, "reason": "bounded_preflight_rejected",
                         "error": type(exc).__name__, "message": str(exc)},
                    )
                    self._preflight_failures.pop(retry_key, None)
                    return (await self._storage.get_milestone(run_id)) or {}
                except (OSError, TransientPriceEvidenceError) as exc:
                    now = time.monotonic()
                    # Bound the rank even if consecutive failures differ.
                    started, count = self._preflight_failures.get(retry_key, (now, 0))
                    count += 1
                    self._preflight_failures[retry_key] = (started, count)
                    if count < PREFLIGHT_RETRY_MAX_ATTEMPTS and now - started < PREFLIGHT_RETRY_MAX_SECONDS:
                        raise
                    await self._storage.reject_bounded_preflight(
                        run_id, row, binding,
                        {"accepted": False, "reason": "bounded_preflight_retry_exhausted",
                         "error": type(exc).__name__, "message": str(exc)},
                    )
                    self._preflight_failures.pop(retry_key, None)
                    return (await self._storage.get_milestone(run_id)) or {}
                self._preflight_failures.pop(retry_key, None)
                window = bounded["sealed_window"]
                if run_config.holdout_window is not None:
                    binding["holdout_window"] = run_config.holdout_window
                binding.update({
                    "date_from": window["date_from"], "date_to": window["date_to"],
                    "window_semantics": "exclusive_end", "purpose": "BOUNDED_EXECUTABILITY_FIDELITY",
                    "selector": window["selector"], "sealed_window": window,
                    "fresh_operation_id": f"{run_id}:{row['strategy_id']}",
                    "sealed_binding_sha256": window["sealed_window_sha256"],
                    "price_evidence": bounded["price_evidence"],
                    "economics_preflight": bounded["economics_preflight"],
                })
            attempt = await self._storage.claim_validation_dispatch(
                run_id,
                row,
                binding,
                owner=self._dispatch_owner,
                lease_seconds=self._dispatch_lease_seconds,
            )
            return await self._dispatch_attempt(run_id, attempt, row["yaml_content"])

        if state == "DISPATCHING":
            attempt = await self._storage.claim_active_validation_dispatch(
                run_id,
                owner=self._dispatch_owner,
                lease_seconds=self._dispatch_lease_seconds,
            )
            if attempt is None:
                raise RuntimeError("DISPATCHING milestone has no active attempt")
            shortlist = await self._storage.get_shortlist(run_id)
            row = next(
                (
                    item
                    for item in shortlist
                    if int(item["rank"]) == int(attempt["rank"])
                    and int(item["strategy_id"]) == int(attempt["strategy_id"])
                ),
                None,
            )
            if row is None:
                raise RuntimeError("DISPATCHING attempt has no bound shortlist row")
            return await self._dispatch_attempt(run_id, attempt, row["yaml_content"])

        if state == "VALIDATING":
            attempt = await self._storage.get_active_validation_attempt(run_id)
            if attempt is None:
                raise RuntimeError("VALIDATING milestone has no active attempt")
            response = dict(milestone)
            response["strategy_id"] = attempt["strategy_id"]
            response["attempt_id"] = attempt["attempt_id"]
            # Recovery owns process liveness. A live Fresh process is observed only;
            # verification and rejection are terminal-artifact operations.
            if self._recovery is not None:
                try:
                    recovered = await _resolve(self._recovery(attempt))
                except Exception as exc:  # recovery artifacts determine replay safety
                    if type(exc).__name__ in {"FreshReplayInterrupted", "FreshDispatchOrphaned"}:
                        await self._storage.interrupt_validation_attempt(
                            attempt, {"interrupted": True, "message": str(exc)}
                        )
                        return (await self._storage.get_milestone(run_id)) or {}
                    raise
                if recovered is None or recovered.get("terminal") is not True:
                    return response
            if self._verifier is None or not attempt.get("artifact_dir"):
                return response
            try:
                receipt = await _resolve(
                    self._verifier(attempt["artifact_dir"], attempt["expected_binding"])
                )
            except (FileNotFoundError, NotADirectoryError):
                return response
            except Exception as exc:  # noqa: BLE001 - verifier ports fail closed by class
                if type(exc).__name__ == "FreshFidelityAuthorityUnavailable":
                    await self._storage.interrupt_validation_attempt(
                        attempt, {"interrupted": True, "terminal_reason": "fidelity_gates_stale", "message": str(exc)}
                    )
                    return (await self._storage.get_milestone(run_id)) or {}
                if type(exc).__name__ in {"FreshReplayInterrupted", "FreshDispatchOrphaned"}:
                    await self._storage.interrupt_validation_attempt(
                        attempt, {"interrupted": True, "message": str(exc)}
                    )
                    return (await self._storage.get_milestone(run_id)) or {}
                rejected = {
                    "accepted": False,
                    "error": type(exc).__name__,
                    "message": str(exc),
                }
                await self._storage.reject_validation_attempt(attempt, rejected)
                return (await self._storage.get_milestone(run_id)) or {}
            if receipt is None:
                return response
            if receipt.get("accepted") is not True or receipt.get("result_class") != "VALIDATED":
                if (
                    receipt.get("classification") == "infrastructure_blocked"
                    or (receipt.get("parity_report") or {}).get("classification")
                    == "infrastructure_blocked"
                ):
                    await self._storage.interrupt_validation_attempt(
                        attempt,
                        {
                            "interrupted": True,
                            "message": "fresh parity baseline infrastructure is unavailable",
                        },
                    )
                    return (await self._storage.get_milestone(run_id)) or {}
                await self._storage.reject_validation_attempt(attempt, dict(receipt))
                return (await self._storage.get_milestone(run_id)) or {}
            run_config = await self._storage.get_llm_run_config(run_id)
            targets = effective_llm_fitness_targets(run_config.fitness_targets)
            gates = run_config.screening_gates or {}
            gate_config = ScreeningGateConfig(**{
                key: value for key, value in gates.items()
                if key in ScreeningGateConfig.__dataclass_fields__ and key != "min_trades_override"
            })
            automatic_minimum, _ = activity_trade_bounds(7, gate_config)
            screening_days = (date.fromisoformat(run_config.date_to) - date.fromisoformat(run_config.date_from)).days + 1
            if screening_days < 1:
                raise ValueError("invalid screening window")
            minimum = max(automatic_minimum, math.ceil(targets["min_trades"] * 7 / screening_days))
            metrics = receipt.get("metrics") or {}
            pf = metrics.get("profit_factor_haircut", metrics.get("profit_factor"))
            if pf == "Infinity":
                pf = float("inf")
            trades = metrics.get("total_trades")
            if (isinstance(pf, bool) or not isinstance(pf, (int, float)) or math.isnan(pf)
                    or pf < 0 or isinstance(trades, bool) or not isinstance(trades, int) or trades < 0):
                reason = "fresh_replay_below_targets: missing or invalid PF/trades"
            elif pf < targets["min_pf"]:
                reason = f"fresh_replay_below_targets: PF {pf:.2f} < {targets['min_pf']:.2f}"
            elif trades < minimum:
                reason = f"fresh_replay_below_targets: trades {trades} < {minimum}"
            else:
                reason = None
            if reason:
                await self._storage.reject_validation_attempt(attempt, {
                    "accepted": False, "reason": reason, "verified_receipt": receipt,
                })
                return (await self._storage.get_milestone(run_id)) or {}
            generation_id = attempt["expected_binding"].get("generation_id")
            if generation_id:
                checkpoints = receipt.get("checkpoints") or []
                if len(checkpoints) != int(receipt.get("checkpoint_count") or 0):
                    raise ValueError("verified Fresh checkpoint count mismatch")
                for checkpoint in checkpoints:
                    persisted = await self._storage.append_fresh_checkpoint(
                        generation_id,
                        int(checkpoint["day_index"]),
                        str(checkpoint["interval_from"]),
                        str(checkpoint["interval_to"]),
                        dict(checkpoint["progress"]),
                        checkpoint.get("previous_sha256"),
                    )
                    if persisted["checkpoint_sha256"] != checkpoint.get("checkpoint_sha256"):
                        raise ValueError("verified Fresh checkpoint persistence mismatch")
                await self._storage.complete_fresh_generation(
                    generation_id, expected_days=int(receipt.get("checkpoint_count") or 0)
                )
            await self._storage.commit_validated_candidate(attempt, receipt)
            current = (await self._storage.get_milestone(run_id)) or {}
            current["strategy_id"] = attempt["strategy_id"]
            return current

        raise RuntimeError(f"unsupported milestone state: {state}")

    async def reject_downstream_transition(self, run_id: str, transition: str) -> None:
        normalized = transition.strip().upper()
        if normalized not in FORBIDDEN_TRANSITIONS:
            raise ValueError(f"unknown downstream transition: {transition}")
        await self._storage.append_milestone_audit(
            run_id,
            "DOWNSTREAM_TRANSITION_REJECTED",
            {"transition": normalized},
        )
        raise DownstreamTransitionRejected(
            f"{normalized} is outside the screening milestone boundary"
        )
