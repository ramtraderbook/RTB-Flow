"""Run the production Replay CLI with only the Footprint calculator swapped.

Uses the committed 50k-tick fixture. Instrumentation is for parity, never
included in timings. These outputs are diagnostic, never promotion evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
import time


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DATE = '2026-03-10'
INPUT = ROOT / 'backend_nautilus/tests/fixtures/data'
STRATEGY = 'footprint_diagnostic'
CONDITIONS = ('footprint_poc_delta_live_5m', 'footprint_vpoc_live_15m')


def run(lane: str, output: Path, observe: bool, *, market_day: str | None = None) -> None:
    run_dir = output.resolve()
    pilot = ROOT / 'results/footprint/market-pilot-v1'
    if market_day is None:
        day, data_dir = DATE, INPUT
    else:
        run_dir.relative_to(pilot / 'replay')
        if market_day not in {'2026-08-01', '2026-08-04'}:
            raise ValueError(f'not an authorized Replay day: {market_day}')
        day, data_dir = market_day, pilot / 'input'
        if not (data_dir / 'btcusdt/aggTrades' / f'{day}.parquet').is_file():
            raise FileNotFoundError(f'missing staged input for {day}')
    run_dir.relative_to(ROOT / 'results/footprint')
    if run_dir.exists():
        raise FileExistsError(run_dir)
    run_dir.mkdir(parents=True)
    # The deliberate absence of a fidelity receipt prevents a diagnostic run
    # with a runtime-injected implementation from being labeled validated.
    os.environ['RTB_FIDELITY_GATES_SUMMARY'] = str(run_dir / 'no-fidelity-receipt.json')
    if market_day is None:
        os.environ['RTB_FLOW_FORCE_CI_FIXTURE_DATA'] = '1'
    else:
        os.environ.pop('RTB_FLOW_FORCE_CI_FIXTURE_DATA', None)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    import yaml
    if lane == 'rust':
        from backend_nautilus.indicators.orderflow import footprint_actor
        from footprint_probe_native import NativeFootprintCalculator
        footprint_actor.FootprintCalculator = NativeFootprintCalculator

    source = ROOT / 'backend_nautilus/tests/fixtures/strategies/parity_test.yaml'
    spec = yaml.safe_load(source.read_text(encoding='utf-8'))
    spec.update(name=STRATEGY, description='Footprint consumption probe; never a trading candidate.')
    spec['required_conditions'] = [
        dict(module='orderflow', indicator=CONDITIONS[0], operator='>', value=0.0,
             description='Positive live 5m POC delta'),
        dict(module='orderflow', indicator=CONDITIONS[1], operator='>', value=0.0,
             description='Live 15m VPOC available'),
    ]
    strategy_dir = run_dir / 'strategies'
    strategy_dir.mkdir()
    strategy_path = strategy_dir / f'{STRATEGY}.yaml'
    strategy_path.write_text(yaml.safe_dump(spec, sort_keys=False), encoding='utf-8')

    digester = hashlib.sha256()
    writes = 0
    evaluations = {key: {'met': 0, 'not_met': 0} for key in CONDITIONS}
    fills = []
    if observe:
        from backend_nautilus.registry.adapter import RegistryAdapter
        from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

        set_value = RegistryAdapter.set
        evaluate = TriggerEvaluator._evaluate_condition
        on_filled = YAMLSignalStrategy.on_order_filled

        def observe_set(self, key, value):
            nonlocal writes
            if key.startswith(('footprint_', 'naked_vpoc_')):
                packed = json.dumps([key, value], separators=(',', ':'), allow_nan=False)
                digester.update(packed.encode('ascii') + b'\n')
                writes += 1
            return set_value(self, key, value)

        def observe_condition(self, condition, *args, **kwargs):
            met = evaluate(self, condition, *args, **kwargs)
            if condition.indicator in evaluations:
                evaluations[condition.indicator]['met' if met else 'not_met'] += 1
            return met

        def observe_fill(self, event):
            # Keep stable exchange event fields; random event identifiers are
            # not economic or strategy outputs.
            fills.append([event.ts_event, str(event.order_side), str(event.last_px),
                          str(event.last_qty), str(event.commission), str(event.liquidity_side)])
            return on_filled(self, event)

        RegistryAdapter.set = observe_set
        TriggerEvaluator._evaluate_condition = observe_condition
        YAMLSignalStrategy.on_order_filled = observe_fill

    sys.argv = ['run_backtest_nautilus.py', '--strategy', STRATEGY,
                '--from', day, '--to', day, '--data-dir', str(data_dir),
                '--strategies-dir', str(strategy_dir), '--output', str(run_dir / 'replay'),
                '--execution-mode', 'nautilus_trade_fill', '--no-funding-settlement']
    wall_start, cpu_start = time.perf_counter(), time.process_time()
    try:
        runpy.run_module('scripts.run_backtest_nautilus', run_name='__main__')
    finally:
        report = {'lane': lane, 'observe': observe, 'wall_s': time.perf_counter() - wall_start,
                  'cpu_s': time.process_time() - cpu_start, 'writes': writes,
                  'ordered_stream_sha256': digester.hexdigest(), 'conditions': evaluations,
                  'ordered_native_fills': fills}
        (run_dir / 'probe.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('lane', choices=['python', 'rust'])
    parser.add_argument('output', type=Path)
    parser.add_argument('--observe', action='store_true')
    args = parser.parse_args()
    run(args.lane, args.output, args.observe)


if __name__ == '__main__':
    main()
