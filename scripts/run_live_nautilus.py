#!/usr/bin/env python3
"""Live paper trading entry point — Nautilus TradingNode (Fase 6.1a).

Runs the full Nautilus Actor pipeline + YAMLSignalStrategy continuously against
Binance Futures live market data. Paper (default) uses native Nautilus execution
(execution_mode=nautilus_trade_fill via LiveConfig, SandboxExecutionClient +
SimulatedExchange events, strategy submit_order path, _sim=None). This is the
same path validated in backtest. Compat TradeSimulator (compat_fixed_slippage)
path remains available ONLY for backtest regression baselines and specific tests;
it is the legacy bridge and MUST NOT activate for paper (enforced by default +
routes/CLI pass-through). No real orders are sent to Binance (unless --testnet-exec).

Usage:
    python scripts/run_live_nautilus.py \\
        --strategy 05152026_diagnostic_vwap_tap_fidelity \\
        --testnet

    python scripts/run_live_nautilus.py \\
        --strategy 05142026_test_generator_manual_vah_position_only \\
        --capital 1000 --leverage 10

    python scripts/run_live_nautilus.py \\
        --strategy momentum_long \\
        --capital 500 --leverage 5

Stop with Ctrl+C (SIGTERM/SIGINT). Paper state is saved to logs/live_paper_state.json
on shutdown so capital and position survive restarts.

Notes:
  - Binance API key/secret are OPTIONAL for market data (--testnet or mainnet).
    Set BINANCE_API_KEY / BINANCE_API_SECRET env vars or in .env for better rate limits.
  - --testnet uses Binance Futures testnet (separate keys: BINANCE_TESTNET_API_KEY).
  - Requires .venv-nautilus Python:
      <project-root>/.venv-nautilus/Scripts/python.exe \\
          scripts/run_live_nautilus.py ...
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import logging
import math
import os
import signal
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Optional

# ── Path setup ─────────────────────────────────────────────────────────────────
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
NAUTILUS_ROOT = PROJECT_ROOT

# Stop-file paths are resolved per-session in _resolve_session_paths().
# When --session-id is absent, the legacy singleton path (logs/live_paper_stop.request)
# is returned so FastAPI /live/stop keeps working unchanged (backward-compat, PSA-0 option a).

for _p in [NAUTILUS_ROOT, PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, NAUTILUS_ROOT)
sys.path.insert(0, PROJECT_ROOT)

from backend_nautilus.signals.models import MacroEntryDecision

def _install_exchange_info_status_shim() -> None:
    """Tolerate new statuses only in Binance futures exchangeInfo responses."""
    from nautilus_trader.adapters.binance.futures.http.market import BinanceFuturesExchangeInfoHttp, HttpMethod
    from nautilus_trader.adapters.binance.futures.enums import BinanceFuturesContractStatus

    cls = BinanceFuturesExchangeInfoHttp
    if getattr(cls, '_rtb_status_shim', False):
        return
    known = {item.value for item in BinanceFuturesContractStatus}
    logged_normalization = False

    async def get(self):
        nonlocal logged_normalization
        raw = await self._method(HttpMethod.GET, None)
        payload = json.loads(raw)
        count = 0
        for symbol in payload['symbols']:
            status = symbol.get('status')
            if symbol.get('symbol') == 'BTCUSDT' and status != 'TRADING':
                raise ValueError(f'BTCUSDT exchangeInfo status is not TRADING: {status!r}')
            if status is not None and status not in known:
                symbol['status'] = 'CLOSE'
                count += 1
        if count and not logged_normalization:
            logging.getLogger(__name__).info('Normalized %d unknown futures exchangeInfo statuses', count)
            logged_normalization = True
        return self._get_resp_decoder.decode(json.dumps(payload).encode())

    cls.get = get
    cls._rtb_status_shim = True


def _precheck_market_data_or_exit(environment, *, api_factory=None) -> None:
    """Rechaza el arranque si no se puede confirmar BTCUSDT en TRADING."""
    _install_exchange_info_status_shim()

    def _build_api():
        from nautilus_trader.adapters.binance.common.enums import BinanceAccountType
        from nautilus_trader.adapters.binance.common.urls import get_http_base_url
        from nautilus_trader.adapters.binance.futures.http.market import BinanceFuturesMarketHttpAPI
        from nautilus_trader.adapters.binance.http.client import BinanceHttpClient
        from nautilus_trader.common.component import LiveClock

        account_type = BinanceAccountType.USDT_FUTURES
        base_url = get_http_base_url(account_type, environment, False)
        client = BinanceHttpClient(clock=LiveClock(), api_key=None, api_secret=None, base_url=base_url)
        return BinanceFuturesMarketHttpAPI(client, account_type)

    async def _read():
        api = (api_factory or _build_api)()
        result = await asyncio.wait_for(api.query_futures_exchange_info(), timeout=15)
        matches = [item for item in result.symbols if item.symbol == 'BTCUSDT']
        if len(matches) != 1 or getattr(matches[0].status, 'value', None) != 'TRADING':
            raise ValueError('BTCUSDT missing, duplicated, or not TRADING in exchangeInfo')

    try:
        asyncio.run(_read())
    except Exception as exc:
        print(f'ERROR: Binance market-data precheck failed: {type(exc).__name__}: {exc}', file=sys.stderr)
        raise SystemExit(2) from exc


def _log_market_data_credentials(log, api_key, api_secret) -> None:
    if not api_key or not api_secret:
        log.info("Connecting to public Binance market data anonymously; no credentials required.")


# ── .env loader ────────────────────────────────────────────────────────────────

def _load_dotenv(project_root: str) -> None:
    """Simple .env loader — no external dependencies."""
    env_path = os.path.join(project_root, ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


# ── Gate 6C shared helpers (backend_nautilus/live/robustness_gate.py) ───────────
# `_ENV_TRUTHY_VALUES`, `_parse_receipt_generated_at`, and `_sha256_file` are
# canonically defined there (stdlib-only, sibling of execution_gate.py) and
# re-imported here so the M1 latency-receipt gate below (which still lives in
# this script) keeps using the exact same implementations. `robustness_gate`
# has zero Nautilus dependency, so this import is safe at module load time.
from backend_nautilus.live.robustness_gate import (
    _ENV_TRUTHY_VALUES,
    _parse_receipt_generated_at,
    _sha256_file,
    RobustnessReceiptRejected,
    check_robustness_receipt,
)


# ── M1 (fill-fidelity R2/R4): paper + testnet-exec latency-receipt gate ─────────

class LatencyReceiptError(SystemExit):
    """Raised (as a SystemExit subclass) when the paper lane is refused for
    lacking a passing latency-stress receipt. Subclassing SystemExit keeps the
    CLI's existing `sys.exit(N)`-style fail-closed contract while still being
    a distinct, catchable/testable type."""

    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(code)
        self.message = message


_LATENCY_RECEIPT_MAX_AGE_DAYS_ENV = "LATENCY_RECEIPT_MAX_AGE_DAYS"
_LATENCY_RECEIPT_MAX_AGE_DAYS_DEFAULT = 30.0
# R4 (fill-fidelity M-latency-0/L-mtime hardening): when truthy, a receipt that
# lacks a parseable `meta.generated_at` is treated as EXPIRED (fail-closed)
# instead of silently falling back to the summary.json file's mtime -- a
# timestamp trivially reset by `touch`/`git checkout`/copy. Default OFF
# (back-compat with pre-R3 receipts written before `generated_at` existed).
_LATENCY_RECEIPT_REQUIRE_GENERATED_AT_ENV = "LATENCY_RECEIPT_REQUIRE_GENERATED_AT"
# Small tolerance for benign clock skew (e.g. NTP drift between the machine
# that ran the sweep and this one) before a future-dated receipt timestamp is
# rejected as invalid. 60s comfortably covers realistic clock skew while
# still catching anything materially future (a copied/touched file, a
# deliberately future-dated receipt, or a badly-drifted clock).
_LATENCY_RECEIPT_FUTURE_SKEW_TOLERANCE_S = 60.0

# `_ENV_TRUTHY_VALUES` and `_parse_receipt_generated_at` are imported from
# `backend_nautilus.live.robustness_gate` (see the top-of-file import) --
# canonical definitions live there, this gate reuses them unchanged.


def _resolve_latency_receipt_max_age_days(
    max_age_days: Optional[float], log: logging.Logger
) -> float:
    """Resolve the receipt max-age window, mirroring the
    `MAINNET_EVIDENCE_MAX_AGE_DAYS` pattern in
    `backend_nautilus/live/execution_gate.py::validate_mainnet_evidence`.

    `max_age_days=None` (default) reads the `LATENCY_RECEIPT_MAX_AGE_DAYS`
    env var, falling back to `_LATENCY_RECEIPT_MAX_AGE_DAYS_DEFAULT` (30
    days) when unset/malformed/non-finite/<=0.
    """
    if max_age_days is None:
        raw_age = os.getenv(_LATENCY_RECEIPT_MAX_AGE_DAYS_ENV)
        if raw_age is None or not raw_age.strip():
            max_age_days = _LATENCY_RECEIPT_MAX_AGE_DAYS_DEFAULT
        else:
            try:
                max_age_days = float(raw_age)
            except (TypeError, ValueError):
                log.warning(
                    "[gate] latency-receipt: %s=%r is not a valid number -- "
                    "falling back to default of %.1f days.",
                    _LATENCY_RECEIPT_MAX_AGE_DAYS_ENV, raw_age,
                    _LATENCY_RECEIPT_MAX_AGE_DAYS_DEFAULT,
                )
                max_age_days = _LATENCY_RECEIPT_MAX_AGE_DAYS_DEFAULT

    if not math.isfinite(max_age_days) or max_age_days <= 0:
        log.warning(
            "[gate] latency-receipt: max_age_days=%s is invalid (must be a "
            "finite number > 0) -- falling back to default of %.1f days.",
            max_age_days, _LATENCY_RECEIPT_MAX_AGE_DAYS_DEFAULT,
        )
        max_age_days = _LATENCY_RECEIPT_MAX_AGE_DAYS_DEFAULT
    return max_age_days


def _resolve_latency_receipt_require_generated_at(
    require_generated_at: Optional[bool],
) -> bool:
    """Resolve the R4 strict flag, mirroring `_resolve_latency_receipt_max_age_days`.

    `require_generated_at=None` (default) reads the
    `LATENCY_RECEIPT_REQUIRE_GENERATED_AT` env var (truthy strings: 1/true/yes/on,
    case-insensitive); unset/anything else -> False (back-compat, mtime fallback
    allowed). Injectable for deterministic tests.
    """
    if require_generated_at is not None:
        return bool(require_generated_at)
    raw = os.getenv(_LATENCY_RECEIPT_REQUIRE_GENERATED_AT_ENV)
    if raw is None:
        return False
    return raw.strip().lower() in _ENV_TRUTHY_VALUES


# `_sha256_file` is imported from `backend_nautilus.live.robustness_gate`
# (see the top-of-file import) -- canonical definition lives there.


def _check_latency_receipt(
    strategy_name: str,
    results_root: str = "results/latency_stress",
    *,
    allow_unvalidated: bool = False,
    max_age_days: Optional[float] = None,
    now: Optional[float] = None,
    log: Optional[logging.Logger] = None,
    lane: str = "paper",
    strategy_yaml_path: Optional[str] = None,
    strategy_yaml_sha256: Optional[str] = None,
    require_generated_at: Optional[bool] = None,
) -> None:
    """M1 (fill-fidelity R2/R3/R4): fail-closed gate for the PAPER and
    --testnet-exec lanes (extended from paper-only in R4 -- M-latency-0).

    A latency-stress sweep (`scripts/latency_stress_sweep.py`) writes
    `results/latency_stress/<strategy>_<from>_<to>/summary.json` with a
    `verdict.passes_latency_gate` bool. Before a paper session starts, at
    least ONE such receipt must exist for `strategy_name` with
    `passes_latency_gate == True` AND not be expired -- otherwise a strategy
    could be promoted to paper having never been validated against realistic
    execution latency, or validated so long ago that the finding is stale.

    Receipt-age source (R3 hardening, revised): `latency_stress_sweep.py`
    now stamps `meta.generated_at` (an ISO-8601 UTC timestamp) into every
    `summary.json` it writes. Preference order for a receipt's "produced at"
    timestamp:
      1. `summary["meta"]["generated_at"]`, parsed as an ISO-8601 datetime
         (assumed UTC if naive) -- an internal, artifact-carried timestamp
         that is NOT reset by `touch`/`git checkout`/copy the way file mtime
         is.
      2. The `summary.json` file's mtime (`os.path.getmtime`), used ONLY as
         a fallback for OLD receipts written before this field existed, or
         when `generated_at` is missing/malformed/unparseable.
    This is acceptable here (unlike anywhere in the backtest output path)
    because this is a live-startup gate evaluated once at process start
    against the wall clock -- it never feeds indicators, signals, or
    backtest metrics, so it carries no determinism risk.

    Fail-closed on future timestamps (R3 round 2): a receipt whose resolved
    "produced at" timestamp is in the future (beyond a small tolerance for
    benign clock skew) is treated as EXPIRED/invalid and ignored, exactly
    like the mainnet-evidence gate
    (`execution_gate.py::validate_mainnet_evidence`) rejects a future
    `ended_at`. Without this, a receipt with a future timestamp (clock skew,
    a copied/touched file, or a deliberately future-dated file) would yield
    a negative age that always passes the `age_s > max_age_s` freshness
    check.

    Refuses (raises `LatencyReceiptError`, a `SystemExit` subclass) when:
    - the results root directory does not exist,
    - no `{strategy}_*/summary.json` files are found,
    - every found summary.json is malformed / unreadable,
    - every found summary.json's `verdict.passes_latency_gate` is not `True`,
    - every otherwise-passing summary.json is EXPIRED (mtime older than
      `max_age_days`, fail-closed -- same message path as "no receipt").

    `allow_unvalidated=True` (--allow-latency-unvalidated) bypasses the gate
    (including expiry and the YAML content-bind check below) entirely for
    diagnostic sessions on either gated lane, loudly logging the bypass.
    MAINNET never calls this function -- it has its own gate chain
    (assert_mainnet_safe / call-site gates), untouched here.

    Content-bind to the strategy YAML (R4 -- R-05 hardening, no
    grandfathering -- mirrors Gate 6C's `_check_robustness_receipt` exactly):
    a receipt is only as trustworthy as the strategy config it was earned
    against. If `strategy_yaml_path` is given, the receipt's
    `meta.strategy_yaml_sha256` (written by `latency_stress_sweep.py`) MUST be
    present and MUST match the CURRENT sha256 of that file -- a missing hash,
    an uncomputable current hash (e.g. Windows file lock/permission error), or
    a mismatch are ALL treated as EXPIRED/invalid (fail-closed), same as an
    age-expired receipt. `strategy_yaml_path=None` (caller didn't pass one)
    skips the check entirely, same as the robustness gate.

    mtime-fallback strictness (R4 -- L-mtime hardening): falling back to file
    mtime for a receipt lacking a parseable `meta.generated_at` now ALWAYS
    logs a `log.warning` (previously silent) since mtime is a materially
    weaker, touch/copy-renewable timestamp. Setting
    `LATENCY_RECEIPT_REQUIRE_GENERATED_AT` truthy (or `require_generated_at`)
    makes such a receipt EXPIRED/invalid outright instead of falling back.

    Args:
        max_age_days: Recency window in days. `None` (default) reads the
            `LATENCY_RECEIPT_MAX_AGE_DAYS` env var (default 30.0 when
            unset/malformed/non-finite/<=0). Injectable for deterministic
            tests.
        now: Injectable "current time" (as a `time.time()`-style epoch
            float) for deterministic testing. `None` (default) reads the
            wall clock once at the call boundary.
        lane: Human-readable lane name ("paper" or "testnet-exec") used only
            in log/refusal text -- does not change gate semantics.
        strategy_yaml_path: Path to the strategy YAML currently being
            launched, used for the R-05 content-bind check above. `None`
            (default) skips content-binding entirely (back-compat).
        require_generated_at: `None` (default) reads
            `LATENCY_RECEIPT_REQUIRE_GENERATED_AT`; injectable for
            deterministic tests.
    """
    _log = log or logging.getLogger("live.main")
    if allow_unvalidated:
        _log.warning(
            "--allow-latency-unvalidated: %s-lane latency-receipt gate BYPASSED "
            "for strategy '%s'. This session's execution-latency robustness is "
            "UNVALIDATED. Diagnostic use only.",
            lane, strategy_name,
        )
        return

    resolved_max_age_days = _resolve_latency_receipt_max_age_days(max_age_days, _log)
    resolved_require_generated_at = (
        True if "mainnet" in str(lane).lower()
        else _resolve_latency_receipt_require_generated_at(require_generated_at)
    )
    now_ts = time.time() if now is None else now
    max_age_s = resolved_max_age_days * 86400.0
    current_yaml_hash = strategy_yaml_sha256 or (
        _sha256_file(strategy_yaml_path) if strategy_yaml_path else None
    )

    _cmd = (
        f"{sys.executable} "
        f"scripts/latency_stress_sweep.py --strategy {strategy_name} "
        f"--from <YYYY-MM-DD> --to <YYYY-MM-DD>"
    )
    _refusal = (
        f"ERROR: no PASSING (non-expired) latency-stress receipt found for strategy "
        f"'{strategy_name}' under '{results_root}'. {lane.capitalize()} promotion REFUSED "
        f"(fail-closed) -- a strategy must clear a latency-stress sweep within "
        f"the last {resolved_max_age_days:g} days before it advances to {lane}.\n"
        f"Run:\n    {_cmd}\n"
        f"Then re-run this {lane} session"
        + (
            "" if "mainnet" in lane else
            " (or pass --allow-latency-unvalidated for a diagnostic-only session)"
        )
        + "."
    )

    root = Path(results_root)
    if root.is_dir():
        candidates = sorted(root.glob(f"{strategy_name}_*"))
        for cand in candidates:
            summary_path = cand / "summary.json"
            if not summary_path.is_file():
                continue
            try:
                data = json.loads(summary_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                continue
            # A well-formed but non-object top-level JSON (e.g. `[1, 2]` or a
            # bare string) would otherwise crash at `data.get("meta")` with an
            # AttributeError instead of failing closed. Skip it exactly like
            # malformed JSON -- mirrors the robustness gate's non-dict guard.
            if not isinstance(data, dict):
                continue
            # The results-dir glob is only a cheap pre-filter -- directory names
            # are `{strategy}_{from}_{to}[_bracket]`, so a strategy whose name is
            # a PREFIX of another strategy's name (e.g. "squeeze_breakout" vs
            # "squeeze_breakout_short") would otherwise match the OTHER
            # strategy's receipt and silently bypass this fail-closed gate. The
            # `meta.strategy` field written by latency_stress_sweep.py is the
            # authority: require an EXACT match before trusting the verdict.
            meta = data.get("meta")
            if not isinstance(meta, dict) or meta.get("strategy") != strategy_name:
                continue
            verdict = data.get("verdict")
            if not (isinstance(verdict, dict) and verdict.get("passes_latency_gate") is True):
                continue

            # R4 (R-05, hardened): content-bind the receipt to the CURRENT
            # strategy YAML, fail-closed with NO grandfathering -- mirrors
            # `_check_robustness_receipt`'s Gate 6C content-bind exactly. A
            # receipt without the field, a YAML sha256 we couldn't compute,
            # or a hash mismatch are ALL treated as EXPIRED/invalid.
            stored_yaml_hash = meta.get("strategy_yaml_sha256")
            if strategy_yaml_path is not None:
                if not isinstance(stored_yaml_hash, str) or not stored_yaml_hash:
                    _log.warning(
                        "%s-lane latency-receipt gate: %s has no "
                        "strategy_yaml_sha256 -- treating as EXPIRED/invalid "
                        "(fail-closed, no grandfathering), ignoring.",
                        lane.capitalize(), summary_path,
                    )
                    continue
                if current_yaml_hash is None:
                    _log.warning(
                        "%s-lane latency-receipt gate: could not compute the current "
                        "sha256 of %s (read/permission error) -- treating %s as "
                        "EXPIRED/invalid (fail-closed, cannot verify content-bind), "
                        "ignoring.",
                        lane.capitalize(), strategy_yaml_path, summary_path,
                    )
                    continue
                if stored_yaml_hash != current_yaml_hash:
                    _log.warning(
                        "%s-lane latency-receipt gate: %s strategy_yaml_sha256 mismatch "
                        "(receipt=%s, current=%s) -- the strategy YAML was edited after "
                        "the sweep ran; treating as EXPIRED (fail-closed), ignoring.",
                        lane.capitalize(), summary_path, stored_yaml_hash[:12], current_yaml_hash[:12],
                    )
                    continue

            # R3 (revised): expiry check. Prefer meta.generated_at (an
            # artifact-internal timestamp -- see docstring); fall back to
            # file mtime only when generated_at is absent/unparseable (old
            # receipts written before this field existed). A receipt whose
            # mtime cannot be read (OSError) is treated conservatively as
            # EXPIRED (fail-closed), never accepted.
            produced_ts = _parse_receipt_generated_at(meta.get("generated_at"))
            if produced_ts is None:
                if resolved_require_generated_at:
                    _log.warning(
                        "%s-lane latency-receipt gate: %s lacks a parseable "
                        "meta.generated_at (required on mainnet, or by "
                        "LATENCY_RECEIPT_REQUIRE_GENERATED_AT) -- treating as "
                        "EXPIRED (fail-closed), ignoring.",
                        lane.capitalize(), summary_path,
                    )
                    continue
                _log.warning(
                    "%s-lane latency-receipt gate: %s lacks a parseable "
                    "meta.generated_at -- falling back to file mtime (a materially "
                    "weaker, touch/git-checkout/copy-renewable timestamp). Set "
                    "LATENCY_RECEIPT_REQUIRE_GENERATED_AT=1 to reject such receipts "
                    "instead of trusting mtime.",
                    lane.capitalize(), summary_path,
                )
                try:
                    produced_ts = os.path.getmtime(summary_path)
                except OSError:
                    _log.warning(
                        "%s-lane latency-receipt gate: could not stat mtime of "
                        "%s -- treating as EXPIRED (fail-closed).",
                        lane.capitalize(), summary_path,
                    )
                    continue
            age_s = now_ts - produced_ts
            if age_s < -_LATENCY_RECEIPT_FUTURE_SKEW_TOLERANCE_S:
                # R3 round 2: a receipt "produced" materially in the future
                # (clock skew, a copied/touched file, or a deliberately
                # future-dated file) is never trustworthy -- fail-closed,
                # same treatment as an expired receipt. Mirrors
                # execution_gate.py::validate_mainnet_evidence rejecting a
                # future ended_at.
                _log.warning(
                    "%s-lane latency-receipt gate: %s is a PASSING receipt but "
                    "its timestamp is in the FUTURE (age=%.1fs, tolerance=%.0fs) "
                    "-- treating as invalid (fail-closed), ignoring.",
                    lane.capitalize(), summary_path, age_s, _LATENCY_RECEIPT_FUTURE_SKEW_TOLERANCE_S,
                )
                continue
            if age_s > max_age_s:
                _log.warning(
                    "%s-lane latency-receipt gate: %s is a PASSING receipt but "
                    "EXPIRED (age=%.2fd > max_age=%.2fd) -- ignoring.",
                    lane.capitalize(), summary_path, age_s / 86400.0, resolved_max_age_days,
                )
                continue

            _log.info(
                "%s-lane latency-receipt gate: PASS (found %s, age=%.1fd).",
                lane.capitalize(), summary_path, age_s / 86400.0,
            )
            return

    print(_refusal, file=sys.stderr)
    raise LatencyReceiptError(_refusal)


# ── Gate 6C: paper + testnet-exec robustness (Fase C stress-scenario) receipt gate ──


class RobustnessReceiptError(SystemExit):
    """Raised (as a SystemExit subclass) when the paper/testnet-exec lane is
    refused for lacking an acceptable, non-expired, content-bound Fase C
    stress-scenario receipt. Mirrors `LatencyReceiptError` exactly (distinct
    catchable type, same fail-closed CLI contract)."""

    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(code)
        self.message = message


# `_ROBUSTNESS_*` constants and `_resolve_robustness_receipt_max_age_days` /
# `_resolve_robustness_accept_caution` moved to
# `backend_nautilus/live/robustness_gate.py` (canonical, stdlib-only) --
# there is exactly one implementation now, used both by this wrapper and by
# `generator_routes.py::save_strategy_to_production`.


def _check_robustness_receipt(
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
    strategy_yaml_sha256: Optional[str] = None,
) -> None:
    """Gate 6C: fail-closed gate for the PAPER and --testnet-exec lanes.

    Thin CLI wrapper around
    `backend_nautilus.live.robustness_gate.check_robustness_receipt` (the
    canonical implementation -- see that module's docstring for the full
    verdict policy, discovery, expiry, and content-bind rules). Same
    name/signature/CLI contract as before the extraction:
      - Content-binds to `strategy_yaml_path` by computing its CURRENT
        sha256 via this module's own `_sha256_file` (so a caller/test that
        substitutes this module's `_sha256_file` still governs the check --
        the hash is computed HERE, once, and forwarded to the shared
        function as a precomputed `strategy_yaml_sha256s` set, never
        recomputed downstream).
      - Catches the shared function's neutral `RobustnessReceiptRejected`,
        prints `exc.message` to stderr (unchanged CLI behavior), and raises
        `RobustnessReceiptError(exc.message)` -- a `SystemExit` subclass,
        exit code 2.

    `allow_unvalidated=True` (--allow-robustness-unvalidated) bypasses the
    gate entirely for diagnostic sessions on either gated lane, loudly
    logging the bypass. MAINNET never calls this function -- its own gate
    chain (assert_mainnet_safe / call-site gates) is untouched here.
    """
    strategy_yaml_sha256s: Optional[frozenset] = None
    if strategy_yaml_path is not None or strategy_yaml_sha256 is not None:
        _current_hash = strategy_yaml_sha256 or _sha256_file(strategy_yaml_path)
        strategy_yaml_sha256s = frozenset({_current_hash}) if _current_hash else frozenset()

    try:
        check_robustness_receipt(
            strategy_name,
            results_root,
            allow_unvalidated=allow_unvalidated,
            max_age_days=max_age_days,
            accept_caution=accept_caution,
            now=now,
            log=log,
            lane=lane,
            strategy_yaml_path=strategy_yaml_path,
            strategy_yaml_sha256s=strategy_yaml_sha256s,
        )
    except RobustnessReceiptRejected as exc:
        print(exc.message, file=sys.stderr)
        raise RobustnessReceiptError(exc.message)


# ── CLI ────────────────────────────────────────────────────────────────────────

def _prepare_bot_warm(state_dir, data_dir, log):
    from backend_nautilus.live.warm_startup import prepare_warm_state, binance_rest_fetch
    try:
        return prepare_warm_state(state_dir, data_dir, int(time.time() * 1000),
                                  lambda trade_id: binance_rest_fetch(trade_id, base_url='https://fapi.binance.com'))
    except Exception:
        log.exception('Warm state preparation failed; refusing cold fallback')
        sys.exit(3)


def _bot_market_data(client, prepared):
    state = client.state() if client is not None else {}
    return dict(published=state.get('published'), gap_fills=state.get('gap_fills'),
                dropped_duplicates=state.get('dropped_duplicates'), stale=state.get('stale'),
                error=state.get('error'), gate_open=state.get('gate_released', False),
                checkpoint_day=prepared.checkpoint_day if prepared else None,
                last_replayed_id=prepared.context.last_trade_id if prepared else None)


def _tape_data_selection(enabled, binance_config, prepared=None):
    """Keep the normal client untouched; tape uses execution-owned instruments."""
    from nautilus_trader.adapters.binance.factories import BinanceLiveDataClientFactory
    if not enabled:
        return binance_config, BinanceLiveDataClientFactory
    from nautilus_trader.adapters.binance.factories import get_http_base_url, get_ws_base_url
    from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment
    from backend_nautilus.live.tape_client import TapeClientConfig, TapeClientFactory
    env = binance_config.environment or BinanceEnvironment.LIVE
    ws = binance_config.base_url_ws or get_ws_base_url(binance_config.account_type, env, binance_config.us)
    rest = binance_config.base_url_http or get_http_base_url(binance_config.account_type, env, binance_config.us)
    class BotTapeFactory(TapeClientFactory):
        client = None

        @classmethod
        def create(cls, *args, **kwargs):
            cls.client = super().create(*args, **kwargs)
            return cls.client

    testnet = env == BinanceEnvironment.TESTNET
    return TapeClientConfig(ws_base=ws, rest_base=rest, cold_start=prepared is None,
                            binance_data_config=binance_config if testnet else None,
                            publish_instrument=testnet, gate=prepared is not None,
                            last_replayed_id=prepared.context.last_trade_id if prepared else -1,
                            carry=prepared.carry if prepared else None), BotTapeFactory


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="RTB-Flow v1.0 — Nautilus live paper trading (Fase 6.1a)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Live mainnet market data, paper fills, 500 USDT capital
  python scripts/run_live_nautilus.py \\
      --strategy 05152026_diagnostic_vwap_tap_fidelity

  # Testnet market data (requires testnet API keys)
  python scripts/run_live_nautilus.py \\
      --strategy 05152026_diagnostic_vwap_tap_fidelity --testnet

  # Custom capital / leverage
  python scripts/run_live_nautilus.py \\
      --strategy momentum_long --capital 1000 --leverage 10

Stop with Ctrl+C. State saved to logs/live_paper_state.json on exit.

NOTE: Must be run with .venv-nautilus Python:
  <project-root>/.venv-nautilus/Scripts/python.exe \\
      scripts/run_live_nautilus.py ...
        """,
    )
    parser.add_argument(
        "--strategy", required=True,
        help="Strategy YAML name (without extension). Required.",
    )
    parser.add_argument(
        "--capital", type=float, default=500.0,
        help="Initial paper capital in USDT. Default: 500.",
    )
    parser.add_argument(
        "--leverage", type=int, default=5,
        help="Leverage multiplier. Default: 5.",
    )
    parser.add_argument(
        "--slippage-pct", type=float, default=0.01,
        help="Simulated slippage per trade side (%%). Default: 0.01.",
    )
    parser.add_argument(
        "--fees-pct", type=float, default=0.055,
        help="Taker fee percentage. Default: 0.055 (Binance futures taker).",
    )
    parser.add_argument(
        "--maker-fees-pct", type=float, default=0.02,
        help=(
            "Maker fee percentage for the paper instrument. Default: 0.02 "
            "(Binance futures maker). Distinct from --fees-pct (taker) so a "
            "native LIMIT bracket exit in paper matches backtest fee fidelity "
            "(ADR-0009). Entries are always taker; LIMIT exits use it only with "
            "--native-brackets (otherwise all exits are MARKET/taker)."
        ),
    )
    parser.add_argument(
        "--testnet", action="store_true",
        help="Connect to Binance Futures testnet. Requires testnet API keys.",
    )
    parser.add_argument(
        "--testnet-exec", action="store_true", dest="testnet_exec",
        help=(
            "Enable REAL order submission to Binance USD-M Futures TESTNET. "
            "Implies --testnet. Requires BINANCE_FUTURES_TESTNET_API_KEY and "
            "BINANCE_FUTURES_TESTNET_API_SECRET env vars. "
            "Gate defaults to enabled=False + dry_run=True (scaffold mode). "
            "Set TESTNET_EXEC_ENABLED=true + TESTNET_EXEC_DRY_RUN=false to "
            "allow actual order submission. Armed startup requires no open positions or orders for BTCUSDT."
        ),
    )
    parser.add_argument(
        "--tape-feed", action="store_true",
        help="Use contiguous aggTrades and tick-built bars (paper/testnet only; cold start).",
    )
    parser.add_argument(
        "--warm-state-dir", default=None,
        help="Warm checkpoint directory (requires --tape-feed; testnet unavailable).",
    )
    parser.add_argument(
        "--native-brackets", action="store_true", dest="native_brackets",
        help=(
            "Paper/testnet only (default OFF): manage SL/TP as native reduce-only "
            "exchange orders (STOP_MARKET on last price + LIMIT take-profits), the "
            "same model as the backtest default (ADR-0009), instead of the bar-close "
            "market-exit heuristic. Refused with --real/--mainnet-exec."
        ),
    )
    parser.add_argument(
        "--real", "--mainnet-exec", action="store_true", dest="mainnet_exec",
        help=(
            "Enable REAL order submission to Binance USD-M Futures MAINNET (real capital). "
            "Requires BINANCE_API_KEY / BINANCE_API_SECRET env vars, MAINNET_EXEC_ENABLED=true, "
            "a valid MAINNET_EVIDENCE_PATH artifact (sustained-testnet evidence), and "
            "--confirm-mainnet matching MAINNET_CONFIRM_TOKEN. Gate defaults to "
            "enabled=False + dry_run=True (scaffold mode) even if the other gates pass. "
            "CLI-only — cannot be armed via HTTP/FastAPI. --real and --mainnet-exec are "
            "aliases for the same flag. Armed startup requires no open positions or orders for BTCUSDT."
        ),
    )
    parser.add_argument(
        "--confirm-mainnet", type=str, default=None, dest="confirm_mainnet",
        help=(
            "Operator confirm token for mainnet arming. Must exactly match the "
            "MAINNET_CONFIRM_TOKEN env var, or the process hard-exits before "
            "building any TradingNode. Only relevant with --real/--mainnet-exec."
        ),
    )
    parser.add_argument(
        "--allow-latency-unvalidated", action="store_true", dest="allow_latency_unvalidated",
        help=(
            "M1 (fill-fidelity R2) escape hatch: skip the paper-lane latency-receipt gate "
            "(scripts/latency_stress_sweep.py) that normally REFUSES to start a paper "
            "session with no passing latency-stress sweep on record for this strategy. "
            "Loudly logged when used. Diagnostic paper sessions ONLY -- does not affect "
            "the testnet/mainnet gate chains."
        ),
    )
    parser.add_argument(
        "--allow-robustness-unvalidated", action="store_true", dest="allow_robustness_unvalidated",
        help=(
            "Gate 6C escape hatch: skip the paper/testnet-exec robustness-receipt gate "
            "(scripts/run_scenarios_nautilus.py Fase C stress scenarios) that normally "
            "REFUSES to start a session with no acceptable (ROBUST, or CAUTION with "
            "ROBUSTNESS_GATE_ACCEPT_CAUTION=1) promotion_gate verdict on record for this "
            "strategy. Loudly logged when used. Diagnostic sessions ONLY -- does not "
            "affect the mainnet gate chain."
        ),
    )
    parser.add_argument(
        "--l2-depth-levels", type=int, default=None, dest="depth_levels",
        help=(
            "Raw-L2 book view levels per side in intrabar paper/testnet depth "
            "sessions (1-100000; default 500). Same option/name as Replay; "
            "bar_close live Layering keeps its existing feed."
        ),
    )
    parser.add_argument(
        "--allow-screening-depth-live", action="store_true", dest="allow_screening_depth_live",
        help=(
            "Acknowledge the SCREENING-only depth override. In paper, extends "
            "LayeringActor to all twelve depth actors (DOM, walls, stacking, "
            "exhaustion and the eight raw-L2 actors) for interval/on_change "
            "strategies, fed in-process from the public book stream: raw actors "
            "on 100 ms snapshots and bucketed actors on 1 s recorder-identical "
            "$100 snapshots. Testnet/mainnet reject the eleven non-Layering "
            "actors even with this flag; existing paper/testnet/mainnet "
            "LayeringActor behavior behind the flag is unchanged. Loudly logged; "
            "never certifies fidelity or promotion."
        ),
    )
    parser.add_argument(
        "--strategies-dir",
        default=os.path.join(PROJECT_ROOT, "backend", "signals", "strategies"),
        help="YAML strategies directory. Default: backend/signals/strategies/.",
    )
    parser.add_argument(
        "--data-dir", default=os.path.join(PROJECT_ROOT, "data"),
        help="Historical data directory for Actor seeds. Default: <root>/data.",
    )
    parser.add_argument(
        "--state-file",
        default=os.path.join(PROJECT_ROOT, "logs", "live_paper_state.json"),
        help="Path to paper state JSON (capital, position). Default: logs/live_paper_state.json.",
    )
    parser.add_argument(
        "--heartbeat", type=int, default=60,
        help="Log heartbeat every N seconds. 0 = disabled. Default: 60.",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Enable verbose logging (DEBUG level for backend_nautilus).",
    )
    parser.add_argument(
        "--execution-mode",
        default="nautilus_trade_fill",
        choices=["nautilus_trade_fill", "compat_fixed_slippage"],
        help=(
            "Execution mode for the strategy. "
            "For paper (default path, without --testnet-exec): MUST be nautilus_trade_fill "
            "(native Sandbox/SimulatedExchange; compat_fixed_slippage is FORBIDDEN for paper to preserve fidelity with backtest). "
            "compat_fixed_slippage is legacy/compat-only bridge retained for backtest regression baselines."
        ),
    )
    parser.add_argument(
        "--session-id",
        default=None,
        dest="session_id",
        help=(
            "Unique session identifier for per-session file isolation. "
            "When given, node state/snapshot/stop files are stored under "
            "logs/sessions/<session-id>/ instead of the legacy singleton paths. "
            "Use this when running more than one strategy node concurrently to avoid "
            "file collisions. When absent, the legacy singleton paths are used "
            "(backward-compatible: FastAPI /live/stop and /live/state keep working). "
            "The generic trading supervisor (PR2b) always passes --session-id."
        ),
    )
    parser.add_argument("--campaign-id", default=None, help="Optional campaign provenance identifier.")
    parser.add_argument("--candidate-id", default=None, help="Optional minted candidate identifier.")
    parser.add_argument(
        "--declare-daily-result",
        type=float,
        default=None,
        metavar="USDT",
        help=(
            "Operator-declared realized result (USDT; negative = loss) for the "
            "current UTC day when a persisted open position vanished while no "
            "process was alive and its result is unknown. Recorded in the "
            "daily-loss ledger as declared; it can only lower or keep the "
            "remaining budget, never increase it."
        ),
    )
    args = parser.parse_args()
    if args.declare_daily_result is not None:
        if not math.isfinite(args.declare_daily_result):
            parser.error("--declare-daily-result must be a finite number (USDT).")
        if not (getattr(args, "testnet_exec", False) or getattr(args, "mainnet_exec", False)):
            parser.error(
                "--declare-daily-result requires --testnet-exec or --real/--mainnet-exec."
            )
    if args.tape_feed and args.mainnet_exec:
        parser.error("--tape-feed is restricted to paper/testnet; not --real/--mainnet-exec.")
    if args.warm_state_dir is not None:
        if not args.tape_feed:
            parser.error("--warm-state-dir requires --tape-feed")
        if args.testnet or args.testnet_exec:
            parser.error("warm state is unavailable for testnet: checkpoints use mainnet trade IDs")
    # Fail fast — before any client-build helper is called — when both testnet-exec
    # and mainnet-exec are requested together. These are mutually exclusive lanes.
    if getattr(args, "testnet_exec", False) and getattr(args, "mainnet_exec", False):
        parser.error("--testnet-exec and --real/--mainnet-exec are mutually exclusive.")
    # (F7/R-005) Same for plain --testnet (market-data testnet, no exec flag) together
    # with --real/--mainnet-exec: makes the refusal explicit at the CLI layer instead
    # of relying on downstream gate-1 string matching (assert_mainnet_safe env checks).
    if getattr(args, "testnet", False) and getattr(args, "mainnet_exec", False):
        parser.error("--testnet and --real/--mainnet-exec are mutually exclusive.")
    # Lower-bound validation (defense-in-depth companion to the ExecutionGate
    # sign guard in backend_nautilus/live/execution_gate.py): a negative or
    # zero --leverage/--capital is an operator typo, not a legitimate value.
    # Without this check the bad value would silently reach ExecutionGate,
    # which only enforces UPPER bounds (leverage > max_leverage,
    # notional_usdt > max_position_usdt) — a negative leverage/notional
    # would pass both cap checks. Fail fast at startup instead.
    if not math.isfinite(args.leverage) or args.leverage <= 0:
        parser.error(
            f"--leverage must be a finite number > 0 (got {args.leverage!r})."
        )
    if not math.isfinite(args.capital) or args.capital <= 0:
        parser.error(
            f"--capital must be a finite number > 0 (got {args.capital!r})."
        )
    if args.depth_levels is not None:
        from backend_nautilus.indicators.depth.book_view import (
            MAX_BOOK_VIEW_LEVELS,
            validate_book_view_levels,
        )

        try:
            args.depth_levels = validate_book_view_levels(args.depth_levels)
        except ValueError:
            parser.error(
                f"--l2-depth-levels must be between 1 and {MAX_BOOK_VIEW_LEVELS}"
            )
    return args


# ── Strategy file validation ────────────────────────────────────────────────────

def _find_strategy_file(strategies_dir: str, name: str) -> str:
    """Return path to YAML, or exit with error."""
    for ext in (".yaml", ".yml"):
        path = os.path.join(strategies_dir, f"{name}{ext}")
        if os.path.exists(path):
            return path
    available = sorted(
        f.replace(".yaml", "").replace(".yml", "")
        for f in os.listdir(strategies_dir)
        if f.endswith((".yaml", ".yml"))
    )
    print(f"Error: strategy '{name}' not found in {strategies_dir}")
    print(f"Available: {available}")
    sys.exit(1)


def _validate_campaign_launch_identity(
    store: Any,
    *,
    campaign_id: str | None,
    candidate_id: str | None,
    strategy_yaml_sha256: str,
) -> None:
    """Validate optional campaign provenance without changing session behavior."""
    if campaign_id is None and candidate_id is None:
        return
    if not campaign_id or not candidate_id:
        raise ValueError("--campaign-id and --candidate-id must be supplied together")

    from backend_nautilus.campaign.errors import CampaignNotFound, CandidateNotFound

    if store.get_campaign(campaign_id) is None:
        raise CampaignNotFound(f"campaign_id={campaign_id!r} does not exist")
    candidate = store.get_candidate(candidate_id)
    if candidate is None or candidate["campaign_id"] != campaign_id:
        raise CandidateNotFound(
            f"candidate_id={candidate_id!r} does not belong to campaign_id={campaign_id!r}"
        )
    if candidate["yaml_sha256"] != strategy_yaml_sha256:
        raise ValueError("loaded strategy does not match the candidate's minted YAML hash")


def _check_live_feed_coverage(
    strategy_name: str, strategies_dir: str, *,
    loaded_strategy: Any = None,
    live_depth_actors: tuple[str, ...] = (),
) -> None:
    """G11: diagnose unfed conditions; advisory unless strict mode is enabled.

    Loads `strategy_name` (fail-closed: `strict=True`, mirrors the other
    live-lane gates — a strategy that can't even be parsed must not silently
    fall through to `node.run()`), resolves every condition's indicator to
    its source group via `freshness.get_source_for_indicator`, and compares
    against `freshness.LIVE_FED_SOURCES` (the single source of truth for
    "which sources have a real live producer today").

    Policy:
      - Any REQUIRED condition depending on an unfed source → the strategy
        can NEVER produce an entry live (all `required_conditions` must be
        satisfied together — one permanently-unfulfillable condition means
        permanent HOLD). Logs a diagnostic and proceeds by default;
        RTB_STRICT_LIVE_FEED_COVERAGE enables exit(2) before node construction.
      - OPTIONAL conditions log degradation. If the fed remainder cannot
        satisfy min_required, the same advisory/strict policy applies.
        Otherwise startup proceeds even in strict mode.
      - Replay-only new depth actors have a separate unconditional startup
        rejection; the Layering override never authorizes those actors.
      - ``live_depth_actors`` are the depth actors the session will build and
        feed: an indicator published by one of them is treated as depth-fed
        (in required and optional blocks) exactly while its actor is built;
        every other depth indicator keeps the diagnostic above.
    """
    from backend_nautilus.signals.freshness import (
        LIVE_FED_SOURCES,
        find_unfed_condition_sources,
    )
    from backend_nautilus.signals.strategy_loader import load_strategies

    strategies = (
        loaded_strategy.strategies
        if loaded_strategy is not None
        else load_strategies(strategies_dir, strategy_name=strategy_name, strict=True)
    )
    # Deferred-safe fix #2 (dict-key bug): `load_strategies` keys its returned
    # dict by the LOADED `Strategy.name` field (declared inside the YAML),
    # NOT by the filename `strategy_name` passed in — and those two routinely
    # differ for real strategies (e.g. `momentum_long.yaml` declares
    # `name: "Momentum_OrderFlow_Long"`). A `strategies.get(strategy_name)`
    # lookup therefore silently misses for essentially every real strategy,
    # turning this dead-on-arrival check into a no-op. With `strategy_name`
    # set, `load_strategies` has already filtered to AT MOST one matching
    # file (by filename), so take the single value directly instead of
    # trusting the dict key — mirrors `_layering_actor_needed`'s existing
    # `next(iter(strategies.values()))` idiom below.
    strategy = next(iter(strategies.values()), None)
    if strategy is None:
        # load_strategies(strict=True) already raises on a build failure for a
        # named request; reaching here with None means the file legitimately
        # doesn't exist under this name. Don't duplicate _find_strategy_file's
        # error UX — just let the caller's later _find_strategy_file() (used
        # by the M1/6C gates) surface the canonical "not found" diagnostic.
        return

    def _resolved_names(c: Any) -> tuple[str, ...]:
        # Mirrors TriggerEvaluator._evaluate_condition's exact resolution
        # (backend_nautilus/signals/trigger_evaluator.py): a condition with a
        # `timeframe` resolves as "{indicator}_{timeframe}" BEFORE prefix
        # matching — this matters for indicators like "naked_vpoc" (aggTrade,
        # bare) vs "naked_vpoc_5m" (bar_close_5m, suffixed) where the
        # timeframe changes which source group wins. The right operand
        # (`value_indicator` + optional `value_timeframe`) resolves the SAME
        # way, and a condition is unsatisfiable if EITHER operand has no live
        # feed.
        names = [f"{c.indicator}_{c.timeframe}" if c.timeframe else c.indicator]
        value_indicator = getattr(c, "value_indicator", None)
        if value_indicator is not None:
            value_timeframe = getattr(c, "value_timeframe", None)
            names.append(
                f"{value_indicator}_{value_timeframe}"
                if value_timeframe else value_indicator
            )
        return tuple(names)

    fed_depth_keys: set[str] = set()
    if live_depth_actors:
        from backend_nautilus.live.live_depth import fed_depth_keys_for_actors

        fed_depth_keys.update(fed_depth_keys_for_actors(live_depth_actors))

    def _unfed_names(names: tuple[str, ...]) -> list[tuple[str, str]]:
        unfed = find_unfed_condition_sources(list(names))
        if not fed_depth_keys:
            return unfed
        return [
            (indicator, source)
            for indicator, source in unfed
            if not (
                source == "depth"
                and indicator.split(".", 1)[0] in fed_depth_keys
            )
        ]

    def _unfed_by_condition(conditions: list[Any]) -> tuple[list[tuple[str, str]], int]:
        per_condition = [
            _unfed_names(_resolved_names(c))
            for c in conditions
        ]
        pairs = [pair for unfed in per_condition for pair in unfed]
        unsatisfiable = sum(1 for unfed in per_condition if unfed)
        return pairs, unsatisfiable

    required_conditions = list(getattr(strategy, "required_conditions", ()) or ())
    opt_block = getattr(strategy, "optional_conditions", None)
    optional_conditions = (
        list(getattr(opt_block, "conditions", ()) or ())
        if opt_block is not None else []
    )
    required_unfed, _ = _unfed_by_condition(required_conditions)
    optional_unfed, optional_unsatisfiable_count = _unfed_by_condition(optional_conditions)

    if required_unfed:
        pairs = ", ".join(f"{ind!r} (source={src!r})" for ind, src in required_unfed)
        # A REQUIRED condition on an unfed source means the strategy can never
        # generate a live entry (permanent HOLD). Surface this LOUDLY so it is
        # never silent — but do NOT hard-exit by default: several shipped
        # strategies (e.g. momentum_long / absorption_fade) legitimately carry a
        # required depth condition (dom_*/passive_absorption_*), and the live
        # Nautilus lane does not build the depth actors today (they are appended
        # only for an explicit screening actor_plan; live passes actor_plan=None
        # → no DepthSnapshotActor/WallActor/... → depth indicators are unfed).
        # An owner may still want to launch such a strategy on paper for other
        # reasons, or a future P1.3 wiring may feed depth. Blocking startup on a
        # MEDIUM diagnostic (and on the flagship strategies) would be a
        # disproportionate surprise, so default is a loud ERROR that PROCEEDS.
        # Opt into a hard fail-closed with RTB_STRICT_LIVE_FEED_COVERAGE=1.
        msg = (
            f"strategy '{strategy_name}' has REQUIRED condition(s) depending on a "
            f"source with NO live producer today, so it can NEVER generate an entry "
            f"live (permanent HOLD): {pairs}. "
            f"Live-fed sources today: {sorted(LIVE_FED_SOURCES)} "
            f"(see backend_nautilus/signals/freshness.py LIVE_FED_SOURCES). "
            f"Fix the strategy YAML to drop/replace the offending required "
            f"condition(s), or wait for the underlying live producer to be wired "
            f"(tracked as P1.3)."
        )
        logging.getLogger("live.feed_coverage").error("%s", msg)
        print(f"ERROR: {msg}", file=sys.stderr)
        if os.getenv("RTB_STRICT_LIVE_FEED_COVERAGE", "").strip().lower() in ("1", "true", "yes"):
            print(
                "RTB_STRICT_LIVE_FEED_COVERAGE is set — refusing to launch a "
                "dead-on-arrival strategy.",
                file=sys.stderr,
            )
            sys.exit(2)

    # JD RONDA 2 (F-A5): an N-of-M optional block is ALSO dead-on-arrival when
    # fewer than `min_required` of its conditions can ever be fed live — the
    # N-of-M gate can then never be satisfied, which (with the required block)
    # means permanent HOLD, exactly like a required-unfed condition. Route that
    # case through the SAME loud-ERROR/strict-exit path, not the softer "degraded"
    # warning (whose "can still enter via other optional conditions" claim is
    # false here).
    opt_block = getattr(strategy, "optional_conditions", None)
    min_required = int(getattr(opt_block, "min_required", 0) or 0) if opt_block is not None else 0
    fed_optional_count = len(optional_conditions) - optional_unsatisfiable_count
    optional_block_unsatisfiable = (
        min_required > 0
        and len(optional_conditions) > 0
        and fed_optional_count < min_required
    )

    if optional_block_unsatisfiable:
        pairs = ", ".join(f"{ind!r} (source={src!r})" for ind, src in optional_unfed)
        msg = (
            f"strategy '{strategy_name}' requires {min_required} of "
            f"{len(optional_conditions)} OPTIONAL conditions, but only "
            f"{fed_optional_count} of them can be fed live — the N-of-M optional "
            f"gate can NEVER reach {min_required}, so the strategy can NEVER "
            f"generate an entry live (permanent HOLD). Unfed optional(s): {pairs}. "
            f"Live-fed sources today: {sorted(LIVE_FED_SOURCES)}."
        )
        logging.getLogger("live.feed_coverage").error("%s", msg)
        print(f"ERROR: {msg}", file=sys.stderr)
        if os.getenv("RTB_STRICT_LIVE_FEED_COVERAGE", "").strip().lower() in ("1", "true", "yes"):
            print(
                "RTB_STRICT_LIVE_FEED_COVERAGE is set — refusing to launch a "
                "dead-on-arrival strategy.",
                file=sys.stderr,
            )
            sys.exit(2)
    elif optional_unfed:
        pairs = ", ".join(f"{ind!r} (source={src!r})" for ind, src in optional_unfed)
        logging.getLogger("live.feed_coverage").warning(
            "strategy '%s' has OPTIONAL condition(s) depending on a source with "
            "no live producer today (degraded, not blocked — enough OTHER optional "
            "conditions remain fed to still reach min_required): %s",
            strategy_name, pairs,
        )


def _reject_replay_only_depth_live(loaded_strategy: Any) -> None:
    """Rechaza los actores raw en bar_close; intrabar lo decide _reject_intrabar_depth_lane_live."""
    from backend_nautilus.live.live_scope import requires_intrabar_native_brackets
    from backend_nautilus.signals.planning import plan_with_indicator_operands

    if requires_intrabar_native_brackets(loaded_strategy):
        # Intrabar/on-change depth is the T5 paper extension; the lane gate
        # below owns its exact paper/flag/testnet/mainnet policy.
        plan = plan_with_indicator_operands(list(loaded_strategy.strategies.values()), mode="precise")
        return
    plan = plan_with_indicator_operands(list(loaded_strategy.strategies.values()), mode="precise")
    blocked = sorted(set(plan.actors) & {
        "PullingActor", "SpoofingActor", "FlippingActor", "LTHTActor",
        "PassiveAbsorptionActor", "PayMovementActor", "RefreshingActor",
    })
    if blocked:
        # Preserve the existing four-detector error contract verbatim.
        family = ("PassiveAbsorption/PayMovement" if set(blocked) & {
            "PassiveAbsorptionActor", "PayMovementActor",
        } else "Pulling/Spoofing/Flipping/LTHT")
        if "RefreshingActor" in blocked:
            family = "Refreshing indicators"
        print(
            f"ERROR: replay-only depth actors cannot run live: {', '.join(blocked)}. "
            f"{family} remain SCREENING-only; "
            "--allow-screening-depth-live applies to LayeringActor only.",
            file=sys.stderr,
        )
        sys.exit(2)


def _required_depth_actors_live(loaded_strategy: Any) -> tuple[str, ...]:
    """Ordered depth actors required by the loaded strategy (shared planning)."""
    from backend_nautilus.backtest.actor_planner import DEPTH_ACTORS
    from backend_nautilus.signals.planning import plan_with_indicator_operands

    strategies = list(getattr(loaded_strategy, "strategies", {}).values())
    if not strategies:
        return ()
    plan = plan_with_indicator_operands(strategies, mode="precise")
    return tuple(actor for actor in plan.actors if actor in DEPTH_ACTORS)


def _reject_intrabar_depth_lane_live(loaded_strategy: Any, args: Any) -> None:
    """Paper-only depth gate, before network or node creation."""
    from backend_nautilus.live.live_scope import requires_intrabar_native_brackets

    names = _required_depth_actors_live(loaded_strategy)
    if not names:
        return
    actors = ", ".join(names)
    is_mainnet = bool(getattr(args, "mainnet_exec", False))
    if is_mainnet and "LayeringActor" in names:
        print(
            f"ERROR: paper-only depth actors cannot run on testnet/mainnet: "
            f"{actors}. Depth is refused on mainnet always, also with "
            "--allow-screening-depth-live.",
            file=sys.stderr,
        )
        sys.exit(2)
    if not requires_intrabar_native_brackets(loaded_strategy):
        return
    allow = bool(getattr(args, "allow_screening_depth_live", False))
    log = logging.getLogger("live.feed_coverage")
    if not allow:
        print(
            f"ERROR: depth actors require --allow-screening-depth-live in a paper "
            f"session (interval/on_change): {actors}. Depth remains SCREENING-only "
            "and non-promotable; without the flag the launcher refuses before "
            "network or node creation.",
            file=sys.stderr,
        )
        sys.exit(2)
    non_paper = bool(
        getattr(args, "testnet", False)
        or getattr(args, "testnet_exec", False)
        or is_mainnet
    )
    if non_paper:
        not_allowed = (
            list(names)
            if is_mainnet
            else [name for name in names if name != "LayeringActor"]
        )
        if not_allowed:
            print(
                f"ERROR: paper-only depth actors cannot run on testnet/mainnet: "
                f"{', '.join(not_allowed)}. The live paper depth extension is "
                "paper only; --allow-screening-depth-live does not authorize "
                "these actors on testnet or mainnet.",
                file=sys.stderr,
            )
            sys.exit(2)
        # Layering-only outside paper keeps its existing gate/behavior.
        return
    log.warning(
        "[gate] SCREENING-TIER DEPTH OVERRIDE ACTIVE (--allow-screening-depth-live): "
        "paper session depth actors enabled: %s. One live public book feeds raw "
        "100 ms snapshots and 1 s $100-bucketed snapshots; depth remains "
        "SCREENING-only, non-promotable and not VALIDATED. Operator override "
        "acknowledged.", actors,
    )


def _intrabar_run_requires_native_brackets(loaded_strategy: Any) -> bool:
    """True when the loaded strategy uses interval/on_change evaluation."""
    from backend_nautilus.live.live_scope import requires_intrabar_native_brackets

    return requires_intrabar_native_brackets(loaded_strategy)


# T9/T10 (S6/S12, lost reports): Nautilus 1.231 reconciliation for intrabar
# sessions on a real venue.  Paper (Sandbox) and bar_close keep the stock node
# configuration.
#
# `position_check_interval_secs` is deliberately None: with the Binance
# adapter a failed `query_futures_position_risk` is swallowed into an empty
# report list (`generate_position_status_reports` catches BinanceError -> []),
# and Nautilus' position consistency check reads an empty answer as "flat",
# invents a synthetic closing fill under a different position id and the
# strategy is left holding a position that no longer exists (L43 W1).
#
# `open_check_interval_secs` is also None (T10 decision, evidence in L44):
# with `open_check_open_only=True` the check never resolves a missing order (a
# stop whose report was lost is not repaired), and with `False` its
# single-order queries mis-handle Binance algo stops and leave orphans after a
# silent stream.  It also queried the unscoped open endpoints (weight 40 each,
# ~500-960 weight/min every 5 s).  Lost reports are repaired instead by the
# periodic full execution mass status (`backend_nautilus/live/mass_status.py:
# PeriodicMassStatusReconciler`), started by `main()` for intrabar sessions on
# a real venue.

def _intrabar_real_venue_exec_engine_config():
    """Return the LiveExecEngineConfig for intrabar real-venue sessions."""
    from nautilus_trader.live.config import LiveExecEngineConfig

    return LiveExecEngineConfig(
        reconciliation=True,
        open_check_interval_secs=None,
        open_check_open_only=True,
        open_check_lookback_mins=60,
        open_check_threshold_ms=5000,
        open_check_missing_retries=5,
        position_check_interval_secs=None,
        position_check_lookback_mins=60,
        position_check_threshold_ms=5000,
        position_check_retries=3,
    )


def _capturing_exec_client_factory(factory_cls: Any, captured: list) -> Any:
    """Wrap a Nautilus exec-client factory so the built client can be reached.

    `TradingNode.build()` constructs the execution client internally; the
    periodic mass-status reconciler (T10) needs that client instance for its
    public report generators.  Wrapping the registered factory keeps the
    public extension point and a reference to the created client.  The wrapper
    must be a real `LiveExecClientFactory` subclass: `TradingNodeBuilder.
    add_exec_client_factory` rejects any other class with an error and the node
    is built with no execution client (T18 dry1.log).
    """
    from nautilus_trader.live.factories import LiveExecClientFactory

    class _CapturingExecClientFactory(LiveExecClientFactory):
        @staticmethod
        def create(*args: Any, **kwargs: Any) -> Any:
            client = factory_cls.create(*args, **kwargs)
            captured.append(client)
            return client

    return _CapturingExecClientFactory


def _registered_exec_client_for_venue(node: Any, venue: str = "BINANCE") -> Any:
    """Return the execution client registered for `venue` on a built node."""
    kernel = getattr(node, "kernel", None)
    engine = getattr(kernel, "exec_engine", None) if kernel is not None else None
    if engine is None:
        return None
    clients = getattr(engine, "_clients", None)
    if isinstance(clients, dict):
        for cid, client in clients.items():
            if str(cid) == venue or str(getattr(client, "venue", "")) == venue:
                return client
    try:
        registered = getattr(engine, "registered_clients", None)
        if callable(registered):
            registered = registered()
    except Exception:
        registered = None
    if registered:
        for cid in registered:
            if str(cid) == venue:
                return True
    return None


def _require_live_session_wiring(
    node: Any, strategy: Any, *, lane: str, intrabar: bool, log: Any,
) -> None:
    """Fail closed (exit 2) when the built node cannot trade safely.

    A session with orders must have its BINANCE execution client registered
    after `node.build()` (a factory the builder rejects leaves the node with
    no client and only an error log).  An intrabar session must also have the
    periodic execution mass status and the yielding data pump installed; a
    missing one used to only warn and let the session run.
    """

    def fail(message: str) -> None:
        log.error(message)
        print(f"ERROR: {message}", file=sys.stderr)
        sys.exit(2)

    registered_client = _registered_exec_client_for_venue(node, "BINANCE")
    if registered_client is None:
        fail(
            f"{lane}: no execution client registered for BINANCE after node.build(); "
            "the session would run without an execution client. Check that the "
            "registered exec client factory is a LiveExecClientFactory subclass."
        )
    if (
        hasattr(registered_client, "_ws_client")
        and getattr(strategy, "_live_user_stream_watcher", None) is None
    ):
        fail(
            f"{lane}: real-venue session has no user-stream watcher after "
            "node.build(); new entries could be sent blind to our own reports."
        )
    if not intrabar:
        return
    reconciler = getattr(strategy, "_live_mass_status_reconciler", None)
    if reconciler is None:
        fail(
            f"{lane}: intrabar session has no periodic execution mass status "
            "installed after node.build(); lost reports would not be repaired."
        )
    data_engine = getattr(getattr(node, "kernel", None), "data_engine", None)
    if getattr(data_engine, "_data_pump", None) is None:
        fail(
            f"{lane}: intrabar session has no data pump installed after node.build(); "
            "refusing to run with the stock slow data loop."
        )


def _install_intrabar_mass_status(
    strategy: Any, node: Any, captured_clients: list, instrument_id: Any, log: Any,
) -> Any:
    """Start the periodic execution mass status for an intrabar real-venue node."""
    from backend_nautilus.live.mass_status import (
        MASS_STATUS_EXPOSURE_INTERVAL_S,
        MASS_STATUS_INTERVAL_S,
        MASS_STATUS_LIVE_EXPOSURE_INTERVAL_S,
        install_periodic_mass_status,
    )

    client = captured_clients[-1] if captured_clients else None
    kernel = getattr(node, "kernel", None)
    engine = getattr(kernel, "exec_engine", None)
    if client is None or engine is None:
        message = (
            "Periodic execution mass status could not be installed for an "
            "intrabar real-venue session: exec client or execution engine "
            "unavailable after node.build(); refusing the session."
        )
        log.error(message)
        print(f"ERROR: {message}", file=sys.stderr)
        sys.exit(2)
    # A stock-factory client (bar_close) gets the authoritative order lookup
    # before the reconciler guards the engine with it.
    from backend_nautilus.live.binance_exec_client import (
        install_stock_futures_authoritative_lookup,
    )

    install_stock_futures_authoritative_lookup(client)
    reconciler = install_periodic_mass_status(
        strategy, engine, client,
        loop=node.get_event_loop(),
        instrument_id=instrument_id,
        exposure_interval_s=MASS_STATUS_LIVE_EXPOSURE_INTERVAL_S,
    )
    # First read at the first tick: without an anchor no lost fill can be proved.
    reconciler.request_read()
    # Entries an earlier session left unanswered are asked before trading.
    prior = globals().get("_PRIOR_UNRESOLVED_ENTRIES")
    if prior:
        reconciler.note_prior_unresolved(prior)
    # The adapter measures its clock against Binance server time on connect;
    # data-delay telemetry uses it so the clock never holds entries.
    offset_getter = getattr(client, "rtb_clock_offset_ms", None)
    if callable(offset_getter):
        try:
            setattr(strategy, "_live_clock_offset_provider", offset_getter)
        except Exception:
            pass
    log.info(
        "Periodic execution mass status installed: every %.0f s (every %.0f s "
        "while a position is exposed), instrument-scoped, complete queries only; "
        "position/open checks disabled.",
        MASS_STATUS_INTERVAL_S, MASS_STATUS_LIVE_EXPOSURE_INTERVAL_S,
    )
    return reconciler


def _install_user_stream_watch(strategy: Any, node: Any, captured_clients: list, log: Any) -> Any:
    """Attach the S25 user-stream watcher to a real-venue execution client.

    Works for both the RTB project subclass (intrabar) and the stock factory
    lanes (bar_close on testnet-exec and mainnet): the client instance is
    captured from the registered factory without replacing its class or
    changing any of its entry/exit behaviour.  The watcher arms in
    ``YAMLSignalStrategy.on_start`` once the node has connected.
    """
    from backend_nautilus.live.user_stream import UserStreamWatcher

    client = captured_clients[-1] if captured_clients else None
    ws_client = getattr(client, "_ws_client", None) if client is not None else None
    if client is None or ws_client is None:
        return None
    try:
        loop = node.get_event_loop() if hasattr(node, "get_event_loop") else None
    except Exception:
        loop = None
    # S30: both real-venue lanes come through here.
    from backend_nautilus.live.position_net import install_position_net

    install_position_net(strategy, client, loop)

    async def _recovery_read():
        reader = getattr(client, "rtb_request_read", None)
        if callable(reader):
            try:
                reader()
                return
            except Exception:
                pass
        original = getattr(client, "_reconcile_after_resubscribe", None)
        if callable(original):
            import inspect
            result = original()
            if inspect.isawaitable(result):
                await result

    poll_now = getattr(strategy, "_live_status_poll_now", None)

    def _dropped_trade_lite(cid: str, trade_id: str) -> None:
        reconciler = getattr(strategy, "_live_mass_status_reconciler", None)
        handler = getattr(reconciler, "note_trade_lite", None)
        if callable(handler):
            handler(cid, trade_id)

    watcher = UserStreamWatcher(
        ws_client,
        loop=loop,
        on_recovery=_recovery_read,
        on_heartbeat=poll_now if callable(poll_now) else None,
        ignore_trade_lite=not bool(getattr(client, "_use_trade_lite", False)),
        on_trade_lite=_dropped_trade_lite,
    )
    try:
        setattr(client, "rtb_user_stream_watcher", watcher)
    except Exception:
        pass
    try:
        setattr(strategy, "_live_user_stream_watcher", watcher)
    except Exception:
        pass
    log.info(
        "User-stream watcher installed (%s): bounded reopen with jitter "
        "(first try at once, <=30 s), no entries while down, deaf-order proof.",
        type(client).__name__,
    )
    return watcher


def _install_market_resubscribe(node: Any, strategy: Any, log: Any) -> list:
    """Repeat the SUBSCRIBE the data client loses on a bad reconnect (S25)."""
    from backend_nautilus.live.user_stream import MarketStreamResubscriber

    engine = getattr(getattr(node, "kernel", None), "data_engine", None)
    installed = []
    for data_client in list(getattr(engine, "_clients", {}).values()):
        for name in ("_ws_client", "_ws_public_client"):
            ws = getattr(data_client, name, None)
            if ws is not None and hasattr(ws, "_resubscribe_client"):
                installed.append(MarketStreamResubscriber(ws))
    if installed:
        strategy._live_market_resubscribers = tuple(installed)
        log.info(
            "Market stream resubscribe installed on %d client(s): entries held "
            "until every stream sends again.", len(installed),
        )
    return installed


def _install_intrabar_data_pump(node: Any, log: Any) -> Any:
    """Install the yielding data pump for live intrabar paper/testnet sessions.

    Refuses the session with a clear message when the Nautilus data engine does
    not expose the attributes the pump replaces, rather than silently keeping
    the stock slow data loop.
    """
    from backend_nautilus.live.data_pump import (
        DATA_PUMP_SLICE_S,
        SUPERSEDED_QUOTE_MAX_GAP_MS,
        install_data_pump,
    )

    try:
        pump = install_data_pump(node)
    except Exception as exc:
        log.error("Intrabar session refused: %s", exc)
        print(f"ERROR: intrabar session refused: {exc}", file=sys.stderr)
        sys.exit(2)
    log.info(
        "Intrabar live data pump installed: yields every %.0f ms; superseded "
        "quotes skip strategy service only (max %.0f ms exchange-time gap).",
        DATA_PUMP_SLICE_S * 1000.0, SUPERSEDED_QUOTE_MAX_GAP_MS,
    )
    return pump


def _reject_intrabar_evaluation_live(
    loaded_strategy: Any, *, mainnet: bool = False, testnet_exec: bool = False,
    native_brackets: bool | None = None,
    mainnet_native_protection_enabled: bool = False,
) -> None:
    """Rechaza intrabar/FOK-IOC en MAINNET o testnet real sin native brackets (exit 2).

    Paper, --testnet (datos testnet con ejecución simulada), API mode=testnet y
    sesiones testnet supervisadas (--testnet-exec) corren estos modos con
    native brackets; el supervisor valida el mismo criterio antes de hacer
    spawn.
    """
    if mainnet:
        from backend_nautilus.live.live_scope import (
            intrabar_native_brackets_reason,
            mainnet_unsupported_reason,
        )

        reason = mainnet_unsupported_reason(
            loaded_strategy,
            native_protection_enabled=mainnet_native_protection_enabled,
        )
        if reason:
            print(f"ERROR: {reason}", file=sys.stderr)
            sys.exit(2)
        reason = intrabar_native_brackets_reason(
            loaded_strategy,
            native_brackets=native_brackets,
            lane_label="MAINNET (--real/--mainnet-exec)",
            lift="allowed on mainnet only with MAINNET_NATIVE_PROTECTION_ENABLED=true",
        )
        if reason:
            print(f"ERROR: {reason}", file=sys.stderr)
            sys.exit(2)
    if testnet_exec:
        from backend_nautilus.live.live_scope import testnet_exec_unsupported_reason

        reason = testnet_exec_unsupported_reason(
            loaded_strategy, native_brackets=native_brackets,
        )
        if reason:
            print(f"ERROR: {reason}", file=sys.stderr)
            sys.exit(2)

def _layering_actor_needed(strategy_name: str, strategies_dir: str, *, loaded_strategy: Any = None) -> bool:
    """Phase 6 (raw-L2 depth feed pilot): does `strategy_name` reference any
    `layering_*` key? If so, the live rail must additively pull in
    `LayeringActor` (via `force_layering_actor`, see `_build_actors_and_
    strategy`) and start `LiveL2FeedThread` to actually feed it.

    Reuses `actor_planner.plan_for_strategies` — the SAME dependency-aware
    planner the backtest/Cribado rails already use to decide this — so the
    "does this strategy need LayeringActor" answer can never drift between
    rails (single source of truth: `_LAYERING_ACTOR_KEYS` in
    `actor_planner.py`). Fails closed (returns False, never raises): a
    strategy that fails to load here will already have failed loudly at
    `_check_live_feed_coverage`/`_find_strategy_file`, which run earlier in
    the startup sequence — this helper must never be the FIRST place a
    malformed strategy surfaces an error.

    NOTE (discovered while writing this helper; FIXED in `_check_live_feed_
    coverage` above too — deferred-safe fix #2): `load_strategies(...,
    strategy_name=X)` keys its returned dict by the loaded `Strategy.name`
    field (declared inside the YAML), NOT by the filename `X` passed in —
    and those two routinely differ (e.g. `momentum_long.yaml` declares
    `name: "Momentum_OrderFlow_Long"`). A `strategies.get(strategy_name)`
    lookup returns None for most real strategies even when the file loaded
    successfully. This helper never repeated that lookup — with
    `strategy_name` set, `load_strategies` has already filtered to at most
    one matching file, so this takes the single value directly instead of
    trusting the dict key. `_check_live_feed_coverage` now uses the SAME
    `next(iter(strategies.values()), None)` idiom.
    """
    from backend_nautilus.signals.planning import plan_with_indicator_operands
    from backend_nautilus.signals.strategy_loader import load_strategies

    try:
        strategies = (
            loaded_strategy.strategies
            if loaded_strategy is not None
            else load_strategies(strategies_dir, strategy_name=strategy_name, strict=False)
        )
        if not strategies:
            return False
        strategy = next(iter(strategies.values()))
        plan = plan_with_indicator_operands([strategy], mode="precise")
        return "LayeringActor" in plan.actors
    except Exception as exc:
        logging.getLogger("live.feed_coverage").debug(
            "_layering_actor_needed('%s') failed (%s) — defaulting to False "
            "(no raw-L2 live feed started)", strategy_name, exc,
        )
        return False


class _L2FeedLivenessWatchdogThread(threading.Thread):
    """Deferred-safe fix #1 (Phase 6 raw-L2 depth feed pilot): background
    liveness watchdog for `LiveL2FeedThread`.

    Context: `LiveL2FeedThread._main` (backend_nautilus/live/live_l2_feed.py)
    already retries WS session errors internally via its own exponential-
    backoff reconnect loop, but an exception that escapes THAT loop
    propagates to `LiveL2FeedThread.run()`'s outer try/except, which logs it
    and lets the THREAD DIE — before this fix nothing downstream ever
    re-checked `is_alive()` (this script started the thread and only joined
    it at shutdown), so `LayeringActor` would silently stop receiving raw-L2
    snapshots for the rest of the live session with zero operator signal.

    Mirrors `_OIPollerThread`/`_StalePositionWatchdogThread`'s lifecycle
    (`start()`/`stop()`, daemon thread, own poll loop) and their testable
    `check_once()` idiom. Polls `is_alive_fn()` and, on an UNEXPECTED death
    (the thread is not alive and shutdown was not requested via
    `should_stop_fn`), logs a loud ERROR and attempts ONE restart via
    `restart_fn` — best-effort: a restart failure is ALSO logged loudly but
    never raised out of `run()`/`check_once()` (every other live-only
    watcher in this module follows the same never-crash-the-process
    discipline). Live-operational only — never touches indicator/signal/fill
    values.
    """

    def __init__(
        self,
        is_alive_fn: Callable[[], bool],
        restart_fn: Callable[[], None],
        *,
        poll_interval: float = 10.0,
        should_stop_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        super().__init__(daemon=True, name="L2FeedLivenessWatchdog")
        self._is_alive_fn = is_alive_fn
        self._restart_fn = restart_fn
        self._poll_interval = poll_interval
        self._should_stop_fn = should_stop_fn or (lambda: False)
        self._watcher_stop = threading.Event()
        self._log = logging.getLogger("live.l2_feed_watchdog")
        self.death_detected_count: int = 0
        self.restart_ok_count: int = 0
        self.restart_error_count: int = 0

    def stop(self) -> None:
        self._watcher_stop.set()

    def run(self) -> None:
        self._log.debug(
            "L2 feed liveness watchdog started — polling every %.1fs.", self._poll_interval,
        )
        while not self._watcher_stop.wait(self._poll_interval):
            self.check_once()

    def check_once(self) -> bool:
        """Runs one liveness check. Returns True iff an unexpected death was
        detected on this call (regardless of whether the restart itself
        succeeded). Never raises — a watchdog must never crash the trading
        process."""
        try:
            if self._should_stop_fn():
                return False
            if self._is_alive_fn():
                return False
            self.death_detected_count += 1
            self._log.error(
                "LiveL2FeedThread is DEAD (unexpected exit) — LayeringActor will "
                "stop receiving raw-L2 snapshots until restarted. Attempting an "
                "automatic restart (detection #%d)...",
                self.death_detected_count,
            )
            try:
                self._restart_fn()
            except Exception as exc:
                self.restart_error_count += 1
                self._log.error(
                    "LiveL2FeedThread automatic restart FAILED: %s — raw-L2 feed "
                    "remains DOWN; LayeringActor will keep operating on stale/no "
                    "new snapshots until the next liveness check or a manual "
                    "restart.", exc, exc_info=True,
                )
            else:
                self.restart_ok_count += 1
                self._log.warning(
                    "LiveL2FeedThread restarted automatically (restart #%d).",
                    self.restart_ok_count,
                )
            return True
        except Exception as exc:
            self._log.error(
                "L2FeedLivenessWatchdog.check_once unexpected error: %s", exc, exc_info=True,
            )
            return False


class LayeringTrustTierError(SystemExit):
    """Raised (as a SystemExit subclass) when the live rail is refused for
    depending on `LayeringActor` (SCREENING-only) with no operator
    acknowledgment. Same fail-closed idiom as `LatencyReceiptError`/
    `RobustnessReceiptError` above — subclassing SystemExit keeps the CLI's
    existing `sys.exit(N)`-style contract while still being a distinct,
    catchable/testable type."""

    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(code)
        self.message = message


def _assert_layering_trust_tier_safe(
    allow_override: bool, *, log: Optional[logging.Logger] = None,
) -> None:
    """JD round1 (LIVE-RAIL) fix #4 — WARNING: `LayeringActor` is
    SCREENING-only (Cribado) and NEVER VALIDATED for paper/testnet/real
    until P1.3 book-aware fills (project invariant, see
    `layering_actor.py:33-36` and CLAUDE.md "Módulo 3.2 = SCREENING-only
    until P1.3"). Before this gate, `_layering_needed` additively wired
    `LayeringActor` + `LiveL2FeedThread` into this LIVE TRADING rail
    (paper/testnet-exec/mainnet-exec) with no check at all — a
    `layering_*`-conditioned strategy could open real positions driven by a
    SCREENING-tier indicator, silently contradicting that invariant.

    Fail-closed by default (mirrors `_check_latency_receipt`'s /
    `_check_robustness_receipt`'s `--allow-*-unvalidated` escape-hatch
    idiom): refuses to start (raises `LayeringTrustTierError`, a
    `SystemExit` subclass, exit code 2) unless the operator explicitly
    passes `--allow-screening-depth-live`, in which case a loud WARNING is
    logged and the run proceeds. Called ONCE, right after `_layering_needed`
    is computed and BEFORE any actor/TradingNode construction — same
    "decide once, before actor construction" point that already drives
    `force_layering_actor`.
    """
    _log = log or logging.getLogger("live.feed_coverage")
    if not allow_override:
        message = (
            "[gate] SCREENING-TIER DEPTH BLOCK: strategy references layering_* "
            "(LayeringActor, SCREENING-only/Cribado -- never VALIDATED for "
            "paper/testnet/real until P1.3 book-aware fills, "
            "layering_actor.py:33-36). Refusing to arm this live rail off a "
            "SCREENING-tier depth indicator. Pass --allow-screening-depth-live "
            "to override (operator acknowledgment, loudly logged)."
        )
        _log.error("%s", message)
        raise LayeringTrustTierError(message)
    _log.warning(
        "[gate] SCREENING-TIER DEPTH OVERRIDE ACTIVE (--allow-screening-depth-live): "
        "strategy references layering_* (LayeringActor, SCREENING-only/Cribado). "
        "This live session will open real paper/testnet/real positions driven by "
        "a SCREENING-tier depth indicator -- NOT VALIDATED per project invariant "
        "(layering_actor.py:33-36). Operator override acknowledged."
    )


# ── Per-session path resolution ────────────────────────────────────────────────


_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _validate_session_id(session_id: str) -> str:
    """Return a safe bare session id or raise before path construction."""
    sid = str(session_id or "")
    if (
        not _SESSION_ID_RE.fullmatch(sid)
        or sid in {".", ".."}
        or "/" in sid
        or "\\" in sid
        or os.path.isabs(sid)
    ):
        raise ValueError(f"invalid session_id: {session_id!r}")
    return sid


def _contained_child_path(root: str, *parts: str) -> str:
    """Resolve a child path and ensure it remains below root."""
    root_real = os.path.realpath(root)
    child = os.path.realpath(os.path.join(root_real, *parts))
    if os.path.commonpath([root_real, child]) != root_real:
        raise ValueError(f"session_id path escapes session root: {child}")
    return child


def _atomic_write_json(path: str, payload: dict, *, indent: int | None = 2) -> bytes:
    """Write JSON via a unique same-directory temp file + os.replace."""
    encoded = (json.dumps(payload, indent=indent, default=str, allow_nan=False) + "\n").replace("\n", os.linesep).encode("utf-8")
    target = os.path.realpath(path)
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "wb",
            delete=False,
            dir=directory,
            prefix=f".{os.path.basename(target)}.",
            suffix=".tmp",
        ) as f:
            tmp_path = f.name
            f.write(encoded)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
        return encoded
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except FileNotFoundError:
                pass


def _finite_float_or_default(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(result):
        return float(default)
    return result


def _parse_finite_money_cap_env(env_name: str, raw: str) -> float:
    """Parse a MAINNET_*/TESTNET_* money-cap env var, hard-exiting(2) on
    anything non-numeric or non-finite (F2, forensic audit fix; reused for
    TESTNET_MAX_*_USDT by the G14 defensive fix, fix/live-order-lifecycle-r1).

    Unlike `_finite_float_or_default` (used for PERSISTED capital, where a
    malformed value degrades to a safe default so a crash-recovery read
    never crashes), a money CAP fed into `ExecutionGate` is a startup
    CONFIGURATION value: a malformed/non-finite `MAINNET_MAX_POSITION_USDT`/
    `TESTNET_MAX_POSITION_USDT` or `MAINNET_MAX_DAILY_LOSS_USDT`/
    `TESTNET_MAX_DAILY_LOSS_USDT` means the operator's env is
    mis-provisioned. This is a consistency/robustness fix, not a bypass fix:
    `ExecutionGate.allow_entry`'s finiteness guard (step 3) already blocks
    EVERY entry outright on a NaN/Infinity input, so the un-guarded raw
    `float()` this replaces was already fail-closed in effect — just via a
    cryptic "everything silently blocked" symptom instead of a clear startup
    diagnostic. Fail loud, at startup, instead.

    Returns the parsed finite float on success. Logs a `STARTUP ERROR` and
    calls `sys.exit(2)` (never returns) on a non-numeric or non-finite value.
    """
    log = logging.getLogger(__name__)
    try:
        parsed = float(raw)
    except (TypeError, ValueError):
        log.error(
            "STARTUP ERROR: %s=%r is not a valid number — refusing to start.",
            env_name, raw,
        )
        sys.exit(2)
        raise AssertionError("unreachable")  # pragma: no cover — guards mocked sys.exit in tests
    if not math.isfinite(parsed):
        log.error(
            "STARTUP ERROR: %s=%s is not finite — a non-finite money cap is a "
            "mis-configuration that must never arm the mainnet lane. Refusing "
            "to start.",
            env_name, parsed,
        )
        sys.exit(2)
        raise AssertionError("unreachable")  # pragma: no cover — guards mocked sys.exit in tests
    return parsed


def _build_paper_pass_through_gate(initial_capital: float, leverage: int) -> Any:
    """Build a PASS-THROUGH `ExecutionGate` for the paper (Sandbox) lane (G15
    defensive fix, fix/live-order-lifecycle-r1).

    Purpose: the paper lane never had an `ExecutionGate` injected, so the
    entry/exit gate plumbing (position cap, daily-loss kill-switch,
    allowed-symbols, dry_run) was never exercised end-to-end before a
    strategy is promoted straight to `--testnet-exec` — only unit-tested in
    isolation. This closes that coverage gap WITHOUT changing paper fill
    behavior: unlike testnet/mainnet (enabled/dry_run/caps come from
    operator-configured env vars — a REAL risk control), paper deliberately
    hardcodes `enabled=True, dry_run=False` with GENEROUS caps derived from
    `(initial_capital, leverage)` so `ExecutionGate.allow_entry`'s full
    9-step check order (ADR-1) is exercised on every paper order and step 9
    ("allow") is always reached for any notional a paper session with this
    capital/leverage can plausibly submit — `max_position_usdt` and
    `max_daily_loss_usdt` are both floored at a large fixed constant AND
    scaled off capital/leverage, so even a tiny `--capital` still gets a cap
    far above anything the session's own leverage-bounded orders could ever
    reach. `max_leverage` is floored at 125 (Binance USDT-M's own ceiling) so
    `--leverage` can never exceed it. This is observability/plumbing
    coverage ONLY — it must never become the paper lane's actual risk
    control (that stays testnet/mainnet-only).

    Pure and independently unit-testable — `backend_nautilus.live.
    execution_gate` has zero Nautilus dependency (stdlib only), so this
    function never needs a running kernel or network to test.
    """
    from backend_nautilus.live.execution_gate import ExecutionGate

    _capital = (
        initial_capital if math.isfinite(initial_capital) and initial_capital > 0 else 1000.0
    )
    _leverage = leverage if isinstance(leverage, (int, float)) and leverage > 0 else 1
    return ExecutionGate(
        enabled=True,
        dry_run=False,
        max_position_usdt=max(_capital * _leverage * 100.0, 1_000_000.0),
        max_daily_loss_usdt=max(_capital * 100.0, 1_000_000.0),
        max_leverage=max(int(_leverage), 125),
        session_start_equity=_capital,
    )


_DAILY_LOSS_LEDGER_DIR = os.path.join(PROJECT_ROOT, "logs", "daily_loss_ledger")
_LEGACY_DAILY_LOSS_LEDGER_DIR = _DAILY_LOSS_LEDGER_DIR
_DAILY_LOSS_LEDGER_DIR_ENV = "RTB_DAILY_LOSS_LEDGER_DIR"
_DAILY_LOSS_ACCOUNT = "BTCUSDT-PERP.BINANCE"


def _daily_loss_ledger_dir() -> str:
    """One ledger directory per machine (not per checkout); env overrides for tests."""
    override = os.getenv(_DAILY_LOSS_LEDGER_DIR_ENV)
    if override and override.strip():
        return override.strip()
    if os.name == "nt":
        local = os.getenv("LOCALAPPDATA")
        base = local.strip() if local and local.strip() else str(
            Path.home() / "AppData" / "Local"
        )
        return os.path.join(base, "RTB-Flow", "daily_loss_ledger")
    return os.path.join(
        str(Path.home()), ".local", "share", "RTB-Flow", "daily_loss_ledger",
    )


_MAINNET_NATIVE_PROTECTION_ENABLED_ENV = "MAINNET_NATIVE_PROTECTION_ENABLED"


def _mainnet_native_protection_enabled() -> bool:
    """Fail-closed read of MAINNET_NATIVE_PROTECTION_ENABLED: only "true" enables."""
    raw = os.getenv(_MAINNET_NATIVE_PROTECTION_ENABLED_ENV)
    return isinstance(raw, str) and raw.strip().lower() == "true"


def _legacy_ledger_state_for_day(
    path: Any, day: str, *, lane: str, account: str,
) -> list[str]:
    """Refusal reasons in an old checkout ledger, using the active strict loader."""
    from backend_nautilus.live.daily_loss_ledger import (
        DailyLossLedgerError,
        load_ledger_data,
    )

    try:
        data = load_ledger_data(path, lane=lane, account=account)
    except DailyLossLedgerError as exc:
        return [f"unreadable old ledger ({exc})"]
    issues: list[str] = []
    for key, value in (
        ("realized_pnl_usdt", data["days"].get(day, 0.0)),
        ("declared_pnl_usdt", data["declared"].get(day, 0.0)),
    ):
        if abs(float(value)) > 1e-12:
            issues.append(f"{key} on {day}")
            break
    if day in data["tripped_days"]:
        issues.append(f"kill switch tripped on {day}")
    if data["session_open"] is True:
        issues.append("session_open is true")
    unresolved = data["unresolved_result_day"]
    if unresolved is not None:
        issues.append(f"unresolved result on {unresolved}")
    return issues


def _open_daily_loss_ledger(
    lane: str,
    account: str,
    log: Any,
    *,
    declared_result_usdt: Optional[float] = None,
) -> Any:
    """Open and lock the per-lane/account UTC-day daily-loss ledger (S4).

    Unreadable/low-integrity, from-the-future, or already-locked ledger files
    refuse to arm with exit 2 (clear diagnostic). A ledger whose kill switch
    tripped for the CURRENT UTC day also refuses to arm (a real breach stays
    closed for that UTC day); the next UTC day arms normally without editing
    files. A same-day unknown result of a vanished position refuses unless the
    operator passed --declare-daily-result. Never logs credentials.
    """
    from backend_nautilus.live.daily_loss_ledger import (
        DailyLossLedger,
        DailyLossLedgerError,
        default_ledger_path,
    )

    ledger_dir = _daily_loss_ledger_dir()
    path = default_ledger_path(ledger_dir, lane, account)
    old_path = default_ledger_path(_LEGACY_DAILY_LOSS_LEDGER_DIR, lane, account)
    if (
        os.path.exists(old_path)
        and os.path.realpath(str(old_path)) != os.path.realpath(str(path))
    ):
        warning = (
            f"AVISO: hay un ledger diario anterior en {old_path}; no se movió; "
            f"el ledger activo está en {ledger_dir}."
        )
        log.warning(warning)
        print(warning, file=sys.stderr)
    try:
        os.makedirs(ledger_dir, exist_ok=True)
    except OSError as exc:
        message = (
            f"ERROR: {lane} daily-loss ledger refused (ledger directory could not "
            f"be created: {ledger_dir} ({exc})). Refusing to arm."
        )
        log.error(message)
        print(message, file=sys.stderr)
        sys.exit(2)
        raise AssertionError("unreachable")  # pragma: no cover — guards mocked sys.exit
    try:
        ledger = DailyLossLedger(path, lane=lane, account=account)
    except DailyLossLedgerError as exc:
        message = (
            f"ERROR: {lane} daily-loss ledger refused ({exc}). "
            "Refusing to arm; repair or unlock the ledger file or close the other live session."
        )
        log.error(message)
        print(message, file=sys.stderr)
        sys.exit(2)
        raise AssertionError("unreachable")  # pragma: no cover — guards mocked sys.exit

    today = ledger.utc_day_for_ts(None)
    if (
        os.path.exists(old_path)
        and os.path.realpath(str(old_path)) != os.path.realpath(str(path))
    ):
        old_state = _legacy_ledger_state_for_day(
            old_path, today, lane=lane, account=account,
        )
        if old_state:
            ledger.close()
            message = (
                f"ERROR: {lane} daily-loss ledger refused: the old checkout "
                f"ledger at {old_path} still has state for UTC day {today} "
                f"({'; '.join(old_state)}). Carry that state over to "
                f"{ledger_dir} or remove the old file before arming."
            )
            log.error(message)
            print(message, file=sys.stderr)
            sys.exit(2)
            raise AssertionError("unreachable")  # pragma: no cover
    refusal: Optional[str] = None
    if ledger.tripped_on(today):
        refusal = (
            f"kill switch was tripped on UTC day {today}; a breach stays closed "
            "for that UTC day (arm again on the next UTC day)"
        )
    elif ledger.unresolved_result_day == today and declared_result_usdt is None:
        unresolved_day = ledger.unresolved_result_day
        refusal = (
            f"a realized result may be missing for UTC day {unresolved_day} (persisted open "
            "position gone, or the previous armed session did not end in order); "
            "refuse to arm unless the operator passes "
            "--declare-daily-result <USDT> (0 is valid when nothing is missing)"
        )
    if refusal is not None:
        ledger.close()
        message = (
            f"ERROR: {lane} daily-loss ledger refused ({refusal}). Refusing to arm."
        )
        log.error(message)
        print(message, file=sys.stderr)
        sys.exit(2)
        raise AssertionError("unreachable")  # pragma: no cover
    return ledger


def _apply_declared_daily_result(
    ledger: Any, raw: Any, log: Any,
) -> float:
    """Record an operator-declared realized result in the ledger (fail-closed)."""
    try:
        if isinstance(raw, bool):
            raise ValueError("bool is not a result")
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError("result must be finite")
    except (TypeError, ValueError):
        message = "ERROR: --declare-daily-result must be a finite number (USDT)."
        log.error(message)
        print(message, file=sys.stderr)
        sys.exit(2)
        raise AssertionError("unreachable")  # pragma: no cover
    try:
        effective = ledger.declare_result(value)
        if effective == 0.0 and value < 0.0:
            log.warning(
                "--declare-daily-result=%s was not booked: there is no "
                "unresolved-result mark or vanished position for this incident.",
                value,
            )
    except Exception as exc:
        message = (
            f"ERROR: could not record --declare-daily-result in the daily-loss "
            f"ledger ({exc}); refusing to arm."
        )
        log.error(message)
        print(message, file=sys.stderr)
        sys.exit(2)
        raise AssertionError("unreachable")  # pragma: no cover
    if value > 0:
        log.warning(
            "--declare-daily-result=%s is positive; a declared result can only "
            "lower or keep the remaining budget (recorded effective=%.4f).",
            value, effective,
        )
    log.warning(
        "Operator-declared daily result recorded in the ledger: raw=%.4f effective=%.4f USDT.",
        value, effective,
    )
    return float(effective)


def _check_mainnet_testnet_key_collision(
    mainnet_key: Optional[str], mainnet_secret: Optional[str]
) -> None:
    """Mis-provisioning guard (F7/JD-011, forensic audit fix): detect a
    mainnet key/secret that collides with a CONFIGURED testnet key/secret —
    this would indicate the operator accidentally reused testnet credentials
    for mainnet (or vice versa). NEVER logs key/secret values — only whether
    a collision exists.

    Probes BOTH testnet credential namespaces present in this codebase:
    `BINANCE_FUTURES_TESTNET_API_KEY`/`_SECRET` (testnet-exec order
    submission) AND `BINANCE_TESTNET_API_KEY`/`_SECRET` (the market-data-only
    testnet namespace used by plain `--testnet`) — either one colliding with
    a mainnet credential is the same mis-provisioning risk. The original
    guard only probed the former namespace.

    Reads the testnet probe values directly from `os.environ` (mirrors
    `assert_mainnet_safe`'s pattern of reading gate-relevant env vars
    directly rather than via a passed-in config) — callers only need to
    supply the ALREADY-READ mainnet key/secret.

    Calls `sys.exit(2)` (never returns) on a collision; returns `None`
    silently otherwise (including when either value is falsy/unset).
    """
    log = logging.getLogger(__name__)
    testnet_key_probes = [
        os.getenv("BINANCE_FUTURES_TESTNET_API_KEY"),
        os.getenv("BINANCE_TESTNET_API_KEY"),
    ]
    testnet_secret_probes = [
        os.getenv("BINANCE_FUTURES_TESTNET_API_SECRET"),
        os.getenv("BINANCE_TESTNET_API_SECRET"),
    ]
    if mainnet_key and any(p and p == mainnet_key for p in testnet_key_probes):
        log.error(
            "STARTUP ERROR: BINANCE_API_KEY collides with a configured "
            "testnet API key (BINANCE_FUTURES_TESTNET_API_KEY / "
            "BINANCE_TESTNET_API_KEY) — refusing to start (mis-provisioning "
            "guard). MAINNET_* and TESTNET_* credentials MUST be distinct."
        )
        sys.exit(2)
        return  # pragma: no cover — guards mocked sys.exit in tests
    if mainnet_secret and any(p and p == mainnet_secret for p in testnet_secret_probes):
        log.error(
            "STARTUP ERROR: BINANCE_API_SECRET collides with a configured "
            "testnet API secret (BINANCE_FUTURES_TESTNET_API_SECRET / "
            "BINANCE_TESTNET_API_SECRET) — refusing to start (mis-provisioning "
            "guard). MAINNET_* and TESTNET_* credentials MUST be distinct."
        )
        sys.exit(2)
        return  # pragma: no cover — guards mocked sys.exit in tests


def _sanitize_finite(obj: Any, _path: str = "") -> Any:
    """Recursively replace NaN/Infinity/-Infinity with None.

    Walks dicts (by key) and lists (by index). Logs a WARNING with the
    key path when a non-finite value is replaced.

    All finite numbers, strings, bools, and None pass through unchanged.
    The output is safe to pass to json.dumps(..., allow_nan=False).

    Args:
        obj: The object to sanitize (dict, list, float, or scalar).
        _path: Internal accumulator for logging the key path to the
               non-finite value. Callers should omit this argument.

    Returns:
        A structurally identical copy with non-finite floats replaced by None.
    """
    log = logging.getLogger("live.sanitizer")
    if isinstance(obj, dict):
        result: dict = {}
        for key, value in obj.items():
            child_path = f"{_path}.{key}" if _path else str(key)
            if isinstance(value, float):
                if not math.isfinite(value):
                    log.warning("Non-finite value sanitized: path=%s value=%r", child_path, value)
                    result[key] = None
                else:
                    result[key] = value
            elif isinstance(value, (dict, list)):
                result[key] = _sanitize_finite(value, child_path)
            else:
                result[key] = value
        return result
    if isinstance(obj, list):
        result = []
        for idx, value in enumerate(obj):
            child_path = f"{_path}[{idx}]"
            if isinstance(value, float):
                if not math.isfinite(value):
                    log.warning("Non-finite value sanitized: path=%s value=%r", child_path, value)
                    result.append(None)
                else:
                    result.append(value)
            elif isinstance(value, (dict, list)):
                result.append(_sanitize_finite(value, child_path))
            else:
                result.append(value)
        return result
    if isinstance(obj, float):
        if not math.isfinite(obj):
            log.warning("Non-finite value sanitized: path=<root> value=%r", obj)
            return None
        return obj
    return obj


# Bounded wait for the shutdown close fills (T17/S6): after node.stop() the
# strategy callbacks are stopped; the close order fills are booked from the
# cache before state/snapshot/dispose. If they do not arrive in time the final
# snapshot declares the result incomplete instead of publishing a wrong number.
SHUTDOWN_CLOSE_WAIT_S = 5.0
# T20/S6: a second Ctrl+C skips the bounded shutdown wait and persists the
# honest non-flat/incomplete state at once (never a second node.stop()).
_SHUTDOWN_FORCE = threading.Event()
SHUTDOWN_FLATTEN_HINT = (
    "flatten command: scripts/flatten_venue.py (or POST /api/nautilus/live/flatten "
    "or write logs/sessions/<id>/flatten.request)"
)


def _resolve_shutdown_close_wait_s() -> float:
    raw = os.environ.get("RTB_SHUTDOWN_CLOSE_WAIT_S")
    if not raw:
        return SHUTDOWN_CLOSE_WAIT_S
    try:
        value = float(raw)
        if not math.isfinite(value) or value < 0:
            return SHUTDOWN_CLOSE_WAIT_S
        return value
    except (TypeError, ValueError):
        return SHUTDOWN_CLOSE_WAIT_S


def _shutdown_result_incomplete_reason(
    strategy: Any, shutdown_incomplete_reason: Optional[str],
) -> Optional[str]:
    """Any incomplete result of the session (booking or earlier ledger check)."""
    if shutdown_incomplete_reason:
        return shutdown_incomplete_reason
    reason = getattr(strategy, "_native_result_incomplete_reason", None)
    return str(reason) if reason else None


def _wait_for_shutdown_close_booking(
    strategy: Any, log: Any = None, *, wait_s: Optional[float] = None,
) -> Optional[str]:
    """Book the on_stop close fills with a bounded wait; None if complete."""
    if strategy is None:
        return None
    wait = _resolve_shutdown_close_wait_s() if wait_s is None else max(0.0, float(wait_s))
    deadline = time.monotonic() + wait
    last_error = None
    while True:
        try:
            needs = getattr(strategy, "_shutdown_close_needs_booking", None)
            if callable(needs) and not needs():
                return None
            reconcile = getattr(strategy, "reconcile_shutdown_close_from_cache", None)
            if not callable(reconcile):
                return None
            if reconcile():
                if log is not None:
                    log.info("Shutdown close booked from cache before final save.")
                return None
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        if _SHUTDOWN_FORCE.is_set():
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    pos = getattr(strategy, "_current_position", None)
    pending = getattr(strategy, "_pending_native_exit", None)
    remaining_qty = 0.0
    getter = getattr(strategy, "_shutdown_remaining_quantity", None)
    if callable(getter):
        try:
            remaining_qty = float(getter() or 0.0)
        except Exception:
            remaining_qty = 0.0
    if remaining_qty <= 0.0:
        try:
            pending_dict = pending if isinstance(pending, dict) else {}
            remaining_qty = float(pending_dict.get("remaining_quantity") or 0.0)
        except Exception:
            remaining_qty = 0.0
    truth = {}
    summary = getattr(strategy, "_shutdown_truth_summary", None)
    if callable(summary):
        try:
            summary_value = summary()
            if isinstance(summary_value, dict):
                truth = summary_value
        except Exception:
            truth = {}
    stop_kept = truth.get("protective_stop_kept") is True
    venue_truth = truth.get("venue_truth")
    verified = isinstance(venue_truth, dict) and not venue_truth.get("error")
    stop_state = ("true" if stop_kept else "false") if verified else "unverified"
    reason = (
        "shutdown_close_not_booked"
        + (
            " entry_outcome_unresolved=true"
            if callable(getattr(strategy, "_shutdown_unanswered_entry_orders", None))
            and strategy._shutdown_unanswered_entry_orders() else ""
        )
        + (
            " own_orders_left=" + ",".join(strategy._shutdown_own_orders_left())
            if callable(getattr(strategy, "_shutdown_own_orders_left", None))
            and strategy._shutdown_own_orders_left() else ""
        )
        + f" remaining_quantity={remaining_qty:.6f}"
        + f" protective_stop_kept={stop_state}"
        + (f" position={getattr(pos, 'direction', None)}" if pos is not None else "")
        + (f" pending_exit={pending.get('reason')}" if isinstance(pending, dict) else "")
        + (f" error={last_error}" if last_error else "")
        + f"; {SHUTDOWN_FLATTEN_HINT}"
    )
    _log = log if log is not None else logging.getLogger("live.main")
    if stop_kept:
        _log.critical(
            "[shutdown] result incomplete: %s (waited %.2fs); protective stop "
            "kept at venue for the remaining quantity; %s; final snapshot "
            "will not report a complete PnL",
            reason, wait, SHUTDOWN_FLATTEN_HINT,
        )
    elif not verified:
        _log.critical(
            "[shutdown] result incomplete: %s (waited %.2fs); protective stop "
            "NOT VERIFIED at venue for the remaining quantity; operator: %s; "
            "final snapshot will not report a complete PnL",
            reason, wait, SHUTDOWN_FLATTEN_HINT,
        )
    else:
        if truth.get("lane_places_stops") is False:
            reason += (
                "; this lane places no stop order (bar_close without native "
                "brackets)"
            )
        _log.critical(
            "[shutdown] result incomplete: %s (waited %.2fs); NO protective stop "
            "at venue for the remaining quantity; operator: %s; final snapshot "
            "will not report a complete PnL",
            reason, wait, SHUTDOWN_FLATTEN_HINT,
        )
    return reason


def _serialize_open_position(pos: Any) -> dict:
    """Serialize OpenPosition management state without pending exchange orders."""
    direction = str(getattr(pos, "direction", getattr(pos, "side", "")) or "")
    entry_price = _finite_float_or_default(getattr(pos, "entry_price", 0.0), 0.0)
    initial_sl = _finite_float_or_default(getattr(pos, "initial_sl", 0.0), 0.0)
    payload = {
        "strategy_name": str(getattr(pos, "strategy_name", "")),
        "side": direction,
        "direction": direction,
        "entry_price": entry_price,
        "entry_time_ms": _finite_float_or_default(getattr(pos, "entry_time_ms", 0.0), 0.0),
        "initial_sl": initial_sl,
        "current_sl": _finite_float_or_default(getattr(pos, "current_sl", initial_sl), initial_sl),
        "tp1_price": _finite_float_or_default(getattr(pos, "tp1_price", 0.0), 0.0),
        "tp2_price": getattr(pos, "tp2_price", None),
        "position_size_pct": _finite_float_or_default(getattr(pos, "position_size_pct", 0.0), 0.0),
        "convergence_score": int(getattr(pos, "convergence_score", 0)),
        "trailing_activated": bool(getattr(pos, "trailing_activated", False)),
        "highest_price": _finite_float_or_default(getattr(pos, "highest_price", entry_price), entry_price),
        "lowest_price": _finite_float_or_default(getattr(pos, "lowest_price", entry_price), entry_price),
        "tp1_hit": bool(getattr(pos, "tp1_hit", False)),
        "remaining_pct": _finite_float_or_default(getattr(pos, "remaining_pct", 100.0), 100.0),
    }
    if payload["tp2_price"] is not None:
        payload["tp2_price"] = _finite_float_or_default(payload["tp2_price"], 0.0)
    size_usdt = getattr(pos, "size_usdt", None)
    if size_usdt is not None:
        payload["size_usdt"] = _finite_float_or_default(size_usdt, 0.0)
    return payload


def _snapshot_order_id_text(value: Any) -> Optional[str]:
    """Serialize a Nautilus order id value to plain text (or None)."""
    if value is None:
        return None
    raw = getattr(value, "value", value)
    if callable(raw):
        raw = value
    text = str(raw)
    for prefix in ("ClientOrderId('", "VenueOrderId('"):
        if text.startswith(prefix) and text.endswith("')"):
            text = text[len(prefix):-2]
            break
    text = text.strip()
    return text or None


def _snapshot_order_enum_text(value: Any, *, int_map: dict) -> Optional[str]:
    if value is None:
        return None
    name = getattr(value, "name", None)
    if isinstance(name, str) and name:
        return name.upper()
    raw = getattr(value, "value", value)
    if isinstance(raw, int) and not isinstance(raw, bool):
        return int_map.get(raw)
    text = str(raw).strip().upper()
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    if text.startswith("ORDERTYPE.") or text.startswith("ORDERSIDE."):
        text = text.rsplit(".", 1)[-1]
    return text or None


def _finite_float_or_none(value: Any) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _serialize_open_order_for_snapshot(order: Any) -> dict:
    """Publish one working order in the optional snapshot `open_orders` shape."""
    quantity = _finite_float_or_none(getattr(order, "quantity", 0.0))
    return {
        "client_order_id": _snapshot_order_id_text(
            getattr(order, "client_order_id", None)
        ),
        "venue_order_id": _snapshot_order_id_text(
            getattr(order, "venue_order_id", None)
        ),
        "type": _snapshot_order_enum_text(
            getattr(order, "order_type", None),
            int_map={},
        ) or "",
        "side": _snapshot_order_enum_text(
            getattr(order, "side", None),
            int_map={1: "BUY", 2: "SELL"},
        ),
        "quantity": quantity if quantity is not None else 0.0,
        "reduce_only": bool(getattr(order, "is_reduce_only", False)),
        "price": _finite_float_or_none(getattr(order, "price", None)),
        "trigger_price": _finite_float_or_none(getattr(order, "trigger_price", None)),
    }


def _bounded_open_orders_for_snapshot(orders: Any, limit: int) -> list[dict]:
    """Sort deterministically, serialize at most `limit` orders (cheap)."""
    if not orders:
        return []
    items = list(orders)
    items.sort(
        key=lambda order: (
            _snapshot_order_id_text(getattr(order, "client_order_id", None)) or "",
            _snapshot_order_id_text(getattr(order, "venue_order_id", None)) or "",
        )
    )
    bounded: list[dict] = []
    cap = max(int(limit), 0)
    for order in items[:cap]:
        try:
            bounded.append(_serialize_open_order_for_snapshot(order))
        except Exception:
            continue
    return bounded


def _resolve_session_paths(args: argparse.Namespace) -> tuple[str, str, str, str]:
    """Resolve per-session IO file paths from CLI args.

    Backward-compat policy (option a):
    - When --session-id is NOT given: return the legacy singleton paths so existing
      FastAPI readers (live_routes.py), the POST /live/stop stop-file mechanism, and
      single-node setups continue to work without changes.
    - When --session-id IS given: return per-session paths under
      logs/sessions/<session-id>/ so N nodes for different strategies can run
      concurrently without colliding on the same files.

    Returns:
        (state_file, snapshot_file, snapshot_file_tmp, stop_file)
    """
    if args.session_id is None:
        # Legacy singleton paths — backward compat for single-session FastAPI use.
        state_file = os.path.join(PROJECT_ROOT, "logs", "live_paper_state.json")
        snapshot_file = os.path.join(PROJECT_ROOT, "logs", "live_state_snapshot.json")
        snapshot_file_tmp = os.path.join(PROJECT_ROOT, "logs", "live_state_snapshot.json.tmp")
        stop_file = os.path.join(PROJECT_ROOT, "logs", "live_paper_stop.request")
    else:
        # Per-session directory — isolates concurrent nodes.
        session_id = _validate_session_id(args.session_id)
        sessions_root = os.path.join(PROJECT_ROOT, "logs", "sessions")
        session_dir = _contained_child_path(sessions_root, session_id)
        state_file = os.path.join(session_dir, "state.json")
        snapshot_file = os.path.join(session_dir, "snapshot.json")
        snapshot_file_tmp = os.path.join(session_dir, "snapshot.json.tmp")
        stop_file = os.path.join(session_dir, "stop.request")

    # Override state_file with explicit --state-file arg if the user passed one.
    # (--state-file still works for manual overrides regardless of --session-id.)
    _default_state = os.path.join(PROJECT_ROOT, "logs", "live_paper_state.json")
    if hasattr(args, "state_file") and args.state_file != _default_state:
        state_file = args.state_file
        if getattr(args, "session_id", None):
            # Split-brain: state lives outside the session dir while snapshot/stop
            # stay inside it. The supervisor (PR2b) never combines these flags.
            logging.getLogger(__name__).warning(
                "--state-file overrides the per-session state path while --session-id "
                "keeps snapshot/stop in logs/sessions/%s — these paths now diverge.",
                args.session_id,
            )

    return state_file, snapshot_file, snapshot_file_tmp, stop_file


def _resolve_flatten_file(args: argparse.Namespace) -> str:
    """Resolve the flatten-request file path for this session (singleton or per-session).

    Mirrors the stop-file resolution in ``_resolve_session_paths()`` above, kept as a
    separate helper so that function's existing 4-tuple return signature (relied upon
    by its call sites/tests) is not touched. Paths MUST match
    ``backend_nautilus/api/live_routes.py``'s ``POST /api/nautilus/live/flatten``
    exactly:
      - singleton (no --session-id):  logs/live_paper_flatten.request
      - per-session (--session-id X): logs/sessions/X/flatten.request
    """
    if args.session_id is None:
        return os.path.join(PROJECT_ROOT, "logs", "live_paper_flatten.request")
    session_id = _validate_session_id(args.session_id)
    sessions_root = os.path.join(PROJECT_ROOT, "logs", "sessions")
    session_dir = _contained_child_path(sessions_root, session_id)
    return os.path.join(session_dir, "flatten.request")


# ── State persistence ──────────────────────────────────────────────────────────

def _load_state(state_file: str, default_capital: float) -> dict:
    """Load persisted paper state. Returns defaults if file not found or invalid."""
    if os.path.exists(state_file):
        try:
            with open(state_file, encoding="utf-8") as f:
                state = json.load(f)
            # Phase 6: sanitize persisted capital — Python json.load() preserves
            # NaN/Infinity, but they are not valid JSON and must not propagate.
            capital = _finite_float_or_default(state.get("capital", default_capital), default_capital)
            position = state.get("position", None)
            strategy = state.get("strategy", "")
            logger = logging.getLogger(__name__)
            logger.info(
                "Loaded paper state: capital=%.2f strategy=%s position=%s",
                capital, strategy, position,
            )
            foreign = state.get("foreign_position")
            return {
                "capital": capital, "position": position, "strategy": strategy,
                "pending_exit": state.get("pending_exit"),
                "result_incomplete_reason": state.get("result_incomplete_reason"),
                **({"unresolved_entries": state["unresolved_entries"]}
                   if state.get("unresolved_entries") else {}),
                **({"foreign_position": foreign} if isinstance(foreign, dict) and foreign else {}),
            }
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Could not load state from %s: %s — starting fresh", state_file, exc
            )
    return {
        "capital": default_capital, "position": None, "strategy": "",
        "pending_exit": None, "result_incomplete_reason": None,
    }


def _read_crash_recovery_state(state_file: str, snapshot_file: str, default_capital: float) -> dict:
    """Read crash-recovery state, preferring the 500ms snapshot over the stale-flat file.

    `live_paper_state.json` (state_file) is written only at graceful shutdown
    (`_save_state`, in the `finally` block) — on a crash it carries no open
    position. `live_state_snapshot.json` (snapshot_file) is written every 500ms
    by `_PublisherThread` and DOES carry `position` continuously, making it the
    REQUIRED source for crash-recovery reconciliation (position-reconciliation
    spec — "Reconciliation Runs Before Signal Evaluation on Every Startup").

    Preference order: snapshot_file if present and readable (most recent state,
    survives a crash) → state_file (graceful-shutdown fallback) → defaults.
    """
    log = logging.getLogger(__name__)
    if os.path.exists(snapshot_file):
        try:
            with open(snapshot_file, encoding="utf-8") as f:
                snap = json.load(f)
            # Phase 6: sanitize persisted capital — json.load() preserves NaN/Infinity.
            capital = _finite_float_or_default(snap.get("capital", default_capital), default_capital)
            position = snap.get("position", None)
            if snap.get("status") == "offline" and position is None:
                log.info(
                    "Offline snapshot has no position; falling back to persisted state file %s",
                    state_file,
                )
                return _load_state(state_file, default_capital)
            log.info(
                "Loaded crash-recovery state from snapshot: capital=%.2f position=%s",
                capital, position,
            )
            foreign = snap.get("foreign_position")
            return {
                "capital": capital, "position": position,
                "strategy": snap.get("strategy", ""),
                "pending_exit": snap.get("pending_exit"),
                "result_incomplete_reason": snap.get("result_incomplete_reason"),
                **({"foreign_position": foreign} if isinstance(foreign, dict) and foreign else {}),
            }
        except Exception as exc:
            log.warning(
                "Could not load crash-recovery state from %s: %s — falling back to %s",
                snapshot_file, exc, state_file,
            )
    return _load_state(state_file, default_capital)


def _read_crash_recovery_state_mainnet(
    state_file: str, snapshot_file: str, default_capital: float
) -> dict:
    """Mainnet-only crash-recovery reader (F1, forensic audit fix).

    Layers an explicit `"recovery_status"` signal on top of the same dict
    shape `_read_crash_recovery_state` returns, WITHOUT changing that
    function's behavior or callers — the paper/testnet lanes keep using
    `_read_crash_recovery_state` untouched. Only the mainnet `elif` branch in
    `main()` calls this function.

    Root cause this closes: `_read_crash_recovery_state` / `_load_state`
    return `{"position": None, ...}` INDISTINGUISHABLY for three different
    situations — (a) a genuinely fresh session, (b) a state/snapshot file
    that exists but is unreadable/corrupt (exception swallowed), and (c) a
    snapshot that was overwritten by a prior `reconciliation_refused`
    diagnostic (which drops the `"position"` key). `_reconcile_real_state`'s
    Case 1 (fresh_start) fires on `(persisted_position=None,
    portfolio_position=None)`, so (b) and (c) used to silently ARM the
    mainnet lane — this reader lets the caller tell all three apart.

    `recovery_status` is one of:
      - "clean"     — NEITHER `snapshot_file` NOR `state_file` exists on
                       disk. Genuinely fresh — the ONLY status that may
                       auto-arm.
      - "loaded"    — a file existed and parsed successfully (`position`
                       may be `None` or set) — proceeds into the normal
                       Case 1/2/3/4 logic in `_reconcile_real_state`.
      - "refused"   — the snapshot exists and its `status` is
                       `"reconciliation_refused"`: a PRIOR un-acknowledged
                       refusal. STICKY — must refuse again on this restart
                       too (a refusal must survive more than one restart).
      - "ambiguous" — a file exists but could NOT be read/parsed (JSON
                       error / `OSError`), or its `status` could not be
                       positively classified as a normal running/offline
                       snapshot AND carries no usable `position`. Anything
                       not positively classified is ambiguous, never
                       "clean".

    Also surfaces `"kill_switch_tripped"` (bool, default `False`) read from
    a normal snapshot's `gate_status.kill_switch_tripped` (F4) — a sticky
    signal that a PRIOR run of this same session tripped the kill switch;
    `_reconcile_real_state` refuses to arm when this is `True` rather than
    silently re-seeding a fresh daily-loss budget on restart.

    `"unordered_end": True` marks a flat position read from a session that
    did not end in order ("running"/"starting"): the reconcile functions treat
    it as ambiguous, never as flat.

    For `"refused"`, surfaces the original `persisted_position` (the refused
    diagnostic stores it under `persisted_position` — see F1 item 3 in
    `_handle_mainnet_reconciliation`) under both `"position"` and
    `"persisted_position"` so downstream context is not lost.
    """
    log = logging.getLogger(__name__)
    snapshot_exists = os.path.exists(snapshot_file)
    state_exists = os.path.exists(state_file)
    # Default when no offline-snapshot gate_status is ever read (e.g. only a
    # state_file exists, no snapshot at all) — propagated, never silently
    # re-defaulted to False, by the state_file fall-through returns below
    # (round-2 forensic fix, F2).
    kill_switch_tripped = False
    kill_switch_tripped_day = None
    refused_day = None

    if not snapshot_exists and not state_exists:
        return {
            "capital": default_capital, "position": None, "strategy": "",
            "recovery_status": "clean", "kill_switch_tripped": False,
            "kill_switch_tripped_day": None, "refused_day": None,
        }

    if snapshot_exists:
        try:
            with open(snapshot_file, encoding="utf-8") as f:
                snap = json.load(f)
        except Exception as exc:
            log.warning(
                "Mainnet crash-recovery: could not read/parse snapshot %s: "
                "%s — recovery_status=ambiguous (fail-closed).",
                snapshot_file, exc,
            )
            return {
                "capital": default_capital, "position": None, "strategy": "",
                "recovery_status": "ambiguous", "kill_switch_tripped": False,
                "kill_switch_tripped_day": None, "refused_day": None,
            }

        if not isinstance(snap, dict):
            log.warning(
                "Mainnet crash-recovery: snapshot %s did not parse to a JSON "
                "object — recovery_status=ambiguous (fail-closed).",
                snapshot_file,
            )
            return {
                "capital": default_capital, "position": None, "strategy": "",
                "recovery_status": "ambiguous", "kill_switch_tripped": False,
                "kill_switch_tripped_day": None, "refused_day": None,
            }

        status = snap.get("status")
        capital = _finite_float_or_default(snap.get("capital", default_capital), default_capital)

        if status == "reconciliation_refused":
            persisted_position = snap.get("persisted_position")
            position = snap.get("position", persisted_position)
            log.warning(
                "Mainnet crash-recovery: found a PRIOR reconciliation_refused "
                "diagnostic at %s — recovery_status=refused (sticky, this "
                "restart will refuse to arm again).",
                snapshot_file,
            )
            raw_refused_day = snap.get("refused_day")
            refused_day = raw_refused_day if isinstance(raw_refused_day, str) else None
            return {
                "capital": capital,
                "position": position,
                "persisted_position": persisted_position,
                "strategy": snap.get("strategy", ""),
                "recovery_status": "refused",
                "kill_switch_tripped": False,
                "kill_switch_tripped_day": snap.get("kill_switch_tripped_day"),
                "refused_day": refused_day,
            }

        gate_status = snap.get("gate_status")
        kill_switch_tripped = bool(
            gate_status.get("kill_switch_tripped", False)
        ) if isinstance(gate_status, dict) else False
        raw_tripped_day = (
            gate_status.get("kill_switch_tripped_day")
            if isinstance(gate_status, dict) else None
        )
        kill_switch_tripped_day = (
            raw_tripped_day if isinstance(raw_tripped_day, str) else None
        )

        position = snap.get("position", None)
        # No ordered end: the last snapshot may predate a fill (T37), so its
        # flat position is unknown; both reconcile paths refuse to arm on it.
        unordered_end = status in ("running", "starting") and position is None
        if unordered_end:
            log.warning(
                "Crash-recovery: snapshot %s is from a session that did not end "
                "in order (status=%r); its flat position is unknown, not flat.",
                snapshot_file, status,
            )
        if not (status == "offline" and position is None):
            # `None` is deliberately excluded: the publisher ALWAYS writes a
            # `status` field, so a status-less dict snapshot is never a
            # legitimately-produced file (foreign/corrupt write) and must
            # not be whitelisted into "loaded" — round-2 forensic fix (F4).
            recognized = status in ("running", "offline", "starting")
            if not recognized and position is None:
                log.warning(
                    "Mainnet crash-recovery: snapshot %s has unrecognized "
                    "status=%r and no usable position — recovery_status="
                    "ambiguous (fail-closed).",
                    snapshot_file, status,
                )
                return {
                    "capital": capital, "position": None,
                    "strategy": snap.get("strategy", ""),
                    "recovery_status": "ambiguous",
                    "kill_switch_tripped": kill_switch_tripped,
                    "kill_switch_tripped_day": kill_switch_tripped_day,
                    "refused_day": None,
                }
            _foreign = snap.get("foreign_position")
            return {
                "capital": capital,
                "position": position,
                "strategy": snap.get("strategy", ""),
                "recovery_status": "loaded",
                "kill_switch_tripped": kill_switch_tripped,
                "kill_switch_tripped_day": kill_switch_tripped_day,
                "refused_day": None,
                **({"unordered_end": True} if unordered_end else {}),
                **({"foreign_position": _foreign} if isinstance(_foreign, dict) and _foreign else {}),
            }
        # status == "offline" and position is None: fall through to the
        # state_file branch below, exactly like the paper reader does.
        log.info(
            "Mainnet crash-recovery: offline snapshot has no position; "
            "falling back to persisted state file %s",
            state_file,
        )

    if state_exists:
        try:
            with open(state_file, encoding="utf-8") as f:
                state = json.load(f)
        except Exception as exc:
            log.warning(
                "Mainnet crash-recovery: could not read/parse state file %s: "
                "%s — recovery_status=ambiguous (fail-closed).",
                state_file, exc,
            )
            return {
                "capital": default_capital, "position": None, "strategy": "",
                "recovery_status": "ambiguous", "kill_switch_tripped": False,
                "kill_switch_tripped_day": None, "refused_day": None,
            }
        if not isinstance(state, dict):
            log.warning(
                "Mainnet crash-recovery: state file %s did not parse to a "
                "JSON object — recovery_status=ambiguous (fail-closed).",
                state_file,
            )
            return {
                "capital": default_capital, "position": None, "strategy": "",
                "recovery_status": "ambiguous", "kill_switch_tripped": False,
                "kill_switch_tripped_day": None, "refused_day": None,
            }
        capital = _finite_float_or_default(state.get("capital", default_capital), default_capital)
        _foreign = state.get("foreign_position")
        return {
            "capital": capital,
            "position": state.get("position", None),
            "strategy": state.get("strategy", ""),
            "recovery_status": "loaded",
            **({"foreign_position": _foreign} if isinstance(_foreign, dict) and _foreign else {}),
            # Propagate the sticky kill-switch signal already computed from
            # the offline snapshot's gate_status (round-2 forensic fix, F2)
            # — a graceful /stop after a trip must not lose the trip when
            # the reader falls through to the state file.
            "kill_switch_tripped": kill_switch_tripped,
            "kill_switch_tripped_day": kill_switch_tripped_day,
            "refused_day": None,
        }

    # snapshot existed (offline, no position) but no state_file exists — a
    # legitimately-classified prior graceful shutdown with nothing further
    # to load. Not "clean" (a file WAS read successfully) — "loaded" with
    # position=None, matching `_read_crash_recovery_state`'s equivalent path.
    return {
        "capital": capital,
        "position": None,
        "strategy": snap.get("strategy", ""),
        "recovery_status": "loaded",
        # Same propagation as above (round-2 forensic fix, F2).
        "kill_switch_tripped": kill_switch_tripped,
        "kill_switch_tripped_day": kill_switch_tripped_day,
        "refused_day": None,
    }


def _prior_session_incomplete_reason(persisted_state: dict) -> Optional[str]:
    """What the prior session left unconfirmed: close in flight or a marker."""
    reason = persisted_state.get("result_incomplete_reason")
    position = persisted_state.get("position")
    if not reason and isinstance(position, dict) and position.get("unconfirmed_exit"):
        reason = str(position.get("exit_reason") or "unconfirmed_exit")
    if not reason:
        pending = persisted_state.get("pending_exit")
        if isinstance(pending, dict) and pending:
            reason = f"close_in_flight:{pending.get('reason') or 'unconfirmed'}"
    return str(reason) if reason else None


def _reconcile_paper_state(
    strategy: Any,
    persisted_state: dict,
    portfolio_position: Optional[dict] = None,
) -> dict:
    """Reconcile persisted paper state against the Nautilus portfolio state.

    Implements position-reconciliation spec § "Explicit Policy for Each
    Reconciliation Outcome — No Silent Divergence" (4 cases) and § "Reconciliation
    Leaves Re-Entry Gate State Consistent (A+C Invariant)".

    `portfolio_position` is the live portfolio's position view at this point in
    startup. In production this parameter is always `None` (flat) for the
    Sandbox `SimulatedExchange`: it always boots FLAT (fresh exchange,
    `starting_balances`, no position persistence across process restarts —
    ADR-C). The parameter exists (rather than hardcoding flat) so the four
    reconciliation cases are independently testable and so a future non-Sandbox
    exec client (testnet/real) can supply a real portfolio read without
    changing this function's contract.

    `resume_tracking` is intentionally NOT offered as a configurable policy for
    the Sandbox path: a resumed position would be a phantom with no backing
    Nautilus `Position` object, so reduce-only exit orders would have nothing
    to reduce and capital/PnL accounting would silently diverge from the
    exchange — exactly the failure mode this reconciliation step exists to
    prevent. The "resume" branch below only fires when `portfolio_position` is
    explicitly supplied and matches — which cannot happen against a real
    Sandbox boot, but is exercised by tests to prove the branch logic is sound
    for a future non-Sandbox exec client.

    Returns a dict describing the reconciliation outcome for the next snapshot
    write (`reconciliation` field).
    """
    log = logging.getLogger(__name__)
    persisted_position = persisted_state.get("position")
    persisted_capital = persisted_state.get("capital")
    persisted_foreign = persisted_state.get("foreign_position")
    if isinstance(persisted_foreign, dict) and persisted_foreign:
        log.warning(
            "reconciliation: prior session left a position opened by hand "
            "untouched (%s %.6f); the bot starts flat and does not adopt it.",
            persisted_foreign.get("side"),
            float(persisted_foreign.get("qty") or 0.0),
        )
    else:
        persisted_foreign = None
    portfolio_state = "FLAT" if portfolio_position is None else "OPEN"
    prior_incomplete = _prior_session_incomplete_reason(persisted_state)
    if prior_incomplete:
        log.warning(
            "reconciliation: PRIOR SESSION ENDED WITH AN UNCONFIRMED CLOSE "
            "(%s) — persisted=%s, portfolio=%s; the close may have filled "
            "afterwards and the prior result stays incomplete until the venue "
            "trades explain it.",
            prior_incomplete, persisted_position, portfolio_state,
        )

    if persisted_position is None and portfolio_position is None:
        # Case 1: no persisted state / flat, portfolio flat — fresh start, no-op.
        log.info("reconciliation: fresh start — no prior state")
        strategy.reconcile_flat_restart(persisted_capital=persisted_capital)
        outcome_name = "fresh_start"
    elif persisted_position is not None and portfolio_position is not None:
        # Case 2: persisted matches portfolio — resume tracking.
        log.info("reconciliation: resume open position — persisted matches portfolio")
        strategy.reconcile_resume(portfolio_position)
        outcome_name = "resume"
    elif persisted_position is not None and portfolio_position is None:
        # Case 3: persisted open, portfolio flat — flat-restart (the only safe
        # policy against a Sandbox that cannot back a phantom position).
        log.warning(
            "reconciliation: MISMATCH — persisted=%s, portfolio=FLAT — "
            "applying policy: flat_restart",
            persisted_position,
        )
        strategy.reconcile_flat_restart(persisted_capital=persisted_capital)
        outcome_name = "flat_restart"
    else:
        # Case 4: no persisted state, portfolio shows open — anomaly. Safe
        # policy applied (flat-restart); never silently adopt the unexpected
        # portfolio position as authoritative.
        log.warning(
            "reconciliation: ANOMALY — no persisted state, portfolio shows open — "
            "applying policy: flat_restart"
        )
        strategy.reconcile_flat_restart(persisted_capital=persisted_capital)
        outcome_name = "flat_restart"

    if prior_incomplete:
        try:
            strategy._native_result_incomplete_reason = prior_incomplete
        except Exception:
            pass
    outcome = {
        "outcome": outcome_name,
        "persisted_position": persisted_position,
        "portfolio": portfolio_state,
        **({"prior_result_incomplete_reason": prior_incomplete}
           if prior_incomplete else {}),
        **({"prior_foreign_position": persisted_foreign}
           if persisted_foreign else {}),
    }
    if persisted_foreign:
        try:
            strategy.__dict__["_prior_session_foreign_position"] = dict(persisted_foreign)
        except Exception:
            pass

    # A+C invariant: for flat outcomes the strategy MUST be flat; for resume,
    # _current_position is set but _pending_native_exit must still be None.
    # NOTE: this is enforced with an explicit RuntimeError (not `assert`) because
    # this is a fidelity-critical unattended node that may run under `python -O`,
    # which silently strips bare asserts — defense-in-depth must not vanish.
    violations: list[str] = []
    if strategy._pending_native_exit is not None:
        violations.append("_pending_native_exit is not None")
    if strategy._pending_native_exit_reason is not None:
        violations.append("_pending_native_exit_reason is not None")
    if outcome_name != "resume":
        if strategy._current_position is not None:
            violations.append("_current_position is not None")
        if strategy._native_open_trade is not None:
            violations.append("_native_open_trade is not None")
    if violations:
        raise RuntimeError(
            f"A+C reconciliation invariant violated for outcome={outcome_name!r}: "
            f"{'; '.join(violations)}"
        )

    log.info(
        "reconciliation decision: outcome=%s persisted=%s portfolio=%s",
        outcome["outcome"], outcome["persisted_position"], outcome["portfolio"],
    )
    return outcome


class RealReconciliationRefusedError(RuntimeError):
    """Raised by `_reconcile_real_state` on the mainnet lane whenever the
    startup state cannot be SAFELY resolved without risking silent capital
    loss: either a persisted open position exists on restart (mid-trade
    restart territory) or the pre-run portfolio read reports an open position
    with no persisted state (anomaly). In both cases this function refuses to
    arm the strategy for signal evaluation — the caller (main()) MUST NOT
    proceed to `node.run()` when this is raised; it must log, persist a
    best-effort diagnostic snapshot, and hard-exit instead."""


def _read_real_portfolio_position(
    node: Any, instrument_id: Any, *, raise_on_error: bool = False
) -> Optional[dict]:
    """Best-effort read of the real venue portfolio position for `instrument_id`.

    `raise_on_error` (WU-F fix, G2): by default this function NEVER raises (a
    read error returns None, so a boot-time reconcile can apply its policy
    without crashing). But the POST-connect Case-1 check must distinguish a
    genuine "confirmed flat" from a "read failed" — a swallowed error reported
    as flat is a FALSE ASSURANCE to the operator. When `raise_on_error=True`
    the read propagates the underlying exception so the caller can classify it
    as a read failure (warn, do not claim flat) rather than a positive flat.

    IMPORTANT LIMITATION (root cause behind the mainnet refuse-to-arm policy):
    this is called BEFORE `node.run()`, and Nautilus's venue/account
    reconciliation only populates `node.portfolio` from the real exchange
    AFTER `node.run()` starts the engine and connects. At the call site used
    by `_reconcile_real_state`, this function's read is therefore NOT a
    trustworthy signal of the true venue state — it will read flat (None)
    even when a real position is genuinely open on the exchange. This is why
    `_reconcile_real_state` no longer treats a None result here as "confirmed
    flat" when a persisted position exists (see that function's docstring).

    Returns None when the portfolio reports flat, when no portfolio is
    available yet, or on ANY read error. Returns
    {"side": "LONG"|"SHORT", "qty": float, "avg_price": float} when the
    (currently unreliable, pre-run) read reports an open position.

    This function intentionally never raises — a portfolio-read failure at
    boot must not crash the process before `_reconcile_real_state` has a
    chance to apply its documented policy. It does NOT flatten anything on
    the venue and does NOT decide the reconciliation outcome by itself.
    """
    log = logging.getLogger(__name__)
    try:
        cache = getattr(node, "cache", None)
        if cache is None:
            raise RuntimeError("venue position cache unavailable")
        from nautilus_trader.model.position import Position
        positions = cache.positions_open(instrument_id=instrument_id)
        for pos in positions:
            if type(pos) is not Position or pos.instrument_id != instrument_id:
                raise TypeError("invalid venue position returned by cache")
            signed_qty = float(pos.signed_qty)
            if not math.isfinite(signed_qty):
                raise ValueError("non-finite venue position quantity")
            if signed_qty != 0:
                return {"side": "LONG" if signed_qty > 0 else "SHORT",
                        "qty": abs(signed_qty), "avg_price": float(pos.avg_px_open)}
        return None
    except Exception as exc:
        if raise_on_error:
            # G2 post-connect path: propagate so the caller can report a READ
            # FAILURE (warn) instead of misclassifying it as a confirmed flat.
            raise
        log.warning("Could not read real portfolio position: %s — treating as unknown/flat", exc)
        return None


_account_status_errors: set[tuple[type, str]] = set()


def _read_real_account_status(strategy: Any, instrument_id: Any) -> Optional[dict]:
    """Best-effort read of the REAL venue account balance/equity (mainnet hardening
    Item 2 — real venue balance vs internal ledger).

    Reads `strategy.portfolio.account(venue)` (the Nautilus `Strategy.portfolio`
    property, only meaningful inside a running kernel) and, when available,
    `portfolio.equity(venue)` for the mark-to-market figure. Returns
    ``{"balance": float, "equity": float}`` on success.

    Returns None — NEVER raises — when the portfolio/account is unavailable,
    the venue is unknown, or any read produces a non-finite value. Callers
    MUST treat None as "fall back to the internal ledger"; this function must
    never be trusted to fabricate a venue balance.

    IMPORTANT LIMITATION (same as `_read_real_portfolio_position` above): when
    called BEFORE `node.run()`, Nautilus has not yet connected/reconciled the
    venue account, so this will typically and correctly return None — that is
    an honest "not yet known", not "zero balance".
    """
    log = logging.getLogger(__name__)
    try:
        portfolio = getattr(strategy, "portfolio", None)
        if portfolio is None or instrument_id is None:
            return None
        venue = getattr(instrument_id, "venue", None)
        if venue is None:
            return None
        account = portfolio.account(venue)
        if account is None:
            return None
        currency = getattr(account, "base_currency", None)
        if currency is None:
            from nautilus_trader.model.objects import Currency
            currency = Currency.from_str("USDT")
        balance_money = account.balance_total(currency)
        if balance_money is None:
            return None
        balance = float(balance_money.as_double())
        equity_money = None
        try:
            equity_money = portfolio.equity(venue)
        except Exception:
            equity_money = None
        if isinstance(equity_money, dict):
            equity_money = equity_money.get(currency)
        equity = float(equity_money.as_double()) if equity_money is not None else balance
        if not (math.isfinite(balance) and math.isfinite(equity)):
            return None
        return {"balance": balance, "equity": equity}
    except Exception as exc:
        error = (type(exc), str(exc))
        if error not in _account_status_errors:
            _account_status_errors.add(error)
            log.warning(
                "Could not read REAL venue account status: %s — falling back to internal ledger",
                exc,
            )
        return None


def _decide_post_connect_position_check(
    reconciliation: Optional[dict],
    current_position: Any,
    venue_position: Optional[dict],
    read_error: bool = False,
) -> dict:
    """Pure decision function for the G2 post-connect venue-position
    verification (RONDA 2 re-audit — LIVE-ONLY, testnet-exec/mainnet-exec).

    CLOSES THE CASE-1 FAIL-OPEN: `_reconcile_real_state`/`_reconcile_testnet_state`
    arm "fresh_start" whenever BOTH `persisted_state["position"]` is None AND the
    PRE-`node.run()` portfolio read is None — but that pre-run read is
    documented as unreliable (Nautilus has not yet connected/reconciled the
    venue at that call site, see `_read_real_portfolio_position`). If the
    process crashed before a just-opened position was ever snapshotted (or the
    snapshot was lost, or a position was opened out-of-band), `persisted=None`
    while a real venue position is genuinely open — Case-1 arms fresh and a
    NEW entry can stack on top of it. This function is the decision half of
    the fix: it is fed a POST-`node.run()` (i.e. actually reliable) venue read
    and decides whether the fresh_start arm must now be walked back.

    Args:
        reconciliation: the dict returned by `_reconcile_real_state`/
            `_reconcile_testnet_state` (has an `"outcome"` key). None-safe.
        current_position: `strategy._current_position` at check time — when
            not None, the strategy IS already tracking a position (e.g. it
            opened one itself after arming), so there is nothing "untracked"
            to react to regardless of what the venue read shows.
        venue_position: the POST-connect `_read_real_portfolio_position(...)`
            result — None (flat) or {"side", "qty", "avg_price"} (open).
        read_error: True when the post-connect venue read itself failed/was
            unavailable (NOT the same as `venue_position is None`, which is a
            successful "confirmed flat" read).

    Returns a dict with at least `"action"` in {"noop", "warn", "block"}:
      - "noop"/"not_fresh_start": reconciliation outcome was not "fresh_start"
        (mid-trade resume/refuse-to-arm paths already handle their own state
        correctly; this check only exists to close the fresh_start blind spot).
      - "noop"/"position_tracked": the strategy already tracks a position —
        nothing untracked to block.
      - "warn"/"venue_read_unavailable": the post-connect read itself failed.
        Best-effort: a read failure ALONE must never block a running node —
        only a POSITIVELY CONFIRMED untracked open position may block.
      - "noop"/"confirmed_flat": the post-connect read positively confirms the
        venue is flat — Case-1 was correct, nothing to do.
      - "block"/"untracked_open_position": the post-connect read positively
        confirms an OPEN venue position while the strategy tracks none —
        THE fail-open this function exists to close. `venue_position` is
        included in the returned dict for the caller's CRITICAL log/gate trip.

    Deliberately conservative in the opposite direction too: this function
    never recommends auto-flattening the untracked position (same principle
    as the mainnet refuse-to-arm policy — never silently act on an ambiguous
    real position). It only recommends blocking NEW entries; a human operator
    must reconcile/flatten manually.
    """
    if reconciliation is None or reconciliation.get("outcome") != "fresh_start":
        return {"action": "noop", "reason": "not_fresh_start"}
    if current_position is not None:
        return {"action": "noop", "reason": "position_tracked"}
    if read_error:
        return {"action": "warn", "reason": "venue_read_unavailable"}
    if venue_position is None:
        return {"action": "noop", "reason": "confirmed_flat"}
    return {
        "action": "block",
        "reason": "untracked_open_position",
        "venue_position": venue_position,
    }


def _run_post_connect_position_check(
    node: Any,
    strategy: Any,
    instrument_id: Any,
    reconciliation: Optional[dict],
) -> None:
    """One-shot, POST-`node.run()` venue-position verification (G2, RONDA 2
    re-audit — LIVE-ONLY: testnet-exec/mainnet-exec). Closes the Case-1
    fail-open documented on `_decide_post_connect_position_check` above.

    THREAD-SAFETY (mandatory): this function reads `node.portfolio` (owned by
    the Nautilus kernel's event loop) and, on a confirmed untracked open
    position, MUTATES `ExecutionGate.enabled`/`_tripped` — both must happen on
    the engine's OWN event-loop thread. Callers MUST schedule this via
    `node.kernel.loop.call_soon_threadsafe(...)`, never call it directly from
    `_PublisherThread` (the same discipline already documented on
    `_PublisherThread._reanchor_kill_switch_baseline` and used by
    `_FlattenFileWatcherThread`). It is intentionally a bare module-level
    function (not a bound method) so it stays trivially unit-testable without
    constructing a real event loop.

    Best-effort / never raises to the caller: every internal step is
    try/except-isolated so a failure here can never crash the running node.
    The resulting decision dict is written to `strategy._post_connect_position_alert`
    (best-effort attribute set) so `_PublisherThread` can surface it read-only
    in the next snapshot for the operator/cockpit — this function does not
    write the snapshot itself.

    FAIL-CLOSED on "block": disables new entries by tripping the
    `ExecutionGate` exactly like `check_daily_loss_and_maybe_trip` does
    (`enabled = False`, `_tripped = True`) — `allow_exit` still permits a
    manual flatten despite `_tripped` (see `ExecutionGate.allow_exit`'s
    docstring), so this does NOT block the operator's panic-button flatten
    path; it only blocks NEW entries. Never auto-flattens the untracked
    position itself (see `_decide_post_connect_position_check`'s docstring).

    NEEDS-LIVE-EVIDENCE: the caller schedules this the first time it observes
    `node.is_running` True on a real lane (see `_PublisherThread._build_snapshot`)
    — the best available proxy at this call site for "Nautilus has finished
    venue reconciliation". The exact timing of when Nautilus's real venue
    reconciliation completes relative to `is_running` flipping True has not
    been independently verified against a live venue; if reconciliation
    genuinely lags `is_running`, this one-shot check could still read a
    stale/pre-reconcile portfolio and wrongly report "confirmed_flat". That
    residual timing gap is NOT closed here and needs empirical validation
    against a real testnet session (same category as the other Default-B
    deferred items documented across this module).
    """
    log = logging.getLogger(__name__)

    read_error = False
    try:
        # raise_on_error=True (G2 WU-F fix): _read_real_portfolio_position
        # otherwise swallows EVERY read error into None, which the decision
        # function classifies as "confirmed_flat" — a FALSE ASSURANCE from a
        # check whose whole job is catching an untracked open position. Propagate
        # so a genuine read failure is reported as read_error (warn, never claim
        # flat, never block).
        venue_position = _read_real_portfolio_position(
            node, instrument_id, raise_on_error=True
        )
    except Exception as exc:
        log.warning("Post-connect venue-position check: venue read failed: %s", exc)
        venue_position = None
        read_error = True

    try:
        current_position = getattr(strategy, "_current_position", None)
        decision = _decide_post_connect_position_check(
            reconciliation, current_position, venue_position, read_error=read_error,
        )
    except Exception as exc:
        log.warning("Post-connect venue-position check: decision step failed: %s", exc)
        decision = {"action": "warn", "reason": "decision_error"}

    action = decision.get("action")
    if action == "block":
        try:
            gate = getattr(getattr(strategy, "_config", None), "execution_gate", None)
            if gate is not None:
                gate.enabled = False
                gate._tripped = True
                log.critical(
                    "POST-CONNECT VENUE CHECK: node armed as fresh_start but an "
                    "OPEN, UNTRACKED real venue position was found AFTER connect "
                    "(strategy._current_position is None): %s. Execution gate "
                    "BLOCKED (enabled=False, tripped=True) — refusing new "
                    "entries. This is NOT auto-flattened — manual operator "
                    "reconciliation of the real venue position is required.",
                    decision.get("venue_position"),
                )
            else:
                log.critical(
                    "POST-CONNECT VENUE CHECK: node armed as fresh_start but an "
                    "OPEN, UNTRACKED real venue position was found AFTER connect: "
                    "%s — but this strategy has NO execution_gate configured, so "
                    "no automatic new-entry block could be applied. IMMEDIATE "
                    "manual operator reconciliation of the real venue position "
                    "is required.",
                    decision.get("venue_position"),
                )
        except Exception as exc:
            log.warning(
                "Post-connect venue-position check: failed to block the "
                "execution gate after detecting an untracked open position: %s",
                exc,
            )
    elif action == "warn" and decision.get("reason") == "venue_read_unavailable":
        log.warning(
            "Post-connect venue-position check: the post-connect real venue "
            "read was not (yet) available — a read failure alone never blocks "
            "the fresh_start arm decision."
        )

    try:
        strategy._post_connect_position_alert = decision
    except Exception:
        pass


def _derive_connection_status(
    node: Any, freshness_tracker: Any, now_ms: float
) -> tuple[bool, bool, Optional[float]]:
    """Derive (connected, data_stale, last_data_ts) for account_status (mainnet
    hardening Item 3 — connected must reflect real data-feed freshness, not
    just kernel liveness).

    `connected` = kernel running AND (fresh data OR no freshness signal
    available yet). This means a WS reconnect (stale aggTrade feed) flips
    `connected` to False even while the Nautilus kernel is technically still
    running — the honest signal the cockpit needs.

    Falls back to `node.is_running` alone when no `freshness_tracker` is
    supplied (e.g. backtest-style strategy stand-ins, or before the tracker
    has ever been touched) — documented degradation, never a fabricated
    "fresh" signal. Fails closed (False/False/None) on any read error.
    """
    running = False
    try:
        if node is not None:
            running = bool(node.is_running)
    except Exception:
        running = False

    data_stale = False
    last_data_ts: Optional[float] = None
    try:
        if freshness_tracker is not None:
            age_s = freshness_tracker.get_age_seconds("aggTrade", now_ms)
            if age_s is not None:
                last_data_ts = now_ms - age_s * 1000.0
                data_stale = not freshness_tracker.is_fresh("aggTrade", now_ms)
            # else: tracker present but never touched yet — no freshness signal
            # to report; do not fabricate data_stale=True at boot.
    except Exception:
        data_stale = False
        last_data_ts = None

    connected = running and not data_stale
    return connected, data_stale, last_data_ts


def _resolve_session_start_equity(
    strategy: Any, instrument_id: Any, initial_capital: float, lane: str
) -> float:
    """Seed `ExecutionGate.session_start_equity` — the kill-switch baseline —
    from the operator-supplied `initial_capital` (mainnet hardening JD fix,
    supersedes the original Item 2 design).

    HONESTY CORRECTION: this function used to attempt a REAL venue equity
    read here (via `_read_real_account_status`) before falling back to
    `initial_capital`. That was a GUARANTEED no-op at this call site: it runs
    BEFORE `node.run()`, and Nautilus only populates the portfolio/account
    from venue reconciliation AFTER the kernel connects — so the "real" read
    always returned None and every session silently fell back anyway. Worse,
    even a correct real-equity baseline here would NOT have made the
    kill-switch measure real equity: `YAMLSignalStrategy.allow_entry` calls
    `ExecutionGate.allow_entry(current_equity=self._native_current_equity,
    ...)` — the internal ledger, not a venue read — so the comparison itself
    never used real equity regardless of this baseline. The per-run
    `log.warning` this used to emit was therefore misleading noise dressed
    up as risk telemetry, not an actual signal of a problem.

    `strategy`/`instrument_id` are accepted (unused) to keep the call sites
    in `main()` unchanged and to preserve this function's role as the single
    documented seam for the deferred follow-up below.

    UPDATE (G6-b, then DISABLED in JD RONDA 2): a venue-equity re-anchor of
    `ExecutionGate.session_start_equity` was briefly wired via
    `_PublisherThread._reanchor_kill_switch_baseline`. It is now DISABLED and
    NOT scheduled — it was a frame-mixing hazard: it moved
    `session_start_equity` into the VENUE frame while the daily-loss check still
    subtracts `_native_current_equity` (the internal `--capital`-frame ledger),
    so a testnet faucet balance (venue >> capital) tripped the switch instantly
    and stickily, and venue < capital lowered protection. The scheduling in
    `_PublisherThread._build_snapshot` is neutered (`_kill_switch_reanchor_attempted`
    is forced True) and `_reanchor_kill_switch_baseline` /
    `ExecutionGate.reanchor_session_start_equity` are retained only as DORMANT,
    UNCALLED code documenting the deferred design — do NOT re-wire them without
    also re-seeding `current_equity` into the venue frame AND validating against
    a real testnet session. The operator-`initial_capital` baseline (frame-
    consistent with `_native_current_equity`) is the fail-safe default.

    DEFERRED FOLLOW-UP (still not built): part (2) — routing `allow_entry`'s
    `current_equity` argument through a live real-venue read instead of
    `_native_current_equity` — remains a follow-up. That would require
    re-architecting the entry-time read path itself (not just the baseline)
    onto the engine thread, and can only be validated empirically against
    real testnet/mainnet fills — not by unit tests alone. `lane` is kept for
    the log message ("TESTNET-EXEC" | "MAINNET").
    """
    log = logging.getLogger(__name__)
    log.info(
        "%s kill-switch baseline session_start_equity=%.4f seeded from the "
        "operator-supplied initial_capital (real-venue-equity anchoring is a "
        "documented deferred follow-up — see function docstring).",
        lane, initial_capital,
    )
    return initial_capital


def _today_utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _resolve_vanished_position_result(
    lane: str,
    exc_cls: type,
    strategy: Any,
    persisted_state: dict,
    declared_result_usdt: Optional[float],
    ledger: Optional[Any],
    today: str,
    persisted_position: Any,
) -> dict:
    """Refuse a vessel-gone unknown result for today unless it was declared.

    Returns extra outcome fields when the operator declared the result or the
    refusal was from a prior UTC day (so the next day works without editing
    files).
    """
    log = logging.getLogger(__name__)
    if declared_result_usdt is not None:
        try:
            if isinstance(declared_result_usdt, bool):
                raise ValueError("bool is not a result")
            value = float(declared_result_usdt)
            if not math.isfinite(value):
                raise ValueError("result must be finite")
        except (TypeError, ValueError) as exc:
            raise exc_cls(
                f"{lane} invalid declared daily result: {declared_result_usdt!r} "
                "(must be a finite number of USDT)"
            ) from exc
        if ledger is not None:
            incident_key = "vanished:" + today + ":" + json.dumps(
                persisted_position, sort_keys=True, default=str,
            )
            try:
                effective = ledger.declare_result(
                    value, vanished_position=True, incident_key=incident_key,
                )
            except Exception as exc:
                raise exc_cls(
                    f"{lane} could not record the declared daily result in the "
                    f"daily-loss ledger: {exc}"
                ) from exc
            if (
                effective == 0.0
                and getattr(ledger, "unresolved_result_day", None) is not None
            ):
                log.warning(
                    "%s: persisted open position %s was already declared for "
                    "this incident; the declaration was not booked again. The "
                    "unresolved-result mark for %s is kept because it may stand "
                    "for another real loss; declare that loss separately with "
                    "--declare-daily-result on the next start.",
                    lane, persisted_position, ledger.unresolved_result_day,
                )
                return {"declared_result_usdt": value}
        log.warning(
            "%s: persisted open position %s is gone (portfolio read FLAT); "
            "operator declared the realized result=%s USDT — arming with the "
            "declared result in the daily-loss ledger.",
            lane, persisted_position, value,
        )
        return {"declared_result_usdt": value}

    unresolved_day = None
    if ledger is not None:
        try:
            unresolved_day = ledger.unresolved_result_day
        except Exception:
            unresolved_day = None
    if isinstance(unresolved_day, str) and unresolved_day < today:
        log.warning(
            "%s: persisted open position %s is gone and its realized result was "
            "unknown for a prior UTC day (%s); the refusal was day-scoped — "
            "arming fresh for %s.",
            lane, persisted_position, unresolved_day, today,
        )
        return {}
    refused_day = persisted_state.get("refused_day")
    if ledger is None and isinstance(refused_day, str) and refused_day < today:
        log.warning(
            "%s: persisted open position %s is gone; a prior UTC day (%s) "
            "refused the unknown result — arming fresh for %s.",
            lane, persisted_position, refused_day, today,
        )
        return {}
    if ledger is not None:
        try:
            ledger.mark_unresolved_result(today)
        except Exception as exc:
            raise exc_cls(
                f"{lane} unknown realized result: persisted open position is gone "
                f"and marking the refused UTC day failed ({exc})"
            ) from exc
    raise exc_cls(
        f"{lane} unknown realized result: persisted open position {persisted_position} "
        f"is gone (portfolio read FLAT) and its realized result is unknown. "
        f"Refusing to arm for UTC day {today} unless the operator passes "
        "--declare-daily-result <USDT> with the result."
    )


def _apply_declaration_during_reconcile(
    strategy: Any,
    ledger: Optional[Any],
    declared_result_usdt: Optional[float],
    outcome_extra: dict,
) -> bool:
    """Apply a non-vanished declaration after reconciliation accepted it."""
    if declared_result_usdt is None:
        return False
    if "declared_result_usdt" in outcome_extra:
        return True
    if ledger is None:
        return False
    had_mark = getattr(ledger, "unresolved_result_day", None) is not None
    try:
        if isinstance(declared_result_usdt, bool):
            raise ValueError("bool is not a result")
        value = float(declared_result_usdt)
        if not math.isfinite(value):
            raise ValueError("result must be finite")
        ledger.declare_result(value)
        if had_mark:
            outcome_extra["declared_result_usdt"] = value
            return True
    except Exception:
        return False
    return False


def _clear_prior_incomplete_after_declaration(
    strategy: Any, declaration_given: bool, prior_incomplete: Any,
) -> None:
    if not declaration_given or not prior_incomplete:
        return
    try:
        if getattr(strategy, "_native_result_incomplete_reason", None):
            strategy._native_result_incomplete_reason = None
    except Exception:
        pass


def _reconcile_real_state(
    strategy: Any,
    persisted_state: dict,
    portfolio_position: Optional[dict] = None,
    *,
    declared_result_usdt: Optional[float] = None,
    daily_loss_ledger: Optional[Any] = None,
    today: Optional[str] = None,
) -> dict:
    """Reconcile persisted state for the mainnet lane (fail-closed).

    Day-scoped guards:
      - `recovery_status` "ambiguous" always refuses; "refused" refuses unless
        its persisted `refused_day` is a PRIOR UTC day.
      - `kill_switch_tripped` refuses while its `kill_switch_tripped_day` is
        missing/today/future; a trip from a PRIOR UTC day arms fresh (operator
        can work the next day without editing files).
      - A persisted open position with a FLAT portfolio read means its result
        realized while no process was alive and is unknown: refuse for that UTC
        day unless the operator passed `declared_result_usdt` (recorded in the
        ledger as declared). A prior UTC day's refusal expires at midnight.
    """
    log = logging.getLogger(__name__)
    ledger = daily_loss_ledger
    if today:
        today_day = today
    elif ledger is not None:
        try:
            today_day = str(ledger.utc_day_for_ts(None))
        except Exception:
            today_day = _today_utc_day()
    else:
        today_day = _today_utc_day()

    recovery_status = (
        "ambiguous" if persisted_state.get("unordered_end")
        else persisted_state.get("recovery_status")
    )
    if recovery_status in ("refused", "ambiguous"):
        refused_day = persisted_state.get("refused_day")
        if (
            recovery_status == "refused"
            and isinstance(refused_day, str)
            and refused_day < today_day
        ):
            log.info(
                "real reconciliation: prior refused diagnostic from UTC day %s "
                "is day-scoped; arming for %s.", refused_day, today_day,
            )
        else:
            log.warning(
                "real reconciliation: REFUSING TO ARM — recovery_status=%s "
                "(sticky prior refusal or unverifiable recovery state); an "
                "operator must verify the real venue state and clear the "
                "diagnostic snapshot / start a fresh session before this node "
                "may arm.",
                recovery_status,
            )
            raise RealReconciliationRefusedError(
                f"mainnet recovery_status={recovery_status!r}: cannot positively "
                "confirm a clean slate (sticky prior refusal or "
                "corrupt/unreadable crash-recovery state) — refusing to arm."
            )

    if persisted_state.get("kill_switch_tripped"):
        trip_day = persisted_state.get("kill_switch_tripped_day")
        if isinstance(trip_day, str) and trip_day < today_day:
            log.info(
                "real reconciliation: kill switch was tripped on UTC day %s "
                "(prior day); day-scoped — arming for %s.", trip_day, today_day,
            )
        else:
            log.warning(
                "real reconciliation: REFUSING TO ARM — kill switch was tripped "
                "in a prior run of this session; a restart must not silently "
                "re-seed the daily-loss budget. This refusal is day-scoped: "
                "wait for the next UTC day (a fresh session on the same UTC "
                "day is still refused by the daily-loss ledger)."
            )
            raise RealReconciliationRefusedError(
                "mainnet kill-switch sticky: kill switch tripped in a prior "
                "session run; wait for the next UTC day (a fresh session on "
                "the same UTC day is still refused by the daily-loss ledger) "
                "— refusing to arm."
            )

    persisted_position = persisted_state.get("position")
    persisted_capital = persisted_state.get("capital")
    portfolio_state = "FLAT" if portfolio_position is None else "OPEN"
    outcome_extra: dict = {}
    prior_incomplete = _prior_session_incomplete_reason(persisted_state)
    if prior_incomplete:
        log.warning(
            "real reconciliation: PRIOR SESSION ENDED WITH AN UNCONFIRMED "
            "CLOSE (%s) — persisted=%s, portfolio=%s; the close may have "
            "filled afterwards and the prior result stays incomplete.",
            prior_incomplete, persisted_position, portfolio_state,
        )

    if persisted_position is None and portfolio_position is None:
        log.info("real reconciliation: fresh start — no prior state")
        strategy.reconcile_flat_restart(persisted_capital=persisted_capital)
        if prior_incomplete:
            try:
                strategy._native_result_incomplete_reason = prior_incomplete
            except Exception:
                pass
        outcome_name = "fresh_start"
    elif persisted_position is not None:
        if portfolio_position is not None:
            log.warning(
                "real reconciliation: REFUSING TO ARM — persisted open position=%s "
                "found on mainnet restart; the real venue position cannot be "
                "safely reconciled before node.run() (pre-run portfolio read=%s). "
                "Flatten/verify the position manually or start a fresh session.",
                persisted_position, portfolio_state,
            )
            raise RealReconciliationRefusedError(
                "mainnet mid-trade restart: real venue position cannot be safely "
                "reconciled before node.run(); refusing to arm — flatten/verify "
                "the position manually or start a fresh session."
            )
        outcome_extra = _resolve_vanished_position_result(
            "mainnet", RealReconciliationRefusedError, strategy, persisted_state,
            declared_result_usdt, ledger, today_day, persisted_position,
        )
        strategy.reconcile_flat_restart(persisted_capital=persisted_capital)
        if prior_incomplete:
            strategy._native_result_incomplete_reason = prior_incomplete
        outcome_name = "fresh_start"
    else:
        log.warning(
            "real reconciliation: REFUSING TO ARM — ANOMALY: no persisted "
            "state, but the pre-run portfolio read reports OPEN position=%s.",
            portfolio_position,
        )
        raise RealReconciliationRefusedError(
            "mainnet anomaly: no persisted state but the pre-run portfolio "
            "read reports an open position — refusing to arm until an "
            "operator verifies the real venue state."
        )

    _declaration_done = _apply_declaration_during_reconcile(
        strategy, ledger, declared_result_usdt, outcome_extra,
    )
    _clear_prior_incomplete_after_declaration(
        strategy, _declaration_done or declared_result_usdt is not None,
        prior_incomplete,
    )
    outcome = {
        "outcome": outcome_name,
        "persisted_position": persisted_position,
        "portfolio": portfolio_state,
        **outcome_extra,
    }

    violations: list[str] = []
    if strategy._pending_native_exit is not None:
        violations.append("_pending_native_exit is not None")
    if strategy._pending_native_exit_reason is not None:
        violations.append("_pending_native_exit_reason is not None")
    if strategy._current_position is not None:
        violations.append("_current_position is not None")
    if strategy._native_open_trade is not None:
        violations.append("_native_open_trade is not None")
    if violations:
        raise RuntimeError(
            f"A+C reconciliation invariant violated for outcome={outcome_name!r}: "
            f"{'; '.join(violations)}"
        )

    log.info(
        "real reconciliation decision: outcome=%s persisted=%s portfolio=%s",
        outcome["outcome"], outcome["persisted_position"], outcome["portfolio"],
    )
    return outcome


def _handle_mainnet_reconciliation(
    node: Any,
    strategy_inst: Any,
    paper_state: dict,
    instrument_id: Any,
    args: argparse.Namespace,
    snapshot_file: str,
    *,
    daily_loss_ledger: Optional[Any] = None,
) -> dict:
    """Run mainnet reconciliation; on refusal, persist a best-effort
    diagnostic snapshot and hard-exit(2) — BEFORE `node.run()` is ever called.

    Isolated from `main()`'s body (JD round-1 fix F3) so the refusal path
    (`RealReconciliationRefusedError` → diagnostic snapshot → `sys.exit(2)`)
    is directly unit-testable without building a real `TradingNode` or
    running the full startup sequence. `main()` calls this ONLY from the
    mainnet `elif` branch, strictly before `node.run()`.

    Previously this call was unwrapped in `main()`: an uncaught
    `RealReconciliationRefusedError` produced a raw traceback, `exit 1` (the
    Python default for an uncaught exception), and no diagnostic snapshot —
    leaving the cockpit with no visibility into WHY the node refused to arm.
    """
    log = logging.getLogger(__name__)
    portfolio_position = _read_real_portfolio_position(node, instrument_id)
    try:
        return _reconcile_real_state(
            strategy_inst, paper_state, portfolio_position=portfolio_position,
            declared_result_usdt=getattr(args, "declare_daily_result", None),
            daily_loss_ledger=daily_loss_ledger,
        )
    except RealReconciliationRefusedError as exc:
        log.critical(
            "MAINNET ARM REFUSED — reconciliation could not safely proceed: %s", exc
        )
        try:
            # (F1 item 3) Mirror the (possibly-open) persisted position under
            # "position" too — NOT just "persisted_position" — so a re-read
            # of this diagnostic via `_read_crash_recovery_state_mainnet`
            # still sees the open position instead of silently losing it
            # (that was the landmine: a bare `{"position": None, ...}`-shaped
            # re-read of THIS file used to be indistinguishable from a
            # genuinely fresh session). `persisted_position` is kept for
            # backward-compat/observability; the sticky refusal itself is
            # driven by `status == "reconciliation_refused"`, handled by the
            # mainnet reader/`_reconcile_real_state`'s leading guard.
            diagnostic = _sanitize_finite({
                "status": "reconciliation_refused",
                "strategy": getattr(args, "strategy", None),
                "symbol": "BTCUSDT-PERP",
                "mode": "mainnet",
                "evidence_signing": {"enabled": False, "key_id": None, "last_error": None},
                "reason": str(exc),
                "position": paper_state.get("position"),
                "persisted_position": paper_state.get("position"),
                "portfolio": "OPEN" if portfolio_position is not None else "FLAT",
                "refused_day": _today_utc_day(),
                "kill_switch_tripped_day": paper_state.get("kill_switch_tripped_day"),
                "heartbeat_ts": int(time.time() * 1000),
                "pid": os.getpid(),
                "session_id": getattr(args, "session_id", None),
            })
            os.makedirs(os.path.dirname(snapshot_file), exist_ok=True)
            _atomic_write_json(snapshot_file, diagnostic, indent=None)
        except Exception as snap_exc:
            log.warning(
                "Could not persist reconciliation-refused diagnostic snapshot: %s",
                snap_exc,
            )
        sys.exit(2)


class TestnetReconciliationRefusedError(RuntimeError):
    """Raised by `_reconcile_testnet_state` (G1/G2 defensive fix,
    fix/live-order-lifecycle-r1) whenever startup state on the --testnet-exec
    lane cannot be safely resolved automatically.

    RATIONALE (G1): --testnet-exec routes through `RTBBinanceExecClientFactory`
    against a REAL venue (Binance testnet) — unlike the paper lane's Sandbox
    `SimulatedExchange`, which always boots flat by construction (ADR-C), a
    testnet position may still be genuinely OPEN on restart. Silently
    flat-restarting a persisted open position (the paper lane's Case-3 policy)
    would abandon it on the real testnet venue with no exit order ever
    submitted. This mirrors `RealReconciliationRefusedError`'s mainnet
    posture — same leading guards (recovery_status, kill_switch_tripped),
    same Case-1-only-auto-arms policy, same Case-4-anomaly refusal — but is a
    distinct exception/function pair (not a mainnet-lane reuse) so the
    testnet-exec lane's refuse-to-arm posture is never accidentally coupled to
    (or mistaken for) the mainnet gate chain."""


def _reconcile_testnet_state(
    strategy: Any,
    persisted_state: dict,
    portfolio_position: Optional[dict] = None,
    *,
    declared_result_usdt: Optional[float] = None,
    daily_loss_ledger: Optional[Any] = None,
    today: Optional[str] = None,
) -> dict:
    """Reconcile persisted state for the --testnet-exec lane (fail-closed).

    Same day-scoped posture as `_reconcile_real_state`: kill-switch trips and
    refused diagnostics expire at the next UTC day; a vanished open position
    with an unknown result refuses for that UTC day unless declared with
    `declared_result_usdt`.
    """
    log = logging.getLogger(__name__)
    ledger = daily_loss_ledger
    if today:
        today_day = today
    elif ledger is not None:
        try:
            today_day = str(ledger.utc_day_for_ts(None))
        except Exception:
            today_day = _today_utc_day()
    else:
        today_day = _today_utc_day()

    recovery_status = (
        "ambiguous" if persisted_state.get("unordered_end")
        else persisted_state.get("recovery_status")
    )
    if recovery_status in ("refused", "ambiguous"):
        refused_day = persisted_state.get("refused_day")
        if (
            recovery_status == "refused"
            and isinstance(refused_day, str)
            and refused_day < today_day
        ):
            log.info(
                "testnet-exec reconciliation: prior refused diagnostic from UTC "
                "day %s is day-scoped; arming for %s.", refused_day, today_day,
            )
        else:
            log.warning(
                "testnet-exec reconciliation: REFUSING TO ARM — recovery_status=%s "
                "(sticky prior refusal or unverifiable recovery state); an "
                "operator must verify the testnet venue state and clear the "
                "diagnostic snapshot / start a fresh session before this node "
                "may arm.",
                recovery_status,
            )
            raise TestnetReconciliationRefusedError(
                f"testnet-exec recovery_status={recovery_status!r}: cannot "
                "positively confirm a clean slate (sticky prior refusal or "
                "corrupt/unreadable crash-recovery state) — refusing to arm."
            )

    if persisted_state.get("kill_switch_tripped"):
        trip_day = persisted_state.get("kill_switch_tripped_day")
        if isinstance(trip_day, str) and trip_day < today_day:
            log.info(
                "testnet-exec reconciliation: kill switch was tripped on UTC day "
                "%s (prior day); day-scoped — arming for %s.", trip_day, today_day,
            )
        else:
            log.warning(
                "testnet-exec reconciliation: REFUSING TO ARM — kill switch was "
                "tripped in a prior run of this session; a restart must not "
                "silently re-seed the daily-loss budget. This refusal is "
                "day-scoped: wait for the next UTC day (a fresh session on the "
                "same UTC day is still refused by the daily-loss ledger)."
            )
            raise TestnetReconciliationRefusedError(
                "testnet-exec kill-switch sticky: kill switch tripped in a prior "
                "session run; wait for the next UTC day (a fresh session on the "
                "same UTC day is still refused by the daily-loss ledger) — "
                "refusing to arm."
            )

    persisted_position = persisted_state.get("position")
    persisted_capital = persisted_state.get("capital")
    portfolio_state = "FLAT" if portfolio_position is None else "OPEN"
    outcome_extra: dict = {}
    prior_incomplete = _prior_session_incomplete_reason(persisted_state)
    if prior_incomplete:
        log.warning(
            "testnet-exec reconciliation: PRIOR SESSION ENDED WITH AN "
            "UNCONFIRMED CLOSE (%s) — persisted=%s, portfolio=%s; the close "
            "may have filled afterwards and the prior result stays incomplete.",
            prior_incomplete, persisted_position, portfolio_state,
        )

    if persisted_position is None and portfolio_position is None:
        log.info("testnet-exec reconciliation: fresh start — no prior state")
        strategy.reconcile_flat_restart(persisted_capital=persisted_capital)
        if prior_incomplete:
            try:
                strategy._native_result_incomplete_reason = prior_incomplete
            except Exception:
                pass
        outcome_name = "fresh_start"
    elif persisted_position is not None:
        if portfolio_position is not None:
            log.warning(
                "testnet-exec reconciliation: REFUSING TO ARM — persisted open "
                "position=%s found on restart; the testnet venue position cannot "
                "be safely reconciled before node.run() (pre-run portfolio "
                "read=%s). Flatten/verify the position manually on the testnet "
                "venue or start a fresh session.",
                persisted_position, portfolio_state,
            )
            raise TestnetReconciliationRefusedError(
                "testnet-exec mid-trade restart: persisted open position cannot "
                "be safely reconciled before node.run(); refusing to arm — "
                "flatten/verify the position manually on the testnet venue or "
                "start a fresh session."
            )
        outcome_extra = _resolve_vanished_position_result(
            "testnet-exec", TestnetReconciliationRefusedError, strategy,
            persisted_state, declared_result_usdt, ledger, today_day,
            persisted_position,
        )
        strategy.reconcile_flat_restart(persisted_capital=persisted_capital)
        if prior_incomplete:
            strategy._native_result_incomplete_reason = prior_incomplete
        outcome_name = "fresh_start"
    else:
        log.warning(
            "testnet-exec reconciliation: REFUSING TO ARM — ANOMALY: no "
            "persisted state, but the pre-run portfolio read reports OPEN "
            "position=%s.",
            portfolio_position,
        )
        raise TestnetReconciliationRefusedError(
            "testnet-exec anomaly: no persisted state but the pre-run portfolio "
            "read reports an open position — refusing to arm until an operator "
            "verifies the testnet venue state."
        )

    _declaration_done = _apply_declaration_during_reconcile(
        strategy, ledger, declared_result_usdt, outcome_extra,
    )
    _clear_prior_incomplete_after_declaration(
        strategy, _declaration_done or declared_result_usdt is not None,
        prior_incomplete,
    )
    outcome = {
        "outcome": outcome_name,
        "persisted_position": persisted_position,
        "portfolio": portfolio_state,
        **outcome_extra,
    }

    violations: list[str] = []
    if strategy._pending_native_exit is not None:
        violations.append("_pending_native_exit is not None")
    if strategy._pending_native_exit_reason is not None:
        violations.append("_pending_native_exit_reason is not None")
    if strategy._current_position is not None:
        violations.append("_current_position is not None")
    if strategy._native_open_trade is not None:
        violations.append("_native_open_trade is not None")
    if violations:
        raise RuntimeError(
            f"A+C reconciliation invariant violated for outcome={outcome_name!r}: "
            f"{'; '.join(violations)}"
        )

    log.info(
        "testnet-exec reconciliation decision: outcome=%s persisted=%s portfolio=%s",
        outcome["outcome"], outcome["persisted_position"], outcome["portfolio"],
    )
    return outcome


def _handle_testnet_reconciliation(
    node: Any,
    strategy_inst: Any,
    paper_state: dict,
    instrument_id: Any,
    args: argparse.Namespace,
    snapshot_file: str,
    *,
    daily_loss_ledger: Optional[Any] = None,
) -> dict:
    """Run testnet-exec reconciliation (G1/G2 defensive fix); on refusal,
    persist a best-effort diagnostic snapshot and hard-exit(2) — BEFORE
    `node.run()` is ever called. Mirrors `_handle_mainnet_reconciliation`'s
    structure exactly, scoped to `TestnetReconciliationRefusedError` /
    `_reconcile_testnet_state`.
    """
    log = logging.getLogger(__name__)
    portfolio_position = _read_real_portfolio_position(node, instrument_id)
    try:
        return _reconcile_testnet_state(
            strategy_inst, paper_state, portfolio_position=portfolio_position,
            declared_result_usdt=getattr(args, "declare_daily_result", None),
            daily_loss_ledger=daily_loss_ledger,
        )
    except TestnetReconciliationRefusedError as exc:
        log.critical(
            "TESTNET-EXEC ARM REFUSED — reconciliation could not safely proceed: %s", exc
        )
        try:
            diagnostic = _sanitize_finite({
                "status": "reconciliation_refused",
                "strategy": getattr(args, "strategy", None),
                "symbol": "BTCUSDT-PERP",
                "mode": "testnet",
                "reason": str(exc),
                "position": paper_state.get("position"),
                "persisted_position": paper_state.get("position"),
                "portfolio": "OPEN" if portfolio_position is not None else "FLAT",
                "refused_day": _today_utc_day(),
                "kill_switch_tripped_day": paper_state.get("kill_switch_tripped_day"),
                "heartbeat_ts": int(time.time() * 1000),
                "pid": os.getpid(),
                "session_id": getattr(args, "session_id", None),
            })
            os.makedirs(os.path.dirname(snapshot_file), exist_ok=True)
            _write_signed_session_snapshot(snapshot_file, diagnostic, log, _init_snapshot_signing(args, log), final=True)
        except Exception as snap_exc:
            log.warning(
                "Could not persist reconciliation-refused diagnostic snapshot: %s",
                snap_exc,
            )
        sys.exit(2)


def _save_state(
    state_file: str, strategy: str, capital: float, position: Any, *,
    result_incomplete_reason: Optional[str] = None,
    pending_exit: Optional[dict] = None,
    foreign_position: Optional[dict] = None,
) -> None:
    """Persist paper state to disk (best-effort)."""
    # Phase 6: round and sanitize capital. round(math.nan, 4) is still NaN,
    # so we sanitize the whole state dict before the atomic write.
    try:
        from backend_nautilus.native.engine_provenance import engine_provenance
        provenance = engine_provenance()
    except Exception as exc:
        logging.getLogger(__name__).warning("Indicator engine provenance unavailable: %s", exc)
        provenance = None
    try:
        extra = globals().get("_SHUTDOWN_SAVE_EXTRA")
        if isinstance(extra, dict) and foreign_position is None:
            foreign_position = extra.get("foreign_position")
        if result_incomplete_reason is None and pending_exit is None:
            if isinstance(extra, dict):
                result_incomplete_reason = extra.get("result_incomplete_reason")
                pending_exit = extra.get("pending_exit")
        protective_stop_kept = (
            extra.get("protective_stop_kept") if isinstance(extra, dict) else None
        )
        shutdown_truth = (
            extra.get("shutdown_truth") if isinstance(extra, dict) else None
        )
        state = _sanitize_finite({
            "indicator_engine": provenance,
            "strategy": strategy,
            "capital": round(capital, 4),
            "position": position,
            **({"result_incomplete_reason": str(result_incomplete_reason)}
               if result_incomplete_reason else {}),
            **({"pending_exit": pending_exit} if pending_exit else {}),
            **({"foreign_position": foreign_position} if foreign_position else {}),
            **({"protective_stop_kept": bool(protective_stop_kept)}
               if protective_stop_kept is not None else {}),
            **({"shutdown_truth": shutdown_truth}
               if shutdown_truth is not None else {}),
            **({"unresolved_entries": extra["unresolved_entries"]}
               if isinstance(extra, dict) and extra.get("unresolved_entries") else {}),
            "saved_at": datetime.now(timezone.utc).isoformat(),
        })
        _atomic_write_json(state_file, state)
        logging.getLogger(__name__).info(
            "Paper state saved: capital=%.2f position=%s", capital, position
        )
    except Exception as exc:
        logging.getLogger(__name__).warning("Could not save state to %s: %s", state_file, exc)


class _SnapshotSigningState(tuple):
    """Cached key and sticky signing errors for one publisher session."""
    def __new__(cls, key, error=None):
        state = super().__new__(cls, key or (None, None))
        state.last_error = error
        state.logged_errors = set()
        return state


def _init_snapshot_signing(args, log):
    if getattr(args, 'mainnet_exec', False):
        return None
    try:
        from backend_nautilus.campaign.evidence_signing import load_or_create_key
        return _SnapshotSigningState(load_or_create_key())
    except Exception as exc:
        log.error('Could not initialize session snapshot signing: %s', exc)
        state = _SnapshotSigningState(None, str(exc))
        state.logged_errors.add((type(exc), str(exc)))
        return state


_snapshot_locks_guard = threading.Lock()
_snapshot_locks: dict[str, threading.Lock] = {}
_snapshot_legacy_states = {}


def _sync_diagnostic_directory(directory, log):
    """Sync directory metadata where supported; diagnostics never block shutdown."""
    if os.name == 'nt':
        return
    try:
        fd = os.open(directory, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        log.warning('Could not sync signing diagnostic directory: %s', exc)


def _write_signed_session_snapshot(path, snapshot, log, signing_key, *, final=False):
    """Serialize each snapshot and its sidecar; sign the exact published bytes."""
    path = os.fspath(path)
    identity = os.path.normcase(os.path.realpath(path))
    with _snapshot_locks_guard:
        lock = _snapshot_locks.setdefault(identity, threading.Lock())
    with lock:
        state = signing_key
        if state is not None and not isinstance(state, _SnapshotSigningState):
            state = _snapshot_legacy_states.setdefault(identity, _SnapshotSigningState(state))
        snapshot['evidence_signing'] = {
            'enabled': state is not None,
            'key_id': state[0] if state is not None else None,
            'last_error': state.last_error if state is not None else None,
        }
        payload = _atomic_write_json(path, snapshot, indent=None)
        if state is None:
            return
        error_path = path + '.signing_error.json'
        try:
            if state[0] is None:
                raise RuntimeError(state.last_error or 'signing key unavailable')
            from backend_nautilus.campaign.evidence_signing import sign_bytes
            for attempt in range(3):
                try:
                    sign_bytes(path, payload, state)
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        except Exception as exc:
            state.last_error = str(exc)
            try:
                if not final:
                    raise StopIteration
                # JD-A-401: never resolve the sidecar through a link: write a temp file in
                # the session directory and replace the sidecar name itself.
                record = json.dumps({'schema': 'rtb-signing-error-v1',
                    'snapshot_sha256': hashlib.sha256(payload).hexdigest(),
                    'error': state.last_error, 'key_id': state[0]}, allow_nan=False).encode('utf-8')
                directory = os.path.dirname(os.path.abspath(error_path))
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile('wb', delete=False, dir=directory,
                                                     prefix='.signing_error.', suffix='.tmp') as handle:
                        temporary = handle.name
                        handle.write(record)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temporary, error_path)
                    temporary = None
                    _sync_diagnostic_directory(directory, log)
                finally:
                    # Never leave a temp file behind when the replace fails (JD-A-401 r2).
                    if temporary is not None:
                        try:
                            os.unlink(temporary)
                        except OSError:
                            pass
            except StopIteration:
                pass
            except Exception as record_exc:
                log.error('Could not record snapshot signing error %s: %s', error_path, record_exc)
            # Dedupe by error KIND (type + errno), not message: Windows messages embed
            # random temp names and would log every publish (JD-A-306/B-301).
            error = (type(exc).__name__, getattr(exc, 'errno', None), getattr(exc, 'winerror', None))
            if error not in state.logged_errors:
                state.logged_errors.add(error)
                log.error("Could not sign session snapshot %s: %s", path, exc)
        else:
            if not final:
                return
            try:
                os.unlink(error_path)
                _sync_diagnostic_directory(os.path.dirname(os.path.abspath(error_path)), log)
            except FileNotFoundError:
                pass
            except OSError as exc:
                log.error('Could not remove snapshot signing error %s: %s', error_path, exc)


# ── Publisher thread (live snapshot for FastAPI/frontend) ─────────────────────

class _PublisherThread(threading.Thread):
    """Background daemon that writes live_state_snapshot.json every 500ms.

    Reads from strategy + registry (read-only). Atomic write via tmp-file rename
    so FastAPI never reads a partial file. Maintains its own equity_history buffer
    (TradeSimulator has no persistent equity curve) and an OHLC ring buffer (5m bars).
    """

    # Snapshot file paths are now per-session instance attributes (set in __init__).
    # The class-level constants below are REMOVED — they were hardcoded singletons that
    # prevented running more than one strategy node concurrently (PSA-0).
    _MAX_EQUITY_POINTS = 500
    _MAX_TRADE_HISTORY = 2000   # safety cap — all trades up to this limit
    _MAX_SIGNAL_LOG = 200       # last N signals with full evaluation
    _MAX_OHLC_BARS = 200        # last 200 5m bars (~16h of data)
    _MAX_OPEN_ORDERS = 20       # bounded working-order list in the snapshot
    _INTERVAL_S = 0.5
    _FINAL_WRITE_WAIT_S = 30.0

    # Keys published to the indicators section of the snapshot.
    _INDICATOR_KEYS = [
        "ohlcv_close", "ohlcv_open", "ohlcv_high", "ohlcv_low",
        "vwap_session", "vwap_session_tap",
        "cvd_5m", "cvd_15m", "cvd_4h",
        "delta_net_5m", "delta_net_15m",
        "rsi_5m", "rsi_4h",
        "atr_5m", "atr_4h",
        "vah_4h", "val_4h", "vpoc_4h",
        "footprint_vpoc_4h",
        "oi_current", "oi_trend_4h",
        "vwap_weekly",
        "trapped_longs_active_4h", "trapped_shorts_active_4h",
    ]

    def __init__(
        self,
        strategy: Any,
        registry: Any,
        args: argparse.Namespace,
        start_ts: float,
        initial_capital: float,
        snapshot_file: str,
        snapshot_file_tmp: str,
        reconciliation: Optional[dict] = None,
        node: Optional[Any] = None,
        flatten_watcher: Optional[Any] = None,
        instrument_id: Optional[Any] = None,
        signing_key: Optional[tuple[str, bytes]] = None,
        market_data_getter: Optional[Any] = None,
        loop_lag_monitor: Optional[Any] = None,
        execution_venue: Optional[str] = None,
    ) -> None:
        super().__init__(daemon=True, name="LivePublisher")
        from backend_nautilus.native.engine_provenance import engine_provenance
        self._indicator_engine = engine_provenance()
        self._market_data_getter = market_data_getter
        self._loop_lag_monitor = loop_lag_monitor
        self._loop_lag_ready = False
        self._strategy = strategy
        self._registry = registry
        self._args = args
        # S2: set by main() at the execution-client construction site (never
        # derived from flags or from the gate). "unknown" fails closed in
        # derive_mainnet_evidence.py.
        self._execution_venue = str(execution_venue) if execution_venue else "unknown"
        self._start_ts = start_ts
        self._initial_capital = initial_capital
        # Optional TradingNode reference (Finding 1, paso8-real-execution-cockpit):
        # used ONLY to read node.is_running as one input to account_status.connected
        # (mainnet hardening Item 3 also folds in data-feed freshness — see
        # _derive_connection_status). Never used to control node lifecycle from
        # this thread.
        self._node = node
        # Instrument id for the REAL venue account read (mainnet hardening Item 2).
        # Only meaningful on the testnet-exec/mainnet-exec lanes — the paper lane
        # has no external venue account, so the real-account read is skipped and
        # account_status always reports source="internal_ledger" there.
        self._instrument_id = instrument_id
        # S6/S7: working orders read from the strategy cache on the engine loop
        # thread and published as bounded `open_orders` (the publisher itself
        # runs in a background thread and never touches the cache directly).
        self._open_orders_lock = threading.Lock()
        self._open_orders_snapshot: list[dict] = []
        self._open_orders_refresh_pending = False
        # Optional _FlattenFileWatcherThread reference (JD round-1 fix F9): used
        # ONLY to read its last_result/last_error observability fields into the
        # snapshot — never to control the watcher's lifecycle from this thread.
        self._flatten_watcher = flatten_watcher
        # Per-session snapshot paths (PSA-0): no longer class constants.
        # Each node instance resolves its own paths via _resolve_session_paths().
        self._SNAPSHOT_FILE = snapshot_file
        self._SNAPSHOT_FILE_TMP = snapshot_file_tmp
        self._signing_key = signing_key
        self._stop_event = threading.Event()
        self._flush_requested = threading.Event()
        # One snapshot writer at a time, so the final one stays last (T37).
        self._write_lock = threading.Lock()
        self.loop_stall = None
        self._log = logging.getLogger("live.publisher")
        self._equity_history: list[list] = []   # [[ts_ms, capital], ...]
        self._ohlc_5m_buffer: list[dict] = []   # ring buffer of 5m OHLC bars
        self._last_ohlc_close: Optional[float] = None  # track close changes for bar detection
        # Reconciliation outcome (position-reconciliation spec § "Snapshot field").
        # Surfaced once in every snapshot write following startup reconciliation.
        self._reconciliation: Optional[dict] = reconciliation
        # G6-b (kill-switch venue-equity re-anchoring — WIRED DEFENSIVELY,
        # empirical validation pending a real testnet session, owner
        # Default-B category): one-shot latch so the baseline re-anchor is
        # only ATTEMPTED once per session, the first time a real venue
        # account read succeeds post-connect. Never reset — a failed
        # attempt (scheduling error) is intentionally NOT retried every
        # 500ms; the operator-capital baseline stays in effect for the rest
        # of the session in that case (fail-safe, not a regression: this
        # mirrors today's behavior of never re-anchoring at all).
        self._kill_switch_reanchor_attempted: bool = False
        # G2 (RONDA 2 defensive fix): one-shot latch for the post-connect
        # venue-position verification (`_run_post_connect_position_check`).
        # Scheduled AT MOST ONCE per session, on the engine's own event-loop
        # thread, the first publish tick that observes `node.is_running` True
        # on a real (testnet-exec/mainnet-exec) lane. Never reset — this is a
        # startup-only check, not a recurring poll. Paper/backtest never set
        # this True (the scheduling site is gated on `_is_real_lane`, see
        # `_build_snapshot`).
        self._post_connect_check_scheduled: bool = False

    @staticmethod
    def _rolling_metrics(trade_history: list) -> dict:
        """Calculate rolling performance metrics from full trade history.

        Supports both native-ledger dicts (dict.get()) and compat SimulatedTrade
        objects (getattr()), so compat and native paths share this method.
        """
        if not trade_history:
            return {
                "drawdown_max_pct": 0.0,
                "win_rate": 0.0,
                "profit_factor": 0.0,
                "avg_duration_s": 0.0,
            }
        try:
            # Support dict (native ledger) and object (compat TradeSimulator)
            def _get(t, key, default=0.0):
                return t.get(key, default) if isinstance(t, dict) else getattr(t, key, default)

            pnl_nets = [float(_get(t, "pnl_net") or 0.0) for t in trade_history]
            durations = [float(_get(t, "duration_seconds") or 0.0) for t in trade_history]
            winners = [p for p in pnl_nets if p > 0]
            losers = [p for p in pnl_nets if p < 0]
            win_rate = round(len(winners) / len(pnl_nets) * 100, 2)
            gross_profit = sum(winners)
            gross_loss = abs(sum(losers))
            profit_factor = round(gross_profit / gross_loss, 3) if gross_loss > 0 else 0.0
            avg_duration = round(sum(durations) / len(durations), 1) if durations else 0.0

            # Max drawdown from equity curve
            running = 0.0
            peak = 0.0
            max_dd = 0.0
            for pnl in pnl_nets:
                running += pnl
                if running > peak:
                    peak = running
                dd = (peak - running) / max(abs(peak), 1.0) * 100 if peak > 0 else 0.0
                if dd > max_dd:
                    max_dd = dd
            return {
                "drawdown_max_pct": round(max_dd, 2),
                "win_rate": win_rate,
                "profit_factor": profit_factor,
                "avg_duration_s": avg_duration,
            }
        except Exception:
            return {
                "drawdown_max_pct": 0.0,
                "win_rate": 0.0,
                "profit_factor": 0.0,
                "avg_duration_s": 0.0,
            }

    @staticmethod
    def _native_trade_to_snapshot(t: Any) -> dict:
        """Convert a trade entry to a snapshot-compatible dict.

        Supports both native-ledger dicts (from native_trades_for_metrics())
        and compat SimulatedTrade objects so the same JSON shape is produced
        regardless of the execution path.

        ADR-004 (SDD-3): dict path is the native (nautilus_trade_fill) path;
        object path is the compat (compat_fixed_slippage) path.

        `status` (judgment day round 1, GRUPO B fix, `campaign/gates/
        live_gates.py::PaperParityGate`): the native ledger's `status`
        (`"OPEN"`/`"CLOSED"`/`"ABANDONED_ON_RESTART"`,
        `YAMLSignalStrategy.native_trades_for_metrics()`) is now carried
        through into the snapshot -- it used to be dropped here, so the
        paper-parity gate had no field to filter a live session's
        still-`OPEN` row or an `ABANDONED_ON_RESTART` row out of its
        comparison. Compat-lane objects have no native `status` concept:
        `TradeSimulator.trade_history` only ever appends a trade once it
        CLOSES (verified: `backend_nautilus/backtest/simulator.py`, every
        `trade_history.append` call site follows a close), so `"CLOSED"`
        is the accurate default for that branch, not a guess.
        """
        if isinstance(t, dict):
            return {
                "id": int(t.get("id") or 0),
                "strategy_name": str(t.get("strategy_name") or ""),
                "direction": str(t.get("direction") or ""),
                "status": str(t.get("status") or ""),
                "entry_time": float(t.get("entry_time") or 0.0),
                **(
                    {
                        "entry_intended_time": t.get("entry_intended_time"),
                        "entry_submit_time": t.get("entry_submit_time"),
                        "entry_submit_price": t.get("entry_submit_price"),
                    }
                    if any(k in t for k in (
                        "entry_intended_time", "entry_submit_time", "entry_submit_price",
                    )) else {}
                ),
                "exit_time": float(t.get("exit_time") or 0.0),
                "entry_price": float(t.get("entry_price") or 0.0),
                "entry_price_raw": float(t.get("entry_intended_price") or t.get("entry_price") or 0.0),
                "exit_price": float(t.get("exit_price") or 0.0),
                "exit_price_raw": float(t.get("exit_intended_price") or t.get("exit_price") or 0.0),
                "entry_fee": float(t.get("entry_fee") or 0.0),
                "exit_fee": float(t.get("exit_fee") or 0.0),
                "exit_reason": str(t.get("exit_reason") or ""),
                "pnl_gross": float(t.get("pnl_gross") or 0.0),
                "pnl_net": float(t.get("pnl_net") or 0.0),
                "pnl_pct": float(t.get("pnl_pct") or 0.0),
                "duration_seconds": float(t.get("duration_seconds") or 0.0),
                "max_favorable": float(t.get("max_favorable") or 0.0),
                "max_adverse": float(t.get("max_adverse") or 0.0),
                "convergence_score": int(t.get("convergence_score") or 0),
                "market_mode": str(t.get("market_mode") or ""),
                "macro_entry_decision": (
                    t["macro_entry_decision"].value
                    if t.get("macro_entry_decision") in (MacroEntryDecision.ENFORCED_ALLOWED, MacroEntryDecision.BYPASSED)
                    else None
                ),
                "position_size_usdt": float(t.get("position_size_usdt") or 0.0),
                "leverage": int(t.get("leverage") or 1),
                "capital_at_entry": float(t.get("capital_at_entry") or 0.0),
                "is_partial": bool(t.get("is_partial", False)),
                "position_id": (
                    str(t.get("position_id")) if t.get("position_id") is not None else None
                ),
                "client_order_id": (
                    str(t.get("client_order_id")) if t.get("client_order_id") is not None else None
                ),
                "entry_order_id": (
                    str(t.get("entry_order_id")) if t.get("entry_order_id") is not None else None
                ),
                "exit_order_id": (
                    str(t.get("exit_order_id")) if t.get("exit_order_id") is not None else None
                ),
                "entry_client_order_id": (
                    str(t.get("entry_client_order_id"))
                    if t.get("entry_client_order_id") is not None else None
                ),
                "exit_client_order_id": (
                    str(t.get("exit_client_order_id"))
                    if t.get("exit_client_order_id") is not None else None
                ),
                "intervened": bool(t.get("intervened", False)),
            }
        # Compat path: SimulatedTrade object with attribute access
        return {
            "id": int(getattr(t, "id", 0)),
            "strategy_name": str(getattr(t, "strategy_name", "")),
            "direction": str(getattr(t, "direction", getattr(t, "side", ""))),
            "status": str(getattr(t, "status", "CLOSED") or "CLOSED"),
            "entry_time": float(getattr(t, "entry_time", getattr(t, "entry_time_ms", 0.0))),
            **(
                {
                    "entry_intended_time": getattr(t, "entry_intended_time", None),
                    "entry_submit_time": getattr(t, "entry_submit_time", None),
                    "entry_submit_price": getattr(t, "entry_submit_price", None),
                }
                if any(hasattr(t, k) for k in (
                    "entry_intended_time", "entry_submit_time", "entry_submit_price",
                )) else {}
            ),
            "exit_time": float(getattr(t, "exit_time", getattr(t, "exit_time_ms", 0.0)) or 0.0),
            "entry_price": float(getattr(t, "entry_price", 0.0)),
            "entry_price_raw": float(getattr(t, "entry_price_raw", getattr(t, "entry_price", 0.0))),
            "exit_price": float(getattr(t, "exit_price", 0.0) or 0.0),
            "exit_price_raw": float(getattr(t, "exit_price_raw", getattr(t, "exit_price", 0.0)) or 0.0),
            "entry_fee": float(getattr(t, "entry_fee", 0.0)),
            "exit_fee": float(getattr(t, "exit_fee", 0.0) or 0.0),
            "exit_reason": str(getattr(t, "exit_reason", "") or ""),
            "pnl_gross": float(getattr(t, "pnl_gross", 0.0) or 0.0),
            "pnl_net": float(getattr(t, "pnl_net", getattr(t, "pnl_usdt", 0.0)) or 0.0),
            "pnl_pct": float(getattr(t, "pnl_pct", 0.0) or 0.0),
            "duration_seconds": float(getattr(t, "duration_seconds", 0.0) or 0.0),
            "max_favorable": float(getattr(t, "max_favorable", 0.0) or 0.0),
            "max_adverse": float(getattr(t, "max_adverse", 0.0) or 0.0),
            "convergence_score": int(getattr(t, "convergence_score", 0)),
            "market_mode": str(getattr(t, "market_mode", "")),
            "macro_entry_decision": (
                getattr(t, "macro_entry_decision").value
                if getattr(t, "macro_entry_decision", None)
                in (MacroEntryDecision.ENFORCED_ALLOWED, MacroEntryDecision.BYPASSED) else None
            ),
            "position_size_usdt": float(getattr(t, "position_size_usdt", getattr(t, "size_usdt", 0.0))),
            "leverage": int(getattr(t, "leverage", 1)),
            "capital_at_entry": float(getattr(t, "capital_at_entry", 0.0)),
            "is_partial": bool(getattr(t, "is_partial", False)),
            "intervened": bool(getattr(t, "intervened", False)),
        }

    def _update_ohlc_buffer(self) -> None:
        """Read current 5m OHLC from registry and append a new bar if close changed."""
        try:
            close = self._registry.get("ohlcv_close")
            if close is None:
                return
            close = float(close)
            # Only append a new bar when the close value changes (new bar published)
            if close == self._last_ohlc_close:
                return
            self._last_ohlc_close = close
            bar = {
                "ts_ms": int(time.time() * 1000),
                "open": float(self._registry.get("ohlcv_open") or close),
                "high": float(self._registry.get("ohlcv_high") or close),
                "low": float(self._registry.get("ohlcv_low") or close),
                "close": close,
                "vwap": float(self._registry.get("vwap_session") or 0.0),
                "vpoc_4h": float(self._registry.get("vpoc_4h") or 0.0),
                "vah_4h": float(self._registry.get("vah_4h") or 0.0),
                "val_4h": float(self._registry.get("val_4h") or 0.0),
            }
            self._ohlc_5m_buffer.append(bar)
            if len(self._ohlc_5m_buffer) > self._MAX_OHLC_BARS:
                self._ohlc_5m_buffer = self._ohlc_5m_buffer[-self._MAX_OHLC_BARS:]
        except Exception:
            pass

    def _capture_open_orders_on_loop(self) -> None:
        """Read working orders from the cache (must run on the engine loop)."""
        orders: Optional[list[dict]] = None
        try:
            strategy = self._strategy
            cache = getattr(strategy, "cache", None)
            instrument_id = self._instrument_id or getattr(
                strategy, "_instrument_id", None
            )
            if cache is not None and instrument_id is not None:
                raw = cache.orders_open(instrument_id=instrument_id)
                orders = _bounded_open_orders_for_snapshot(
                    raw, self._MAX_OPEN_ORDERS,
                )
            else:
                orders = []
        except Exception as exc:
            # Keep the last known list on a failed read: never claim flat.
            self._log.debug("Open-orders snapshot read failed: %s", exc)
            orders = None
        with self._open_orders_lock:
            if orders is not None:
                self._open_orders_snapshot = orders
            self._open_orders_refresh_pending = False

    def _refresh_open_orders(self) -> None:
        """Schedule a cheap loop-thread cache read when the publisher is apart."""
        loop = None
        try:
            node = self._node
            kernel = getattr(node, "kernel", None) if node is not None else None
            loop = getattr(kernel, "loop", None)
        except Exception:
            loop = None
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        # A stopped loop runs no callback: read here, for the final snapshot.
        if loop is not None and loop is not running_loop and loop.is_running():
            with self._open_orders_lock:
                if self._open_orders_refresh_pending:
                    return
                self._open_orders_refresh_pending = True
            try:
                loop.call_soon_threadsafe(self._capture_open_orders_on_loop)
            except Exception:
                with self._open_orders_lock:
                    self._open_orders_refresh_pending = False
        else:
            # Already on the engine loop (flush_now) or no loop in a unit
            # harness: safe to read synchronously.
            self._capture_open_orders_on_loop()

    def _build_snapshot(self) -> dict:
        """Build the live state snapshot dict from current strategy/registry state."""
        self._refresh_open_orders()
        with self._open_orders_lock:
            open_orders_snapshot = [dict(order) for order in self._open_orders_snapshot]
        now_ms = int(time.time() * 1000)
        uptime_s = int(time.time() - self._start_ts)

        try:
            # ADR-004 (SDD-3): native path reads from Nautilus ledger; compat path
            # reads from TradeSimulator. Guard by _sim is None — zero-touch rollback.
            if getattr(self._strategy, "_sim", None) is None:
                # nautilus_trade_fill path: capital from native equity, history from ledger
                capital = float(
                    getattr(self._strategy, "_native_current_equity", self._initial_capital)
                )
                trade_history = list(self._strategy.native_trades_for_metrics())
                # S2: attach the venue order ids from the raw native ledger rows
                # without changing the metrics/export row shape (golden hashes).
                raw_trades = getattr(self._strategy, "native_trade_history", None)
                if isinstance(raw_trades, list):
                    raw_by_id = {
                        str(row.get("id")): row
                        for row in raw_trades
                        if isinstance(row, dict) and row.get("id") is not None
                    }
                    for row in trade_history:
                        if not isinstance(row, dict):
                            continue
                        raw = raw_by_id.get(str(row.get("id")))
                        if raw is None:
                            continue
                        for key in (
                            "entry_order_id", "exit_order_id",
                            "entry_client_order_id", "exit_client_order_id",
                        ):
                            if row.get(key) is None and raw.get(key) is not None:
                                row[key] = raw.get(key)
            else:
                # compat_fixed_slippage path: capital from TradeSimulator
                sim = self._strategy._sim
                capital = float(sim.capital)
                trade_history = list(sim.trade_history)
        except Exception:
            capital = self._initial_capital
            trade_history = []

        # Maintain equity history buffer
        self._equity_history.append([now_ms, round(capital, 4)])
        if len(self._equity_history) > self._MAX_EQUITY_POINTS:
            self._equity_history = self._equity_history[-self._MAX_EQUITY_POINTS:]

        # Update OHLC ring buffer
        self._update_ohlc_buffer()

        pnl_total = round(capital - self._initial_capital, 4)
        pnl_pct = round((pnl_total / self._initial_capital) * 100, 4) if self._initial_capital else 0.0
        _incomplete_reason = getattr(self, "_shutdown_incomplete_reason", None)
        if not _incomplete_reason:
            _incomplete_reason = getattr(
                getattr(self, "_strategy", None),
                "_native_result_incomplete_reason", None,
            )
        if _incomplete_reason:
            # A shutdown close whose fills did not arrive leaves the ledger
            # incomplete; never publish the stale number as a complete result.
            pnl_total = None
            pnl_pct = None

        # Position
        position_data = None
        try:
            pos = getattr(self._strategy, "_current_position", None)
            if pos is not None:
                position_data = _serialize_open_position(pos)
                side = str(position_data.get("side") or "LONG")
                entry_price = _finite_float_or_default(position_data.get("entry_price"), 0.0)
                try:
                    price_now = _finite_float_or_default(self._registry.get("ohlcv_close"), 0.0)
                    if price_now and entry_price:
                        direction = 1.0 if side.upper() == "LONG" else -1.0
                        # PR2: prefer native open-trade entry_quantity (authoritative
                        # for nautilus_trade_fill path) over absent size_usdt.
                        # G4 (JD PROMPT B R2 follow-up): prefer the LIVE remaining
                        # exposure (`_native_live_open_quantity`) over the legacy
                        # `_native_open_trade_quantity` helper — the legacy helper
                        # returns the ORIGINAL (stale) entry_quantity during a
                        # deferred multi-slice partial-close window, overstating
                        # this cockpit display's unrealized PnL. Display-only
                        # telemetry: never touches orders, PnL, or promotion
                        # metrics. Same defensive getattr/try-except posture as
                        # before, with the same fallback to 0.0 (and a further
                        # fallback to the legacy helper if the live-basis method
                        # is unavailable, e.g. an older/mocked strategy stub).
                        native_qty = 0.0
                        try:
                            live_qty_fn = getattr(
                                self._strategy, "_native_live_open_quantity", None
                            )
                            if live_qty_fn is not None:
                                _native_trade_for_qty = getattr(
                                    self._strategy, "_native_open_trade", None
                                )
                                _live_qty = live_qty_fn(_native_trade_for_qty)
                                native_qty = float(_live_qty) if _live_qty is not None else 0.0
                            else:
                                native_qty = float(
                                    getattr(
                                        self._strategy, "_native_open_trade_quantity", lambda: 0.0
                                    )()
                                )
                        except Exception:
                            native_qty = 0.0
                        if native_qty > 0:
                            # Authoritative path: native-ledger entry quantity.
                            # Optionally override entry_price from the native trade row
                            # if it differs from the position serialization.
                            native_entry = None
                            try:
                                native_trade = getattr(self._strategy, "_native_open_trade", None)
                                if native_trade is not None:
                                    native_entry = native_trade.get("entry_price")
                                    if native_entry is not None:
                                        native_entry = float(native_entry)
                            except Exception:
                                native_entry = None
                            if native_entry is not None and native_entry > 0:
                                entry_price = native_entry
                            unrealized_pnl = _finite_float_or_default(
                                round(native_qty * (price_now - entry_price) * direction, 4),
                                0.0,
                            )
                        else:
                            # Fallback: use size_usdt / entry_price (compat path).
                            size_usdt = _finite_float_or_default(
                                position_data.get("size_usdt"), 0.0
                            )
                            qty = size_usdt / entry_price if size_usdt else 0.0
                            unrealized_pnl = _finite_float_or_default(
                                round(qty * (price_now - entry_price) * direction, 4),
                                0.0,
                            )
                    else:
                        unrealized_pnl = 0.0
                except Exception:
                    unrealized_pnl = 0.0
                position_data["unrealized_pnl"] = unrealized_pnl
        except Exception:
            position_data = None

        # Full trade history (capped at _MAX_TRADE_HISTORY most recent).
        # _native_trade_to_snapshot() handles both native dicts and compat objects.
        all_trades = []
        try:
            for t in trade_history[-self._MAX_TRADE_HISTORY:]:
                all_trades.append(self._native_trade_to_snapshot(t))
        except Exception:
            all_trades = []

        # Signal log — last _MAX_SIGNAL_LOG signals with full evaluation
        signal_log = []
        try:
            sigs = list(self._strategy.signals)
            for s in sigs[-self._MAX_SIGNAL_LOG:]:
                sig_type = getattr(s, "type", None)
                sig_entry = {
                    "type": str(sig_type.value if hasattr(sig_type, "value") else sig_type),
                    "strategy": str(getattr(s, "strategy_name", "")),
                    "ts": float(getattr(s, "timestamp", 0.0)),
                    "price": float(getattr(s, "price", 0.0)),
                    "convergence_score": int(getattr(s, "convergence_score", 0)),
                    "market_mode": str(getattr(s, "market_mode", "")),
                    "stop_loss": float(getattr(s, "stop_loss", 0.0) or 0.0),
                    "take_profit": float(getattr(s, "take_profit", 0.0) or 0.0),
                    "position_size_pct": float(getattr(s, "position_size_pct", 0.0) or 0.0),
                    "risk_reward": float(getattr(s, "risk_reward", 0.0) or 0.0),
                    "evaluation": None,
                }
                # Serialize EvaluationResult if present
                ev = getattr(s, "evaluation", None)
                if ev is not None:
                    try:
                        sig_entry["evaluation"] = {
                            "required_met": dict(getattr(ev, "required_met", {})),
                            "optional_met": dict(getattr(ev, "optional_met", {})),
                            "optional_passed": int(getattr(ev, "optional_passed", 0)),
                            "convergence_score": int(getattr(ev, "convergence_score", 0)),
                            "signal": str(getattr(ev, "signal", "HOLD")),
                            "reason": str(getattr(ev, "reason", "")),
                        }
                    except Exception:
                        sig_entry["evaluation"] = None
                signal_log.append(sig_entry)
        except Exception:
            signal_log = []

        # Last signal (backwards compat)
        last_signal = signal_log[-1] if signal_log else None

        # Indicators — read specific keys (thread-safe individual dict reads)
        indicators: dict = {}
        try:
            for key in self._INDICATOR_KEYS:
                val = self._registry.get(key)
                if val is not None:
                    try:
                        indicators[key] = float(val) if isinstance(val, (int, float)) else str(val)
                    except Exception:
                        indicators[key] = None
        except Exception:
            indicators = {}

        # Rolling metrics computed from trade history
        rolling_metrics = self._rolling_metrics(trade_history)

        episode_status = None
        try:
            getter = getattr(self._strategy, "live_episode_status", None)
            if callable(getter):
                episode_status = getter()
        except Exception:
            episode_status = None

        # PR2: surface exit-wedge visibility in snapshot status.
        # When native exit rejection retries exceed the ceiling, report
        # "exit_wedged" so consumers (frontend, supervisor) can alert.
        _status = "running"
        _exit_retry = None
        try:
            if getattr(self._strategy, "is_exit_wedged", lambda: False)():
                _status = "exit_wedged"
            getter = getattr(self._strategy, "live_close_retry_status", None)
            if callable(getter):
                _exit_retry = getter()
        except Exception:
            pass

        # ── ExecutionGate/account status (WU4, paso8-real-execution-cockpit) ──
        # Read-only surface for GET /gate-status and /account-status — extends
        # the existing session-state snapshot rather than fabricating values.
        # Populated for paper, testnet, and mainnet sessions alike (whenever
        # the strategy config carries an execution_gate); None for the default
        # paper path (no gate injected there).
        gate_status: Optional[dict] = None
        try:
            gate = getattr(getattr(self._strategy, "_config", None), "execution_gate", None)
            if gate is not None:
                gate_status = {
                    "enabled": bool(getattr(gate, "enabled", False)),
                    "dry_run": bool(getattr(gate, "dry_run", True)),
                    "max_position_usdt": float(getattr(gate, "max_position_usdt", 0.0)),
                    "max_daily_loss_usdt": float(getattr(gate, "max_daily_loss_usdt", 0.0)),
                    "max_leverage": int(getattr(gate, "max_leverage", 0)),
                    "allowed_symbols": sorted(getattr(gate, "allowed_symbols", None) or []),
                    "kill_switch_tripped": bool(getattr(gate, "_tripped", False)),
                }
                # S4/S2 snapshot surface: used/remaining daily loss, UTC day of
                # exchange time, exposure and its limit.
                _gate_open_loss = 0.0
                if isinstance(position_data, dict):
                    try:
                        _up = float(position_data.get("unrealized_pnl") or 0.0)
                    except (TypeError, ValueError):
                        _up = 0.0
                    if math.isfinite(_up) and _up < 0.0:
                        _gate_open_loss = -_up
                _gate_exchange_ts = None
                _ts_fn = getattr(self._strategy, "_native_gate_exchange_ts_ns", None)
                if callable(_ts_fn):
                    try:
                        _gate_exchange_ts = _ts_fn()
                    except Exception:
                        _gate_exchange_ts = None
                if _gate_exchange_ts is None:
                    for _ts_attr in (
                        "_last_native_event_ts_ns", "_last_trade_ts_ns",
                        "_last_quote_ts_ns", "_last_snapshot_ts_ns",
                    ):
                        try:
                            _tv = int(getattr(self._strategy, _ts_attr, 0) or 0)
                        except (TypeError, ValueError):
                            _tv = 0
                        if _tv > 0:
                            _gate_exchange_ts = _tv
                            break
                try:
                    _status_fn = getattr(gate, "daily_loss_status", None)
                    if callable(_status_fn):
                        _dl_status = _status_fn(
                            open_loss_usdt=_gate_open_loss,
                            exchange_ts_ns=_gate_exchange_ts,
                            current_equity=capital,
                        )
                    else:
                        from backend_nautilus.live.daily_loss_ledger import utc_day_for_ts_ns
                        _dl_status = {
                            "utc_day": utc_day_for_ts_ns(_gate_exchange_ts),
                            "daily_loss_used_usdt": None,
                            "daily_loss_remaining_usdt": 0.0,
                            "daily_loss_declared_usdt": 0.0,
                            "daily_loss_ledger_write_failed": False,
                            "kill_switch_tripped_day": getattr(
                                gate, "_tripped_utc_day", None,
                            ),
                        }
                except Exception:
                    _dl_status = {
                        "utc_day": None,
                        "daily_loss_used_usdt": None,
                        "daily_loss_remaining_usdt": 0.0,
                        "daily_loss_declared_usdt": 0.0,
                        "daily_loss_ledger_write_failed": False,
                        "kill_switch_tripped_day": getattr(
                            gate, "_tripped_utc_day", None,
                        ),
                    }
                try:
                    _exp_fn = getattr(
                        self._strategy, "_native_gate_existing_exposure_usdt", None,
                    )
                    if callable(_exp_fn):
                        _exposure = float(_exp_fn() or 0.0)
                    elif isinstance(position_data, dict):
                        _exposure = float(position_data.get("size_usdt") or 0.0)
                    else:
                        _exposure = 0.0
                    if not math.isfinite(_exposure) or _exposure < 0.0:
                        _exposure = 0.0
                except Exception:
                    _exposure = 0.0
                gate_status.update(
                    {
                        "utc_day": _dl_status.get("utc_day"),
                        "daily_loss_used_usdt": _dl_status.get("daily_loss_used_usdt"),
                        "daily_loss_remaining_usdt": _dl_status.get("daily_loss_remaining_usdt"),
                        "daily_loss_declared_usdt": _dl_status.get(
                            "daily_loss_declared_usdt", 0.0,
                        ),
                        "daily_loss_ledger_write_failed": bool(
                            _dl_status.get("daily_loss_ledger_write_failed", False)
                        ),
                        "kill_switch_tripped_day": (
                            _dl_status.get("kill_switch_tripped_day")
                            or getattr(gate, "_tripped_utc_day", None)
                        ),
                        "exposure_usdt": round(_exposure, 4),
                        "position_limit_usdt": float(
                            getattr(gate, "max_position_usdt", 0.0),
                        ),
                    }
                )
        except Exception:
            gate_status = None

        # Connection/liveness signal (Finding 1, paso8-real-execution-cockpit;
        # hardened by mainnet Item 3): `node.is_running` alone only proves the
        # Nautilus kernel is up — it does NOT prove market data is actually
        # flowing (e.g. mid WS-reconnect the kernel stays "running" while the
        # aggTrade feed is stale). _derive_connection_status() folds in the
        # strategy's FreshnessTracker (when available) so `connected` reflects
        # real data freshness AND kernel liveness. Falls back to `is_running`
        # alone when no freshness signal is available (documented degradation —
        # e.g. paper lane before live_mode wiring, or a test stand-in). Fails
        # closed (False) if the node reference is unavailable — never fabricate
        # "connected". After node.stop() (final/offline snapshot), node.is_running
        # is False, so connected naturally flips to False together with
        # status="offline".
        connected, data_stale, last_data_ts = _derive_connection_status(
            getattr(self, "_node", None),
            getattr(self._strategy, "_freshness_tracker", None),
            now_ms,
        )

        # ── G2 (RONDA 2 defensive fix): schedule the one-shot post-connect ──
        # venue-position verification. LIVE-ONLY (testnet-exec/mainnet-exec —
        # `_is_real_lane` below is computed a few lines down for
        # `account_status`, but is needed here first, so it is derived once
        # here and reused there too). Paper (Sandbox always boots flat,
        # ADR-C) and backtest never reach this branch. Scheduled AT MOST ONCE
        # per session (`_post_connect_check_scheduled` latch, set BEFORE
        # scheduling so a slow/failed schedule attempt is never retried every
        # 500ms), the first tick that observes `node.is_running` True — the
        # best available proxy at this call site for "Nautilus has finished
        # connecting/reconciling the venue" (see
        # `_run_post_connect_position_check`'s NEEDS-LIVE-EVIDENCE note).
        # Runs the actual check on the engine's own event-loop thread via
        # `call_soon_threadsafe` — same thread-safety pattern already used by
        # `_FlattenFileWatcherThread` and documented on
        # `_reanchor_kill_switch_baseline` — never on this 500ms display
        # thread, since a positive detection MUTATES the ExecutionGate.
        _is_real_lane = bool(
            getattr(self._args, "mainnet_exec", False)
            or getattr(self._args, "testnet_exec", False)
        )
        if (
            _is_real_lane
            and not self._post_connect_check_scheduled
            and self._node is not None
            and self._reconciliation is not None
            and bool(getattr(self._node, "is_running", False))
        ):
            self._post_connect_check_scheduled = True  # one-shot: latch BEFORE scheduling
            try:
                loop = self._node.kernel.loop
                loop.call_soon_threadsafe(
                    _run_post_connect_position_check,
                    self._node, self._strategy, self._instrument_id, self._reconciliation,
                )
            except Exception as exc:
                self._log.warning(
                    "Could not schedule the post-connect venue-position check: %s "
                    "— proceeding without it (fresh_start arm decision stands "
                    "unchecked for this session).",
                    exc,
                )

        # Real venue account read (mainnet hardening Item 2): only attempted on
        # the testnet-exec/mainnet-exec lanes (the paper Sandbox lane has no
        # external venue account to query — the internal ledger IS the paper
        # account). Fails closed to the internal ledger on ANY read error or
        # when the read is not yet available (e.g. before node.run() connects).
        # `source` is ALWAYS surfaced so a consumer can never mistake the
        # internal ledger for a confirmed venue balance.
        # THREAD-SAFETY NOTE (mainnet hardening JD fix): this call runs on the
        # `_PublisherThread` (a 500ms daemon thread), reading
        # `strategy.portfolio.account()/.equity()` — objects owned/mutated by
        # the Nautilus engine's own event-loop thread. This is a BEST-EFFORT
        # DISPLAY-ONLY read: a torn read under a concurrent fill (e.g. balance
        # updated mid-read) is acceptable here because `account_status` values
        # NEVER feed ExecutionGate/kill-switch math (that comparison uses
        # `_native_current_equity`, read on the strategy's own thread — see
        # `_resolve_session_start_equity`'s docstring). `_read_real_account_status`
        # is already try/except-isolated so a torn/failed read degrades only
        # this display field. Do NOT wire this into safety-critical logic
        # without first re-architecting it through `call_soon_threadsafe` (or
        # equivalent) to read on the engine's own thread.
        # (`_is_real_lane` already computed above, for the G2 scheduling gate.)
        real_account: Optional[dict] = None
        if _is_real_lane and self._instrument_id is not None:
            real_account = _read_real_account_status(self._strategy, self._instrument_id)

        # G6-b: once, after the FIRST successful REAL venue account read on
        # a real lane, best-effort re-anchor ExecutionGate.session_start_equity
        # to venue reality instead of leaving it pinned to the operator
        # --capital baseline for the whole session. WIRED DEFENSIVELY;
        # empirical validation pending a real testnet session (owner
        # Default-B category).
        #
        # THREAD-SAFETY: mutating `session_start_equity` from THIS thread
        # would repeat the exact anti-pattern this module already documents
        # above as unsafe for safety-critical state (`real_account` here is
        # a best-effort DISPLAY-ONLY read). Instead, only the ALREADY-READ
        # (immutable) float value is handed off; the actual re-anchor call
        # (re-reading the account fresh AND mutating the gate) runs on the
        # engine's own event-loop thread via `call_soon_threadsafe` — the
        # same dispatch pattern already used by `_FlattenFileWatcherThread`
        # for its own safety-critical order submission.
        #
        # Never blocks this publish tick and never raises: scheduling
        # failure (or no node reference) silently no-ops and the
        # operator-capital baseline stays in effect (fail-safe — this can
        # only ever make the baseline MORE accurate, never regress it).
        # DISABLED (JD RONDA 2, fix/live-order-lifecycle-r1): the venue-equity
        # re-anchor is a FRAME-MIXING hazard and is intentionally NOT wired.
        # `reanchor_session_start_equity` would set `session_start_equity` to the
        # VENUE-frame equity, but the daily-loss comparison subtracts
        # `_native_current_equity` — the strategy's INTERNAL ledger seeded from
        # `--capital`, never re-seeded from the venue. Mixing the two frames
        # breaks the switch in BOTH directions: with a typical testnet faucet
        # balance (venue >> --capital) `session_loss = venue - internal` clears
        # `max_daily_loss` on the first check → INSTANT spurious trip (sticky
        # across restarts, bricks the lane); with venue < --capital, protection
        # is silently LOWERED. Correctly anchoring to venue equity requires
        # re-seeding BOTH sides of the subtraction into the venue frame AND
        # validating against a real testnet session (Default-B) — a deferred
        # follow-up. Until then the operator-capital baseline (internally
        # consistent with `_native_current_equity`) is the fail-safe default.
        # The G6-a post-close trip (execution_gate.check_daily_loss_and_maybe_trip)
        # is unaffected — it is same-frame and remains active.
        self._kill_switch_reanchor_attempted = True  # never schedule the re-anchor

        if real_account is not None:
            account_status = {
                "balance": round(real_account["balance"], 4),
                "equity": round(real_account["equity"], 4),
                "initial_capital": round(self._initial_capital, 4),
                "connected": connected,
                "data_stale": data_stale,
                "last_data_ts": last_data_ts,
                "source": "venue",
            }
        else:
            account_status = {
                "balance": round(capital, 4),
                "equity": round(capital, 4),
                "initial_capital": round(self._initial_capital, 4),
                "connected": connected,
                "data_stale": data_stale,
                "last_data_ts": last_data_ts,
                "source": "internal_ledger",
            }

        # Flatten-watcher observability (JD round-1 fix F9): surfaces the
        # outcome of the LAST scheduled panic-button close so a failure inside
        # close_all_positions() (or a scheduling failure) is visible to the
        # operator instead of silently swallowed. None/None when no flatten has
        # ever been triggered for this session.
        # flatten_retry_count/flatten_last_attempt_ts (mainnet hardening Item 5):
        # richer "flatten stuck" signal — distinguishes "failed once" from
        # "stuck retrying for minutes" instead of collapsing every scheduling
        # failure into the same last_result="schedule_failed" string.
        flatten_last_result: Optional[str] = None
        flatten_last_error: Optional[str] = None
        flatten_retry_count = 0
        flatten_last_attempt_ts: Optional[float] = None
        # flatten_execution_failure_count (mainnet hardening JD fix): tracks
        # consecutive close-EXECUTION failures/rejections, separate from
        # flatten_retry_count above (which only tracks SCHEDULING failures) —
        # see _FlattenFileWatcherThread.flatten_execution_failure_count docstring.
        flatten_execution_failure_count = 0
        try:
            if self._flatten_watcher is not None:
                flatten_last_result = getattr(self._flatten_watcher, "last_result", None)
                flatten_last_error = getattr(self._flatten_watcher, "last_error", None)
                flatten_retry_count = int(
                    getattr(self._flatten_watcher, "flatten_retry_count", 0) or 0
                )
                flatten_last_attempt_ts = getattr(
                    self._flatten_watcher, "flatten_last_attempt_ts", None
                )
                flatten_execution_failure_count = int(
                    getattr(self._flatten_watcher, "flatten_execution_failure_count", 0) or 0
                )
        except Exception:
            flatten_last_result = None
            flatten_last_error = None
            flatten_retry_count = 0
            flatten_last_attempt_ts = None
            flatten_execution_failure_count = 0

        # Session lane (Finding 2, paso8-real-execution-cockpit): derive from the
        # SAME precedence used to build the exec client (mainnet_exec > testnet >
        # paper). Previously this collapsed to "testnet"/"mainnet" only, silently
        # mislabeling the default paper lane as "mainnet".
        if getattr(self._args, "mainnet_exec", False):
            _mode = "mainnet"
        elif getattr(self._args, "testnet", False):
            _mode = "testnet"
        else:
            _mode = "paper"

        evaluation_metadata: dict = {}
        entry_metadata: dict = {}
        protection_faults: Optional[dict] = None
        depth_feed_status: Optional[dict] = None
        try:
            depth_provider = getattr(self._strategy, "_live_depth_status_provider", None)
            if callable(depth_provider):
                try:
                    depth_feed_status = depth_provider(now_ms)
                except TypeError:
                    depth_feed_status = depth_provider()
        except Exception:
            depth_feed_status = None
        try:
            ev_fn = getattr(self._strategy, "evaluation_result_metadata", None)
            if callable(ev_fn):
                evaluation_metadata.update(ev_fn() or {})
        except Exception:
            evaluation_metadata = {}
        try:
            entry_fn = getattr(self._strategy, "entry_execution_result_metadata", None)
            if callable(entry_fn):
                entry_metadata.update(entry_fn() or {})
        except Exception:
            entry_metadata = {}
        try:
            fault_fn = getattr(self._strategy, "protection_fault_status", None)
            if callable(fault_fn):
                raw_faults = fault_fn()
                if isinstance(raw_faults, dict):
                    protection_faults = {
                        "count": int(raw_faults.get("count", 0) or 0),
                        "last": raw_faults.get("last"),
                        "recorded": int(raw_faults.get("recorded", 0) or 0),
                    }
        except Exception:
            protection_faults = None
        if evaluation_metadata.get("evaluation_mode") in ("interval", "on_change"):
            entry_metadata.setdefault("entry_order", "market")
            entry_metadata.setdefault("entries_killed", 0)
        # T10 (S6/S12): periodic execution mass status observability — last
        # exchange time it ran, last result and completed-pass count. Only
        # present when the reconciler is installed (intrabar real venue).
        mass_status_reconciliation: Optional[dict] = None
        try:
            reconciler = getattr(self._strategy, "_live_mass_status_reconciler", None)
            status_getter = getattr(reconciler, "status", None)
            if callable(status_getter):
                raw_mass_status = status_getter()
                if isinstance(raw_mass_status, dict):
                    mass_status_reconciliation = raw_mass_status
        except Exception:
            mass_status_reconciliation = None

        user_stream_status: Optional[dict] = None
        try:
            watcher = getattr(self._strategy, "_live_user_stream_watcher", None)
            status_getter = getattr(watcher, "status", None)
            if callable(status_getter):
                raw_watch = status_getter()
                if isinstance(raw_watch, dict):
                    user_stream_status = raw_watch
        except Exception:
            user_stream_status = None

        data_pump_stats: Optional[dict] = None
        try:
            node_ref = getattr(self, "_node", None)
            engine_ref = (
                getattr(getattr(node_ref, "kernel", None), "data_engine", None)
                if node_ref is not None else None
            )
            pump_ref = getattr(engine_ref, "_data_pump", None) if engine_ref is not None else None
            pump_getter = getattr(pump_ref, "stats", None)
            if callable(pump_getter):
                raw_pump = pump_getter()
                if isinstance(raw_pump, dict) and raw_pump:
                    data_pump_stats = raw_pump
        except Exception:
            data_pump_stats = None

        data_delay_stats: Optional[dict] = None
        try:
            dd_fn = getattr(self._strategy, "data_delay_status", None)
            if callable(dd_fn):
                raw_dd = dd_fn()
                if isinstance(raw_dd, dict) and raw_dd:
                    data_delay_stats = raw_dd
        except Exception:
            data_delay_stats = None

        loop_lag_stats: Optional[dict] = None
        loop_lag_startup: Optional[dict] = None
        monitor = getattr(self, "_loop_lag_monitor", None)
        # D (T5g): only count session lag after the node is running and the
        # first book is valid; start-up seeding lag stays separately reported.
        mark_ready = getattr(monitor, "mark_ready", None)
        if (
            not self._loop_lag_ready
            and callable(mark_ready)
            and self._node is not None
            and bool(getattr(self._node, "is_running", False))
        ):
            first_book_valid = True
            if depth_feed_status is not None:
                first_book_valid = bool(
                    isinstance(depth_feed_status, dict)
                    and depth_feed_status.get("book_valid") is True
                )
            elif callable(getattr(self._strategy, "_live_depth_status_provider", None)):
                first_book_valid = False
            if first_book_valid:
                try:
                    mark_ready()
                    self._loop_lag_ready = True
                except Exception:
                    pass
        stats_getter = getattr(monitor, "stats", None)
        if callable(stats_getter):
            try:
                loop_lag_stats = dict(stats_getter())
            except Exception:
                loop_lag_stats = None
        startup_getter = getattr(monitor, "startup_stats", None)
        if callable(startup_getter):
            try:
                startup = dict(startup_getter())
                if startup:
                    loop_lag_startup = startup
            except Exception:
                loop_lag_startup = None
        snapshot = {
            **({"market_data": self._market_data_getter()} if self._market_data_getter else {}),
            **({"depth_feed": depth_feed_status} if depth_feed_status is not None else {}),
            "loop_lag": loop_lag_stats,
            **({"loop_stall": self.loop_stall.stats()} if self.loop_stall is not None else {}),
            **(
                {"loop_lag_startup": loop_lag_startup}
                if loop_lag_startup is not None else {}
            ),
            **({"data_delay": data_delay_stats} if data_delay_stats is not None else {}),
            **({"data_pump": data_pump_stats} if data_pump_stats is not None else {}),
            "indicator_engine": self._indicator_engine,
            "status": _status,
            **({"exit_retry": _exit_retry} if _exit_retry is not None else {}),
            "strategy": self._args.strategy,
            "symbol": "BTCUSDT-PERP",
            "mode": _mode,
            "execution_venue": self._execution_venue,
            "capital": round(capital, 4),
            "initial_capital": round(self._initial_capital, 4),
            "pnl_total": pnl_total,
            "pnl_pct": pnl_pct,
            **(
                {
                    "result_incomplete": True,
                    "result_incomplete_reason": str(_incomplete_reason),
                }
                if _incomplete_reason else {}
            ),
            "position": position_data,
            "open_orders": open_orders_snapshot,
            **({"episode_state": episode_status} if episode_status is not None else {}),
            **({"pending_exit": {
                "reason": pending.get("reason"),
                "exit_client_order_id": str(pending.get("exit_client_order_id") or "") or None,
                "intended_price": pending.get("intended_price"),
            }} if (pending := getattr(self._strategy, "_pending_native_exit", None)) else {}),
            "equity_history": [list(p) for p in self._equity_history],
            "trade_history": all_trades,
            **({"maker_cycle_undrained": True}
               if getattr(self._strategy, "_maker_cycle_undrained_at_stop", False) else {}),
            "recent_trades": all_trades[-10:],  # backwards compat: last 10
            "signal_log": signal_log,
            "ohlc_5m": list(self._ohlc_5m_buffer),
            "indicators": indicators,
            "rolling_metrics": rolling_metrics,
            "signals_today": len(trade_history),
            "last_signal": last_signal,
            "heartbeat_ts": now_ms,
            "uptime_s": uptime_s,
            "pid": os.getpid(),  # for orphan detection after backend restart
            "session_id": getattr(self._args, "session_id", None),
            "campaign_id": getattr(self._args, "campaign_id", None),
            "candidate_id": getattr(self._args, "candidate_id", None),
            "strategy_yaml_sha256": getattr(self._args, "strategy_yaml_sha256", None),
            **(
                self._strategy.macro_evaluation_observation()
                if callable(getattr(self._strategy, "macro_evaluation_observation", None))
                else {"macro_evaluation_decision_counts": None, "last_macro_evaluation_decision": None}
            ),
            "reconciliation": self._reconciliation,
            # G2 (RONDA 2 defensive fix): read-only surface for the one-shot
            # post-connect venue-position check's decision dict (None until
            # the check has run, e.g. non-real lanes or before node.run() has
            # connected). See `_run_post_connect_position_check`/
            # `_decide_post_connect_position_check`.
            "post_connect_position_alert": getattr(
                self._strategy, "_post_connect_position_alert", None
            ),
            "gate_status": gate_status,
            "account_status": account_status,
            "flatten_last_result": flatten_last_result,
            "flatten_last_error": flatten_last_error,
            "flatten_retry_count": flatten_retry_count,
            "flatten_last_attempt_ts": flatten_last_attempt_ts,
            "flatten_execution_failure_count": flatten_execution_failure_count,
            **evaluation_metadata,
            **entry_metadata,
            **(
                {
                    "protection_faults": protection_faults,
                    "protection_fault_count": protection_faults["count"],
                    "protection_fault_last": protection_faults["last"],
                }
                if protection_faults is not None else {}
            ),
            **(
                {"mass_status_reconciliation": mass_status_reconciliation}
                if mass_status_reconciliation is not None else {}
            ),
            **(
                {"user_stream": user_stream_status}
                if user_stream_status is not None else {}
            ),
            **(
                {"market_stream": [m.status() for m in market_streams]}
                if (market_streams := getattr(
                    self._strategy, "_live_market_resubscribers", (),
                )) else {}
            ),
            "position_net": getattr(
                getattr(self._strategy, "_live_position_net", None), "state", "none",
            ),
        }
        # Phase 6: sanitize non-finite values before JSON serialization.
        # _atomic_write_json uses allow_nan=False as final defense; this
        # sanitizer prevents NaN/Infinity/-Infinity from reaching it.
        return _sanitize_finite(snapshot)

    def _reanchor_kill_switch_baseline(self) -> None:
        """DORMANT / NOT CALLED (disabled in JD RONDA 2 — see
        `_resolve_session_start_equity`'s docstring and the DISABLED block in
        `_build_snapshot`). Retained only to document the deferred venue-equity
        re-anchor design; there are NO call sites. Do NOT re-wire it without
        also re-seeding `current_equity` into the venue frame AND validating
        against a real testnet session — as written it re-anchors
        `session_start_equity` into the VENUE frame while the daily-loss check
        subtracts the internal `--capital`-frame `_native_current_equity`, a
        frame mismatch that trips the kill-switch spuriously (venue >> capital)
        or lowers its protection (venue < capital).

        G6-b (design, if ever correctly re-enabled): would re-read the REAL
        venue account FRESH on the engine's own thread and, only on a finite
        equity, re-anchor `ExecutionGate.session_start_equity` via
        `ExecutionGate.reanchor_session_start_equity` (itself fail-safe on a
        bad/unavailable reading). Never raises.
        """
        try:
            gate = getattr(getattr(self._strategy, "_config", None), "execution_gate", None)
            if gate is None or self._instrument_id is None:
                return
            real_account = _read_real_account_status(self._strategy, self._instrument_id)
            if real_account is None:
                self._log.warning(
                    "Kill-switch baseline re-anchor: REAL venue account not "
                    "(yet) readable — keeping the operator-capital baseline."
                )
                return
            gate.reanchor_session_start_equity(real_account.get("equity"))
        except Exception as exc:
            self._log.warning(
                "Kill-switch baseline re-anchor failed on engine thread: %s "
                "— keeping the existing baseline (fail-safe).",
                exc,
            )

    def run(self) -> None:
        os.makedirs(os.path.dirname(self._SNAPSHOT_FILE), exist_ok=True)
        while True:
            self._flush_requested.wait(self._INTERVAL_S)
            self._flush_requested.clear()
            if self._stop_event.is_set():
                break
            try:
                snapshot = self._build_snapshot()
                # G16 fix (fix/live-order-lifecycle-r1): re-check the stop
                # signal AFTER building the snapshot (which can itself take
                # arbitrarily long — it re-reads the native ledger / real
                # venue account) and BEFORE writing it. `stop()` is always
                # called by main() strictly BEFORE `join(timeout=2.0)`, so if
                # this iteration was still in flight when stop() fired, by
                # the time we reach this check `_stop_event` is ALREADY set
                # — regardless of how long `_build_snapshot()` took or
                # whether `join()`'s timeout has already elapsed. Skipping
                # the write here closes the race where a slow/late iteration
                # writes a stale status="running" snapshot AFTER
                # `write_final_snapshot()`'s authoritative status="offline"
                # write, which would otherwise silently become the last
                # (and therefore effectively lost) persisted state. See
                # backend_nautilus/tests/test_live_shutdown_persistence.py.
                with self._write_lock:
                    if self._stop_event.is_set():
                        self._log.debug(
                            "Publisher: stop signaled during snapshot build — "
                            "skipping this write (final offline snapshot wins)."
                        )
                        break
                    _write_signed_session_snapshot(self._SNAPSHOT_FILE, snapshot, self._log, self._signing_key)
            except Exception as exc:
                self._log.debug("Publisher error: %s", exc)

    def flush_now(self) -> None:
        """Event-driven snapshot flush (G9 defensive fix).

        On a started publisher this only asks its thread, also after stop():
        the strategy never waits for the disk (T37), and the shutdown owner
        writes the last state. A never-started publisher writes here.

        Wired to `strategy._config.live_snapshot_flush_callback` in `main()`
        (all 3 live lanes) and called by `YAMLSignalStrategy.on_position_opened`/
        `on_position_closed` immediately on the strategy event thread, IN
        ADDITION to the normal 500ms timer loop below. Closes the
        "opened-but-not-yet-snapshotted" crash race: without this, a crash in
        the up-to-500ms gap right after a position opens/closes leaves
        `persisted_position=None` on restart, so the fail-closed reconcile
        refuse-to-arm guards (testnet-exec G1/G2, mainnet F1) never fire even
        though a real position may still be open.

        Safe to call concurrently with the timer loop: `_atomic_write_json`
        writes to a unique `tempfile.NamedTemporaryFile` per call (never the
        fixed `snapshot_file_tmp` path) then `os.replace`s atomically, so two
        concurrent writers never collide on the same temp file — the file
        just ends up with whichever snapshot wrote last, both are valid.

        Best-effort: never raises — a snapshot write failure must never
        affect order/position handling on the calling (strategy event) thread.
        """
        if self.ident is not None:
            self._flush_requested.set()
            return
        try:
            snapshot = self._build_snapshot()
            _write_signed_session_snapshot(self._SNAPSHOT_FILE, snapshot, self._log, self._signing_key)
        except Exception as exc:
            self._log.debug("Synchronous flush-on-event snapshot error: %s", exc)

    def stop(self) -> None:
        """Signal the 500ms publisher loop to stop. Does NOT write a snapshot.

        The authoritative final snapshot (full, status='offline') is written by
        write_final_snapshot() from main()'s finally block AFTER node.stop(), so
        the final force-closed trade appended by on_stop() is included. Writing
        a slim sentinel here (as before) would overwrite the full snapshot and
        discard trade_history at the exact moment persistence matters most.
        """
        self._stop_event.set()
        self._flush_requested.set()

    def write_final_snapshot(self) -> None:
        """Persist the authoritative FULL final snapshot (status='offline').

        Must be called AFTER node.stop() (which force-closes any open native
        position via on_stop()/close_all_positions(), appending the final trade
        to the native ledger) and AFTER publisher.join() (so the 500ms daemon
        loop cannot race and overwrite this write with a stale 'running'
        snapshot). Best-effort: never raises, so shutdown always completes.
        """
        try:
            snapshot = self._build_snapshot()  # re-reads native ledger incl. final trade
            snapshot["status"] = "offline"
            snapshot["heartbeat_ts"] = int(time.time() * 1000)
            # A periodic write still on the disk must end first; writing over it
            # would let it land last. Without the lock the state stays "running".
            lock = getattr(self, "_write_lock", None)
            if lock is not None and not lock.acquire(timeout=self._FINAL_WRITE_WAIT_S):
                self._log.warning(
                    "Could not persist final offline snapshot: a periodic write "
                    "is still blocked after %.0f s", self._FINAL_WRITE_WAIT_S,
                )
                return
            try:
                _write_signed_session_snapshot(self._SNAPSHOT_FILE, snapshot, self._log, self._signing_key, final=True)
            finally:
                if lock is not None:
                    lock.release()
            self._log.info(
                "Final offline snapshot persisted: %d trades",
                len(snapshot.get("trade_history", [])),
            )
        except Exception as exc:
            self._log.warning("Could not persist final offline snapshot: %s", exc)


# ── OI REST polling thread ────────────────────────────────────────────────────

class _OIPollerThread(threading.Thread):
    """Background daemon that polls Binance Futures OI REST every 60s.

    Keeps OITrackerActor alive in live mode: after startup seed from parquet,
    this thread pushes fresh OI values so the 12 OI indicators keep updating.

    Endpoint: GET https://fapi.binance.com/fapi/v1/openInterest?symbol=BTCUSDT
    Response: {"openInterest": "12345.678", "time": 1234567890000}

    Retries up to 3 times with 5s backoff on transient HTTP errors.
    Silently skips if the OI actor is not yet available.
    """

    _BINANCE_FAPI = "https://fapi.binance.com/fapi/v1/openInterest?symbol=BTCUSDT"
    _POLL_INTERVAL_S = 60
    _RETRY_ATTEMPTS = 3
    _RETRY_DELAY_S = 5

    def __init__(
        self, oi_actor: Any, testnet: bool = False, freshness_tracker: Any = None
    ) -> None:
        super().__init__(daemon=True, name="OIPoller")
        self._oi_actor = oi_actor
        # B2/M4: when set, touch("open_interest") after a successful inject so the
        # per-condition staleness gate in TriggerEvaluator activates in live. None
        # in backtest / when the strategy has no tracker (gate stays inert).
        self._freshness_tracker = freshness_tracker
        self._stop_event = threading.Event()
        self._log = logging.getLogger("live.oi_poller")
        # G17 (deliberate, do NOT "fix" this to point at demo-fapi): this poller
        # ALWAYS hits mainnet fapi.binance.com, even on the testnet lane
        # (`testnet=True`). Two independent reasons this is intentional, not a
        # bug: (1) Open Interest is read-only public market data — it is not an
        # order/account endpoint, so there is no testnet-vs-mainnet account
        # isolation concern in querying it; (2) Binance's testnet
        # (demo-fapi.binance.com) does not reliably serve a usable
        # openInterest/OI-history endpoint, so pointing here would just break
        # OI polling on the testnet lane for no isolation benefit. OI for
        # BTCUSDT is effectively identical across both networks. `testnet` is
        # accepted as a constructor arg (for symmetry with call sites and any
        # future divergence) but intentionally unused for URL selection today.
        self._url = self._BINANCE_FAPI

    def _fetch_oi(self) -> Optional[tuple]:
        """Fetch (oi_value, ts_ms) from Binance REST. Returns None on failure."""
        import urllib.request
        import urllib.error
        import json as json_lib

        for attempt in range(1, self._RETRY_ATTEMPTS + 1):
            try:
                with urllib.request.urlopen(self._url, timeout=10) as resp:
                    data = json_lib.loads(resp.read().decode())
                oi_val = float(data["openInterest"])
                ts_ms = float(data.get("time", time.time() * 1000))
                return oi_val, ts_ms
            except urllib.error.HTTPError as exc:
                self._log.warning(
                    "OI REST HTTP error (attempt %d/%d): %s", attempt, self._RETRY_ATTEMPTS, exc
                )
            except Exception as exc:
                self._log.warning(
                    "OI REST error (attempt %d/%d): %s", attempt, self._RETRY_ATTEMPTS, exc
                )
            if attempt < self._RETRY_ATTEMPTS:
                if self._stop_event.wait(self._RETRY_DELAY_S):
                    return None  # stop requested during retry delay
        return None

    def run(self) -> None:
        self._log.info("OI poller started — polling every %ds", self._POLL_INTERVAL_S)
        while not self._stop_event.wait(self._POLL_INTERVAL_S):
            result = self._fetch_oi()
            if result is None:
                self._log.warning("OI fetch failed after %d retries — skipping cycle.", self._RETRY_ATTEMPTS)
                continue
            oi_val, ts_ms = result
            try:
                self._oi_actor.inject_oi_live(oi_val, ts_ms)
                # B2/M4: mark the open_interest source fresh so oi_* conditions
                # are gated on staleness during subsequent REST gaps.
                if self._freshness_tracker is not None:
                    try:
                        self._freshness_tracker.touch("open_interest", ts_ms)
                    except Exception as exc:
                        self._log.debug("freshness touch(open_interest) failed: %s", exc)
                self._log.info("OI updated: oi=%.4f ts_ms=%.0f", oi_val, ts_ms)
            except Exception as exc:
                self._log.warning("inject_oi_live error: %s", exc)

    def stop(self) -> None:
        self._stop_event.set()


# ── Heartbeat thread ───────────────────────────────────────────────────────────

class _HeartbeatThread(threading.Thread):
    """Background thread that logs capital/position/price every N seconds."""

    def __init__(self, strategy: Any, registry: Any, interval: int) -> None:
        super().__init__(daemon=True, name="LiveHeartbeat")
        self._strategy = strategy
        self._registry = registry
        self._interval = interval
        self._stop_event = threading.Event()
        self._log = logging.getLogger("live.heartbeat")

    def run(self) -> None:
        while not self._stop_event.wait(self._interval):
            try:
                price = self._registry.get("ohlcv_close") or self._registry.get("ohlcv_4h_close")
                # ADR-004: native path reads _native_current_equity; compat reads _sim.capital
                if getattr(self._strategy, "_sim", None) is None:
                    capital = float(getattr(self._strategy, "_native_current_equity", 0.0))
                else:
                    capital = self._strategy._sim.capital
                position = getattr(self._strategy, "_current_position", None)
                pos_str = "FLAT"
                if position is not None:
                    side = getattr(position, "side", "?")
                    ep = getattr(position, "entry_price", 0.0)
                    pos_str = f"{side}@{ep:.2f}"
                self._log.info(
                    "[HEARTBEAT] capital=%.2f | position=%s | price=%s",
                    capital, pos_str, f"{price:.2f}" if price else "N/A",
                )
            except Exception as exc:
                self._log.debug("Heartbeat error: %s", exc)

    def stop(self) -> None:
        self._stop_event.set()


# ── Stop-file watcher thread ───────────────────────────────────────────────────

class _StopFileWatcherThread(threading.Thread):
    """Daemon thread that polls the stop-file and triggers graceful shutdown.

    Shutdown determination: node.run() BLOCKS the main thread via
    loop.run_until_complete(run_async()). Setting _shutdown_requested alone does NOT
    return node.run() — there is no internal poll loop checking that event. The way
    to stop is node.stop(), BUT node.stop() internally calls loop.create_task(), which
    is not thread-safe from this daemon thread. So the watcher schedules node.stop()
    on the loop's own thread via loop.call_soon_threadsafe(node.stop); that runs
    create_task where the loop lives and wakes run_until_complete() so node.run()
    unblocks on the main thread. Fallback: if scheduling raises (e.g. loop closed), we
    fire os.kill(os.getpid(), signal.SIGINT) to invoke the existing SIGINT handler.

    Lifecycle:
      - Started BEFORE node.run() (in main) so it can catch a stop-file written
        during session initialization.
      - Stopped in the finally block BEFORE heartbeat/oi_poller/publisher stop so it
        cannot double-trigger node.stop() after we already stopped.
      - One-shot: breaks out of the poll loop after triggering shutdown once.
    """

    def __init__(
        self,
        node: Any,
        stop_file: str,
        shutdown_event: threading.Event,
    ) -> None:
        super().__init__(daemon=True, name="StopFileWatcher")
        self._node = node
        self._stop_file = stop_file
        self._shutdown_event = shutdown_event
        self._watcher_stop = threading.Event()
        self._log = logging.getLogger("live.stop_watcher")
        # Set once this watcher has triggered node.stop() (so the main finally
        # block does NOT call node.stop() a second time → avoids double on_stop()).
        self.fired = threading.Event()

    def run(self) -> None:
        self._log.debug("Stop-file watcher started — polling %s every 1s", self._stop_file)
        while not self._watcher_stop.wait(1.0):
            if os.path.exists(self._stop_file):
                self._log.info(
                    "Stop-file detected — requesting graceful shutdown via node.stop()..."
                )
                self._shutdown_event.set()
                try:
                    # node.stop() internally calls loop.create_task(), which is NOT
                    # thread-safe to invoke from this daemon thread. Schedule it on the
                    # event loop's own thread via call_soon_threadsafe: create_task then
                    # runs where the loop lives, AND this wakes loop.run_until_complete()
                    # so node.run() unblocks on the main thread and the graceful
                    # shutdown (node.stop -> _save_state -> recorder.flush -> dispose)
                    # proceeds.
                    self._node.kernel.loop.call_soon_threadsafe(self._node.stop)
                except Exception as exc:
                    self._log.warning(
                        "Scheduling node.stop() failed in stop-file watcher: %s — "
                        "falling back to SIGINT to unblock node.run()",
                        exc,
                    )
                    try:
                        import signal as _signal
                        os.kill(os.getpid(), _signal.SIGINT)
                    except Exception as sig_exc:
                        self._log.error("SIGINT fallback also failed: %s", sig_exc)
                # Mark that THIS watcher triggered the stop, so the main finally
                # block skips its own node.stop() call (no double on_stop()).
                self.fired.set()
                # One-shot: stop polling after triggering shutdown
                break

    def stop(self) -> None:
        """Signal the watcher to exit its poll loop without triggering shutdown."""
        self._watcher_stop.set()


def _flatten_strategy_position(strategy: Any, instrument_id: Any) -> None:
    from backend_nautilus.signals.yaml_signal_strategy import (
        ExitSignal,
        _live_intrabar_active,
    )

    if (
        _live_intrabar_active(strategy)
        and getattr(strategy, "_current_position", None) is not None
    ):
        # Live intrabar sessions own closes through IntrabarProtection
        # (T17/S6): route the stale-position flatten through that single owner
        # so a close already in flight is never duplicated by the watchdog.
        owner = strategy._protection_owner()
        if owner.close_in_flight or owner._has_live_market_close():
            return
        price = strategy._owner_last_price_fallback()
        now_ms = strategy._owner_now_ms(None)
        sent = strategy._submit_native_exit(
            ExitSignal("stale_position_flatten", price), price, now_ms,
        )
        if not sent and not (
            owner.close_in_flight or owner._has_live_market_close()
            # A refused close is waiting for its next slot: it is on its way.
            or owner.close_retry_at_ms is not None
        ):
            raise RuntimeError(
                "stale-position flatten close was not dispatched by protection",
            )
        return
    if getattr(strategy, "_maker_drain", None) is not None:
        strategy.request_maker_flatten()
    else:
        strategy.close_all_positions(instrument_id)


def _maker_flatten_pending(strategy: Any) -> bool:
    if getattr(strategy, "_maker_drain", None) is None:
        return False
    return (getattr(strategy, "_limit_entry", None) is not None
            or getattr(strategy, "_pending_native_entry", None) is not None
            or strategy.has_open_protective_orders())


class _FlattenFileWatcherThread(threading.Thread):
    """Background thread that polls for a flatten-request file (panic button).

    Unlike ``_StopFileWatcherThread``, this watcher does NOT shut the node down —
    it only triggers ``strategy.close_all_positions()`` (the same native-close path
    used by graceful shutdown and the kill-switch full-exit retry, see
    ``yaml_signal_strategy.py``'s ``close_all_positions`` call sites) and keeps
    polling afterwards so the session stays alive and the operator can keep
    monitoring / flatten again later if a new position opens.

    Semantics:
      - Once-per-request: the flatten-request file is consumed (deleted) immediately
        after triggering, so a single POST /api/nautilus/live/flatten fires exactly
        one flatten action (not re-triggered on every poll tick).
      - No-op when flat: if there is no open position, ``close_all_positions()`` is
        still safe to call (idempotent no-op inside Nautilus), but we log a distinct
        "nothing to flatten" message instead of a panic warning.
      - Backtest guard: this watcher is only ever constructed/started from this
        live-only runner's ``main()`` — it is never imported or run during backtest.
        As defense-in-depth (and to make the invariant unit-testable), ``check_once``
        additionally refuses to act unless the strategy's ``_config.live_mode`` is
        True, matching the same guard other live-only mechanisms
        (e.g. ``_reconcile_real_state`` mainnet lane, ``close_all_positions`` on_stop)
        rely on elsewhere in this module and in ``yaml_signal_strategy.py``.
    """

    def __init__(
        self,
        node: Any,
        strategy: Any,
        instrument_id: Any,
        flatten_file: str,
        poll_interval: float = 1.0,
    ) -> None:
        super().__init__(daemon=True, name="FlattenFileWatcher")
        self._node = node
        self._strategy = strategy
        self._instrument_id = instrument_id
        self._flatten_file = flatten_file
        self._poll_interval = poll_interval
        self._watcher_stop = threading.Event()
        self._log = logging.getLogger("live.flatten_watcher")
        # Observability/testing: number of times a flatten was actually triggered
        # (i.e. successfully SCHEDULED — see fail-closed note on check_once below).
        self.fired_count = 0
        # Outcome of the LAST scheduled close_all_positions() call, surfaced by
        # the publisher into the snapshot (flatten_last_result/flatten_last_error)
        # so a failure inside close_all_positions() is never silently swallowed
        # (JD round-1 fix F9). None until a flatten has actually been scheduled.
        #
        # G10 (terminal confirmation): "ok" on mere SUBMISSION is a lie — a
        # submitted close_all_positions() call is NOT a confirmed flat
        # position (the venue fill is async). last_result now goes through
        # "pending" -> "ok" (confirmed flat, i.e. `_current_position is None`
        # observed on a LATER poll tick) or "unconfirmed" (no flat observed
        # within `confirm_timeout_s`). A synchronous scheduling/submission
        # EXCEPTION still reports "error" immediately (that failure IS known
        # at submission time, unlike a genuine fill).
        self.last_result: Optional[str] = None
        self.last_error: Optional[str] = None
        # G10: confirmation deadline (seconds) for a pending flatten to observe
        # `_current_position is None` before being marked "unconfirmed".
        self.confirm_timeout_s: float = 30.0
        self._pending_confirmation: bool = False
        self._pending_since: Optional[float] = None
        # Richer "flatten stuck" signal (mainnet hardening Item 5): distinguishes
        # a single failed schedule attempt from a run of consecutive failures
        # (e.g. the event loop stays closed for minutes). Increments on every
        # consecutive scheduling FAILURE, resets to 0 on a successful schedule
        # (whether or not the scheduled close_all_positions() itself later
        # succeeds — that outcome is last_result/last_error, tracked separately).
        self.flatten_retry_count: int = 0
        # Updated on EVERY scheduling attempt (success or failure) so the
        # cockpit can tell "still retrying" from "gave up N minutes ago".
        self.flatten_last_attempt_ts: Optional[float] = None
        # Consecutive close-EXECUTION failures (mainnet hardening JD fix):
        # `flatten_retry_count` above only tracks SCHEDULING failures
        # (`call_soon_threadsafe` itself raising) — a venue that repeatedly
        # REJECTS the close (last_result="error" from
        # `_run_flatten_and_capture`) leaves `flatten_retry_count` at 0,
        # indistinguishable from "failed once". This counter increments on
        # every execution failure/rejection and resets to 0 on a successful
        # flatten, so the cockpit can tell "scheduling is stuck" apart from
        # "the venue keeps rejecting the close" — both are "stuck", but for
        # different reasons requiring different operator action.
        self.flatten_execution_failure_count: int = 0
        # Bounded/observable guard against an unbounded close_all_positions()
        # resubmission loop (mainnet hardening JD fix): if `os.remove()` on
        # the consumed flatten-file fails (e.g. the file is locked), the file
        # would otherwise still be present on the NEXT poll tick and get
        # re-scheduled as a brand-new flatten request forever. `_removal_stuck`
        # marks that this exact file was already scheduled+executed once, so
        # subsequent ticks only retry the removal (never resubmit the close).
        self._removal_stuck: bool = False
        self.flatten_removal_failure_count: int = 0

    def run(self) -> None:
        self._log.debug(
            "Flatten-file watcher started — polling %s every %.1fs",
            self._flatten_file, self._poll_interval,
        )
        while not self._watcher_stop.wait(self._poll_interval):
            self.check_once()

    def _run_flatten_and_capture(self, instrument_id: Any) -> None:
        """Runs on the event-loop thread (scheduled via call_soon_threadsafe).

        Wraps `strategy.close_all_positions()` so an exception raised while
        submitting the panic-button close (e.g. the venue rejects a reduce-only
        order) is captured into `last_result`/`last_error` instead of being
        swallowed by the event loop's default exception handler — the operator
        must be able to see a failed flatten in the next snapshot, not just a
        silent no-op panic button.
        """
        try:
            _flatten_strategy_position(self._strategy, instrument_id)
            # G10: submission succeeding is NOT a confirmed flat — the venue
            # fill is async. Report "pending" and arm the confirmation poll;
            # `_check_pending_confirmation` (called every poll tick from
            # `check_once`) flips this to "ok" once `_current_position is
            # None` is actually observed, or to "unconfirmed" on timeout.
            self.last_result = "pending"
            self.last_error = None
            self._pending_confirmation = True
            self._pending_since = time.time()
            # Successful execution — reset the consecutive-execution-failure
            # counter (mirrors the scheduling-side flatten_retry_count reset).
            self.flatten_execution_failure_count = 0
        except Exception as exc:
            self._log.error(
                "close_all_positions() raised during flatten — position may "
                "still be OPEN: %s",
                exc, exc_info=True,
            )
            self.last_result = "error"
            self.last_error = str(exc)
            self.flatten_execution_failure_count += 1
            self._pending_confirmation = False
            self._pending_since = None

    def _check_pending_confirmation(self) -> None:
        """G10: poll for terminal confirmation of a PENDING flatten.

        Called on EVERY `check_once()` tick (independent of whether a new
        flatten-file is present) so a flatten scheduled on a previous tick
        keeps getting checked until it resolves. Confirmation source: a
        genuine flat position observed via `strategy._current_position is
        None` — the same field the rest of this module already treats as the
        authoritative "is a position open" signal (see `has_position` in
        `check_once` and the watchdog below). This is a best-effort read from
        the watcher's own polling thread (not marshalled through the event
        loop — a plain attribute read is safe; only the actual order submit
        needs `call_soon_threadsafe`). Not a genuine `PositionClosed` event
        subscription: wiring that would require a new strategy-side callback
        seam, which is a larger change — this poll-based confirmation is the
        minimal fix that stops reporting false "ok" on mere submission.
        """
        if not self._pending_confirmation:
            return
        is_flat = getattr(self._strategy, "_current_position", None) is None
        # Live T6: a flatten is confirmed only when no protective (reduce-only)
        # order remains open; the strategy's bar-close sweep cancels leftovers.
        _has_open = getattr(self._strategy, "has_open_protective_orders", None)
        if is_flat and callable(_has_open) and getattr(self._strategy, "_native_bracket_exits", False):
            is_flat = not _has_open()
        if is_flat and not _maker_flatten_pending(self._strategy):
            self.last_result = "ok"
            self.last_error = None
            self._pending_confirmation = False
            self._pending_since = None
            self._log.info("Flatten confirmed — position is now flat.")
            return
        since = self._pending_since or time.time()
        if time.time() - since > self.confirm_timeout_s:
            self.last_result = "unconfirmed"
            self._pending_confirmation = False
            self._pending_since = None
            self._log.warning(
                "Flatten submitted but NOT confirmed flat within %.0fs — "
                "position may still be OPEN. Manual verification required.",
                self.confirm_timeout_s,
            )

    def check_once(self) -> bool:
        """Check the flatten-file once; if present, trigger flatten-all and consume it.

        Returns True iff a flatten was actually SCHEDULED this call (used by
        tests); returns False for the common "nothing to do", "guard refused",
        and "scheduling failed" cases.

        Fail-closed on scheduling failure (JD round-1 fix F9): if
        `call_soon_threadsafe` itself raises (e.g. the event loop is closed),
        the request file is left in place and `fired_count` is NOT
        incremented — a scheduling failure must not silently consume the
        operator's panic-button request; it is left for the next poll tick to
        retry. Once scheduling has SUCCEEDED, the request file is consumed
        (fire-once semantics preserved) regardless of whether the scheduled
        close_all_positions() itself later succeeds or fails — that later
        outcome is captured separately in last_result/last_error.
        """
        # G10: poll for terminal confirmation of any PENDING flatten FIRST,
        # independent of whether a new flatten-file exists this tick — a
        # flatten scheduled on a previous tick must keep resolving even if
        # the operator never requests another one.
        self._check_pending_confirmation()

        if not os.path.exists(self._flatten_file):
            self._removal_stuck = False
            return False

        if self._removal_stuck:
            # This exact flatten-file was already scheduled+executed once —
            # only its os.remove() failed. Do NOT resubmit close_all_positions()
            # again (that would be an unbounded order-submission loop); only
            # retry the removal. Log-once-then-periodically so a genuinely
            # stuck removal is observable without spamming the log every tick.
            try:
                os.remove(self._flatten_file)
                self._log.info(
                    "Stuck flatten-file removed after %d failed removal attempts.",
                    self.flatten_removal_failure_count,
                )
                self._removal_stuck = False
                self.flatten_removal_failure_count = 0
            except OSError as exc:
                self.flatten_removal_failure_count += 1
                if self.flatten_removal_failure_count == 1 or self.flatten_removal_failure_count % 30 == 0:
                    self._log.warning(
                        "Flatten-file still cannot be removed after %d attempts "
                        "(%s) — the panic-button close was already executed; "
                        "NOT resubmitting it. Investigate the file lock.",
                        self.flatten_removal_failure_count, exc,
                    )
            return False

        cfg = getattr(self._strategy, "_config", None)
        if not getattr(cfg, "live_mode", False):
            # Backtest/non-live guard — never act, never consume the file.
            self._log.debug(
                "Flatten-file present but live_mode is not True — no-op (backtest guard)."
            )
            return False

        has_position = getattr(self._strategy, "_current_position", None) is not None
        if has_position:
            self._log.warning(
                "Flatten-file detected — closing ALL open positions NOW (panic button)."
            )
        elif _maker_flatten_pending(self._strategy):
            if (getattr(self._strategy, "_limit_entry", None) is not None
                    or getattr(self._strategy, "_pending_native_entry", None) is not None):
                self._log.warning("Flatten-file detected — no open position; maker entry remains pending.")
            else:
                self._log.warning("Flatten-file detected — no open position; protective orders remain pending.")
        else:
            self._log.info(
                "Flatten-file detected — no open position, clean no-op (nothing to flatten)."
            )

        try:
            # close_all_positions() ultimately submits orders via the execution
            # engine, which — like node.stop() in _StopFileWatcherThread above —
            # is NOT thread-safe to invoke directly from this daemon thread.
            # Schedule it on the event loop's own thread via call_soon_threadsafe,
            # wrapped so its outcome (success/exception) is captured for the
            # snapshot rather than being invoked (and any failure swallowed)
            # directly from this thread.
            self.flatten_last_attempt_ts = time.time()
            self._node.kernel.loop.call_soon_threadsafe(
                self._run_flatten_and_capture, self._instrument_id
            )
        except Exception as exc:
            self._log.warning(
                "Scheduling close_all_positions() failed in flatten watcher: %s "
                "— leaving flatten-file in place for retry (fail-closed).",
                exc,
            )
            self.last_result = "schedule_failed"
            self.last_error = str(exc)
            self.flatten_retry_count += 1
            return False

        # Scheduling succeeded — reset the consecutive-failure counter.
        self.flatten_retry_count = 0

        # Consume the request file ONLY after scheduling succeeded, so a single
        # POST fires exactly one flatten (fire-once semantics).
        try:
            os.remove(self._flatten_file)
        except OSError as exc:
            self._log.warning(
                "Could not remove flatten-file after consuming it: %s — "
                "marking removal as stuck so it is retried (without "
                "resubmitting the close) on the next poll tick.",
                exc,
            )
            self._removal_stuck = True
            self.flatten_removal_failure_count = 1

        self.fired_count += 1
        return True

    def stop(self) -> None:
        """Signal the watcher to exit its poll loop (does NOT touch positions)."""
        self._watcher_stop.set()


# Default staleness threshold (seconds) for the G3/G5 defensive flatten
# watchdog below — comfortably above the aggTrade critical-staleness
# threshold (30s, FreshnessConfig) used by the on_bar HOLD-degrade gate, so a
# brief/normal WS blip never force-closes a healthy position; only a gap long
# enough to have ALSO stopped bar events (which ride the same market-data WS
# as ticks — see module docstring / audit context) reaches this. Overridable
# via RTB_STALE_POSITION_FLATTEN_S for operators who want a tighter/looser
# leash without a code change.
_DEFAULT_STALE_POSITION_FLATTEN_S = 120.0


def _resolve_stale_position_flatten_s() -> float:
    """Resolve the G3/G5 watchdog threshold from env, falling back to the
    documented default on missing/invalid input (fail-safe, never crashes
    session boot over a malformed override)."""
    raw = os.environ.get("RTB_STALE_POSITION_FLATTEN_S")
    if not raw:
        return _DEFAULT_STALE_POSITION_FLATTEN_S
    try:
        value = float(raw)
        # G9 (JD RONDA 2 re-audit): a non-finite override silently DISABLES the
        # safety watchdog — inf makes `age > threshold` forever False (never
        # fires), and nan makes every comparison False too. Guard both, like the
        # rest of the runner's env parsing (`_finite_float_or_default`), so a
        # malformed override fails safe to the documented default.
        if not math.isfinite(value) or value <= 0:
            return _DEFAULT_STALE_POSITION_FLATTEN_S
        return value
    except (ValueError, TypeError):
        return _DEFAULT_STALE_POSITION_FLATTEN_S


class _StalePositionWatchdogThread(threading.Thread):
    """G3/G5 — defensive catastrophe-close for an unmanaged stale position.

    Context (audit finding): in live, native venue-resting SL/TP brackets are
    deliberately DISABLED (`_native_bracket_exits` pinned False when
    `config.live_mode` — Default B); ALL exits are strategy-side, evaluated
    only inside `on_bar` (5m bar close). Both TradeTicks and 5m bars ride the
    SAME Binance market-data WS, so a full WS gap stops bar events too —
    `on_bar` never runs, so SL/max_hold are never (re-)evaluated, and an open
    position runs completely unmanaged for the gap's duration.

    This watchdog is a background, WALL-CLOCK, real-time monitor (mirrors
    `_FlattenFileWatcherThread`/`_OIPollerThread`) — it is NOT part of the
    deterministic strategy event path and never runs during backtest (guarded
    by `config.live_mode` AND a non-None `_freshness_tracker`, exactly the
    same double-guard pattern the rest of this module uses for live-only
    mechanisms). It periodically checks: if a position is open AND aggTrade
    is critically stale beyond a configurable threshold (default 120s, well
    past the 30s HOLD-degrade threshold so brief gaps are never force-closed)
    THEN it flattens defensively via the SAME native-close path the flatten
    watcher uses — `strategy.close_all_positions()`, scheduled on the event
    loop's own thread via `call_soon_threadsafe`. It does NOT submit a
    venue-resting bracket/stop order (that would cross the Default-B
    guardrail) — it is a one-shot reduce-only MARKET flatten, identical in
    kind to the panic-button flatten.

    Idempotent: mirrors the flatten watcher's own fire-once-per-condition
    discipline via `_flatten_in_flight` — once a defensive flatten has been
    scheduled for the CURRENT stale episode, it does not re-fire on every
    poll tick while still stale; it re-arms only after the position is
    observed flat again (a new position can trigger a fresh defensive
    flatten later).
    """

    def __init__(
        self,
        node: Any,
        strategy: Any,
        instrument_id: Any,
        stale_threshold_s: Optional[float] = None,
        poll_interval: float = 5.0,
        confirm_timeout_s: float = 30.0,
    ) -> None:
        super().__init__(daemon=True, name="StalePositionWatchdog")
        self._node = node
        self._strategy = strategy
        self._instrument_id = instrument_id
        self.stale_threshold_s = (
            stale_threshold_s
            if stale_threshold_s is not None
            else _resolve_stale_position_flatten_s()
        )
        self._poll_interval = poll_interval
        self._watcher_stop = threading.Event()
        self._log = logging.getLogger("live.stale_position_watchdog")
        # Observability, mirroring the flatten watcher's counters.
        self.fired_count: int = 0
        self.flatten_error_count: int = 0
        self.last_result: Optional[str] = None
        self.last_error: Optional[str] = None
        self.last_stale_age_s: Optional[float] = None
        # Fire-once-per-episode guard (idempotency): True from the moment a
        # defensive flatten has been SCHEDULED for the current stale episode
        # until the position is observed flat again.
        self._flatten_in_flight: bool = False
        # G4 (JD RONDA 2 re-audit): sibling idempotency guard for the
        # in-flight-ENTRY-cancel branch (see `_check_entry_staleness`) — mirrors
        # `_flatten_in_flight`'s fire-once-per-episode discipline but for a
        # still-in-flight (not yet confirmed filled) native entry order rather
        # than an already-open position. Cleared whenever the strategy no
        # longer reports a pending entry (resolved via fill/rollback).
        self._entry_cancel_in_flight: bool = False
        self.entry_cancel_fired_count: int = 0
        self.entry_cancel_error_count: int = 0
        # WU-F fix: wall time the current entry-cancel was scheduled, for the
        # confirm-timeout re-arm (mirror of the flatten branch) so a cancel that
        # was submitted but never resolved the pending entry retries.
        self._entry_cancel_since_wall_s: Optional[float] = None
        # G1 (JD RONDA 2 re-audit): mirror the flatten watcher's G10
        # pending→confirm→timeout so a SUBMITTED-but-not-confirmed flatten is
        # not treated as done. Unlike the operator-driven flatten watcher, on
        # timeout this watchdog RE-ARMS (`_flatten_in_flight=False`) so the next
        # poll RETRIES the defensive close while the position is still open+stale.
        self.confirm_timeout_s: float = confirm_timeout_s
        self._pending_confirmation: bool = False
        self._pending_since_wall_s: Optional[float] = None
        self.flatten_unconfirmed_count: int = 0
        # JD RONDA 2 (F-A4): staleness age is measured in the WATCHDOG's own
        # wall-clock domain (this script is not on the fidelity no-wall-clock
        # scan path), never `wall_now - exchange_ts`. We track the EXCHANGE ts of
        # the last aggTrade touch and the WALL time at which it last ADVANCED;
        # the age is wall_now − that wall time, so a local-clock offset cancels
        # (freshness.py stays wall-clock-free — it only exposes last_touch_ms).
        self._last_seen_agg_ts: Optional[float] = None
        self._last_agg_advance_wall_ms: Optional[float] = None

    def run(self) -> None:
        self._log.debug(
            "Stale-position watchdog started — polling every %.1fs "
            "(force-flatten threshold=%.0fs).",
            self._poll_interval, self.stale_threshold_s,
        )
        while not self._watcher_stop.wait(self._poll_interval):
            self.check_once()

    def _run_flatten_and_capture(self, instrument_id: Any) -> None:
        """Runs on the event-loop thread (scheduled via call_soon_threadsafe).

        Mirrors `_FlattenFileWatcherThread._run_flatten_and_capture` — wraps
        `strategy.close_all_positions()` so a raised exception is captured
        into last_result/last_error instead of being swallowed by the event
        loop's default exception handler.
        """
        try:
            if getattr(self._strategy, "_maker_drain", None) is not None:
                # Record late-fill close intent, but do not make the close
                # depend on submission or confirmation of the entry cancel.
                self._strategy.request_maker_flatten(cancel_entry=False)
            else:
                guard = getattr(
                    self._strategy, "_live_foreign_position_untouched", None,
                )
                if callable(guard) and guard():
                    return
                _flatten_strategy_position(self._strategy, instrument_id)
            # G1 (JD RONDA 2 re-audit): a successful SUBMISSION is NOT a
            # confirmed flat — the venue fill is async, and during the exact
            # connectivity incident that made aggTrade stale the exec channel
            # can accept-then-reject (or never fill) with no synchronous raise.
            # Report "pending" and arm the confirmation poll; on timeout
            # `_check_pending_confirmation` RE-ARMS so the next poll RETRIES.
            # (The pre-fix "ok"-on-submission left the position unmanaged forever
            # if the close never actually filled.)
            self.last_result = "pending"
            self.last_error = None
            self._pending_confirmation = True
            self._pending_since_wall_s = time.time()
        except Exception as exc:
            # JD RONDA 2 fix (fix/live-order-lifecycle-r1): a raised
            # close_all_positions() means the position may STILL be OPEN — and
            # this is precisely the scenario that made aggTrade stale (a
            # connectivity incident). If we left `_flatten_in_flight` armed
            # (it is only otherwise cleared when the position is observed FLAT),
            # `check_once` would early-return on every subsequent poll and the
            # position would run UNMANAGED forever — the exact failure mode this
            # watchdog exists to prevent. Clear the guard so the watchdog RETRIES
            # on the next poll tick (bounded by the poll interval) while the
            # position stays open and stale.
            self._flatten_in_flight = False
            self._pending_confirmation = False
            self._pending_since_wall_s = None
            self.flatten_error_count += 1
            self._log.error(
                "close_all_positions() raised during stale-position "
                "force-flatten — position may still be OPEN; clearing the "
                "in-flight guard to RETRY on the next poll tick (failures=%d): %s",
                self.flatten_error_count, exc, exc_info=True,
            )
            self.last_result = "error"
            self.last_error = str(exc)

    def _run_entry_cancel_and_capture(self) -> None:
        """Runs on the event-loop thread (scheduled via call_soon_threadsafe).

        WU-F fix (JD RONDA 2 re-audit): retry parity with the flatten branch for
        the G4 defensive entry-cancel. `cancel_pending_native_entry()` returns
        True only when a cancel was actually SUBMITTED; it returns False (and the
        strategy-side helper clears its OWN guard) when `cancel_order()` raised
        or the entry already resolved. Without this wrapper, a raised
        `cancel_order()` left the WATCHDOG's `_entry_cancel_in_flight` latched
        True with the entry still pending — no retry ever, the exact hole G4
        claims to close. Here: on False (or a raise), release the watchdog guard
        so the next poll re-fires while the entry is still pending+stale."""
        try:
            submitted = bool(self._strategy.cancel_pending_native_entry())
        except Exception as exc:
            submitted = False
            self.entry_cancel_error_count += 1
            self._log.error(
                "cancel_pending_native_entry() raised during defensive "
                "entry-cancel — clearing the in-flight guard to RETRY on the "
                "next poll (errors=%d): %s",
                self.entry_cancel_error_count, exc, exc_info=True,
            )
        if submitted:
            self.last_result = "entry_cancel_pending"
            self.last_error = None
        else:
            # Not submitted → the watchdog guard must not stay latched.
            self._entry_cancel_in_flight = False
            self._entry_cancel_since_wall_s = None
            self.last_result = "entry_cancel_noop"

    def _run_entry_cancel_and_flatten(self, instrument_id: Any) -> None:
        """Run both due actions on the node loop; each handles failure independently."""
        self._run_entry_cancel_and_capture()
        self._run_flatten_and_capture(instrument_id)

    def _check_pending_confirmation(self) -> None:
        """G1: poll for terminal confirmation of a PENDING defensive flatten.

        Called on every `check_once` tick. Confirmation source: a genuine flat
        position observed via `strategy._current_position is None` (the same
        authoritative field the flatten watcher and this watchdog already use).
        If confirmed flat → "ok" and clear the in-flight guard. If NOT confirmed
        within `confirm_timeout_s` → mark "unconfirmed" and CLEAR the in-flight
        guard so the next poll RE-FIRES the defensive close (the watchdog is
        automatic — unlike the operator-driven flatten watcher, which waits for a
        human to re-request — so it must retry on its own while the position is
        still open and stale)."""
        if not self._pending_confirmation:
            return
        is_flat = getattr(self._strategy, "_current_position", None) is None
        # Live T6: a flatten is confirmed only when no protective (reduce-only)
        # order remains open; the strategy's bar-close sweep cancels leftovers.
        _has_open = getattr(self._strategy, "has_open_protective_orders", None)
        if is_flat and callable(_has_open) and getattr(self._strategy, "_native_bracket_exits", False):
            is_flat = not _has_open()
        if is_flat and not _maker_flatten_pending(self._strategy):
            self.last_result = "ok"
            self.last_error = None
            self._pending_confirmation = False
            self._pending_since_wall_s = None
            self._flatten_in_flight = False
            self._log.info(
                "Defensive stale-position flatten confirmed — position is flat."
            )
            return
        since = self._pending_since_wall_s or time.time()
        if time.time() - since > self.confirm_timeout_s:
            self.flatten_unconfirmed_count += 1
            self.last_result = "unconfirmed"
            self._pending_confirmation = False
            self._pending_since_wall_s = None
            # Auto-retry: clear the guard so the next poll re-fires while the
            # position is still open and stale.
            self._flatten_in_flight = False
            self._log.warning(
                "Defensive stale-position flatten submitted but NOT confirmed "
                "flat within %.0fs (unconfirmed=%d) — position may still be "
                "OPEN; RETRYING on the next poll tick.",
                self.confirm_timeout_s, self.flatten_unconfirmed_count,
            )

    def check_once(self) -> bool:
        """Cancel a pending entry and independently flatten confirmed exposure
        when aggTrades are critically stale. A partial maker fill can require
        both actions; an optimistic, unfilled MARKET entry only needs cancel.

        Returns True iff a defensive action (flatten OR entry-cancel) was
        actually SCHEDULED this call (used by tests). Fail-closed on
        scheduling failure (mirrors the flatten watcher): the relevant
        in-flight guard is only armed AFTER scheduling succeeds, so a
        `call_soon_threadsafe` failure leaves the watchdog free to retry on
        the next poll tick.
        """
        # Live-only double-guard (defense-in-depth): this watchdog is only
        # ever constructed/started from this live-only runner's main(), but
        # mirror the flatten watcher's own belt-and-suspenders guard so the
        # invariant is unit-testable and survives any future refactor of the
        # call site.
        cfg = getattr(self._strategy, "_config", None)
        if not getattr(cfg, "live_mode", False):
            return False

        freshness_tracker = getattr(self._strategy, "_freshness_tracker", None)
        if freshness_tracker is None:
            # No live freshness signal available (should not happen once
            # live_mode is True — FreshnessTracker() is always constructed
            # in on_start when cfg.live_mode; None here means on_start has
            # not run yet, or a non-standard harness). Inert by design.
            return False

        # G1: resolve any PENDING defensive flatten first (confirm flat, or
        # time out and re-arm for retry) BEFORE re-evaluating staleness.
        self._check_pending_confirmation()

        # G4: `_current_position` is set OPTIMISTICALLY the moment an entry
        # order is submitted (before fill confirmation) — see
        # `YAMLSignalStrategy._evaluate` / `on_stop`'s own G2 branch, which
        # documents the identical discriminator. So `_current_position is not
        # None` alone cannot tell a genuinely OPEN (fill-confirmed) position
        # apart from a still-in-flight, never-yet-filled entry order. The
        # unambiguous discriminator for "still in flight" is
        # `_pending_native_entry is not None` (nulled the instant a fill OR a
        # terminal rejection/cancel/expiry resolves it) — check that FIRST.
        has_pending_market = getattr(self._strategy, "_pending_native_entry", None) is not None
        # Maker orders use a separate slot even while flat or partially filled.
        has_pending_entry = has_pending_market or getattr(self._strategy, "_limit_entry", None) is not None
        has_confirmed_position = (
            not has_pending_market
            and getattr(self._strategy, "_current_position", None) is not None
        )

        if not has_pending_entry:
            # No entry in flight — re-arm the entry-cancel idempotency guard so
            # a FUTURE stuck entry can trigger a fresh defensive cancel.
            self._entry_cancel_in_flight = False
            self._entry_cancel_since_wall_s = None

        if not has_confirmed_position and not has_pending_entry:
            # Flat, nothing pending — nothing to protect. Re-arm the flatten
            # idempotency guard so a FUTURE position that goes stale can
            # trigger a fresh flatten.
            self._flatten_in_flight = False
            self.last_stale_age_s = None
            return False

        if has_pending_entry and self._entry_cancel_in_flight:
            # WU-F fix: confirm-timeout re-arm (mirror of the flatten branch). A
            # cancel that was SUBMITTED but never resolved the pending entry
            # (e.g. the venue rejected the cancel async) would otherwise latch
            # the watchdog off. If the entry is STILL pending confirm_timeout_s
            # after the cancel was scheduled, release the guard so we re-fire.
            since = self._entry_cancel_since_wall_s
            if since is not None and (time.time() - since) > self.confirm_timeout_s:
                self._entry_cancel_in_flight = False
                self._entry_cancel_since_wall_s = None
                self._log.warning(
                    "Defensive pending-entry cancel unconfirmed after %.0fs — "
                    "entry still pending; RETRYING on this poll.",
                    self.confirm_timeout_s,
                )
        should_cancel = has_pending_entry and not self._entry_cancel_in_flight
        should_flatten = has_confirmed_position and not self._flatten_in_flight
        if not (should_cancel or should_flatten):
            return False

        # JD RONDA 2 (F-A4): measure staleness age in the watchdog's OWN
        # wall-clock domain, never `wall_now - exchange_ts` (a local-clock offset
        # vs exchange time would bias that age and could spuriously force-flatten
        # a healthy position). Read the exchange ts of the last aggTrade touch
        # (wall-clock-free) and, whenever it ADVANCES, stamp the current wall
        # time; the age is wall_now − that stamp, so any constant local-clock
        # offset cancels. Shared between the flatten and entry-cancel branches
        # — it is the same underlying staleness signal, just gating two
        # different defensive actions depending on which state is observed.
        cur_agg_ts = freshness_tracker.last_touch_ms("aggTrade")
        if cur_agg_ts is None:
            # No aggTrade tick observed yet — nothing to compare against, no-op.
            return False
        now_wall_ms = time.time() * 1000.0
        if cur_agg_ts != self._last_seen_agg_ts:
            # The feed advanced since the last poll — reset the wall reference.
            self._last_seen_agg_ts = cur_agg_ts
            self._last_agg_advance_wall_ms = now_wall_ms
        age_s = (now_wall_ms - self._last_agg_advance_wall_ms) / 1000.0
        self.last_stale_age_s = age_s

        if age_s <= self.stale_threshold_s:
            return False

        if should_cancel:
            self._log.critical(
                "STALE PENDING ENTRY — defensively CANCELLING after %.0fs of "
                "critical aggTrade staleness (threshold=%.0fs); an entry order "
                "submitted before/during the gap could otherwise fill BLIND "
                "into an unmanaged position (on_bar is not running either).",
                age_s, self.stale_threshold_s,
            )
        if should_flatten:
            self._log.critical(
                "STALE POSITION FORCE-FLATTENED after %.0fs of critical aggTrade "
                "staleness (threshold=%.0fs) — the WS gap also stopped on_bar, so "
                "this position was running unmanaged. Submitting defensive "
                "reduce-only MARKET close now.",
                age_s, self.stale_threshold_s,
            )

        if should_cancel and should_flatten:
            callback, args = self._run_entry_cancel_and_flatten, (self._instrument_id,)
            action = "pending-entry cancel and stale-position flatten"
        elif should_cancel:
            callback, args = self._run_entry_cancel_and_capture, ()
            action = "pending-entry cancel"
        else:
            callback, args = self._run_flatten_and_capture, (self._instrument_id,)
            action = "stale-position flatten"
        try:
            self._node.kernel.loop.call_soon_threadsafe(callback, *args)
        except Exception as exc:
            self._log.warning(
                "Scheduling defensive %s failed: %s — "
                "will retry on the next poll tick (fail-closed).",
                action, exc,
            )
            self.last_result = "schedule_failed"
            self.last_error = str(exc)
            return False

        if should_cancel:
            self._entry_cancel_in_flight = True
            self._entry_cancel_since_wall_s = time.time()
            self.entry_cancel_fired_count += 1
        if should_flatten:
            self._flatten_in_flight = True
            self.fired_count += 1
        return True

    def stop(self) -> None:
        """Signal the watchdog to exit its poll loop (does NOT touch positions)."""
        self._watcher_stop.set()


# ── Stop-file cleanup helpers (extracted for testability) ──────────────────


def _resolve_stop_cleanup_cutoff(boot_ts: float) -> float:
    """Return the authoritative cutoff for stale stop-file detection.

    When the parent (API /live/start) passes RTB_STOP_CLEANUP_CUTOFF_TS via
    environment, that value is used — it was captured after stale-stop
    cleanup and before subprocess.Popen, so any stop-file created by a /stop
    call issued after /start returns has mtime >= cutoff and survives child
    boot cleanup.

    Falls back to *boot_ts* for standalone/manual runs where no parent
    cutoff is available.

    An env value that is missing, non-finite, non-positive, or unparseable
    falls back to *boot_ts* (defense-in-depth against corrupted env).
    """
    raw = os.environ.get("RTB_STOP_CLEANUP_CUTOFF_TS")
    if raw is not None:
        try:
            parsed = float(raw)
            if math.isfinite(parsed) and parsed > 0:
                return parsed
        except (ValueError, TypeError):
            pass
    return float(boot_ts)


def _should_delete_stale_stop_file(stop_file_path: str, cutoff: float) -> Optional[bool]:
    """Decide whether a pre-existing stop-file is stale and should be deleted.

    Returns:
      - ``True``:  file exists AND ``mtime < cutoff`` → stale, should delete.
      - ``False``: file exists AND ``mtime >= cutoff`` → fresh, should preserve.
      - ``None``:  file does not exist or mtime is unreadable.
    """
    if not os.path.exists(stop_file_path):
        return None
    try:
        mtime = os.path.getmtime(stop_file_path)
    except OSError:
        return None
    return mtime < cutoff


# ── Main ───────────────────────────────────────────────────────────────────────

def _native_bracket_venue_precheck(api_key, api_secret, environment, *, symbol="BTCUSDT", api_factory=None):
    """Fail-closed venue truth for armed USD-M sessions and testnet native brackets.

    Nautilus reconciliation cannot prove a flat start: the Binance adapter turns
    report errors (e.g. HTTP 503 on the algo-order query) into empty lists, which
    the engine accepts. So read open orders, open algo (conditional) orders and
    position risk directly from the venue. Returns None only when all three reads
    succeed, are well-formed and show no open order and no non-zero position for
    ``symbol``; otherwise returns the refusal reason.
    """
    import asyncio

    def _build_api():
        from nautilus_trader.adapters.binance.common.enums import BinanceAccountType
        from nautilus_trader.adapters.binance.common.urls import get_http_base_url
        from nautilus_trader.adapters.binance.futures.http.account import BinanceFuturesAccountHttpAPI
        from nautilus_trader.adapters.binance.http.client import BinanceHttpClient
        from nautilus_trader.common.component import LiveClock

        clock = LiveClock()
        base_url = get_http_base_url(BinanceAccountType.USDT_FUTURES, environment, False)
        client = BinanceHttpClient(clock=clock, api_key=api_key, api_secret=api_secret, base_url=base_url)
        return BinanceFuturesAccountHttpAPI(client, clock)

    async def _read():
        api = (api_factory or _build_api)()
        orders = await api.query_open_orders(symbol=symbol)
        algos = await api.query_open_algo_orders(symbol=symbol)
        risks = await api.query_futures_position_risk(symbol=symbol)
        if not all(isinstance(x, list) for x in (orders, algos, risks)):
            raise TypeError("unexpected response shape")
        positions = [r for r in risks if r.symbol == symbol and float(r.positionAmt) != 0.0]
        return orders, algos, positions

    try:
        orders, algos, positions = asyncio.run(_read())
    except Exception as exc:  # any read/parse failure: venue truth unknown
        return f"venue state could not be read ({type(exc).__name__}: {exc})"
    if orders or algos or positions:
        return (f"venue has {len(orders)} open order(s), {len(algos)} open algo order(s) "
                f"and {len(positions)} open position(s) for {symbol}")
    return None


def _venue_flatten_hint(environment) -> str:
    from backend_nautilus.live.venue_flatten import confirmation_token

    mainnet = getattr(environment, "name", "") == "LIVE"
    venv = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    command = f".venv-nautilus/{venv} scripts/flatten_venue.py" + (" --mainnet" if mainnet else "")
    token = confirmation_token("mainnet" if mainnet else "testnet", "BTCUSDT")
    return f"To see the venue: {command} ; to flatten it: {command} --flatten --confirm {token}"


def _require_flat_live_venue(api_key, api_secret, environment) -> None:
    """Resting GTC orders can survive a crash even if the snapshot was flat."""
    problem = _native_bracket_venue_precheck(api_key, api_secret, environment)
    if problem is not None:
        # Do not echo signed request or transport details from private errors.
        if problem.startswith("venue state could not be read"):
            problem = "venue state could not be verified"
        print(f"ERROR: Armed live execution refused: {problem}. Flatten and cancel all orders, then restart. "
              f"{_venue_flatten_hint(environment)}",
              file=sys.stderr)
        sys.exit(2)


def _is_definitive_binance_submit_rejection(reason: str) -> bool:
    """Recognize Binance USD-M submit refusals, not transport/duplicate-ID errors."""
    from ast import literal_eval
    from nautilus_trader.adapters.binance.common.enums import BinanceErrorCode

    try:
        # The installed adapter uses str(error) (often a Python dict repr).
        try:
            payload = json.loads(reason)
        except ValueError:
            payload = literal_eval(reason)
        raw_code = payload["code"]
        if type(raw_code) not in (int, str):
            return False
        code = BinanceErrorCode(int(raw_code))
    except (ValueError, SyntaxError, KeyError, TypeError, OverflowError):
        return False
    number = code.value
    # Known validation, order/filter and risk refusals in BinanceErrorCode.
    # Unknown codes and duplicate client IDs are not proof of absence.
    if code is BinanceErrorCode.NEW_ORDER_REJECTED:
        message = str(payload.get("msg", "")).lower()
        return "duplicate" not in message and "not unique" not in message
    return (
        -1128 <= number <= -1100
        or -2028 <= number <= -2018
        or -4031 <= number <= -4001
        or number in {
            -1002, -1013, -1014, -1015, -1020, -1021, -1022, -1130, -1136,
            -2014, -2015, -2016, -2017, -4045, -4060, -4061, -4062,
            -4087, -4088, -4104, -4120, -4131, -4135, -4137, -4138, -4139,
            -4140, -4141, -4142, -4144, -4164, -4184, -4192, -4210, -4211,
            -4400, -4401, -4402, -5021, -5022, -5028, -5040,
        }
    )


def _install_live_maker_rejection_guard(engine, strategy, *, binance_client=None) -> None:
    """Keep ambiguous GTX events out of Nautilus's terminal order FSM.

    Nautilus 1.231.0 dispatches both Binance submit failures and synthetic
    reconciliation events here, before applying them to the cache. REJECTED
    cannot transition back to ACCEPTED/FILLED, so an on_order_rejected handler
    would be too late to reconcile or cancel a resting order safely.
    """
    from nautilus_trader.model.enums import OrderStatus
    from nautilus_trader.model.events import OrderCanceled, OrderExpired, OrderRejected

    handle_event = engine._handle_event_with_tracking
    reconcile_report = engine._reconcile_order_report
    venue_report = None
    submitting = set()
    absence_after = None

    if binance_client is not None:
        from contextvars import ContextVar
        from nautilus_trader.adapters.binance.common.enums import BinanceErrorCode
        from nautilus_trader.adapters.binance.http.error import BinanceClientError, BinanceError, get_binance_error_code
        from nautilus_trader.live.reconciliation import create_order_rejected_event

        loop = engine._loop
        # Give an uncertain request time to age out before accepting absence.
        absence_delay = binance_client._recv_window / 1000 + 1.0
        submit_order = binance_client._submit_order
        status_report = binance_client.generate_order_status_report
        query_order = binance_client._http_account.query_order
        lookup_context = ContextVar("maker_order_lookup", default=None)
        log = logging.getLogger(__name__)

        class MakerLookupWithoutReport(Exception):
            """Stop the stock adapter from synthesizing a rejection on lookup failure."""

        def schedule_absence_check(entry):
            nonlocal absence_after
            absence_after = (entry, loop.time() + absence_delay)

            def probe():
                if strategy._limit_entry is entry and not entry.order.is_closed:
                    try:
                        strategy.query_order(entry.order)
                    except Exception:
                        log.exception("[maker] Could not query unresolved GTX entry; drain remains locked.")

            loop.call_later(absence_delay, probe)

        async def submit(command):
            entry = strategy._limit_entry
            if entry is None or entry.order.client_order_id != command.order.client_order_id:
                return await submit_order(command)
            cid = entry.order.client_order_id
            submitting.add(cid)
            try:
                return await submit_order(command)
            finally:
                submitting.discard(cid)
                if strategy._limit_entry is entry and entry.submit_status_unknown:
                    schedule_absence_check(entry)

        async def status(command):
            entry = strategy._limit_entry
            if entry is None or entry.order.client_order_id != command.client_order_id:
                return await status_report(command)
            late = (absence_after is not None and absence_after[0] is entry
                    and loop.time() >= absence_after[1])
            token = lookup_context.set((entry, late))
            try:
                return await status_report(command)
            except MakerLookupWithoutReport:
                return None
            finally:
                lookup_context.reset(token)

        async def query(*args, **kwargs):
            lookup = lookup_context.get()
            if lookup is None:
                return await query_order(*args, **kwargs)
            entry, late = lookup
            try:
                return await query_order(*args, **kwargs)
            except (BinanceError, OSError) as exc:
                order = entry.order
                code = get_binance_error_code(exc)
                if (late and strategy._limit_entry is entry and entry.submit_status_unknown
                        and order.client_order_id not in submitting and order.status == OrderStatus.SUBMITTED
                        and order.venue_order_id is None and not float(order.filled_qty)
                        and kwargs.get("orig_client_order_id") == order.client_order_id.value
                        and isinstance(exc, BinanceClientError) and code is BinanceErrorCode.NO_SUCH_ORDER):
                    # Route proven absence through the normal terminal handler.
                    handle_event(create_order_rejected_event(
                        order, strategy.clock.timestamp_ns(), reason="Binance confirmed no such GTX order (-2013)",
                    ))
                    log.warning("[maker] Binance confirmed GTX entry %s is absent; releasing its entry slot.",
                                order.client_order_id)
                elif late and strategy._limit_entry is entry:
                    log.warning("[maker] GTX status lookup did not prove absence (code=%s); drain remains locked.",
                                code.value if code is not None else None)
                # The stock adapter otherwise emits a submit-style rejection
                # after status-query errors. Neither None nor an arbitrary
                # lookup error proves that the original submit was rejected.
                raise MakerLookupWithoutReport from None

        binance_client._submit_order = submit
        binance_client.generate_order_status_report = status
        binance_client._http_account.query_order = query

    def reconcile(report, *args, **kwargs):
        nonlocal venue_report
        previous, venue_report = venue_report, report
        try:
            return reconcile_report(report, *args, **kwargs)
        finally:
            venue_report = previous

    def handle(event):
        if isinstance(event, (OrderRejected, OrderCanceled, OrderExpired)):
            entry = strategy._limit_entry
            if entry is not None and entry.order.client_order_id == event.client_order_id:
                reported = (venue_report is not None
                            and venue_report.client_order_id == event.client_order_id)
                if isinstance(event, OrderRejected):
                    if not (event.due_post_only
                            or (not event.reconciliation and _is_definitive_binance_submit_rejection(event.reason))
                            or (reported and venue_report.order_status == OrderStatus.REJECTED)):
                        if (binance_client is not None and not entry.submit_status_unknown
                                and event.client_order_id not in submitting):
                            schedule_absence_check(entry)
                        strategy._hold_unknown_live_limit_entry(event.client_order_id)
                        return
                elif entry.submit_status_unknown and event.reconciliation:
                    # A synthetic cancel is not a venue ACK. Also, the adapter's
                    # terminal status report can omit the individual fills.
                    if not (reported and venue_report.order_status in (OrderStatus.CANCELED, OrderStatus.EXPIRED)
                            and venue_report.filled_qty == entry.order.filled_qty):
                        return
        return handle_event(event)

    engine._reconcile_order_report = reconcile
    engine._handle_event_with_tracking = handle


def _install_armed_maker_guard(engine, strategy) -> None:
    from nautilus_trader.model.identifiers import Venue

    from backend_nautilus.live.binance_exec_client import (
        install_stock_futures_authoritative_lookup,
    )

    client = engine._routing_map[Venue("BINANCE")]
    # The guard wraps the status lookup: the authoritative one must be in place
    # first, or a later install would replace the guard's wrapper.
    install_stock_futures_authoritative_lookup(client)
    _install_live_maker_rejection_guard(engine, strategy, binance_client=client)


def _build_real_venue_session(
    *,
    lane_label: str,
    trader_id: str,
    binance_env: Any,
    api_key: str,
    api_secret: str,
    use_reduce_only: bool,
    max_position_usdt: float,
    max_daily_loss_usdt: float,
    max_leverage: int,
    enabled: bool,
    dry_run: bool,
    native_brackets: bool,
    intrabar: bool,
    maker_strategies: list,
    data_client_factory: Any,
    data_client_config: Any,
    instrument_provider_config: Any,
    instrument_id: Any,
    strategy_inst: Any,
    args: Any,
    log: Any,
    daily_loss_lane: str,
    max_leverage_env_name: str,
    initial_capital: float,
    flat_check: bool,
    mark_armed_start_check: bool,
    maker_guard_active: bool,
    native_bracket_prechecked: bool,
    node_factory: Any,
):
    """Build the one real-venue session used by --testnet-exec and mainnet.

    Both lanes share the execution client factory, data pump, periodic venue
    reads, user-stream watcher, market-stream resubscribe, position net,
    native brackets and gate/ledger wiring. Only the values passed in differ:
    credentials, URLs/environment, trader id, limits, evidence/receipts/confirm
    gates (checked by the caller before this function), dry run and ledger lane.
    Every real-venue lane (bar_close and intrabar, testnet and mainnet) uses
    RTBBinanceExecClientFactory through _captured_exec_clients.
    """
    from nautilus_trader.adapters.binance.config import BinanceExecClientConfig
    from nautilus_trader.adapters.binance.common.enums import (
        BinanceAccountType as _BinanceAccountType,
    )
    from nautilus_trader.live.config import LiveRiskEngineConfig, TradingNodeConfig
    from nautilus_trader.model.identifiers import TraderId
    from nautilus_trader.common.config import LoggingConfig
    from backend_nautilus.live.execution_gate import ExecutionGate

    armed = bool(enabled and not dry_run)
    if native_brackets and not native_bracket_prechecked:
        problem = _native_bracket_venue_precheck(api_key, api_secret, binance_env)
        if problem is not None:
            print(
                f"ERROR: --native-brackets refused: {problem}. Native bracket orders are not "
                "persisted across restarts; flatten and cancel all orders (including conditional "
                f"orders), then restart. {_venue_flatten_hint(binance_env)}",
                file=sys.stderr,
            )
            sys.exit(2)
    if flat_check:
        _require_flat_live_venue(api_key, api_secret, binance_env)
    if mark_armed_start_check:
        strategy_inst._armed_venue_start_check = True

    exec_cfg = BinanceExecClientConfig(
        account_type=_BinanceAccountType.USDT_FUTURES,
        environment=binance_env,
        api_key=api_key,
        api_secret=api_secret,
        # Leverage is a venue write: impossible unless the session is armed
        # (never in dry run and never with a disabled gate).
        futures_leverages=({"BTCUSDT": args.leverage} if armed else None),
        use_reduce_only=use_reduce_only,
        instrument_provider=instrument_provider_config,
    )
    execution_venue = (
        "binance_testnet" if lane_label == "TESTNET-EXEC" else "binance_mainnet"
    )
    risk_engine_cfg = LiveRiskEngineConfig(
        bypass=False,
        max_order_submit_rate="5/00:00:01",
        max_notional_per_order={
            "BTCUSDT-PERP.BINANCE": int(max_position_usdt)
        },
    )
    node_kwargs = dict(
        trader_id=TraderId(trader_id),
        data_clients={"BINANCE": data_client_config},
        exec_clients={"BINANCE": exec_cfg},
        risk_engine=risk_engine_cfg,
        logging=LoggingConfig(log_level="INFO" if not args.verbose else "DEBUG"),
    )
    if intrabar:
        node_kwargs["exec_engine"] = _intrabar_real_venue_exec_engine_config()
    node_config = TradingNodeConfig(**node_kwargs)

    if lane_label == "TESTNET-EXEC":
        log.info("Building TradingNode for testnet execution (env=TESTNET)...")
    else:
        log.info("Building TradingNode for MAINNET execution (env=LIVE, real capital)...")
    _captured_exec_clients: list = []
    from backend_nautilus.live.binance_exec_client import (
        RTBBinanceExecClientFactory,
    )
    _exec_factory = _capturing_exec_client_factory(
        RTBBinanceExecClientFactory, _captured_exec_clients,
    )
    try:
        node = node_factory(node_config)
        node.add_data_client_factory("BINANCE", data_client_factory)
        node.add_exec_client_factory("BINANCE", _exec_factory)
        node.build()
        if not native_brackets:
            log.warning(
                "Native brackets OFF for %s: there is NO stop at the venue; a "
                "process death leaves the position unprotected.",
                lane_label,
            )
        if intrabar:
            _install_intrabar_data_pump(node, log)
        if maker_guard_active:
            _install_armed_maker_guard(node.kernel.exec_engine, strategy_inst)
        if intrabar or (
            _captured_exec_clients
            and getattr(getattr(node, "kernel", None), "exec_engine", None) is not None
        ):
            _install_intrabar_mass_status(
                strategy_inst, node, _captured_exec_clients, instrument_id, log,
            )
        _install_user_stream_watch(
            strategy_inst, node, _captured_exec_clients, log,
        )
        _install_market_resubscribe(node, strategy_inst, log)
    except Exception as exc:
        log.error("TradingNode build failed: %s", exc, exc_info=True)
        sys.exit(1)

    if lane_label == "TESTNET-EXEC":
        log.info(
            "Testnet-exec: skipping paper instrument pre-seed "
            "(provider fetches real instrument on connect)"
        )
    else:
        log.info(
            "Mainnet-exec: skipping paper instrument pre-seed "
            "(provider fetches real instrument on connect)"
        )

    exec_gate = ExecutionGate(
        enabled=enabled,
        dry_run=dry_run,
        max_position_usdt=max_position_usdt,
        max_daily_loss_usdt=max_daily_loss_usdt,
        max_leverage=max_leverage,
        session_start_equity=_resolve_session_start_equity(
            strategy_inst, instrument_id, initial_capital,
            "TESTNET-EXEC" if lane_label == "TESTNET-EXEC" else "MAINNET",
        ),
        daily_loss_ledger=None,
    )
    if args.leverage > exec_gate.max_leverage:
        log.error(
            "STARTUP ERROR: --leverage %d exceeds ExecutionGate.max_leverage %d. "
            "All entries would be silently blocked (leverage_exceeded). "
            "Either lower --leverage or raise %s in your env.",
            args.leverage,
            exec_gate.max_leverage,
            max_leverage_env_name,
        )
        sys.exit(1)
    if maker_strategies and native_brackets:
        strategy_inst._config.maker_stop_requires_replace = True
    strategy_inst._config.execution_gate = exec_gate
    if lane_label == "TESTNET-EXEC":
        log.info(
            "ExecutionGate injected: enabled=%s dry_run=%s "
            "max_position_usdt=%.0f max_daily_loss_usdt=%.0f",
            exec_gate.enabled,
            exec_gate.dry_run,
            exec_gate.max_position_usdt,
            exec_gate.max_daily_loss_usdt,
        )
    else:
        log.info(
            "ExecutionGate injected (MAINNET): enabled=%s dry_run=%s "
            "max_position_usdt=%.0f max_daily_loss_usdt=%.0f",
            exec_gate.enabled,
            exec_gate.dry_run,
            exec_gate.max_position_usdt,
            exec_gate.max_daily_loss_usdt,
        )

    _require_live_session_wiring(
        node, strategy_inst, lane=lane_label,
        intrabar=intrabar, log=log,
    )
    ledger = None
    if armed:
        ledger = _open_daily_loss_ledger(
            daily_loss_lane, _DAILY_LOSS_ACCOUNT, log,
            declared_result_usdt=getattr(args, "declare_daily_result", None),
        )
        exec_gate.daily_loss_ledger = ledger
    return node, exec_gate, ledger, execution_venue


def main() -> None:
    # ── Process-start timestamp — captured as early as possible ──────────────
    # Used for stale stop-file cleanup when no parent-provided cutoff is available
    # (standalone/manual runs).  When the process is spawned by the API (/live/start),
    # the parent passes RTB_STOP_CLEANUP_CUTOFF_TS via env — a timestamp captured
    # AFTER stale-stop cleanup and BEFORE subprocess.Popen.  That cutoff is
    # authoritative because it guarantees any stop-file created by a /stop call
    # issued after /start returns has mtime >= cutoff and survives cleanup.
    _boot_ts = time.time()

    # ── Parent-provided stop-cleanup cutoff (API-spawned processes only) ────
    # When set and valid, this replaces _boot_ts for stale stop-file detection.
    # Prevents the race where /stop creates a stop-file after Popen but before
    # the child captures _boot_ts — the stop-file mtime would be < _boot_ts
    # and the child would delete it as "stale", losing the stop request.
    _stop_cleanup_cutoff = _resolve_stop_cleanup_cutoff(_boot_ts)

    _load_dotenv(PROJECT_ROOT)
    args = parse_args()

    # ── Guard for ALL live execution lanes (paper, --testnet-exec, --real/--mainnet-exec)
    # (jd-fix per spec 'MUST' + design "no hidden TradeSimulator for paper", broadened:
    # compat_fixed_slippage previously bypassed this guard for --testnet-exec, letting a
    # run that looks like "testnet execution" actually route to TradeSimulator instead
    # of the native testnet path — contaminating promotion/validation).
    # If user passes --execution-mode compat_fixed_slippage for ANY live lane: hard error + sys.exit(1).
    # Every invocation of this script is a live lane (paper by default, --testnet-exec, or
    # --real/--mainnet-exec) — the guard applies unconditionally, not just to the paper lane.
    # ── --native-brackets is paper/testnet only (live-native-brackets S3) ────
    # Refused before any node, network or order work: the mainnet lane keeps the
    # legacy bar-close exits and its 5-gate chain until paper/testnet validation.
    if (
        getattr(args, "native_brackets", False)
        and getattr(args, "mainnet_exec", False)
        and not _mainnet_native_protection_enabled()
    ):
        print(
            "ERROR: --native-brackets is only allowed for paper or --testnet-exec. "
            "On mainnet it requires MAINNET_NATIVE_PROTECTION_ENABLED=true.\n"
            "The mainnet lane (--real/--mainnet-exec) keeps bar-close exits unless "
            "MAINNET_NATIVE_PROTECTION_ENABLED is clearly true. Remove --native-brackets "
            "or set the setting explicitly.",
            file=sys.stderr,
        )
        sys.exit(2)
    # S3: the two diagnostic receipt escape hatches are refused with mainnet.
    if getattr(args, "mainnet_exec", False) and (
        getattr(args, "allow_latency_unvalidated", False)
        or getattr(args, "allow_robustness_unvalidated", False)
    ):
        print(
            "ERROR: --allow-latency-unvalidated and --allow-robustness-unvalidated are "
            "refused together with --real/--mainnet-exec: mainnet requires fresh latency "
            "and robustness receipts and has no flag that skips them.",
            file=sys.stderr,
        )
        sys.exit(2)
    # Native brackets rely on reduce-only so a leftover SL/TP leg can only shrink
    # exposure, never open a reverse position (JD-A-001). Testnet can disable
    # reduce-only via TESTNET_USE_REDUCE_ONLY=false; refuse that combination.
    if (
        getattr(args, "native_brackets", False)
        and getattr(args, "testnet_exec", False)
        and os.getenv("TESTNET_USE_REDUCE_ONLY", "true").lower() == "false"
    ):
        print(
            "ERROR: --native-brackets requires reduce-only protective orders, but "
            "TESTNET_USE_REDUCE_ONLY=false disables them. Unset it or remove --native-brackets.",
            file=sys.stderr,
        )
        sys.exit(2)

    exec_mode = getattr(args, "execution_mode", "nautilus_trade_fill")
    if exec_mode != "nautilus_trade_fill":
        print(
            "ERROR: --execution-mode compat_fixed_slippage is not permitted for any live lane\n"
            "(paper, --testnet-exec, or --real/--mainnet-exec).\n"
            "Every live lane MUST use native nautilus_trade_fill (SandboxExecutionClient/native "
            "execution client + SimulatedExchange/live events)\n"
            "to preserve bit-for-bit fidelity with the backtest nautilus_trade_fill path.\n"
            "TradeSimulator (compat_fixed_slippage) is the legacy compat bridge for backtest regression ONLY.\n"
            "Omit --execution-mode or use --execution-mode nautilus_trade_fill (the default).",
            file=sys.stderr,
        )
        sys.exit(1)

    # --testnet-exec implies --testnet (ADR-3)
    if getattr(args, "testnet_exec", False):
        args.testnet = True

    # ── Mainnet lane REQUIRES a dedicated --session-id (JD round-1 fix F6) ────
    # Without --session-id, `_resolve_session_paths` returns the legacy
    # singleton paths (logs/live_paper_state.json, logs/live_state_snapshot.json)
    # — the SAME files the paper/testnet lane's API-launched singleton session
    # reads/writes. A mainnet run sharing those paths would seed its
    # kill-switch `session_start_equity` from paper capital and feed real
    # reconciliation from the paper lane's persisted position — silent
    # cross-lane contamination of real-money state. Refusing to arm here is
    # simpler and safer than introducing a parallel lane-specific singleton
    # path scheme, and is multi-session-friendly by construction.
    #
    # Checked BEFORE the M1/6C receipt gates below (cheap CLI-only check
    # first, fail fast) — these session-id guards used to sit after those
    # gates; moved up as part of the G7 defensive fix, fix/live-order-
    # lifecycle-r1, so a missing --session-id never has to wait on a
    # filesystem-dependent gate to fail.
    if getattr(args, "mainnet_exec", False) and not getattr(args, "session_id", None):
        print(
            "ERROR: --real/--mainnet-exec requires --session-id (a dedicated, "
            "unique session identifier). Without it, mainnet state files would "
            "collide with the paper/testnet lane's legacy singleton paths "
            "(logs/live_paper_state.json, logs/live_state_snapshot.json), "
            "letting paper capital/position leak into mainnet's kill-switch "
            "and real reconciliation. Pass --session-id <unique-id>.",
            file=sys.stderr,
        )
        sys.exit(2)

    # ── Testnet-exec lane ALSO REQUIRES a dedicated --session-id (G7 defensive
    # fix, fix/live-order-lifecycle-r1 — hardens the mainnet F6 guard above to
    # cover testnet too) ────────────────────────────────────────────────────
    # Same rationale as F6: without --session-id, `_resolve_session_paths`
    # returns the legacy singleton paths — the SAME files the paper lane's
    # API-launched singleton session reads/writes. A testnet-exec run sharing
    # those paths would seed its kill-switch `session_start_equity` from
    # paper capital and feed testnet reconciliation from the paper lane's
    # persisted position — silent cross-lane contamination of state whose
    # G1/G2 refuse-to-arm guards exist specifically to protect. This used to
    # be a warn-and-continue (JD round-2 W-N1) because a singleton-path
    # testnet session was merely INVISIBLE to
    # scripts/derive_mainnet_evidence.py (not counted toward
    # MAINNET_MIN_TESTNET_SESSIONS) — that observability gap still exists,
    # but the G1/G2 cross-lane-contamination risk this closes is a strictly
    # stronger reason to require it, mirroring mainnet's posture exactly.
    if getattr(args, "testnet_exec", False) and not getattr(args, "session_id", None):
        print(
            "ERROR: --testnet-exec requires --session-id (a dedicated, unique "
            "session identifier). Without it, testnet-exec state files would "
            "collide with the paper lane's legacy singleton paths "
            "(logs/live_paper_state.json, logs/live_state_snapshot.json), "
            "letting paper capital/position leak into testnet-exec's "
            "kill-switch and reconciliation state, AND this session would be "
            "invisible to scripts/derive_mainnet_evidence.py (which only "
            "scans logs/sessions/*/snapshot.json) — it would never count "
            "toward MAINNET_MIN_TESTNET_SESSIONS. Pass --session-id <unique-id>.",
            file=sys.stderr,
        )
        sys.exit(2)

    # ── G11 (fix/live-order-lifecycle-r1): live-feed-coverage cross-check ─────
    # Unconditional for EVERY live lane (paper, testnet-exec, mainnet-exec) —
    # unlike the M1/6C gates below this is NOT skipped for mainnet, since a
    # dead-on-arrival strategy is exactly as dangerous (arguably more so) on
    # mainnet as on paper/testnet. Runs at strategy-load time, strictly
    # before `node.run()` (well before the node is even built) — see
    # `_check_live_feed_coverage`'s docstring for the required-vs-optional
    # policy.
    _loaded_strategy_path = _find_strategy_file(args.strategies_dir, args.strategy)
    from backend_nautilus.signals.strategy_loader import load_loaded_strategy
    from backend_nautilus.signals.strategy_validator import StrategyValidationError
    try:
        loaded_strategy = load_loaded_strategy(_loaded_strategy_path)
    except (ValueError, StrategyValidationError) as exc:
        print(
            f"ERROR: strategy '{args.strategy}' is invalid and cannot be launched live: {exc}.",
            file=sys.stderr,
        )
        sys.exit(2)
    maker_strategies = [s for s in loaded_strategy.strategies.values() if s.execution.uses_maker_execution]
    if getattr(args, "mainnet_exec", False):
        for strategy in maker_strategies:
            if strategy.execution.tp_order == "limit_post_only":
                print(
                    "ERROR: Mainnet execution does not support execution.tp_order=limit_post_only for "
                    f"strategy '{strategy.name}': post-only take-profit orders are not yet validated on testnet.",
                    file=sys.stderr,
                )
                sys.exit(2)
    if (maker_strategies and getattr(args, "testnet_exec", False)
            and os.getenv("TESTNET_USE_REDUCE_ONLY", "true").lower() == "false"):
        print("ERROR: Maker execution requires reduce-only exits. Unset TESTNET_USE_REDUCE_ONLY=false.",
              file=sys.stderr)
        sys.exit(2)
    args.strategy_yaml_sha256 = loaded_strategy.sha256
    _intrabar_run_requires_brackets = _intrabar_run_requires_native_brackets(loaded_strategy)
    _reject_replay_only_depth_live(loaded_strategy)
    _reject_intrabar_depth_lane_live(loaded_strategy, args)
    _required_depth_actor_names = _required_depth_actors_live(loaded_strategy)
    _intrabar_depth_actor_names = (
        _required_depth_actor_names
        if _intrabar_run_requires_brackets else ()
    )
    # bar_close has no LiveDepthSession, but LayeringActor is still built and
    # fed by LiveL2FeedThread (all other depth actors are rejected for it), so
    # coverage must count Layering as fed for bar_close too.
    _coverage_depth_actor_names = (
        _intrabar_depth_actor_names
        if _intrabar_run_requires_brackets
        else tuple(name for name in _required_depth_actor_names if name == "LayeringActor")
    )
    _intrabar_raw_depth_actor_names = tuple(
        name for name in _intrabar_depth_actor_names
        if name in {
            "LayeringActor", "PullingActor", "SpoofingActor", "FlippingActor",
            "LTHTActor", "PassiveAbsorptionActor", "PayMovementActor",
            "RefreshingActor",
        }
    )
    _raw_l2_view_levels = None
    _raw_l2_stored_limit = None
    _raw_l2_price_band = None
    if _intrabar_raw_depth_actor_names:
        from backend_nautilus.indicators.depth.book_view import (
            DEFAULT_BOOK_VIEW_LEVELS,
            validate_book_view_levels,
        )

        try:
            _raw_l2_view_levels = validate_book_view_levels(
                DEFAULT_BOOK_VIEW_LEVELS
                if getattr(args, "depth_levels", None) is None
                else args.depth_levels
            )
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(2)
    elif getattr(args, "depth_levels", None) is not None:
        print(
            "ERROR: --l2-depth-levels requires an intrabar paper/testnet "
            "raw-L2 depth strategy.",
            file=sys.stderr,
        )
        sys.exit(2)
    if _intrabar_depth_actor_names:
        from backend_nautilus.indicators.depth.book_view import (
            DEFAULT_BOOK_VIEW_LEVELS,
            live_stored_book_policy,
        )

        _raw_l2_storage_policy = live_stored_book_policy(
            _raw_l2_view_levels
            if _raw_l2_view_levels is not None else DEFAULT_BOOK_VIEW_LEVELS,
            bar_close=False,
            has_raw_actors=bool(_intrabar_raw_depth_actor_names),
            has_bucketed_actors=(
                len(_intrabar_raw_depth_actor_names)
                < len(_intrabar_depth_actor_names)
            ),
        )
        _raw_l2_stored_limit = _raw_l2_storage_policy["max_levels_per_side"]
        _raw_l2_price_band = _raw_l2_storage_policy["price_band_per_side_usd"]
    _reject_intrabar_evaluation_live(
        loaded_strategy,
        mainnet=getattr(args, "mainnet_exec", False),
        testnet_exec=getattr(args, "testnet_exec", False),
        native_brackets=(
            bool(getattr(args, "native_brackets", False))
            or _intrabar_run_requires_brackets
        ),
        mainnet_native_protection_enabled=(
            _mainnet_native_protection_enabled()
            if getattr(args, "mainnet_exec", False) else False
        ),
    )
    if (
        _intrabar_run_requires_brackets
        and getattr(args, "testnet_exec", False)
        and os.getenv("TESTNET_USE_REDUCE_ONLY", "true").lower() == "false"
    ):
        print(
            "ERROR: intrabar evaluation requires reduce-only protective orders, "
            "but TESTNET_USE_REDUCE_ONLY=false disables them. Unset it.",
            file=sys.stderr,
        )
        sys.exit(2)
    _check_live_feed_coverage(
        args.strategy, args.strategies_dir, loaded_strategy=loaded_strategy,
        live_depth_actors=_coverage_depth_actor_names,
    )

    # ── M1/6C receipts: paper, testnet-exec AND mainnet-exec (S3) ──────────────
    # Runs BEFORE any network access (before binance_env/precheck or any venue
    # REST query). Mainnet requires the same fresh latency and robustness
    # receipts as paper/testnet; the two --allow-*-unvalidated escape hatches
    # are refused earlier at startup with mainnet.
    _lane = (
        "mainnet-exec" if getattr(args, "mainnet_exec", False)
        else "testnet-exec" if getattr(args, "testnet_exec", False)
        else "paper"
    )
    _strategy_yaml_path = _loaded_strategy_path
    _check_latency_receipt(
        args.strategy,
        results_root=os.path.join(PROJECT_ROOT, "results", "latency_stress"),
        allow_unvalidated=getattr(args, "allow_latency_unvalidated", False),
        lane=_lane,
        strategy_yaml_path=_strategy_yaml_path,
        strategy_yaml_sha256=loaded_strategy.sha256,
    )

    # ── Gate 6C: paper + testnet-exec robustness (Fase C stress-scenario) gate ──
    _check_robustness_receipt(
        args.strategy,
        results_root=os.path.join(PROJECT_ROOT, "results"),
        allow_unvalidated=getattr(args, "allow_robustness_unvalidated", False),
        lane=_lane,
        strategy_yaml_path=_strategy_yaml_path,
        strategy_yaml_sha256=loaded_strategy.sha256,
    )

    # ── Logging setup ──────────────────────────────────────────────────────────
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # Suppress noisy Nautilus internal loggers unless verbose
    if not args.verbose:
        for noisy in ("nautilus_trader", "asyncio"):
            logging.getLogger(noisy).setLevel(logging.WARNING)

    log = logging.getLogger("live.main")
    # T43: exact integer exchange milliseconds in the live Binance schemas
    # (paper/testnet/mainnet).  Idempotent; warns once and never fails if a
    # future library version renames/removes millis_to_nanos.
    from backend_nautilus.live.exact_time import install_exact_binance_millis_to_nanos
    install_exact_binance_millis_to_nanos(log)

    if _intrabar_run_requires_brackets and not getattr(args, "native_brackets", False):
        log.warning(
            "Intrabar evaluation (interval/on_change) requires native bracket exits; "
            "ENABLING native brackets automatically for paper/testnet (there is no "
            "bar-close exit alternative inside the bar)."
        )

    from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment
    binance_env = BinanceEnvironment.TESTNET if args.testnet else BinanceEnvironment.LIVE
    _precheck_market_data_or_exit(binance_env)

    # (G7 defensive fix supersedes the old warn-only JD round-2 W-N1 block that
    # used to live here: --testnet-exec without --session-id is now a hard
    # exit(2) above, before logging setup — see the guard next to the mainnet
    # F6 guard.)

    # ── Validate strategy ──────────────────────────────────────────────────────
    strategy_path = _loaded_strategy_path
    log.info("Strategy: %s (%s)", args.strategy, strategy_path)

    # SINGLE-RUN fail-closed pre-flight: strict=True raises a loud, actionable
    # ValueError if the REQUESTED strategy file is malformed, instead of the live
    # node coming up with a silently-tolerant load that emits 0 signals. This is a
    # single-strategy CLI entrypoint — the tolerant default (strict=False) is only
    # for the Cribado batch, which is never on this path.
    if args.campaign_id is not None or args.candidate_id is not None:
        from backend_nautilus.campaign.store import CampaignStore

        campaign_db_path = os.environ.get("RTB_DB_PATH", os.path.join(PROJECT_ROOT, "rtbflow.db"))
        with CampaignStore(campaign_db_path) as campaign_store:
            _validate_campaign_launch_identity(
                campaign_store,
                campaign_id=args.campaign_id,
                candidate_id=args.candidate_id,
                strategy_yaml_sha256=loaded_strategy.sha256,
            )

    # ── API keys ──────────────────────────────────────────────────────────────
    if args.testnet:
        # Testnet requires SEPARATE testnet keys (demo-fapi.binance.com).
        # NEVER fall back to production keys — they have different IP whitelists
        # and different auth domains. Without testnet-specific keys, run anonymous
        # (market data only via public endpoints).
        api_key = os.getenv("BINANCE_TESTNET_API_KEY") or None
        api_secret = os.getenv("BINANCE_TESTNET_API_SECRET") or None
        environment_str = "TESTNET"
    else:
        api_key = os.getenv("BINANCE_API_KEY") or None
        api_secret = os.getenv("BINANCE_API_SECRET") or None
        environment_str = "LIVE"

    _log_market_data_credentials(log, api_key, api_secret)

    # ── Per-session IO path resolution (PSA-0) ─────────────────────────────────
    # Resolves per-session or legacy singleton file paths based on --session-id.
    # All subsequent IO threads and helpers use these resolved values — not hardcoded paths.
    _state_file, _snapshot_file, _snapshot_file_tmp, _stop_file = _resolve_session_paths(args)
    _flatten_file = _resolve_flatten_file(args)
    log.info(
        "Session paths — state=%s snapshot=%s stop=%s flatten=%s session_id=%s",
        _state_file, _snapshot_file, _stop_file, _flatten_file, args.session_id or "(singleton/legacy)",
    )

    # ── Paper state ────────────────────────────────────────────────────────────
    # Crash-recovery state source: snapshot_file carries `position` continuously
    # (written every 500ms by _PublisherThread, atomic os.replace) and is the
    # REQUIRED source for reconciliation (position-reconciliation spec).
    # state_file (graceful-shutdown fallback) is stale-flat after a crash.
    paper_state = _read_crash_recovery_state(
        _state_file, _snapshot_file, args.capital
    )
    # Only the shutdown state file carries these; the snapshot never does.
    globals()["_PRIOR_UNRESOLVED_ENTRIES"] = _load_state(
        _state_file, args.capital,
    ).get("unresolved_entries")
    initial_capital = paper_state["capital"]

    log.info(
        "Starting live paper | strategy=%s env=%s capital=%.2f leverage=%dx",
        args.strategy, environment_str, initial_capital, args.leverage,
    )

    # ── Nautilus imports ───────────────────────────────────────────────────────
    try:
        from nautilus_trader.adapters.binance.config import (
            BinanceDataClientConfig,
        )
        from nautilus_trader.adapters.binance.common.enums import (
            BinanceAccountType,
        )
        from nautilus_trader.adapters.binance.factories import (
            BinanceLiveDataClientFactory,
        )
        from nautilus_trader.live.config import TradingNodeConfig
        from nautilus_trader.live.node import TradingNode
        from nautilus_trader.model.identifiers import InstrumentId, TraderId
        from nautilus_trader.common.config import LoggingConfig
        from backend_nautilus.backtest.config import BacktestConfig
        from backend_nautilus.backtest.engine_runner import build_registry_and_actors
        from backend_nautilus.registry.adapter import RegistryAdapter
        from backend_nautilus.signals.yaml_signal_strategy import (
            YAMLSignalStrategy,
            YAMLSignalStrategyConfig,
        )
        # Sandbox exec client for paper fills (ADR-001, Option A', SDD-3)
        from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
        from nautilus_trader.model.currencies import USDT
        from nautilus_trader.model.objects import Money
        from backend_nautilus.data.catalog_helpers import make_instrument
        from backend_nautilus.live.sandbox_factory import SandboxLiveExecClientFactory
        # LiveTradeRecorder: side-car actor that captures live TradeTicks to parquet
        # for post-session replay-parity verification (SDD-3 PR2).
        from backend_nautilus.live.live_recorder import LiveTradeRecorder
        # LiveFillRecorder: side-car actor that captures the strategy's own
        # OrderFilled events to JSONL, for backtest-vs-real fill fidelity
        # verification (WU5, finding H3). OBSERVE-ONLY -- see module docstring.
        from backend_nautilus.live.fill_recorder import LiveFillRecorder
    except ImportError as exc:
        print(f"Error: cannot import Nautilus dependencies: {exc}")
        print(
            "Make sure you are running with the Nautilus venv:\n"
            "  <project-root>/.venv-nautilus/Scripts/python.exe scripts/run_live_nautilus.py ..."
        )
        sys.exit(1)

    # ── Binance environment enum ───────────────────────────────────────────────
    try:
        from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment
        binance_env = BinanceEnvironment.TESTNET if args.testnet else BinanceEnvironment.LIVE
    except ImportError:
        # Fallback if enum path differs between Nautilus versions
        binance_env = None

    # ── Testnet-exec: explicit key read + LiveConfig testnet fields (WU 4.5) ──
    # Keys are read EXPLICITLY via os.getenv — never falls back to mainnet vars.
    # Hard-exit if keys are absent so the error is clear (not a Nautilus ValueError).
    testnet_exec_api_key: Optional[str] = None
    testnet_exec_api_secret: Optional[str] = None
    # (live_config construction moved earlier — always for paper path + testnet adds;
    # see "LiveConfig (paper path always..." block above. The previous if/None block
    # was removed by nautilus-paper-native-same-path SDD to avoid duplication and
    # ensure LiveConfig exists for the default paper (non-testnet-exec) path.)

    DATA_DIR = Path(args.data_dir)
    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

    # ── Instrument provider config ─────────────────────────────────────────────
    try:
        from nautilus_trader.adapters.binance.config import BinanceInstrumentProviderConfig
        instrument_provider_config = BinanceInstrumentProviderConfig(
            load_ids=frozenset({str(INSTRUMENT_ID)}),
        )
    except ImportError:
        instrument_provider_config = None

    # ── Build BacktestConfig for TradeSimulator (compat regression only) ─────
    # native_bracket_exits=False pinned explicitly (belt-and-suspenders): the
    # primary guard lives in YAMLSignalStrategy.__init__ (config.live_mode pins
    # _native_bracket_exits to False regardless of this field), but this field
    # defaults to True (ADR-0008) and must never silently apply to live/paper/
    # testnet — native brackets are backtest-only until an explicit owner
    # paper-validation opt-in exists.
    sim_config = BacktestConfig(
        strategy_file=strategy_path,
        strategy_name=args.strategy,
        date_from=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        date_to=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        mode="precise",
        initial_capital=initial_capital,
        leverage=args.leverage,
        slippage_pct=args.slippage_pct,
        taker_fee=args.fees_pct / 100.0,
        data_dir=str(DATA_DIR),
        verbose=True,
        native_bracket_exits=False,
    )

    # ── LiveConfig (paper path always; testnet-exec adds exec_* fields) ────────
    # This SDD (nautilus-paper-native-same-path): LiveConfig is now constructed
    # for the default paper path (not only testnet_exec). It carries the
    # execution_mode (from --execution-mode, default nautilus_trade_fill) and
    # live_mode=True so that _build and YAMLSignalStrategyConfig receive explicit
    # values instead of hardcodes. Testnet-exec lane continues to layer its
    # exec_* fields (pass-through or override).
    from backend_nautilus.live.config import LiveConfig
    live_config = LiveConfig(
        execution_mode=getattr(args, "execution_mode", "nautilus_trade_fill"),
        live_mode=True,
        # Thread CLI fee into LiveConfig so it is the declared source for paper instrument pre-seed.
        # (paper_fee_rate / paper_slippage_bps were previously dead / split-truth; now paper path reads from here.)
        paper_fee_rate=args.fees_pct / 100.0,
        # Group 5a fix: distinct maker fee (see LiveConfig.paper_maker_fee_rate
        # docstring) so a future native LIMIT bracket exit in paper does not
        # silently overcharge vs backtest's distinct maker fee.
        paper_maker_fee_rate=args.maker_fees_pct / 100.0,
        paper_slippage_bps=0.0,  # native paper: adverse slippage=0; fills at market via Sandbox (per LiveConfig doc)
        native_bracket_exits=bool(getattr(args, "native_brackets", False)) or _intrabar_run_requires_brackets,
    )
    if getattr(args, "testnet_exec", False):
        from backend_nautilus.live.execution_gate import ExecutionGate, assert_testnet_safe

        testnet_exec_api_key = os.getenv("BINANCE_FUTURES_TESTNET_API_KEY")
        testnet_exec_api_secret = os.getenv("BINANCE_FUTURES_TESTNET_API_SECRET")
        if not testnet_exec_api_key:
            log.error(
                "BINANCE_FUTURES_TESTNET_API_KEY is not set. "
                "Set it in .env or environment before using --testnet-exec."
            )
            sys.exit(1)
        if not testnet_exec_api_secret:
            log.error(
                "BINANCE_FUTURES_TESTNET_API_SECRET is not set. "
                "Set it in .env or environment before using --testnet-exec."
            )
            sys.exit(1)

        live_config.testnet_exec = True
        if live_config.native_bracket_exits:
            from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment as _BEnv

            _venue_problem = _native_bracket_venue_precheck(
                testnet_exec_api_key, testnet_exec_api_secret, _BEnv.TESTNET,
            )
            if _venue_problem is not None:
                print(
                    f"ERROR: --native-brackets refused: {_venue_problem}. Native bracket orders are not "
                    "persisted across restarts; flatten and cancel all orders (including conditional "
                    f"orders), then restart. {_venue_flatten_hint(_BEnv.TESTNET)}",
                    file=sys.stderr,
                )
                sys.exit(2)
        live_config.exec_enabled = os.getenv("TESTNET_EXEC_ENABLED", "false").lower() == "true"
        live_config.exec_dry_run = os.getenv("TESTNET_EXEC_DRY_RUN", "true").lower() != "false"
        # G14 (defensive/consistency fix, fix/live-order-lifecycle-r1): use the
        # SAME finite-guarded parser mainnet uses instead of a raw float() —
        # a non-finite TESTNET_MAX_*_USDT is ALREADY fail-closed downstream at
        # ExecutionGate.allow_entry step 3 (its finiteness guard blocks EVERY
        # entry outright when any input is NaN/Infinity), so this is not a
        # bypass fix. The goal is a clear STARTUP ERROR diagnostic instead of
        # a cryptic "every entry silently blocked" symptom the operator would
        # otherwise have to debug from the gate logs alone.
        live_config.max_position_usdt = _parse_finite_money_cap_env(
            "TESTNET_MAX_POSITION_USDT", os.getenv("TESTNET_MAX_POSITION_USDT", "500"),
        )
        live_config.max_daily_loss_usdt = _parse_finite_money_cap_env(
            "TESTNET_MAX_DAILY_LOSS_USDT", os.getenv("TESTNET_MAX_DAILY_LOSS_USDT", "50"),
        )
        live_config.use_reduce_only = os.getenv("TESTNET_USE_REDUCE_ONLY", "true").lower() != "false"
        live_config.max_leverage = int(os.getenv("TESTNET_MAX_LEVERAGE", "20"))

    # ── Mainnet-exec: explicit key read + LiveConfig mainnet fields (WU2) ──────
    # Keys are read EXPLICITLY via os.getenv("BINANCE_API_KEY"/"BINANCE_API_SECRET")
    # — NEVER falling back to BINANCE_FUTURES_TESTNET_* (strict lane separation,
    # design "Env-Var Separation Invariant"). Hard-exit if keys are absent.
    mainnet_exec_api_key: Optional[str] = None
    mainnet_exec_api_secret: Optional[str] = None
    if getattr(args, "mainnet_exec", False):
        mainnet_exec_api_key = os.getenv("BINANCE_API_KEY")
        mainnet_exec_api_secret = os.getenv("BINANCE_API_SECRET")
        if not mainnet_exec_api_key:
            log.error(
                "BINANCE_API_KEY is not set. Set it in .env or environment "
                "before using --real/--mainnet-exec."
            )
            sys.exit(1)
        if not mainnet_exec_api_secret:
            log.error(
                "BINANCE_API_SECRET is not set. Set it in .env or environment "
                "before using --real/--mainnet-exec."
            )
            sys.exit(1)

        # Mis-provisioning guard (design (b)): detect a mainnet key/secret that
        # collides with a configured testnet key/secret — this would indicate
        # the operator accidentally reused testnet credentials for mainnet (or
        # vice versa). Never logs key values — only whether a collision exists.
        _check_mainnet_testnet_key_collision(mainnet_exec_api_key, mainnet_exec_api_secret)

        live_config.mainnet_exec = True
        live_config.mainnet_native_protection_enabled = (
            _mainnet_native_protection_enabled()
        )
        live_config.mainnet_exec_enabled = os.getenv("MAINNET_EXEC_ENABLED", "false").lower() == "true"
        live_config.mainnet_exec_dry_run = os.getenv("MAINNET_EXEC_DRY_RUN", "true").lower() != "false"

        # (F2) A non-finite money cap (NaN/Infinity from a malformed env var)
        # must never silently arm the mainnet lane with an unusable/bypassed
        # cap — ExecutionGate.allow_entry's finiteness guard already blocks
        # NaN/Infinity comparisons, but catching a mis-configuration here, at
        # startup, gives a clear STARTUP ERROR instead of a gate that silently
        # blocks every single entry for a non-obvious reason.
        live_config.mainnet_max_position_usdt = _parse_finite_money_cap_env(
            "MAINNET_MAX_POSITION_USDT", os.getenv("MAINNET_MAX_POSITION_USDT", "100"),
        )
        live_config.mainnet_max_daily_loss_usdt = _parse_finite_money_cap_env(
            "MAINNET_MAX_DAILY_LOSS_USDT", os.getenv("MAINNET_MAX_DAILY_LOSS_USDT", "25"),
        )
        live_config.mainnet_use_reduce_only = os.getenv("MAINNET_USE_REDUCE_ONLY", "true").lower() != "false"
        live_config.mainnet_max_leverage = int(os.getenv("MAINNET_MAX_LEVERAGE", "3"))
        live_config.mainnet_evidence_path = os.getenv(
            "MAINNET_EVIDENCE_PATH", os.path.join(PROJECT_ROOT, "logs", "mainnet_evidence.json"),
        )
        live_config.mainnet_min_testnet_sessions = int(os.getenv("MAINNET_MIN_TESTNET_SESSIONS", "20"))

    # ── Build registry and actors via engine_runner ────────────────────────────
    # engine_runner.build_registry_and_actors() uses register_base() (TestClock stubs).
    # In TradingNode, we instantiate actors directly WITHOUT calling register_base() —
    # Nautilus kernel handles registration when trader.add_actor() is called.
    # We use the registry + actor list approach: build via engine_runner for the
    # registry, then instantiate clean actor instances for the TradingNode.
    #
    # IMPORTANT: We cannot reuse actor instances from engine_runner because they
    # have TestClock/TestComponentStubs registered. We must create fresh instances.
    # The RegistryAdapter is shared across all actors (plain dict, no Nautilus deps).

    registry = RegistryAdapter()
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    # Phase 6 (raw-L2 depth feed pilot): decide ONCE, before actor
    # construction, whether this strategy needs LayeringActor — drives both
    # `force_layering_actor` below AND whether `LiveL2FeedThread`/
    # `LiveL2Recorder` get started further down.
    _layering_needed = _layering_actor_needed(
        args.strategy, args.strategies_dir, loaded_strategy=loaded_strategy
    )
    _intrabar_depth_actors = tuple(_intrabar_depth_actor_names)

    # JD round1 (LIVE-RAIL) fix #4 — fail-closed trust-tier gate: refuse to
    # arm this live rail off a SCREENING-only depth indicator unless the
    # operator explicitly acknowledges it. Must run BEFORE any actor/
    # TradingNode construction below.
    if _layering_needed:
        _assert_layering_trust_tier_safe(
            getattr(args, "allow_screening_depth_live", False), log=log,
        )

    log.info("Instantiating actors...")
    try:
        actors_all, strategy_inst = _build_actors_and_strategy(
            registry=registry,
            data_dir=DATA_DIR,
            instrument_id=INSTRUMENT_ID,
            now_ms=now_ms,
            strategies_dir=args.strategies_dir,
            sim_config=sim_config,
            verbose=args.verbose,
            execution_mode=live_config.execution_mode,
            live_mode=live_config.live_mode,
            force_layering_actor=(False if _intrabar_depth_actors else _layering_needed),
            preloaded_strategies=loaded_strategy.strategies,
            live_config=live_config,
        )
    except Exception as exc:
        log.error("Failed to build actors/strategy: %s", exc, exc_info=True)
        sys.exit(1)
    if _raw_l2_view_levels is not None:
        from backend_nautilus.indicators.depth.book_view import book_view_declaration

        strategy_inst._raw_l2_book_view_metadata = book_view_declaration(
            _raw_l2_view_levels
        )

    # ── Paper live depth actors/session (T5/S7) ───────────────────────────────
    _live_depth_session = None
    if _intrabar_depth_actors:
        from backend_nautilus.live.live_depth import (
            BUCKETED_DEPTH_ACTOR_NAMES,
            LiveDepthSession,
            build_live_depth_actors,
        )
        from backend_nautilus.indicators.depth.book_view import DEFAULT_BOOK_VIEW_LEVELS
        _live_depth_instances = build_live_depth_actors(
            _intrabar_depth_actors, registry, INSTRUMENT_ID,
        )
        actors_all = list(actors_all) + list(_live_depth_instances.values())
        _raw_depth_actors = {
            name: actor for name, actor in _live_depth_instances.items()
            if name not in BUCKETED_DEPTH_ACTOR_NAMES
        }
        _bucketed_depth_actors = {
            name: actor for name, actor in _live_depth_instances.items()
            if name in BUCKETED_DEPTH_ACTOR_NAMES
        }
        _live_depth_session = LiveDepthSession(
            instrument_id=INSTRUMENT_ID, registry=registry,
            raw_actors=_raw_depth_actors,
            bucketed_actors=_bucketed_depth_actors,
            strategy=strategy_inst,
            book_view_levels=(
                _raw_l2_view_levels
                if _raw_l2_view_levels is not None else DEFAULT_BOOK_VIEW_LEVELS
            ),
        )
        _live_depth_session.enable_trade_gate()
        from backend_nautilus.live.live_depth import build_depth_trade_gate_actor
        actors_all.append(build_depth_trade_gate_actor(_live_depth_session))
        log.info(
            "Live paper depth actors enabled (SCREENING-only): %s — raw=%s bucketed=%s",
            ", ".join(_live_depth_instances),
            ", ".join(_raw_depth_actors) or "none",
            ", ".join(_bucketed_depth_actors) or "none",
        )

    # ── TradingNode config ─────────────────────────────────────────────────────
    data_client_kwargs: dict = {
        "account_type": BinanceAccountType.USDT_FUTURES,
        "use_agg_trade_ticks": True,
    }
    if api_key:
        data_client_kwargs["api_key"] = api_key
    if api_secret:
        data_client_kwargs["api_secret"] = api_secret
    if binance_env is not None:
        data_client_kwargs["environment"] = binance_env
    if instrument_provider_config is not None:
        data_client_kwargs["instrument_provider"] = instrument_provider_config

    prepared_warm = (_prepare_bot_warm(args.warm_state_dir, args.data_dir, log)
                     if getattr(args, 'warm_state_dir', None) is not None else None)
    data_client_config = BinanceDataClientConfig(**data_client_kwargs)
    data_client_config, data_client_factory = _tape_data_selection(
        getattr(args, "tape_feed", False), data_client_config, prepared_warm,
    )

    execution_venue = "unknown"
    _daily_loss_ledger = None  # only the armed lanes open one
    if getattr(args, "testnet_exec", False):
        # ── Testnet exec path (WU 4.5 / ADR-2, ADR-3, ADR-4, ADR-5) ─────────
        # assert_testnet_safe: hard-exit before building the shared real-venue
        # session if env != TESTNET. Receipts, credentials and limit checks
        # above/below are lane-specific; node wiring is the shared builder.
        assert_testnet_safe(binance_env)
        armed = live_config.exec_enabled and not live_config.exec_dry_run
        _daily_loss_ledger = None
        node, _gate, _ledger, execution_venue = _build_real_venue_session(
            lane_label="TESTNET-EXEC",
            trader_id="TESTNET-EXEC-001",
            binance_env=binance_env,
            api_key=testnet_exec_api_key,
            api_secret=testnet_exec_api_secret,
            use_reduce_only=live_config.use_reduce_only,
            max_position_usdt=live_config.max_position_usdt,
            max_daily_loss_usdt=live_config.max_daily_loss_usdt,
            max_leverage=live_config.max_leverage,
            enabled=live_config.exec_enabled,
            dry_run=live_config.exec_dry_run,
            native_brackets=live_config.native_bracket_exits,
            intrabar=_intrabar_run_requires_brackets,
            maker_strategies=maker_strategies,
            data_client_factory=data_client_factory,
            data_client_config=data_client_config,
            instrument_provider_config=instrument_provider_config,
            instrument_id=INSTRUMENT_ID,
            strategy_inst=strategy_inst,
            args=args,
            log=log,
            daily_loss_lane="testnet",
            max_leverage_env_name="TESTNET_MAX_LEVERAGE",
            initial_capital=initial_capital,
            flat_check=armed and not live_config.native_bracket_exits,
            mark_armed_start_check=armed,
            maker_guard_active=armed and bool(maker_strategies),
            native_bracket_prechecked=True,
            node_factory=lambda config: TradingNode(config=config),
        )
        _daily_loss_ledger = _ledger

        # NOTE (jd-fix per CRITICAL #3): the NAUTILUS_SMOKE_MODE synthetic guard was removed.
        # Synthetic R01 observables for the automated dry_run gate are now supplied by the
        # test harness (test_testnet_smoke.py) only. Prod runner has no test-only hijack.
        # Real --testnet-exec (manual/ad-hoc, DRY_RUN=false) exercises actual submission/lifecycle.

    elif getattr(args, "mainnet_exec", False):
        # ── Mainnet exec path (WU2, paso8-real-execution-cockpit) ───────────
        # assert_mainnet_safe: hard-exit before building the shared real-venue
        # session unless env=LIVE, MAINNET_EXEC_ENABLED=true, AND valid
        # sustained-testnet evidence exist. Gate 4 (confirm token) is checked
        # here too — before any client is built. The shared builder then wires
        # the same protection as testnet.
        from backend_nautilus.live.execution_gate import (
            ExecutionGate,
            assert_mainnet_safe,
            check_mainnet_confirm_token,
        )

        assert_mainnet_safe(
            binance_env,
            live_config.mainnet_evidence_path,
            live_config.mainnet_min_testnet_sessions,
            args.strategy,
            loaded_strategy.sha256,
        )

        # Gate 4 — operator confirm token. Mismatch/missing → exit 2. Never logs
        # the token value itself (only whether it matched). Constant-time
        # comparison (hmac.compare_digest) via check_mainnet_confirm_token.
        _confirm_token_env = os.getenv("MAINNET_CONFIRM_TOKEN")
        if not check_mainnet_confirm_token(args.confirm_mainnet, _confirm_token_env):
            log.error(
                "MAINNET BLOCK: --confirm-mainnet does not match MAINNET_CONFIRM_TOKEN "
                "(or the token is unset). Refusing to build TradingNode."
            )
            sys.exit(2)

        if not live_config.mainnet_use_reduce_only:
            print(
                "ERROR: Maker execution requires reduce-only exits. "
                "Mainnet requires reduce-only exits for every strategy; "
                "MAINNET_USE_REDUCE_ONLY=false is refused. Unset MAINNET_USE_REDUCE_ONLY=false.",
                file=sys.stderr,
            )
            sys.exit(2)
        _daily_loss_ledger = None
        node, _gate, _ledger, execution_venue = _build_real_venue_session(
            lane_label="MAINNET-EXEC",
            trader_id="MAINNET-EXEC-001",
            binance_env=binance_env,
            api_key=mainnet_exec_api_key,
            api_secret=mainnet_exec_api_secret,
            use_reduce_only=live_config.mainnet_use_reduce_only,
            max_position_usdt=live_config.mainnet_max_position_usdt,
            max_daily_loss_usdt=live_config.mainnet_max_daily_loss_usdt,
            max_leverage=live_config.mainnet_max_leverage,
            enabled=live_config.mainnet_exec_enabled,
            dry_run=live_config.mainnet_exec_dry_run,
            native_brackets=live_config.native_bracket_exits,
            intrabar=_intrabar_run_requires_brackets,
            maker_strategies=maker_strategies,
            data_client_factory=data_client_factory,
            data_client_config=data_client_config,
            instrument_provider_config=instrument_provider_config,
            instrument_id=INSTRUMENT_ID,
            strategy_inst=strategy_inst,
            args=args,
            log=log,
            daily_loss_lane="mainnet",
            max_leverage_env_name="MAINNET_MAX_LEVERAGE",
            initial_capital=initial_capital,
            flat_check=(
                not live_config.mainnet_exec_dry_run
                and not live_config.native_bracket_exits
            ),
            mark_armed_start_check=not live_config.mainnet_exec_dry_run,
            maker_guard_active=(
                not live_config.mainnet_exec_dry_run and bool(maker_strategies)
            ),
            native_bracket_prechecked=False,
            node_factory=lambda config: TradingNode(config=config),
        )
        _daily_loss_ledger = _ledger

    else:
        # ── Paper (Sandbox) path — native by default (nautilus-paper-native-same-path) ─
        # LiveConfig(execution_mode=nautilus_trade_fill, live_mode=True) was threaded
        # from CLI/args (or default) into _build_actors_and_strategy → YAMLSignalStrategyConfig.
        # This makes paper use the identical Sandbox/SimulatedExchange path as
        # backtest nautilus_trade_fill validation (strategy._sim=None, native ledger).
        # Sandbox exec client config (ADR-001 A', SDD-3):
        # SandboxExecutionClient wraps SimulatedExchange + BacktestExecClient.
        # Fee model sourced from live_config.paper_fee_rate (now the declared carrier for paper; CLI --fees-pct threaded).
        # Previously split (sim_config.taker_fee from BacktestConfig/args) making paper_* dead code.
        # G3: SandboxExecutionClient emits AccountState in __init__ (before connect),
        #     so ExecEngine/portfolio must be registered before the client builds.
        # TradeSimulator (compat) is NOT used for paper; it is the legacy bridge for
        # backtest regression only (see LiveConfig docstring).
        if maker_strategies:
            log.warning(
                "Paper maker fills are diagnostic only: Sandbox matches live aggTrades with touch enabled "
                "and no paired Replay quotes, liquidity consumption or queue model. "
                "Do not use these fills to establish maker fill or PnL fidelity."
            )
        paper_exec_cfg = SandboxExecutionClientConfig(
            venue="BINANCE",
            oms_type="NETTING",
            account_type="MARGIN",
            base_currency="USDT",
            starting_balances=[f"{initial_capital} USDT"],
            default_leverage=Decimal(str(args.leverage)),
            bar_execution=False,
            # T5b: intrabar paper has the real quote stream, so the Sandbox L1
            # book is fed by real quotes only (real quotes lost when trades
            # advanced the shared book clock). Bar-close keeps its existing
            # trade-fed venue configuration unchanged.
            trade_execution=not _intrabar_run_requires_brackets,
        )
        # S2: execution venue recorded where the execution client is built.
        execution_venue = "simulated"

        node_config = TradingNodeConfig(
            trader_id=TraderId("LIVE-PAPER-001"),
            data_clients={"BINANCE": data_client_config},
            exec_clients={"BINANCE": paper_exec_cfg},  # Sandbox paper fills (SDD-3)
            logging=LoggingConfig(log_level="INFO" if not args.verbose else "DEBUG"),
        )

        # ── Build TradingNode ──────────────────────────────────────────────────
        log.info("Building TradingNode (env=%s)...", environment_str)
        try:
            node = TradingNode(config=node_config)
            node.add_data_client_factory("BINANCE", data_client_factory)
            # G1/G2: factory __name__ == 'SandboxLiveExecClientFactory' is required
            # for TradingNodeBuilder to inject the portfolio into the exec client.
            node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
            node.build()
            from backend_nautilus.live.paper_fees import pin_paper_fees
            pin_paper_fees(
                node, live_config.paper_maker_fee_rate, live_config.paper_fee_rate, log,
            )
            _install_market_resubscribe(node, strategy_inst, log)
            if _intrabar_run_requires_brackets:
                _install_intrabar_data_pump(node, log)
        except Exception as exc:
            log.error("TradingNode build failed: %s", exc, exc_info=True)
            sys.exit(1)

        # ── Pre-seed instrument cache (G4/G5) ──────────────────────────────────
        # ADR-5: only for paper path. Testnet-exec path uses provider on connect.
        # Must happen AFTER node.build() but BEFORE node.run() (which calls connect).
        # SandboxExecutionClient.connect() calls cache.instruments(venue=...) — the
        # instrument must be present.
        _paper_instrument = make_instrument(
            taker_fee=live_config.paper_fee_rate,
            # Group 5a fix: distinct maker fee (was live_config.paper_fee_rate,
            # i.e. maker==taker) — see LiveConfig.paper_maker_fee_rate.
            maker_fee=live_config.paper_maker_fee_rate,
        )
        node.kernel.cache.add_instrument(_paper_instrument)
        log.info(
            "Instrument pre-seeded: %s  taker_fee=%.5f (from live_config.paper_fee_rate) "
            "maker_fee=%.5f (from live_config.paper_maker_fee_rate)",
            _paper_instrument.id,
            float(str(_paper_instrument.taker_fee)),
            float(str(_paper_instrument.maker_fee)),
        )

        # G15 defensive fix (fix/live-order-lifecycle-r1): inject a
        # pass-through/observability ExecutionGate — see
        # `_build_paper_pass_through_gate`'s docstring for why this never
        # blocks a plausible paper order (paper fill behavior is unchanged).
        exec_gate = _build_paper_pass_through_gate(initial_capital, args.leverage)
        strategy_inst._config.execution_gate = exec_gate
        log.info(
            "ExecutionGate injected (PAPER, pass-through/observability — "
            "never blocks a plausible paper order): enabled=%s dry_run=%s "
            "max_position_usdt=%.0f max_daily_loss_usdt=%.0f max_leverage=%d",
            exec_gate.enabled,
            exec_gate.dry_run,
            exec_gate.max_position_usdt,
            exec_gate.max_daily_loss_usdt,
            exec_gate.max_leverage,
        )

    # ── Opt-in native brackets (paper/testnet only; mainnet refused in main) ──
    if live_config.native_bracket_exits:
        strategy_inst.enable_live_native_bracket_exits()
        log.warning(
            "Native bracket exits ENABLED (paper/testnet opt-in): SL/TP are native "
            "reduce-only exchange orders, as in the backtest default (ADR-0009)."
        )

    # ── Register actors and strategy with the trader ───────────────────────────
    log.info("Registering %d actors + strategy...", len(actors_all))
    for actor in actors_all:
        node.trader.add_actor(actor)
    _shutdown_requested = threading.Event()
    _warm_restore_failed = threading.Event()
    if prepared_warm is not None:
        from backend_nautilus.live.warm_startup import WarmRestoreActor
        def _warm_stop():
            _shutdown_requested.set()
            try:
                node.kernel.loop.call_soon_threadsafe(node.stop)
            except Exception:
                log.exception('Could not schedule warm failure shutdown')
                os.kill(os.getpid(), signal.SIGINT)
        node.trader.add_actor(WarmRestoreActor(actors_all, registry, prepared_warm,
                                              lambda: data_client_factory.client,
                                              _warm_restore_failed, _warm_stop))
    node.trader.add_strategy(strategy_inst)

    # ── Position reconciliation (position-reconciliation spec, A+C invariant) ─
    # MUST run before any signal evaluation. node.run() (below) blocks on the
    # main thread and only THEN dispatches strategy events (on_start → bars →
    # _evaluate), so calling this here — after add_strategy, before node.run() —
    # satisfies "reconciliation completes before _evaluate is scheduled or
    # invoked for the first bar".
    #
    # Mainnet lane (WU3): uses the `_reconcile_real_state` sibling with a REAL
    # portfolio read (node.portfolio) instead of the paper/Sandbox always-flat
    # assumption — a stale/mismatched real position must never be silently
    # adopted (refuse-to-arm policy). Testnet-exec (G1/G2 defensive fix,
    # fix/live-order-lifecycle-r1) now mirrors the SAME fail-closed posture via
    # its own `_reconcile_testnet_state` sibling — it is also a real venue
    # (RTBBinanceExecClientFactory against Binance testnet), so a persisted
    # open position must never be silently flat-restarted (that policy stays
    # correct ONLY for the paper Sandbox, which always boots flat by
    # construction, ADR-C). Paper is the ONLY lane still calling
    # `_reconcile_paper_state` with portfolio_position=None.
    if getattr(args, "mainnet_exec", False):
        # (F1 item 4) Mainnet-only: re-read crash-recovery state via the
        # mainnet reader so `recovery_status`/`kill_switch_tripped` are
        # available to `_reconcile_real_state`'s leading guards (F1/F4).
        # Paper/testnet-exec paths are UNTOUCHED — they keep using the
        # `paper_state` built earlier via the plain `_read_crash_recovery_state`.
        _mainnet_paper_state = _read_crash_recovery_state_mainnet(
            _state_file, _snapshot_file, args.capital,
        )
        # _handle_mainnet_reconciliation catches RealReconciliationRefusedError,
        # persists a best-effort diagnostic snapshot, and hard-exits(2) — it
        # NEVER returns in that case, so node.run() (below) is unreachable.
        reconciliation_result = _handle_mainnet_reconciliation(
            node, strategy_inst, _mainnet_paper_state, INSTRUMENT_ID, args, _snapshot_file,
            daily_loss_ledger=_daily_loss_ledger,
        )
    elif getattr(args, "testnet_exec", False):
        # (G2) Testnet-exec: re-read crash-recovery state via the SAME reader
        # used by mainnet — its body is lane-agnostic (no mainnet-specific
        # logic; it just surfaces recovery_status/kill_switch_tripped from
        # whatever snapshot/state files this lane's own `_resolve_session_paths`
        # already resolved above) — so `_reconcile_testnet_state`'s leading
        # guards see the same sticky signals mainnet does. Paper is UNTOUCHED
        # — it keeps using the `paper_state` built earlier via the plain
        # `_read_crash_recovery_state`.
        _testnet_paper_state = _read_crash_recovery_state_mainnet(
            _state_file, _snapshot_file, args.capital,
        )
        # _handle_testnet_reconciliation catches TestnetReconciliationRefusedError,
        # persists a best-effort diagnostic snapshot, and hard-exits(2) — it
        # NEVER returns in that case, so node.run() (below) is unreachable.
        reconciliation_result = _handle_testnet_reconciliation(
            node, strategy_inst, _testnet_paper_state, INSTRUMENT_ID, args, _snapshot_file,
            daily_loss_ledger=_daily_loss_ledger,
        )
    else:
        reconciliation_result = _reconcile_paper_state(
            strategy_inst, paper_state, portfolio_position=None
        )

    # JD-A-009: a declaration is booked only after reconciliation accepted the
    # launch, and only for an unresolved mark (vanished positions already booked
    # their own declaration inside reconciliation). A refused launch books none.
    if (
        _daily_loss_ledger is not None
        and getattr(args, "declare_daily_result", None) is not None
        and not (
            isinstance(reconciliation_result, dict)
            and reconciliation_result.get("declared_result_usdt") is not None
        )
    ):
        _had_mark = _daily_loss_ledger.unresolved_result_day is not None
        _apply_declared_daily_result(
            _daily_loss_ledger, args.declare_daily_result, log,
        )
        if _had_mark:
            try:
                strategy_inst._native_result_incomplete_reason = None
            except Exception:
                pass
    if (
        isinstance(reconciliation_result, dict)
        and reconciliation_result.get("declared_result_usdt") is not None
    ):
        try:
            if getattr(strategy_inst, "_native_result_incomplete_reason", None):
                strategy_inst._native_result_incomplete_reason = None
        except Exception:
            pass

    # L20: no armed start may proceed after the declaration was processed while
    # the ledger still holds an unresolved-result mark (when in doubt, refuse).
    if _daily_loss_ledger is not None:
        _pending_mark_day = _daily_loss_ledger.unresolved_result_day
        if _pending_mark_day is not None:
            _lane_name = "mainnet" if getattr(args, "mainnet_exec", False) else "testnet"
            message = (
                f"ERROR: {_lane_name} daily-loss ledger refused: UTC day "
                f"{_pending_mark_day} still has an unresolved-result mark after "
                "the declaration was processed. Refusing to arm. Declare the "
                "separate loss for that UTC day with --declare-daily-result <USDT> "
                "(0 is valid when nothing is missing) and start again with the same "
                "--session-id; the next declaration is booked once against the mark "
                "and clears it (no new session id is needed)."
            )
            try:
                _daily_loss_ledger.close()
            except Exception:
                pass
            log.error(message)
            print(message, file=sys.stderr)
            sys.exit(2)

    # ── LiveTradeRecorder: side-car actor (SDD-3 PR2) ──────────────────────────
    # Captures live TradeTick objects to day-bucketed parquet under data/live_capture/
    # for post-session replay-parity verification. NEVER writes to data/btcusdt/aggTrades/.
    _capture_root = os.path.join(PROJECT_ROOT, "data", "live_capture")
    recorder = LiveTradeRecorder(capture_root=_capture_root)
    node.trader.add_actor(recorder)
    log.info("LiveTradeRecorder registered — session=%s", recorder.session_id)

    # ── LiveFillRecorder: side-car actor (WU5, H3) ─────────────────────────────
    # Captures the strategy's own OrderFilled events to JSONL under the SAME
    # session id as LiveTradeRecorder, so a single session dir carries both
    # the tick data and the real fills needed by
    # scripts/compare_fills_vs_backtest.py. OBSERVE-ONLY: never affects order
    # routing or fills.
    fill_recorder = LiveFillRecorder(capture_root=_capture_root, session_id=recorder.session_id)
    node.trader.add_actor(fill_recorder)
    log.info("LiveFillRecorder registered — session=%s", fill_recorder.session_id)

    # Resolve the public owning loop before starting producer/watchdog threads.
    l2_dispatcher = None
    from backend_nautilus.live.actor_lookup import find_actor
    if _live_depth_session is not None:
        from backend_nautilus.live.raw_l2_dispatch import create_live_depth_dispatcher
        l2_dispatcher = create_live_depth_dispatcher(
            node, _live_depth_session, registry, log,
        )
    else:
        _layering_actor_inst = find_actor(actors_all, "layering") if _layering_needed else None
        if _layering_actor_inst is not None:
            from backend_nautilus.live.raw_l2_dispatch import create_layering_dispatcher
            l2_dispatcher = create_layering_dispatcher(node, _layering_actor_inst, registry, log)

    # ── Heartbeat ──────────────────────────────────────────────────────────────
    heartbeat: Optional[_HeartbeatThread] = None
    if args.heartbeat > 0:
        heartbeat = _HeartbeatThread(strategy_inst, registry, args.heartbeat)
        heartbeat.start()

    # ── OI REST poller ──────────────────────────────────────────────────────────
    # Polls Binance Futures /fapi/v1/openInterest every 60s and injects the value
    # into OITrackerActor so OI indicators stay live beyond the initial parquet seed.
    oi_poller: Optional[_OIPollerThread] = None
    # The canonical slot works for both Python and native-hosted actors.
    _oi_actor_inst = find_actor(actors_all, "oi_tracker")
    if _oi_actor_inst is not None:
        oi_poller = _OIPollerThread(
            _oi_actor_inst,
            testnet=args.testnet,
            # B2/M4: wire the strategy's freshness tracker (live-only; None in
            # backtest) so touch("open_interest") activates the staleness gate.
            freshness_tracker=getattr(strategy_inst, "_freshness_tracker", None),
        )
        oi_poller.start()
        log.info("OI REST poller started — OI indicators will update every 60s.")
    else:
        log.warning("OITrackerActor not found in actors list — OI REST polling disabled.")

    # ── Raw-L2 live feed (Phase 6, raw-L2 depth feed pilot) ─────────────────────
    # Only started when `_layering_needed` (computed before actor construction,
    # above) — a strategy without any `layering_*` condition never pays for a
    # WS connection it doesn't use. Schedules LayeringActor.on_data() on the
    # owning loop; the producer thread never writes actor/registry state.
    # Independently, a LiveL2Recorder side-car capture (Phase 6.3) shares
    # the same session id as `LiveTradeRecorder`/`LiveFillRecorder` above.
    l2_feed: Optional["LiveL2FeedThread"] = None
    l2_recorder: Optional["LiveL2Recorder"] = None
    # Deferred-safe fix #1: liveness watchdog for `l2_feed` — see
    # `_L2FeedLivenessWatchdogThread` docstring for the full rationale (a
    # feed-thread death that escapes its own internal reconnect loop used to
    # go completely unnoticed until shutdown).
    l2_feed_watchdog: Optional["_L2FeedLivenessWatchdogThread"] = None
    _l2_feed_needed = bool(_live_depth_session is not None or _layering_needed)
    if _l2_feed_needed:
        if l2_dispatcher is not None:
            from backend_nautilus.live.live_l2_feed import LiveL2FeedThread
            from backend_nautilus.live.live_l2_recorder import LiveL2Recorder

            l2_recorder = LiveL2Recorder(capture_root=_capture_root, session_id=recorder.session_id)
            _l2_feed_holder: dict[str, Any] = {}

            def _l2_on_snapshot(snapshot, _dispatch=l2_dispatcher, _rec=l2_recorder):
                # Queue indicator delivery first; capture remains producer-side.
                # Capture is not proof that the actor consumed this snapshot.
                if _live_depth_session is not None:
                    feed_obj = _l2_feed_holder.get("feed")
                    mark = feed_obj.mark_price if feed_obj is not None else 0.0
                    mark_ts = (
                        getattr(feed_obj, "mark_price_ts_ms", None)
                        if feed_obj is not None else None
                    )
                    _dispatch.submit(snapshot, mark, mark_ts)
                else:
                    _dispatch.submit(snapshot)
                try:
                    _rec.on_snapshot(snapshot)
                except Exception as _rec_exc:
                    log.warning("LiveL2Recorder.on_snapshot error: %s", _rec_exc)

            def _l2_on_feed_state(kind, detail="", _dispatch=l2_dispatcher):
                submit_state = getattr(_dispatch, "submit_feed_state", None)
                if callable(submit_state):
                    submit_state(kind, detail)

            def _start_l2_feed() -> "LiveL2FeedThread":
                feed = LiveL2FeedThread(
                    instrument_id=INSTRUMENT_ID,
                    on_snapshot=_l2_on_snapshot,
                    # No --symbol CLI flag exists — INSTRUMENT_ID is
                    # hardcoded to BTCUSDT-PERP.BINANCE above, so the WS/REST
                    # symbol matches it.
                    symbol="btcusdt",
                    testnet=args.testnet,
                    on_status=_l2_on_feed_state if _live_depth_session is not None else None,
                    max_levels_per_side=_raw_l2_stored_limit,
                    price_band_per_side_usd=_raw_l2_price_band,
                )
                _l2_feed_holder["feed"] = feed
                if _live_depth_session is not None:
                    _live_depth_session.set_feed_stats_provider(
                        lambda: (
                            _l2_feed_holder["feed"].book_stats()
                            if _l2_feed_holder.get("feed") is not None else None
                        )
                    )
                feed.start()
                return feed

            l2_feed = _start_l2_feed()
            if _live_depth_session is not None:
                log.info(
                    "Primary paper depth feed started — all required depth actors + "
                    "LiveL2Recorder session=%s (public book + mark price; raw 100 ms, "
                    "bucketed 1 s)",
                    l2_recorder.session_id,
                )
            else:
                log.info(
                    "Raw-L2 live feed started — LayeringActor + LiveL2Recorder session=%s",
                    l2_recorder.session_id,
                )

            def _restart_l2_feed() -> None:
                # Deferred-safe fix #1: rebinds the OUTER `l2_feed` so the
                # existing shutdown-path join/close code below always
                # operates on whichever LiveL2FeedThread instance is
                # CURRENTLY live (best-effort — see watchdog docstring).
                nonlocal l2_feed
                l2_feed = _start_l2_feed()

            def _l2_feed_alive() -> bool:
                return l2_feed is not None and l2_feed.is_alive()

            def _l2_feed_shutdown_in_progress() -> bool:
                # `_shutdown_requested` is assigned later in this function
                # (Shutdown coordination section below) but this closure is
                # only ever CALLED by the watchdog's poll loop, which never
                # fires before `poll_interval` seconds after `start()` —
                # long after that assignment has already run. Safe
                # late-bound closure, same idiom the rest of this module
                # already relies on for nested watcher/handler functions.
                return _shutdown_requested.is_set()

            l2_feed_watchdog = _L2FeedLivenessWatchdogThread(
                is_alive_fn=_l2_feed_alive,
                restart_fn=_restart_l2_feed,
                should_stop_fn=_l2_feed_shutdown_in_progress,
            )
            l2_feed_watchdog.start()
            log.info("L2 feed liveness watchdog started (polls every 10.0s).")
        else:
            log.warning(
                "Strategy references layering_* but LayeringActor was not found "
                "in actors list — raw-L2 live feed disabled."
            )

    # ── Boot: delete any stale pre-existing stop-file ─────────────────────────
    # Must run BEFORE the publisher starts (so the node never advertises as
    # stoppable with a stale stop-file still present) and AFTER the node is
    # built (so the stop-file path is resolved).
    #
    # Cutoff selection: when the parent (API /live/start) passed
    # RTB_STOP_CLEANUP_CUTOFF_TS, use that — it was captured after stale-stop
    # cleanup and before Popen, so any stop-file created by a /stop call after
    # /start returns has mtime >= cutoff and survives.  Fall back to _boot_ts
    # for standalone/manual runs where no parent cutoff is available.
    _cleanup_cutoff = _stop_cleanup_cutoff  # already resolved: env override or _boot_ts fallback
    _should_delete = _should_delete_stale_stop_file(_stop_file, _cleanup_cutoff)
    if _should_delete is True:
        try:
            _stale_mtime = os.path.getmtime(_stop_file)
            os.remove(_stop_file)
            log.info(
                "Deleted stale pre-existing stop-file at boot (mtime=%.1f < cutoff=%.1f): %s",
                _stale_mtime, _cleanup_cutoff, _stop_file,
            )
        except Exception as _exc:
            log.warning("Could not delete pre-existing stop-file at boot: %s", _exc)
    elif _should_delete is False:
        try:
            _stale_mtime = os.path.getmtime(_stop_file)
            log.info(
                "Preserving stop-file created during boot (mtime=%.1f >= cutoff=%.1f): %s",
                _stale_mtime, _cleanup_cutoff, _stop_file,
            )
        except Exception as _exc:
            log.warning("Could not inspect pre-existing stop-file at boot: %s", _exc)

    # ── Boot: delete any stale pre-existing flatten-file ──────────────────────
    # Unlike stop-file, flatten has no "created during my own boot window" race to
    # protect (POST /flatten is only meaningful once a session is already running
    # and discoverable), so a blanket cleanup at boot is sufficient — any leftover
    # flatten-request from a prior process must not immediately flatten this fresh
    # session.
    try:
        if os.path.exists(_flatten_file):
            os.remove(_flatten_file)
            log.info("Deleted stale pre-existing flatten-file at boot: %s", _flatten_file)
    except Exception as _exc:
        log.warning("Could not delete pre-existing flatten-file at boot: %s", _exc)

    # ── Shutdown coordination ──────────────────────────────────────────────────
    # MUST be initialized BEFORE the stop-file watcher so it sees a real Event object.
    # The event was initialized before registering the warm restore actor.

    # ── Stop-file watcher ──────────────────────────────────────────────────────
    # Started BEFORE node.run() so it can detect a stop-file written by
    # POST /api/nautilus/live/stop during or after session initialization.
    # node.stop() is called by the watcher on detection — it unblocks node.run().
    stop_watcher = _StopFileWatcherThread(node, _stop_file, _shutdown_requested)
    stop_watcher.start()

    # ── Flatten-file watcher (panic button) ────────────────────────────────────
    # Consumes POST /api/nautilus/live/flatten's flatten-request file. Reuses the
    # same 1s poll cadence as the stop-file watcher above but on its own thread —
    # unlike stop, flatten does NOT shut the node down (it flattens and keeps
    # running so the operator can keep monitoring / act again later).
    flatten_watcher = _FlattenFileWatcherThread(node, strategy_inst, INSTRUMENT_ID, _flatten_file)
    flatten_watcher.start()

    # ── Stale-position defensive flatten watchdog (G3/G5) ──────────────────────
    # Catastrophe close: if aggTrade goes critically stale (WS gap) while a
    # position is open, on_bar never runs (bars ride the same WS as ticks) so
    # SL/max_hold are never re-evaluated — this watchdog force-flattens the
    # position after `stale_threshold_s` (default 120s) instead of letting it
    # run unmanaged for the gap's duration. See _StalePositionWatchdogThread
    # docstring for the full audit context and idempotency/guard details.
    stale_position_watchdog = _StalePositionWatchdogThread(node, strategy_inst, INSTRUMENT_ID)
    stale_position_watchdog.start()

    # ── Owner-loop lag monitor (max and p99 per session for the snapshot) ─────
    loop_lag_monitor = None
    try:
        from backend_nautilus.live.loop_lag import LoopLagMonitor
        loop_lag_monitor = LoopLagMonitor(node.get_event_loop())
        loop_lag_monitor.start()
        log.info("Loop-lag monitor started (100ms probes; max/p99 in snapshot).")
    except Exception as _lag_exc:
        log.warning("Loop-lag monitor unavailable: %s", _lag_exc)
        loop_lag_monitor = None

    # ── Publisher (live snapshot for FastAPI/frontend) ─────────────────────────
    # Started AFTER stale-stop cleanup so the node never advertises as stoppable
    # while a stale stop-file from a prior run is still on disk.
    _start_ts = time.time()
    publisher = _PublisherThread(
        strategy_inst, registry, args, _start_ts, initial_capital,
        snapshot_file=_snapshot_file,
        snapshot_file_tmp=_snapshot_file_tmp,
        reconciliation=reconciliation_result,
        node=node,
        flatten_watcher=flatten_watcher,
        instrument_id=INSTRUMENT_ID,
        signing_key=_init_snapshot_signing(args, log),
        market_data_getter=(lambda: _bot_market_data(data_client_factory.client, prepared_warm))
        if getattr(args, 'tape_feed', False) else None,
        loop_lag_monitor=loop_lag_monitor,
        execution_venue=execution_venue,
    )
    publisher.start()

    # G9 defensive fix: wire the synchronous snapshot-flush hook (all 3 live
    # lanes — paper/testnet-exec/mainnet) so a crash in the up-to-500ms gap
    # right after a position opens/closes still leaves persisted_position
    # reflecting that just-opened/closed state on restart. See
    # `_PublisherThread.flush_now` and `YAMLSignalStrategyConfig.
    # live_snapshot_flush_callback` docstrings.
    strategy_inst._config.live_snapshot_flush_callback = publisher.flush_now

    # ── Signal handler for graceful shutdown ───────────────────────────────────
    _SHUTDOWN_FORCE.clear()
    _handle_signal = _build_signal_handler(node, _shutdown_requested, log)

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    # ── Run ────────────────────────────────────────────────────────────────────
    log.info(
        "TradingNode starting — strategy=%s env=%s capital=%.2f leverage=%dx",
        args.strategy, environment_str, initial_capital, args.leverage,
    )
    log.info("Press Ctrl+C to stop.")

    from backend_nautilus.live.loop_stall import (
        LoopStallRecorder, install_queued_logging, raise_live_priority,
    )

    queued_logging = install_queued_logging()
    raise_live_priority()
    publisher.loop_stall = LoopStallRecorder(node.get_event_loop())
    publisher.loop_stall.start()

    try:
        if _daily_loss_ledger is not None:
            try:
                _daily_loss_ledger.begin_session()
            except Exception as exc:
                message = (
                    f"ERROR: could not write the daily-loss session mark "
                    f"({_daily_loss_ledger.path}): {exc}; refusing to arm."
                )
                log.error("%s", message, exc_info=True)
                print(message, file=sys.stderr)
                sys.exit(2)
        # node.run() blocks until shutdown
        node.run()
    except KeyboardInterrupt:
        log.info("KeyboardInterrupt received — shutting down...")
    except Exception as exc:
        log.error("TradingNode runtime error: %s", exc, exc_info=True)
    finally:
        publisher.loop_stall.stop()  # a stopped loop is not a stall
        # Reject queued/new callbacks before producer or recorder teardown.
        if _live_depth_session is not None:
            try:
                _live_depth_session.stop_trade_gate()
            except Exception:
                pass
        if l2_dispatcher is not None:
            l2_dispatcher.close()
        # ── Graceful shutdown ──────────────────────────────────────────────────
        # Stop the watcher FIRST so it cannot fire node.stop() after we already stop.
        stop_watcher.stop()
        # Remove stop-file if still present (graceful exit — task 3.4 / spec lifecycle).
        try:
            if os.path.exists(_stop_file):
                os.remove(_stop_file)
                log.info("Stop-file removed on graceful exit.")
        except Exception as _exc:
            log.warning("Could not remove stop-file on exit: %s", _exc)

        # Stop the flatten watcher and remove any leftover flatten-file (it never
        # shuts the node down, so nothing to skip/deduplicate here — just stop
        # polling and clean up).
        flatten_watcher.stop()
        try:
            if os.path.exists(_flatten_file):
                os.remove(_flatten_file)
                log.info("Flatten-file removed on graceful exit.")
        except Exception as _exc:
            log.warning("Could not remove flatten-file on exit: %s", _exc)

        # Stop the G3/G5 stale-position watchdog (does not touch positions itself).
        stale_position_watchdog.stop()

        # Stop the L2 feed liveness watchdog FIRST — it must never attempt an
        # automatic restart while we are already tearing l2_feed down below
        # (its `should_stop_fn` also gates on `_shutdown_requested`, already
        # set by this point via the stop-file watcher/signal handler, but
        # stopping the poll loop outright removes the race window entirely).
        if l2_feed_watchdog is not None:
            l2_feed_watchdog.stop()

        if heartbeat is not None:
            heartbeat.stop()
        if oi_poller is not None:
            oi_poller.stop()
        if l2_feed is not None:
            l2_feed.stop()
            l2_feed.join(timeout=2.0)
            if l2_feed.is_alive():
                # JD round2 fix W3: reduce (Python threads cannot be force-
                # killed, so this can never fully ELIMINATE) the TOCTOU
                # window in which a row could still be enqueued into
                # `l2_recorder` after its `_writer_loop` evaluated its own
                # exit condition. Give the feed thread one more, longer,
                # LOUDLY-logged wait before closing the recorder.
                # `LiveL2Recorder.close()` itself also now drains `_queue`
                # (not just `_buffer`) as a second, independent safety net
                # for whatever slips through this window regardless.
                log.warning(
                    "LiveL2FeedThread did not stop within 2.0s — waiting up "
                    "to 10.0s more before closing LiveL2Recorder."
                )
                l2_feed.join(timeout=10.0)
                if l2_feed.is_alive():
                    log.error(
                        "LiveL2FeedThread still alive after extended shutdown "
                        "wait — closing LiveL2Recorder anyway (best-effort; "
                        "some very last in-flight rows may still race)."
                    )
        # ADR-005 (SDD-3): on graceful shutdown, on_stop() closes any open native
        # position via close_all_positions() before the node disposes, which updates
        # _native_current_equity via on_position_closed(). State is therefore persisted
        # AFTER node.stop() so the post-close equity and flat position are captured.
        # Stale-while-open=HOLD still holds: only this graceful shutdown path triggers
        # on_stop(); no freshness-degradation or disconnect path force-closes positions.
        #
        # If the stop-file watcher already triggered node.stop() (it scheduled it on
        # the loop thread, which is what unblocked node.run()), do NOT call it again —
        # a second node.stop() would re-run kernel.stop_async() → on_stop() twice.
        # Likewise, if SIGINT/SIGTERM already scheduled node.stop() via
        # _build_signal_handler (which set _shutdown_requested before scheduling),
        # skip the duplicate.  The _shutdown_requested Event covers BOTH paths,
        # whereas stop_watcher.fired only covers the watcher.
        if not _shutdown_requested.is_set():
            try:
                node.stop()
            except Exception:
                pass
        else:
            log.info("node.stop() already triggered by shutdown signal; skipping duplicate.")

        # T17/S6: wait a bounded time for the on_stop close fills, then book them
        # from the cache before the final state/snapshot; if they do not arrive
        # the final snapshot says the result is incomplete instead of a wrong PnL.
        shutdown_incomplete_reason = _wait_for_shutdown_close_booking(strategy_inst, log)
        if shutdown_incomplete_reason:
            try:
                publisher._shutdown_incomplete_reason = shutdown_incomplete_reason
            except Exception:
                pass

        # Only now, with the close booked, may a slow disk make us wait (T37).
        if _daily_loss_ledger is not None:
            _daily_loss_ledger.close(clean=not _shutdown_result_incomplete_reason(
                strategy_inst, shutdown_incomplete_reason,
            ))
        if l2_recorder is not None:
            try:
                l2_recorder.close()
            except Exception as _l2_rec_exc:
                log.warning("LiveL2Recorder close error on shutdown: %s", _l2_rec_exc)
        publisher.stop()
        publisher.join(timeout=2.0)
        if loop_lag_monitor is not None:
            loop_lag_monitor.stop()

        # Save paper state AFTER node.stop() (on_stop has fired, updating equity)
        # but BEFORE node.dispose() — on Windows, node.dispose() can hang (asyncio
        # event-loop bug, commit d6c4056), which would prevent _save_state() from
        # running if placed after dispose.  ADR-004 (SDD-3): on_stop() may call
        # close_all_positions() (native path) or force_close_all() (compat path),
        # updating _native_current_equity / _sim.capital before we read them.
        try:
            if getattr(strategy_inst, "_sim", None) is None:
                # nautilus_trade_fill path: read from native ledger
                final_capital = float(
                    getattr(strategy_inst, "_native_current_equity", initial_capital)
                )
            else:
                # compat path: read from TradeSimulator
                final_capital = strategy_inst._sim.capital

            pos = getattr(strategy_inst, "_current_position", None)
            pending_exit = getattr(strategy_inst, "_pending_native_exit", None)

            # G7 (JD RONDA 2 re-audit): `on_stop()` may have deliberately
            # SKIPPED re-submitting a force-close when a condition exit
            # (max_hold/trailing/context_invalidation) was already in flight
            # at shutdown time — see `on_stop`'s "preserving existing pending
            # native exit" branch, which logs a warning and leaves the exit's
            # confirmation to arrive later via `on_position_closed`. Whether
            # `on_stop` submitted its own end-of-data close or preserved an
            # existing one, `pending_exit is not None` here means the exit is
            # genuinely UNCONFIRMED at this point in shutdown — attempt ONE
            # more bounded, best-effort re-assertion of `close_all_positions()`
            # before persisting state, rather than trusting the earlier
            # attempt blindly. This never blocks: `close_all_positions()` only
            # SUBMITS the close, it does not wait for the venue fill.
            if (
                pending_exit is not None
                and getattr(strategy_inst, "_instrument_id", None) is not None
                and not getattr(strategy_inst, "_live_foreign_position_untouched", lambda: False)()
            ):
                log.warning(
                    "[shutdown] pending native exit still unconfirmed at "
                    "shutdown (reason=%s) — re-asserting close_all_positions "
                    "before persisting state.",
                    pending_exit.get("reason"),
                )
                try:
                    strategy_inst.close_all_positions(strategy_inst._instrument_id)
                except Exception as _close_exc:
                    log.warning(
                        "[shutdown] final defensive close_all_positions "
                        "failed: %s: %s — state will still be persisted "
                        "honestly as non-flat below.",
                        type(_close_exc).__name__, _close_exc,
                    )
                # Re-read: the close above may (rarely) resolve synchronously
                # depending on the execution client, or an already-queued
                # on_position_closed callback may have landed by now.
                pos = getattr(strategy_inst, "_current_position", None)
                pending_exit = getattr(strategy_inst, "_pending_native_exit", None)

            if pos is not None:
                position_data = _serialize_open_position(pos)
            elif pending_exit is not None:
                # G7: an exit is still pending/unconfirmed even though
                # `_current_position` has ALREADY been cleared by some other
                # path (a genuinely anomalous race, e.g. a compensating-close
                # retry) — persisting `None` here would be a FALSE "flat" and
                # let a restart arm fresh over a possibly-still-open venue
                # position. Persist an honest, minimal NON-FLAT marker instead.
                # Every reconcile_* consumer (`_reconcile_paper_state`,
                # `_reconcile_real_state`, `_reconcile_testnet_state`) only
                # checks `persisted_position is not None` before applying its
                # safe policy (flat-restart / refuse-to-arm) — it never
                # requires the full `_serialize_open_position` schema, so this
                # reduced payload is sufficient to trip that safe path.
                position_data = {
                    "unconfirmed_exit": True,
                    "exit_reason": pending_exit.get("reason"),
                    "intended_price": pending_exit.get("intended_price"),
                    "intended_time_ms": pending_exit.get("intended_time"),
                }
                log.critical(
                    "[shutdown] Persisting NON-FLAT state: an exit was still "
                    "pending/unconfirmed at shutdown even though "
                    "_current_position was already clear (reason=%s). Manual "
                    "verification against the venue is required before the "
                    "next arm — see docs NEEDS-LIVE-EVIDENCE note.",
                    pending_exit.get("reason"),
                )
            elif shutdown_incomplete_reason:
                # Nothing tracked, but the account is not proved flat (an entry
                # filled after on_stop): never persist a false flat.
                position_data = {
                    "unconfirmed_exit": True,
                    "exit_reason": "shutdown_incomplete",
                    "intended_price": None,
                    "intended_time_ms": None,
                }
            else:
                position_data = None
        except Exception:
            final_capital = initial_capital
            position_data = None

        _shutdown_foreign = getattr(
            strategy_inst, "_shutdown_foreign_position", None,
        )
        if _shutdown_foreign is None:
            getter = getattr(strategy_inst, "_shutdown_leave_foreign_position", None)
            if callable(getter):
                try:
                    _shutdown_foreign = getter()
                except Exception:
                    _shutdown_foreign = None
        _shutdown_truth = None
        _truth_summary = getattr(strategy_inst, "_shutdown_truth_summary", None)
        if callable(_truth_summary):
            try:
                _shutdown_truth = _truth_summary()
            except Exception:
                _shutdown_truth = None
        _protective_stop_kept = bool(
            isinstance(_shutdown_truth, dict)
            and _shutdown_truth.get("protective_stop_kept") is True
        )
        _unresolved = []
        _records = getattr(strategy_inst, "_shutdown_unresolved_entry_records", None)
        if callable(_records):
            try:
                _unresolved = _records()
            except Exception as _unresolved_exc:
                log.critical(
                    "Unresolved entries not saved for the next start: %s",
                    _unresolved_exc,
                )
        globals()["_SHUTDOWN_SAVE_EXTRA"] = {
            "unresolved_entries": _unresolved,
            "result_incomplete_reason": (
                shutdown_incomplete_reason
                or getattr(strategy_inst, "_native_result_incomplete_reason", None)
            ),
            "pending_exit": getattr(strategy_inst, "_pending_native_exit", None),
            "foreign_position": _shutdown_foreign,
            "protective_stop_kept": _protective_stop_kept,
            "shutdown_truth": _shutdown_truth,
        }
        try:
            _save_state(_state_file, args.strategy, final_capital, position_data)
        finally:
            globals().pop("_SHUTDOWN_SAVE_EXTRA", None)

        # Persist the FULL final snapshot (status='offline', includes the final
        # force-closed trade appended by on_stop) so /sessions/{id}/state serves
        # this stopped session's trade_history to the Backtest-vs-Paper comparator.
        publisher.write_final_snapshot()

        # Flush LiveTradeRecorder before dispose — ensures in-memory buffer is written
        # to parquet even on SIGINT paths where on_stop() may not have been called yet.
        # on_stop() also calls flush(), so double-flush is safe (idempotent).
        try:
            recorder.flush()
        except Exception as _rec_exc:
            log.warning("LiveTradeRecorder flush error on shutdown: %s", _rec_exc)

        # Flush LiveFillRecorder before dispose — same rationale as above;
        # on_stop() also flushes, so double-flush is safe (idempotent).
        try:
            fill_recorder.flush()
        except Exception as _fill_rec_exc:
            log.warning("LiveFillRecorder flush error on shutdown: %s", _fill_rec_exc)

        # Dispose AFTER save — on Windows node.dispose() can hang (asyncio event-loop
        # bug, commit d6c4056).  State is already persisted above; a hang here cannot
        # prevent the save from completing.
        try:
            node.dispose()
        except Exception:
            pass

        # Trade count: native path uses native_trade_history, compat uses _sim
        _trade_count = (
            len(strategy_inst.native_trade_history)
            if getattr(strategy_inst, "_sim", None) is None
            else len(strategy_inst._sim.trade_history)
        )
        log.info(
            "Shutdown complete — final capital=%.2f | trades=%d | signals=%d",
            final_capital,
            _trade_count,
            len(strategy_inst.signals),
        )
        queued_logging.close()
    if _warm_restore_failed.is_set():
        sys.exit(3)


# ── Actor factory (no TestClock) ───────────────────────────────────────────────

def _configure_live_commission_fees(strategy: Any, live_config: Any) -> None:
    """Forward configured live fallback rates without changing BacktestConfig."""
    strategy._config.live_maker_fee = live_config.paper_maker_fee_rate
    strategy._config.live_taker_fee = live_config.paper_fee_rate


def _build_actors_and_strategy(
    registry: Any,
    data_dir: Path,
    instrument_id: Any,
    now_ms: int,
    strategies_dir: str,
    sim_config: Any,
    verbose: bool = False,
    execution_mode: str = "nautilus_trade_fill",
    live_mode: bool = True,
    force_layering_actor: bool = False,
    preloaded_strategies: Any = None,
    live_config: Any = None,
) -> tuple:
    """Thin wrapper: delegate actor/strategy construction to the canonical builder.

    Signature preserved (ADR-1) for the TradingNode call site. Maps live-specific
    parameter names to the canonical builder's parameter names:
      - now_ms         → replay_start_ms  (current wall-clock ms at TradingNode start)
      - sim_config     → backtest_config  (BacktestConfig compat shim; execution_mode
                                           is NOT read from it for live — see below)

    Passes live_mode=True and actor_plan=None (live path always builds all 19 actors;
    no dep-plan pruning). execution_mode is forwarded explicitly from live_config
    (the only object that carries the CLI --execution-mode override) — the sim_config
    BacktestConfig does NOT receive that override, so reading from it would silently
    use the wrong fill path when a non-default mode is requested via CLI.

    The ONE intentional live/backtest difference (OITrackerActor date_from_ms=0 for
    maximum OI history warmup vs replay_start_ms for backtest) is handled by
    live_mode inside build_raw_actors_and_strategy().

    `force_layering_actor` (Phase 6, raw-L2 depth feed pilot): forwarded verbatim
    to `build_raw_actors_and_strategy` — the ONLY way live can pull in
    `LayeringActor` without providing an `actor_plan` (which would break the
    "always build all canonical actors" invariant this wrapper's docstring
    documents). Computed by the caller via `_layering_actor_needed()` before
    this wrapper is invoked. Default False preserves prior behavior exactly.
    """
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy

    actors, strategy = build_raw_actors_and_strategy(
        registry=registry,
        data_dir=data_dir,
        instrument_id=instrument_id,
        replay_start_ms=now_ms,       # live: current wall-clock ms maps to replay_start_ms
        strategies_dir=strategies_dir,
        backtest_config=sim_config,
        live_mode=live_mode,          # always True for paper/live; controls OITracker warmup
        verbose=verbose,
        actor_plan=None,              # live always builds all 19 actors; no dep-plan pruning
        execution_mode=execution_mode,  # from live_config.execution_mode (CLI or default)
        force_layering_actor=force_layering_actor,
        preloaded_strategies=preloaded_strategies,
    )
    if live_config is not None:
        _configure_live_commission_fees(strategy, live_config)
    return actors, strategy


# ── Signal handler factory (testable, module-level) ────────────────────────────

def _build_signal_handler(
    node: Any,
    shutdown_requested: threading.Event,
    log: logging.Logger,
):
    """Build a SIGINT/SIGTERM handler that schedules graceful stop once.

    Returns a callable suitable for signal.signal() that:
    - Early-returns if shutdown_requested is already set (double-stop guard).
    - Otherwise sets shutdown_requested and schedules node.stop() on the
      kernel event loop via call_soon_threadsafe so the event loop wakes and
      node.run() unblocks (matching _StopFileWatcherThread behaviour).

    The guard is essential: without it, concurrent SIGINT + stop-file watcher
    detection or a second Ctrl+C would schedule node.stop() twice, triggering
    a double on_stop() → double position close / corrupted state.
    """
    def handler(signum: int, frame: Any) -> None:
        if shutdown_requested.is_set():
            # Second Ctrl+C: never stop the node twice; only skip the bounded
            # shutdown wait so the honest state is persisted at once.
            _SHUTDOWN_FORCE.set()
            log.warning(
                "Second shutdown signal (%s) — skipping the bounded close wait.",
                signum,
            )
            return
        shutdown_requested.set()
        log.info("Shutdown signal received (%s) — stopping TradingNode...", signum)
        node.kernel.loop.call_soon_threadsafe(node.stop)

    return handler


if __name__ == "__main__":
    main()
