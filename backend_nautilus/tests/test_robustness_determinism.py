"""Tests A7 — determinismo end-to-end + smoke end-to-end del CLI.

Mirror de `backend/tests/test_backtest_determinism.py`: corre el CLI
(`scripts/run_robustness.py`) dos veces con los mismos inputs/seed/n-trials
y compara `json.dumps(sort_keys=True)` byte a byte (con `generated_at`
removido, el UNICO campo no-deterministico).

Corre con: .venv-nautilus/Scripts/python.exe -m pytest
backend_nautilus/tests/test_robustness_determinism.py -v
"""

from __future__ import annotations

import glob
import json
import math
import os
import statistics
import subprocess
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures", "robustness_min_run")
CLI_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "run_robustness.py")


def _run_cli(*extra_args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, CLI_SCRIPT, *extra_args],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )


def _load_and_strip_generated_at(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    data.pop("generated_at", None)
    return data


def test_cli_rejects_n_trials_below_2(tmp_path):
    """G7 — n_trials<2 saturates DSR to a degenerate value/None (see
    stats/dsr.py's n_trials<2 guard). The CLI must reject it at the argparse
    boundary with a clear error, not silently launch a run whose DSR is
    meaningless."""
    output_path = tmp_path / "run.json"
    result = _run_cli(
        "--input", FIXTURE_DIR,
        "--n-trials", "1",
        "--output", str(output_path),
    )
    assert result.returncode != 0
    assert not output_path.exists()


def test_cli_rejects_n_trials_zero(tmp_path):
    output_path = tmp_path / "run.json"
    result = _run_cli(
        "--input", FIXTURE_DIR,
        "--n-trials", "0",
        "--output", str(output_path),
    )
    assert result.returncode != 0
    assert not output_path.exists()


def test_cli_rejects_n_resamples_zero(tmp_path):
    """GROUP E2 (judgment-day round 3): n_resamples=0 used to reach
    np.percentile on an empty distribution downstream (IndexError), not a
    clear CLI rejection at the boundary."""
    output_path = tmp_path / "run.json"
    result = _run_cli(
        "--input", FIXTURE_DIR,
        "--n-trials", "10",
        "--n-resamples", "0",
        "--output", str(output_path),
    )
    assert result.returncode != 0
    assert not output_path.exists()
    assert "IndexError" not in result.stderr


def test_cli_rejects_n_permutations_zero(tmp_path):
    output_path = tmp_path / "run.json"
    result = _run_cli(
        "--input", FIXTURE_DIR,
        "--n-trials", "10",
        "--n-permutations", "0",
        "--output", str(output_path),
    )
    assert result.returncode != 0
    assert not output_path.exists()
    assert "IndexError" not in result.stderr


def test_cli_rejects_n_resamples_negative(tmp_path):
    output_path = tmp_path / "run.json"
    result = _run_cli(
        "--input", FIXTURE_DIR,
        "--n-trials", "10",
        "--n-resamples", "-5",
        "--output", str(output_path),
    )
    assert result.returncode != 0
    assert not output_path.exists()


def test_cli_run_twice_is_byte_identical(tmp_path):
    """Corre el CLI dos veces con inputs/seed/n-trials identicos; el JSON
    resultante (sin `generated_at`) debe ser byte-identico."""
    output_a = tmp_path / "run_a.json"
    output_b = tmp_path / "run_b.json"

    result_a = _run_cli(
        "--input", FIXTURE_DIR,
        "--n-trials", "10",
        "--seed", "42",
        "--n-resamples", "200",
        "--n-permutations", "200",
        "--output", str(output_a),
    )
    assert result_a.returncode == 0, result_a.stderr

    result_b = _run_cli(
        "--input", FIXTURE_DIR,
        "--n-trials", "10",
        "--seed", "42",
        "--n-resamples", "200",
        "--n-permutations", "200",
        "--output", str(output_b),
    )
    assert result_b.returncode == 0, result_b.stderr

    data_a = _load_and_strip_generated_at(str(output_a))
    data_b = _load_and_strip_generated_at(str(output_b))

    dumped_a = json.dumps(data_a, sort_keys=True)
    dumped_b = json.dumps(data_b, sort_keys=True)

    assert dumped_a == dumped_b


def test_golden_fixture_known_values(tmp_path):
    """Ancla el pipeline a valores conocidos del fixture frozen (no solo
    auto-consistencia entre dos corridas) — esto detecta schema drift o
    una regresion silenciosa en el pipeline aunque las dos corridas
    coincidan entre si por accidente."""
    output_path = tmp_path / "golden.json"
    result = _run_cli(
        "--input", FIXTURE_DIR,
        "--n-trials", "5",
        "--seed", "123",
        "--n-resamples", "500",
        "--n-permutations", "500",
        "--output", str(output_path),
    )
    assert result.returncode == 0, result.stderr

    with open(output_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    known_pnls = [10.0, -5.0, 20.0, 15.0, -8.0, 3.0]
    known_capital = 1000.0
    known_returns = [p / known_capital for p in known_pnls]
    known_mean = statistics.mean(known_returns)
    known_std = statistics.stdev(known_returns)
    known_sharpe = (known_mean / known_std) * math.sqrt(365)

    assert data["schema_version"] == "familia_a/6"
    assert data["seed"] == 123
    assert data["run"]["strategy"] == "robustness_fixture_min"
    assert data["run"]["n_trades"] == 6
    assert data["run"]["initial_capital"] == known_capital
    assert data["run"]["observed_pnl_net"] == pytest.approx(sum(known_pnls))
    assert data["run"]["observed_sharpe"] == pytest.approx(known_sharpe, rel=1e-9)

    assert data["bootstrap"]["n_resamples"] == 500
    assert data["montecarlo"]["n_permutations"] == 500
    assert data["montecarlo"]["method"] == "trade_order_permutation"
    assert data["overfit_stats"]["n_trials"] == 5
    assert data["whatif"]["baseline_pnl_net"] == pytest.approx(sum(known_pnls))

    for key in ("run", "bootstrap", "montecarlo", "overfit_stats", "whatif"):
        assert key in data


def test_cli_analyses_subset_without_n_trials_writes_partial_report(tmp_path):
    """--analyses sin 'dsr' no exige --n-trials; el JSON escrito tiene solo los
    bloques seleccionados no-nulos y el resto en null, con analyses_run correcto."""
    output_path = tmp_path / "subset.json"
    result = _run_cli(
        "--input", FIXTURE_DIR,
        "--analyses", "bootstrap,montecarlo",
        "--seed", "42",
        "--n-resamples", "100",
        "--n-permutations", "100",
        "--output", str(output_path),
    )
    assert result.returncode == 0, result.stderr
    with open(output_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    assert data["analyses_run"] == ["bootstrap", "montecarlo"]
    assert data["bootstrap"] is not None
    assert data["montecarlo"] is not None
    assert data["overfit_stats"] is None
    assert data["whatif"] is None


def test_cli_unknown_analysis_is_clean_error(tmp_path):
    """Un nombre de analisis desconocido debe dar un error de dominio claro
    (exit 1), no un traceback crudo ni un argparse error 2."""
    output_path = tmp_path / "run.json"
    result = _run_cli(
        "--input", FIXTURE_DIR,
        "--analyses", "bootstrap,bogus",
        "--n-trials", "10",
        "--output", str(output_path),
    )
    assert result.returncode == 1
    assert not output_path.exists()
    assert "ERROR:" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_missing_n_trials_when_dsr_selected_is_clean_error():
    """`--n-trials` es CONDICIONALMENTE requerido: la seleccion default incluye
    DSR, asi que omitirlo debe dar un error de dominio claro con exit code 1
    (ya no un argparse error 2 — el flag dejo de ser required=True), no una
    excepcion Python cruda."""
    result = _run_cli("--input", FIXTURE_DIR)
    assert result.returncode == 1
    assert "--n-trials" in result.stderr
    assert "Traceback" not in result.stderr


def test_cli_missing_input_dir_returns_nonzero_with_clean_error(tmp_path):
    """Un directorio de input inexistente/malformado debe dar un error
    accionable de `RobustnessInputError` en stderr, no un traceback crudo."""
    bogus_dir = str(tmp_path / "does_not_exist")
    result = _run_cli("--input", bogus_dir, "--n-trials", "10")

    assert result.returncode != 0
    assert result.returncode != 2  # no es un error de argparse
    assert "ERROR:" in result.stderr
    assert "Traceback" not in result.stderr


def _find_real_results_dir() -> tuple[str, float] | None:
    """Busca un dir local `results/nautilus_*/` con los 3 artefactos y
    trade count razonable (>0) para el smoke test end-to-end.

    NOTA (hallazgo real durante A7): los 128 dirs locales `results/
    nautilus_*/` escriben `initial_capital` en `metrics.json`, NO
    `capital` (la key que design.md/loader.py resuelven por defecto —
    ver `run_backtest_nautilus.py::_save_outputs()` L601, que si agrega
    `metrics["capital"] = capital`, pero ningun dir local muestreado la
    trae poblada con un valor no-None). Por eso este smoke test resuelve
    el capital real via `initial_capital` y lo pasa como `--capital`
    override — exactamente el mecanismo de fallback que loader.py/design.md
    proveen para este caso. No se modifica loader.py (A1, fuera de scope
    de A7); se documenta el hallazgo aca y en el apply-progress.
    """
    pattern = os.path.join(PROJECT_ROOT, "results", "nautilus_*")
    for candidate in sorted(glob.glob(pattern)):
        if not os.path.isdir(candidate):
            continue
        required = ("trades.json", "metrics.json", "equity.json")
        if all(os.path.isfile(os.path.join(candidate, f)) for f in required):
            try:
                with open(os.path.join(candidate, "trades.json"), "r", encoding="utf-8") as fh:
                    trades = json.load(fh)
                with open(os.path.join(candidate, "metrics.json"), "r", encoding="utf-8") as fh:
                    metrics = json.load(fh)
            except (json.JSONDecodeError, OSError):
                continue
            if not (isinstance(trades, list) and len(trades) > 0 and isinstance(metrics, dict)):
                continue
            capital = metrics.get("capital")
            if capital is None:
                capital = metrics.get("initial_capital")
            if capital is not None:
                return candidate, float(capital)
    return None


@pytest.mark.skipif(
    _find_real_results_dir() is None,
    reason="No local results/nautilus_*/ dir with artifacts found for smoke test.",
)
def test_end_to_end_smoke_against_real_results_dir(tmp_path):
    """Corre el CLI contra un directorio REAL local de resultados (no un
    fixture sintetico) y verifica que `robustness.json` se escribe con las
    keys minimas exigidas por el requerimiento A7 (spec.md)."""
    found = _find_real_results_dir()
    assert found is not None
    real_dir, real_capital = found

    output_path = tmp_path / "robustness.json"
    result = _run_cli(
        "--input", real_dir,
        "--n-trials", "25",
        "--seed", "42",
        "--n-resamples", "300",
        "--n-permutations", "300",
        "--capital", str(real_capital),
        "--output", str(output_path),
    )
    assert result.returncode == 0, result.stderr
    assert output_path.exists()

    with open(output_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    for key in ("montecarlo", "overfit_stats", "whatif", "run", "seed", "schema_version"):
        assert key in data

    assert data["seed"] == 42
    assert data["overfit_stats"]["n_trials"] == 25
