"""Transfer indicator state without replacing a fresh actor's runtime wiring."""
from dataclasses import dataclass, fields
import io

from backend_nautilus.backtest.state_checkpoint import _Pickler, _Unpickler, actor_names

# Calculator state, event cursors, warmup and exchange-time publication state.
STATE_ATTRIBUTES = frozenset('''_calc _ohlcv_calc _bar_stats_calc _volume _trades
_trade_count _seeded _oi_tracker _current_period_ms _last_ps_ms _is_warmed_up
_history_len _has_data _current_price _events _next_idx _cvd_calc _last_date
_last_weekly_reset _last_quarterly_reset _delta_calc _agg_tracker
_last_sim_ts_s _seeded_tfs _imbalance_warmup_result _bar_seen_tfs _last_update_ts_s
_last_price _inds _warn_counts _engine _general_accumulators_seeded
_last_publish_ts_ms _last_live_publish_ts_ms _bars_1h _bars_1d _hour_bar _day_bar
_refreshed_day_ms _vp_bars_1h _vp_bars_1d _vp_hour_bar _vp_day_bar
_vp_refreshed_day_ms _footprint_pending_cap_warned _warned_missing_oi'''.split())
# Target-owned references, configuration and subscription maps are not transferred.
RUNTIME_ATTRIBUTES = frozenset('''_registry _data_dir _replay_start_ms _instrument_id
_bar_type_1d _strict_warmup _tfs _enable_daily_reset _bar_types _oi_lookup
_tfs_by_duration _date_from_ms _symbol _publish_interval_ms _bar_type_map
_native_slot _keys _daily_alert_seq _weekly_alert_seq _quarterly_alert_seq'''.split())


@dataclass(frozen=True)
class WarmStateContext:
    symbol: str
    actor_names: tuple
    native_slots: tuple
    native_binary_sha256: str | None
    code_hash: str
    last_trade_ts_ms: int
    last_trade_id: int


def capture_warm_state(actors, registry, context) -> bytes:
    names = actor_names(actors)
    if names != context.actor_names:
        raise ValueError('actor names mismatch')
    states = {}
    for actor, name in zip(actors, names):
        attrs = vars(actor)
        unknown = set(attrs) - STATE_ATTRIBUTES - RUNTIME_ATTRIBUTES
        if unknown:
            raise ValueError(f'unknown actor attributes: {sorted(unknown)}')
        states[name] = {k: v for k, v in attrs.items() if k in STATE_ATTRIBUTES}
    buf = io.BytesIO()
    _Pickler(buf, registry=registry, actors=actors, snapper=None).dump(
        {'context': context, 'actors': states, 'registry': dict(registry._store)})
    return buf.getvalue()


def restore_warm_state(actors, registry, blob, expected, *, subset=False) -> WarmStateContext:
    try:
        target_names = actor_names(actors)
        mapping = {}
        absent = {}
        if subset:
            # Canonical checkpoint names carry a plan-relative ordinal; identity is
            # the class plus native slot, not the ordinal in either plan.
            identities = [name.split(':', 1)[1] for name in expected.actor_names]
            target_identities = [name.split(':', 1)[1] for name in target_names]
            if len(set(identities)) != len(identities) or len(set(target_identities)) != len(target_identities):
                raise ValueError('ambiguous actor identity')
            target_by_identity = dict(zip(target_identities, actors))
            if not set(target_by_identity) <= set(identities):
                raise ValueError('actor names mismatch')
            mapping = {name: target_by_identity[identity] for name, identity in zip(expected.actor_names, identities)
                       if identity in target_by_identity}
            absent = {name: object() for name in expected.actor_names if name not in mapping}
        unpickler = _Unpickler(io.BytesIO(blob), registry=registry, actors=actors, snapper=None)
        if subset:
            unpickler._actors = {**mapping, **absent}
        payload = unpickler.load()
        context = payload['context']
        if not isinstance(context, WarmStateContext):
            raise ValueError('invalid context')
        for field in fields(context):
            if field.name not in ('last_trade_ts_ms', 'last_trade_id') and getattr(context, field.name) != getattr(expected, field.name):
                raise ValueError(f'context mismatch: {field.name}')
        names = actor_names(actors)
        states = payload['actors']
        if tuple(states) != context.actor_names or (not subset and names != context.actor_names):
            raise ValueError('actor names mismatch')
        if subset:
            names = tuple(name for name in context.actor_names if name in mapping)
            actors = [mapping[name] for name in names]
            omitted_ids = {id(value) for value in absent.values()}
            class _ReferenceCheck(_Pickler):
                def persistent_id(self, obj):
                    if id(obj) in omitted_ids:
                        raise ValueError('restored state references absent actor')
                    return super().persistent_id(obj)
            _ReferenceCheck(io.BytesIO(), registry=registry, actors=actors, snapper=None).dump(
                [states[name] for name in names])
        for actor, name in zip(actors, names):
            if not isinstance(states[name], dict) or set(states[name]) - STATE_ATTRIBUTES:
                raise ValueError(f'unknown state attributes: {name}')
            if set(states[name]) - set(vars(actor)):
                raise ValueError(f'missing target state attributes: {name}')
        saved_registry = payload['registry']
        if not isinstance(saved_registry, dict):
            raise ValueError('invalid registry')
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError('invalid warm state') from exc
    for actor, name in zip(actors, names):
        vars(actor).update(states[name])
    registry._store.clear()
    registry._store.update(saved_registry)
    return context
