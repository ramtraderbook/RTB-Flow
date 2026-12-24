"""Portfolio exposure, netting, cost, funding and daily marking helpers."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import math
from typing import Mapping, Sequence

import numpy as np

from backend_nautilus.analysis.positioning_study.engine import STATUS_SCORED

DAY_MINUTES = 1440
WEIGHT_DENOMINATOR = 4
COST_BPS = 6.5
SENSITIVITY_COST_BPS = (5.5, 10.0, 2.0)
BOUNDARY_MINUTES = (0, 5, 245, 485, 725, 965, 1205, 1440)
BOUNDARY_LENGTHS = tuple(
    BOUNDARY_MINUTES[i + 1] - BOUNDARY_MINUTES[i]
    for i in range(len(BOUNDARY_MINUTES) - 1)
)
# Settlements 00:00, 08:00, 16:00 lie on elementary boundary intervals 0, 2, 4.
SETTLEMENT_INTERVALS = (0, 2, 4)
COMPONENT_IDS = ('C1', 'C2', 'C3', 'C4')


@dataclass(frozen=True, slots=True)
class ComponentSpec:
    component: str
    name: str
    hours: tuple[int, ...]
    hold_minutes: int
    entry_boundary_indices: tuple[int, ...]

    @property
    def slots_per_day(self) -> int:
        return len(self.hours)


COMPONENT_SPECS: dict[str, ComponentSpec] = {
    'C1': ComponentSpec('C1', 'donchian_long', (0,), 720, (1,)),
    'C2': ComponentSpec('C2', 'funding_neg_long', (0, 8, 16), 1440, (1, 3, 5)),
    'C3': ComponentSpec('C3', 'smart_vs_crowd', (0, 4, 8, 12, 16, 20),
                        1440, (1, 2, 3, 4, 5, 6)),
    'C4': ComponentSpec('C4', 'coinbase_premium',
                        (0, 4, 8, 12, 16, 20), 1440, (1, 2, 3, 4, 5, 6)),
}


def trade_entry_exit_abs(component: str, decision_abs: int
                         ) -> tuple[int, int]:
    if component not in COMPONENT_SPECS:
        raise ValueError(f'unknown component: {component!r}')
    entry = int(decision_abs) + 5
    return entry, entry + COMPONENT_SPECS[component].hold_minutes


@dataclass(frozen=True, slots=True)
class ComponentSchedule:
    component: str
    sides: np.ndarray
    status: np.ndarray
    funding_known: np.ndarray

    @property
    def slots_per_day(self) -> int:
        return int(self.sides.shape[1])


def _first_nonzero_table(sides: np.ndarray) -> np.ndarray:
    """For each day and carry slot c, first nonzero slot j >= c else -1."""
    n_days, m = sides.shape
    table = np.full((n_days, m), -1, dtype=np.int16)
    for carry in range(m):
        nxt = np.full(n_days, -1, dtype=np.int16)
        for j in range(m - 1, carry - 1, -1):
            nz = sides[:, j] != 0
            nxt = np.where(nz, np.int16(j), nxt)
        table[:, carry] = nxt
    return table


def simulate_schedule(
        schedules: Mapping[str, ComponentSchedule],
        offsets: Sequence[int] | np.ndarray,
        *,
        first_day: date,
        boundary_prices: np.ndarray,
        settlement_rates: np.ndarray,
        cost_bps: float = COST_BPS,
        active_components: Sequence[str] | None = None,
        return_daily: bool = False) -> dict:
    """Simulate the fixed sum/4 portfolio on exact 1m open boundary prices.

    offsets are whole-day circular shifts applied to every component's signal
    schedule together (shift target day d gets source day (d - offset) % n).
    Admission is rebuilt per component for each offset; outcome statuses and
    funding-known flags stay attached to target-day slots. Only status scored
    and funding-known trades contribute exposure.
    """
    weight = 1.0 / float(WEIGHT_DENOMINATOR)
    if active_components is None:
        active = tuple(c for c in COMPONENT_IDS if c in schedules)
    else:
        active = tuple(c for c in active_components if c in schedules)
        missing = set(active_components) - set(active)
        if missing:
            raise ValueError(f'missing schedules for {sorted(missing)}')
    if not active:
        raise ValueError('no active components')
    if not isinstance(first_day, date):
        raise TypeError('first_day must be a date')
    prices = np.asarray(boundary_prices, dtype=np.float64)
    if prices.ndim != 2 or prices.shape[1] != len(BOUNDARY_MINUTES):
        raise ValueError('boundary_prices must have shape (n_days, 8)')
    n_days = prices.shape[0]
    if n_days < 1:
        raise ValueError('empty price grid')
    rates = np.asarray(settlement_rates, dtype=np.float64)
    if rates.shape != (n_days, 3):
        raise ValueError('settlement_rates must have shape (n_days, 3)')
    offs = np.asarray(offsets, dtype=np.int64).reshape(-1)
    if offs.size < 1:
        raise ValueError('at least one offset is required')
    U = int(offs.size)
    cost = float(cost_bps)
    if not math.isfinite(cost) or cost < 0.0:
        raise ValueError('cost_bps must be finite and non-negative')

    prepared: dict[str, dict] = {}
    for comp in active:
        if comp not in COMPONENT_SPECS:
            raise ValueError(f'unknown component: {comp!r}')
        item = schedules[comp]
        spec = COMPONENT_SPECS[comp]
        sides = np.asarray(item.sides)
        status = np.asarray(item.status)
        known = np.asarray(item.funding_known, dtype=bool)
        if sides.shape != (n_days, spec.slots_per_day):
            raise ValueError(f'{comp}: bad schedule shape')
        if status.shape != sides.shape or known.shape != sides.shape:
            raise ValueError(f'{comp}: outcome array shape mismatch')
        first_tbl = _first_nonzero_table(sides.astype(np.int16))
        prepared[comp] = {
            'm': spec.slots_per_day,
            'sides': sides.astype(np.int8),
            'sides_flat': sides.astype(np.int8).reshape(-1),
            'status_flat': status.astype(np.int8).reshape(-1),
            'known_flat': known.reshape(-1),
            'first_flat': first_tbl.reshape(-1),
            'entry_bidx': np.asarray(spec.entry_boundary_indices,
                                     dtype=np.int16),
            'hold': spec.hold_minutes,
        }

    carry = {c: np.zeros(U, dtype=np.int16) for c in active}
    prev_weight = {c: np.zeros(U, dtype=np.float64) for c in ('C2', 'C3', 'C4')
                   if c in active}
    prev_bidx = {c: np.zeros(U, dtype=np.int16) for c in ('C2', 'C3', 'C4')
                 if c in active}
    sum_net = np.zeros(U, dtype=np.float64)
    sum_netting_savings = np.zeros(U, dtype=np.float64)
    sum_rollover_savings = np.zeros(U, dtype=np.float64)
    daily_rows: list[dict] = []

    for d in range(n_days):
        src = np.mod(d - offs, n_days)
        chosen_by: dict[str, np.ndarray] = {}
        active_side_by: dict[str, np.ndarray] = {}
        valid_by: dict[str, np.ndarray] = {}
        for comp in active:
            data = prepared[comp]
            m = data['m']
            idx = src * m + carry[comp]
            chosen = data['first_flat'][idx].astype(np.int16)
            valid = chosen >= 0
            safe = np.where(valid, chosen, 0)
            side_val = data['sides_flat'][src * m + safe].astype(np.float64)
            target_idx = d * m + safe
            active_trade = (valid
                            & (data['status_flat'][target_idx] == STATUS_SCORED)
                            & data['known_flat'][target_idx])
            side_active = np.where(active_trade, side_val, 0.0)
            carry[comp] = np.where(valid, chosen, 0).astype(np.int16)
            chosen_by[comp] = chosen
            active_side_by[comp] = side_active
            valid_by[comp] = active_trade

        carry_expo = np.zeros(U, dtype=np.float64)
        for comp in ('C2', 'C3', 'C4'):
            if comp in prev_weight:
                carry_expo += prev_weight[comp]

        deltas = np.zeros((6, U), dtype=np.float64)
        raw_abs = np.zeros((6, U), dtype=np.float64)
        standalone_abs = np.zeros((6, U), dtype=np.float64)

        def add_event(rows: np.ndarray, values: np.ndarray,
                      comp_net: np.ndarray) -> None:
            valid_rows = rows > 0
            if not bool(valid_rows.any()):
                return
            cols = np.nonzero(valid_rows)[0]
            row_idx = rows[valid_rows].astype(np.int64) - 1
            vals = values[valid_rows]
            deltas[row_idx, cols] += vals
            raw_abs[row_idx, cols] += np.abs(vals)
            comp_net[row_idx, cols] += vals

        for comp in active:
            spec = COMPONENT_SPECS[comp]
            data = prepared[comp]
            active_trade = valid_by[comp]
            side_active = active_side_by[comp] * weight
            chosen = chosen_by[comp]
            comp_net = np.zeros((6, U), dtype=np.float64)
            if comp == 'C1':
                safe = np.where(chosen >= 0, chosen, 0)
                # C1: entry boundary 1 (00:05), exit boundary 4 (12:05).
                add_event(np.where(active_trade, 1, 0).astype(np.int16),
                          side_active, comp_net)
                add_event(np.where(active_trade, 4, 0).astype(np.int16),
                          -side_active, comp_net)
                standalone_abs += np.abs(comp_net)
                continue
            # 24h components: yesterday's active trade exits today at its
            # boundary; today's active trade enters at its boundary.
            old_weight = prev_weight[comp]
            old_bidx = prev_bidx[comp]
            add_event(np.where(old_bidx > 0, old_bidx, 0).astype(np.int16),
                      -old_weight, comp_net)
            safe = np.where(chosen >= 0, chosen, 0)
            bidx = data['entry_bidx'][safe]
            today_rows = np.where(active_trade, bidx, 0).astype(np.int16)
            add_event(today_rows, side_active, comp_net)
            prev_weight[comp] = np.where(active_trade, side_active, 0.0)
            prev_bidx[comp] = np.where(active_trade, bidx, 0).astype(np.int16)
            standalone_abs += np.abs(comp_net)

        exposure_int = np.empty((7, U), dtype=np.float64)
        exposure_int[0] = carry_expo
        running = carry_expo.copy()
        for k in range(6):
            running = running + deltas[k]
            exposure_int[k + 1] = running

        p = prices[d]
        with np.errstate(invalid='ignore', divide='ignore'):
            seg = p[1:] / p[:-1] - 1.0
        seg_ok = np.isfinite(seg)
        nonzero_int = exposure_int != 0.0
        if np.any(nonzero_int & ~seg_ok[:, None]):
            raise ValueError(
                f'missing/invalid 1m boundary price on day {d} for exposed interval')
        gross = np.sum(np.where(nonzero_int, exposure_int * np.nan_to_num(seg)[:, None], 0.0),
                       axis=0) * 10_000.0

        r = rates[d]
        settle_expo = exposure_int[list(SETTLEMENT_INTERVALS), :]
        settle_ok = np.isfinite(r)
        settle_nonzero = settle_expo != 0.0
        if np.any(settle_nonzero & ~settle_ok[:, None]):
            raise ValueError(
                f'missing funding settlement rate on day {d} with exposure')
        funding = np.sum(
            np.where(settle_nonzero,
                     settle_expo * np.where(settle_ok, r, 0.0)[:, None], 0.0),
            axis=0) * 10_000.0

        turnover = np.sum(np.abs(deltas), axis=0)
        standalone_turnover = np.sum(standalone_abs, axis=0)
        raw_turnover = np.sum(raw_abs, axis=0)
        cost_leg = cost * turnover
        standalone_cost = cost * standalone_turnover
        raw_cost = cost * raw_turnover
        netting_saving = standalone_cost - cost_leg
        rollover_saving = raw_cost - standalone_cost
        net = gross - cost_leg - funding
        sum_net += net
        sum_netting_savings += netting_saving
        sum_rollover_savings += rollover_saving

        if return_daily and U == 1:
            e = exposure_int[:, 0]
            lengths = np.asarray(BOUNDARY_LENGTHS, dtype=np.float64)
            turn = float(turnover[0])
            g = float(gross[0])
            f = float(funding[0])
            cst = float(cost_leg[0])
            raw_cst = float(raw_cost[0])
            row = {
                'date': (first_day + timedelta(days=d)).isoformat(),
                'gross_bps': g,
                'funding_bps': f,
                'cost_bps': cst,
                'raw_cost_bps': raw_cst,
                'standalone_cost_bps': float(standalone_cost[0]),
                'net_bps': float(net[0]),
                'net_no_netting_bps': float(g - f - raw_cst),
                'turnover': turn,
                'exposure': float(np.sum(e * lengths) / DAY_MINUTES),
                'abs_exposure': float(np.sum(np.abs(e) * lengths) / DAY_MINUTES),
                'minutes_exposed': int(np.sum(lengths[np.abs(e) > 0.0])),
                'netting_saved_bps': float(netting_saving[0]),
                'rollover_saved_bps': float(rollover_saving[0]),
                'net_5_5bps': float(g - f - 5.5 * turn),
                'net_10bps': float(g - f - 10.0 * turn),
                'net_2bps': float(g - f - 2.0 * turn),
                'best_long_exposure': float(max(0.0, np.max(e))),
            }
            daily_rows.append(row)

    result = {
        'offset_totals_bps': sum_net,
        'offset_means_bps': sum_net / float(n_days),
        'netting_savings_bps': sum_netting_savings,
        'rollover_savings_bps': sum_rollover_savings,
    }
    if return_daily and U == 1:
        result['daily_rows'] = daily_rows
    return result


__all__ = [
    'BOUNDARY_MINUTES', 'BOUNDARY_LENGTHS', 'COMPONENT_IDS',
    'COMPONENT_SPECS', 'ComponentSchedule', 'ComponentSpec',
    'DAY_MINUTES', 'SENSITIVITY_COST_BPS', 'simulate_schedule',
    'trade_entry_exit_abs',
]
