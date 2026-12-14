"""Historical hindsight fixture, r4. Never promotable; proxy checks are not Replay.

Reads only the legacy generator's bounded IS klines; writes to the selected r4 inputs directory.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path

import yaml

_spec = importlib.util.spec_from_file_location('b12_fixture_base', Path(__file__).with_name('generate_fixture.py'))
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)
NAME = 'engineering_fixture_b12_r4_nonpromotable'
OUTPUT_RELATIVE = 'results/b12-engineering/r4/inputs'
BALANCED_OUTPUT_RELATIVE = 'results/b12-engineering/r4/balanced/inputs'
base.NAME = NAME
base.TP_PCT = 0.55
base.SL_PCT = 0.4
axis = {'step': 0.01, 'n_steps': 1, 'min': 0.54, 'max': 0.56}
base.OPTIMIZATION = {**base.OPTIMIZATION, 'parameters': {'take_profit.value': axis}, 'min_trades': 20}
base.OAT = {**base.OAT, 'parameters': {'take_profit.value': axis}}
base.TRUE_WFO = {**base.TRUE_WFO, 'budget_margin': 0.2}


def windows():
    """Fixed WFO 14/7 and true WFO 10/5; all are within campaign IS."""
    base._ensure_checkout_on_path()
    from backend_nautilus.analysis.wfo.purged_folds import generate_folds
    from backend_nautilus.campaign.true_wfo import folds
    fixed = generate_folds(base.WINDOW_START, base.WINDOW_END, k_folds=3,
                           is_days=14, oos_days=7, purge_days=1, embargo_days=1)
    true = folds(base.WINDOW_START, base.WINDOW_END, purge_days=1, embargo_days=1)
    return [(kind, start, end) for fold in (*fixed, *true)
            for kind, start, end in (('train', fold.is_from, fold.is_to),
                                     ('forward', fold.oos_from, fold.oos_to))]


def select(pool):
    """Select earliest exits first; add only losses needed for coverage."""
    days = [day.isoformat() for day in base._dates()]
    candidates = sorted((r for r in pool if r[0] in days[1:]), key=lambda r: (r[4], -r[1], r[2]))
    chosen = []
    def fits(row):
        return all(row[1] >= other[4] + 600000 or other[1] >= row[4] + 600000 for other in chosen)
    for row in candidates:
        if row[3] == 'win' and fits(row):
            chosen.append(row)
    for kind, start, end in windows():
        def covered():
            return [r for r in chosen if start <= r[0] <= end]
        def needs_loss():
            return kind == 'train' and not any(r[3] == 'loss' for r in covered())
        while needs_loss() or len(covered()) < (24 if kind == 'train' else 12):
            losses = [r for r in candidates if r[3] == 'loss' and start <= r[0] <= end and fits(r)]
            if not losses:
                raise RuntimeError(f'underfilled {kind} {start}..{end}')
            chosen.append(min(losses, key=lambda r: (sum(p[0] == r[0] for p in chosen), r[4], -r[1])))
        if len({r[0] for r in covered()}) < 3:
            raise RuntimeError(f'underfilled {kind} {start}..{end}')
    return sorted(chosen, key=lambda row: row[1])


def select_balanced(pool):
    """Rebalance existing hindsight winners; use separated historical losses."""
    selected = select(pool)
    all_windows = windows()
    first_train, first_forward, second_train, last_forward = (all_windows[i] for i in (6, 7, 8, 11))
    def inside(row, window):
        return window[1] <= row[0] <= window[2]
    def fits(row, chosen):
        return all(row[1] >= other[4] + 600000 or other[1] >= row[4] + 600000 for other in chosen)
    wins = [r for r in selected if r[3] == 'win']
    days = sorted({r[0] for r in wins if inside(r, first_train)})
    by_day = {day: [r for r in wins if r[0] == day] for day in days}
    chosen = []
    for position in range(max((len(v) for v in by_day.values()), default=0)):
        for day in days:
            if len(chosen) == 20:
                break
            if position < len(by_day[day]):
                chosen.append(by_day[day][position])
    if len(chosen) != 20:
        raise RuntimeError('underfilled first train wins')
    for row in wins:
        if inside(row, first_train):
            continue
        cap = 6 if inside(row, last_forward) else 5
        if inside(row, first_forward) or sum(r[0] == row[0] and r[3] == 'win' for r in chosen) < cap:
            chosen.append(row)
    losses = sorted((r for r in pool if r[3] == 'loss' and r[0] != base.WINDOW_START),
                    key=lambda r: (r[4], -r[1], r[2]))
    # First ensure that the five losses include the overlapping second train.
    for overlap in (True, False, False, False, False):
        available = [r for r in losses if inside(r, first_train) and
                     (not overlap or inside(r, second_train)) and fits(r, chosen)]
        if not available:
            raise RuntimeError('underfilled first train losses')
        chosen.append(min(available, key=lambda r: (sum(p[0] == r[0] for p in chosen), r[4], -r[1])))
    for kind, start, end in all_windows:
        window = (kind, start, end)
        def covered():
            return [r for r in chosen if inside(r, window)]
        while len(covered()) < (24 if kind == 'train' else 12) or (kind == 'train' and not any(r[3] == 'loss' for r in covered())):
            needs_loss = kind == 'train' and not any(r[3] == 'loss' for r in covered())
            source = losses if needs_loss else wins + losses
            available = [r for r in source if inside(r, window) and not inside(r, first_train) and fits(r, chosen)]
            if not available:
                raise RuntimeError(f'underfilled {kind} {start}..{end}')
            chosen.append(min(available, key=lambda r: (sum(p[0] == r[0] for p in chosen), r[4], -r[1])))
    return sorted(chosen, key=lambda row: row[1])


def _output(root, *, balanced=False):
    root = Path(root).resolve()
    out = root / (BALANCED_OUTPUT_RELATIVE if balanced else OUTPUT_RELATIVE)
    if out.resolve() != out:
        raise RuntimeError('refusing redirected output directory')
    return out


def _artifacts(picks, *, balanced=False):
    body = base._yaml(picks)
    digest = hashlib.sha256(body).hexdigest()
    examples = base._examples(picks, digest)
    manifest = json.loads(base._manifest(picks, digest, hashlib.sha256(examples).hexdigest()))
    manifest['windows'] = [{'kind': kind, 'from': start, 'to': end,
                            'selected_proxy_entries': sum(start <= p[0] <= end for p in picks),
                            'selected_proxy_losses': sum(start <= p[0] <= end and p[3] == 'loss' for p in picks)}
                           for kind, start, end in windows()]
    manifest['limitations'][0] = 'A kline excursion can miss a native fill; overlaps are excluded using proxy exits plus 10 minutes, not actual holdings.'
    manifest['assumptions'][1] = 'The required delta_ratio axis is inert; optimization and OAT vary take_profit.value instead.'
    manifest['axis_values'] = [0.54, 0.55, 0.56]
    if balanced:
        manifest['selection_policy'] = 'balanced hindsight proxies; first true train 20 wins and 5 losses'
    manifest['limitations'].append('Selected kline equalities and hindsight outcomes are proxies, not actual signals, trades, fills, or Replay verdicts.')
    return {NAME + '.yaml': body, 'acceptance_examples.json': examples,
            'input_manifest.json': (json.dumps(manifest, indent=2, sort_keys=True) + '\n').encode()}


def generate(root, *, balanced=False):
    pool = base._candidates(base._load_minutes(Path(root)))
    picks = select_balanced(pool) if balanced else select(pool)
    outputs = _artifacts(picks, balanced=balanced)
    out = _output(root, balanced=balanced)
    for name, body in outputs.items():
        path = out / name
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1 or path.read_bytes() != body)):
            raise RuntimeError(f'refusing to replace fixture input: {path}')
    out.mkdir(parents=True, exist_ok=True)
    for name, body in outputs.items():
        path = out / name
        if not path.exists():
            path.write_bytes(body)
    return {'yaml': str(out / (NAME + '.yaml')), 'examples': str(out / 'acceptance_examples.json'),
            'manifest': str(out / 'input_manifest.json'), 'yaml_sha256': hashlib.sha256(outputs[NAME + '.yaml']).hexdigest()}


def check(root, *, balanced=False):
    """Validate deterministic bytes and public loaders; counts remain kline proxies."""
    root = Path(root)
    out = _output(root, balanced=balanced)
    pool = base._candidates(base._load_minutes(root))
    picks = select_balanced(pool) if balanced else select(pool)
    expected = _artifacts(picks, balanced=balanced)
    for name, body in expected.items():
        if (out / name).read_bytes() != body:
            raise RuntimeError(f'fixture mismatch: {name}')
    base._ensure_checkout_on_path()
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    from backend_nautilus.signals.strategy_validator import validate_and_normalize_strategy
    from backend_nautilus.campaign.semantic_inputs import load_semantic_inputs
    doc = yaml.safe_load(expected[NAME + '.yaml'])
    strategy = parse_strategy_dict(doc, source=str(out / (NAME + '.yaml')))
    validate_and_normalize_strategy(strategy, doc, source=str(out / (NAME + '.yaml')))
    class ISOnlyStore:
        def assert_window_is_in_sample(self, *, campaign_id, window_from, window_to):
            if not base.WINDOW_START <= window_from <= window_to <= base.WINDOW_END:
                raise ValueError('outside approved IS')
    load_semantic_inputs(ISOnlyStore(), campaign_id='fixture', path=str(out / 'acceptance_examples.json'),
                         expected_yaml_sha256=hashlib.sha256(expected[NAME + '.yaml']).hexdigest(),
                         read_bytes=lambda path: Path(path).read_bytes())
    return {'yaml_sha256': hashlib.sha256(expected[NAME + '.yaml']).hexdigest(),
            'evidence': 'kline hindsight selection only; no actual signal count or Replay',
            'windows': json.loads(expected['input_manifest.json'])['windows']}


def main():
    parser = argparse.ArgumentParser(description='Generate or check a nonpromotable B12 r4 hindsight fixture.')
    parser.add_argument('--check', action='store_true', help='Check existing inputs without writing.')
    parser.add_argument('--balanced', action='store_true', help='Use separate balanced r4 inputs; never replace existing inputs.')
    args = parser.parse_args()
    print(json.dumps(check(base._checkout(), balanced=args.balanced) if args.check else generate(base._checkout(), balanced=args.balanced), sort_keys=True))


if __name__ == '__main__':
    main()
