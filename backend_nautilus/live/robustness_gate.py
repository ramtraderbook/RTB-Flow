"""Gate 6C — paper/testnet-exec robustness-receipt gate (Fase C stress-scenario).

Extracted from `scripts/run_live_nautilus.py::_check_robustness_receipt` into a
shared, **stdlib-only** module (sibling of `execution_gate.py`, no
`nautilus_trader` import) so the exact same discovery/validation/verdict logic
can be reused by non-CLI callers -- specifically
`backend/api/generator_routes.py::save_strategy_to_production` -- without
importing the launcher script or Nautilus.

A Fase C stress-scenarios sweep (`scripts/run_scenarios_nautilus.py`) writes
`results/scenarios_<run_id>/scenarios.json` with a `promotion_gate` verdict
(ROBUST / CAUTION / REJECT / INCONCLUSIVE) and a CLI-layer `meta` block
(`strategy`, `strategy_yaml_sha256`, `generated_at`). `check_robustness_receipt`
scans `results_root` for a receipt matching `strategy_name` that is fresh,
content-bound to the current strategy YAML, and carries an ACCEPTABLE verdict.
It raises `RobustnessReceiptRejected` (a neutral, transport-agnostic exception)
when no such receipt is found -- callers map that to their own error contract:

  - `scripts/run_live_nautilus.py::_check_robustness_receipt` (thin wrapper):
    prints `exc.message` to stderr and raises `RobustnessReceiptError`, a
    `SystemExit` subclass (exit code 2) -- CLI contract unchanged.
  - `backend/api/generator_routes.py::save_strategy_to_production`: maps
    `exc.bound_fresh_verdicts` (non-empty means CURRENT, content-bound evidence
    says this exact YAML failed Fase C) to a 422 `PROMOTION_ROBUSTNESS_REJECTED`;
    absence/stale/hash-mismatch defers to the launcher (still the fail-closed
    authority for the live lanes) and lets the save proceed with a warning.

See `docs/ROBUSTNESS_PROMOTION_GATE_6C_DESIGN.md` for the full design and
verdict policy table, and
`openspec/changes/2026-07-17-robustness-gate-6c-generator-wiring/design.md`
for the extraction/wiring design.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import FrozenSet, List, Optional, Tuple

_log = logging.getLogger("live.robustness_gate")

# Shared truthy-env-value allowlist (mirrors execution_gate.py's style):
# ONLY these case-insensitive strings resolve True. Anything else --
# including an explicitly-set "0"/"false"/"no"/"" -- resolves False. Reused
# by both this module's ROBUSTNESS_GATE_ACCEPT_CAUTION resolver and the
# launcher's own LATENCY_RECEIPT_REQUIRE_GENERATED_AT resolver (re-imported
# from here so there is exactly one canonical allowlist).
_ENV_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})

_ROBUSTNESS_RECEIPT_MAX_AGE_DAYS_ENV = "ROBUSTNESS_RECEIPT_MAX_AGE_DAYS"
_ROBUSTNESS_RECEIPT_MAX_AGE_DAYS_DEFAULT = 30.0
# CAUTION means the edge bleeds 20-50% under stressed costs -- blocked by
# default (fail-closed), same posture as REJECT/INCONCLUSIVE. Opt-in
# acceptance requires an explicit, loudly-logged env var (owner-confirmed
# policy, docs/ROBUSTNESS_PROMOTION_GATE_6C_DESIGN.md).
_ROBUSTNESS_GATE_ACCEPT_CAUTION_ENV = "ROBUSTNESS_GATE_ACCEPT_CAUTION"
_ROBUSTNESS_ACCEPTABLE_VERDICTS_DEFAULT = frozenset({"ROBUST"})
_ROBUSTNESS_ACCEPTABLE_VERDICTS_WITH_CAUTION = frozenset({"ROBUST", "CAUTION"})
# Small tolerance for benign clock skew (e.g. NTP drift between the machine
# that ran the scenarios sweep and this one) before a future-dated receipt
# timestamp is rejected as invalid.
_ROBUSTNESS_RECEIPT_FUTURE_SKEW_TOLERANCE_S = 60.0
# Lanes driven by the CLI launcher (scripts/run_live_nautilus.py), where
# `--allow-robustness-unvalidated` is an actual flag the operator can pass.
# The server-side route (generator_routes.py, lane="production-save") has no
# such flag -- its refusal message must not reference it (see _refusal()).
_CLI_LAUNCHER_LANES = frozenset({"paper", "testnet-exec"})


def _parse_receipt_generated_at(raw: object) -> Optional[float]:
    """Parse `meta["generated_at"]` into an epoch-seconds float.

    Fail-closed: returns `None` for anything that is not a well-formed
    ISO-8601 string (missing, wrong type, malformed) -- callers must treat
    that as an invalid/unusable timestamp. A naive (tz-less) timestamp is
    assumed UTC, mirroring `execution_gate.py::_parse_ended_at`.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _sha256_file(path: str) -> Optional[str]:
    """Return the hex sha256 digest of `path`'s bytes, or `None` if unreadable.

    Used to content-bind a receipt (`meta.strategy_yaml_sha256`, written by
    `latency_stress_sweep.py` / `run_scenarios_nautilus.py`) to the CURRENT
    strategy YAML at gate time -- a receipt earned against an old version of
    the strategy (edited after the sweep ran) must not silently validate the
    new one. Shared by both the latency-receipt gate (still in
    `scripts/run_live_nautilus.py`) and this module's robustness-receipt gate.
    """
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def _resolve_robustness_receipt_max_age_days(
    max_age_days: Optional[float], log: logging.Logger
) -> float:
    """Resolve the robustness-receipt max-age window. Mirrors
    `_resolve_latency_receipt_max_age_days` (scripts/run_live_nautilus.py)
    exactly but reads the independent `ROBUSTNESS_RECEIPT_MAX_AGE_DAYS` env
    var (default 30 days)."""
    if max_age_days is None:
        raw_age = os.getenv(_ROBUSTNESS_RECEIPT_MAX_AGE_DAYS_ENV)
        if raw_age is None or not raw_age.strip():
            max_age_days = _ROBUSTNESS_RECEIPT_MAX_AGE_DAYS_DEFAULT
        else:
            try:
                max_age_days = float(raw_age)
            except (TypeError, ValueError):
                log.warning(
                    "[gate] robustness-receipt: %s=%r is not a valid number -- "
                    "falling back to default of %.1f days.",
                    _ROBUSTNESS_RECEIPT_MAX_AGE_DAYS_ENV, raw_age,
                    _ROBUSTNESS_RECEIPT_MAX_AGE_DAYS_DEFAULT,
                )
                max_age_days = _ROBUSTNESS_RECEIPT_MAX_AGE_DAYS_DEFAULT

    if not math.isfinite(max_age_days) or max_age_days <= 0:
        log.warning(
            "[gate] robustness-receipt: max_age_days=%s is invalid (must be a "
            "finite number > 0) -- falling back to default of %.1f days.",
            max_age_days, _ROBUSTNESS_RECEIPT_MAX_AGE_DAYS_DEFAULT,
        )
        max_age_days = _ROBUSTNESS_RECEIPT_MAX_AGE_DAYS_DEFAULT
    return max_age_days


def _resolve_robustness_accept_caution(accept_caution: Optional[bool]) -> bool:
    """Resolve the CAUTION opt-in flag. `accept_caution=None` (default) reads
    `ROBUSTNESS_GATE_ACCEPT_CAUTION` (truthy strings: 1/true/yes/on,
    case-insensitive); unset/anything else -> False (CAUTION blocked).
    Injectable for deterministic tests."""
    if accept_caution is not None:
        return bool(accept_caution)
    raw = os.getenv(_ROBUSTNESS_GATE_ACCEPT_CAUTION_ENV)
    if raw is None:
        return False
    return raw.strip().lower() in _ENV_TRUTHY_VALUES


class RobustnessReceiptRejected(Exception):
    """Neutral, transport-agnostic exception raised by
    `check_robustness_receipt` when Gate 6C finds no ACCEPTABLE (fresh,
    content-bound) Fase C stress-scenario receipt for `strategy`.

    Each caller maps this independently:
      - The launcher wrapper (`scripts/run_live_nautilus.py`) prints
        `message` to stderr and raises `RobustnessReceiptError` (a
        `SystemExit` subclass, exit code 2) -- unchanged CLI contract.
      - `generator_routes.py::save_strategy_to_production` inspects
        `bound_fresh_verdicts`: non-empty means a FRESH, content-bound
        receipt for THIS exact YAML exists and failed the verdict policy
        (i.e. current, known-bad evidence) -> 422
        `PROMOTION_ROBUSTNESS_REJECTED`. Empty means absence/staleness/hash
        mismatch (the normal pre-sweep state) -> the save proceeds with a
        warning; the launcher remains the fail-closed authority.

    Attributes:
        message: The exact refusal text (identical to the pre-extraction CLI
            refusal message, lane-parameterized).
        strategy: The strategy name the gate was evaluated for.
        lane: The lane name passed to `check_robustness_receipt` ("paper",
            "testnet-exec", etc.) -- purely descriptive, does not change
            gate semantics.
        best_verdict: The first `promotion_gate` value observed among ALL
            meta-matched candidates (pre-filter capture -- same semantics as
            the original `best_verdict_seen`), or `None` if no meta-matched
            candidate was found at all.
        bound_fresh_verdicts: Verdicts of receipts that passed meta-match,
            content-bind, AND expiry checks, but failed the verdict policy
            (REJECT/INCONCLUSIVE always; CAUTION when not accepted). Empty
            when no candidate got that far (i.e. every candidate was
            rejected earlier for absence/staleness/hash-mismatch reasons).
        max_age_days: The resolved max-age window (days) used for this
            evaluation.
        rerun_cmd: The suggested `run_scenarios_nautilus.py` command to
            re-earn a passing receipt.
    """

    def __init__(
        self,
        message: str,
        *,
        strategy: str,
        lane: str,
        best_verdict: Optional[str],
        bound_fresh_verdicts: Tuple[str, ...],
        max_age_days: float,
        rerun_cmd: str,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.strategy = strategy
        self.lane = lane
        self.best_verdict = best_verdict
        self.bound_fresh_verdicts = bound_fresh_verdicts
        self.max_age_days = max_age_days
        self.rerun_cmd = rerun_cmd


def check_robustness_receipt(
    strategy_name: str,
    results_root: str = "results",
    *,
    allow_unvalidated: bool = False,
    max_age_days: Optional[float] = None,
    accept_caution: Optional[bool] = None,
    now: Optional[float] = None,
    log: Optional[logging.Logger] = None,
    lane: str = "paper",
    strategy_yaml_path: Optional[str] = None,
    strategy_yaml_sha256s: Optional[FrozenSet[str]] = None,
) -> None:
    """Gate 6C: fail-closed check for an ACCEPTABLE Fase C stress-scenario
    receipt. Raises `RobustnessReceiptRejected` (never `SystemExit` -- that
    mapping is caller-specific, see the class docstring) when no such
    receipt is found.

    A Fase C stress-scenarios sweep (`scripts/run_scenarios_nautilus.py`)
    writes `results/scenarios_<run_id>/scenarios.json` with a
    `promotion_gate` verdict (ROBUST / CAUTION / REJECT / INCONCLUSIVE) and a
    CLI-layer `meta` block (`strategy`, `strategy_yaml_sha256`,
    `generated_at`). At least ONE such receipt must exist for `strategy_name`
    with an ACCEPTABLE verdict and must not be expired or content-mismatched.

    Verdict policy (owner-confirmed, no grandfathering):
    - ROBUST -> PASS.
    - REJECT / INCONCLUSIVE -> BLOCK (fail-closed; no evidence is not a pass).
    - CAUTION -> BLOCK by default; PASSES (with a loud warning) only when
      `ROBUSTNESS_GATE_ACCEPT_CAUTION` is truthy (or `accept_caution=True`).
    - A receipt lacking the `meta` block entirely (pre-stamp artifact) is
      REFUSED outright -- there is no grandfathering path: without `meta`
      there is no content-bind hash and no `generated_at`, so the receipt
      cannot be trusted at all.

    Discovery: candidates are globbed via
    `results/scenarios_{strategy_name}_*/scenarios.json`, but authority is
    the receipt's `meta.strategy` EXACT match -- never the directory name (a
    strategy whose name is a prefix of another's, e.g. "momentum_long" vs
    "momentum_long_v2", must not cross-match).

    Expiry: `meta.generated_at` (ISO-8601, assumed UTC if naive) is the ONLY
    age source (no mtime fallback -- `meta` is mandatory here), rejected if
    unparseable, in the future beyond a small clock-skew tolerance, or older
    than `max_age_days` (`ROBUSTNESS_RECEIPT_MAX_AGE_DAYS` env, default 30).

    Content-bind: `meta.strategy_yaml_sha256` is compared against a set of
    "current" hashes resolved as follows (in priority order):
      1. `strategy_yaml_sha256s`, if given (used as-is, NOT recomputed) --
         this is the primary entry point for non-file callers (e.g. a DB
         row's `yaml_content`) that want to bind against one or more
         precomputed hashes (e.g. LF and CRLF variants of the same text).
      2. Else, if `strategy_yaml_path` is given, `_sha256_file(path)` is
         computed and wrapped into a singleton set (or the empty set if the
         file could not be read).
      3. Else (neither given), the content-bind check is skipped entirely.
    A missing/empty stored hash, or a resolved-but-empty current-hash set
    (compute failure), or a hash absent from the current set, are ALL
    treated as invalid/EXPIRED (fail-closed, no grandfathering).

    `allow_unvalidated=True` bypasses the gate (including expiry/content-bind)
    entirely for diagnostic sessions, loudly logging the bypass.

    Fidelity: evaluated once at call time against the wall clock; never
    feeds indicators, signals, or backtest metrics -- this is a
    promotion/live-startup gate, not a backtest-path timestamp.

    Args:
        strategy_yaml_path: Path to the strategy YAML currently being
            evaluated, used both for content-bind hashing (when
            `strategy_yaml_sha256s` is not given) and for descriptive log
            text. `None` (default) means "no path available" -- content-bind
            is then driven entirely by `strategy_yaml_sha256s` (or skipped
            if that is also `None`).
        strategy_yaml_sha256s: Precomputed set of acceptable current sha256
            hashes (alternative to `strategy_yaml_path` -- see priority
            order above). `None` (default) falls back to `strategy_yaml_path`.
    """
    _log_ = log or logging.getLogger("live.main")
    if allow_unvalidated:
        _log_.warning(
            "--allow-robustness-unvalidated: %s-lane robustness-receipt gate BYPASSED "
            "for strategy '%s'. This session's Fase C stress-scenario robustness is "
            "UNVALIDATED. Diagnostic use only.",
            lane, strategy_name,
        )
        return

    resolved_max_age_days = _resolve_robustness_receipt_max_age_days(max_age_days, _log_)
    resolved_accept_caution = _resolve_robustness_accept_caution(accept_caution)
    acceptable_verdicts = (
        _ROBUSTNESS_ACCEPTABLE_VERDICTS_WITH_CAUTION
        if resolved_accept_caution
        else _ROBUSTNESS_ACCEPTABLE_VERDICTS_DEFAULT
    )
    now_ts = time.time() if now is None else now
    max_age_s = resolved_max_age_days * 86400.0

    yaml_check_requested = strategy_yaml_path is not None or strategy_yaml_sha256s is not None
    if strategy_yaml_sha256s is not None:
        current_yaml_hashes: FrozenSet[str] = frozenset(strategy_yaml_sha256s)
    elif strategy_yaml_path is not None:
        _current_hash = _sha256_file(strategy_yaml_path)
        current_yaml_hashes = frozenset({_current_hash}) if _current_hash else frozenset()
    else:
        current_yaml_hashes = frozenset()
    _yaml_desc = strategy_yaml_path if strategy_yaml_path is not None else "the provided strategy content"

    _cmd = (
        f"{sys.executable} "
        f"scripts/run_scenarios_nautilus.py --strategy {strategy_name} "
        f"--from <YYYY-MM-DD> --to <YYYY-MM-DD> --yes"
    )

    def _refusal(best_verdict: Optional[str]) -> str:
        verdict_note = (
            f" (best verdict found: {best_verdict} -- rerun after fixing the strategy)"
            if best_verdict else ""
        )
        # `--allow-robustness-unvalidated` is a CLI flag on the launcher
        # (scripts/run_live_nautilus.py) ONLY -- it does not exist on the
        # server-side production-save route. Mentioning it there would be a
        # dangling reference to a flag the caller cannot pass. Include the
        # sentence only for the CLI launcher lanes, so their message stays
        # byte-identical to the pre-extraction text.
        escape_hatch = (
            " (or pass --allow-robustness-unvalidated for a diagnostic-only session)"
            if lane in _CLI_LAUNCHER_LANES
            else ""
        )
        return (
            f"ERROR: no ACCEPTABLE (non-expired, content-bound) Fase C stress-scenario "
            f"receipt found for strategy '{strategy_name}' under '{results_root}'"
            f"{verdict_note}. {lane.capitalize()} promotion REFUSED (fail-closed) -- a "
            f"strategy must clear the Fase C stress-scenarios gate (promotion_gate="
            f"ROBUST, or CAUTION with ROBUSTNESS_GATE_ACCEPT_CAUTION=1) within the last "
            f"{resolved_max_age_days:g} days before it advances to {lane}.\n"
            f"Run:\n    {_cmd}\n"
            f"Then re-run this {lane} session{escape_hatch}."
        )

    root = Path(results_root)
    best_verdict_seen: Optional[str] = None
    bound_fresh_verdicts: List[str] = []
    if root.is_dir():
        candidates = sorted(root.glob(f"scenarios_{strategy_name}_*"))
        for cand in candidates:
            receipt_path = cand / "scenarios.json"
            if not receipt_path.is_file():
                continue
            try:
                data = json.loads(receipt_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                continue
            if not isinstance(data, dict):
                # Well-formed JSON but not a top-level object (e.g. a bare
                # list or string) -- treat exactly like malformed JSON:
                # fail-closed, skip this candidate.
                continue

            # Prefix-collision guard: the glob is only a cheap pre-filter --
            # `meta.strategy` is the authority.
            meta = data.get("meta")
            if not isinstance(meta, dict) or meta.get("strategy") != strategy_name:
                continue

            # No grandfathering: a receipt without `meta` cannot exist past
            # the check above (meta is mandatory), but guard explicitly for
            # clarity/defence-in-depth.
            verdict = data.get("promotion_gate")
            if isinstance(verdict, str) and verdict:
                best_verdict_seen = best_verdict_seen or verdict

            # Content-bind (no grandfathering -- a missing hash is also
            # invalid here).
            stored_yaml_hash = meta.get("strategy_yaml_sha256")
            if yaml_check_requested:
                if not isinstance(stored_yaml_hash, str) or not stored_yaml_hash:
                    _log_.warning(
                        "%s-lane robustness-receipt gate: %s has no "
                        "strategy_yaml_sha256 -- treating as EXPIRED/invalid "
                        "(fail-closed, no grandfathering), ignoring.",
                        lane.capitalize(), receipt_path,
                    )
                    continue
                if not current_yaml_hashes:
                    _log_.warning(
                        "%s-lane robustness-receipt gate: could not resolve the current "
                        "sha256 of %s (unreadable file or empty hash set) -- treating %s "
                        "as EXPIRED/invalid (fail-closed, cannot verify content-bind), "
                        "ignoring.",
                        lane.capitalize(), _yaml_desc, receipt_path,
                    )
                    continue
                if stored_yaml_hash not in current_yaml_hashes:
                    _log_.warning(
                        "%s-lane robustness-receipt gate: %s strategy_yaml_sha256 mismatch "
                        "(receipt=%s, current=%s) -- the strategy content was edited after "
                        "the scenarios run; treating as EXPIRED (fail-closed), ignoring.",
                        lane.capitalize(), receipt_path, stored_yaml_hash[:12],
                        sorted(h[:12] for h in current_yaml_hashes),
                    )
                    continue

            # Expiry: meta.generated_at is the ONLY age source (mandatory,
            # no mtime fallback -- see docstring).
            produced_ts = _parse_receipt_generated_at(meta.get("generated_at"))
            if produced_ts is None:
                _log_.warning(
                    "%s-lane robustness-receipt gate: %s lacks a parseable "
                    "meta.generated_at -- treating as EXPIRED/invalid "
                    "(fail-closed, no mtime fallback), ignoring.",
                    lane.capitalize(), receipt_path,
                )
                continue
            age_s = now_ts - produced_ts
            if age_s < -_ROBUSTNESS_RECEIPT_FUTURE_SKEW_TOLERANCE_S:
                _log_.warning(
                    "%s-lane robustness-receipt gate: %s has a future-dated "
                    "timestamp (age=%.1fs, tolerance=%.0fs) -- treating as "
                    "invalid (fail-closed), ignoring.",
                    lane.capitalize(), receipt_path, age_s,
                    _ROBUSTNESS_RECEIPT_FUTURE_SKEW_TOLERANCE_S,
                )
                continue
            if age_s > max_age_s:
                _log_.warning(
                    "%s-lane robustness-receipt gate: %s is EXPIRED "
                    "(age=%.2fd > max_age=%.2fd) -- ignoring.",
                    lane.capitalize(), receipt_path, age_s / 86400.0, resolved_max_age_days,
                )
                continue

            # Verdict policy -- reached only for receipts that passed
            # meta-match + content-bind + expiry (i.e. FRESH, content-bound
            # evidence about THIS strategy).
            if verdict not in acceptable_verdicts:
                if isinstance(verdict, str) and verdict:
                    bound_fresh_verdicts.append(verdict)
                _log_.warning(
                    "%s-lane robustness-receipt gate: %s promotion_gate=%s is not "
                    "acceptable (acceptable=%s) -- ignoring.",
                    lane.capitalize(), receipt_path, verdict, sorted(acceptable_verdicts),
                )
                continue

            if verdict == "CAUTION":
                reason = "ROBUSTNESS_GATE_ACCEPT_CAUTION is set"
                if accept_caution is not None:
                    reason = "explicit operator opt-in"
                    if _resolve_robustness_accept_caution(None):
                        reason += " and ROBUSTNESS_GATE_ACCEPT_CAUTION is set"
                _log_.warning(
                    "%s-lane robustness-receipt gate: ACCEPTING a CAUTION receipt "
                    "(%s, age=%.1fd) because %s. "
                    "The edge may bleed 20-50%% under stressed costs -- proceed "
                    "deliberately.",
                    lane.capitalize(), receipt_path, age_s / 86400.0, reason,
                )
            else:
                _log_.info(
                    "%s-lane robustness-receipt gate: PASS (found %s, verdict=%s, "
                    "age=%.1fd).",
                    lane.capitalize(), receipt_path, verdict, age_s / 86400.0,
                )
            return

    _refusal_msg = _refusal(best_verdict_seen)
    raise RobustnessReceiptRejected(
        _refusal_msg,
        strategy=strategy_name,
        lane=lane,
        best_verdict=best_verdict_seen,
        bound_fresh_verdicts=tuple(bound_fresh_verdicts),
        max_age_days=resolved_max_age_days,
        rerun_cmd=_cmd,
    )
