"""Carga y validacion de los artefactos JSON de un run del motor Nautilus.

Lee `trades.json` / `metrics.json` / `equity.json` (escritos por
`scripts/run_backtest_nautilus.py::_save_outputs()`) y los convierte en
`RunInputs` tipado. No ejecuta ningun backtest ni logica de indicadores —
puro I/O + parseo tolerante.
"""

from __future__ import annotations

import json
import os

from backend_nautilus.analysis.contracts import (
    EquityPoint,
    RobustnessInputError,
    RunInputs,
    Trade,
)

_TRADES_FILE = "trades.json"
_METRICS_FILE = "metrics.json"
_EQUITY_FILE = "equity.json"

# Keys del dataclass Trade — el set completo de 21 campos que exige
# spec.md (Artifact Loader). Parseo tolerante via `.get(...)`: cualquier
# key extra del JSON que no este declarada aca se ignora.
_TRADE_FIELDS = (
    "id",
    "strategy_name",
    "direction",
    "entry_time",
    "exit_time",
    "entry_price",
    "exit_price",
    "exit_reason",
    "pnl_gross",
    "pnl_net",
    "pnl_pct",
    "duration_seconds",
    "max_favorable",
    "max_adverse",
    "convergence_score",
    "market_mode",
    "position_size_usdt",
    "leverage",
    "entry_fee",
    "exit_fee",
    "is_partial",
)

_EQUITY_FIELDS = ("trade_id", "timestamp", "equity", "peak", "drawdown_pct", "pnl_net")


def _read_json(path: str, filename: str) -> object:
    if not os.path.isfile(path):
        raise RobustnessInputError(
            f"Archivo requerido faltante: '{filename}' no existe en '{os.path.dirname(path)}'"
        )
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as exc:
        raise RobustnessInputError(
            f"Archivo malformado: '{filename}' no es JSON valido ({exc})"
        ) from exc


def _parse_trade(raw: dict) -> Trade:
    kwargs = {field: raw.get(field) for field in _TRADE_FIELDS}
    return Trade(**kwargs)


def _parse_equity_point(raw: dict) -> EquityPoint:
    kwargs = {field: raw.get(field) for field in _EQUITY_FIELDS}
    return EquityPoint(**kwargs)


def load_run(source_dir: str, capital_override: float | None = None) -> RunInputs:
    """Carga los tres artefactos de `source_dir` en un `RunInputs` tipado.

    Args:
        source_dir: ruta al directorio `results/nautilus_*/` con
            trades.json/metrics.json/equity.json.
        capital_override: usado como `initial_capital` si `metrics.json`
            no trae la key `"capital"`.

    Raises:
        RobustnessInputError: si falta algun archivo requerido, esta
            malformado, o no se puede resolver `initial_capital` por
            ninguna via.
    """
    trades_path = os.path.join(source_dir, _TRADES_FILE)
    metrics_path = os.path.join(source_dir, _METRICS_FILE)
    equity_path = os.path.join(source_dir, _EQUITY_FILE)

    raw_trades = _read_json(trades_path, _TRADES_FILE)
    raw_metrics = _read_json(metrics_path, _METRICS_FILE)
    raw_equity = _read_json(equity_path, _EQUITY_FILE)

    if not isinstance(raw_trades, list):
        raise RobustnessInputError(f"'{_TRADES_FILE}' malformado: se esperaba una lista")
    if not isinstance(raw_metrics, dict):
        raise RobustnessInputError(f"'{_METRICS_FILE}' malformado: se esperaba un objeto")
    if not isinstance(raw_equity, list):
        raise RobustnessInputError(f"'{_EQUITY_FILE}' malformado: se esperaba una lista")

    initial_capital = raw_metrics.get("capital")
    if initial_capital is None:
        initial_capital = capital_override
    if initial_capital is None:
        raise RobustnessInputError(
            f"No se pudo resolver 'initial_capital': '{_METRICS_FILE}' no trae 'capital' "
            "y no se paso --capital de override."
        )

    trades = [_parse_trade(raw) for raw in raw_trades]
    # Orden canonico: (entry_time, id) — requerido por la permutacion Monte
    # Carlo (A3) y los splits PBO (A6) para partir de un baseline determinista
    # sin importar el orden en que quedo escrito el JSON en disco.
    trades.sort(key=lambda t: (t.entry_time, t.id))

    equity = [_parse_equity_point(raw) for raw in raw_equity]

    return RunInputs(
        trades=trades,
        equity=equity,
        initial_capital=float(initial_capital),
        strategy=raw_metrics.get("strategy", ""),
        date_from=raw_metrics.get("date_from", ""),
        date_to=raw_metrics.get("date_to", ""),
        source_dir=os.path.abspath(source_dir),
        metrics=raw_metrics,
    )
