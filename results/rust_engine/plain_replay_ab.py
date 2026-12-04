"""Plain registered Replay API A/B; run sequentially in a fresh process per lane."""
import argparse
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
import uuid

import real_replay_api_ab as api

api.REVISION = '2d25a5fbbd30848d94ec248fa8334a695710fe62'
FIELDS = ('strategy', 'plan', 'logical', 'yaml_sha256', 'ticks', 'bar_counts',
          'signals', 'fills', 'trades')
REFERENCE = api.ROOT / 'results/rust_engine/engine_ab_runs/timed-replay-api-bd986c0e5c9a479b8b30528222b1ce36'


def replay_day(engine, instrument, strategy, start):
    import pandas as pd
    from nautilus_trader.model.events import OrderFilled
    from backend_nautilus.backtest.cache_build_core import replay_one_day
    from backend_nautilus.backtest.metrics import BacktestMetrics
    from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, trade_ticks_from_df

    df = pd.read_parquet(api.INPUT / 'aggTrades' / (api.DAY + '.parquet'))
    df = df.sort_values('timestamp', kind='mergesort').reset_index(drop=True)
    if len(df) != 399219 or not df['timestamp'].between(start, start + 86400000 - 1).all():
        raise ValueError('unexpected input ticks')
    counts = {}
    def bars(df, instrument, **kwargs):
        result = bars_from_df(df, instrument, **kwargs)
        for bar in result:
            name = str(bar.bar_type)
            if not name.endswith('-EXTERNAL'):
                raise ValueError('non-external bar')
            counts[name] = counts.get(name, 0) + 1
        if len(counts) != 5:
            raise ValueError('missing bar timeframe')
        return result
    class Snapper:
        def clear(self):
            pass
    if sys.getprofile() is not None or sys.gettrace() is not None:
        raise RuntimeError('profiling or tracing active')
    begin = time.perf_counter()
    outcome = replay_one_day(engine=engine, snapper=Snapper(), instrument=instrument, df=df,
                             trade_ticks_from_df=trade_ticks_from_df, bars_from_df=bars,
                             bar_carry=BarCarry(), window_end_ms=start + 86400000)
    if not outcome.ok:
        raise RuntimeError(f'replay failed: {outcome.error}') from outcome.error
    engine.end()
    seconds = time.perf_counter() - begin
    fills = []
    for order in engine.cache.orders():
        for event in order.events:
            if isinstance(event, OrderFilled):
                fills.append({'timestamp_ns': int(event.ts_event), 'side': event.order_side.name,
                              'price': str(event.last_px), 'quantity': str(event.last_qty),
                              'commission': str(event.commission)})
    fills.sort(key=lambda x: (x['timestamp_ns'], x['side'], x['price'], x['quantity']))
    trades = strategy.native_trades_for_metrics()
    signals = [{'type': s.type.value, 'timestamp': s.timestamp, 'price': s.price,
                'market_mode': s.market_mode} for s in strategy.signals]
    balance = engine.cache.accounts()[0].balance_total(instrument.quote_currency)
    equity = float(balance.as_double())
    metrics = BacktestMetrics.calculate_from_event_ledger(trades, 500, [])
    return {'replay_finalization_seconds': seconds, 'ticks': outcome.ticks, 'bar_counts': counts,
            'signals': signals, 'fills': fills, 'trades': trades, 'final_equity': equity,
            'metrics_without_equity_series': metrics}


def child(stage, lane):
    api.check_revision()
    before = api.pilot_fingerprint()
    api.replay_day = replay_day
    result = api.register_lane(Path(stage), lane, replay=True)
    result['pilot_before'] = before
    result['pilot_after'] = api.pilot_fingerprint()
    api.check_revision()
    print(json.dumps(result, sort_keys=True, allow_nan=False))


def run():
    api.check_revision()
    output = api.ROOT / 'results/rust_engine/engine_ab_runs' / ('plain-replay-api-' + uuid.uuid4().hex)
    output.mkdir(parents=True, exist_ok=False)
    print('output:', output, flush=True)
    report = {'status': 'error', 'revision': api.REVISION,
              'command': '../nautilus-1231/.venv-1231/Scripts/python.exe -B results/rust_engine/plain_replay_ab.py',
              'boundary': 'perf_counter immediately before replay_one_day through engine.end; includes feed conversion/sorting, on_start, validation, finalization and identical bar construction/counting; excludes dataframe load/sort, setup, hashing, artifacts and metrics. No profiler, trace or per-tick diagnostic hooks.',
              'scope': 'Registered Replay API; not CLI equivalence, master baseline, full parity or promotion evidence. End-of-run cache order events are inspected after timing; no fill observer. Equity is final venue balance, not profiled per-bar series; metrics calculated without equity series.'}
    try:
        expected_python = (api.ROOT / '../nautilus-1231/.venv-1231/Scripts/python.exe').resolve()
        if Path(sys.executable).resolve() != expected_python:
            raise ValueError(f'wrong interpreter: {sys.executable}, expected {expected_python}')
        report['interpreter'] = sys.executable
        report['pilot_before'] = api.pilot_fingerprint()
        blob = subprocess.check_output(['git', 'show', api.REVISION + ':' + api.YAML], cwd=api.ROOT)
        pairs = []
        with tempfile.TemporaryDirectory(prefix='plain-replay-stage-') as tmp:
            stage = Path(tmp)
            (stage / (api.STRATEGY + '.yaml')).write_bytes(blob)
            for index, order in enumerate((('off', 'on'), ('on', 'off')), 1):
                results = {}
                for lane in order:
                    name = f'pair{index}-{lane}'
                    proc = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--child', str(stage), lane], cwd=api.ROOT, capture_output=True, text=True)
                    (output / (name + '.stdout')).write_text(proc.stdout, encoding='utf-8')
                    (output / (name + '.stderr')).write_text(proc.stderr, encoding='utf-8')
                    if proc.returncode:
                        raise RuntimeError(f'{name} exit {proc.returncode}; see stderr')
                    result = json.loads(proc.stdout.splitlines()[-1])
                    (output / (name + '.json')).write_text(json.dumps(result, indent=2, sort_keys=True, allow_nan=False), encoding='utf-8')
                    if result['pilot_before'] != api.FINGERPRINT or result['pilot_after'] != api.FINGERPRINT:
                        raise ValueError(f'{name} pilot mismatch')
                    reference = json.loads((REFERENCE / (name + '.json')).read_text(encoding='utf-8'))
                    for field in FIELDS:
                        if result[field] != reference[field]:
                            raise ValueError(f'{name} differs from prior timed run: {field}')
                    results[lane] = result
                for field in (*FIELDS, 'final_equity', 'metrics_without_equity_series'):
                    if results['off'][field] != results['on'][field]:
                        raise ValueError(f'pair{index} mismatch: {field}')
                counts = {key: len(results['off'][key]) for key in ('signals', 'fills', 'trades')}
                counts['ticks'] = results['off']['ticks']
                if counts != {'ticks': 399219, 'signals': 5, 'fills': 16, 'trades': 5}:
                    raise ValueError(f'pair{index} unexpected counts: {counts}')
                pairs.append({'order': list(order), 'counts': counts,
                              'seconds': {lane: results[lane]['replay_finalization_seconds'] for lane in order}})
        report['pairs'] = pairs
        report['prior_reference'] = str(REFERENCE)
        report['prior_compared_fields'] = list(FIELDS)
        report['pair_compared_fields'] = [*FIELDS, 'final_equity', 'metrics_without_equity_series']
        report['median_seconds'] = {lane: statistics.median(pair['seconds'][lane] for pair in pairs) for lane in ('off', 'on')}
        report['status'] = 'match'
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        report['traceback'] = traceback.format_exc()
    try:
        report['pilot_after'] = api.pilot_fingerprint()
        api.check_revision()
    except Exception as exc:
        report['status'] = 'error'
        report['postcheck_error'] = f'{type(exc).__name__}: {exc}'
    (output / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True), encoding='utf-8')
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report['status'] == 'match' else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--child', nargs=2, metavar=('STAGE', 'LANE'))
    args = parser.parse_args()
    if args.child:
        if args.child[1] not in ('off', 'on'):
            parser.error('invalid lane')
        child(*args.child)
    else:
        sys.exit(run())
