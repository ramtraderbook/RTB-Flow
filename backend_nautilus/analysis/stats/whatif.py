"""A5 — Escenarios what-if a nivel trade. Completamente determinista, SIN RNG.

Todos los escenarios son aritmetica pura sobre la lista de trades (design.md
§4d), sobre el PnL neto de haircut de ejecucion (WU3/H-c,
`returns.py::adjusted_pnl_net` — 0.0 en artefactos compat/legacy):
- `ex_worst`/`ex_best`: baseline menos el trade con el pnl ajustado min/max —
  "sobrevive el edge sin la fill mas afortunada/desafortunada?"
- `ex_top3_winners`: baseline menos los 3 pnl ajustados positivos mas grandes —
  test de concentracion.
- `high_fee`: recalcula el neto de cada trade como
  `pnl_gross - (entry_fee + exit_fee) * fee_multiplier - haircut_cost_usdt`,
  suma. El haircut NO se multiplica por `fee_multiplier` — ese factor es
  especifico del escenario de sensibilidad a fees de entry/exit, no al costo
  de ejecucion (slippage/latencia) que modela el haircut.
- `missed_signal`: dropea un stride deterministico (~`missed_fraction`) de
  trades por orden canonico, recalcula PnL ajustado — sin RNG, indice
  determinista.
"""

from __future__ import annotations

from backend_nautilus.analysis.contracts import Trade, WhatIfBlock
from backend_nautilus.analysis.returns import adjusted_pnl_net


def run_whatif(
    trades: list[Trade],
    fee_multiplier: float = 1.5,
    missed_fraction: float = 0.1,
) -> WhatIfBlock:
    """Calcula el bloque de escenarios what-if. Sin RNG — puramente determinista.

    Args:
        trades: lista de trades en orden canonico.
        fee_multiplier: multiplicador aplicado a `entry_fee + exit_fee` en el
            escenario high_fee (default 1.5x).
        missed_fraction: fraccion aproximada de trades a dropear (por stride
            deterministico) en el escenario missed_signal (default 10%).
    """
    baseline_pnl_net = float(sum(adjusted_pnl_net(t) for t in trades))

    if not trades:
        return WhatIfBlock(
            baseline_pnl_net=0.0,
            ex_worst_trade_pnl=0.0,
            ex_best_trade_pnl=0.0,
            ex_top3_winners_pnl=0.0,
            high_fee_pnl=0.0,
            high_fee_multiplier=float(fee_multiplier),
            missed_signal_pnl=0.0,
            missed_fraction=float(missed_fraction),
        )

    worst_trade = min(trades, key=lambda t: adjusted_pnl_net(t))
    best_trade = max(trades, key=lambda t: adjusted_pnl_net(t))
    ex_worst_trade_pnl = baseline_pnl_net - adjusted_pnl_net(worst_trade)
    ex_best_trade_pnl = baseline_pnl_net - adjusted_pnl_net(best_trade)

    top3_winners = sorted(
        (t for t in trades if adjusted_pnl_net(t) > 0),
        key=lambda t: adjusted_pnl_net(t),
        reverse=True,
    )[:3]
    ex_top3_winners_pnl = baseline_pnl_net - sum(adjusted_pnl_net(t) for t in top3_winners)

    high_fee_pnl = float(
        sum(
            t.pnl_gross - (t.entry_fee + t.exit_fee) * fee_multiplier - t.haircut_cost_usdt
            for t in trades
        )
    )

    # missed_signal: stride deterministico por orden canonico (indice, no RNG).
    # stride = round(1 / missed_fraction) -> ~missed_fraction de trades dropeados.
    n = len(trades)
    stride = max(1, round(1.0 / missed_fraction)) if missed_fraction > 0 else 0
    if stride > 0:
        dropped_indices = set(range(stride - 1, n, stride))
        missed_signal_pnl = float(
            sum(
                adjusted_pnl_net(t)
                for i, t in enumerate(trades)
                if i not in dropped_indices
            )
        )
    else:
        missed_signal_pnl = baseline_pnl_net

    return WhatIfBlock(
        baseline_pnl_net=baseline_pnl_net,
        ex_worst_trade_pnl=float(ex_worst_trade_pnl),
        ex_best_trade_pnl=float(ex_best_trade_pnl),
        ex_top3_winners_pnl=float(ex_top3_winners_pnl),
        high_fee_pnl=high_fee_pnl,
        high_fee_multiplier=float(fee_multiplier),
        missed_signal_pnl=missed_signal_pnl,
        missed_fraction=float(missed_fraction),
    )
