"""OHLCV actor backed by the pinned native indicator engine."""
from dataclasses import replace
import math
import pickle
from datetime import datetime, timedelta, timezone
from typing import Iterable, Sequence

from nautilus_trader.model.data import DataType
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import ComponentId
from nautilus_trader.config import ActorConfig

from backend_nautilus.indicators.base_accumulator_actor import INSTRUMENT_ID_STR, _bar_type_to_tf
from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor, OHLCVSnapshot
from backend_nautilus.indicators.general.price_levels_actor import (
    PriceLevelsActor, PriceLevelsSnapshot, _bar_type_to_tf as _price_tf,
)
from backend_nautilus.data.oi_lookup import OILookup
from backend_nautilus.indicators.general.bar_stats_actor import logger as bar_stats_logger
from backend_nautilus.data.klines import aggregate_klines_1h
from backend_nautilus.data.klines_1d import aggregate_klines_1d
from backend_nautilus.indicators.general.vwap_multiperiod_actor import _make_bar_type_1d
from backend_nautilus.indicators.general.vwap_actor import VWAPSnapshot
from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor, VolumeSnapshot, TradesSnapshot
from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor, logger as oi_logger
from backend_nautilus.indicators.general.open_interest import OITracker
from types import MappingProxyType, SimpleNamespace
from backend_nautilus.indicators.general.funding_actor import _make_bar_type_agg as _funding_bar, _bar_type_to_tf as _funding_tf
from backend_nautilus.indicators.general.net_positions_actor import NetPositionsActor, _make_bar_type_agg as _net_bar, _bar_type_to_tf as _net_tf
from backend_nautilus.indicators.general.volume_profile_actor import VolumeProfileActor
from backend_nautilus.indicators.general.volume_profile_history import daily_refresh_windows
from backend_nautilus.indicators.orderflow.aggressive_actor import (
    AggressiveOrderTrackerActor, AggressiveSnapshot, _bar_type_to_snapshot_tf,
)
from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor, FootprintSnapshot, _bar_type_to_tf as _footprint_tf
from backend_nautilus.indicators.orderflow.footprint import logger as footprint_logger
from backend_nautilus.indicators.orderflow.sweep_actor import SweepActor, SweepSnapshot, _bar_type_to_tf as _sweep_tf
from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor, CVDSnapshot, _next_utc_quarter_start_ns
from backend_nautilus.indicators.orderflow.cvd import CONFLUENCE_TFS, TIMEFRAMES as CVD_TIMEFRAMES
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor, DeltaSnapshot
from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor, ImbalanceSnapshot, _ALL_TFS, _bar_type_to_tf as _imbalance_tf
from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor, AbsorptionSnapshot, _make_bar_type_agg as _absorption_bar, _bar_type_to_tf as _absorption_tf
from backend_nautilus.indicators.orderflow.trapped_actor import TrappedActor, TrappedSnapshot, _bar_type_to_tf as _trapped_tf
from backend_nautilus.indicators.orderflow.imbalance_warmup import ImbalanceWarmupResult, warm_imbalance_from_aggtrades
from backend_nautilus.indicators.orderflow.imbalance import TIMEFRAMES as IMBALANCE_TIMEFRAMES
from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import AggTradeOrderFlowExtrasActor, AggTradeOrderFlowExtrasSnapshot, _bar_type_to_tf as _extras_tf
from backend_nautilus.indicators.technical.technical_actor import _TF_TO_BAR_SPEC
from nautilus_trader.model.data import BarSpecification, BarType
from nautilus_trader.model.enums import PriceType
from backend_nautilus.indicators.orderflow.trade_velocity_actor import TradeVelocityActor
from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor, _make_bar_type_agg as _liquidation_bar, _bar_type_to_tf as _liquidation_tf, logger as liquidation_logger
from backend.indicators.orderflow.liquidations import logger as liquidation_tracker_logger, CASCADE_WINDOW_MAXLEN, WINDOW_MAXLEN_BY_TF
from backend_nautilus.indicators.orderflow.oi_signals_actor import logger as oi_signals_logger
from backend_nautilus.indicators.orderflow.flow_confluence import flow_confluence_score
from backend_nautilus.native.engine_native import load_native

NATIVE_ACTOR_SLOTS = MappingProxyType({"ohlcv": "OHLCVActor", "price_levels": "PriceLevelsActor", "aggressive": "AggressiveOrderTrackerActor", "vwap_multiperiod": "VwapMultiperiodActor", "volume_profile": "VolumeProfileActor", "bar_stats": "BarStatsActor", "footprint": "FootprintActor", "sweep": "SweepActor", "cvd": "CVDActor", "delta": "DeltaActor", "imbalance": "ImbalanceActor", "absorption": "AbsorptionActor", "extras": "AggTradeOrderFlowExtrasActor", "velocity": "TradeVelocityActor", "flow_ema": "FlowEmaActor", "level_rejection": "LevelRejectionActor", "trapped": "TrappedActor", "changepoint": "ChangepointActor", "oi_signals": "OISignalsActor", "flow_confluence": "FlowConfluenceActor", "vwap": "VWAPActor", "general_accumulators": "GeneralAccumulatorsActor", "oi_tracker": "OITrackerActor", "funding": "FundingActor", "net_positions": "NetPositionsActor", "liquidation": "LiquidationActor", "technical": "TechnicalIndicatorsActor"})

NATIVE_ENGINE_SHA256 = '835274a452383e44419fe032c9ae8614d715e9aaaeeb45327ca0f3ebe590a1ed'


def _liquidation_event(data):
    """Normalize a plain forceOrder event before borrowing the engine."""
    if type(data) is not dict or any(
        type(value) not in (float, int, str, type(None)) for value in data.values()
    ):
        raise TypeError("liquidation requires a plain dict of builtin values")
    quantity = float(data.get("quantity", 0.0) or 0.0)
    price = float(data.get("price", 0.0) or 0.0)
    timestamp = int(data.get("timestamp", 0) or 0)
    if not -(1 << 63) <= timestamp < (1 << 63):
        raise ValueError("liquidation timestamp outside i64 range")
    side = str(data.get("side", "SELL") or "SELL").upper()
    return quantity, price, timestamp, side


def _oi_signals_values(oi, delta_get, bar):
    """Normalize external values in the reference actor's statement order."""
    if type(oi) not in (float, type(None)):
        raise TypeError("oi signals OI requires exact float or None")
    if oi is None:
        return None
    delta = delta_get()
    if type(delta) not in (int, float, str, bool, type(None)):
        raise TypeError("oi signals delta requires a plain builtin value")
    delta = 0.0 if delta is None else float(delta)
    return (oi, delta, float(bar.open), float(bar.close))


def _changepoint_delta(value):
    """Normalize the reference actor's delta before borrowing the engine."""
    if type(value) not in (int, float, str, bool, type(None), list, dict, tuple):
        raise TypeError("changepoint delta requires a plain builtin value")
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = 0.0
    return number if math.isfinite(number) else 0.0


def _check_net_event(event):
    if type(event) is not dict or any(type(key) is not str for key in event):
        raise TypeError("net positions requires plain builtin events")
    if type(event.get("timestamp")) is not int:
        raise TypeError("net positions requires an integer timestamp")
    if any(type(event[key]) not in (int, float, str, bool, type(None))
           for key in ("longAccount", "shortAccount", "longShortRatio", "price") if key in event):
        raise TypeError("net positions requires plain builtin values")


def _volume_profile_seed_trade_state(engine, calc):
    profiles = []
    for tf in ('4h', '1D', '1W'):
        profile = calc._trade_calcs[tf]._profile
        rows = []
        for price, values in profile.items():
            if type(price) not in (int, float) or type(values) is not dict or any(type(key) is not str for key in values):
                raise TypeError("volume profile seed requires plain builtin levels")
            numbers = (price, values['vol'], values['buy'], values['sell'])
            if any(type(value) not in (int, float) for value in numbers):
                raise TypeError("volume profile seed requires plain builtin numbers")
            rows.append(numbers)
        profiles.append(rows)
    starts = [calc._bar_starts[tf] for tf in ('4h', '1D', '1W')]
    if any(type(start) is not int for start in starts):
        raise TypeError("volume profile seed requires builtin start times")
    naked = calc._naked.get_all_by_category()
    if type(naked) is not dict or any(type(key) is not str for key in naked):
        raise TypeError("volume profile seed requires plain builtin groups")
    groups = []
    for name in ('4h', 'daily', 'weekly', 'monthly'):
        group = naked[name]
        if type(group) is not list:
            raise TypeError("volume profile seed requires plain builtin groups")
        rows = []
        for row in group:
            if type(row) is not dict or any(type(key) is not str for key in row):
                raise TypeError("volume profile seed requires plain builtin rows")
            price, timeframe, date, volume = (row['price'], row['timeframe'], row['date_formed'], row['volume'])
            if type(price) not in (int, float) or type(volume) not in (int, float) or type(timeframe) is not str or type(date) is not str:
                raise TypeError("volume profile seed requires plain builtin values")
            rows.append((price, timeframe, date, volume))
        groups.append(rows)
    engine.volume_profile_seed_trade_state(profiles, starts, groups)


def _check_pre_epoch_bar(bar, tf):
    start = bar.ts_event // 1_000_000 - CVD_TIMEFRAMES[tf] * 1000
    if start < 0:
        datetime.fromtimestamp(start / 1000, tz=timezone.utc)


def _calendar_day_ms(ts_ns):
    """Use the reference actors' float-second datetime rounding for UTC dates."""
    date = datetime.fromtimestamp(ts_ns / 1e9, tz=timezone.utc).date()
    return (date.toordinal() - datetime(1970, 1, 1).date().toordinal()) * 86_400_000


def _price_levels_seed(engine, rows):
    if type(rows) is not list or any(
        type(row) is not dict or any(type(k) is not str or type(v) not in (int, float, str, bool, type(None))
                                    for k, v in row.items())
        for row in rows
    ):
        raise TypeError("price levels seed requires plain builtin rows")
    if not rows:
        return
    from backend_nautilus.indicators.general.price_levels import PERIODS, PriceLevelTracker
    tracker = PriceLevelTracker()
    tracker.seed_from_daily_klines(rows)
    engine.seed_price_levels(
        [tracker._high[p] for p in PERIODS], [tracker._low[p] for p in PERIODS],
        [tracker._prev_high[p] for p in PERIODS], [tracker._prev_low[p] for p in PERIODS],
        [int(tracker._period_start[p].timestamp() * 1000) for p in PERIODS],
        [tracker._current_complete[p] for p in PERIODS],
    )


def _price_levels_trade(engine, ts_ns, price):
    if type(ts_ns) is int and type(price) is float and 1_000_000 <= ts_ns <= (1 << 64) - 1:
        writes = engine.price_levels_start_trade(ts_ns, price)
        if writes is not None:
            return writes
        needs_bounds = True
    else:
        needs_bounds = engine.price_levels_begin_trade(ts_ns, price)
    ts = ts_ns // 1_000_000
    if ts == 0:
        from backend_nautilus.indicators.errors import MissingSimTimeError
        raise MissingSimTimeError(
            "PriceLevelTracker.update() requiere ts_ms (sim-time) > 0. El Actor siempre lo inyecta desde tick.ts_event — recibir 0/None indica un wiring bug, no una condición de runtime válida."
        )
    bounds = None
    if needs_bounds:
        from backend_nautilus.indicators.general.price_levels import PERIODS, _current_period_start
        now = datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc)
        current, previous = [], []
        for period in PERIODS:
            cur = _current_period_start(period, now)
            prev = _current_period_start(period, cur - timedelta(milliseconds=1))
            current.append(int(cur.timestamp() * 1000))
            previous.append(int(prev.timestamp() * 1000))
        bounds = (current, previous)
    return engine.price_levels_on_trade(ts_ns, price, bounds)


class _NativeImbalanceCalculatorView:
    """Calculator interface over the host's shared native imbalance state."""

    def __init__(self, host):
        self._host = host
        self._detached_engine = None

    @property
    def _engine(self):
        return self._host._engine if self._detached_engine is None else self._detached_engine

    def detach(self):
        self._detached_engine = pickle.loads(pickle.dumps(self._host._engine))

    def get_all_indicators(self, timeframe):
        return self._engine.imbalance_state()[timeframe]

    def get_current_indicators(self, timeframe):
        return self._engine.imbalance_current_indicators(timeframe)

    def add_trade(self, trade):
        self._engine.imbalance_on_trade(
            -1000, trade["price"], trade["quantity"], trade["is_buyer_maker"]
        )

    def close_period(self, timeframe):
        if timeframe not in IMBALANCE_TIMEFRAMES:
            raise KeyError(timeframe)
        self._engine.imbalance_on_bar(timeframe, 0, 0)
        indicators = self.get_all_indicators(timeframe)
        fields = ("buy_zones", "sell_zones", "buy_count", "sell_count",
                  "stacked_buy", "stacked_sell", "stacked_buy_count", "stacked_sell_count",
                  "stacked_buy_zone", "stacked_sell_zone", "dominant", "diagonal_buy", "diagonal_sell")
        return {field: indicators[f"imbalance_{field}_{timeframe}"] for field in fields}


class NativeEngineActor(OHLCVActor):
    """Use the same subscriptions and published data as OHLCVActor."""

    def __init__(self, *args, slot="ohlcv", engine=None, replay_start_ms=0, imbalance_warmup_trades=None, **kwargs):
        if slot not in NATIVE_ACTOR_SLOTS:
            raise ValueError(f"unknown native engine slot: {slot}")
        self._native_slot = slot
        self._footprint_pending_cap_warned = False
        super().__init__(*args, actor_config=ActorConfig(component_id=ComponentId(f"NativeEngine-{NATIVE_ACTOR_SLOTS[slot]}")), **kwargs)
        del self._ohlcv_calc
        self._engine = engine if engine is not None else load_native(NATIVE_ENGINE_SHA256).IndicatorEngine()
        self._keys = self._engine.key_table()
        self._replay_start_ms = replay_start_ms
        if slot == "imbalance":
            self._imbalance_warmup_result = None
            if imbalance_warmup_trades is not None:
                self.seed_from_aggtrades(imbalance_warmup_trades, replay_start_ms=replay_start_ms)
        self._general_accumulators_seeded = False
        self._last_publish_ts_ms = -250
        self._bar_type_1d = None
        self._vp_bars_1h = None
        self._vp_bars_1d = None
        self._vp_hour_bar = None
        self._vp_day_bar = None
        self._vp_refreshed_day_ms = 0
        if slot == "technical":
            self._bar_type_map = {}
        if slot == "liquidation":
            reference = LiquidationActor(self._registry, data_dir=self._data_dir, replay_start_ms=replay_start_ms)
            self._events = reference._events
            self._next_idx = 0
        if slot == "net_positions":
            reference = NetPositionsActor(self._registry, data_dir=self._data_dir, replay_start_ms=replay_start_ms)
            if type(reference._events) is not list:
                raise TypeError("net positions requires a plain builtin event list")
            for event in reference._events:
                _check_net_event(event)
            self._engine.net_positions_seed(reference._events)
        if slot in ("bar_stats", "oi_tracker", "oi_signals"):
            self._oi_lookup = OILookup(data_dir=self._data_dir, symbol="btcusdt")
            self._warned_missing_oi = {tf: False for tf in self._tfs} if slot == "oi_signals" else False

    def seed_from_aggtrades(
        self, trades: Iterable[dict], *, replay_start_ms: int,
        timeframes: Sequence[str] = _ALL_TFS,
    ) -> ImbalanceWarmupResult:
        """Reseed the native calculator and return the reference warmup result."""
        if type(replay_start_ms) is not int or type(timeframes) not in (list, tuple) or any(type(tf) is not str for tf in timeframes):
            raise TypeError("imbalance seed requires a builtin timestamp and timeframes")
        rows = list(trades)
        if any(type(row) is not dict or any(type(key) is not str for key in row) or any(
            key in row and type(row[key]) not in (int, float) for key in ('timestamp', 'price', 'quantity')
        ) or ('is_buyer_maker' in row and type(row['is_buyer_maker']) is not bool) for row in rows):
            raise TypeError("imbalance seed requires plain builtin rows")
        result = warm_imbalance_from_aggtrades(rows, replay_start_ms=replay_start_ms, timeframes=timeframes)
        previous = self._imbalance_warmup_result
        if previous is not None:
            previous.calculator.detach()
        self._engine.imbalance_seed(rows, replay_start_ms, list(timeframes))
        result = replace(result, calculator=_NativeImbalanceCalculatorView(self))
        self._imbalance_warmup_result = result
        return result

    def on_start(self):
        if self._native_slot == "technical":
            for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
                bar_type = BarType(self._instrument_id, BarSpecification(step, agg, PriceType.LAST))
                self._bar_type_map[str(bar_type)] = tf
                self.subscribe_bars(bar_type)
            for key, value in self._engine.technical_seed():
                self._registry.set(key, value)
        elif self._native_slot == "liquidation":
            for tf in ("5m", "15m", "1h", "4h", "1D"):
                self._bar_types[tf] = _liquidation_bar(self._instrument_id, tf)
            self.subscribe_trade_ticks(self._instrument_id)
            for bar_type in self._bar_types.values():
                self.subscribe_bars(bar_type)
            if all(value is None for value in self._engine.liquidation_state().values()):
                liquidation_logger.info("LiquidationsActor: no forceOrder/liquidation reference data loaded — all liq_* keys will degrade to None for this run.")
                self._publish_none()
        elif self._native_slot == "net_positions":
            self._bar_types["1h"] = _net_bar(self._instrument_id, "1h")
            self.subscribe_trade_ticks(self._instrument_id)
            self.subscribe_bars(self._bar_types["1h"])
            if all(value is None for value in self._engine.net_positions_state().values()):
                self._publish_none()
        elif self._native_slot == "funding":
            self._bar_types["1h"] = _funding_bar(self._instrument_id, "1h")
            self.subscribe_trade_ticks(self._instrument_id)
            self.subscribe_bars(self._bar_types["1h"])
            if all(value is None for value in self._engine.funding_state().values()):
                self._publish_none()
        elif self._native_slot == "oi_tracker":
            self.subscribe_trade_ticks(self._instrument_id)
            self._seed_from_oi_lookup()
        elif self._native_slot == "general_accumulators":
            self._setup_bar_types()
            self._subscribe_all()
            self._seed_all(self._replay_start_ms)
        elif self._native_slot == "vwap":
            self._bar_type_1d = _make_bar_type_1d(self._instrument_id)
            self._seed_from_klines()
            self.subscribe_trade_ticks(self._instrument_id)
            self.subscribe_bars(self._bar_type_1d)
        elif self._native_slot in ("changepoint", "oi_signals"):
            self._setup_bar_types()
            self._subscribe_all()
            self._seed_all()
        elif self._native_slot == "trapped":
            TrappedActor.on_start(self)
        elif self._native_slot in ("level_rejection", "flow_confluence"):
            self._setup_bar_types()
            self._subscribe_all()
            self._seed_all()
        elif self._native_slot == "flow_ema":
            for tf in CVD_TIMEFRAMES:
                data_type = DataType(DeltaSnapshot, metadata={"tf": tf})
                self.msgbus.subscribe(topic=f"data.{data_type.topic}", handler=self.handle_data)
        elif self._native_slot == "velocity":
            TradeVelocityActor.on_start(self)
        elif self._native_slot == "extras":
            # The Python actor starts unseeded and does not reset on resume.
            AggTradeOrderFlowExtrasActor.on_start(self)
        elif self._native_slot == "absorption":
            for tf in _ALL_TFS:
                self._bar_types[tf] = _absorption_bar(self._instrument_id, tf)
            self._seed_all_from_klines()
            self.subscribe_trade_ticks(self._instrument_id)
            for bar_type in self._bar_types.values():
                self.subscribe_bars(bar_type)
        elif self._native_slot == "imbalance":
            ImbalanceActor.on_start(self)
        elif self._native_slot == "delta":
            self._setup_bar_types()
            self._subscribe_all()
            self._schedule_daily_reset()
            self._seed_all(self._replay_start_ms)
        elif self._native_slot == "cvd":
            self._setup_bar_types()
            self._subscribe_all()
            self._schedule_resets()
            self._seed_all_from_parquet(self._replay_start_ms)
        elif self._native_slot == "sweep":
            # SweepActor has no replay-start seed; the native seed is unused.
            SweepActor.on_start(self)
        elif self._native_slot == "footprint":
            self._setup_bar_types()
            self._seed_footprint()
            self._subscribe_all()
        elif self._native_slot == "volume_profile":
            self._seed()
            self.subscribe_trade_ticks(self._instrument_id)
        elif self._native_slot == "vwap_multiperiod":
            self._bar_type_1d = _make_bar_type_1d(self._instrument_id)
            self._seed()
            self.subscribe_trade_ticks(self._instrument_id)
            self.subscribe_bars(self._bar_type_1d)
        elif self._native_slot == "price_levels":
            PriceLevelsActor.on_start(self)
        elif self._native_slot == "aggressive":
            AggressiveOrderTrackerActor.on_start(self)
        else:
            super().on_start()

    def seed_mark_events(self, events):
        def plain(value):
            if type(value) is dict:
                return all(type(key) is str and plain(item) for key, item in value.items())
            if type(value) in (list, tuple):
                return all(plain(item) for item in value)
            return type(value) in (int, float, str, bool, type(None))
        if type(events) is not list or not plain(events):
            raise TypeError("seed_mark_events requires plain builtin events")
        for key, value in self._engine.funding_seed(events):
            self._registry.set(key, value)

    def _liquidation_apply(self, result):
        writes, warnings = result
        if warnings[0]:
            liquidation_tracker_logger.warning("LiquidationTracker: _cascade_window reached maxlen=%d — events older than the newest %d may have been evicted before the 60s cutoff could prune them (stalled-timestamp feed?).", CASCADE_WINDOW_MAXLEN, CASCADE_WINDOW_MAXLEN)
        if warnings[1]:
            liquidation_tracker_logger.warning("LiquidationTracker: a per-timeframe window reached its maxlen (stalled-timestamp feed?).")
        for key, value in writes:
            self._registry.set(key, value)

    def _liquidation_due(self, ts_ms):
        due = []
        while self._next_idx < len(self._events) and self._events[self._next_idx]["timestamp"] <= ts_ms:
            try:
                due.append(_liquidation_event(self._events[self._next_idx]))
            except Exception:
                if due:
                    _, warnings = self._engine.liquidation_seed(due)
                    self._liquidation_apply(([], warnings))
                raise
            self._next_idx += 1
        return due

    @property
    def seed_events(self):
        if self._native_slot not in ("net_positions", "liquidation"):
            raise AttributeError(f"'{NATIVE_ACTOR_SLOTS[self._native_slot]}' object has no attribute 'seed_events'")
        return self._seed_events

    def _seed_events(self, events):
        if self._native_slot == "net_positions":
            if not events:
                raise NotImplementedError("empty net positions seed cannot safely reset native has_data while preserving shared engine state")
            writes = []
            for event in events:
                if type(event) is not dict or any(type(key) is not str for key in event):
                    raise TypeError("net positions requires plain builtin events")
                values = {}
                for key in ("longAccount", "shortAccount", "longShortRatio", "price"):
                    value = event.get(key, 0.0)
                    if type(value) not in (int, float, str, bool, type(None)):
                        raise TypeError("net positions requires plain builtin values")
                    values[key] = float(value)
                timestamp = event["timestamp"]
                if type(timestamp) not in (int, float, str, bool):
                    raise TypeError("net positions requires a plain builtin timestamp")
                values["timestamp"] = int(timestamp)
                writes = self._engine.net_positions_on_data(values)
            for key, value in writes:
                self._registry.set(key, value)
            return
        if type(events) is not list:
            raise TypeError("liquidation requires a plain builtin event list")
        self._liquidation_apply(self._engine.liquidation_seed([_liquidation_event(event) for event in events]))

    def inject_liquidation_live(self, event):
        self._liquidation_apply(self._engine.liquidation_inject_live(_liquidation_event(event)))

    def _publish_none(self):
        state = self._engine.liquidation_state() if self._native_slot == "liquidation" else self._engine.net_positions_state() if self._native_slot == "net_positions" else self._engine.funding_state()
        for key, value in state.items():
            self._registry.set(key, value)

    def _get_current_indicators(self):
        return self._engine.liquidation_state() if self._native_slot == "liquidation" else self._engine.net_positions_state() if self._native_slot == "net_positions" else self._engine.funding_state()

    def inject_net_live(self, event):
        _check_net_event(event)
        for key, value in self._engine.net_positions_on_data(event):
            self._registry.set(key, value)

    def _seed_from_oi_lookup(self):
        if self._engine.oi_tracker_state()[8]:
            return
        reference = SimpleNamespace(_seeded=False, _oi_lookup=self._oi_lookup,
                                    _date_from_ms=self._replay_start_ms,
                                    _oi_tracker=OITracker(rest_client=None))
        OITrackerActor._seed_from_oi_lookup(reference)
        for key, value in self._engine.oi_tracker_seed(self._replay_start_ms, dict(self._oi_lookup.map)):
            self._registry.set(key, value)

    def inject_oi_live(self, oi_value, ts_ms):
        if type(oi_value) is not float or type(ts_ms) is not float:
            raise TypeError("inject_oi_live: oi_value/ts_ms must be float")
        timestamp_int = int(ts_ms)
        if not -(1 << 127) <= timestamp_int < (1 << 127):
            raise ValueError("inject_oi_live: timestamp outside i128 range")
        period = (timestamp_int // 300_000) * 300_000
        if period <= self._engine.oi_tracker_state()[7]:
            return
        if not self._engine.oi_tracker_claim_period(period):
            return
        self._engine.oi_tracker_push_short(round(oi_value, 4), float(ts_ms))
        self._engine.oi_tracker_push_price(float(ts_ms))
        if ts_ms - self._engine.oi_tracker_state()[4] >= 1_800_000:
            self._engine.oi_tracker_push_long(round(oi_value, 4), float(ts_ms))
            self._engine.oi_tracker_set_long_ts(float(ts_ms))
            self._engine.oi_tracker_push_week(oi_value, float(ts_ms))
        for key, value in self._engine.oi_tracker_compute(oi_value, float(ts_ms)):
            self._registry.set(key, value)
        oi_logger.debug("OITrackerActor.inject_oi_live: oi=%.4f ts_ms=%d — indicators updated.", oi_value, ts_ms)

    def seed_history(self, tf, klines, replay_start_ms):
        if type(tf) is not str or type(replay_start_ms) is not int or type(klines) is not list or any(
            type(row) is not dict or any(
                type(key) is not str or type(value) not in (int, float, str, bool, type(None))
                for key, value in row.items()
            ) for row in klines
        ):
            raise TypeError("absorption seed requires plain builtin rows")
        self._engine.absorption_seed(tf, klines, replay_start_ms)

    def _seed_all_from_klines(self):
        reference = AbsorptionActor(self._registry, data_dir=self._data_dir, replay_start_ms=self._replay_start_ms)
        reference.seed_history = self.seed_history
        reference._seed_all_from_klines()

    _schedule_daily_reset = DeltaActor._schedule_daily_reset
    _schedule_delta_alert = DeltaActor._schedule_delta_alert

    def _on_daily_reset(self, event):
        self._engine.delta_reset_timer(_calendar_day_ms(event.ts_event) * 1_000_000)
        self._schedule_delta_alert(event.ts_event + 86_400_000_000_000)

    def _seed_all(self, replay_start_ms=None):
        if self._native_slot == "oi_signals":
            self._engine.oi_signals_seed()
            for tf in self._tfs:
                self._is_warmed_up[tf] = True
            return
        if self._native_slot == "changepoint":
            self._engine.changepoint_seed()
            return
        if self._native_slot == "general_accumulators":
            if self._general_accumulators_seeded:
                return
            reference = GeneralAccumulatorsActor(self._registry, data_dir=self._data_dir, replay_start_ms=replay_start_ms)
            df = reference._load_klines_df(replay_start_ms)
            if df is not None and replay_start_ms is not None:
                df = df[df['open_time'] + 60_000 <= replay_start_ms]
            counts = reference._load_aggtrade_counts(replay_start_ms)
            for tf in self._tfs:
                rows = [] if df is None else reference._resample_klines(df, tf, sum_cols=['volume'], end_ms=replay_start_ms)
                volumes = [{'volume': float(row.get('volume', 0.0))} for row in rows]
                for key, value in self._engine.general_accumulators_seed(tf, volumes, counts.get(tf, [])):
                    self._registry.set(key, value)
                self._is_warmed_up[tf] = True
            self._general_accumulators_seeded = True
            return
        if self._native_slot == "flow_confluence":
            self._engine.flow_confluence_seed()
            for tf in self._tfs:
                self._is_warmed_up[tf] = True
            return
        if self._native_slot == "level_rejection":
            self._engine.level_rejection_seed()
            for tf in self._tfs:
                self._is_warmed_up[tf] = True
            return
        if self._native_slot != "delta":
            return super()._seed_all()
        reference = DeltaActor(self._registry, data_dir=self._data_dir,
                               strict_warmup=self._strict_warmup, replay_start_ms=replay_start_ms)
        original = reference._delta_calc.seed_from_klines
        def seed(tf, klines):
            if type(tf) is not str or type(klines) is not list or any(
                type(row) is not dict or any(
                    type(key) is not str or type(value) not in (int, float, str, bool, type(None))
                    for key, value in row.items()
                ) for row in klines
            ):
                raise TypeError("delta seed requires plain builtin rows")
            original(tf, klines)
            self._engine.delta_seed(tf, klines)
        reference._delta_calc.seed_from_klines = seed
        now = replay_start_ms if replay_start_ms is not None else self.clock.timestamp_ms()
        reference._seed_all(now)
        self._is_warmed_up.update(reference._is_warmed_up)

    _schedule_resets = CVDActor._schedule_resets
    _schedule_next_daily_alert = CVDActor._schedule_next_daily_alert
    _schedule_next_weekly_alert = CVDActor._schedule_next_weekly_alert
    _schedule_next_quarterly_alert = CVDActor._schedule_next_quarterly_alert

    def _on_daily_reset_timer(self, event):
        self._engine.cvd_reset_timer("daily", _calendar_day_ms(event.ts_event) * 1_000_000)
        self._schedule_next_daily_alert(event.ts_event + 86_400 * 1_000_000_000)

    def _on_weekly_reset_timer(self, event):
        self._engine.cvd_reset_timer("weekly", _calendar_day_ms(event.ts_event) * 1_000_000)
        self._schedule_next_weekly_alert(event.ts_event + 7 * 86_400 * 1_000_000_000)

    def _on_quarterly_reset_timer(self, event):
        self._engine.cvd_reset_timer("quarterly", _calendar_day_ms(event.ts_event) * 1_000_000)
        self._schedule_next_quarterly_alert(_next_utc_quarter_start_ns(event.ts_event + 1_000_000_000))

    def _seed_all_from_parquet(self, replay_start_ms=None):
        reference = CVDActor(self._registry, data_dir=self._data_dir, replay_start_ms=replay_start_ms)
        original = reference._cvd_calc.seed_from_klines
        def seed(tf, klines):
            if type(tf) is not str or type(klines) is not list or any(
                type(row) is not dict or any(
                    type(key) is not str or type(value) not in (int, float, str, bool, type(None))
                    for key, value in row.items()
                ) for row in klines
            ):
                raise TypeError("cvd seed requires plain builtin rows")
            original(tf, klines)
            converted = []
            for kline in klines:
                row = dict(kline)
                for key in ("volume", "taker_buy_base_vol", "timestamp", "close"):
                    try:
                        row[key] = float(row.get(key, 0.0))
                    except (TypeError, ValueError):
                        pass  # The native seed skips this field at the same stage.
                converted.append(row)
            self._engine.cvd_seed(tf, converted)
        reference._cvd_calc.seed_from_klines = seed
        now = replay_start_ms if replay_start_ms is not None else self.clock.timestamp_ms()
        reference._seed_all_from_parquet(now)
        self._is_warmed_up.update(reference._is_warmed_up)

    def _seed_footprint(self):
        if self._replay_start_ms <= 0:
            return
        if self._replay_start_ms >= 2**127:
            raise ValueError("footprint seed timestamp exceeds i128")
        reference = FootprintActor(self._registry, data_dir=self._data_dir, replay_start_ms=self._replay_start_ms)
        reference._open_all_periods(self._replay_start_ms)
        if any(bar is not None and bar.period_end_ms >= 2**127 for bar in reference._calc._active.values()):
            raise ValueError("footprint seed timestamp exceeds i128")
        reference._seed_live_bars()
        calc = reference._calc
        active, seeded, naked = calc._active, calc._seeded_from_klines, calc.naked_vpoc_tracker._vpocs
        names = ('5m', '15m', '1h', '4h', '1D')
        bars = []
        for tf in names:
            bar = active[tf]
            if bar is None:
                bars.append(None)
                continue
            levels = []
            for price, value in bar.fp.items():
                if type(price) not in (int, float) or type(value) is not dict or any(type(key) is not str for key in value):
                    raise TypeError("footprint seed requires plain builtin levels")
                levels.append((int(price), value['buy_vol'], value['sell_vol'], value['trade_count']))
            bars.append((bar.period_start_ms, bar.period_end_ms, levels,
                         bar.awaiting, bar.last_trade_ts_ms))
        naked_rows = [[(entry['price'], entry['bars_ago'], entry['visited'])
                       for entry in naked[tf]] for tf in names]
        state = (bars, [[] for _ in names], 0, 0, 0, -1000,
                 [False for _ in names], naked_rows, [seeded[tf] for tf in names], [])
        def plain(value):
            if type(value) in (tuple, list):
                return all(plain(item) for item in value)
            return type(value) in (int, float, bool, type(None))
        if not plain(state):
            raise TypeError("footprint seed requires plain builtin values")
        self._engine.footprint_seed_calculator(state)

    def _seed(self):
        if self._native_slot == "volume_profile":
            if self._replay_start_ms <= 0:
                return
            reference = VolumeProfileActor(self._registry, data_dir=self._data_dir, replay_start_ms=self._replay_start_ms)
            reference._seed()
            calc = reference._calc
            _volume_profile_seed_trade_state(self._engine, calc)
            self._vp_bars_1h, self._vp_bars_1d = reference._bars_1h, reference._bars_1d
            self._vp_hour_bar, self._vp_day_bar = reference._hour_bar, reference._day_bar
            self._vp_refreshed_day_ms = reference._refreshed_day_ms
            hourly, daily = daily_refresh_windows(self._vp_bars_1h or [], self._vp_bars_1d or [], self._vp_refreshed_day_ms)
            self._engine.volume_profile_seed_klines(hourly, daily)
            return
        if self._replay_start_ms > 0:
            hourly = aggregate_klines_1h(self._data_dir, self._replay_start_ms)
            daily = aggregate_klines_1d(self._data_dir, self._replay_start_ms)
            if type(self._replay_start_ms) is not int or any(
                type(rows) is not list or any(
                    type(row) is not dict or any(type(key) is not str for key in row) or any(
                        key in row and type(row[key]) not in (int, float)
                        for key in ('timestamp', 'high', 'low', 'close', 'volume')
                    ) for row in rows
                ) for rows in (hourly, daily)
            ):
                raise TypeError("vwap multiperiod seed requires plain builtin rows")
            if self._replay_start_ms > 2**63 - 1:
                from datetime import datetime, timezone
                datetime.fromtimestamp(self._replay_start_ms / 1000, tz=timezone.utc)
            self._engine.seed_vwap_multiperiod(self._replay_start_ms, hourly, daily)

    def _seed_from_klines(self):
        if self._native_slot == "vwap":
            if self._replay_start_ms > 0:
                rows = aggregate_klines_1d(self._data_dir, self._replay_start_ms)
                if rows:
                    self._engine.vwap_seed(rows)
            return
        if self._replay_start_ms > 0:
            klines = aggregate_klines_1d(self._data_dir, self._replay_start_ms, max_days=800)
            if klines:
                _price_levels_seed(self._engine, klines)

    def _apply(self, writes):
        for key_id, value in writes:
            self._registry.set(self._keys[key_id], value)

    def _lookup_bar_stats_oi(self, period_start_ms):
        value = self._oi_lookup.get(period_start_ms)
        if value is not None:
            self._warned_missing_oi = False
        elif not self._warned_missing_oi:
            bar_stats_logger.warning(
                "BarStatsActor: no OI data for period_start_ms=%d - "
                "skipping OI injection (NOT fabricating 0.0). Further "
                "gaps in this contiguous window are silenced until "
                "data resumes.", period_start_ms,
            )
            self._warned_missing_oi = True
        return value

    def on_paired_trade_tick(self, velocity, tick):
        """Explicit opt-in dispatch; callers own the closed subscription set."""
        if (self._native_slot != 'extras' or not isinstance(velocity, NativeEngineActor)
                or velocity._native_slot != 'velocity'
                or self._engine is not velocity._engine
                or self._registry is not velocity._registry):
            raise ValueError('extras/velocity pair requires shared engine and registry')
        if str(tick.trade_id).startswith('NATIVE-CLOSE-'):
            return
        pending, writes = self._engine.extras_velocity_begin(
            tick.ts_event, tick.ts_init, float(tick.price), float(tick.size),
            tick.aggressor_side == AggressorSide.SELLER, tick,
        )
        if pending:
            self._apply_extras(writes)
            writes = self._engine.extras_velocity_finish(tick.ts_event)
        for key, value in writes:
            self._registry.set(key, value)

    def _apply_extras(self, writes):
        for key, value in writes:
            if key == "__data__":
                snapshot = AggTradeOrderFlowExtrasSnapshot(**value)
                self.publish_data(DataType(AggTradeOrderFlowExtrasSnapshot, metadata={"source": value["source"]}), snapshot)
            else:
                self._registry.set(key, value)

    def on_data(self, data):
        if self._native_slot == "flow_ema" and isinstance(data, DeltaSnapshot):
            tf, indicators = data.timeframe, data.indicators
            if type(tf) is not str or type(indicators) is not dict or any(type(key) is not str for key in indicators):
                raise TypeError("flow_ema requires an exact timeframe and indicator dict")
            value = indicators.get(f"delta_{tf}")
            if type(value) not in (int, float, bool, type(None)):
                raise TypeError("flow_ema delta must be a builtin number")
            for key, value in self._engine.flow_ema_on_data(tf, indicators, 0, 0):
                self._registry.set(key, value)

    def on_trade_tick(self, tick):
        if self._native_slot == "technical":
            return
        if self._native_slot == "liquidation":
            self._liquidation_apply(self._engine.liquidation_on_trade(tick.ts_event, self._liquidation_due(tick.ts_event // 1_000_000)))
            return
        if self._native_slot == "net_positions":
            for key, value in self._engine.net_positions_on_trade(tick.ts_event, float(tick.price), float(tick.size)):
                self._registry.set(key, value)
            return
        if self._native_slot == "funding":
            for key, value in self._engine.funding_on_trade(tick.ts_event):
                self._registry.set(key, value)
            return
        if self._native_slot == "oi_tracker":
            ts = tick.ts_event // 1_000_000
            price = float(tick.price)
            pending = self._engine.oi_tracker_begin_trade_period(ts, price)
            if pending is not None:
                period, warned = pending
                oi = self._oi_lookup.get(period)
                if oi is None and not warned:
                    oi_logger.warning(
                        "OITrackerActor: no OI data for period_ms=%d - skipping OI "
                        "update for this period (NOT fabricating 0.0). Further gaps "
                        "in this contiguous window are silenced until data resumes.", period,
                    )
                for key, value in self._engine.oi_tracker_finish_trade(ts, oi):
                    self._registry.set(key, value)
            return
        if self._native_slot == "general_accumulators":
            self._engine.general_accumulators_on_trade(tick.ts_event, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER)
            return
        if self._native_slot == "vwap":
            for key, value in self._engine.vwap_on_trade(tick.ts_event // 1_000_000, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER):
                self._registry.set(key, value)
            return
        if self._native_slot in ("flow_confluence", "changepoint", "oi_signals"):
            return
        if self._native_slot == "trapped":
            for key, value in self._engine.trapped_on_trade(tick.ts_event // 1_000_000, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER):
                self._registry.set(key, value)
            return
        if self._native_slot == "level_rejection":
            for key, value in self._engine.level_rejection_on_trade(tick.ts_event, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER):
                self._registry.set(key, value)
            return
        if self._native_slot == "flow_ema":
            return
        if self._native_slot == "velocity":
            if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
                return
            for key, value in self._engine.velocity_on_trade(tick.ts_event):
                self._registry.set(key, value)
            return
        if self._native_slot == "extras":
            if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
                return
            self._apply_extras(self._engine.extras_on_trade(tick.ts_event, tick.ts_init, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER))
            return
        if self._native_slot == "absorption":
            for key, value in self._engine.absorption_on_trade(tick.ts_event // 1_000_000, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER):
                self._registry.set(key, value)
            return
        if self._native_slot == "imbalance":
            if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
                return
            for key, value in self._engine.imbalance_on_trade(tick.ts_event // 1_000_000, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER):
                self._registry.set(key, value)
            return
        if self._native_slot == "delta":
            if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
                return
            for key, value in self._engine.delta_on_trade(_calendar_day_ms(tick.ts_event), float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER):
                self._registry.set(key, value)
            return
        if self._native_slot == "cvd":
            if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
                return
            self._engine.cvd_on_trade(_calendar_day_ms(tick.ts_event), float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER)
            return
        if self._native_slot == "sweep":
            for key, value in self._engine.sweep_on_trade(tick.ts_event, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER):
                self._registry.set(key, value)
            return
        if self._native_slot == "footprint":
            if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
                return
            writes, discarded = self._engine.footprint_trade_with_discards(tick.ts_event, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER)
            if discarded and not self._footprint_pending_cap_warned:
                footprint_logger.warning("Footprint pending trade cap reached; discarding oldest copies")
                self._footprint_pending_cap_warned = True
            for ts, tf, start, end in discarded:
                footprint_logger.error("Trade ts %d fuera del periodo activo [%s] (%d-%d) — descartado", ts, tf, start, end)
            for key, value in writes:
                self._registry.set(key, value)
            return
        if self._native_slot == "bar_stats":
            ts, price, size = tick.ts_event, float(tick.price), float(tick.size)
            maker = tick.aggressor_side == AggressorSide.SELLER
            lookup_ts = self._engine.bar_stats_lookup_timestamp(ts)
            oi = self._lookup_bar_stats_oi(lookup_ts) if lookup_ts is not None else None
            for key, value in self._engine.bar_stats_on_trade(ts, price, size, maker, oi):
                self._registry.set(key, value)
            return
        if self._native_slot == "volume_profile":
            ms, price, qty = tick.ts_event // 1_000_000, float(tick.price), float(tick.size)
            if self._vp_bars_1d is not None:
                hour_ms, day_ms = ms - ms % 3_600_000, ms - ms % 86_400_000
                self._vp_hour_bar = VolumeProfileActor._roll_bar(self._vp_hour_bar, hour_ms, price, qty, self._vp_bars_1h)
                self._vp_day_bar = VolumeProfileActor._roll_bar(self._vp_day_bar, day_ms, price, qty, self._vp_bars_1d)
                if day_ms > self._vp_refreshed_day_ms:
                    hourly, daily = daily_refresh_windows(self._vp_bars_1h or [], self._vp_bars_1d or [], day_ms)
                    self._engine.volume_profile_seed_klines(hourly, daily)
                    self._vp_refreshed_day_ms = day_ms
            for key, value in self._engine.volume_profile_on_trade(tick.ts_event, price, qty, tick.aggressor_side == AggressorSide.SELLER):
                self._registry.set(key, value)
            return
        if self._native_slot == "vwap_multiperiod":
            self._apply(self._engine.vwap_multiperiod_on_trade(tick.ts_event, float(tick.price), float(tick.size)))
            return
        if self._native_slot == "aggressive":
            warned = self._engine.aggressive_begin_trade(tick.ts_event, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER)
            if warned:
                from backend_nautilus.indicators.orderflow.aggressive import logger, BURST_WINDOW_MAXLEN
                logger.warning(
                    "AggressiveOrderTracker: _burst_window reached maxlen=%d — the "
                    "heuristic cap (BURST_WINDOW_MAXLEN) was hit; events older than "
                    "the newest %d may have been evicted before the 60s cutoff could "
                    "prune them.", BURST_WINDOW_MAXLEN, BURST_WINDOW_MAXLEN,
                )
            self._apply(self._engine.aggressive_finish_trade(tick.ts_event))
            return
        if self._native_slot == "price_levels":
            self._apply(_price_levels_trade(self._engine, tick.ts_event, float(tick.price)))
            return
        self._apply(self._engine.on_trade(tick.ts_event, float(tick.price), float(tick.size), False))
        for tf, length in zip(self._tfs, self._engine.history_lengths()):
            self._history_len[tf] = length

    def get_indicators(self, tf):
        return self._engine.technical_state(tf)

    def on_bar(self, bar):
        if self._native_slot == "technical":
            tf = self._bar_type_map.get(str(bar.bar_type))
            if tf is None:
                return
            args = (tf, int(bar.ts_event), int(bar.ts_init), float(bar.open),
                    float(bar.high), float(bar.low), float(bar.close), float(bar.volume))
            for key, value in self._engine.technical_on_bar(*args):
                self._registry.set(key, value)
            return
        if self._native_slot == "liquidation":
            tf = _liquidation_tf(bar.bar_type)
            if tf is not None:
                due = self._liquidation_due(bar.ts_event // 1_000_000)
                self._liquidation_apply(self._engine.liquidation_on_bar(tf, bar.ts_event, float(bar.open), float(bar.close), due))
            return
        if self._native_slot == "net_positions":
            tf = _net_tf(bar.bar_type)
            if tf is not None:
                for key, value in self._engine.net_positions_on_bar(tf, bar.ts_event):
                    self._registry.set(key, value)
            return
        if self._native_slot == "funding":
            tf = _funding_tf(bar.bar_type)
            if tf is not None:
                for key, value in self._engine.funding_on_bar(tf, bar.ts_event):
                    self._registry.set(key, value)
            return
        if self._native_slot == "oi_tracker":
            return
        if self._native_slot == "general_accumulators":
            tf = _bar_type_to_tf(bar.bar_type)
            if tf is None:
                return
            for key, value in self._engine.general_accumulators_on_bar(tf, bar.ts_event, bar.ts_init, float(bar.volume)):
                if key == '__data__':
                    name, kwargs = value
                    cls = VolumeSnapshot if name == 'VolumeSnapshot' else TradesSnapshot
                    self.publish_data(DataType(cls, metadata={'tf': tf}), cls(**kwargs))
                else:
                    self._registry.set(key, value)
            return
        if self._native_slot == "vwap":
            if self._bar_type_1d is None or bar.bar_type != self._bar_type_1d:
                return
            for key, value in self._engine.vwap_on_bar("1D", bar.ts_event, bar.ts_init, float(bar.open), float(bar.high), float(bar.low), float(bar.close), float(bar.volume)):
                if key == "__data__":
                    self.publish_data(DataType(VWAPSnapshot), VWAPSnapshot(**value))
                else:
                    self._registry.set(key, value)
            return
        if self._native_slot == "flow_confluence":
            long, short, signal = flow_confluence_score(self._registry.get)
            for key, value in self._engine.flow_confluence_emit(long, short, signal):
                self._registry.set(key, value)
            return
        if self._native_slot == "oi_signals":
            tf = _bar_type_to_tf(bar.bar_type)
            if tf is None:
                return
            ms = bar.ts_event // 1_000_000
            oi = self._oi_lookup.get(ms)
            if type(oi) not in (float, type(None)):
                raise TypeError("oi signals OI requires exact float or None")
            if oi is None:
                if not self._warned_missing_oi.get(tf, False):
                    oi_signals_logger.warning(
                        "OISignalsActor: no OI data for bar_close_ms=%d (tf=%s) - "
                        "skipping OI signal computation for this bar (NOT fabricating "
                        "0.0). Further gaps in this contiguous window are silenced "
                        "until data resumes.", ms, tf)
                    self._warned_missing_oi[tf] = True
                return
            self._warned_missing_oi[tf] = False
            values = _oi_signals_values(oi, lambda: self._registry.get(f"delta_{tf}"), bar)
            for key, value in self._engine.oi_signals_on_bar(tf, bar.ts_event, *values):
                self._registry.set(key, value)
            return
        if self._native_slot == "changepoint":
            tf = _bar_type_to_tf(bar.bar_type)
            if tf is None:
                return
            delta = _changepoint_delta(self._registry.get(f"delta_{tf}"))
            for key, value in self._engine.changepoint_on_bar(tf, bar.ts_event, delta):
                self._registry.set(key, value)
            return
        if self._native_slot == "trapped":
            tf = _trapped_tf(bar.bar_type)
            if tf is None:
                return
            for key, value in self._engine.trapped_on_bar(tf, bar.ts_event, bar.ts_init):
                if key == "__data__":
                    snapshot = TrappedSnapshot(**value)
                    self.publish_data(DataType(TrappedSnapshot, metadata={"tf": tf}), snapshot)
                else:
                    self._registry.set(key, value)
            return
        if self._native_slot == "level_rejection":
            tf = _bar_type_to_tf(bar.bar_type)
            if tf not in ("1h", "4h"):
                return
            levels = []
            for level_type, key in (
                ("VPOC", f"footprint_vpoc_{tf}"),
                ("VAH", f"footprint_vah_{tf}"),
                ("VAL", f"footprint_val_{tf}"),
            ):
                price = self._registry.get(key)
                if price and float(price) > 0:
                    levels.append((float(price), level_type))
            for side in ("above", "below"):
                price = self._registry.get(f"naked_vpoc_nearest_{side}_{tf}")
                if price and float(price) > 0:
                    levels.append((float(price), "NAKED_VPOC"))
            if levels:
                self._engine.level_rejection_set_levels(levels)
            vwap = self._registry.get("vwap_session")
            if vwap and float(vwap) > 0:
                self._engine.level_rejection_set_vwap(float(vwap))
            if self._engine.level_rejection_has_price():
                for key, value in self._engine.level_rejection_finish_bar(bar.ts_event):
                    self._registry.set(key, value)
            return
        if self._native_slot == "flow_ema":
            return
        if self._native_slot == "velocity":
            return
        if self._native_slot == "extras":
            tf = _extras_tf(bar.bar_type)
            if tf is not None:
                self._apply_extras(self._engine.extras_on_bar(tf, bar.ts_event, bar.ts_init))
            return
        if self._native_slot == "absorption":
            tf = _absorption_tf(bar.bar_type)
            if tf is None:
                return
            for key, value in self._engine.absorption_on_bar(tf, bar.ts_event, bar.ts_init):
                if key == "__data__":
                    snapshot = AbsorptionSnapshot(**value)
                    self.publish_data(DataType(AbsorptionSnapshot, metadata={"tf": tf}), snapshot)
                else:
                    self._registry.set(key, value)
            return
        if self._native_slot == "imbalance":
            tf = _imbalance_tf(bar.bar_type)
            if tf is None:
                return
            for key, value in self._engine.imbalance_on_bar(tf, bar.ts_event, bar.ts_init):
                if key == "__data__":
                    snapshot = ImbalanceSnapshot(**value)
                    self.publish_data(DataType(ImbalanceSnapshot, metadata={"tf": tf}), snapshot)
                else:
                    self._registry.set(key, value)
            return
        if self._native_slot == "delta":
            tf = _bar_type_to_tf(bar.bar_type)
            if tf is None:
                return
            _check_pre_epoch_bar(bar, tf)
            for key, value in self._engine.delta_on_bar(tf, bar.ts_event, bar.ts_init):
                if key == "__data__":
                    snapshot = DeltaSnapshot(**value)
                    self.publish_data(DataType(DeltaSnapshot, metadata={"tf": tf}), snapshot)
                else:
                    self._registry.set(key, value)
            return
        if self._native_slot == "cvd":
            tf = _bar_type_to_tf(bar.bar_type)
            if tf is None:
                return
            _check_pre_epoch_bar(bar, tf)
            writes = self._engine.cvd_on_bar(tf, bar.ts_event, bar.ts_init)
            snapshot = CVDSnapshot(**writes[-1][1])
            self._registry.set_snapshot(tf, snapshot)
            def direction(value):
                if value == "BULLISH":
                    return "BULLISH"
                if value == "BEARISH":
                    return "BEARISH"
                return None
            regular = [direction(self._registry.get(f"cvd_divergence_{t}")) for t in CONFLUENCE_TFS]
            hidden = [direction(self._registry.get(f"cvd_divergence_hidden_{t}")) for t in CONFLUENCE_TFS]
            bullish, bearish = self._engine.cvd_confluence(regular, hidden)
            self._registry.set("cvd_divergence_bullish_confluence", bullish)
            self._registry.set("cvd_divergence_bearish_confluence", bearish)
            self.publish_data(DataType(CVDSnapshot, metadata={"tf": tf}), snapshot)
            return
        if self._native_slot == "sweep":
            tf = _sweep_tf(bar.bar_type)
            if tf is None:
                return
            writes = self._engine.sweep_on_bar(tf, bar.ts_event, float(bar.close))
            for key, value in writes:
                self._registry.set(key, value)
            snapshot = SweepSnapshot(instrument_id=INSTRUMENT_ID_STR, ts_event=bar.ts_event, ts_init=bar.ts_init, indicators=dict(writes), tf=tf)
            self.publish_data(DataType(SweepSnapshot, metadata={"tf": tf}), snapshot)
            return
        if self._native_slot == "footprint":
            tf = _footprint_tf(bar.bar_type)
            if tf is None:
                return
            open_next, writes = self._engine.footprint_close(tf, bar.ts_event, float(bar.close))
            for key, value in writes:
                self._registry.set(key, value)
            if writes:
                indicators = dict(writes[:8])
                snapshot = FootprintSnapshot(instrument_id=INSTRUMENT_ID_STR, ts_event=bar.ts_event, ts_init=bar.ts_init, indicators=indicators, tf=tf)
                self.publish_data(DataType(FootprintSnapshot, metadata={"tf": tf}), snapshot)
            if open_next:
                for key, value in self._engine.footprint_open_next(tf, bar.ts_event):
                    self._registry.set(key, value)
            return
        if self._native_slot in ("volume_profile", "bar_stats"):
            return
        if self._native_slot == "vwap_multiperiod":
            if self._bar_type_1d is not None and bar.bar_type == self._bar_type_1d:
                self._apply(self._engine.vwap_multiperiod_on_bar(bar.ts_event, float(bar.high), float(bar.low), float(bar.close), float(bar.volume)))
            return
        if self._native_slot == "aggressive":
            tf = _bar_type_to_snapshot_tf(bar.bar_type)
            if tf is None:
                return
            writes, indicators = self._engine.aggressive_on_bar(tf, bar.ts_event)
            self._apply(writes)
            snapshot = AggressiveSnapshot(instrument_id=INSTRUMENT_ID_STR, ts_event=bar.ts_event, ts_init=bar.ts_init, indicators=indicators)
            self.publish_data(DataType(AggressiveSnapshot, metadata={"tf": tf}), snapshot)
            return
        if self._native_slot == "price_levels":
            tf = _price_tf(bar.bar_type)
            if tf is None:
                return
            writes, indicators = self._engine.price_levels_on_bar(tf, bar.ts_event, float(bar.close), float(bar.high), float(bar.low))
            self._apply(writes)
            snapshot = PriceLevelsSnapshot(instrument_id=INSTRUMENT_ID_STR, ts_event=bar.ts_event, ts_init=bar.ts_init, indicators=indicators, tf=tf)
            self.publish_data(DataType(PriceLevelsSnapshot, metadata={"tf": tf}), snapshot)
            return
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return
        self._apply(self._engine.on_bar(tf, bar.ts_event, float(bar.open), float(bar.high), float(bar.low), float(bar.close), float(bar.volume)))
        closed = self._engine.on_period_close(tf)
        if closed is not None:
            snapshot = OHLCVSnapshot(instrument_id=INSTRUMENT_ID_STR, timeframe=tf,
                                     ts_event=bar.ts_event, ts_init=bar.ts_init, bar_dict=closed)
            self.publish_data(DataType(OHLCVSnapshot, metadata={"tf": tf}), snapshot)

    def get_history(self, tf, bars=24):
        if self._native_slot == "bar_stats":
            return self._engine.bar_stats_history(tf, bars)
        return self._engine.get_history(tf)

    def on_period_close(self, tf):
        return self._engine.on_period_close(tf)