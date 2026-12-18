"""Carga y validacion de los artefactos JSON de un run del motor Nautilus.

Lee `trades.json` / `metrics.json` / `equity.json` (escritos por
`scripts/run_backtest_nautilus.py::_save_outputs()`) y los convierte en
`RunInputs` tipado. No ejecuta ningun backtest ni logica de indicadores —
puro I/O + parseo tolerante.
"""

from __future__ import annotations

import json
import math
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
# spec.md (Artifact Loader) + el 22° campo aditivo `haircut_cost_usdt`
# (WU3/H-c, default 0.0 para back-compat). Parseo tolerante via `.get(...)`:
# cualquier key extra del JSON que no este declarada aca se ignora.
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
    # WU3 (H-c) — 22° campo, aditivo. Parseado tolerante via `.get(...)` con
    # default 0.0 aplicado abajo (back-compat: artefactos viejos no lo traen).
    "haircut_cost_usdt",
)

_EQUITY_FIELDS = ("trade_id", "timestamp", "equity", "peak", "drawdown_pct", "pnl_net")

# Marker on the end-of-data synthetic close row (last open position at end of
# data). It carries no realized PnL (pnl_net=None) and is excluded from every
# metric upstream. A defensively-parsed run must SKIP it, not raise — matches the
# writer (run_backtest_nautilus.py::_save_outputs) and metrics.py.
_EOD_SYNTHETIC_MARKER = "native_end_of_data_synthetic"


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


def _parse_trade(raw: dict) -> Trade | None:
    kwargs = {field: raw.get(field) for field in _TRADE_FIELDS}
    # FIX A1(b): an older trades.json may still carry the end-of-data synthetic
    # close row UNFILTERED (writer now excludes it, but historic runs don't).
    # SKIP it — return None so the caller drops it — instead of raising on its
    # pnl_net=None. The skip predicate is BOTH conditions: the row carries the EOD
    # marker AND its pnl_net is None — matching the writer
    # (run_backtest_nautilus.py::_persistable_trades). metrics.py
    # (calculate_from_event_ledger) excludes the row from scoring via a broader
    # (marker OR pnl_net None) predicate; for the real EOD row — which always carries
    # BOTH — all three agree. This skip does NOT weaken the real guard below: a
    # genuinely malformed row (pnl_net None WITHOUT the marker) is NOT skipped and
    # still raises RobustnessInputError.
    if raw.get("exit_source") == _EOD_SYNTHETIC_MARKER and raw.get("pnl_net") is None:
        return None
    # GROUP E1 (judgment-day round 3): the tolerant `.get(...)` above used
    # to admit a trade whose `pnl_net` is None/non-numeric or whose
    # `entry_time` is missing/None — that reaches `returns.trade_returns`
    # or the canonical `(entry_time, id)` sort downstream as a raw
    # `TypeError`, not a clear, actionable error. Fail loud, here, at the
    # loader boundary instead.
    trade_id = kwargs.get("id")
    pnl_net = kwargs.get("pnl_net")
    # judgment-day round 3 re-judge (FIX 2): `float('nan')` IS a `float`
    # instance, so the isinstance-only check above let a NaN pnl_net slip
    # through and silently NaN-poison the bootstrap/permutation CIs
    # downstream. Reject non-finite values (NaN/Infinity) too.
    pnl_invalid = (
        pnl_net is None
        or isinstance(pnl_net, bool)
        or not isinstance(pnl_net, (int, float))
    )
    if not pnl_invalid:
        # A JSON integer literal too large for a double (e.g. a 400-digit int —
        # json.loads yields a Python int) raises OverflowError in float() before
        # math.isfinite runs; classify it as malformed input, not an unclassified crash.
        try:
            pnl_invalid = not math.isfinite(float(pnl_net))
        except OverflowError:
            pnl_invalid = True
    if pnl_invalid:
        raise RobustnessInputError(
            f"'{_TRADES_FILE}' malformado: trade id={trade_id!r} tiene pnl_net={pnl_net!r} "
            "(esperado: numero finito) — no se puede computar returns/permutaciones con un pnl_net invalido."
        )
    entry_time = kwargs.get("entry_time")
    if entry_time is None:
        raise RobustnessInputError(
            f"'{_TRADES_FILE}' malformado: trade id={trade_id!r} no trae 'entry_time' "
            "— requerido para el orden canonico (entry_time, id)."
        )
    # WU3 (H-c): `haircut_cost_usdt` es un campo ADITIVO opcional (0.0 por
    # default en artefactos viejos que no lo escriben todavia). Cuando SI
    # esta presente, se valida fail-loud igual que pnl_net: debe ser un
    # numero finito y no-negativo (un costo de ejecucion negativo es
    # matematicamente incoherente y envenenaria en silencio los returns
    # netos de haircut corriente abajo).
    haircut_cost = kwargs.get("haircut_cost_usdt")
    if haircut_cost is None:
        kwargs["haircut_cost_usdt"] = 0.0
    else:
        haircut_invalid = isinstance(haircut_cost, bool) or not isinstance(
            haircut_cost, (int, float)
        )
        if not haircut_invalid:
            try:
                haircut_invalid = not math.isfinite(float(haircut_cost)) or float(
                    haircut_cost
                ) < 0.0
            except OverflowError:
                haircut_invalid = True
        if haircut_invalid:
            raise RobustnessInputError(
                f"'{_TRADES_FILE}' malformado: trade id={trade_id!r} tiene "
                f"haircut_cost_usdt={haircut_cost!r} (esperado: numero finito >= 0) "
                "— no se puede computar returns netos de haircut con un costo invalido."
            )
        kwargs["haircut_cost_usdt"] = float(haircut_cost)
    return Trade(**kwargs)


def _parse_equity_point(raw: dict) -> EquityPoint:
    kwargs = {field: raw.get(field) for field in _EQUITY_FIELDS}
    return EquityPoint(**kwargs)


def load_run(
    source_dir: str,
    capital_override: float | None = None,
    require_fidelity: bool = True,
) -> RunInputs:
    """Carga los tres artefactos de `source_dir` en un `RunInputs` tipado.

    Args:
        source_dir: ruta al directorio `results/nautilus_*/` con
            trades.json/metrics.json/equity.json.
        capital_override: usado como `initial_capital` si `metrics.json`
            no trae la key `"capital"`.
        require_fidelity: HARD-FAIL (fail-closed, default True) si
            `metrics.json` no trae `execution_mode == "nautilus_trade_fill"`
            y `validation_status == "VALIDATED"`, o si usa profundidad live-like
            o un proveedor depth explícito — sin este guard, un
            resultado de Cribado/compat podria alimentar un
            `robustness.json` "ROBUSTO" silenciosamente (judgment-day G2).
            Poner en `False` es un opt-out DELIBERADO, solo para call sites
            que ya corren su propio guardrail de fidelidad equivalente
            (ej. `wfo/fold_runner.py::run_segment`, que valida el mismo
            read-back con mensajes mas especificos justo despues).

    Raises:
        RobustnessInputError: si falta algun archivo requerido, esta
            malformado, no se puede resolver `initial_capital` por
            ninguna via, o (con `require_fidelity=True`) el run no viene
            de un Replay Nautilus VALIDATED.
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

    # G8 (LOW, judgment-day): initial_capital<=0 (from either metrics.json's
    # "capital" or --capital override) is not a valid basis for a returns
    # series — zero divides, negative silently sign-flips every return. Fail
    # loud here, before it reaches trade_returns downstream.
    if float(initial_capital) <= 0:
        raise RobustnessInputError(
            f"initial_capital debe ser > 0, recibido {initial_capital!r} "
            f"('{_METRICS_FILE}'['capital'] o --capital override) — no se puede "
            "computar una serie de returns con un capital inicial no positivo."
        )

    depth_provider = raw_metrics.get("depth_provider")
    depth_fidelity_error = None
    if isinstance(depth_provider, dict) and (
        depth_provider.get("provider") == "cryptohftdata"
        or depth_provider.get("fidelity") == "uncertified"
    ):
        depth_fidelity_error = "CryptoHFTData raw L2 — fidelity not certified."
    elif raw_metrics.get("depth_profile") == "live-like":
        depth_fidelity_error = "depth live-like top-N (approximation) is not fidelity evidence."
    elif "depth_provider" in raw_metrics:
        depth_fidelity_error = "explicit depth provider is not the default Replay source."

    if depth_fidelity_error is not None:
        if require_fidelity:
            raise RobustnessInputError(f"Fidelity guard failed: {depth_fidelity_error}")
        # Preserve provenance without passing an unearned VALIDATED claim downstream.
        if raw_metrics.get("validation_status") == "VALIDATED":
            raw_metrics = {**raw_metrics, "validation_status": "WARNING"}

    if require_fidelity:
        execution_mode = raw_metrics.get("execution_mode")
        if execution_mode != "nautilus_trade_fill":
            raise RobustnessInputError(
                f"Fidelity guard failed: '{_METRICS_FILE}' execution_mode={execution_mode!r}, "
                "expected 'nautilus_trade_fill' — un resultado de Cribado/compat no puede "
                "alimentar un reporte de robustez (design.md, fail-closed by default). "
                "Si este bypass es deliberado, llamar load_run(..., require_fidelity=False)."
            )
        validation_status = raw_metrics.get("validation_status")
        if validation_status != "VALIDATED":
            raise RobustnessInputError(
                f"Fidelity guard failed: '{_METRICS_FILE}' validation_status={validation_status!r}, "
                "expected 'VALIDATED' — un run WARNING/BLOCKED no puede alimentar un reporte "
                "de robustez (design.md, fail-closed by default). "
                "Si este bypass es deliberado, llamar load_run(..., require_fidelity=False)."
            )

    # _parse_trade returns None for a skipped EOD-synthetic row (see FIX A1(b)).
    trades = [t for t in (_parse_trade(raw) for raw in raw_trades) if t is not None]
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
