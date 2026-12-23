"""Conservative OHLC execution; one independent position per setup/exit pair."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from itertools import product
import math

import numpy as np

from backend_nautilus.signals.limit_entry import passive_price


@dataclass(frozen=True, slots=True)
class ExitConfig:
    stop_atr: float
    target_r: float
    timeout_minutes: int
    partial: bool
    management: str = 'grid'


@dataclass(frozen=True, slots=True)
class MakerConfig:
    """Opt-in maker execution model for Setup Lab research trades."""
    offset_bps: float = 2.
    timeout_minutes: int = 5
    fill_rule: str = 'cross'
    maker_bps: float = 2.
    taker_side_bps: float = 6.5
    tp_maker: bool = False

    def __post_init__(self):
        if not math.isfinite(self.offset_bps) or self.offset_bps < 0:
            raise ValueError('maker offset_bps must be finite and >= 0')
        if type(self.timeout_minutes) is not int or self.timeout_minutes <= 0:
            raise ValueError('maker timeout_minutes must be an integer > 0')
        if self.fill_rule not in ('cross', 'touch'):
            raise ValueError('maker fill_rule must be cross or touch')
        if not math.isfinite(self.maker_bps) or self.maker_bps < 0:
            raise ValueError('maker_bps must be finite and >= 0')
        if not math.isfinite(self.taker_side_bps) or self.taker_side_bps < 0:
            raise ValueError('taker_side_bps must be finite and >= 0')
        if type(self.tp_maker) is not bool:
            raise ValueError('tp_maker must be a boolean')


def exit_grid(tf: int) -> tuple[ExitConfig, ...]:
    hours = (1, 2, 6) if tf == 5 else (2, 6, 12)
    return tuple(ExitConfig(s, t, 60*h, p) for s, t, h, p in product(
        (1., 1.5, 2.), (1., 1.5, 2., 3.), hours, (False, True)))


def l2_exit_grid(tf: int) -> tuple[ExitConfig, ...]:
    """Predeclared bps stop/target grid for the L2 zone trigger family."""
    return tuple(ExitConfig(stop, target, timeout, False, 'bps')
                 for stop in (15., 20.)
                 for target in (30., 45.)
                 for timeout in (15, 30, 60))


def mp_exit_grid(tf: int) -> tuple[ExitConfig, ...]:
    """Predeclared 12-config management/ATR subset for the Market Profile family."""
    hours = (1, 2, 6) if tf == 5 else (2, 6, 12)
    mid_h, long_h = hours[1], hours[2]
    return (
        ExitConfig(1., 1.5, 60*mid_h, False, 'atr'),
        ExitConfig(1., 2.5, 60*mid_h, False, 'atr'),
        ExitConfig(1.5, 2., 60*long_h, False, 'atr'),
        ExitConfig(1., 2., 60*mid_h, True, 'atr'),
        ExitConfig(1., 1., 60*mid_h, False, 'structural'),
        ExitConfig(1.5, 1., 60*mid_h, False, 'structural'),
        ExitConfig(1., 2., 60*mid_h, False, 'invalidation'),
        ExitConfig(1.5, 2., 60*mid_h, False, 'invalidation'),
        ExitConfig(1., 2.5, 60*mid_h, False, 'trail_1r'),
        ExitConfig(1., 3., 60*long_h, False, 'trail_1r'),
        ExitConfig(1., 2., 480, False, 'session_close'),
        ExitConfig(1.5, 1.5, 480, False, 'session_close'),
    )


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
    entry_index: int = 0


class _Path:
    def __init__(self, bars: np.ndarray, start: int, side: int, limit: int, *,
                 entry_price: float | None = None, maker_entry: bool = False):
        self.side = side
        self.start = start
        self.entry = float(bars[start, 0]) if entry_price is None else float(entry_price)
        self.maker_entry = maker_entry
        bars = bars[start:start+limit]
        gaps = np.flatnonzero(~np.isfinite(bars[:, 0]))
        self.gap = bool(len(gaps))
        self.bars = bars[:int(gaps[0])] if self.gap else bars
        self.fav = side * self.bars[:, 1 if side == 1 else 2]
        self.adv = side * self.bars[:, 2 if side == 1 else 1]
        self.best = np.maximum.accumulate(self.fav)
        self.worst = np.maximum.accumulate(-self.adv)
        self._remainders: dict[int, tuple[int, np.ndarray]] = {}

    def run(self, atr: float, cfg: ExitConfig, cost: float, cap: float | None,
            maker: MakerConfig | None = None,
            trigger_level: float | None = None) -> tuple[Trade | None, str]:
        if cfg.management in ('invalidation', 'trail_1r', 'session_close'):
            return self._run_managed(atr, cfg, cost, maker, trigger_level)
        if maker is not None:
            return self._run_maker(atr, cfg, cap, maker)
        n = len(self.bars)
        origin = self.side * self.entry
        if cfg.management == 'bps':
            risk = abs(self.entry) * cfg.stop_atr / 10_000.
            target_level = origin + abs(self.entry) * cfg.target_r / 10_000.
        else:
            risk = atr * cfg.stop_atr
            target_level = origin + risk * cfg.target_r
        stop_level = origin - risk
        effective_cap = None if cfg.management in ('atr', 'bps') else cap
        if cfg.management == 'structural' and (
                cap is None or not math.isfinite(cap)):
            return None, 'invalid_levels'
        if effective_cap is not None:
            structural_target = self.side * effective_cap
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
                      net*self.entry / (10_000*risk), mfe/risk, mae/risk,
                      self.start)
        return trade, ''

    def _run_managed(self, atr: float, cfg: ExitConfig, cost_bps: float,
                     maker: MakerConfig | None,
                     trigger_level: float | None) -> tuple[Trade | None, str]:
        """Causal 1m OHLC scan for invalidation, trailing and session-close exits."""
        n = len(self.bars)
        origin = self.side * self.entry
        risk = atr * cfg.stop_atr
        stop_level = origin - risk
        target_level = origin + risk * cfg.target_r
        if target_level <= origin or stop_level * self.side <= 0 or target_level * self.side <= 0:
            return None, 'invalid_levels'
        if cfg.management == 'invalidation':
            if trigger_level is None or not math.isfinite(trigger_level):
                return None, 'invalid_levels'
        elif trigger_level is None:
            trigger_level = math.nan
        if cfg.management == 'session_close':
            day_start = (self.start // 1440) * 1440
            minute_of_day = self.start - day_start
            if minute_of_day < 480:
                session_end = day_start + 480
            elif minute_of_day < 780:
                session_end = day_start + 780
            elif minute_of_day < 1260:
                session_end = day_start + 1260
            else:
                session_end = day_start + 1440
            limit = session_end - 1 - self.start
        else:
            limit = cfg.timeout_minutes - 1
        if limit < 0:
            return None, 'window_end'
        target_start = 1 if maker is not None else 0
        trail_active = False
        trail_level = stop_level
        best_fav = -math.inf
        trigger_side = self.side * trigger_level if math.isfinite(trigger_level) else math.nan
        end = min(limit, n - 1)
        for i in range(end + 1):
            effective_stop = trail_level if trail_active else stop_level
            stop_hit = bool(self.adv[i] <= effective_stop)
            if i >= target_start:
                if maker is not None and maker.tp_maker and maker.fill_rule == 'cross':
                    target_hit = bool(self.fav[i] > target_level)
                else:
                    target_hit = bool(self.fav[i] >= target_level)
            else:
                target_hit = False
            invalidation_hit = bool(
                cfg.management == 'invalidation' and math.isfinite(trigger_side) and
                self.side * float(self.bars[i, 3]) < trigger_side)
            if stop_hit:
                i_exit = i
                reason = 'trailing_stop' if trail_active and trail_level > stop_level else 'stop'
                ambiguous = target_hit
                if (maker is not None and i == 0 and len(self.fav) and
                        float(self.fav[0]) >= target_level):
                    ambiguous = True
                fill = min(effective_stop, self.side * float(self.bars[i, 0]))
                break
            if invalidation_hit:
                i_exit = i
                reason = 'invalidation'
                ambiguous = target_hit
                fill = self.side * float(self.bars[i, 3])
                break
            if target_hit:
                i_exit = i
                reason = 'target'
                ambiguous = False
                fill = target_level
                break
            if cfg.management == 'trail_1r' and i >= target_start:
                best_fav = max(best_fav, float(self.fav[i]))
                if best_fav - origin >= risk:
                    trail_active = True
                    trail_level = max(stop_level, best_fav - atr)
        else:
            if limit < n:
                i_exit = limit
                reason = 'session_close' if cfg.management == 'session_close' else 'timeout'
                ambiguous = False
                fill = self.side * float(self.bars[limit, 3])
            else:
                return None, 'missing_path' if self.gap else 'window_end'
        move = fill - origin
        bps = move / self.entry * 10_000
        if maker is None:
            cost = cost_bps
        else:
            entry_cost = maker.maker_bps
            exit_cost = (maker.maker_bps if reason == 'target' and maker.tp_maker
                         else maker.taker_side_bps)
            cost = entry_cost + exit_cost
        extreme_end = i_exit if reason in ('timeout', 'session_close') else i_exit - 1
        mfe = max(0., move)
        mae = max(0., -move)
        if extreme_end >= 0:
            mfe = max(mfe, float(self.best[extreme_end] - origin))
            mae = max(mae, float(self.worst[extreme_end] + origin))
        net = bps - cost
        trade = Trade(self.entry, self.start + i_exit, reason, ambiguous, False, bps, net,
                      net * self.entry / (10_000 * risk), mfe / risk, mae / risk,
                      self.start)
        return trade, ''

    def _run_maker(self, atr: float, cfg: ExitConfig, cap: float | None,
                   maker: MakerConfig) -> tuple[Trade | None, str]:
        n = len(self.bars)
        origin = self.side * self.entry
        if cfg.management == 'bps':
            risk = abs(self.entry) * cfg.stop_atr / 10_000.
            target_level = origin + abs(self.entry) * cfg.target_r / 10_000.
        else:
            risk = atr * cfg.stop_atr
            target_level = origin + risk * cfg.target_r
        stop_level = origin - risk
        effective_cap = None if cfg.management in ('atr', 'bps') else cap
        if cfg.management == 'structural' and (
                cap is None or not math.isfinite(cap)):
            return None, 'invalid_levels'
        if effective_cap is not None:
            structural_target = self.side * effective_cap
            if structural_target < target_level:
                return None, 'invalid_levels'
            target_level = structural_target
        if target_level <= origin or stop_level * self.side <= 0 or target_level * self.side <= 0:
            return None, 'invalid_levels'
        partial_level = origin + risk
        partial_enabled = cfg.partial and partial_level < target_level
        limit = cfg.timeout_minutes - 1
        stop = int(self.worst.searchsorted(-stop_level))
        # A maker entry fills inside its bar, so the fill bar's favourable print
        # cannot be credited to a take-profit leg that may have traded earlier.
        start_index = 1 if self.maker_entry else 0
        fav_after = self.fav[start_index:]
        best_after = (np.maximum.accumulate(fav_after) if len(fav_after)
                      else np.empty(0, dtype=float))

        def target_hit(level: float) -> int:
            if not len(best_after):
                return n
            side = 'right' if maker.tp_maker and maker.fill_rule == 'cross' else 'left'
            rel = int(best_after.searchsorted(level, side=side))
            return start_index + rel if rel < len(best_after) else n

        first_level = partial_level if partial_enabled else target_level
        target = target_hit(first_level)
        ambiguous = stop == target and stop < n and stop <= limit
        if (self.maker_entry and stop == 0 and stop < n and stop <= limit
                and len(self.fav) and float(self.fav[0]) >= first_level):
            ambiguous = True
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
                if target not in self._remainders:
                    hits = np.flatnonzero(self.adv[target:] <= origin)
                    be = target + int(hits[0]) if len(hits) else n
                    self._remainders[target] = be, np.maximum.accumulate(self.fav[target:])
                be, best_tail = self._remainders[target]
                tp_side = 'right' if maker.tp_maker and maker.fill_rule == 'cross' else 'left'
                rel = int(best_tail.searchsorted(target_level, side=tp_side))
                tp2 = target + rel if rel < len(best_tail) else n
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
        entry_cost = maker.maker_bps
        def exit_cost(reason_name: str) -> float:
            return (maker.maker_bps if reason_name == 'target' and maker.tp_maker
                    else maker.taker_side_bps)
        if took_partial:
            tp1_cost = maker.maker_bps if maker.tp_maker else maker.taker_side_bps
            cost = entry_cost + .5*tp1_cost + .5*exit_cost(reason)
        else:
            cost = entry_cost + exit_cost(reason)
        extreme_end = i if reason == 'timeout' else i - 1
        mfe = max(0., mfe_floor, move)
        mae = max(0., -move)
        if extreme_end >= 0:
            mfe = max(mfe, float(self.best[extreme_end] - origin))
            mae = max(mae, float(self.worst[extreme_end] + origin))
        net = bps - cost
        trade = Trade(self.entry, self.start+i, reason, ambiguous, took_partial, bps, net,
                      net*self.entry / (10_000*risk), mfe/risk, mae/risk,
                      self.start)
        return trade, ''


def simulate_trade(bars: np.ndarray, entry_index: int, side: int, atr: float, cfg: ExitConfig,
                   cost_bps: float = 13., target_cap: float | None = None, *,
                   maker: MakerConfig | None = None,
                   reference_close: float | None = None,
                   trigger_level: float | None = None) -> Trade | None:
    """Use OHLC arrays and the minute slot immediately after signal close."""
    return PositionBook((cfg,), cost_bps, maker=maker).consume(
        bars, entry_index, side, atr, target_cap=target_cap, reference_close=reference_close,
        trigger_level=trigger_level)[0]


class PositionBook:
    """Run an exit grid with chronological non-overlap; retain no trade history."""
    def __init__(self, configs: tuple[ExitConfig, ...], cost_bps: float = 13., *,
                 maker: MakerConfig | None = None):
        self.configs = configs
        self.cost_bps = cost_bps
        self.maker = maker
        count = len(configs)
        self._needs_atr = any(cfg.management != 'bps' for cfg in configs)
        self._next_entry = [0] * count
        self.missing_entries = np.zeros(count, dtype=int)
        self.missing_paths = np.zeros(count, dtype=int)
        self.window_ends = np.zeros(count, dtype=int)
        self.invalid_levels = np.zeros(count, dtype=int)
        self.overlapping = np.zeros(count, dtype=int)
        self.missed_entries = np.zeros(count, dtype=int)
        self.filled_entries = np.zeros(count, dtype=int)
        self.entry_improvement_sum = np.zeros(count, dtype=float)
        self._max_minutes = max(cfg.timeout_minutes for cfg in configs)

    def _maker_fill(self, bars: np.ndarray, entry: int, side: int,
                    reference_close: float | None) -> tuple[str, int | None, float | None,
                                                           int | None, float]:
        maker = self.maker
        assert maker is not None
        if reference_close is None:
            reference_close = (float(bars[entry-1, 3]) if entry > 0 else math.nan)
        if not math.isfinite(reference_close) or reference_close <= 0:
            return 'invalid_ref', None, None, None, 0.
        limit_price = float(passive_price(reference_close, maker.offset_bps, Decimal('0.1'),
                                          buy=side == 1))
        if not math.isfinite(limit_price) or limit_price <= 0:
            return 'invalid_ref', None, None, None, 0.
        cross = maker.fill_rule == 'cross'
        for k in range(maker.timeout_minutes):
            index = entry + k
            if index >= len(bars):
                return 'window_end', None, None, len(bars), 0.
            bar = bars[index]
            if not np.isfinite(bar[:4]).all():
                return 'missing_path', None, None, index, 0.
            low, high = float(bar[2]), float(bar[1])
            filled = ((low < limit_price) if cross else (low <= limit_price)) if side == 1 else (
                (high > limit_price) if cross else (high >= limit_price))
            if filled:
                next_open = float(bars[entry, 0])
                improvement = side * (next_open - limit_price) / next_open * 10_000
                return 'filled', index, limit_price, None, improvement
        return 'missed', None, None, entry + maker.timeout_minutes, 0.

    def consume(self, bars: np.ndarray, entry: int, side: int, atr: float, *, offset: int = 0,
                target_cap: float | None = None,
                reference_close: float | None = None,
                trigger_level: float | None = None) -> list[Trade | None]:
        """Consume a signal against a bounded contiguous slice of minute slots."""
        if self.maker is not None:
            return self._consume_maker(bars, entry, side, atr, offset=offset,
                                       target_cap=target_cap, reference_close=reference_close,
                                       trigger_level=trigger_level)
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
            elif self._needs_atr and (not math.isfinite(atr) or atr <= 0):
                self.invalid_levels[i] += 1
            else:
                if path is None:
                    path = _Path(bars, entry, side, self._max_minutes)
                trade, skip = path.run(atr, cfg, self.cost_bps, target_cap,
                                       trigger_level=trigger_level)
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

    def _consume_maker(self, bars: np.ndarray, entry: int, side: int, atr: float, *,
                       offset: int, target_cap: float | None,
                       reference_close: float | None,
                       trigger_level: float | None = None) -> list[Trade | None]:
        maker = self.maker
        assert maker is not None
        timestamp = entry + offset
        trades: list[Trade | None] = [None] * len(self.configs)
        fill_state = None
        path = None
        for i, cfg in enumerate(self.configs):
            if timestamp < self._next_entry[i]:
                self.overlapping[i] += 1
                continue
            if entry >= len(bars):
                self.window_ends[i] += 1
                continue
            if not math.isfinite(bars[entry, 0]):
                self.missing_entries[i] += 1
                continue
            if self._needs_atr and (not math.isfinite(atr) or atr <= 0):
                self.invalid_levels[i] += 1
                continue
            if fill_state is None:
                fill_state = self._maker_fill(bars, entry, side, reference_close)
            status, fill_index, limit_price, skip_end, improvement = fill_state
            if status == 'invalid_ref':
                self.invalid_levels[i] += 1
                continue
            if status == 'missed':
                self.missed_entries[i] += 1
                # The resting order occupies the timeout window; signals during
                # it overlap instead of stacking another order.
                self._next_entry[i] = offset + int(skip_end)
                continue
            if status in ('missing_path', 'window_end'):
                self._next_entry[i] = offset + int(skip_end)
                if status == 'missing_path':
                    self.missing_paths[i] += 1
                else:
                    self.window_ends[i] += 1
                continue
            self.filled_entries[i] += 1
            self.entry_improvement_sum[i] += improvement
            if path is None:
                path = _Path(bars, int(fill_index), side, self._max_minutes,
                             entry_price=limit_price, maker_entry=True)
            trade, skip = path.run(atr, cfg, self.cost_bps, target_cap, maker=maker,
                                   trigger_level=trigger_level)
            trades[i] = trade
            if trade is not None:
                self._next_entry[i] = offset + trade.exit_index + 1
            elif skip == 'invalid_levels':
                self.invalid_levels[i] += 1
            else:
                self._next_entry[i] = offset + path.start + len(path.bars)
                if skip == 'missing_path':
                    self.missing_paths[i] += 1
                else:
                    self.window_ends[i] += 1
        return trades
