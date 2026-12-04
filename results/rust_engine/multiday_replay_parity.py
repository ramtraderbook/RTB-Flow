"""Cold-start registered Replay API comparison, Aug 2 and 4; not master/CLI parity."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import uuid

import real_replay_api_ab as api

api.REVISION = 'b3ae09bbf51ddefb847e62417ff4ac190b3d666e'
DAYS = ('2026-08-02', '2026-08-04')
FIELDS = ('strategy', 'plan', 'logical', 'yaml_sha256', 'ticks', 'input_ticks', 'bounds',
          'bar_counts', 'decision_counts', 'signals', 'fills', 'trades', 'final_equity')


def replay_day(engine, instrument, strategy, start):
    import pandas as pd
    from nautilus_trader.model.events import OrderFilled
    from backend_nautilus.backtest.cache_build_core import replay_one_day
    from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, trade_ticks_from_df

    df = pd.read_parquet(api.INPUT / 'aggTrades' / (api.DAY + '.parquet'))
    df = df.sort_values('timestamp', kind='mergesort').reset_index(drop=True)
    if df.empty or df['timestamp'].isna().any() or not df['timestamp'].between(start, start + 86400000 - 1).all():
        raise ValueError('empty, null or out-of-day input')
    bounds = [int(df['timestamp'].min()), int(df['timestamp'].max())]
    counts = {}
    def bars(frame, instrument, **kwargs):
        result = bars_from_df(frame, instrument, **kwargs)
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
        raise ValueError('profiling or tracing active')
    outcome = replay_one_day(engine=engine, snapper=Snapper(), instrument=instrument, df=df,
                             trade_ticks_from_df=trade_ticks_from_df, bars_from_df=bars,
                             bar_carry=BarCarry(), window_end_ms=start + 86400000)
    if not outcome.ok:
        raise RuntimeError(f'replay failed: {outcome.error}') from outcome.error
    if outcome.ticks != len(df):
        raise ValueError(f'loaded {len(df)} ticks but replay reported {outcome.ticks}')
    engine.end()
    fills = []
    for order in engine.cache.orders():
        for event in order.events:
            if isinstance(event, OrderFilled):
                fills.append({'timestamp_ns': int(event.ts_event), 'side': event.order_side.name,
                              'price': str(event.last_px), 'quantity': str(event.last_qty),
                              'commission': str(event.commission)})
    fills.sort(key=lambda x: (x['timestamp_ns'], x['side'], x['price'], x['quantity']))
    balance = engine.cache.accounts()[0].balance_total(instrument.quote_currency)
    return {'ticks': outcome.ticks, 'input_ticks': len(df), 'bounds': bounds, 'bar_counts': counts,
            'decision_counts': strategy.macro_evaluation_decision_counts,
            'signals': [{'type': s.type.value, 'timestamp': s.timestamp, 'price': s.price,
                         'market_mode': s.market_mode} for s in strategy.signals],
            'fills': fills, 'trades': strategy.native_trades_for_metrics(),
            'final_equity': float(balance.as_double())}


def first_difference(a, b, path=''):
    if type(a) is not type(b):
        return {'path': path, 'off': a, 'on': b}
    if isinstance(a, dict):
        for key in sorted(a.keys() | b.keys()):
            if key not in a or key not in b:
                return {'path': path + '/' + key, 'off': a.get(key), 'on': b.get(key)}
            difference = first_difference(a[key], b[key], path + '/' + key)
            if difference: return difference
    elif isinstance(a, list):
        for i in range(max(len(a), len(b))):
            if i >= len(a) or i >= len(b):
                return {'path': path + '/' + str(i), 'off': a[i] if i < len(a) else None, 'on': b[i] if i < len(b) else None}
            difference = first_difference(a[i], b[i], path + '/' + str(i))
            if difference: return difference
    elif json.dumps(a, allow_nan=False) != json.dumps(b, allow_nan=False):
        return {'path': path, 'off': a, 'on': b}
    return None


def child(stage, lane, day):
    api.check_revision()
    api.DAY = day
    api.replay_day = replay_day
    result = api.register_lane(Path(stage), lane, replay=True)
    print(json.dumps(result, sort_keys=True, allow_nan=False))


def run():
    expected = (api.ROOT / '../nautilus-1231/.venv-1231/Scripts/python.exe').resolve()
    if Path(sys.executable).resolve() != expected:
        raise ValueError('wrong interpreter')
    api.check_revision()
    output = api.ROOT / 'results/rust_engine/engine_ab_runs' / ('multiday-replay-' + uuid.uuid4().hex)
    output.mkdir(parents=True, exist_ok=False)
    print('output:', output, flush=True)
    report = {'status': 'error', 'revision': api.REVISION, 'days': {},
              'scope': 'Registered Replay API OFF vs ON only, not independent CLI/master comparison; cold start each day, pilot actor seeds only, no preceding warmup; no timing claim. Bounds are observed input min/max UTC milliseconds.'}
    try:
        report['pilot_before'] = api.pilot_fingerprint()
        blob = subprocess.check_output(['git', 'show', api.REVISION + ':' + api.YAML], cwd=api.ROOT)
        with tempfile.TemporaryDirectory(prefix='multiday-stage-') as tmp:
            stage = Path(tmp)
            (stage / (api.STRATEGY + '.yaml')).write_bytes(blob)
            for day in DAYS:
                lanes = {}
                for lane in ('off', 'on'):
                    proc = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--child', str(stage), lane, day], cwd=api.ROOT, capture_output=True, text=True)
                    (output / f'{day}-{lane}.stdout').write_text(proc.stdout, encoding='utf-8')
                    (output / f'{day}-{lane}.stderr').write_text(proc.stderr, encoding='utf-8')
                    if proc.returncode:
                        raise RuntimeError(f'{day} {lane} exit {proc.returncode}; see stderr')
                    lanes[lane] = json.loads(proc.stdout.splitlines()[-1])
                    (output / f'{day}-{lane}.json').write_text(json.dumps(lanes[lane], indent=2, sort_keys=True, allow_nan=False), encoding='utf-8')
                off, on = lanes['off'], lanes['on']
                entry = {'host_counts': {'off': off['host_count'], 'on': on['host_count']},
                         'ticks': off['ticks'], 'bounds': off['bounds'], 'decisions': sum(off['decision_counts'].values()),
                         'signals': len(off['signals']), 'fills': len(off['fills']), 'trades': len(off['trades'])}
                report['days'][day] = entry
                for field in FIELDS:
                    difference = first_difference(off[field], on[field], field)
                    if difference:
                        entry['first_difference'] = difference
                        raise ValueError(f'{day} mismatch: {field}')
                entry['limitation'] = 'empty decisions or trades: semantic coverage limited' if not entry['decisions'] or not entry['trades'] else None
                entry['status'] = 'match'
                print(day, json.dumps(entry), flush=True)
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
    parser = argparse.ArgumentParser()
    parser.add_argument('--child', nargs=3, metavar=('STAGE', 'LANE', 'DAY'))
    args = parser.parse_args()
    if args.child:
        if args.child[1] not in ('off', 'on') or args.child[2] not in DAYS:
            parser.error('invalid lane or day')
        child(*args.child)
    else:
        sys.exit(run())
