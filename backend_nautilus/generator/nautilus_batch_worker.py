"""Nautilus batch worker for generator SCREENING runs (SDD WU 3.6, Phase 2).

Subprocess entrypoint — runs under .venv-nautilus, physically isolated from the
main FastAPI process.  Reads a pending generator run from the SQLite DB, evaluates
all generated strategies via the Nautilus-native cache, writes FitnessResult rows
tagged result_class (usually 'SCREENING', but 'UNRELIABLE'/'INVALID' survive into
the DB unchanged — JD-A-005 — so a ranking consumer can exclude them), and exits.

Invocation (from generator_routes.py):
    {NAUTILUS_VENV_PATH} -m backend_nautilus.generator.nautilus_batch_worker \\
        <run_id> --db-path PATH [--launch-nonce NONCE] [--cache-dir PATH]

FIDELITY GUARANTEE
    Missing or stale cache → error marked in DB with 'NAUTILUS_CACHE_MISSING:' prefix,
    exit code 1.  NEVER falls back to the legacy engine.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time

import yaml
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Ensure project root (repo root) is in sys.path so that backend.* packages
# are importable.  __file__ is .../backend_nautilus/generator/nautilus_batch_worker.py
_PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("generator.nautilus_batch_worker")


# ─── SQLite helpers (synchronous — aiosqlite not in .venv-nautilus) ───────────


def _open_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.row_factory = sqlite3.Row
    return conn


from backend.generator.storage import (
    BATCH_LAUNCH_LEASE_SECONDS,
    batch_heartbeat_now as _heartbeat_now,
    process_creation_time as _process_creation_time,
)


class _BatchHeartbeat:
    """Independent connection and thread; never participates in evaluation."""
    def __init__(self, db_path: str, run_id: str) -> None:
        self.db_path, self.run_id = db_path, run_id
        self.event = threading.Event()
        self.thread = None

    def start_identity(self) -> None:
        pid = os.getpid()
        created = _process_creation_time(pid)
        with sqlite3.connect(self.db_path, timeout=10) as conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = conn.execute('SELECT worker_pid, worker_created FROM generator_runs WHERE run_id=?', (self.run_id,)).fetchone()
            if previous and previous[0] is not None and previous != (pid, created):
                logger.warning('Batch identity disagreement for %s: launcher=%s/%s worker=%s/%s', self.run_id, *previous, pid, created)
            conn.execute('UPDATE generator_runs SET worker_pid=?, worker_created=?, worker_heartbeat_at=? WHERE run_id=?',
                         (pid, created, _heartbeat_now(), self.run_id))

    def beat(self) -> None:
        with sqlite3.connect(self.db_path, timeout=10) as conn:
            conn.execute('UPDATE generator_runs SET worker_heartbeat_at=? WHERE run_id=?',
                         (_heartbeat_now(), self.run_id))

    def _loop(self) -> None:
        while not self.event.wait(10):
            try:
                self.beat()
            except sqlite3.Error:
                logger.exception('Batch heartbeat failed for %s', self.run_id)

    def start(self) -> None:
        try:
            self.start_identity()
        except sqlite3.Error:
            logger.exception('Batch identity write failed for %s', self.run_id)
        self.thread = threading.Thread(target=self._loop, name='batch-heartbeat', daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.event.set()
        if self.thread is not None:
            self.thread.join()


def _fetch_run_row(conn: sqlite3.Connection, run_id: str) -> dict | None:
    cur = conn.execute(
        "SELECT * FROM generator_runs WHERE run_id = ?", (run_id,)
    )
    row = cur.fetchone()
    return dict(row) if row else None


def _mark_run_in_progress(conn: sqlite3.Connection, run_id: str) -> None:
    now = datetime.now(timezone.utc).isoformat()  # wall-clock-ok: DB run-status timestamp, not a decision/indicator value
    conn.execute(
        "UPDATE generator_runs SET status = 'in_progress', updated_at = ? WHERE run_id = ?",
        (now, run_id),
    )
    conn.commit()


def _mark_run_failed(conn: sqlite3.Connection, run_id: str, error_msg: str) -> None:
    now = datetime.now(timezone.utc).isoformat()  # wall-clock-ok: DB run-status timestamp, not a decision/indicator value
    try:
        conn.execute(
            """
            UPDATE generator_runs
               SET status = 'error',
                   error_message = ?,
                   completed_at = ?,
                   updated_at = ?
             WHERE run_id = ?
            """,
            (error_msg[:2000], now, now, run_id),
        )
        conn.commit()
    except Exception as exc:
        logger.error("Failed to mark run %s as failed: %s", run_id, exc)


def _save_results(
    conn: sqlite3.Connection,
    run_id: str,
    fitness_results: list,
    elapsed_seconds: float,
    llm_capture: dict | None = None,
) -> None:
    now = datetime.now(timezone.utc).isoformat()  # wall-clock-ok: DB run-status timestamp, not a decision/indicator value
    total_passed = sum(1 for r in fitness_results if r.passes_filters)
    total_failed = len(fitness_results) - total_passed

    for r in fitness_results:
        fitness_d = r.to_dict()
        capture = (llm_capture or {}).get(r.strategy_name)
        if capture is not None:
            fitness_d["_llm_evidence_v1"] = capture["evidence"]
        rejection_evidence = getattr(r, "min_notional_rejections", None)
        if rejection_evidence is not None:
            fitness_d["min_notional_rejections"] = rejection_evidence
        screening_evidence = getattr(r, "screening_evidence", None)
        signals_only = (screening_evidence or {}).get("execution_ignored") == "maker"
        if screening_evidence is not None:
            fitness_d["screening_evidence"] = screening_evidence
            if signals_only:
                # Persist missing financial observations as NULL, not as measured zeroes.
                for key in (
                    "net_profit", "profit_factor", "win_rate", "max_drawdown_pct",
                    "total_trades", "ret_dd_ratio", "stagnation_pct", "stability",
                    "sharpe", "sortino", "avg_duration_minutes", "payout_ratio",
                    "max_consecutive_losses", "avg_trade_pnl",
                ):
                    fitness_d[key] = None
        # Direction must reflect the strategy YAML. The synthetic skipped-strategy
        # FitnessResult (and the screening eval path) leave r.direction empty;
        # derive it from the YAML so SHORT strategies are NOT silently stored —
        # and aggregated — as LONG in generator_strategies.
        _direction = (getattr(r, "direction", "") or "").strip().upper()
        if not _direction:
            try:
                _yd = yaml.safe_load(getattr(r, "yaml_content", "") or "") or {}
                _direction = str(_yd.get("direction", "")).strip().upper()
            except Exception:
                _direction = ""
        conn.execute(
            """
            INSERT INTO generator_strategies (
                run_id, strategy_name, direction, yaml_content,
                fitness_score, profit_factor, win_rate, max_drawdown_pct,
                total_trades, net_profit, ret_dd_ratio, stagnation_pct,
                stability, sharpe, avg_duration_minutes, payout_ratio,
                max_consecutive_losses, passes_filters, filter_failures,
                fitness_json, equity_curve_json, created_at, result_class
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                r.strategy_name,
                _direction,
                getattr(r, "yaml_content", ""),
                r.fitness_score,
                None if signals_only else r.profit_factor,
                None if signals_only else r.win_rate,
                None if signals_only else r.max_drawdown_pct,
                None if signals_only else r.total_trades,
                None if signals_only else r.net_profit,
                None if signals_only else r.ret_dd_ratio,
                None if signals_only else r.stagnation_pct,
                None if signals_only else r.stability,
                None if signals_only else r.sharpe,
                None if signals_only else r.avg_duration_minutes,
                None if signals_only else r.payout_ratio,
                None if signals_only else r.max_consecutive_losses,
                1 if r.passes_filters else 0,
                json.dumps(r.filter_failures),
                json.dumps(fitness_d, default=str),
                json.dumps(capture["equity_curve"] if capture is not None else r.equity_curve),
                now,
                r.result_class,  # usually "SCREENING", but UNRELIABLE/INVALID
                                  # survive into the DB unchanged (JD-A-005 —
                                  # see the comment above cache_result_class
                                  # assignment further down in this file)
            ),
        )

    conn.execute(
        """
        UPDATE generator_runs
           SET status = 'completed',
               total_tested = ?,
               total_passed = ?,
               total_failed = ?,
               elapsed_seconds = ?,
               completed_at = ?,
               updated_at = ?
         WHERE run_id = ?
        """,
        (
            len(fitness_results),
            total_passed,
            total_failed,
            elapsed_seconds,
            now,
            now,
            run_id,
        ),
    )
    conn.commit()


# ─── Metric adapter ───────────────────────────────────────────────────────────


def _adapt_metrics(metrics: dict) -> dict:
    """Ensure avg_duration_seconds is present.

    BacktestMetrics already returns avg_duration_seconds, but if a future
    refactor renames the key to avg_duration we remap it here at the boundary
    rather than changing the shared FitnessEvaluator (ADR-6).
    """
    if "avg_duration_seconds" not in metrics and "avg_duration" in metrics:
        metrics = dict(metrics)
        metrics["avg_duration_seconds"] = metrics["avg_duration"]
    return metrics


def _build_screening_evidence(metrics: dict) -> dict:
    """Translate cache facts into the authoritative SCREENING evidence."""
    from backend.generator.screening_priority import build_screening_evidence

    cache_stats = metrics.get("cache_stats") or {}
    requested = list(cache_stats.get("requested_dates") or [])
    validated = list(cache_stats.get("validated_dates") or [])
    safe_metrics = dict(metrics)
    safe_metrics["coverage_observed"] = len(validated)
    safe_metrics["coverage_expected"] = len(requested)
    safe_metrics["entry_signal_count"] = int(metrics.get("entry_signal_count") or 0)
    return build_screening_evidence(
        safe_metrics, semantic_valid=True, indicators_supported=True
    )


def _build_activity_gate(config: dict, metrics: dict) -> dict | None:
    """Evaluate the window-relative activity gate for one Cribado result.

    Returns ``None`` when the run did not opt in (``screening_gates.enabled``),
    which keeps MANUAL and any pre-existing persisted config on the previous
    behavior. Only non-financial facts are read: the entry-signal count, the
    entry timestamps and the run window. A gate that cannot be evaluated is
    reported as rejected (fail-closed), never as satisfied.
    """
    gates = config.get("screening_gates")
    if not isinstance(gates, dict) or gates.get("enabled") is not True:
        return None
    from dataclasses import asdict

    from backend.generator.screening_gates import (
        ScreeningGateConfig,
        evaluate_screening,
    )

    try:
        defaults = ScreeningGateConfig()

        def strict_int(value) -> int:
            # Never truncate: 5.9 read as 5 would let a sub-threshold strategy pass.
            if isinstance(value, bool) or int(value) != value:
                raise ValueError(f"screening gate expects an integer, got {value!r}")
            return int(value)

        def num(key: str, default, cast):
            value = gates.get(key)
            return cast(value) if value is not None else default

        gate_config = ScreeningGateConfig(
            min_trades_floor=num("min_trades_floor", defaults.min_trades_floor, strict_int),
            min_trades_per_day=num("min_trades_per_day", defaults.min_trades_per_day, float),
            max_trades_per_day=num("max_trades_per_day", defaults.max_trades_per_day, float),
            min_active_bucket_pct=num(
                "min_active_bucket_pct", defaults.min_active_bucket_pct, float
            ),
            min_trades_override=num("min_trades", None, strict_int),
        )
        ledger = metrics.get("entry_signal_observations") or {}
        observations = ledger.get("observations")
        timestamps = None
        if isinstance(observations, list):
            timestamps = [
                datetime.fromtimestamp(int(item["timestamp_ms"]) / 1000, tz=timezone.utc)
                for item in observations
            ]
        verdict = evaluate_screening(
            trade_count=max(0, int(metrics.get("entry_signal_count") or 0)),
            entry_timestamps=timestamps,
            profit_factor=0.0,
            max_drawdown_pct=0.0,
            window_start=date.fromisoformat(str(config["date_from"])),
            window_end=date.fromisoformat(str(config["date_to"])),
            config=gate_config,
        )
        return asdict(verdict)
    except Exception as exc:  # noqa: BLE001 - fail closed with an auditable reason
        logger.error("NautilusBatchWorker: activity gate could not be evaluated: %s", exc)
        return {
            "verdict": "rejected",
            "failed_tier": "activity",
            "rule": "gate_unavailable",
            "observed": None,
            "required": None,
            "window_days": None,
            "low_sample": False,
            "coverage_unavailable": True,
        }


def _build_financial_prefilter(config: dict, result) -> dict | None:
    """Capture the operator's financial filter verdict as a Cribado pre-filter.

    Must be called right after ``FitnessEvaluator.evaluate`` and before the
    integrity/authority steps rewrite ``passes_filters``. Opt-in per run
    (``screening_gates.enabled`` and ``screening_gates.financial_prefilter``);
    otherwise returns ``None`` and the financial failures stay diagnostic.

    The verdict is built on Cribado metrics, which are APPROXIMATE (exits at
    the 5m bar close). It only decides which candidates earn a full Replay
    Nautilus; it never approves, validates or ranks a strategy.
    """
    gates = config.get("screening_gates")
    if (
        not isinstance(gates, dict)
        or gates.get("enabled") is not True
        or gates.get("financial_prefilter") is not True
    ):
        return None
    # Comparisons against NaN are all False, so the evaluator reports "no
    # failure" for a NaN metric. Non-finite evidence must not earn a Replay
    # (+inf profit factor, i.e. no losing trades, is legitimate).
    non_finite = [
        f"non_finite_metric:{name}"
        for name in ("profit_factor", "max_drawdown_pct", "win_rate", "avg_trade_pnl")
        if isinstance(getattr(result, name, None), float) and math.isnan(getattr(result, name))
    ]
    if non_finite:
        return {"verdict": "rejected", "approximate": True, "failures": non_finite}
    passed = getattr(result, "passes_filters", False) is True
    failures = list(getattr(result, "filter_failures", None) or [])
    floor = gates.get("prefilter_min_pf")
    if floor is not None:
        pf = getattr(result, "profit_factor", None)
        if (isinstance(floor, bool) or not isinstance(floor, (int, float))
                or not math.isfinite(floor) or not 0 < floor <= 1
                or isinstance(pf, bool) or not isinstance(pf, (int, float))
                or math.isnan(pf)):
            return {"verdict": "rejected", "approximate": True,
                    "failures": ["invalid_prefilter_min_pf_or_profit_factor"]}
        # Only the evaluator's PF comparison is replaced; retain every other
        # filter failure and never rescue an unexplained evaluator rejection.
        unexplained_rejection = not passed and not failures
        number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
        failures = [failure for failure in failures
                    if not re.fullmatch(rf"PF {number} < {number}", failure)]
        if pf < floor:
            failures.append(f"PF {pf:.2f} < {floor}")
        passed = not failures and not unexplained_rejection
    return {
        "verdict": "candidate" if passed else "rejected",
        "approximate": True,
        "failures": [] if passed else failures,
    }


def _apply_screening_authority(
    result,
    metrics: dict,
    activity_gate: dict | None = None,
    financial_prefilter: dict | None = None,
) -> None:
    evidence = _build_screening_evidence(metrics)
    if activity_gate is not None:
        evidence["activity_gate"] = activity_gate
        if activity_gate.get("verdict") != "candidate":
            evidence["eligible"] = False
    if financial_prefilter is not None:
        evidence["financial_prefilter"] = financial_prefilter
        if financial_prefilter.get("verdict") != "candidate":
            evidence["eligible"] = False
            failures = list(result.filter_failures or [])
            marker = "screening_financial_prefilter(approximate)"
            if marker not in failures:
                failures.append(marker)
            result.filter_failures = failures
    result.screening_evidence = evidence
    result.passes_filters = evidence["eligible"]
    result.fitness_score = 0.0
    if activity_gate is not None and activity_gate.get("verdict") != "candidate":
        failures = list(result.filter_failures or [])
        failures.append(
            "screening_activity_{rule}(observed={observed},required={required},"
            "window_days={window_days})".format(**activity_gate)
        )
        result.filter_failures = failures
    if not evidence["eligible"]:
        failures = list(result.filter_failures or [])
        for key in (
            "semantic_valid",
            "indicators_supported",
            "eval_clean",
            "coverage_ppm",
            "entry_signal_count",
        ):
            value = evidence[key]
            if value is False or value == 0:
                reason = f"screening_{key}"
                if reason not in failures:
                    failures.append(reason)
        result.filter_failures = failures


def _build_fitness_filters(config: dict):
    """Build FitnessFilters from the run config, mirroring the legacy engine
    (engine.py:218-228). Reads the operator's configured thresholds the route
    forwards into config_json; each field falls back to the FitnessFilters default
    when absent OR null (so the Cribado screening applies the SAME filters as legacy,
    instead of silently using defaults — JD R5).
    """
    from backend.generator.fitness import FitnessFilters

    f = FitnessFilters()

    def num(key: str, default, cast):
        v = config.get(key)
        return cast(v) if v is not None else default

    return FitnessFilters(
        min_profit_factor=num("min_profit_factor", f.min_profit_factor, float),
        max_drawdown_pct=num("max_drawdown_pct", f.max_drawdown_pct, float),
        min_trades=num("min_trades", f.min_trades, int),
        min_win_rate=num("min_win_rate", f.min_win_rate, float),
        max_consecutive_losses=num("max_consecutive_losses", f.max_consecutive_losses, int),
        min_avg_trade_pnl=num("min_avg_trade_pnl", f.min_avg_trade_pnl, float),
        min_avg_trade_pnl_enabled=config.get("min_avg_trade_pnl_enabled") is not False,
        max_stagnation_pct=num("max_stagnation_pct", f.max_stagnation_pct, float),
        min_payout_ratio=num("min_payout_ratio", f.min_payout_ratio, float),
    )


def _apply_eval_integrity(result, metrics: dict) -> None:
    """Demote a result whose cache eval was not clean, OR whose result_class
    is UNRELIABLE/INVALID, in place.

    When _feed_snapshot recorded evaluation errors or dropped registry writes
    (eval_clean=False), the metrics are PARTIAL. Such a result must not pass
    filters NOR be ranked: results are ordered ORDER BY fitness_score DESC in
    storage, so leaving the score intact would surface a crashed eval at the top.
    The failure reason is appended to filter_failures (→ fitness_json, auditable).

    JD-B-002: eval_clean=False alone is NOT a sufficient demotion trigger — an
    INVALID result_class (contract/config abort AFTER trades were booked, e.g.
    an inactive-module exit_condition) can have eval_errors == 0 and thus
    eval_clean == True, while still carrying partial/dead metrics. Demotion
    must therefore ALSO trigger on result.result_class (or
    metrics["result_class"]) being "INVALID" or "UNRELIABLE", independently of
    eval_clean — both reasons can apply and are appended separately.
    result_class == "SCREENING" is never a demotion trigger BY ITSELF (only
    "INVALID"/"UNRELIABLE" are) — but a SCREENING result IS still demoted
    when eval_clean is False, via the first check above. Demotion is never
    skipped purely because result_class happens to be "SCREENING".
    """
    result_class = getattr(result, "result_class", None) or metrics.get("result_class")
    reasons: list[str] = []

    if metrics.get("eval_clean") is False:
        ev = int(metrics.get("eval_errors") or 0)
        dv = int(metrics.get("dropped_values") or 0)
        reasons.append(f"eval_not_clean(eval_errors={ev},dropped_values={dv})")

    if result_class == "INVALID":
        reasons.append("result_class_invalid")
    elif result_class == "UNRELIABLE":
        reasons.append("result_class_unreliable")

    if not reasons:
        return

    result.passes_filters = False
    result.fitness_score = 0.0
    existing = list(result.filter_failures or [])
    for reason in reasons:
        if reason not in existing:
            existing.append(reason)
    result.filter_failures = existing


def _count_period_days(date_from: str, date_to: str) -> int:
    try:
        d0 = date.fromisoformat(date_from)
        d1 = date.fromisoformat(date_to)
        return max(1, (d1 - d0).days + 1)
    except Exception:
        return 1


# ─── Candidate pre-flight validation (R4-001) ─────────────────────────────────


def _validate_candidate_config(yaml_str: str, name: str) -> str | None:
    """Structurally validate a generated candidate's YAML via the CANONICAL loader/validator.

    Returns None when the candidate is structurally valid, or a short reason string
    (WITHOUT the "INVALID_CONFIG:" prefix) when it is not. Valid maker YAML
    remains intact for fresh Replay; Cribado alone ignores its execution block.

    Mirrors exactly what strategy_loader._load_from_file does at runtime
    (parse_strategy_dict → validate_and_normalize_strategy), so a candidate rejected
    here is a candidate the Cribado batch evaluator's tolerant load_strategies would
    SILENTLY skip. Without this the candidate would vanish from batch_result and the
    DB entirely, leaving the operator unable to tell "structural config bug" from
    "no edge". Pure + side-effect free → unit-testable in isolation.
    """
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    from backend_nautilus.signals.strategy_validator import (
        StrategyValidationError,
        validate_and_normalize_strategy,
    )

    try:
        data = yaml.safe_load(yaml_str)
        if not data:
            return "empty or unparseable YAML"
        strat = parse_strategy_dict(data, source=name)
        if strat is None:
            return "empty or unparseable YAML"
        validate_and_normalize_strategy(strat, data, source=name)
        if not strat.enabled:
            # YAMLSignalStrategy salta una estrategia deshabilitada antes de
            # evaluarla: sin este rechazo quedaria puntuada como "cero senales",
            # indistinguible de una tesis que nunca dispara.
            return (
                "strategy is disabled (enabled: false); the engine would skip it "
                "and report zero signals"
            )
    except StrategyValidationError as exc:
        # Structural config error (base_pct<=0, bad operator, missing stop_loss, ...).
        return str(exc)
    except Exception as exc:
        # YAML syntax error, TypeError, or any other build-time failure.
        return str(exc)
    return None


def _make_skipped_fitness_result(name: str, yaml_str: str, reason: str, period_days: int):
    """Build a synthetic labeled SCREENING FitnessResult for a skipped candidate.

    Shared by the unsupported-indicator skip and the structural-validity skip so both
    produce an identically shaped, zeroed, non-passing row that is recorded in the DB
    with a clear ``filter_failures`` reason — never silently omitted.
    """
    from backend.generator.fitness import FitnessResult as _FitnessResult

    return _FitnessResult(
        strategy_name=name,
        net_profit=0.0,
        profit_factor=0.0,
        max_drawdown_pct=0.0,
        total_trades=0,
        win_rate=0.0,
        avg_trade_pnl=0.0,
        max_consecutive_losses=0,
        payout_ratio=0.0,
        sharpe=0.0,
        sortino=0.0,
        avg_duration_minutes=0.0,
        ret_dd_ratio=0.0,
        stagnation_pct=0.0,
        stability=0.0,
        fitness_score=0.0,
        passes_filters=False,
        filter_failures=[reason],
        backtest_mode="precise",
        period_days=period_days,
        direction="",
        yaml_content=yaml_str,
        result_class="SCREENING",
    )


# ─── Main entry ───────────────────────────────────────────────────────────────


def _run(run_id: str, db_path: str, cache_dir: str, launch_nonce: str | None = None) -> None:
    """Execute the batch worker (synchronous).

    Callable by tests directly (no subprocess) via:
        from backend_nautilus.generator.nautilus_batch_worker import _run
    """
    logger.info(
        "NautilusBatchWorker started — run_id=%s db=%s cache_dir=%s",
        run_id,
        db_path,
        cache_dir,
    )

    conn = _open_db(db_path)
    t0 = time.monotonic()  # wall-clock-ok: outer subprocess elapsed-time telemetry, not a decision/indicator value
    heartbeat = _BatchHeartbeat(db_path, run_id)
    claimed = False

    try:
        now = _heartbeat_now()
        cutoff = (datetime.fromisoformat(now) - timedelta(seconds=BATCH_LAUNCH_LEASE_SECONDS)).isoformat() if launch_nonce is not None else None
        cur = conn.execute("""UPDATE generator_runs SET status='in_progress', updated_at=?,
            worker_pid=?, worker_created=?, worker_heartbeat_at=?
            WHERE run_id=? AND launch_nonce IS ? AND status='pending'
              AND (launch_nonce IS NULL OR launch_started_at > ?)""",
            (now, os.getpid(), _process_creation_time(os.getpid()), now, run_id, launch_nonce, cutoff))
        conn.commit()
        if cur.rowcount != 1:
            logger.error('Batch launch reservation unavailable for %s', run_id)
            sys.exit(1)
        claimed = True
        heartbeat.start()
        # ── 1. Read run config ────────────────────────────────────────────────
        row = _fetch_run_row(conn, run_id)
        if row is None:
            logger.error("Run %s not found in DB. Aborting.", run_id)
            sys.exit(1)

        try:
            config = json.loads(row.get("config_json") or "{}")
        except Exception:
            config = {}

        date_from: str = config.get("date_from") or ""
        date_to: str = config.get("date_to") or ""
        initial_capital: float = float(config.get("initial_capital") or 500.0)
        leverage: int = int(config.get("leverage") or 5)
        fees_pct: float = float(config.get("fees_pct") or 0.055)
        slippage_pct: float = float(config.get("slippage_pct") or 0.01)
        imbalance_warmup_days: int = int(config.get("imbalance_warmup_days") or 0)
        generated_strategies: list[dict] = config.get("generated_strategies") or []

        # Cribado batch parallelism (Capa 3 / B3 PR4, docs/CRIBADO_BATCH_PARALLEL_DESIGN.md).
        # Config key wins over the env override; both default to None, which
        # lets batch_evaluate_parallel apply its own default
        # (min(8, cpu_count)) and its own serial-fallback threshold. workers=1
        # or a small N always take the byte-identical serial fast-path.
        _workers_raw = config.get("cribado_workers")
        if _workers_raw is None:
            _workers_raw = os.environ.get("CRIBADO_BATCH_WORKERS")
        cribado_workers: int | None = int(_workers_raw) if _workers_raw not in (None, "") else None

        if not date_from or not date_to:
            _mark_run_failed(conn, run_id, "missing date_from or date_to in config_json")
            sys.exit(1)

        if not generated_strategies:
            _mark_run_failed(
                conn, run_id, "NAUTILUS_CACHE_MISSING: no generated_strategies in config_json"
            )
            sys.exit(1)

        # B2: fail-closed on an explicitly-provided invalid initial_capital.
        # The API layer (backtest_routes.py) rejects its own `capital <= 0` field;
        # this applies the same fail-closed posture to the worker's own
        # `initial_capital` config field. The `or 500.0` default above only applies
        # to an ABSENT/None value; an explicit non-finite (NaN/Inf — json.loads
        # parses these by default, and `float("nan") <= 0` is False so they would
        # otherwise slip through) or a value <= 0 must not silently run at 500.
        _raw_capital = config.get("initial_capital")
        if _raw_capital is not None:
            _capital_val = float(_raw_capital)
            if not math.isfinite(_capital_val) or _capital_val <= 0:
                _mark_run_failed(
                    conn, run_id, "initial_capital must be a finite number > 0"
                )
                sys.exit(1)

        # ── Change 2c: Depth pre-flight gate — filter strategies with unsupported indicators ──
        # Strategies referencing depth (Tier 3) indicators are not computable by
        # Nautilus Cribado actors. They are skipped and recorded as SCREENING
        # failures with a clear reason so the batch continues for valid strategies.
        # liq_* indicators are un-gated — LiquidationActor feeds recorded forceOrder
        # events via a sim-time as-of cursor, so liq_* strategies pass through here.
        # NEVER silently produces empty/misleading signals. NEVER falls back to Legacy.
        from backend.generator.nautilus_indicator_gate import (
            find_unsupported_nautilus_indicators,
            build_unsupported_error_message,
        )

        valid_strategies: list[dict] = []
        skipped_fitness_results: list = []
        skipped_unsupported_count = 0
        skipped_invalid_count = 0
        period_days_for_skip = _count_period_days(date_from, date_to)

        for s in generated_strategies:
            # ── Gate A: unsupported (depth/Tier-3) indicators ─────────────────
            _unsupported = find_unsupported_nautilus_indicators(s.get("yaml", ""))
            if _unsupported:
                _reason = (
                    "NAUTILUS_UNSUPPORTED: depth indicators not published by "
                    f"Cribado actors — {', '.join(_unsupported)}"
                )
                logger.warning(
                    "NautilusBatchWorker: skipping strategy %s — unsupported indicators: %s",
                    s["name"], _unsupported,
                )
                skipped_fitness_results.append(
                    _make_skipped_fitness_result(
                        s["name"], s.get("yaml", ""), _reason, period_days_for_skip
                    )
                )
                skipped_unsupported_count += 1
                continue

            # ── Gate B (R4-001): structural config validity ───────────────────
            # A candidate can pass Gate A yet still be structurally invalid
            # (base_pct<=0, bad operator, missing stop_loss, ...). load_strategies
            # (tolerant default) would SILENTLY skip it → it vanishes from the DB and
            # the operator can't distinguish a config bug from "no edge". Label it
            # exactly like the unsupported path instead of dropping it.
            # Gate ordering is deterministic: Gate A (unsupported) `continue`s before
            # Gate B runs, so a candidate that is BOTH unsupported AND invalid is
            # labeled NAUTILUS_UNSUPPORTED (never double-counted / never both labels).
            _invalid_reason = _validate_candidate_config(s.get("yaml", ""), s["name"])
            if _invalid_reason is None:
                valid_strategies.append(s)
                continue
            _reason = f"INVALID_CONFIG: {_invalid_reason}"
            skipped_invalid_count += 1

            logger.warning("NautilusBatchWorker: skipping strategy %s — %s", s["name"], _reason)
            skipped_fitness_results.append(
                _make_skipped_fitness_result(
                    s["name"], s.get("yaml", ""), _reason, period_days_for_skip
                )
            )

        if skipped_fitness_results:
            logger.warning(
                "NautilusBatchWorker: %d/%d strategies skipped "
                "(%d unsupported indicators or execution, %d structurally-invalid config). "
                "Proceeding with %d valid strategies.",
                len(skipped_fitness_results),
                len(generated_strategies),
                skipped_unsupported_count,
                skipped_invalid_count,
                len(valid_strategies),
            )

        strategy_names = [s["name"] for s in valid_strategies]
        yaml_map = {s["name"]: s["yaml"] for s in valid_strategies}

        # ── 3. Import Nautilus evaluator (lazy — requires .venv-nautilus) ─────
        from backend_nautilus.backtest.nautilus_cache_parallel import (
            batch_evaluate_parallel,
        )
        from backend_nautilus.backtest.cache import CacheMissError, CacheStaleError

        # ── 4. Materialize YAMLs to tmpdir + evaluate (only valid strategies) ─
        with tempfile.TemporaryDirectory() as tmpdir:
            for s in valid_strategies:
                (Path(tmpdir) / f"{s['name']}.yaml").write_text(
                    s["yaml"], encoding="utf-8"
                )

            if strategy_names:
                try:
                    # batch_evaluate_parallel is bit-identical to the serial
                    # batch_evaluate_from_nautilus_cache for the same inputs
                    # (docs/CRIBADO_BATCH_PARALLEL_DESIGN.md, guarded by
                    # test_cribado_batch_parallel_equivalence.py). Its own
                    # serial-fallback threshold already bypasses the Pool
                    # entirely for small N.
                    batch_result = batch_evaluate_parallel(
                        strategy_names=strategy_names,
                        date_from=date_from,
                        date_to=date_to,
                        initial_capital=initial_capital,
                        leverage=leverage,
                        fees_pct=fees_pct,
                        slippage_pct=slippage_pct,
                        strategies_dir=tmpdir,
                        cache_dir=cache_dir,
                        execution_mode="compat_fixed_slippage",
                        imbalance_warmup_enabled=imbalance_warmup_days > 0,
                        imbalance_warmup_lookback_days=imbalance_warmup_days,
                        workers=cribado_workers,
                    )
                except (CacheMissError, CacheStaleError) as exc:
                    error_msg = f"NAUTILUS_CACHE_MISSING: {exc}"
                    logger.error(error_msg)
                    _mark_run_failed(conn, run_id, error_msg)
                    sys.exit(1)
            else:
                # All strategies were skipped (all unsupported); no valid ones to evaluate.
                batch_result = {}

        # tmpdir cleaned up; batch_result is in memory

        # ── 5. Evaluate fitness + tag SCREENING ───────────────────────────────
        from backend.generator.fitness import FitnessEvaluator

        # Honor the operator's configured fitness filters (forwarded by the route into
        # config_json). Without this the worker silently used FitnessFilters() defaults,
        # so the Cribado screening could pass/rank strategies the operator's filters
        # would reject. See _build_fitness_filters.
        evaluator = FitnessEvaluator(filters=_build_fitness_filters(config))
        period_days = _count_period_days(date_from, date_to)
        fitness_results = []
        llm_capture = {}
        capture_enabled = (
            config.get("llm_capture_evidence_v1") is True
            and re.fullmatch(r".+__iter[0-9]+", run_id) is not None
            and len(generated_strategies) == 1
            and len(batch_result) == 1
            and next(iter(batch_result), None) == generated_strategies[0].get("name")
        )

        for strat_name, (trades, metrics, strategy_obj) in batch_result.items():
            metrics = _adapt_metrics(metrics)
            signals_only = metrics.get("execution_ignored") == "maker"
            from backend.generator.screening_priority import canonical_yaml_sha256
            from backend_nautilus.signals.signal_observations import serialize_entry_signals

            signal_observations = serialize_entry_signals(
                strategy_obj,
                canonical_yaml_sha256(yaml_map.get(strat_name, "")),
            )
            metrics["entry_signal_observations"] = signal_observations
            metrics["entry_signal_count"] = signal_observations["count"]

            # Extract equity curve from strategy simulator (best-effort)
            equity_curve: list[dict] = []
            sim = getattr(strategy_obj, "_sim", None)
            if sim is not None:
                equity_curve = getattr(sim, "equity_curve", []) or []

            result = evaluator.evaluate(
                strategy_name=strat_name,
                metrics=metrics,
                equity_curve=equity_curve,
                trades=trades,
                backtest_mode="precise",
                period_days=period_days,
            )
            if capture_enabled and not signals_only:
                evidence = {"run_id": run_id, "strategy_name": strat_name,
                            "by_exit_reason": metrics.get("by_exit_reason")}
                try:
                    rows = [dict(t) if isinstance(t, dict) else t.to_dict() for t in trades]
                    rows = [row for row in rows if row.get("status") != "OPEN"]
                    if all(isinstance(row, dict) and all(
                        isinstance(row.get(key), (int, float))
                        and not isinstance(row.get(key), bool)
                        and math.isfinite(row[key])
                        for key in ("entry_fee", "exit_fee")
                    ) for row in rows):
                        evidence["trades"] = rows
                except (TypeError, AttributeError, ValueError, OverflowError):
                    logger.warning("LLM trade evidence unavailable for %s", strat_name)
                llm_capture[strat_name] = {"evidence": evidence, "equity_curve": equity_curve}
            # Inviolable: every Nautilus result is at most SCREENING (never
            # VALIDATED/promoted from Cribado PnL/WR). But do NOT clobber a
            # more severe classification the evaluator already assigned —
            # M3's UNRELIABLE (unclean eval: dropped registry writes or
            # _evaluate() errors) and L2's INVALID (contract/config error,
            # e.g. an inactive-module exit_condition) must survive into the
            # DB so a ranking consumer can exclude them; overwriting either
            # with a plain "SCREENING" here erased that signal before
            # persist (JD-A-005). _apply_eval_integrity below still demotes
            # UNRELIABLE results' filters/score regardless of this label.
            cache_result_class = metrics.get("result_class")
            result.result_class = (
                cache_result_class
                if cache_result_class in ("UNRELIABLE", "INVALID")
                else "SCREENING"
            )
            result.yaml_content = yaml_map.get(strat_name, "")
            # Operator's financial filters as an opt-in, approximate pre-filter:
            # captured here, before integrity/authority rewrite passes_filters.
            financial_prefilter = None
            if signals_only:
                result.filter_failures = []  # No financial filters were applied to this evidence.
            else:
                financial_prefilter = _build_financial_prefilter(config, result)

            # Enforce eval integrity (eval_clean=False → fail filters + zero score).
            _apply_eval_integrity(result, metrics)
            # Financial metrics remain diagnostics only. This evidence owns the
            # SCREENING pass decision consumed by the shortlist coordinator.
            _apply_screening_authority(
                result,
                metrics,
                _build_activity_gate(config, metrics),
                financial_prefilter,
            )
            if signals_only:
                for key in ("execution_ignored", "approximate", "execution_note"):
                    result.screening_evidence[key] = metrics[key]
            rejection_evidence = getattr(sim, "min_notional_rejections", None)
            if rejection_evidence is not None:
                result.min_notional_rejections = dict(rejection_evidence)
                result.screening_evidence["min_notional_rejections"] = dict(rejection_evidence)

            fitness_results.append(result)

        # Merge skipped strategies (Gate A unsupported-indicator + Gate B
        # structurally-invalid config) into the results so they appear in the DB with
        # a clear failure reason — never silently omitted.
        fitness_results.extend(skipped_fitness_results)

        elapsed = time.monotonic() - t0  # wall-clock-ok: outer subprocess elapsed-time telemetry, not a decision/indicator value

        # ── 6. Persist to DB ──────────────────────────────────────────────────
        if llm_capture:
            _save_results(conn, run_id, fitness_results, elapsed, llm_capture)
        else:
            _save_results(conn, run_id, fitness_results, elapsed)

        logger.info(
            "NautilusBatchWorker completed — run_id=%s strategies=%d elapsed=%.1fs",
            run_id,
            len(fitness_results),
            elapsed,
        )

    except SystemExit:
        raise
    except Exception as exc:
        logger.exception("Unexpected error in NautilusBatchWorker: %s", exc)
        if claimed:
            try:
                _mark_run_failed(conn, run_id, f"WORKER_ERROR: {exc}")
            except Exception:
                pass
        sys.exit(1)
    finally:
        heartbeat.stop()
        conn.close()


# ─── CLI entrypoint ───────────────────────────────────────────────────────────


def _cli() -> None:
    parser = argparse.ArgumentParser(
        description="Nautilus batch worker — runs generator SCREENING evaluation "
        "under .venv-nautilus and writes FitnessResult rows to SQLite.",
    )
    parser.add_argument("run_id", help="Generator run ID to process")
    parser.add_argument(
        "--db-path",
        default="rtbflow.db",
        help="Path to the SQLite DB (default: rtbflow.db)",
    )
    parser.add_argument(
        "--cache-dir",
        default="",
        help="Path to Nautilus indicator cache dir (default: auto-resolved)",
    )
    parser.add_argument('--launch-nonce', help='Launch reservation nonce (required for reserved runs)')
    args = parser.parse_args()
    _run(args.run_id, args.db_path, args.cache_dir, args.launch_nonce)


if __name__ == "__main__":
    _cli()
