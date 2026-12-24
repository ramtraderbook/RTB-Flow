"""Focused tests for event trading cadence — S2, S3 and S4 of event-trading-live.

Tests exercise the public YAML/loader/validator/API/Generator/Campaign paths and
real Nautilus BacktestEngine runs with synthetic books and trades only. No raw
L2 day is loaded.
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest
import yaml

from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.signals.strategy_loader import (
    load_strategies,
    parse_strategy_dict,
    uniform_evaluation_config,
)
from backend_nautilus.signals.strategy_validator import (
    StrategyValidationError,
    validate_and_normalize_strategy,
)
from backend_nautilus.tests.test_layering_parity import _SpyRegistryAdapter
from backend_nautilus.tests.test_on_change_l2_evaluation import (
    BASE_MS as L2_BASE_MS,
    _condition,
    _feed_events,
    _make_engine,
    _raw_book,
    _spy_evaluate,
    _trade,
)


def _loader_yaml_dict(
    name: str,
    *,
    evaluation=...,
    cooldown=...,
    max_daily=...,
) -> dict:
    data = {
        "name": name,
        "version": "2.0",
        "description": "event trading cadence probe",
        "direction": "LONG",
        "enabled": True,
        "primary_timeframe": "5m",
        "allowed_market_modes": [
            "RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION",
        ],
        "required_conditions": [{
            "module": "general",
            "indicator": "ohlcv_close",
            "operator": ">",
            "value": 0,
            "description": "gate",
        }],
        "optional_conditions": {"min_required": 0, "conditions": []},
        "exit_conditions": [],
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "position_size": {
            "sizing_mode": "convergence", "base_pct": 5.0, "max_pct": 10.0,
        },
    }
    if cooldown is not ...:
        data["cooldown_seconds"] = cooldown
    if max_daily is not ...:
        data["max_daily_trades"] = max_daily
    if evaluation is not ...:
        data["evaluation"] = evaluation
    return data


def _write_loader_yaml(
    tmp_path: Path,
    name: str,
    *,
    evaluation=...,
    cooldown=...,
    max_daily=...,
) -> Path:
    path = tmp_path / f"{name}.yaml"
    path.write_text(
        yaml.safe_dump(
            _loader_yaml_dict(
                name, evaluation=evaluation, cooldown=cooldown, max_daily=max_daily,
            ),
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return path


def _load(tmp_path: Path, name: str, **kwargs):
    _write_loader_yaml(tmp_path, name, **kwargs)
    return load_strategies(str(tmp_path), strategy_name=name, strict=True)[name]


def _api_base_yaml(name: str = "cadence_api_probe") -> str:
    data = {
        "name": name,
        "version": "2.0",
        "description": "cadence API probe",
        "direction": "LONG",
        "required_conditions": [{
            "module": "general",
            "indicator": "price_high_daily_breakout",
            "operator": "==",
            "value": True,
            "description": "gate",
        }],
        "exit_config": {
            "stop_loss": {"type": "fixed_pct", "value": 0.5},
            "tp1_close_pct": 100,
        },
        "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 100},
    }
    return yaml.safe_dump(data, sort_keys=False)


# ─────────────────────────────────────────────────────────────────────────────
# S2 — absent cooldown is 1 s in interval/on_change, 300 s in bar_close
# ─────────────────────────────────────────────────────────────────────────────


class TestS2CooldownDefault:
    @pytest.mark.parametrize(
        "evaluation, expected",
        [
            (..., 300),
            ({"mode": "bar_close"}, 300),
            ({"mode": "interval", "interval_seconds": 5}, 1),
            ({"mode": "interval", "interval_seconds": 0.5}, 1),
            ({"mode": "on_change"}, 1),
        ],
    )
    def test_absent_cooldown_matches_evaluation_mode(self, tmp_path, evaluation, expected):
        strategy = _load(tmp_path, "cooldown_default_probe", evaluation=evaluation)
        assert strategy.cooldown_seconds == expected
        assert strategy.max_daily_trades == 10

    @pytest.mark.parametrize(
        "evaluation",
        [
            ...,
            {"mode": "bar_close"},
            {"mode": "interval", "interval_seconds": 5},
            {"mode": "on_change"},
        ],
    )
    @pytest.mark.parametrize("cooldown", [0, 300, 600])
    def test_explicit_cooldown_always_wins(self, tmp_path, evaluation, cooldown):
        strategy = _load(
            tmp_path, "cooldown_explicit_probe", evaluation=evaluation, cooldown=cooldown,
        )
        assert strategy.cooldown_seconds == cooldown

    def test_validator_reapplies_the_same_raw_absence_default(self):
        interval_data = _loader_yaml_dict(
            "validator_interval_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        interval_strategy = parse_strategy_dict(interval_data)
        interval_strategy.cooldown_seconds = 300
        validate_and_normalize_strategy(interval_strategy, interval_data)
        assert interval_strategy.cooldown_seconds == 1

        bar_data = _loader_yaml_dict("validator_bar_probe")
        bar_strategy = parse_strategy_dict(bar_data)
        bar_strategy.cooldown_seconds = 1
        validate_and_normalize_strategy(bar_strategy, bar_data)
        assert bar_strategy.cooldown_seconds == 300

    def test_raw_yaml_entry_points_accept_the_same_absent_cooldown_contract(self, tmp_path):
        from fastapi import HTTPException
        from backend.api.generator_routes import _validate_manual_yaml_or_raise
        from backend_nautilus.api.backtest_routes import _validate_yaml_content_static
        from backend_nautilus.campaign import preflight
        from backend_nautilus.generator.nautilus_batch_worker import _validate_candidate_config

        raw_interval = _api_base_yaml(
            "cadence_interval_probe"
        ) + "evaluation: {mode: interval, interval_seconds: 0.5}\n"
        raw_on_change = _api_base_yaml(
            "cadence_on_change_probe"
        ) + "evaluation: {mode: on_change}\n"

        assert _validate_yaml_content_static(raw_interval)["valid"] is True
        from backend_nautilus.signals.strategy_loader import parse_strategy_dict as parse

        parsed = parse(yaml.safe_load(raw_interval), source="cadence_api_probe")
        assert parsed.cooldown_seconds == 1
        assert parsed.max_daily_trades == 10

        assert _validate_candidate_config(raw_interval, "cadence_interval_probe") is None
        assert _validate_candidate_config(raw_on_change, "cadence_on_change_probe") is None

        # Campaign preflight delegates to the canonical loader/validator.
        plan = preflight._plan(raw_interval.encode("utf-8"))
        assert plan is not None

        # The manual Generator path rejects intrabar only because it is Cribado,
        # never with a cooldown/evaluation-shape disagreement.
        with pytest.raises(HTTPException) as excinfo:
            _validate_manual_yaml_or_raise(raw_interval)
        assert excinfo.value.status_code == 400
        assert "interval" in str(excinfo.value.detail)


# ─────────────────────────────────────────────────────────────────────────────
# S3 — interval_seconds 0.5 on the 500 ms UTC grid; metrics keep real value
# ─────────────────────────────────────────────────────────────────────────────


class TestS3IntervalHalfSecond:
    @pytest.mark.parametrize(
        "seconds, expected_type",
        [(0.5, float), (1, int), (5, int), (300, int)],
    )
    def test_valid_values_load_preserving_type(self, tmp_path, seconds, expected_type):
        strategy = _load(
            tmp_path,
            "interval_valid_probe",
            evaluation={"mode": "interval", "interval_seconds": seconds},
        )
        assert strategy.evaluation.mode == "interval"
        assert strategy.evaluation.interval_seconds == seconds
        assert type(strategy.evaluation.interval_seconds) is expected_type

    @pytest.mark.parametrize(
        "seconds",
        [
            0.25, 1.5, 2.5, 0.0, -0.5, 5.0, True, False, "0.5",
            math.nan, math.inf, -math.inf, 0, -5, 7,
        ],
    )
    def test_invalid_values_fail_loud_with_current_style(self, tmp_path, seconds):
        name = "interval_invalid_probe"
        with pytest.raises(StrategyValidationError) as excinfo:
            _load(
                tmp_path, name,
                evaluation={"mode": "interval", "interval_seconds": seconds},
            )
        msg = str(excinfo.value)
        assert name in msg
        assert "evaluation" in msg
        assert "interval_seconds" in msg

    def test_metrics_report_half_second_and_integer_runs_keep_int(self, tmp_path):
        from backend_nautilus.tests.test_intrabar_evaluation import _make_wired_strategy

        half = _make_wired_strategy(
            tmp_path, "label_half_probe",
            evaluation={"mode": "interval", "interval_seconds": 0.5},
        )
        integer = _make_wired_strategy(
            tmp_path, "label_int_probe",
            evaluation={"mode": "interval", "interval_seconds": 5},
        )
        on_change = _make_wired_strategy(
            tmp_path, "label_on_change_probe",
            evaluation={"mode": "on_change"},
        )
        default = _make_wired_strategy(tmp_path, "label_default_probe", evaluation=...)

        m_half = half.evaluation_result_metadata()
        m_int = integer.evaluation_result_metadata()
        m_on_change = on_change.evaluation_result_metadata()
        m_default = default.evaluation_result_metadata()

        assert m_half["evaluation_interval_seconds"] == 0.5
        assert type(m_half["evaluation_interval_seconds"]) is float
        assert m_half["evaluation_l2_update_ms"] == 500
        assert m_int["evaluation_interval_seconds"] == 5
        assert type(m_int["evaluation_interval_seconds"]) is int
        assert m_int["evaluation_l2_update_ms"] == 500
        assert m_on_change == {
            "evaluation_mode": "on_change",
            "evaluation_l2_update_ms": 500,
        }
        assert m_default == {}

    def test_real_engine_evaluates_on_500ms_utc_grid_first_trade_at_or_after_boundary(
        self, tmp_path,
    ):
        engine, strategy, _registry, instrument = _make_engine(
            tmp_path,
            "s3_500ms_grid_probe",
            conditions=[_condition("entry_ready", "==", False, module="general")],
            evaluation={"mode": "interval", "interval_seconds": 0.5},
            ohlcv_close=50000.0,
        )
        calls = _spy_evaluate(strategy)
        try:
            _feed_events(engine, [
                ("trade", _trade(instrument, 100, 50000.0)),
                ("trade", _trade(instrument, 499, 50000.0)),
                ("trade", _trade(instrument, 500, 50000.0)),
                ("trade", _trade(instrument, 800, 50000.0)),
                ("trade", _trade(instrument, 1000, 50000.0)),
                ("trade", _trade(instrument, 1499, 50000.0)),
                ("trade", _trade(instrument, 1500, 50000.0)),
            ])
            assert [int(ts) for ts, _ in calls] == [
                L2_BASE_MS + 100,
                L2_BASE_MS + 500,
                L2_BASE_MS + 1000,
                L2_BASE_MS + 1500,
            ]
            assert all(price == pytest.approx(50000.0) for _, price in calls)
            assert strategy.evaluation_result_metadata() == {
                "evaluation_mode": "interval",
                "evaluation_interval_seconds": 0.5,
                "evaluation_l2_update_ms": 500,
            }
        finally:
            engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# S4 — evaluation.l2_update_ms and LayeringActor throttle
# ─────────────────────────────────────────────────────────────────────────────


_STRONG_BIDS = [
    (float(p), 10.0 if p in (50097.0, 50098.0, 50099.0) else 0.01)
    for p in range(50090, 50100)
]
_NEUTRAL_BIDS = [(50000.0, 1.0), (49999.0, 1.0)]
_NEUTRAL_ASKS = [(50100.0, 1.0), (50101.0, 1.0)]


def _layering_snapshots(instrument, offsets, *, strong_offsets, gap_offsets=(), reseed_offsets=()):
    from backend_nautilus.data.depth_data import RawL2Snapshot

    snaps = []
    for offset in offsets:
        strong = offset in strong_offsets
        bids = _STRONG_BIDS if strong else _NEUTRAL_BIDS
        asks = _NEUTRAL_ASKS
        ts_ns = (L2_BASE_MS + offset) * 1_000_000
        snaps.append(RawL2Snapshot(
            instrument_id=instrument.id,
            bid_prices=[p for p, _ in bids],
            bid_qtys=[q for _, q in bids],
            ask_prices=[p for p, _ in asks],
            ask_qtys=[q for _, q in asks],
            gap=offset in gap_offsets,
            no_data=False,
            reseed=offset in reseed_offsets,
            ts_event=ts_ns,
            ts_init=ts_ns,
        ))
    return snaps


class TestS4L2UpdateMs:
    @pytest.mark.parametrize("mode", ["interval", "on_change"])
    @pytest.mark.parametrize("value", [None, 100, 200, 300, 400, 500])
    def test_valid_values_and_default_500(self, tmp_path, mode, value):
        evaluation = {"mode": mode}
        if mode == "interval":
            evaluation["interval_seconds"] = 5
        if value is not None:
            evaluation["l2_update_ms"] = value
        strategy = _load(tmp_path, f"l2_{mode}_{value}_probe", evaluation=evaluation)
        assert strategy.evaluation.l2_update_ms == (500 if value is None else value)

    @pytest.mark.parametrize("mode", ["interval", "on_change"])
    @pytest.mark.parametrize(
        "value",
        [0, 50, 99, 101, 150, 199, 250, 550, 600, -100, True, False, "100", 100.0,
         math.nan, math.inf, -math.inf],
    )
    def test_invalid_values_fail_loud(self, tmp_path, mode, value):
        name = f"l2_invalid_{mode}_probe"
        evaluation = {"mode": mode, "l2_update_ms": value}
        if mode == "interval":
            evaluation["interval_seconds"] = 5
        with pytest.raises(StrategyValidationError) as excinfo:
            _load(tmp_path, name, evaluation=evaluation)
        msg = str(excinfo.value)
        assert name in msg
        assert "evaluation" in msg
        assert "l2_update_ms" in msg

    @pytest.mark.parametrize("value", [100, 500])
    def test_rejected_in_bar_close(self, tmp_path, value):
        name = "l2_bar_close_probe"
        with pytest.raises(StrategyValidationError) as excinfo:
            _load(
                tmp_path, name,
                evaluation={"mode": "bar_close", "l2_update_ms": value},
            )
        msg = str(excinfo.value)
        assert name in msg
        assert "l2_update_ms" in msg

    def test_two_strategies_with_different_values_in_one_run_rejected(self, tmp_path):
        _write_loader_yaml(
            tmp_path, "l2_mix_a",
            evaluation={"mode": "on_change", "l2_update_ms": 100},
        )
        _write_loader_yaml(
            tmp_path, "l2_mix_b",
            evaluation={"mode": "on_change", "l2_update_ms": 200},
        )
        loaded = load_strategies(str(tmp_path))
        with pytest.raises(ValueError) as excinfo:
            uniform_evaluation_config(loaded.values())
        msg = str(excinfo.value)
        assert "evaluation" in msg.lower() or "evaluación" in msg.lower()
        assert "100" in msg and "200" in msg

    def test_absent_and_explicit_500_are_not_mixed(self, tmp_path):
        _write_loader_yaml(tmp_path, "l2_same_a", evaluation={"mode": "on_change"})
        _write_loader_yaml(
            tmp_path, "l2_same_b",
            evaluation={"mode": "on_change", "l2_update_ms": 500},
        )
        loaded = load_strategies(str(tmp_path))
        resolved = uniform_evaluation_config(loaded.values())
        assert resolved.mode == "on_change"
        assert resolved.l2_update_ms == 500

    def test_default_layering_actor_stays_on_500ms_throttle(self):
        from backend_nautilus.data.catalog_helpers import make_instrument

        instrument = make_instrument()
        registry = _SpyRegistryAdapter()
        actor = LayeringActor(registry=registry, instrument_id=instrument.id)
        snapshots = _layering_snapshots(
            instrument,
            [0, 100, 200, 300, 400, 501, 600],
            strong_offsets={0, 200, 400, 600},
        )
        for snapshot in snapshots:
            actor.on_data(snapshot)
        published = registry.publish_sequence()
        assert len(published) == 2
        assert [p["layering_signal"] for p in published] == ["BULLISH", "NONE"]

    def test_100ms_publishes_each_sample_and_on_change_reacts(self, tmp_path):
        engine, strategy, registry, instrument = _make_engine(
            tmp_path,
            "s4_100ms_publish_probe",
            conditions=[_condition("layering_signal", "==", "NEVER")],
            evaluation={"mode": "on_change", "l2_update_ms": 100},
            actor_factories=(
                lambda r, iid: LayeringActor(registry=r, instrument_id=iid),
            ),
            ohlcv_close=50000.0,
        )
        calls = _spy_evaluate(strategy)
        signals = []
        original_set = registry.set

        def spy_set(key, value):
            if key == "layering_signal":
                signals.append(value)
            return original_set(key, value)

        registry.set = spy_set
        try:
            offsets = [100, 200, 300, 400, 500]
            _feed_events(engine, [
                ("trade", _trade(instrument, 50, 50000.0)),
                *[
                    ("raw", _raw_book(
                        instrument, offset,
                        bids=_STRONG_BIDS if index % 2 == 0 else _NEUTRAL_BIDS,
                        asks=_NEUTRAL_ASKS,
                    ))
                    for index, offset in enumerate(offsets)
                ],
            ])
            assert signals == ["BULLISH", "NONE", "BULLISH", "NONE", "BULLISH"]
            assert [int(ts) for ts, _ in calls] == [
                L2_BASE_MS + 50,
                L2_BASE_MS + 100,
                L2_BASE_MS + 200,
                L2_BASE_MS + 300,
                L2_BASE_MS + 400,
                L2_BASE_MS + 500,
            ]
            assert strategy.evaluation_result_metadata()["evaluation_l2_update_ms"] == 100
        finally:
            engine.dispose()

    def test_100ms_gap_and_reseed_behaviour_intact(self, tmp_path):
        engine, strategy, registry, instrument = _make_engine(
            tmp_path,
            "s4_100ms_gap_reseed_probe",
            conditions=[_condition("layering_signal", "==", "NEVER")],
            evaluation={"mode": "on_change", "l2_update_ms": 100},
            actor_factories=(
                lambda r, iid: LayeringActor(registry=r, instrument_id=iid),
            ),
            ohlcv_close=50000.0,
        )
        calls = _spy_evaluate(strategy)
        try:
            _feed_events(engine, [
                ("trade", _trade(instrument, 50, 50000.0)),
                ("raw", _raw_book(instrument, 100, bids=_STRONG_BIDS, asks=_NEUTRAL_ASKS)),
                ("raw", _raw_book(
                    instrument, 200, bids=_STRONG_BIDS, asks=_NEUTRAL_ASKS, gap=True,
                )),
                ("raw", _raw_book(instrument, 300, bids=_STRONG_BIDS, asks=_NEUTRAL_ASKS)),
                ("raw", _raw_book(instrument, 400, bids=_NEUTRAL_BIDS, asks=_NEUTRAL_ASKS)),
                ("raw", _raw_book(
                    instrument, 500, bids=_STRONG_BIDS, asks=_NEUTRAL_ASKS, reseed=True,
                )),
                ("raw", _raw_book(instrument, 600, bids=_STRONG_BIDS, asks=_NEUTRAL_ASKS)),
            ])
            assert [int(ts) for ts, _ in calls] == [
                L2_BASE_MS + 50,
                L2_BASE_MS + 100,
                L2_BASE_MS + 400,
                L2_BASE_MS + 600,
            ]
        finally:
            engine.dispose()


def test_l2_update_ms_100_survives_99ms_arrival_jitter():
    """A3-010: 100 ms samples 99 ms apart must all publish at l2_update_ms=100."""
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.indicators.depth.layering_actor import (
        configure_layering_update_ms,
    )

    instrument = make_instrument()
    registry = _SpyRegistryAdapter()
    configure_layering_update_ms(registry, 100)
    actor = LayeringActor(registry=registry, instrument_id=instrument.id)
    offsets = [100 + 99 * k for k in range(6)]
    snapshots = _layering_snapshots(
        instrument, offsets, strong_offsets=set(offsets),
    )
    for snapshot in snapshots:
        actor.on_data(snapshot)
    published = registry.publish_sequence()
    assert len(published) == len(offsets)
