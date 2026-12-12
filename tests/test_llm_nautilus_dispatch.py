"""Tests: LLM Nautilus dispatch (SDD nautilus-generator-llm-dispatch Phase 3).

Covers:
  S1  — LLM iteration dispatches to Nautilus worker subprocess per iteration.
  S2  — Missing venv → HTTP 400 before any DB write.
  S4  — Iteration N metrics flow into iteration N+1 PromptBuilder call.
  S7  — sortino_ratio absent in FitnessResult row → defaults to 0.0.
  S11 — Legacy path (use_nautilus=False) is unchanged; nautilus eval never called.
  Import isolation: backend_nautilus never imported in the main process.

Run with default venv (does NOT require .venv-nautilus):
    python -m pytest tests/test_llm_nautilus_dispatch.py -v
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

# Repo root for the hermetic subprocess isolation check (tests/ → repo root).
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


# ── helpers ───────────────────────────────────────────────────────────────────

def _make_minimal_run_config(run_id: str = "llm_test_run"):
    """Construye un LLMRunConfig mínimo válido con catalog_snapshot pre-cargado.

    El catalog_snapshot con `allowed_catalog` non-empty es requerido por
    PromptBuilder._ensure_catalog_snapshot para no intentar construirlo
    desde un IndicatorRegistry live (no disponible en tests unitarios).
    """
    from backend.generator.models import LLMRunConfig
    return LLMRunConfig(
        run_id=run_id,
        run_type="llm",
        source="test",
        direction="LONG",
        trigger_timeframes=["5m"],
        context_timeframes=["4h"],
        backtest_mode="precise",
        date_from="2026-01-01",
        date_to="2026-01-10",
        max_iterations=3,
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        maker_fee=0.00020,
        catalog_snapshot={
            "allowed_catalog": {
                "orderflow": [
                    {"name": "delta_5m", "module": "orderflow",
                     "type": "float", "description": "delta 5m (test stub)"}
                ]
            },
            "allowed_modules": ["orderflow"],
            "backtest_mode": "precise",
        },
    )


def _make_minimal_designer_config():
    from backend.generator.llm_designer.models import DesignerConfig
    return DesignerConfig(
        provider="anthropic",
        model=None,
        temperature=0.7,
        max_tokens=4096,
        response_format="yaml_strategy",
        target_passed=1,
        max_budget_usd=1.0,
        max_failures=5,
        patience=10,
        dry_run=False,
    )


def _make_mock_storage():
    storage = MagicMock()
    storage.save_manual_run_config = AsyncMock(return_value=None)
    storage.record_batch_launch_lease = AsyncMock(return_value=None)
    storage.delete_run = AsyncMock(return_value=True)
    # Accesores públicos que usa el iterator (W1: ya no toca _db._conn directo).
    storage.get_run_error_message = AsyncMock(return_value=None)
    storage.get_first_strategy_row = AsyncMock(return_value=None)
    storage._db = MagicMock()
    storage._db._path = "rtbflow_test.db"
    return storage


def _make_iterator(use_nautilus: bool = False):
    """Construye un StrategyIterator con mocks mínimos."""
    from backend.generator.llm_designer.iterator import StrategyIterator
    run_config = _make_minimal_run_config()
    designer_config = _make_minimal_designer_config()
    storage = _make_mock_storage()
    return StrategyIterator(
        run_config=run_config,
        designer_config=designer_config,
        storage=storage,
        provider=MagicMock(),
        use_nautilus=use_nautilus,
    )


# ── route test helpers ────────────────────────────────────────────────────────

def _make_llm_client():
    """Configura FastAPI + routes con singletons mockeados para el endpoint /llm/runs."""
    import backend.api.generator_routes as R

    R._current_run_id = None
    R._current_task = None
    R._current_process = None

    mock_engine = MagicMock()
    mock_engine._indicator_registry = MagicMock()
    mock_engine.data_dir = "data"
    R._engine = mock_engine

    mock_storage = MagicMock()
    mock_storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    mock_storage.get_running_batch_run = AsyncMock(return_value=None)
    mock_storage.save_llm_run = AsyncMock(return_value="llm_test123")
    mock_storage.merge_run_config_json = AsyncMock(return_value=None)
    R._storage = mock_storage
    R._ws_manager = None

    app = FastAPI()
    app.include_router(R.router)
    return TestClient(app, raise_server_exceptions=False), R


@pytest.fixture(autouse=True)
def _reset_routes(monkeypatch, tmp_path):
    monkeypatch.setenv("RTB_LLM_LOGS_ROOT", str(tmp_path))
    yield
    import backend.api.generator_routes as R
    R._current_run_id = None
    R._current_task = None
    R._current_process = None
    R._engine = None
    R._storage = None


# ── S1: LLM iteration dispatches Nautilus worker ──────────────────────────────

@pytest.mark.asyncio
async def test_use_nautilus_true_spawns_worker_per_iteration(tmp_path, monkeypatch):
    """_eval_via_nautilus_subprocess spawnea nautilus_batch_worker con .venv-nautilus."""
    fake_python = str(tmp_path / "python.exe")
    (tmp_path / "python.exe").write_text("fake")

    monkeypatch.chdir(tmp_path)
    iterator = _make_iterator(use_nautilus=True)
    assert iterator._use_nautilus is True, "_use_nautilus debe ser True"

    mock_proc = MagicMock()
    mock_proc.pid = 12345
    mock_proc.wait.return_value = 0

    # Simular fila de resultado vía el accesor público de storage (W1).
    iterator._storage.get_first_strategy_row = AsyncMock(return_value={
        "run_id": "run__iter1", "strategy_name": "strat_test",
        "net_profit": 10.0, "total_trades": 5, "profit_factor": 1.5,
        "win_rate": 60.0, "max_drawdown_pct": 5.0, "sharpe": 1.2,
        "avg_duration_minutes": 10.0, "max_consecutive_losses": 2,
        "fitness_score": 0.85, "passes_filters": 1,
        "filter_failures": "[]", "equity_curve_json": "[]",
    })

    import backend.config as config_module
    with patch.dict(config_module.__dict__, {"NAUTILUS_VENV_PATH": fake_python}), \
         patch("subprocess.Popen", return_value=mock_proc) as mock_popen:

        yaml_dict_local = {
            "name": "test_strategy",
            "direction": "LONG",
            "version": "2.0",
            "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 100.0},
        }

        result = await iterator._eval_via_nautilus_subprocess(
            yaml_dict_local=yaml_dict_local,
            strategy_name="test_strategy",
            iteration=1,
            output_dir="results",
        )

    _metrics, _equity, _error, _fitness_row = result
    assert _error is None, f"Error inesperado: {_error}"
    assert _fitness_row is not None, "fitness_row debe estar presente"

    # Verificar que Popen usó el python de .venv-nautilus
    assert mock_popen.called, "Popen debe ser llamado"
    cmd = mock_popen.call_args[0][0]
    cmd_str = " ".join(str(c) for c in cmd)
    assert fake_python in cmd_str, f"Debe usar .venv-nautilus python, got: {cmd_str}"
    assert "nautilus_batch_worker" in cmd_str, (
        f"Debe target nautilus_batch_worker, got: {cmd_str}"
    )

    # delete_run debe haber sido llamado (cleanup del micro-run)
    iterator._storage.delete_run.assert_called()


@pytest.mark.asyncio
async def test_micro_run_captures_bound_evidence_before_cleanup(tmp_path, monkeypatch):
    import json
    monkeypatch.chdir(tmp_path)
    iterator = _make_iterator(True)
    micro_id = f"{iterator._run.run_id}__iter1"
    evidence = {"run_id": micro_id, "strategy_name": "test_strategy",
                "trades": [{"entry_time": 1700000000000, "entry_price": 50000.0, "entry_fee": 0.0, "exit_fee": 0.0}],
                "by_exit_reason": {"stop_loss": 0}}
    iterator._storage.get_first_strategy_row.return_value = {
        "run_id": micro_id, "strategy_name": "test_strategy",
        "equity_curve_json": '[{"equity": 0}]',
        "fitness_json": json.dumps({"_llm_evidence_v1": evidence}),
    }
    proc = MagicMock(pid=123, **{"wait.return_value": 0})
    import backend.config as config_module
    with patch.dict(config_module.__dict__, {"NAUTILUS_VENV_PATH": "fake"}), patch("subprocess.Popen", return_value=proc):
        captured, equity, error, row = await iterator._eval_via_nautilus_subprocess(
            {"name": "test_strategy"}, "test_strategy", 1, "results")
    config = json.loads(iterator._storage.save_manual_run_config.await_args.kwargs["config_json"])
    assert config["llm_capture_evidence_v1"] is True
    assert captured == {"trades": evidence["trades"], "by_exit_reason": evidence["by_exit_reason"]}
    assert equity == [{"equity": 0}]
    assert error is None and row is not None
    iterator._storage.delete_run.assert_awaited_once_with(micro_id)


# ── S2: venv missing → HTTP 400 before DB write ───────────────────────────────

def test_missing_venv_returns_400_before_db_write():
    """use_nautilus=True con venv ausente → HTTP 400 y save_llm_run NO llamado."""
    from fastapi import HTTPException

    client, R = _make_llm_client()

    with patch("backend.api.generator_routes._get_nautilus_venv_python",
               side_effect=HTTPException(
                   status_code=400,
                   detail="Nautilus engine unavailable: NAUTILUS_VENV_PATH is not configured.",
               )), \
         patch("backend.api.generator_routes.build_allowed_catalog_from_registry",
               return_value={}):

            resp = client.post("/api/generator/llm/runs", json={
                "strategy_brief": "Test missing Nautilus environment handling.",
                "run_config": {
                "backtest_mode": "fast",
                "date_from": "2026-01-01",
                "date_to": "2026-01-10",
            },
            "use_nautilus": True,
        })

    assert resp.status_code == 400, (
        f"Debe retornar HTTP 400, got {resp.status_code}: {resp.text}"
    )
    detail = resp.json().get("detail", "")
    assert "Nautilus" in detail or "NAUTILUS" in detail or "venv" in detail.lower(), (
        f"Detail debe mencionar Nautilus/venv, got: {detail}"
    )
    # save_llm_run NO debe haber sido llamado (ninguna escritura a DB)
    R._storage.save_llm_run.assert_not_called()


# ── S11/S12: legacy BacktestReplay branch physically removed (D2 cleanup) ─────

def test_legacy_backtest_replay_branch_removed():
    """D2 cleanup of `retire-legacy-use-nautilus-flag`: the iterator's legacy
    BacktestReplay fallback branch (previously reached only when
    `use_nautilus=False`) has been physically deleted — it was unreachable
    from HTTP routing (routes reject use_nautilus=False with 400 before any
    iterator is constructed, see backend/tests/generator/test_legacy_engine_retired.py).

    This test locks in the deletion: BacktestReplay/BacktestConfig/tempfile/
    shutil imports must no longer exist in the iterator module, and
    `_run_iteration` must always take the Nautilus subprocess path regardless
    of the (now vestigial) `use_nautilus` constructor flag.
    """
    import backend.generator.llm_designer.iterator as iterator_mod

    assert not hasattr(iterator_mod, "BacktestReplay"), (
        "BacktestReplay import must be removed — legacy branch is dead code"
    )
    assert not hasattr(iterator_mod, "BacktestConfig"), (
        "BacktestConfig import must be removed — legacy branch is dead code"
    )
    assert not hasattr(iterator_mod, "tempfile"), (
        "tempfile import must be removed — was only used by the legacy branch"
    )
    assert not hasattr(iterator_mod, "shutil"), (
        "shutil import must be removed — was only used by the legacy branch"
    )

    iterator = _make_iterator(use_nautilus=False)
    # The constructor flag is now vestigial (no legacy branch left to gate);
    # asserting it still round-trips avoids breaking the constructor signature.
    assert iterator._use_nautilus is False


# ── S7/S4: adapter maps fields including sortino_ratio → 0.0 ─────────────────

def test_adapter_maps_fields_including_sortino_zero():
    """_fitness_row_to_iteration_result mapea correctamente y sortino_ratio=0.0 cuando ausente."""
    iterator = _make_iterator()

    row = {
        "net_profit": 25.5,
        "total_trades": 10,
        "profit_factor": 1.8,
        "win_rate": 60.0,
        "max_drawdown_pct": 8.5,
        "sharpe": 1.3,
        # sortino_ratio AUSENTE intencionalmente
        "avg_duration_minutes": 30.0,
        "max_consecutive_losses": 3,
        "fitness_score": 0.72,
        "passes_filters": 1,
        "filter_failures": "[]",
    }

    metrics, fitness_ns = iterator._fitness_row_to_iteration_result(row)

    # sortino_ratio debe defaultear a 0.0 (campo ausente en worker output)
    assert metrics["sortino_ratio"] == 0.0, (
        f"sortino_ratio debe ser 0.0, got: {metrics['sortino_ratio']}"
    )

    # Campos obligatorios del contrato _summarize_metrics_for_feedback
    required_keys = [
        "total_trades", "total_pnl", "profit_factor", "win_rate",
        "max_drawdown_pct", "avg_trade", "sharpe_ratio", "sortino_ratio",
        "avg_duration_seconds", "max_consecutive_losses",
    ]
    for key in required_keys:
        assert key in metrics, f"Campo obligatorio ausente en metrics: {key}"

    # avg_trade = net_profit / total_trades
    assert abs(metrics["avg_trade"] - 25.5 / 10) < 1e-9

    # avg_duration_seconds = avg_duration_minutes * 60
    assert abs(metrics["avg_duration_seconds"] - 30.0 * 60) < 1e-9

    # fitness_ns
    assert abs(fitness_ns.fitness_score - 0.72) < 1e-9
    assert fitness_ns.passes_filters is True
    assert fitness_ns.filter_failures == []
    # Row had no 'direction' → adapter falls back to LONG (legacy behavior).
    assert fitness_ns.direction == "LONG"


def test_adapter_carries_direction_from_row():
    """_fitness_row_to_iteration_result must propagate the row's direction so a
    SHORT Cribado strategy is not silently adapted to LONG. The real source of
    direction is the generator_strategies row written by the batch worker (which
    now derives it from the YAML); here we assert the adapter honors it."""
    iterator = _make_iterator()
    row = {
        "net_profit": 10.0, "total_trades": 5, "profit_factor": 1.2,
        "win_rate": 60.0, "max_drawdown_pct": 3.0, "sharpe": 0.5,
        "avg_duration_minutes": 12.0, "max_consecutive_losses": 1,
        "fitness_score": 0.4, "passes_filters": 1, "filter_failures": "[]",
        "direction": "SHORT",
    }
    _, fitness_ns = iterator._fitness_row_to_iteration_result(row)
    assert fitness_ns.direction == "SHORT"


# ── S4: feedback metrics shape matches _summarize_metrics_for_feedback ────────

def test_feedback_loop_metrics_in_next_iteration():
    """Los metrics adaptados tienen el shape idéntico a _summarize_metrics_for_feedback."""
    from backend.generator.llm_designer.iterator import _summarize_metrics_for_feedback

    iterator = _make_iterator()

    row = {
        "net_profit": 5.0,
        "total_trades": 0,   # caso borde: 0 trades → avg_trade=0.0, no ZeroDivision
        "profit_factor": 0.0,
        "win_rate": 0.0,
        "max_drawdown_pct": 0.0,
        "sharpe": 0.0,
        "avg_duration_minutes": 0.0,
        "max_consecutive_losses": 0,
        "fitness_score": 0.0,
        "passes_filters": 0,
        "filter_failures": "[]",
    }

    metrics, _ = iterator._fitness_row_to_iteration_result(row)

    # avg_trade con 0 trades → 0.0, sin ZeroDivisionError
    assert metrics["avg_trade"] == 0.0

    # Verificar que _summarize_metrics_for_feedback produce el mismo shape
    # (todas las claves presentes → no KeyError)
    summary = _summarize_metrics_for_feedback(metrics)
    assert isinstance(summary, dict)
    # El adapter siempre emite sortino_ratio (0.0 si ausente en el worker), así
    # que debe estar presente en el feedback que alimenta la iteración N+1.
    assert "sortino_ratio" in summary, (
        "el shape de feedback debe incluir sortino_ratio para iter N+1"
    )


# ── Regression: Nautilus iteration row persists terminal outcome + metrics ────

def test_persist_iteration_nautilus_namespace_does_not_swallow():
    """Nautilus path: _persist_iteration must persist the terminal row.

    Regression for the bug where _fitness_row_to_iteration_result returns a
    SimpleNamespace (no .to_dict()), so _persist_iteration raised
    AttributeError, swallowed it, and left the iteration row stuck at the
    provisional 'backtesting' outcome with null metrics — even though the
    Cribado backtest produced a real fitness score. The fix backfills the
    persisted fields from the namespace + metrics instead of crashing.
    """
    from backend.generator.llm_designer.iterator import (
        IterationOutcome,
        IterationResult,
    )

    iterator = _make_iterator(use_nautilus=True)
    iterator._storage.save_llm_iteration = AsyncMock(return_value=1)

    # Shape produced by _fitness_row_to_iteration_result for a Cribado micro-run.
    fitness_ns = SimpleNamespace(
        fitness_score=0.2012,
        passes_filters=False,
        filter_failures=["pf<1"],
        direction="SHORT",
    )
    metrics = {
        "total_trades": 42,
        "total_pnl": -13.5,
        "profit_factor": 0.88,
        "win_rate": 39.0,
        "max_drawdown_pct": 7.2,
        "avg_trade": -0.32,
        "sharpe_ratio": -0.4,
        "sortino_ratio": 0.0,
        "avg_duration_seconds": 1800.0,
        "max_consecutive_losses": 5,
        "result_class": "SCREENING",
    }

    result = IterationResult(iteration=2, outcome=IterationOutcome.FAIL_FITNESS)
    result.strategy_name = "long_cvd_momentum_high_vol"
    result.yaml_content = "name: x\ndirection: LONG\n"
    result.fitness_score = 0.2012
    result.passed = False
    result.filter_failures = ["pf<1"]

    asyncio.run(
        iterator._persist_iteration(
            result=result,
            iteration_number=2,
            metrics=metrics,
            equity_curve=[],
            trades=[],
            fitness_result=fitness_ns,
        )
    )

    # With the bug, the AttributeError fired before this call → never invoked.
    assert iterator._storage.save_llm_iteration.await_count == 1, (
        "save_llm_iteration must be called for the Nautilus namespace shape"
    )
    _, kwargs = iterator._storage.save_llm_iteration.await_args
    fp = kwargs["fitness_result"]
    assert fp["fitness_score"] == 0.2012
    assert fp["profit_factor"] == 0.88
    assert fp["win_rate"] == 39.0
    assert fp["total_trades"] == 42
    assert fp["net_profit"] == -13.5          # mapped from metrics['total_pnl']
    assert fp["sharpe"] == -0.4               # mapped from metrics['sharpe_ratio']
    assert abs(fp["avg_duration_minutes"] - 30.0) < 1e-9  # 1800s / 60
    assert fp["max_drawdown_pct"] == 7.2
    assert fp["max_consecutive_losses"] == 5
    assert fp["passes_filters"] is False
    # direction must propagate from the namespace, NOT default to LONG.
    assert fp["direction"] == "SHORT"
    # SCREENING classification must reach save_llm_iteration so the production gate fires.
    assert kwargs["backtest_result"]["metrics"]["result_class"] == "SCREENING"
    # Terminal outcome propagates so the row leaves 'backtesting'.
    assert kwargs["backtest_result"]["outcome"] == "fail_fitness"


# ── Import isolation ──────────────────────────────────────────────────────────

def test_no_backend_nautilus_import_in_main_process():
    """Importar iterator NO introduce backend_nautilus en sys.modules.

    Se corre en un subproceso con intérprete limpio: el invariante es "importar el
    iterator no arrastra backend_nautilus POR SÍ MISMO". Verificar sys.modules del
    proceso de tests sería frágil — otros tests del suite importan backend_nautilus
    legítimamente (p.ej. el gate de promoción) y contaminan el estado global,
    haciendo fallar este chequeo según el ORDEN de ejecución, no por una regresión real.
    """
    import subprocess

    script = (
        "import sys\n"
        "import backend.generator.llm_designer.iterator\n"
        "leaked = [m for m in sys.modules if m == 'backend_nautilus' "
        "or m.startswith('backend_nautilus.')]\n"
        "assert not leaked, 'backend_nautilus importado por el iterator: %r' % leaked\n"
        "print('OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True, text=True,
        cwd=str(_REPO_ROOT),
    )
    assert proc.returncode == 0, (
        "El iterator arrastró backend_nautilus en un intérprete limpio "
        f"(aislamiento de venv roto).\nstdout={proc.stdout!r}\nstderr={proc.stderr!r}"
    )
