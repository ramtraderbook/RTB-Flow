"""Tests de seleccion granular de analisis (`runner.run(analyses=...)`).

Cubre: independencia de orden del RNG via la API publica, reproducibilidad
por subconjunto (un subset da los mismos valores que dentro del paquete
completo), bloques no seleccionados bien formados con marcador `not_selected`,
regla condicional de `n_trials`, y validacion de seleccion vacia/desconocida.

Run: .venv-nautilus/Scripts/python.exe -m pytest
backend_nautilus/tests/test_robustness_selection.py -v
"""

from __future__ import annotations

import dataclasses
import importlib.util
import math
import os

import numpy as np
import pytest

from backend_nautilus.analysis import runner
from backend_nautilus.analysis.contracts import RobustnessInputError, RunInputs, Trade

_SEED = 42
_CAPITAL = 1000.0
# Suficientes trades para que PBO NO caiga en insufficient_data (>= 40).
_PNLS = [((-1) ** i) * (5.0 + (i % 7)) + (i * 0.3) for i in range(50)]


def _make_trade(id_: int, pnl_net: float) -> Trade:
    return Trade(
        id=id_, strategy_name="synthetic", direction="LONG",
        entry_time=id_ * 1000, exit_time=(id_ + 300) * 1000,
        entry_price=50000.0, exit_price=50000.0 + pnl_net, exit_reason="max_hold_time",
        pnl_gross=pnl_net + 1.0, pnl_net=pnl_net, pnl_pct=pnl_net / _CAPITAL,
        duration_seconds=300.0, max_favorable=abs(pnl_net) + 1.0, max_adverse=1.0,
        convergence_score=1, market_mode="RANGE", position_size_usdt=1000.0,
        leverage=5, entry_fee=0.5, exit_fee=0.5, is_partial=False,
    )


def _inputs() -> RunInputs:
    trades = [_make_trade(i, pnl) for i, pnl in enumerate(_PNLS)]
    return RunInputs(
        trades=trades, equity=[], initial_capital=_CAPITAL, strategy="selection_run",
        date_from="2026-01-01", date_to="2026-02-01", source_dir="/nonexistent", metrics={},
    )


def _run(analyses, n_trials=10):
    return runner.run(
        inputs=_inputs(), seed=_SEED, n_trials=n_trials,
        n_resamples=200, n_permutations=200, analyses=analyses,
    )


def _all_finite(obj) -> bool:
    """Recorre un dataclass y verifica que ningun float sea NaN/Inf."""
    for value in dataclasses.asdict(obj).values():
        if isinstance(value, float) and not math.isfinite(value):
            return False
    return True


# ── 1. Independencia de orden del RNG (via la API publica) ──────────────────


def test_montecarlo_identical_alone_vs_in_full_package():
    """Monte Carlo corriendo SOLO debe dar exactamente los mismos valores que
    dentro del paquete completo, mismo seed. FALLA contra el codigo viejo (un
    solo rng hilado bootstrap -> montecarlo: correr bootstrap antes desplazaba
    el estado que consumia montecarlo)."""
    full = _run(runner.ALL_ANALYSES)
    mc_only = _run(["montecarlo"])
    assert dataclasses.asdict(mc_only.montecarlo) == dataclasses.asdict(full.montecarlo)


# ── 2. Reproducibilidad por seleccion ───────────────────────────────────────


def test_bootstrap_identical_alone_vs_in_full_package():
    full = _run(runner.ALL_ANALYSES)
    boot_only = _run(["bootstrap"])
    assert dataclasses.asdict(boot_only.bootstrap) == dataclasses.asdict(full.bootstrap)


def test_overfit_halves_identical_alone_vs_in_full_package():
    """DSR y PBO son deterministicos (sin RNG): el subset {dsr,pbo} debe dar el
    mismo `overfit_stats` que el paquete completo."""
    full = _run(runner.ALL_ANALYSES)
    overfit_only = _run(["dsr", "pbo"])
    assert dataclasses.asdict(overfit_only.overfit_stats) == dataclasses.asdict(full.overfit_stats)


def test_whatif_identical_alone_vs_in_full_package():
    full = _run(runner.ALL_ANALYSES)
    whatif_only = _run(["whatif"])
    assert dataclasses.asdict(whatif_only.whatif) == dataclasses.asdict(full.whatif)


# ── 3. Bloques no seleccionados: reporte bien formado, marcador correcto ─────


def test_unselected_blocks_are_none_and_analyses_run_is_ordered():
    report = _run(["montecarlo", "bootstrap"])
    assert report.bootstrap is not None
    assert report.montecarlo is not None
    assert report.overfit_stats is None
    assert report.whatif is None
    # analyses_run en orden canonico (ALL_ANALYSES), no en orden de input.
    assert report.analyses_run == ("bootstrap", "montecarlo")
    assert _all_finite(report.bootstrap)
    assert _all_finite(report.montecarlo)


def test_dsr_only_marks_pbo_not_selected():
    """DSR seleccionado, PBO no: pbo_status='not_selected' (distinto de
    'insufficient_data'), n_trials ecoado, dsr computado."""
    report = _run(["dsr"])
    ov = report.overfit_stats
    assert ov is not None
    assert ov.n_trials == 10
    assert ov.pbo is None
    assert ov.pbo_status == "not_selected"
    assert ov.pbo_n_splits is None
    assert _all_finite(report.run)


def test_pbo_only_marks_dsr_absent_via_none_n_trials():
    """PBO seleccionado, DSR no: el marcador de DSR ausente es n_trials=None +
    todos los campos DSR en None. PBO computa sin n_trials."""
    report = _run(["pbo"], n_trials=None)
    ov = report.overfit_stats
    assert ov is not None
    assert ov.n_trials is None
    assert ov.sharpe_per_obs is None
    assert ov.skew is None
    assert ov.kurtosis is None
    assert ov.dsr is None
    assert ov.psr_benchmark is None
    # PBO si corrio (50 trades >= MIN_TRADES_FOR_PBO).
    assert ov.pbo is not None
    assert ov.pbo_status == "is_oos_degradation_proxy"


def test_neither_dsr_nor_pbo_selected_overfit_is_none():
    report = _run(["bootstrap"])
    assert report.overfit_stats is None


# ── 4. CLI _print_summary con bloques ausentes no crashea ───────────────────


def _load_cli_module():
    script_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "scripts", "run_robustness.py",
    )
    spec = importlib.util.spec_from_file_location("run_robustness_selection_under_test", script_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_print_summary_with_absent_blocks_does_not_crash(capsys):
    cli = _load_cli_module()
    report = _run(["bootstrap"])  # montecarlo/overfit/whatif = None
    cli._print_summary(report)
    out = capsys.readouterr().out
    # Cada bloque ausente se declara explicitamente como "not selected".
    assert out.count("not selected") >= 3
    assert "analyses_run:      bootstrap" in out


# ── 5. n_trials condicional ──────────────────────────────────────────────────


def test_n_trials_absent_ok_when_dsr_deselected():
    report = _run(["bootstrap", "montecarlo", "pbo", "whatif"], n_trials=None)
    assert report.overfit_stats is not None
    assert report.overfit_stats.n_trials is None


def test_n_trials_absent_raises_when_dsr_selected():
    with pytest.raises(RobustnessInputError, match="n_trials is required"):
        _run(runner.ALL_ANALYSES, n_trials=None)


# ── 6. Seleccion vacia o nombre desconocido → RobustnessInputError ──────────


def test_empty_selection_raises():
    with pytest.raises(RobustnessInputError, match="empty"):
        _run([])


def test_unknown_analysis_name_raises():
    with pytest.raises(RobustnessInputError, match="unknown analyses"):
        _run(["bootstrap", "bogus"])
