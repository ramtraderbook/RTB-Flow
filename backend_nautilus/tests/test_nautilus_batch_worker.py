"""Worker tests for nautilus_batch_worker (SDD WU 3.6, Phase 2).

Run with:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_nautilus_batch_worker.py -v

Default system python lacks nautilus_trader and some test fixtures will be
skipped or collected-only; run under .venv-nautilus for full execution.
"""
from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest


# ─── DB helpers ───────────────────────────────────────────────────────────────

_DDL_RUNS = """
CREATE TABLE IF NOT EXISTS generator_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT UNIQUE NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    mode TEXT NOT NULL DEFAULT 'auto',
    config_json TEXT NOT NULL DEFAULT '{}',
    total_generated INTEGER DEFAULT 0,
    total_tested INTEGER DEFAULT 0,
    total_passed INTEGER DEFAULT 0,
    total_failed INTEGER DEFAULT 0,
    elapsed_seconds REAL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    completed_at TEXT,
    error_message TEXT,
    updated_at TEXT,
    worker_pid INTEGER,
    worker_created INTEGER,
    worker_heartbeat_at TEXT,
    launch_nonce TEXT,
    launch_started_at TEXT
)
"""

_DDL_STRATEGIES = """
CREATE TABLE IF NOT EXISTS generator_strategies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    strategy_name TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT '',
    yaml_content TEXT NOT NULL DEFAULT '',
    fitness_score REAL,
    profit_factor REAL,
    win_rate REAL,
    max_drawdown_pct REAL,
    total_trades INTEGER,
    net_profit REAL,
    ret_dd_ratio REAL,
    stagnation_pct REAL,
    stability REAL,
    sharpe REAL,
    avg_duration_minutes REAL,
    payout_ratio REAL,
    max_consecutive_losses INTEGER,
    passes_filters INTEGER NOT NULL DEFAULT 0,
    filter_failures TEXT,
    fitness_json TEXT,
    equity_curve_json TEXT,
    created_at TEXT NOT NULL DEFAULT '',
    result_class TEXT DEFAULT 'LEGACY'
)
"""


def _setup_test_db(
    db_path: str,
    run_id: str,
    strategies: list[dict],
    extra_config: dict | None = None,
) -> None:
    """Create minimal generator DB with one run row."""
    config = {
        "date_from": "2026-03-10",
        "date_to": "2026-03-10",
        "initial_capital": 500.0,
        "leverage": 5,
        "fees_pct": 0.055,
        "slippage_pct": 0.01,
        "generated_strategies": strategies,
    }
    if extra_config:
        config.update(extra_config)
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(_DDL_RUNS)
        conn.execute(_DDL_STRATEGIES)
        conn.execute(
            "INSERT INTO generator_runs (run_id, status, config_json, created_at) "
            "VALUES (?, 'pending', ?, '2026-01-01T00:00:00Z')",
            (run_id, json.dumps(config)),
        )
        conn.commit()


def _read_strategies(db_path: str, run_id: str) -> list[dict]:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT * FROM generator_strategies WHERE run_id = ?", (run_id,)
        )
        return [dict(r) for r in cur.fetchall()]


def _read_run(db_path: str, run_id: str) -> dict | None:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT * FROM generator_runs WHERE run_id = ?", (run_id,)
        )
        row = cur.fetchone()
        return dict(row) if row else None


# ─── Mock helpers ─────────────────────────────────────────────────────────────

def _valid_stub_yaml(name: str, direction: str = "LONG") -> str:
    """A structurally-valid candidate YAML that passes the worker's R4-001 pre-flight
    gate, using only Cribado-supported general indicators.

    Tests whose strategy must REACH the cache evaluator use this instead of a name-only
    stub — the structural-validity gate now correctly rejects stubs that lack a valid
    direction/stop_loss/conditions (they would be dropped by the tolerant loader at
    runtime anyway).
    """
    return (
        f"name: {name}\n"
        "version: '2.0'\n"
        f"direction: {direction}\n"
        "primary_timeframe: '5m'\n"
        "required_conditions:\n"
        "  - module: general\n"
        "    indicator: price_above_vwap_session\n"
        "    operator: '=='\n"
        "    value: true\n"
        "    description: price above vwap\n"
        "stop_loss:\n"
        "  type: fixed_pct\n"
        "  value: 0.5\n"
        "take_profit:\n"
        "  type: rr_ratio\n"
        "  value: 2.0\n"
        "position_size:\n"
        "  sizing_mode: convergence\n"
        "  base_pct: 1.0\n"
        "  per_extra_optional: 0.25\n"
        "  max_pct: 2.5\n"
    )


def _mock_metrics(avg_duration_seconds: float = 600.0) -> dict:
    """Return a plausible metrics dict from BacktestMetrics.calculate()."""
    return {
        "total_pnl": 50.0,
        "profit_factor": 1.5,
        "max_drawdown_pct": 5.0,
        "max_drawdown_abs": 25.0,
        "total_trades": 40,
        "win_rate": 60.0,
        "avg_trade": 1.25,
        "max_consecutive_losses": 3,
        "avg_win": 3.0,
        "avg_loss": -1.5,
        "sharpe_ratio": 1.2,
        "sortino_ratio": 1.8,
        "avg_duration_seconds": avg_duration_seconds,
        "result_class": "SCREENING",
        "cache_source": "nautilus_native",
    }


class _MockSim:
    capital = 550.0
    equity_curve: list = []


class _MockStrategy:
    _sim = _MockSim()


# ─── Phase 2 tests ────────────────────────────────────────────────────────────


def test_batch_worker_min_notional_persisted(tmp_path):
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_min.db")
    _setup_test_db(db_path, "run_min", [{"name": "strat_min", "yaml": _valid_stub_yaml("strat_min")}])
    evidence = {"count": 1, "min_notional_usdt": 100.0, "max_attempted_notional_usdt": 50.0}
    strategy = _MockStrategy()
    strategy._sim = _MockSim()
    strategy._sim.min_notional_rejections = evidence
    with patch("backend_nautilus.backtest.nautilus_cache_parallel.batch_evaluate_parallel",
               return_value={"strat_min": ([], _mock_metrics(), strategy)}):
        _run("run_min", db_path, str(tmp_path / "cache"))
    rows = _read_strategies(db_path, "run_min")
    assert len(rows) == 1
    fitness = json.loads(rows[0]["fitness_json"])
    assert fitness["min_notional_rejections"] == evidence
    assert fitness["screening_evidence"]["min_notional_rejections"] == evidence


def test_parallel_min_notional_persistence_matches_serial(tmp_path, monkeypatch):
    import multiprocessing
    import pickle
    from backend_nautilus.backtest import nautilus_cache_evaluator as cache_eval
    from backend_nautilus.backtest import nautilus_cache_parallel as parallel
    from backend_nautilus.generator.nautilus_batch_worker import _run

    names = [f"strat_{i}" for i in range(4)]
    expected = [
        {"count": count, "min_notional_usdt": 100.0,
         "max_attempted_notional_usdt": maximum}
        for count, maximum in [(4, 50.0), (4, 99.99), (0, 0.0), (0, 0.0)]
    ]
    evidence = dict(zip(names, expected))
    observed = {}

    def evaluate(strategy_names, **kwargs):
        result = {}
        for name in strategy_names:
            strategy = _MockStrategy()
            strategy._sim = _MockSim()
            strategy._sim.min_notional_rejections = evidence[name].copy()
            strategy.signals = []
            result[name] = ([], _mock_metrics(), strategy)
        return result

    class Pool:
        def __init__(self, processes):
            assert processes == 2
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def imap_unordered(self, func, args):
            for arg in args:
                yield pickle.loads(pickle.dumps(func(arg)))

    monkeypatch.setattr(cache_eval, "batch_evaluate_from_nautilus_cache", evaluate)
    monkeypatch.setattr(multiprocessing, "Pool", Pool)
    original = parallel.batch_evaluate_parallel

    def capture(**kwargs):
        result = original(**kwargs)
        observed[kwargs["workers"]] = {name: (trades, metrics) for name, (trades, metrics, _) in result.items()}
        return result

    monkeypatch.setattr(parallel, "batch_evaluate_parallel", capture)
    strategies = [{"name": name, "yaml": _valid_stub_yaml(name)} for name in names]
    persisted = []
    for workers in (1, 2):
        db_path = str(tmp_path / f"run_{workers}.db")
        _setup_test_db(db_path, "run", strategies, {"cribado_workers": workers})
        _run("run", db_path, str(tmp_path / "cache"))
        rows = _read_strategies(db_path, "run")
        assert len(rows) == 4
        fitness = {row["strategy_name"]: json.loads(row["fitness_json"]) for row in rows}
        for name in names:
            assert fitness[name]["min_notional_rejections"] == evidence[name]
            assert fitness[name]["screening_evidence"]["min_notional_rejections"] == evidence[name]
        persisted.append(fitness)
    assert persisted[0] == persisted[1]
    assert observed[1] == observed[2]


def test_worker_happy_path(tmp_path):
    """Happy path: 2 strategies → 2 FitnessResult rows tagged SCREENING, avg_duration_minutes > 0.

    Verifies:
    - R4: every row has result_class='SCREENING'
    - R3: metric adapter keeps avg_duration_seconds > 0 → avg_duration_minutes > 0
    - run is marked completed in DB
    """
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_happy.db")
    strategies = [
        {"name": "strat_alpha", "yaml": _valid_stub_yaml("strat_alpha")},
        {"name": "strat_beta",  "yaml": _valid_stub_yaml("strat_beta")},
    ]
    _setup_test_db(db_path, "run_happy", strategies)

    mock_batch_result = {
        "strat_alpha": ([], _mock_metrics(avg_duration_seconds=600.0), _MockStrategy()),
        "strat_beta":  ([], _mock_metrics(avg_duration_seconds=300.0), _MockStrategy()),
    }

    with patch(
        "backend_nautilus.backtest.nautilus_cache_evaluator"
        ".batch_evaluate_from_nautilus_cache",
        return_value=mock_batch_result,
    ):
        _run("run_happy", db_path, str(tmp_path / "cache"))

    rows = _read_strategies(db_path, "run_happy")
    assert len(rows) == 2, f"Expected 2 strategy rows, got {len(rows)}"

    for row in rows:
        assert row["result_class"] == "SCREENING", (
            f"result_class must be 'SCREENING', got {row['result_class']!r} "
            f"for strategy {row['strategy_name']}"
        )
        assert row["avg_duration_minutes"] is not None and row["avg_duration_minutes"] > 0, (
            f"avg_duration_minutes must be > 0, got {row['avg_duration_minutes']!r} "
            f"for strategy {row['strategy_name']}"
        )

    run = _read_run(db_path, "run_happy")
    assert run is not None
    assert run["status"] == "completed", f"run status must be 'completed', got {run['status']!r}"
    assert run["total_tested"] == 2


def test_worker_forwards_imbalance_warmup_days_to_cache_evaluator(tmp_path):
    """Generator cache screening must use the same warmed cache identity as cache build."""
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_warmup.db")
    strategies = [{"name": "strat_warm", "yaml": _valid_stub_yaml("strat_warm")}]
    _setup_test_db(
        db_path,
        "run_warmup",
        strategies,
        extra_config={"imbalance_warmup_days": 3},
    )

    mock_batch_result = {
        "strat_warm": ([], _mock_metrics(avg_duration_seconds=300.0), _MockStrategy()),
    }

    with patch(
        "backend_nautilus.backtest.nautilus_cache_evaluator"
        ".batch_evaluate_from_nautilus_cache",
        return_value=mock_batch_result,
    ) as mock_eval:
        _run("run_warmup", db_path, str(tmp_path / "cache"))

    assert mock_eval.call_args.kwargs["imbalance_warmup_enabled"] is True
    assert mock_eval.call_args.kwargs["imbalance_warmup_lookback_days"] == 3


def test_worker_metric_adapter_avg_duration(tmp_path):
    """Metric adapter: avg_duration (legacy key) is promoted to avg_duration_seconds.

    If batch_evaluate returns 'avg_duration' (no _seconds suffix), the worker must
    remap it so FitnessEvaluator reads a valid duration instead of defaulting to 0.
    Verifies the boundary adapter described in ADR-6.
    """
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_adapter.db")
    strategies = [{"name": "strat_x", "yaml": _valid_stub_yaml("strat_x")}]
    _setup_test_db(db_path, "run_adapter", strategies)

    # Metrics use 'avg_duration' (no _seconds) — legacy gap
    metrics_no_suffix = {k: v for k, v in _mock_metrics(avg_duration_seconds=900.0).items()}
    metrics_no_suffix.pop("avg_duration_seconds")
    metrics_no_suffix["avg_duration"] = 900.0  # legacy key

    mock_batch_result = {
        "strat_x": ([], metrics_no_suffix, _MockStrategy()),
    }

    with patch(
        "backend_nautilus.backtest.nautilus_cache_evaluator"
        ".batch_evaluate_from_nautilus_cache",
        return_value=mock_batch_result,
    ):
        _run("run_adapter", db_path, str(tmp_path / "cache"))

    rows = _read_strategies(db_path, "run_adapter")
    assert len(rows) == 1
    assert rows[0]["avg_duration_minutes"] is not None, "avg_duration_minutes must be set"
    assert rows[0]["avg_duration_minutes"] > 0, (
        f"avg_duration_minutes must be > 0 after adapter, got {rows[0]['avg_duration_minutes']!r}"
    )


def test_worker_cache_miss_no_fallback(tmp_path):
    """CacheMissError → run marked failed with 'NAUTILUS_CACHE_MISSING:' prefix.

    Verifies:
    - R5: no fallback to legacy engine (no FitnessResult rows written)
    - R4: error is surfaced via DB status and error_message (not swallowed)
    - Worker exits non-zero (SystemExit(1))
    """
    from backend_nautilus.backtest.cache import CacheMissError
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_miss.db")
    strategies = [{"name": "strat_missing", "yaml": _valid_stub_yaml("strat_missing")}]
    _setup_test_db(db_path, "run_miss", strategies)

    with patch(
        "backend_nautilus.backtest.nautilus_cache_evaluator"
        ".batch_evaluate_from_nautilus_cache",
        side_effect=CacheMissError("2026-03-10 not cached"),
    ):
        with pytest.raises(SystemExit) as exc_info:
            _run("run_miss", db_path, str(tmp_path / "cache"))

    assert exc_info.value.code == 1, (
        f"Worker must exit with code 1 on CacheMissError, got code={exc_info.value.code}"
    )

    # Run must be marked as failed
    run = _read_run(db_path, "run_miss")
    assert run is not None
    assert run["status"] == "error", f"run status must be 'error', got {run['status']!r}"
    assert "NAUTILUS_CACHE_MISSING" in (run["error_message"] or ""), (
        f"error_message must contain 'NAUTILUS_CACHE_MISSING', got {run['error_message']!r}"
    )

    # No FitnessResult rows written — no fallback to legacy
    rows = _read_strategies(db_path, "run_miss")
    assert len(rows) == 0, (
        f"No strategy rows must be written on CacheMissError (no legacy fallback), "
        f"got {len(rows)} rows"
    )


def test_worker_cache_stale_no_fallback(tmp_path):
    """CacheStaleError → same treatment as CacheMissError (NAUTILUS_CACHE_MISSING prefix)."""
    from backend_nautilus.backtest.cache import CacheStaleError
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_stale.db")
    strategies = [{"name": "strat_stale", "yaml": _valid_stub_yaml("strat_stale")}]
    _setup_test_db(db_path, "run_stale", strategies)

    with patch(
        "backend_nautilus.backtest.nautilus_cache_evaluator"
        ".batch_evaluate_from_nautilus_cache",
        side_effect=CacheStaleError("code_hash mismatch"),
    ):
        with pytest.raises(SystemExit) as exc_info:
            _run("run_stale", db_path, str(tmp_path / "cache"))

    assert exc_info.value.code == 1

    run = _read_run(db_path, "run_stale")
    assert run["status"] == "error"
    assert "NAUTILUS_CACHE_MISSING" in (run["error_message"] or "")

    rows = _read_strategies(db_path, "run_stale")
    assert len(rows) == 0, "CacheStaleError must produce zero strategy rows"


def test_worker_screening_tag_inviolable(tmp_path):
    """result_class='SCREENING' on every row regardless of fitness outcome.

    A strategy that fails filters still gets result_class='SCREENING', not 'LEGACY'.
    """
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_tag.db")
    strategies = [{"name": "strat_fail_filters", "yaml": _valid_stub_yaml("strat_fail_filters")}]
    _setup_test_db(db_path, "run_tag", strategies)

    # Metrics that fail most filters (very low profit, too few trades)
    bad_metrics = dict(_mock_metrics())
    bad_metrics.update({
        "total_pnl": -10.0,
        "profit_factor": 0.5,
        "total_trades": 5,   # below min_trades=30
        "win_rate": 20.0,
    })

    mock_batch_result = {
        "strat_fail_filters": ([], bad_metrics, _MockStrategy()),
    }

    with patch(
        "backend_nautilus.backtest.nautilus_cache_evaluator"
        ".batch_evaluate_from_nautilus_cache",
        return_value=mock_batch_result,
    ):
        _run("run_tag", db_path, str(tmp_path / "cache"))

    rows = _read_strategies(db_path, "run_tag")
    assert len(rows) == 1
    assert rows[0]["result_class"] == "SCREENING", (
        "result_class must be SCREENING even when strategy fails filters"
    )
    assert rows[0]["passes_filters"] == 0, "Strategy with bad metrics should fail filters"


def test_worker_preserves_unreliable_result_class(tmp_path):
    """JD-A-005: the worker must NOT overwrite an UNRELIABLE (M3: unclean
    eval) or INVALID (L2: contract/config error) result_class with a plain
    'SCREENING' — that erased the flag before DB persist. The old
    unconditional `result.result_class = "SCREENING"` line is the
    regression under test here."""
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_unreliable.db")
    strategies = [
        {"name": "strat_unreliable", "yaml": _valid_stub_yaml("strat_unreliable")},
        {"name": "strat_invalid", "yaml": _valid_stub_yaml("strat_invalid")},
        {"name": "strat_clean", "yaml": _valid_stub_yaml("strat_clean")},
    ]
    _setup_test_db(db_path, "run_unreliable", strategies)

    unreliable_metrics = dict(_mock_metrics())
    unreliable_metrics["result_class"] = "UNRELIABLE"
    unreliable_metrics["eval_clean"] = False
    unreliable_metrics["eval_errors"] = 3
    unreliable_metrics["dropped_values"] = 0

    invalid_metrics = dict(_mock_metrics())
    invalid_metrics["result_class"] = "INVALID"
    invalid_metrics["invalid_error"] = "fixture: inactive module"

    mock_batch_result = {
        "strat_unreliable": ([], unreliable_metrics, _MockStrategy()),
        "strat_invalid": ([], invalid_metrics, _MockStrategy()),
        "strat_clean": ([], _mock_metrics(), _MockStrategy()),
    }

    with patch(
        "backend_nautilus.backtest.nautilus_cache_evaluator"
        ".batch_evaluate_from_nautilus_cache",
        return_value=mock_batch_result,
    ):
        _run("run_unreliable", db_path, str(tmp_path / "cache"))

    rows = {r["strategy_name"]: r for r in _read_strategies(db_path, "run_unreliable")}
    assert len(rows) == 3

    assert rows["strat_unreliable"]["result_class"] == "UNRELIABLE"
    assert rows["strat_invalid"]["result_class"] == "INVALID"
    assert rows["strat_clean"]["result_class"] == "SCREENING"

    # _apply_eval_integrity must still demote the UNRELIABLE strategy's
    # filters/score, regardless of the preserved label.
    assert rows["strat_unreliable"]["passes_filters"] == 0
    assert rows["strat_unreliable"]["fitness_score"] == 0.0


def test_worker_derives_short_direction_from_yaml(tmp_path):
    """Producer-side: a SHORT strategy YAML must land as direction='SHORT' in the DB.

    The FitnessResult leaves direction empty (FitnessEvaluator never sets it), so
    _save_results must derive it from the strategy YAML. Without this, SHORT
    strategies are silently stored — and by_direction-aggregated — as LONG.
    Covers the write side that the consumer-side adapter test cannot reach.
    """
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_short.db")
    strategies = [
        {"name": "strat_short", "yaml": _valid_stub_yaml("strat_short", "SHORT")},
        {"name": "strat_long",  "yaml": _valid_stub_yaml("strat_long", "LONG")},
    ]
    _setup_test_db(db_path, "run_short", strategies)

    mock_batch_result = {
        "strat_short": ([], _mock_metrics(), _MockStrategy()),
        "strat_long":  ([], _mock_metrics(), _MockStrategy()),
    }

    with patch(
        "backend_nautilus.backtest.nautilus_cache_evaluator"
        ".batch_evaluate_from_nautilus_cache",
        return_value=mock_batch_result,
    ):
        _run("run_short", db_path, str(tmp_path / "cache"))

    rows = {r["strategy_name"]: r for r in _read_strategies(db_path, "run_short")}
    assert rows["strat_short"]["direction"] == "SHORT", (
        f"SHORT YAML must store direction='SHORT', got {rows['strat_short']['direction']!r}"
    )
    assert rows["strat_long"]["direction"] == "LONG"


# ─── eval-integrity enforcement (JD R3: E1 + W2) ──────────────────────────────

import types as _types
from backend_nautilus.generator.nautilus_batch_worker import _apply_eval_integrity


def _fake_result(fitness_score=0.9, passes_filters=True, filter_failures=None):
    return _types.SimpleNamespace(
        fitness_score=fitness_score,
        passes_filters=passes_filters,
        filter_failures=list(filter_failures or []),
    )


def test_eval_integrity_demotes_unclean_eval():
    """eval_clean=False → passes_filters False, fitness_score zeroed, reason recorded.

    fitness_score must be zeroed because results rank ORDER BY fitness_score DESC;
    leaving a high score would surface a crashed/partial eval at the top.
    """
    r = _fake_result(fitness_score=0.95, passes_filters=True)
    _apply_eval_integrity(r, {"eval_clean": False, "eval_errors": 3, "dropped_values": 7})
    assert r.passes_filters is False
    assert r.fitness_score == 0.0
    assert any("eval_not_clean(eval_errors=3,dropped_values=7)" == f for f in r.filter_failures)


def test_eval_integrity_noop_when_clean():
    r = _fake_result(fitness_score=0.8, passes_filters=True)
    _apply_eval_integrity(r, {"eval_clean": True, "eval_errors": 0, "dropped_values": 0})
    assert r.passes_filters is True
    assert r.fitness_score == 0.8
    assert r.filter_failures == []


def test_eval_integrity_noop_when_eval_clean_absent():
    """Legacy/clean metrics without eval_clean key must be untouched (not demoted)."""
    r = _fake_result(fitness_score=0.7, passes_filters=True)
    _apply_eval_integrity(r, {"total_pnl": 5.0})
    assert r.passes_filters is True
    assert r.fitness_score == 0.7


def test_eval_integrity_demotes_invalid_result_class_even_when_eval_clean():
    """JD-B-002: INVALID (mid-run contract/config abort AFTER trades were
    booked) can have eval_errors==0 → eval_clean==True, yet still carry
    partial/dead metrics. Demotion must trigger on result_class alone."""
    r = _fake_result(fitness_score=0.95, passes_filters=True)
    r.result_class = "INVALID"
    _apply_eval_integrity(r, {"eval_clean": True, "eval_errors": 0, "dropped_values": 0})
    assert r.passes_filters is False
    assert r.fitness_score == 0.0
    assert "result_class_invalid" in r.filter_failures


def test_eval_integrity_demotes_unreliable_result_class_even_when_eval_clean():
    """Symmetric case for UNRELIABLE with eval_clean=True (defensive — normally
    UNRELIABLE correlates with eval_clean=False, but demotion must not rely on
    that correlation holding)."""
    r = _fake_result(fitness_score=0.7, passes_filters=True)
    r.result_class = "UNRELIABLE"
    _apply_eval_integrity(r, {"eval_clean": True, "eval_errors": 0, "dropped_values": 0})
    assert r.passes_filters is False
    assert r.fitness_score == 0.0
    assert "result_class_unreliable" in r.filter_failures


def test_eval_integrity_noop_when_screening_and_eval_clean():
    """SCREENING is never demoted by this function."""
    r = _fake_result(fitness_score=0.6, passes_filters=True)
    r.result_class = "SCREENING"
    _apply_eval_integrity(r, {"eval_clean": True, "eval_errors": 0, "dropped_values": 0})
    assert r.passes_filters is True
    assert r.fitness_score == 0.6
    assert r.filter_failures == []


def test_eval_integrity_combines_both_reasons_when_both_apply():
    """result_class=UNRELIABLE AND eval_clean=False both apply → both reasons
    recorded (neither one silently wins over the other)."""
    r = _fake_result(fitness_score=0.9, passes_filters=True)
    r.result_class = "UNRELIABLE"
    _apply_eval_integrity(r, {"eval_clean": False, "eval_errors": 2, "dropped_values": 1})
    assert r.passes_filters is False
    assert r.fitness_score == 0.0
    assert "result_class_unreliable" in r.filter_failures
    assert any("eval_not_clean" in f for f in r.filter_failures)


# ─── fitness filter propagation (JD R5: route → config_json → worker) ──────────

from backend_nautilus.generator.nautilus_batch_worker import _build_fitness_filters


def test_build_fitness_filters_honors_config_values():
    """Non-default operator thresholds in config_json must reach FitnessFilters.

    This is the end-to-end consumer assertion the prior no-op fix lacked: a config
    carrying operator filters (as the AUTO route now forwards) must produce matching
    non-default filters, NOT silently fall back to defaults.
    """
    cfg = {
        "min_profit_factor": 2.5,
        "max_drawdown_pct": 8.0,
        "min_trades": 50,
        "min_win_rate": 55.0,
        "max_consecutive_losses": 6,
        "min_avg_trade_pnl": 1.5,
        "max_stagnation_pct": 20.0,
    }
    f = _build_fitness_filters(cfg)
    assert f.min_profit_factor == 2.5
    assert f.max_drawdown_pct == 8.0
    assert f.min_trades == 50
    assert f.min_win_rate == 55.0
    assert f.max_consecutive_losses == 6
    assert f.min_avg_trade_pnl == 1.5
    assert f.max_stagnation_pct == 20.0


def test_build_fitness_filters_defaults_when_absent():
    """Empty config → FitnessFilters defaults (legacy/back-compat, no crash)."""
    from backend.generator.fitness import FitnessFilters
    d = FitnessFilters()
    f = _build_fitness_filters({})
    assert f.min_profit_factor == d.min_profit_factor
    assert f.min_trades == d.min_trades


def test_build_fitness_filters_null_safe():
    """Explicit JSON null must fall back to default, not crash float(None)."""
    from backend.generator.fitness import FitnessFilters
    d = FitnessFilters()
    f = _build_fitness_filters({"min_profit_factor": None, "min_trades": None})
    assert f.min_profit_factor == d.min_profit_factor
    assert f.min_trades == d.min_trades


# ─── structural-invalid candidate labeling (R4-001) ───────────────────────────

from backend_nautilus.generator.nautilus_batch_worker import _validate_candidate_config

# A structurally VALID YAML using only Cribado-supported (general) indicators, so
# it also passes the unsupported-indicator gate (Gate A) in the end-to-end test.
_VALID_YAML = """
name: strat_valid
version: "2.0"
direction: LONG
primary_timeframe: "5m"
required_conditions:
  - module: general
    indicator: price_above_vwap_session
    operator: "=="
    value: true
    description: price above vwap
stop_loss:
  type: fixed_pct
  value: 0.5
take_profit:
  type: rr_ratio
  value: 2.0
position_size:
  sizing_mode: convergence
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5
"""

# Same as _VALID_YAML but with base_pct: -1 → structural config error.
_INVALID_YAML = _VALID_YAML.replace("base_pct: 1.0", "base_pct: -1")


def test_validate_candidate_config_accepts_valid():
    """A structurally valid candidate → None (no skip reason)."""
    assert _validate_candidate_config(_VALID_YAML, "strat_valid") is None


def test_validate_candidate_config_rejects_invalid_base_pct():
    """base_pct: -1 → non-None reason string (used to build the INVALID_CONFIG label)."""
    reason = _validate_candidate_config(_INVALID_YAML, "strat_bad")
    assert reason is not None and isinstance(reason, str) and reason.strip()


def test_validate_candidate_config_rejects_disabled_candidate():
    """enabled: false -> the engine would skip it and score it as zero-signal."""
    disabled = _VALID_YAML.replace('direction: LONG', 'direction: LONG\nenabled: false')
    assert _validate_candidate_config(disabled, "strat_disabled") == (
        "strategy is disabled (enabled: false); the engine would skip it "
        "and report zero signals"
    )


def test_validate_candidate_config_accepts_explicitly_enabled():
    """enabled: true keeps passing, same as an omitted field."""
    enabled = _VALID_YAML.replace('direction: LONG', 'direction: LONG\nenabled: true')
    assert _validate_candidate_config(enabled, "strat_enabled") is None


def test_validate_candidate_config_rejects_unparseable_yaml():
    """Empty/garbage YAML → labeled reason, never a crash."""
    assert _validate_candidate_config("", "strat_empty") is not None
    assert _validate_candidate_config(": : :", "strat_garbage") is not None


def test_worker_labels_structurally_invalid_candidate(tmp_path):
    """A structurally-invalid candidate (base_pct:-1) among valid ones is RECORDED
    with an 'INVALID_CONFIG' filter_failure + passes_filters=0 — never silently
    dropped — and the valid candidate is unaffected (R4-001)."""
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_invalid.db")
    strategies = [
        {"name": "strat_valid", "yaml": _VALID_YAML},
        {"name": "strat_bad", "yaml": _INVALID_YAML},
    ]
    _setup_test_db(db_path, "run_invalid", strategies)

    # Only the valid strategy should reach the evaluator; the invalid one is
    # filtered out pre-flight and must NOT appear in strategy_names.
    def _fake_eval(*, strategy_names, **kwargs):
        assert "strat_bad" not in strategy_names, (
            "structurally-invalid candidate must NOT reach the cache evaluator"
        )
        return {
            name: ([], _mock_metrics(), _MockStrategy())
            for name in strategy_names
        }

    with patch(
        "backend_nautilus.backtest.nautilus_cache_evaluator"
        ".batch_evaluate_from_nautilus_cache",
        side_effect=_fake_eval,
    ):
        _run("run_invalid", db_path, str(tmp_path / "cache"))

    rows = {r["strategy_name"]: r for r in _read_strategies(db_path, "run_invalid")}
    assert "strat_bad" in rows, "invalid candidate must be recorded, not dropped"
    assert "strat_valid" in rows, "valid candidate must still be evaluated + recorded"

    bad = rows["strat_bad"]
    assert bad["passes_filters"] == 0, "invalid candidate must not pass filters"
    assert bad["result_class"] == "SCREENING"
    failures = json.loads(bad["filter_failures"] or "[]")
    assert any(f.startswith("INVALID_CONFIG") for f in failures), (
        f"invalid candidate must carry an INVALID_CONFIG filter_failure, got {failures!r}"
    )

    # Valid candidate unaffected: it was evaluated (SCREENING, not an INVALID_CONFIG skip).
    good = rows["strat_valid"]
    good_failures = json.loads(good["filter_failures"] or "[]")
    assert not any(f.startswith("INVALID_CONFIG") for f in good_failures), (
        "valid candidate must NOT be labeled INVALID_CONFIG"
    )


# ─── B2 — non-positive initial_capital is fail-closed (parity with API layer) ──


@pytest.mark.parametrize("bad_capital", [0, 0.0, -100, -1.5])
def test_worker_rejects_non_positive_initial_capital(tmp_path, bad_capital):
    """An explicitly-provided initial_capital <= 0 must mark the run failed with a
    clear reason (fail-closed), NOT silently run at the 500.0 default. Mirrors the
    API-layer guard in backtest_routes.py."""
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_badcap.db")
    strategies = [{"name": "strat_x", "yaml": _valid_stub_yaml("strat_x")}]
    _setup_test_db(
        db_path, "run_badcap", strategies,
        extra_config={"initial_capital": bad_capital},
    )

    with pytest.raises(SystemExit) as exc_info:
        _run("run_badcap", db_path, str(tmp_path / "cache"))

    assert exc_info.value.code == 1

    run = _read_run(db_path, "run_badcap")
    assert run is not None
    assert run["status"] == "error", f"run status must be 'error', got {run['status']!r}"
    assert "initial_capital" in (run["error_message"] or ""), (
        f"error_message must mention initial_capital, got {run['error_message']!r}"
    )

    # Fail-closed: no strategy rows written (the run aborted before evaluation).
    rows = _read_strategies(db_path, "run_badcap")
    assert len(rows) == 0, "no rows may be written when capital is rejected"


def test_worker_absent_initial_capital_uses_default(tmp_path):
    """An ABSENT initial_capital keeps the 500.0 default (guard only rejects an
    explicit <= 0). This must NOT be treated as a rejection."""
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_defcap.db")
    strategies = [{"name": "strat_def", "yaml": _valid_stub_yaml("strat_def")}]
    # Build config WITHOUT initial_capital.
    config = {
        "date_from": "2026-03-10",
        "date_to": "2026-03-10",
        "leverage": 5,
        "generated_strategies": strategies,
    }
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(_DDL_RUNS)
        conn.execute(_DDL_STRATEGIES)
        conn.execute(
            "INSERT INTO generator_runs (run_id, status, config_json, created_at) "
            "VALUES (?, 'pending', ?, '2026-01-01T00:00:00Z')",
            ("run_defcap", json.dumps(config)),
        )
        conn.commit()

    mock_batch_result = {
        "strat_def": ([], _mock_metrics(), _MockStrategy()),
    }
    with patch(
        "backend_nautilus.backtest.nautilus_cache_evaluator"
        ".batch_evaluate_from_nautilus_cache",
        return_value=mock_batch_result,
    ):
        _run("run_defcap", db_path, str(tmp_path / "cache"))

    run = _read_run(db_path, "run_defcap")
    assert run is not None
    assert run["status"] == "completed", (
        f"absent capital must default (not reject), got status {run['status']!r}"
    )


@pytest.mark.parametrize("bad_capital", [float("nan"), float("inf"), float("-inf")])
def test_worker_rejects_non_finite_initial_capital(tmp_path, bad_capital):
    """A non-finite initial_capital (NaN/Inf) must be fail-closed. json.loads parses
    `NaN`/`Infinity` by default and `float('nan') <= 0` is False, so the plain
    `<= 0` guard alone would let it slip through — math.isfinite catches it."""
    from backend_nautilus.generator.nautilus_batch_worker import _run

    db_path = str(tmp_path / "gen_nonfinite.db")
    strategies = [{"name": "strat_x", "yaml": _valid_stub_yaml("strat_x")}]
    _setup_test_db(
        db_path, "run_nonfinite", strategies,
        extra_config={"initial_capital": bad_capital},
    )

    # Sanity: the config_json actually round-trips a non-finite value (proves the
    # guard, not the DB layer, is what rejects it).
    stored = json.loads(_read_run(db_path, "run_nonfinite")["config_json"])
    assert not math.isfinite(float(stored["initial_capital"]))

    with pytest.raises(SystemExit) as exc_info:
        _run("run_nonfinite", db_path, str(tmp_path / "cache"))

    assert exc_info.value.code == 1

    run = _read_run(db_path, "run_nonfinite")
    assert run is not None
    assert run["status"] == "error", f"run status must be 'error', got {run['status']!r}"
    assert "initial_capital" in (run["error_message"] or ""), (
        f"error_message must mention initial_capital, got {run['error_message']!r}"
    )
    assert "finite" in (run["error_message"] or ""), (
        f"error_message must flag the finiteness requirement, got {run['error_message']!r}"
    )

    # Fail-closed: no strategy rows written.
    rows = _read_strategies(db_path, "run_nonfinite")
    assert len(rows) == 0, "no rows may be written when capital is non-finite"
