"""Fail closed until the replay/live boundary can be enforced before dispatch."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
import time
from pathlib import Path
import logging

from backend_nautilus.live.warm_state import WarmStateContext, capture_warm_state, restore_warm_state
from nautilus_trader.common.actor import Actor


class WarmRestoreActor(Actor):
    """Restore after canonical actor seeding; never release a failed restore."""

    def __init__(self, actors, registry, prepared, client_getter, failure, request_stop):
        super().__init__()
        self._actors = actors
        self._registry = registry
        self._prepared = prepared
        self._client_getter = client_getter
        self._failure = failure
        self._request_stop = request_stop

    def on_start(self):
        try:
            client = self._client_getter()
            if client is None:
                raise RuntimeError('tape client unavailable')
            restore_warm_state(self._actors, self._registry, self._prepared.blob,
                               self._prepared.context, subset=True)
            client.release()
        except Exception:
            logging.getLogger(__name__).exception('Warm restore failed; tape remains gated')
            self._failure.set()
            self._request_stop()


@dataclass(frozen=True)
class PreparedWarmState:
    blob: bytes
    context: WarmStateContext
    replayed_count: int
    checkpoint_day: str
    carry: dict


def binance_rest_fetch(from_id, base_url=None):
    """Fetch one public futures aggTrades page; never used implicitly."""
    import json
    import urllib.parse
    import urllib.request

    base = (base_url or os.environ.get('RTB_BINANCE_FUTURES_REST', 'https://fapi.binance.com')).rstrip('/')
    query = urllib.parse.urlencode({'symbol': 'BTCUSDT', 'fromId': from_id, 'limit': 1000})
    request = urllib.request.Request(f'{base}/fapi/v1/aggTrades?{query}',
                                     headers={'User-Agent': 'RTB-Flow/1.0'})
    # urlopen raises HTTPError for non-success responses; let startup fail closed.
    with urllib.request.urlopen(request, timeout=30) as response:
        rows = json.load(response)
    return [dict(agg_trade_id=int(r['a']), price=float(r['p']), quantity=float(r['q']),
                 timestamp=int(r['T']), is_buyer_maker=bool(r['m']),
                 **({'first_trade_id': int(r['f']), 'last_trade_id': int(r['l'])}
                    if 'f' in r and 'l' in r else {})) for r in rows]


def prepare_warm_state(warm_state_dir, data_dir, now_ms, rest_fetch, *, max_lag_ms=5000):
    """Restore a checkpoint and replay complete local days plus a partial REST day."""
    import pandas as pd
    from backend_nautilus.live import warm_checkpoint as checkpoint
    from backend_nautilus.backtest.cache_build_core import replay_one_day
    from backend_nautilus.backtest.state_checkpoint import RestoreActor, actor_names
    from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, trade_ticks_from_df

    if max_lag_ms < 0:
        raise ValueError('max_lag_ms must be nonnegative')
    identity = checkpoint._identity()
    payload, manifest = checkpoint.load_latest(warm_state_dir, dict(identity, symbol='BTCUSDT'))
    checkpoint_day = manifest['end_day']
    start = datetime.fromisoformat(manifest['start_day']).date()
    today = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date()
    day = datetime.fromisoformat(checkpoint_day).date() + timedelta(days=1)
    if day > today:
        raise ValueError('checkpoint is not before today')
    missing = next((day + timedelta(days=i) for i in range((today - day).days)
                    if not (Path(data_dir) / 'btcusdt' / 'aggTrades' /
                            f'{(day + timedelta(days=i)).isoformat()}.parquet').exists()), None)
    engine, actors, registry, instrument, snapper, strat = checkpoint._build(data_dir, start, today)
    carry = BarCarry()
    carry.last, carry.pending = payload['carry']['last'], payload['carry']['pending']
    last_id, last_ts = manifest['last_trade_id'], manifest['last_trade_ts_ms']
    context = WarmStateContext('BTCUSDT', actor_names(actors), tuple(identity['native_slots']),
                               identity['native_binary_sha256'], identity['code_hash'], last_ts, last_id)
    count = 0
    def restore():
        checkpoint.restore_warm_state(actors, registry, payload['state'], context)
    engine.add_actor(RestoreActor(restore))
    engine.add_strategy(strat)
    def replay(frame, end):
        result = replay_one_day(engine=engine, snapper=snapper, instrument=instrument, df=frame,
            trade_ticks_from_df=trade_ticks_from_df, bars_from_df=bars_from_df,
            bar_carry=carry, window_end_ms=end)
        if not result.ok:
            raise RuntimeError('warm replay failed') from result.error
    try:
        tape_root = Path(data_dir) / 'btcusdt' / 'aggTrades_tape'
        while day < today and (missing is None or (tape_root.exists() and day != missing)):
            frame, _ = checkpoint._day(data_dir, 'BTCUSDT', day.isoformat(), last_id)
            replay(frame, int(pd.Timestamp(day + timedelta(days=1), tz='UTC').value // 1000000))
            last_id, last_ts = int(frame.agg_trade_id.iloc[-1]), int(frame.timestamp.iloc[-1])
            count += len(frame)
            day += timedelta(days=1)
        rows = []
        if tape_root.exists():
            from backend_nautilus.live.tape_recorder import TapeRecorder
            tape = TapeRecorder(tape_root)
            try:
                tape_day = day
                while tape_day <= today:
                    frame = tape.read_contiguous(tape_day.isoformat(), last_id + 1)
                    if frame.empty:
                        break
                    lower = int(pd.Timestamp(tape_day, tz='UTC').value // 1000000)
                    upper = lower + 86400000
                    valid = True
                    for row in frame.to_dict('records'):
                        trade_id, timestamp = int(row['agg_trade_id']), int(row['timestamp'])
                        if trade_id != last_id + 1 or timestamp < last_ts or not lower <= timestamp < upper:
                            valid = False
                            break
                        rows.append(row)
                        last_id, last_ts = trade_id, timestamp
                    if not valid:
                        break
                    tape_day += timedelta(days=1)
            finally:
                tape.stop()
        next_call = None
        if missing is not None and last_ts < now_ms - max_lag_ms:
            if rows:
                logging.getLogger(__name__).warning('Missing %s; catching up remaining gap from REST', missing)
            else:
                logging.getLogger(__name__).warning('Missing %s; catching up entire checkpoint gap from REST', missing)
        while last_ts < now_ms - max_lag_ms:
            if missing is not None and now_ms - last_ts > 36 * 3600 * 1000:
                raise ValueError(f'{missing}: missing aggTrades; REST gap exceeds 36 hours from checkpoint')
            if next_call is not None:
                time.sleep(max(0., next_call - time.monotonic()))
            next_call = time.monotonic() + 1.01
            page = rest_fetch(last_id + 1)
            if not page:
                raise ValueError('REST returned no trades before freshness target')
            for row in page:
                trade_id, timestamp = int(row['agg_trade_id']), int(row['timestamp'])
                if trade_id != last_id + 1:
                    raise ValueError(f'REST expected id {last_id + 1}, actual {trade_id}')
                if timestamp < last_ts or timestamp >= int(pd.Timestamp(today + timedelta(days=1), tz='UTC').value // 1000000):
                    raise ValueError('REST timestamp outside ordered current day')
                if timestamp < int(pd.Timestamp(day, tz='UTC').value // 1000000):
                    raise ValueError('REST timestamp before checkpoint day boundary')
                rows.append(row)
                last_id, last_ts = trade_id, timestamp
        if rows:
            frame = pd.DataFrame(rows)
            day_ms = 86400000
            for _, group in frame.groupby(frame['timestamp'] // day_ms, sort=True):
                end = min((int(group.timestamp.iloc[0]) // day_ms + 1) * day_ms, last_ts + 1)
                replay(group.reset_index(drop=True), end)
            count += len(frame)
        elif count == 0:
            # No engine run occurred, so RestoreActor.on_start has not fired.
            restore()
        context = WarmStateContext('BTCUSDT', actor_names(actors), tuple(identity['native_slots']),
                                   identity['native_binary_sha256'], identity['code_hash'], last_ts, last_id)
        return PreparedWarmState(capture_warm_state(actors, registry, context), context, count,
                                 checkpoint_day, {'last': carry.last, 'pending': carry.pending})
    finally:
        engine.dispose()


def require_safe_live_boundary():
    raise RuntimeError(
        'warm startup unavailable: live trade boundary cannot yet be gated before '
        'canonical actors and bar aggregation; use --cold-start explicitly'
    )
