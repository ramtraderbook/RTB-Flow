"""Streaming trade statistics and day-level inference, not strategy approval."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import math

import numpy as np

from backend_nautilus.analysis.edge_scan.stats import (
    benjamini_hochberg as adjust_pvalues, normal_two_sided_p, wilson_interval,
)
from .simulation import Trade


def is_survivor(*, q, bh_q, design_mean, design_low, holdout_n, holdout_mean, holdout_pf, min_n):
    return (q <= bh_q and design_mean > 0 and design_low > 0 and
            holdout_n >= max(30, math.ceil(min_n/2)) and holdout_mean > 0 and holdout_pf > 1.1)


@lru_cache(maxsize=12)
def _weights(days: int, resamples: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.multinomial(days, np.full(days, 1/days), size=resamples).astype(float)


class TradeStats:
    """Keep exact chronology aggregates and one count/sum pair per active day."""
    __slots__ = ('days', 'n', 'gross', 'net', 'wins', 'profits', 'losses', 'equity', 'peak',
                 'drawdown', 'ambiguous', 'reasons', 'mfe', 'mae', 'partials')

    def __init__(self):
        self.days: dict[int, tuple[int,float]] = {}
        self.reasons = Counter()
        self.n = self.wins = self.ambiguous = self.partials = 0
        self.gross = self.net = self.profits = self.losses = self.equity = self.peak = 0.
        self.drawdown = self.mfe = self.mae = 0.

    def record(self, day: int, trade: Trade) -> None:
        self.n += 1
        self.wins += trade.net_bps > 0
        self.ambiguous += trade.ambiguous
        self.partials += trade.partial
        self.gross += trade.gross_bps
        self.net += trade.net_bps
        self.profits += max(0., trade.net_bps)
        self.losses += max(0., -trade.net_bps)
        self.equity += trade.net_r
        self.peak = max(self.peak, self.equity)
        self.drawdown = max(self.drawdown, self.peak-self.equity)
        self.mfe += trade.mfe_r
        self.mae += trade.mae_r
        self.reasons[trade.reason] += 1
        count, total = self.days.get(day, (0,0.))
        self.days[day] = count+1, total+trade.net_bps

    def summarize(self, min_n: int, resamples: int, seed: int,
                  extra_reasons: bool = False) -> dict:
        n = self.n
        lo, hi = wilson_interval(self.wins, n) if n else (None,None)
        p, ci_lo, ci_hi = 1., None, None
        if len(self.days) == 1:
            ci_lo = ci_hi = self.net/n
        elif self.days:
            counts, totals = np.array(list(self.days.values()), dtype=float).T
            weights = _weights(len(counts), resamples, seed)
            means = np.einsum('ij,j->i', weights, totals) / np.einsum('ij,j->i', weights, counts)
            ci_lo, ci_hi = map(float, np.quantile(means, [.025,.975]))
            if n >= min_n:
                deviation = float(means.std(ddof=1))
                # Identical day means provide no estimate of between-day noise.
                if deviation > 0 and ci_hi > ci_lo:
                    p = normal_two_sided_p(self.net/n, deviation)
        return {
            'n': n, 'active_days': len(self.days), 'mean_gross_bps': self.gross/n if n else None,
            'mean_net_bps': self.net/n if n else None, 'win_rate': self.wins/n if n else None,
            'win_ci_low': lo, 'win_ci_high': hi, 'pf': ((self.profits/self.losses if self.losses else
                                                      math.inf if self.profits else 0.) if n else None),
            'ci_low': ci_lo, 'ci_high': ci_hi, 'p': p, 'max_drawdown_r': self.drawdown if n else None,
            'ambiguous': self.ambiguous, 'ambiguous_share': self.ambiguous/n if n else None,
            'partial_count': self.partials, 'mfe_r': self.mfe/n if n else None, 'mae_r': self.mae/n if n else None,
            **{f'exit_{r}': self.reasons[r] for r in (
                ('stop', 'target', 'breakeven', 'timeout') +
                (('invalidation', 'trailing_stop', 'session_close') if extra_reasons else ()))},
        }