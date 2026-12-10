"""Offline UTC-day indicator checkpoint builder, using the cache replay path."""
from __future__ import annotations

import hashlib
import json
import os
import pickle
import tempfile
import time
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path

from backend_nautilus.live.indicator_node import configure_engine
from backend_nautilus.live.warm_state import WarmStateContext, capture_warm_state, restore_warm_state


def _identity():
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.native.engine_provenance import engine_provenance
    slots = configure_engine()
    return {'code_hash': _compute_hash_for_backend_nautilus(), 'native_slots': slots,
            'native_binary_sha256': engine_provenance()['artifact_sha256'] if slots else None}


def _day(data_dir, symbol, day, previous):
    import pandas as pd
    path = Path(data_dir) / symbol.lower() / 'aggTrades' / f'{day}.parquet'
    raw = pd.read_parquet(path)
    if raw.empty:
        raise ValueError(f'{day}: empty aggTrades')
    frame = raw.sort_values(['timestamp', 'agg_trade_id'], kind='mergesort').reset_index(drop=True)
    start = int(pd.Timestamp(day, tz='UTC').value // 1000000)
    end = start + 86400000
    ids = frame.agg_trade_id
    first = int(ids.iloc[0])
    if previous is not None and first != previous + 1:
        raise ValueError(f'{day}: expected first id {previous + 1}, actual {first}')
    diff = ids.diff().iloc[1:]
    if (diff != 1).any():
        i = int(diff[diff != 1].index[0])
        raise ValueError(f'{day}: expected id {int(ids.iloc[i-1]) + 1}, actual {int(ids.iloc[i])}')
    if (frame.timestamp < start).any() or (frame.timestamp >= end).any():
        raise ValueError(f'{day}: timestamp outside UTC day')
    if int(frame.timestamp.iloc[-1]) < end - 60000:
        raise ValueError(f'{day}: last timestamp before final minute')
    raw_hash = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            raw_hash.update(chunk)
    return frame, {'path': str(path), 'sha256': raw_hash.hexdigest(), 'size': path.stat().st_size}


def _build(data_dir, start, end):
    from decimal import Decimal
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import TraderId, Venue
    from nautilus_trader.model.objects import Money
    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.cache_build_core import assert_full_canonical_plan
    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
    from backend_nautilus.backtest.cache_verify import _pin_log_guard
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.registry.adapter import RegistryAdapter
    import pandas as pd
    root = Path(__file__).resolve().parents[2]
    strategies = str(root / 'backend/signals/strategies')
    registry = RegistryAdapter()
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    config = BacktestConfig(strategy_file=strategies, strategy_name='', date_from=str(start), date_to=str(end),
                            mode='precise', execution_mode='compat_fixed_slippage', initial_capital=500.0,
                            leverage=5, slippage_pct=0.01, taker_fee=0.00055, data_dir=str(data_dir),
                            imbalance_warmup_enabled=False, imbalance_warmup_lookback_days=0)
    plan = full_actor_plan()
    assert_full_canonical_plan(plan)
    actors, strat = build_raw_actors_and_strategy(registry, Path(data_dir), instrument.id,
        int(pd.Timestamp(start, tz='UTC').value // 1000000), strategies, config,
        live_mode=False, verbose=False, actor_plan=plan, cache_build=True)
    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('RTB-CACHE-001'), logging=LoggingConfig(log_level='ERROR')))
    _pin_log_guard(engine)
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
                     base_currency=USDT, starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
    snapper = BarSnapshotActor(registry, instrument.id)
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_actor(snapper)
    return engine, actors, registry, instrument, snapper, strat


def _atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Same-directory temporary file ensures os.replace is atomic on the target volume.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + '.', delete=False) as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
        temp = f.name
    os.replace(temp, path)


def _save(out_dir, day, payload, manifest):
    raw = pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL)
    manifest['checkpoint_sha256'] = hashlib.sha256(raw).hexdigest()
    path = Path(out_dir) / f'warm_{day}.ckpt'
    # Publish manifest before .ckpt so load_latest() never sees an orphan .ckpt if killed mid-save.
    _atomic(path.with_suffix('.json'), json.dumps(manifest, sort_keys=True, indent=2).encode())
    _atomic(path, raw)


def load_latest(out_dir, expected_context_without_boundary):
    if expected_context_without_boundary is None:
        raise ValueError('expected context required')
    expected = expected_context_without_boundary
    if not isinstance(expected, dict):
        expected = asdict(expected)
    if not {'code_hash', 'native_slots', 'native_binary_sha256'} <= expected.keys():
        raise ValueError('expected context must include code_hash and native identity')
    paths = sorted(Path(out_dir).glob('warm_*.ckpt'), reverse=True)
    if not paths:
        raise ValueError('no checkpoint')
    # Refuse the newest invalid/incompatible checkpoint rather than silently falling back.
    path = paths[0]
    try:
        manifest = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != manifest['checkpoint_sha256']:
            raise ValueError('checkpoint checksum mismatch')
        for k in ('symbol', 'code_hash', 'native_slots', 'native_binary_sha256', 'actor_names'):
            if k in expected and (tuple(expected[k]) if k in ('native_slots', 'actor_names') else expected[k]) != (tuple(manifest[k]) if k in ('native_slots', 'actor_names') else manifest[k]):
                raise ValueError(f'context mismatch: {k}')
        payload = pickle.loads(raw)
        return payload, manifest
    except (OSError, KeyError, pickle.UnpicklingError) as exc:
        raise ValueError(f'invalid checkpoint {path}') from exc


def _run(data_dir, out_dir, start, end, symbol, previous_payload=None, previous_manifest=None):
    from backend_nautilus.backtest.cache_build_core import replay_one_day
    from backend_nautilus.backtest.state_checkpoint import RestoreActor, actor_names
    from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, trade_ticks_from_df
    import pandas as pd
    identity = _identity()
    engine, actors, registry, instrument, snapper, strat = _build(data_dir, start, end)
    names = actor_names(actors)
    carry = BarCarry()
    previous_id = None
    inputs = []
    if previous_manifest:
        for key in ('code_hash', 'native_slots', 'native_binary_sha256'):
            if previous_manifest[key] != identity[key]:
                raise ValueError(f'context mismatch: {key}')
        previous_id = previous_manifest['last_trade_id']
        inputs = list(previous_manifest['inputs'])
        carry.last, carry.pending = previous_payload['carry']['last'], previous_payload['carry']['pending']
    context = WarmStateContext(symbol, names, tuple(identity['native_slots']), identity['native_binary_sha256'], identity['code_hash'], 0, 0)
    def restore():
        if previous_payload:
            restore_warm_state(actors, registry, previous_payload['state'], context)
    engine.add_actor(RestoreActor(restore))
    engine.add_strategy(strat)
    try:
        current = date.fromisoformat(previous_manifest['end_day']) + timedelta(days=1) if previous_manifest else start
        while current <= end:
            began = time.monotonic()
            day = current.isoformat()
            frame, info = _day(data_dir, symbol, day, previous_id)
            outcome = replay_one_day(engine=engine, snapper=snapper, instrument=instrument, df=frame,
                trade_ticks_from_df=trade_ticks_from_df, bars_from_df=bars_from_df, bar_carry=carry,
                window_end_ms=int((pd.Timestamp(day, tz='UTC') + pd.Timedelta(days=1)).value // 1000000))
            if not outcome.ok:
                raise RuntimeError(f'{day}: replay failed: {outcome.error}') from outcome.error
            previous_id = int(frame.agg_trade_id.iloc[-1])
            last_ts = int(frame.timestamp.iloc[-1])
            inputs.append(info)
            print(f'{day}: {time.monotonic()-began:.2f}s', flush=True)
            current += timedelta(days=1)
        context = WarmStateContext(symbol, names, tuple(identity['native_slots']), identity['native_binary_sha256'], identity['code_hash'], last_ts, previous_id)
        state = capture_warm_state(actors, registry, context)
        manifest = dict(identity, symbol=symbol, actor_names=list(names), start_day=str(start), end_day=str(end),
                        last_trade_ts_ms=last_ts, last_trade_id=previous_id, inputs=inputs)
        _save(out_dir, str(end), {'state': state, 'carry': {'last': carry.last, 'pending': carry.pending}}, manifest)
    finally:
        engine.dispose()


def bootstrap(data_dir, out_dir, end_day, warmup_days=60, symbol='BTCUSDT'):
    if symbol != 'BTCUSDT' or warmup_days < 1:
        raise ValueError('unsupported symbol or warmup_days')
    end = date.fromisoformat(end_day)
    _run(data_dir, out_dir, end - timedelta(days=warmup_days-1), end, symbol)


def extend(data_dir, out_dir, keep=2):
    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
        raise ValueError('keep must be an integer >= 1')
    identity = _identity()
    payload, manifest = load_latest(out_dir, identity)
    start = date.fromisoformat(manifest['start_day'])
    end = date.fromisoformat(manifest['end_day']) + timedelta(days=1)
    _run(data_dir, out_dir, start, end, manifest['symbol'], payload, manifest)
    _, verified = load_latest(out_dir, identity)
    if verified['end_day'] != str(end):
        raise ValueError('checkpoint did not advance')
    pairs = []
    for path in Path(out_dir).glob('warm_*.ckpt'):
        day = path.stem[5:]
        try:
            if date.fromisoformat(day).isoformat() != day:
                continue
        except ValueError:
            continue
        if path.with_suffix('.json').is_file():
            pairs.append((day, path))
    pairs.sort()
    removed = pairs[:-keep]
    for _, path in removed:
        # Unlink .ckpt before .json so mid-prune termination never leaves an orphan .ckpt.
        path.unlink()
        path.with_suffix('.json').unlink()
    return {'retained': [day for day, _ in pairs[-keep:]],
            'removed': [day for day, _ in removed]}


def _main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Offline UTC-day warm checkpoint builder.')
    parser.add_argument('--extend', action='store_true', required=True,
                        help='Extend the latest warm checkpoint by one UTC day.')
    parser.add_argument('--data-dir', required=True, help='Root data directory.')
    parser.add_argument('--out-dir', required=True, help='Checkpoint output directory.')
    parser.add_argument('--keep', type=int, default=2, help='Number of checkpoints to retain.')
    parser.add_argument('--result-file', default=None,
                        help='Optional path to atomically write the JSON retention result.')
    args = parser.parse_args(argv)
    retention = extend(args.data_dir, args.out_dir, keep=args.keep)
    encoded = json.dumps(retention, sort_keys=True)
    if args.result_file:
        _atomic(Path(args.result_file), encoded.encode('utf-8'))
    else:
        print(encoded, flush=True)


if __name__ == '__main__':
    _main()
