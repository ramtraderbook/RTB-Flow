"""Conservative OHLC execution; one independent position per setup/exit pair."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import product
import math

import numpy as np


@dataclass(frozen=True, slots=True)
class ExitConfig:
    stop_atr: float
    target_r: float
    timeout_minutes: int
    partial: bool


def exit_grid(tf: int) -> tuple[ExitConfig, ...]:
    hours = (1, 2, 6) if tf == 5 else (2, 6, 12)
    return tuple(ExitConfig(s, t, 60*h, p) for s, t, h, p in product(
        (1., 1.5, 2.), (1., 1.5, 2., 3.), hours, (False, True)))


@dataclass(frozen=True, slots=True)
class Trade:
    entry: float
    exit_index: int
    reason: str
    ambiguous: bool
    partial: bool
    gross_bps: float
    net_bps: float
    net_r: float
    mfe_r: float
    mae_r: float


class _Path:
    def __init__(self, bars: np.ndarray, start: int, side: int, limit: int):
        self.side = side
        self.start = start
        self.entry = float(bars[start, 0])
        bars = bars[start:start+limit]
        gaps = np.flatnonzero(~np.isfinite(bars[:, 0]))
        self.gap = bool(len(gaps))
        self.bars = bars[:int(gaps[0])] if self.gap else bars
        self.fav = side * self.bars[:, 1 if side == 1 else 2]
        self.adv = side * self.bars[:, 2 if side == 1 else 1]
        self.best = np.maximum.accumulate(self.fav)
        self.worst = np.maximum.accumulate(-self.adv)
        self._remainders: dict[int, tuple[int, np.ndarray]] = {}

    def run(self, atr: float, cfg: ExitConfig, cost: float, cap: float | None) -> tuple[Trade | None, str]:
        n = len(self.bars)
        origin = self.side * self.entry
        risk = atr * cfg.stop_atr
        stop_level = origin - risk
        target_level = origin + risk * cfg.target_r
        if cap is not None:
            structural_target = self.side * cap
            if structural_target < target_level:
                return None, 'invalid_levels'
            target_level = structural_target
        if target_level <= origin or stop_level * self.side <= 0 or target_level * self.side <= 0:
            return None, 'invalid_levels'
        partial_level = origin + risk
        partial_enabled = cfg.partial and partial_level < target_level
        limit = cfg.timeout_minutes - 1
        stop = int(self.worst.searchsorted(-stop_level))
        target = int(self.best.searchsorted(partial_level if partial_enabled else target_level))
        ambiguous = stop == target and stop < n and stop <= limit
        took_partial = False
        mfe_floor = 0.
        if stop <= target and stop < n and stop <= limit:
            i, reason = stop, 'stop'
            fill = min(stop_level, self.side * self.bars[i, 0])
        elif target < n and target <= limit:
            if not partial_enabled:
                i, reason, fill = target, 'target', target_level
            else:
                took_partial = True
                mfe_floor = risk
                # The original stop takes priority. Once TP1 fills, the new stop
                # is evaluated on the same OHLC conservatively, at BE (not open).
                if target not in self._remainders:
                    hits = np.flatnonzero(self.adv[target:] <= origin)
                    be = target + int(hits[0]) if len(hits) else n
                    self._remainders[target] = be, np.maximum.accumulate(self.fav[target:])
                be, best_after = self._remainders[target]
                tp2 = target + int(best_after.searchsorted(target_level))
                ambiguous |= be == tp2 and be < n and be <= limit
                if be <= tp2 and be < n and be <= limit:
                    i, reason = be, 'breakeven'
                    fill = origin if i == target else min(origin, self.side * self.bars[i, 0])
                elif tp2 < n and tp2 <= limit:
                    i, reason, fill = tp2, 'target', target_level
                elif limit < n:
                    i, reason, fill = limit, 'timeout', self.side * self.bars[limit, 3]
                else:
                    return None, 'missing_path' if self.gap else 'window_end'
        elif limit < n:
            i, reason, fill = limit, 'timeout', self.side * self.bars[limit, 3]
        else:
            return None, 'missing_path' if self.gap else 'window_end'

        move = float(fill - origin)
        gross = (.5*risk + .5*move) if took_partial else move
        bps = gross / self.entry * 10_000
        # When order is unknown, do not credit excursions after the terminal fill.
        extreme_end = i if reason == 'timeout' else i - 1
        mfe = max(0., mfe_floor, move)
        mae = max(0., -move)
        if extreme_end >= 0:
            mfe = max(mfe, float(self.best[extreme_end] - origin))
            mae = max(mae, float(self.worst[extreme_end] + origin))
        net = bps - cost
        trade = Trade(self.entry, self.start+i, reason, ambiguous, took_partial, bps, net,
                      net*self.entry / (10_000*risk), mfe/risk, mae/risk)
        return trade, ''


def simulate_trade(bars: np.ndarray, entry_index: int, side: int, atr: float, cfg: ExitConfig,
                   cost_bps: float = 13., target_cap: float | None = None) -> Trade | None:
    """Use OHLC arrays and the minute slot immediately after signal close."""
    return PositionBook((cfg,), cost_bps).consume(bars, entry_index, side, atr, target_cap=target_cap)[0]


class PositionBook:
    """Run an exit grid with chronological non-overlap; retain no trade history."""
    def __init__(self, configs: tuple[ExitConfig, ...], cost_bps: float = 13.):
        self.configs = configs
        self.cost_bps = cost_bps
        count = len(configs)
        self._next_entry = [0] * count
        self.missing_entries = np.zeros(count, dtype=int)
        self.missing_paths = np.zeros(count, dtype=int)
        self.window_ends = np.zeros(count, dtype=int)
        self.invalid_levels = np.zeros(count, dtype=int)
        self.overlapping = np.zeros(count, dtype=int)
        self._max_minutes = max(cfg.timeout_minutes for cfg in configs)

    def consume(self, bars: np.ndarray, entry: int, side: int, atr: float, *, offset: int = 0,
                target_cap: float | None = None) -> list[Trade | None]:
        """Consume a signal against a bounded contiguous slice of minute slots."""
        timestamp = entry + offset
        trades: list[Trade | None] = [None] * len(self.configs)
        path = None
        for i, cfg in enumerate(self.configs):
            if timestamp < self._next_entry[i]:
                self.overlapping[i] += 1
            elif entry >= len(bars):
                self.window_ends[i] += 1
            elif not math.isfinite(bars[entry, 0]):
                self.missing_entries[i] += 1
            elif not math.isfinite(atr) or atr <= 0:
                self.invalid_levels[i] += 1
            else:
                if path is None:
                    path = _Path(bars, entry, side, self._max_minutes)
                trade, skip = path.run(atr, cfg, self.cost_bps, target_cap)
                trades[i] = trade
                if trade is not None:
                    self._next_entry[i] = offset + trade.exit_index + 1
                elif skip == 'invalid_levels':
                    self.invalid_levels[i] += 1
                else:
                    self._next_entry[i] = timestamp + len(path.bars)
                    if skip == 'missing_path':
                        self.missing_paths[i] += 1
                    else:
                        self.window_ends[i] += 1
        return trades
