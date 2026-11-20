"""
FitnessEvaluator — Evaluador de fitness para RTB-Flow v1.0 Paso 7

Recibe el output de un backtest (metricas + equity curve + trades) y:
1. Calcula metricas adicionales que BacktestMetrics no provee
2. Calcula un fitness score compuesto para ranking
3. Aplica filtros eliminatorios (pass/fail)
4. Retorna un FitnessResult con todo consolidado

Mapeo desde BacktestMetrics.calculate():
  total_pnl_haircut (si presente) → net_profit; si no, total_pnl → net_profit
      (NATIVE runs con execution haircut mergeado escriben total_pnl_haircut en
      metrics.json — ver docs/ADR/ y backend_nautilus/backtest/metrics.py. Cribado
      cache y compat NO tienen esa key → fallback a total_pnl, byte-idéntico al
      comportamiento previo. Cuando se usa el haircut, avg_trade_pnl se recalcula
      net_profit/total_trades para no quedar inconsistente con el avg_trade crudo
      del dict.)
  profit_factor_haircut (si presente) → profit_factor; si no, profit_factor → profit_factor
      (WU2 fidelity fix H-a: mismo patrón prefer-with-fallback que net_profit.
      profit_factor alimenta DOS consumidores — el término pf_score del
      fitness_score compuesto ~25% del peso, y el filtro eliminatorio
      min_profit_factor — así que ambos quedan haircut-aware en runs NATIVE.)
  max_drawdown_pct       → max_drawdown_pct (BacktestMetrics lo guarda POSITIVO → se niega)
  max_drawdown_abs       → usado internamente para ret_dd_ratio
  total_trades           → total_trades
  win_rate_haircut (si presente) → win_rate; si no, win_rate → win_rate
      (fill-fidelity R4 fix: prefer-with-fallback, mismo patron que
      net_profit/profit_factor. win_rate alimenta el reporte Y el filtro
      eliminatorio min_win_rate -- haircut puede convertir ganadores chicos
      en perdedores, asi que el filtro debe ser haircut-aware en runs NATIVE.)
  avg_trade              → avg_trade_pnl
  max_consecutive_losses → max_consecutive_losses
  avg_win / avg_loss     → payout_ratio (avg_loss es negativo en BacktestMetrics)
  sharpe_ratio_haircut (si presente) → sharpe; si no, sharpe_ratio → sharpe (solo
      display/report, no entra al fitness_score compuesto ni a ningún filtro)
  sortino_ratio_haircut (si presente) → sortino; si no, sortino_ratio → sortino (idem, solo display)
  avg_duration_seconds   → avg_duration_minutes (÷60)

  DEUDA DECLARADA (residual honesto, WU2, corregido fill-fidelity R4): ret_dd_ratio
  (30% del fitness_score, vía rdr_score) usa net_profit (YA haircut-aware) pero
  divide por max_dd_abs — que sigue RAW — y stag_score/dd_score (45% combinado
  del peso: 25% anti-stagnation + 20% anti-drawdown) derivan de
  max_dd_pct/equity_curve, también RAW.

  CORRECCIÓN (R4 — la formulación previa era matemáticamente FALSA): con un
  costo de haircut acumulado c(t) NO decreciente, el drawdown verdadero
  haircut-adjusted DD_adj(t) >= DD_raw(t) para CUALQUIER prefijo (el drawdown
  crudo SUBESTIMA el drawdown real post-haircut, nunca lo sobreestima). Por lo
  tanto dd_score/stag_score/el denominador de ret_dd_ratio, que usan la equity
  curve RAW, son OPTIMISTAS respecto de un cálculo completamente
  haircut-adjusted — NO "conservadores/nunca optimistas" como decía esta nota
  antes. SÍ son más bajos que pre-R4 (los numeradores ahora son
  haircut-aware), pero eso es "conservador vs. el status quo anterior", no
  "conservador en términos absolutos". El residual queda ACOTADO (el costo de
  haircut es chico relativo al notional en la mayoría de los casos) pero es
  real y no se cierra acá: sintetizar una equity curve haircut-adjusted
  requeriría alinear el costo por-trade (`execution_haircut_per_trade`, una
  fila por TRADE) contra los equity snapshots del ledger nativo
  (`_native_ledger.equity_snapshots`, potencialmente varios snapshots por
  trade en un TP1 parcial) sin tocar la contabilidad ya auditada — evaluado
  en fill-fidelity R4 y NO implementado por no quedar limpiamente aditivo;
  ver docs/NAUTILUS_BACKTESTER_USAGE.md para el detalle. Cribado/compat runs
  no tienen ninguna key *_haircut → comportamiento byte-idéntico al previo a
  WU1/WU2 (misma garantía de siempre).
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

import numpy as np


LLM_FITNESS_TARGET_DEFAULTS = {
    "min_pf": 1.0, "max_dd": 15.0, "min_trades": 10,
    "min_win_rate": 40.0, "max_consec_loss": 15, "min_avg_pnl": 0.0,
    "min_avg_pnl_enabled": True, "max_stagnation": 30.0, "min_payout": 0.0,
}


def effective_llm_fitness_targets(targets: dict | None) -> dict:
    """Resuelve los umbrales efectivos del LLM sin modificar los defaults AUTO."""
    targets = targets or {}
    return {
        key: (targets.get(key) is not False if key == "min_avg_pnl_enabled"
              else type(default)(targets.get(key, default)))
        for key, default in LLM_FITNESS_TARGET_DEFAULTS.items()
    }


# ─── Dataclasses ──────────────────────────────────────────────────────────────


@dataclass
class FitnessFilters:
    """Filtros eliminatorios configurables desde el frontend."""

    min_profit_factor: float = 1.0
    max_drawdown_pct: float = 15.0      # valor positivo; se compara con abs(dd)
    min_trades: int = 30
    min_win_rate: float = 40.0          # porcentaje (0–100)
    max_consecutive_losses: int = 15
    min_avg_trade_pnl: float = 0.0      # en USDT; breakeven minimo
    max_stagnation_pct: float = 30.0    # % del periodo sin new equity high
    min_payout_ratio: float = 0.0       # avg_win / abs(avg_loss); 0 = sin filtro
    min_avg_trade_pnl_enabled: bool = True  # False = sin filtro; omitido conserva contrato


@dataclass
class FitnessResult:
    """Resultado completo de la evaluacion de fitness de una estrategia."""

    strategy_name: str

    # ── Metricas existentes (de BacktestMetrics) ──────────────────────────────
    net_profit: float
    profit_factor: float
    max_drawdown_pct: float             # negativo (ej: -5.2)
    total_trades: int
    win_rate: float
    avg_trade_pnl: float
    max_consecutive_losses: int
    payout_ratio: float                 # avg_win / abs(avg_loss)
    sharpe: float
    sortino: float
    avg_duration_minutes: float

    # ── Metricas nuevas (calculadas por FitnessEvaluator) ────────────────────
    ret_dd_ratio: float                 # net_profit / abs(max_drawdown_abs)
    stagnation_pct: float               # % de puntos sin new equity high (0–100)
    stability: float                    # R² regresion lineal equity curve (0–1)

    # ── Score compuesto ───────────────────────────────────────────────────────
    fitness_score: float                # 0.0–1.0 teorico; >0.6 bueno, >0.8 excelente

    # ── Filtros ───────────────────────────────────────────────────────────────
    passes_filters: bool
    filter_failures: list[str]          # vacia si pasa todos los filtros

    # ── Metadata ──────────────────────────────────────────────────────────────
    backtest_mode: str                  # "fast" | "precise" | "full"
    period_days: int

    # ── Payload adicional (populado por GeneratorEngine, no por evaluate()) ───
    direction: str = ""                 # "LONG" | "SHORT"
    yaml_content: str = ""             # YAML completo de la estrategia
    equity_curve: list = field(default_factory=list)  # [{timestamp, equity, ...}]
    exit_reasons_summary: dict = field(default_factory=dict)  # {reason: {count, win_rate, total_pnl}}
    trades: list = field(default_factory=list)  # lista de SimulatedTrade.to_dict() para persistencia
    # ── Engine tag ────────────────────────────────────────────────────────────
    result_class: str = "LEGACY"  # "LEGACY" | "SCREENING"; SCREENING = Nautilus-native cache eval
    # ── Wipeout honesty flag (B4) — FIX B3 threading ──────────────────────────
    # True if the account was liquidated (equity floored) during the backtest.
    # Sourced from the Nautilus metrics dict; surfaced in fitness_json so the UI
    # can flag a wiped-out run distinctly from a merely-bad drawdown. Default False.
    liquidated: bool = False
    # ── Haircut ranking flag (fidelity fix H1/H2/WU2) ─────────────────────────
    # True when net_profit (and avg_trade_pnl) were sourced from
    # metrics["total_pnl_haircut"] instead of raw metrics["total_pnl"]. Only
    # NATIVE (Replay Nautilus) runs emit total_pnl_haircut; Cribado cache/compat
    # runs never set this. Default False for auditability.
    # WU2 (H-a/H-b): profit_factor/sharpe/sortino/win_rate now ALSO prefer
    # their *_haircut counterparts when present, but the gating is NOT
    # identical to total_pnl_haircut's: in scripts/run_backtest_nautilus.py's
    # native-mode merge, total_pnl_haircut/total_pnl_pct_haircut are emitted
    # unconditionally (even at --slippage-pct 0), while profit_factor_haircut/
    # win_rate_haircut/sharpe_ratio_haircut/sortino_ratio_haircut are gated on
    # BOTH slippage_pct>0 AND a non-empty scored-row list. At slippage 0 the
    # two bases are numerically equal anyway (haircut cost is 0), so this
    # flag stays a faithful (if not byte-literal) summary of "was ANY ranking
    # metric haircut-adjusted this run".
    # ret_dd_ratio/stag_score/dd_score stay RAW by design — see module docstring
    # "DEUDA DECLARADA" for the honest residual.
    haircut_applied: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serializa a dict con floats redondeados a 4 decimales."""
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, float) and not (v != v):   # no tocar NaN
                d[k] = round(v, 4)
        return d


# ─── Clase principal ──────────────────────────────────────────────────────────


class FitnessEvaluator:
    """Evalua fitness de estrategias basandose en resultados de backtest."""

    def __init__(self, filters: FitnessFilters | None = None) -> None:
        self.filters = filters or FitnessFilters()

    # ── Interfaz publica ──────────────────────────────────────────────────────

    def evaluate(
        self,
        strategy_name: str,
        metrics: dict,
        equity_curve: list[dict],
        trades: list,
        backtest_mode: str = "fast",
        period_days: int = 69,
    ) -> FitnessResult:
        """Evalua una estrategia y retorna FitnessResult completo.

        Args:
            strategy_name: Nombre de la estrategia evaluada.
            metrics:        Output de BacktestMetrics.calculate().
            equity_curve:   Lista de dicts {timestamp, equity, peak, drawdown_pct, pnl_net}.
            trades:         Lista de SimulatedTrade (solo se usa si metrics esta vacio).
            backtest_mode:  "fast" | "precise" | "full".
            period_days:    Duracion del periodo de backtest en dias.
        """
        # ── Mapear metricas existentes ────────────────────────────────────────
        # H1 fidelity fix: preferir el PnL haircut-adjusted (NATIVE runs) sobre
        # el raw. Cribado/compat no emiten total_pnl_haircut → fallback a
        # total_pnl (byte-idéntico al comportamiento previo).
        haircut_applied = "total_pnl_haircut" in metrics
        net_profit = float(
            metrics.get("total_pnl_haircut", metrics.get("total_pnl", 0.0))
        )
        # WU2 fidelity fix H-a: prefer-with-fallback, same pattern as net_profit
        # above. Drives BOTH the pf_score term of fitness_score AND the
        # min_profit_factor eliminatory filter. Cribado/compat lack
        # profit_factor_haircut → falls back to raw profit_factor, unchanged.
        profit_factor = float(
            metrics.get("profit_factor_haircut", metrics.get("profit_factor", 0.0))
        )

        # BacktestMetrics guarda max_drawdown_pct como POSITIVO → negarlo
        max_dd_pct = -abs(float(metrics.get("max_drawdown_pct", 0.0)))
        max_dd_abs = float(metrics.get("max_drawdown_abs", 0.0))

        total_trades = int(metrics.get("total_trades", 0))
        # fill-fidelity R4 fix (JD Judge A, WARNING): prefer-with-fallback,
        # same pattern as net_profit/profit_factor above. win_rate feeds BOTH
        # the reported win_rate AND the eliminatory min_win_rate filter below
        # -- without this, a native strategy that flips small winners to
        # losers under haircut could pass min_win_rate on the optimistic raw
        # WR. Cribado/compat lack win_rate_haircut -> falls back to raw
        # win_rate, unchanged.
        win_rate = float(metrics.get("win_rate_haircut", metrics.get("win_rate", 0.0)))

        # avg_trade es total_pnl / total_trades (ya calculado en BacktestMetrics).
        # Si se uso el haircut, recalcular para no quedar inconsistente con
        # net_profit (el avg_trade crudo del dict sigue siendo raw-PnL-based).
        if haircut_applied and total_trades > 0:
            avg_trade_pnl = net_profit / total_trades
        else:
            avg_trade_pnl = float(metrics.get("avg_trade", 0.0))
        max_consec_losses = int(metrics.get("max_consecutive_losses", 0))

        # WU2 fidelity fix H-b: report-only display fields, prefer-with-fallback.
        # Neither feeds fitness_score nor any eliminatory filter today.
        sharpe = float(
            metrics.get("sharpe_ratio_haircut", metrics.get("sharpe_ratio", 0.0))
        )
        sortino = float(
            metrics.get("sortino_ratio_haircut", metrics.get("sortino_ratio", 0.0))
        )

        avg_dur_min = float(metrics.get("avg_duration_seconds", 0.0)) / 60.0

        # payout_ratio: avg_win / abs(avg_loss)
        # avg_loss en BacktestMetrics es NEGATIVO (ej: -1.5)
        avg_win = float(metrics.get("avg_win", 0.0))
        avg_loss = float(metrics.get("avg_loss", 0.0))
        payout_ratio = self._calc_payout(avg_win, avg_loss)

        # ── Metricas nuevas ───────────────────────────────────────────────────
        ret_dd_ratio = self._calc_ret_dd_ratio(net_profit, max_dd_abs)
        stagnation_pct = self._calc_stagnation(equity_curve)
        stability = self._calc_stability(equity_curve)

        # ── Fitness score ─────────────────────────────────────────────────────
        # Bug fix: con pocos trades, dd_score artificialmente vale ~1.0 (porque
        # |DD|=0 con 0-2 trades → 1 - 0/50 = 1.0), generando fitness=0.20 sin
        # edge real. Eso contaminaba best_fitness y no_improvement_count del
        # loop adaptativo. Si la estrategia no llega al mínimo estadístico
        # (`min_trades` filter) → fitness=0.0 directo. Sin volumen estadístico
        # NO hay edge medible, no importa que el solo trade haya sido ganador.
        if total_trades < self.filters.min_trades:
            fitness_score = 0.0
        else:
            fitness_score = self._calc_fitness_score(
                ret_dd_ratio=ret_dd_ratio,
                profit_factor=profit_factor,
                stagnation_pct=stagnation_pct,
                max_dd_pct=max_dd_pct,
            )

        # ── Construir resultado y aplicar filtros ─────────────────────────────
        result = FitnessResult(
            strategy_name=strategy_name,
            net_profit=net_profit,
            profit_factor=profit_factor,
            max_drawdown_pct=max_dd_pct,
            total_trades=total_trades,
            win_rate=win_rate,
            avg_trade_pnl=avg_trade_pnl,
            max_consecutive_losses=max_consec_losses,
            payout_ratio=payout_ratio,
            sharpe=sharpe,
            sortino=sortino,
            avg_duration_minutes=avg_dur_min,
            ret_dd_ratio=ret_dd_ratio,
            stagnation_pct=stagnation_pct,
            stability=stability,
            fitness_score=fitness_score,
            passes_filters=False,       # se actualiza justo abajo
            filter_failures=[],
            backtest_mode=backtest_mode,
            period_days=period_days,
            # FIX B3: thread the wipeout flag from the metrics dict (default False
            # if the engine did not emit it) so it reaches fitness_json → the UI.
            liquidated=bool(metrics.get("liquidated", False)),
            haircut_applied=haircut_applied,
        )

        passes, failures = self._check_filters(result)
        result.passes_filters = passes
        result.filter_failures = failures

        return result

    # ── Metricas nuevas ───────────────────────────────────────────────────────

    def _calc_payout(self, avg_win: float, avg_loss: float) -> float:
        """avg_win / abs(avg_loss). avg_loss es negativo en BacktestMetrics."""
        if avg_loss == 0.0:
            return float("inf") if avg_win > 0 else 0.0
        return avg_win / abs(avg_loss)

    def _calc_ret_dd_ratio(self, net_profit: float, max_dd_abs: float) -> float:
        """Return / Max Drawdown ratio (en dolares). Si DD es 0, retorna 0."""
        if max_dd_abs <= 0.0:
            return 0.0
        return net_profit / max_dd_abs

    def _calc_stagnation(self, equity_curve: list[dict]) -> float:
        """% de puntos del equity curve que NO establecen un nuevo equity high.

        Recorre cronologicamente. Cada punto que NO supera el maximo historico
        hasta ese momento contribuye al conteo de estancamiento.

        Inicializa el running_high en -inf para que el primer punto siempre
        cuente como new high (y no sea penalizado).

        Retorna 0–100. Si equity_curve < 2 puntos retorna 100.0.
        """
        if len(equity_curve) < 2:
            return 100.0

        running_high = float("-inf")
        stagnant_count = 0

        for point in equity_curve:
            eq = point["equity"]
            if eq > running_high:
                running_high = eq
            else:
                stagnant_count += 1

        return stagnant_count / len(equity_curve) * 100.0

    def _calc_stability(self, equity_curve: list[dict]) -> float:
        """R² de la regresion lineal de la equity curve.

        Mide que tan 'recta' es la curva de equity:
          R² = 1.0  → crecimiento perfectamente lineal (excelente)
          R² > 0.9  → muy consistente
          R² < 0.5  → equity erratica o revertida
          R² = 0.0  → sin correlacion lineal

        Si equity_curve < 3 puntos retorna 0.0.
        Clampea a [0.0, 1.0] (puede ser negativo si la linea ajustada es peor que
        la media — eso equivale a performance peor que 'no hacer nada').
        """
        if len(equity_curve) < 3:
            return 0.0

        y = np.array([p["equity"] for p in equity_curve], dtype=float)
        x = np.arange(len(y), dtype=float)

        try:
            coeffs = np.polyfit(x, y, 1)
            y_hat = np.polyval(coeffs, x)

            ss_res = float(np.sum((y - y_hat) ** 2))
            ss_tot = float(np.sum((y - np.mean(y)) ** 2))

            if ss_tot == 0.0:
                # Equity perfectamente plana: R² = 1 tecnico (no crece pero tampoco cae)
                return 1.0

            r2 = 1.0 - ss_res / ss_tot
            return float(max(0.0, min(1.0, r2)))

        except Exception:
            return 0.0

    # ── Fitness score compuesto ───────────────────────────────────────────────

    def _calc_fitness_score(
        self,
        ret_dd_ratio: float,
        profit_factor: float,
        stagnation_pct: float,
        max_dd_pct: float,
    ) -> float:
        """Score compuesto 0.0–1.0 para ranking.

        Pesos:
          30% — Return/DD ratio  (norm. 0→1, cap en 10)
          25% — Profit Factor    (norm. 0→1, cap en 5)
          25% — Anti-stagnacion  (1 - stagnation% / 100)
          20% — Anti-drawdown    (1 - |DD%| / 50)

        Practica: >0.6 bueno, >0.8 excelente.
        """
        rdr_score = min(max(ret_dd_ratio, 0.0), 10.0) / 10.0
        pf_score = min(max(profit_factor, 0.0), 5.0) / 5.0
        stag_score = 1.0 - stagnation_pct / 100.0
        dd_score = 1.0 - min(abs(max_dd_pct), 50.0) / 50.0

        fitness = (
            rdr_score * 0.30
            + pf_score * 0.25
            + stag_score * 0.25
            + dd_score * 0.20
        )
        return round(float(max(0.0, min(1.0, fitness))), 4)

    # ── Filtros eliminatorios ─────────────────────────────────────────────────

    def _check_filters(self, result: FitnessResult) -> tuple[bool, list[str]]:
        """Aplica filtros eliminatorios. Retorna (passes, lista de failures)."""
        failures: list[str] = []
        f = self.filters

        if result.profit_factor < f.min_profit_factor:
            failures.append(
                f"PF {result.profit_factor:.2f} < {f.min_profit_factor}"
            )
        if abs(result.max_drawdown_pct) > f.max_drawdown_pct:
            failures.append(
                f"DD {result.max_drawdown_pct:.1f}% > -{f.max_drawdown_pct}%"
            )
        if result.total_trades < f.min_trades:
            failures.append(
                f"Trades {result.total_trades} < {f.min_trades}"
            )
        if result.win_rate < f.min_win_rate:
            failures.append(
                f"WR {result.win_rate:.1f}% < {f.min_win_rate}%"
            )
        if result.max_consecutive_losses > f.max_consecutive_losses:
            failures.append(
                f"ConsecLoss {result.max_consecutive_losses} > {f.max_consecutive_losses}"
            )
        if f.min_avg_trade_pnl_enabled and result.avg_trade_pnl < f.min_avg_trade_pnl:
            failures.append(
                f"AvgTrade ${result.avg_trade_pnl:.4f} < ${f.min_avg_trade_pnl}"
            )
        if result.stagnation_pct > f.max_stagnation_pct:
            failures.append(
                f"Stagnation {result.stagnation_pct:.1f}% > {f.max_stagnation_pct}%"
            )
        if f.min_payout_ratio > 0 and result.payout_ratio < f.min_payout_ratio:
            failures.append(
                f"Payout {result.payout_ratio:.2f} < {f.min_payout_ratio}"
            )

        return (len(failures) == 0, failures)


# ─── Tests ────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import math

    print("=" * 60)
    print("FitnessEvaluator - Tests")
    print("=" * 60)

    evaluator = FitnessEvaluator()

    # ── Test 1: Estrategia buena (debe pasar filtros) ─────────────────────────
    print("\n[TEST 1] Estrategia buena (debe pasar filtros)")

    good_metrics = {
        "total_pnl": 45.0,
        "profit_factor": 1.5,
        "max_drawdown_pct": 8.0,        # positivo en BacktestMetrics
        "max_drawdown_abs": 40.0,
        "total_trades": 50,
        "win_rate": 55.0,
        "avg_trade": 0.9,
        "max_consecutive_losses": 5,
        "avg_win": 2.5,
        "avg_loss": -1.2,               # negativo en BacktestMetrics
        "sharpe_ratio": 1.2,
        "sortino_ratio": 1.8,
        "avg_duration_seconds": 1200.0,
    }

    # Equity curve deterministica — crece con pequeñas correcciones cada 10 puntos
    good_equity: list[dict] = []
    equity_val = 500.0
    peak_val = equity_val
    for i in range(100):
        delta = -0.3 if (i % 10 == 7) else 0.6
        equity_val += delta
        peak_val = max(peak_val, equity_val)
        dd = (equity_val - peak_val) / peak_val * 100
        good_equity.append({
            "timestamp": i * 3600_000,
            "equity": equity_val,
            "peak": peak_val,
            "drawdown_pct": dd,
            "pnl_net": delta,
        })

    r_good = evaluator.evaluate(
        strategy_name="test_bueno",
        metrics=good_metrics,
        equity_curve=good_equity,
        trades=[],
        backtest_mode="precise",
        period_days=69,
    )

    print(f"  net_profit:        ${r_good.net_profit:.2f}")
    print(f"  profit_factor:     {r_good.profit_factor:.2f}")
    print(f"  max_dd_pct:        {r_good.max_drawdown_pct:.1f}%")
    print(f"  win_rate:          {r_good.win_rate:.1f}%")
    print(f"  avg_trade_pnl:     ${r_good.avg_trade_pnl:.4f}")
    print(f"  ret_dd_ratio:      {r_good.ret_dd_ratio:.2f}")
    print(f"  stagnation_pct:    {r_good.stagnation_pct:.1f}%")
    print(f"  stability (R2):    {r_good.stability:.4f}")
    print(f"  payout_ratio:      {r_good.payout_ratio:.2f}")
    print(f"  fitness_score:     {r_good.fitness_score:.4f}")
    print(f"  passes_filters:    {r_good.passes_filters}")
    if r_good.filter_failures:
        print(f"  failures:          {r_good.filter_failures}")

    assert r_good.passes_filters, f"[FAIL] Debia pasar filtros: {r_good.filter_failures}"
    assert r_good.max_drawdown_pct < 0, "[FAIL] max_drawdown_pct debe ser negativo"
    assert 0.0 < r_good.stability <= 1.0, f"[FAIL] stability fuera de rango: {r_good.stability}"
    assert 0.0 <= r_good.fitness_score <= 1.0
    print("[OK] passes_filters == True, metricas en rango")

    # ── Test 2: Estrategia mala (debe fallar varios filtros) ──────────────────
    print("\n[TEST 2] Estrategia mala (debe fallar filtros: PF, DD, Trades, WR, AvgTrade, Stagnation)")

    bad_metrics = {
        "total_pnl": -10.0,
        "profit_factor": 0.5,
        "max_drawdown_pct": 25.0,       # positivo en BacktestMetrics
        "max_drawdown_abs": 125.0,
        "total_trades": 20,             # < min_trades=30
        "win_rate": 30.0,               # < min_win_rate=40
        "avg_trade": -0.5,              # < min_avg_trade_pnl=0
        "max_consecutive_losses": 10,
        "avg_win": 1.0,
        "avg_loss": -1.5,
        "sharpe_ratio": -0.5,
        "sortino_ratio": -0.3,
        "avg_duration_seconds": 3600.0,
    }

    # Equity curve que nunca sube (solo baja)
    bad_equity: list[dict] = []
    eq = 500.0
    for i in range(50):
        eq -= 0.25
        bad_equity.append({
            "timestamp": i * 3600_000,
            "equity": eq,
            "peak": 500.0,
            "drawdown_pct": (eq - 500.0) / 500.0 * 100,
            "pnl_net": -0.25,
        })

    r_bad = evaluator.evaluate(
        strategy_name="test_malo",
        metrics=bad_metrics,
        equity_curve=bad_equity,
        trades=[],
        backtest_mode="fast",
        period_days=69,
    )

    print(f"  profit_factor:   {r_bad.profit_factor:.2f}")
    print(f"  max_dd_pct:      {r_bad.max_drawdown_pct:.1f}%")
    print(f"  total_trades:    {r_bad.total_trades}")
    print(f"  win_rate:        {r_bad.win_rate:.1f}%")
    print(f"  avg_trade_pnl:   ${r_bad.avg_trade_pnl:.4f}")
    print(f"  stagnation_pct:  {r_bad.stagnation_pct:.1f}%")
    print(f"  fitness_score:   {r_bad.fitness_score:.4f}")
    print(f"  passes_filters:  {r_bad.passes_filters}")
    print(f"  filter_failures: {r_bad.filter_failures}")

    assert not r_bad.passes_filters, "[FAIL] No debia pasar filtros"
    expected_keywords = ["PF", "DD", "Trades", "WR", "AvgTrade", "Stagnation"]
    for kw in expected_keywords:
        found = any(kw.lower() in f.lower() for f in r_bad.filter_failures)
        assert found, f"[FAIL] Esperaba failure con '{kw}', failures={r_bad.filter_failures}"
    print(f"[OK] passes_filters == False con {len(r_bad.filter_failures)} failures")

    # ── Test 3: Stability de equity perfectamente lineal (~1.0) ──────────────
    print("\n[TEST 3] Stability de equity lineal perfecta (debe ser ~1.0)")

    linear_curve = [
        {
            "timestamp": i,
            "equity": 500.0 + i * 1.0,
            "peak": 500.0 + i,
            "drawdown_pct": 0.0,
        }
        for i in range(50)
    ]
    stab = evaluator._calc_stability(linear_curve)
    print(f"  stability (lineal perfecta): {stab:.6f}")
    assert stab > 0.999, f"[FAIL] Esperaba ~1.0, obtuvo {stab}"
    print("[OK] stability ~1.0")

    # ── Test 4: Stagnation de equity que nunca sube (~100%) ───────────────────
    print("\n[TEST 4] Stagnation de equity que nunca sube (debe ser ~100%)")

    declining_curve = [
        {
            "timestamp": i,
            "equity": 500.0 - i * 0.5,
            "peak": 500.0,
            "drawdown_pct": -i * 0.1,
        }
        for i in range(50)
    ]
    stag = evaluator._calc_stagnation(declining_curve)
    print(f"  stagnation (siempre baja): {stag:.1f}%")
    # El primer punto siempre es new high (running_high=-inf), el resto son 49 puntos estancados
    expected = (50 - 1) / 50 * 100  # 98%
    assert stag >= 97.0, f"[FAIL] Esperaba ~{expected:.0f}%, obtuvo {stag:.1f}%"
    print("[OK] stagnation ~98%+")

    # ── Test 5: Stagnation de equity que siempre sube (0%) ────────────────────
    print("\n[TEST 5] Stagnation de equity siempre creciente (debe ser 0%)")

    rising_curve = [
        {
            "timestamp": i,
            "equity": 500.0 + i * 1.0,
            "peak": 500.0 + i,
            "drawdown_pct": 0.0,
        }
        for i in range(50)
    ]
    stag2 = evaluator._calc_stagnation(rising_curve)
    print(f"  stagnation (siempre sube): {stag2:.1f}%")
    assert stag2 == 0.0, f"[FAIL] Esperaba 0%, obtuvo {stag2:.1f}%"
    print("[OK] stagnation == 0%")

    # ── Test 6: to_dict() serializable ────────────────────────────────────────
    print("\n[TEST 6] to_dict() retorna dict serializable")
    d = r_good.to_dict()
    assert isinstance(d, dict), "[FAIL] to_dict() no es dict"
    assert "fitness_score" in d and "filter_failures" in d and "strategy_name" in d
    assert isinstance(d["fitness_score"], float)
    assert isinstance(d["filter_failures"], list)
    print(f"[OK] to_dict() retorna {len(d)} campos, fitness_score={d['fitness_score']}")

    # ── Test 7: Filtros custom (payout_ratio) ─────────────────────────────────
    print("\n[TEST 7] Filtro payout_ratio activo")
    strict_filters = FitnessFilters(min_payout_ratio=3.0)  # payout >= 3x
    strict_evaluator = FitnessEvaluator(filters=strict_filters)
    r_strict = strict_evaluator.evaluate(
        strategy_name="test_payout",
        metrics=good_metrics,   # payout = 2.5/1.2 = 2.08 → falla
        equity_curve=good_equity,
        trades=[],
    )
    payout_fail = any("Payout" in f for f in r_strict.filter_failures)
    assert payout_fail, f"[FAIL] Esperaba fallo en payout, failures={r_strict.filter_failures}"
    print(f"[OK] Payout {r_strict.payout_ratio:.2f} < 3.0 -> filtro rechaza correctamente")

    print("\n[DONE] Todos los tests pasaron.")
