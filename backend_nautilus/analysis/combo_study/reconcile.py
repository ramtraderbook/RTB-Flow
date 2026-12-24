"""Synthetic-testable reconciliation against earlier stage-separated runs."""
from __future__ import annotations

from datetime import date, datetime, timezone
import math
from typing import Iterable, Mapping, Sequence

from backend_nautilus.analysis.positioning_study.inputs import (
    EPOCH, MINUTES, abs_to_iso,
)

from .portfolio import COMPONENT_SPECS

OLD_STAGE_BOUNDARY_ABS = date(2024, 1, 1).toordinal() * MINUTES


def _number(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = str(value).strip()
    if text == '' or text.lower() in ('none', 'nan', 'n/a', 'null'):
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _boolean(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    text = str(value).strip().lower()
    return text in ('true', '1', 'yes', 'y')


def _entry_abs(row: Mapping) -> int:
    raw = row.get('entry_abs')
    if raw is not None and str(raw).strip() != '':
        return int(float(raw))
    text = row.get('entry_time')
    if text:
        parsed = datetime.fromisoformat(str(text).replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        epoch_minutes = int(EPOCH.toordinal() * MINUTES)
        minutes = int(parsed.timestamp() // 60)
        # timestamp-based epoch is 1970-01-01 which is EPOCH; abs minutes use
        # the same epoch-minute offset as abs_to_iso.
        return minutes + epoch_minutes
    raise ValueError('trade row has neither entry_abs nor entry_time')


def _safe_iso(entry_abs: int) -> str | None:
    try:
        return abs_to_iso(int(entry_abs))
    except (OSError, OverflowError, ValueError):
        return None


def _norm(row: Mapping) -> dict:
    try:
        side = int(row.get('side'))
    except (TypeError, ValueError):
        raise ValueError('trade row has invalid or missing side') from None
    return {
        'entry_abs': int(_entry_abs(row)),
        'side': side,
        'status': str(row.get('status') or ''),
        'gross_bps': _number(row.get('gross_bps')),
        'funding_known': _boolean(row.get('funding_known')),
        'funding_bps': _number(row.get('funding_bps')),
    }


def _same(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(float(a), float(b), rel_tol=1e-8, abs_tol=1e-5)


def _fields_match(old: dict, expected: dict) -> tuple[bool, str]:
    if old['status'] != expected['status']:
        return False, f"status {old['status']!r} != {expected['status']!r}"
    if not _same(old['gross_bps'], expected['gross_bps']):
        return False, f"gross {old['gross_bps']!r} != {expected['gross_bps']!r}"
    if bool(old['funding_known']) != bool(expected['funding_known']):
        return False, (f"funding_known {old['funding_known']!r} != "
                       f"{expected['funding_known']!r}")
    if not _same(old['funding_bps'], expected['funding_bps']):
        return False, (f"funding {old['funding_bps']!r} != "
                       f"{expected['funding_bps']!r}")
    return True, ''


def _map_rows(rows: Iterable[Mapping], *, source: str) -> dict:
    out: dict = {}
    for row in rows:
        norm = _norm(row)
        key = (norm['entry_abs'], norm['side'])
        if key in out:
            raise ValueError(f'{source}: duplicate trade key {key}')
        out[key] = norm
    return out



def _validate_boundary_linkage(component: str, expected_all: dict,
                               continuous: dict) -> None:
    if component not in COMPONENT_SPECS:
        raise ValueError(f'{component}: unknown component')
    hold = int(COMPONENT_SPECS[component].hold_minutes)
    boundary = OLD_STAGE_BOUNDARY_ABS
    pre_expected = {k for k in expected_all if k[0] < boundary}
    pre_continuous = {k for k in continuous if k[0] < boundary}
    if pre_expected != pre_continuous:
        raise ValueError(
            f'{component}: continuous-vs-stage trade set differs before the '
            f'old boundary')
    for key in sorted(pre_expected):
        exp = expected_all[key]
        cur = continuous[key]
        ok, _detail = _fields_match(exp, cur)
        if ok:
            continue
        crossing = int(key[0]) + hold >= boundary
        status_change = (exp['status'] == 'split_censored'
                         and cur['status'] != 'split_censored')
        if not (crossing and status_change):
            raise ValueError(
                f'{component}: continuous-vs-stage difference at '
                f'entry_abs={key[0]} side={key[1]} is not causally linked to '
                f'the old 2024-01-01 boundary')

    post_keys = sorted(k for k in set(expected_all) | set(continuous)
                       if k[0] >= boundary)
    by_entry: dict[int, set[int]] = {}
    for entry_abs, side in post_keys:
        by_entry.setdefault(int(entry_abs), set()).add(int(side))
    pre_cont = [k for k in continuous if k[0] < boundary]
    cont_state = (int(max(pre_cont)[0]) + hold) if pre_cont else None
    stage_state = None
    for entry_abs in sorted(by_entry):
        sides = by_entry[entry_abs]
        if len(sides) != 1:
            raise ValueError(
                f'{component}: multiple continuous/stage sides at '
                f'entry_abs={entry_abs} are not boundary-linked differences')
        key = (entry_abs, next(iter(sides)))
        exp = expected_all.get(key)
        cur = continuous.get(key)
        exp_present = exp is not None
        cur_present = cur is not None
        if exp_present and cur_present:
            ok, detail = _fields_match(exp, cur)
            if not ok:
                raise ValueError(
                    f'{component}: continuous-vs-stage trade differs after '
                    f'the old boundary at entry_abs={entry_abs} '
                    f'side={key[1]}: {detail}')
        pred_exp = stage_state is None or entry_abs >= stage_state
        pred_cur = cont_state is None or entry_abs >= cont_state
        if pred_exp != exp_present or pred_cur != cur_present:
            raise ValueError(
                f'{component}: continuous-vs-stage difference at '
                f'entry_abs={entry_abs} side={key[1]} is not causally linked '
                f'to the old 2024-01-01 admission restart')
        if pred_exp:
            stage_state = entry_abs + hold
        if pred_cur:
            cont_state = entry_abs + hold

def reconcile_trades(component: str, old_rows: Sequence[Mapping],
                     expected_by_stage: Mapping[str, Sequence[Mapping]],
                     continuous_trades: Sequence[Mapping]) -> dict:
    """Require old stage-separated trades to match expected exactly on
    entry time, side, status, gross and funding; list only continuous-vs-
    stage-separated differences (caused by the old boundary reset/censor)."""
    old_grouped: dict[str, list] = {}
    for row in old_rows:
        stage = row.get('stage')
        if stage is None:
            if len(expected_by_stage) != 1:
                raise ValueError(
                    f'{component}: old row lacks stage with multiple stages')
            stage = next(iter(expected_by_stage))
        old_grouped.setdefault(str(stage), []).append(row)
    all_stages = sorted(set(expected_by_stage) | set(old_grouped))
    matched_old_rows = 0
    for stage in all_stages:
        if stage not in expected_by_stage:
            raise ValueError(f'{component}: unexpected old stage {stage!r}')
        expected_map = _map_rows(expected_by_stage[stage],
                                 source=f'{component}/{stage}/expected')
        old_map = _map_rows(old_grouped.get(stage, []),
                            source=f'{component}/{stage}/old')
        if set(old_map) != set(expected_map):
            missing = sorted(set(expected_map) - set(old_map))[:5]
            extra = sorted(set(old_map) - set(expected_map))[:5]
            raise ValueError(
                f'{component} {stage} trade set mismatch: missing={missing} '
                f'extra={extra}')
        for key in sorted(old_map):
            ok, detail = _fields_match(old_map[key], expected_map[key])
            if not ok:
                raise ValueError(
                    f'{component} {stage} trade mismatch at '
                    f'entry_abs={key[0]} side={key[1]}: {detail}')
            matched_old_rows += 1

    expected_all: dict = {}
    key_stages: dict = {}
    for stage in sorted(expected_by_stage):
        for row in expected_by_stage[stage]:
            norm = _norm(row)
            key = (norm['entry_abs'], norm['side'])
            if key in expected_all:
                raise ValueError(f'{component}: duplicate expected key {key}')
            expected_all[key] = norm
            key_stages[key] = [stage]
    continuous = _map_rows(continuous_trades,
                           source=f'{component}/continuous')
    _validate_boundary_linkage(component, expected_all, continuous)
    diffs = []
    for key in sorted(set(expected_all) | set(continuous)):
        exp = expected_all.get(key)
        cur = continuous.get(key)
        differs = (exp is None or cur is None
                   or exp['status'] != cur['status']
                   or not _same(exp['gross_bps'], cur['gross_bps'])
                   or bool(exp['funding_known']) != bool(cur['funding_known'])
                   or (exp['funding_known']
                       and not _same(exp['funding_bps'],
                                     cur['funding_bps'])))
        if not differs:
            continue
        if exp is not None and cur is not None:
            if exp['status'] == 'split_censored' and cur['status'] == 'scored':
                reason = 'old_stage_boundary_split_censored_now_scored'
            else:
                reason = 'old_stage_boundary_admission_or_status_difference'
        elif cur is not None:
            reason = 'old_stage_boundary_admission_difference_extra_continuous'
        else:
            reason = 'old_stage_boundary_admission_difference_extra_old_stage'
        diffs.append({
            'component': component,
            'entry_abs': int(key[0]),
            'entry_time': _safe_iso(int(key[0])),
            'side': int(key[1]),
            'in_continuous': cur is not None,
            'in_stage_separated': exp is not None,
            'continuous_status': cur['status'] if cur else None,
            'stage_separated_status': exp['status'] if exp else None,
            'continuous_gross_bps': cur['gross_bps'] if cur else None,
            'stage_separated_gross_bps': exp['gross_bps'] if exp else None,
            'continuous_funding_bps': cur['funding_bps'] if cur else None,
            'stage_separated_funding_bps': exp['funding_bps'] if exp else None,
            'stage': key_stages.get(key, [None])[0],
            'reason': reason,
        })
    diffs.sort(key=lambda d: (d['entry_abs'], d['side'], d['component']))
    return {
        'component': component,
        'matched_old_rows': int(matched_old_rows),
        'diffs': diffs,
    }
