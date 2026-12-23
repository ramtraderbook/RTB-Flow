"""Programmatic, manifest-bound coordinator for native gap-aware L2 replay."""
from __future__ import annotations

import hashlib
import json

from decimal import Decimal
from dataclasses import dataclass
from inspect import getattr_static
from typing import Any, Callable, Iterable

import nautilus_trader
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar, BarSpecification, BarType, TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, BarAggregation, OmsType, OrderSide, PriceType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy, StrategyConfig

from backend_nautilus.backtest.l2_lifecycle import L2Segment, SegmentExecutionState, run_l2_segments
from backend_nautilus.backtest.l2_manifest import L2Manifest, ValidatedL2Context, iter_manifest_rows, iter_validated_segment_cycles, validate_manifest
from backend_nautilus.backtest.l2_native import add_l2_venue, iter_native_l2_batches, require_native_l2_support
from backend_nautilus.backtest.l2_replay import FuturesL2Continuity, index_segments, translate_l2_rows
from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.backtest.event_ledger import NativeEventLedger
from backend_nautilus.data.catalog_helpers import BAR_SPECS, make_instrument
from backend_nautilus.signals.models import (
    IntrabarEvaluationUnsupportedError,
    MacroEntryDecision,
)


def _reject_intrabar_evaluation(context: Any) -> None:
    loaded = getattr(context, "loaded_strategy", None)
    strategies = getattr(loaded, "strategies", None) or {}
    offenders = [
        strategy for strategy in strategies.values()
        if getattr(getattr(strategy, "evaluation", None), "mode", "bar_close")
        in ("interval", "on_change")
    ]
    if not offenders:
        return
    names = ", ".join(f"'{getattr(item, 'name', '?')}'" for item in offenders)
    modes = {getattr(getattr(item, "evaluation", None), "mode", None) for item in offenders}
    if modes == {"interval"}:
        raise IntrabarEvaluationUnsupportedError(
            f"Strategy/ies {names} use evaluation.mode=interval, which is not supported "
            "in nautilus_l2_fill (interval evaluation supports only nautilus_trade_fill)."
        )
    if modes == {"on_change"}:
        raise IntrabarEvaluationUnsupportedError(
            f"Strategy/ies {names} use evaluation.mode=on_change, which is not supported "
            "in nautilus_l2_fill (on_change evaluation supports only nautilus_trade_fill)."
        )
    details = ", ".join(
        f"'{getattr(item, 'name', '?')}' "
        f"(evaluation.mode={getattr(getattr(item, 'evaluation', None), 'mode', '?')})"
        for item in offenders
    )
    raise IntrabarEvaluationUnsupportedError(
        f"Strategy/ies {details} use intrabar evaluation "
        "(evaluation.mode=interval or on_change), which is not supported in "
        "nautilus_l2_fill (intrabar evaluation supports only nautilus_trade_fill)."
    )


_BUCKET_DISCLAIMER = "1 Hz $100 bucketed archive was not used as fill input."
_QUEUE_APPROXIMATION = "Conservative native queue position is an approximation, not exchange FIFO truth."
_MACRO_OBSERVATION_ABSENT = object()


def macro_evaluation_observation_for_audit(strategy: Any) -> dict[str, Any]:
    """Serialize exact macro evaluation evidence or preserve genuine legacy absence."""
    counts = getattr_static(
        strategy, "macro_evaluation_decision_counts", _MACRO_OBSERVATION_ABSENT
    )
    last = getattr_static(
        strategy, "last_macro_evaluation_decision", _MACRO_OBSERVATION_ABSENT
    )
    if counts is last is _MACRO_OBSERVATION_ABSENT:
        return {
            "macro_evaluation_decision_counts": None,
            "last_macro_evaluation_decision": None,
        }
    if not isinstance(counts, dict) or not isinstance(last, MacroEntryDecision):
        raise ValueError("macro evaluation observation must use typed decision evidence")
    ordered = {}
    for decision in MacroEntryDecision:
        value = counts.get(decision.value)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("macro evaluation observation count is invalid")
        ordered[decision.value] = value
    return {
        "macro_evaluation_decision_counts": ordered,
        "last_macro_evaluation_decision": last.value,
    }


@dataclass(frozen=True)
class L2ReplayRequest:
    manifest_path: str
    authority_path: str
    project_id: str
    evidence_class: str = "fixture"


@dataclass(frozen=True)
class L2ReplayResult:
    audit: dict[str, Any]
    normalized_bytes: bytes


def l2_request_from_config(config: Any, *, evidence_class: str = "fixture") -> L2ReplayRequest:
    """Build the internal-only replay request from explicit BacktestConfig fields."""
    if getattr(config, "execution_mode", None) != "nautilus_l2_fill":
        raise ValueError("L2 runner requires execution_mode=nautilus_l2_fill")
    values = (getattr(config, "l2_manifest_path", None), getattr(config, "l2_authority_path", None), getattr(config, "l2_project_id", None))
    if not all(values):
        raise ValueError("L2 runner requires explicit manifest, authority, and project identity")
    return L2ReplayRequest(*values, evidence_class=evidence_class)


def _source_hashes(manifest: L2Manifest) -> list[str]:
    values = []
    for source in manifest.files:
        digest = hashlib.sha256()
        with source.path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1_048_576), b""):
                digest.update(chunk)
        values.append(digest.hexdigest())
    return values


def _file_sha256(path: Any) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1_048_576), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _bundle_source_hashes(context: ValidatedL2Context) -> dict[str, list[dict[str, str]]]:
    """Keep raw depth and auxiliary credentials distinct in the audit."""
    def records(shards: Iterable[Any]) -> list[dict[str, str]]:
        return [
            {"file_id": shard.file_id, "sha256": _file_sha256(shard.path)}
            for shard in shards
        ]

    return {
        "checkpoint": records(context.bundle.checkpoint_shards),
        "diff": records(context.bundle.diff_shards),
        "agg_trade": records(context.bundle.agg_trade_shards),
    }


def _plain(value: Any) -> Any:
    """Convert the validator's immutable mapping tree to JSON-safe values."""
    if isinstance(value, dict) or hasattr(value, "items"):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    return value


def _continuity(manifest: L2Manifest) -> dict[str, int]:
    continuity = FuturesL2Continuity()
    gaps = reseeds = 0
    for row in iter_manifest_rows(manifest):
        if row["kind"] == "checkpoint":
            reseeds += int(continuity.on_checkpoint(int(row["timestamp"]), int(row["last_u"])) == "reseed")
        elif row["kind"] == "diff":
            gaps += int(continuity.on_diff(int(row["U"]), int(row["u"]), int(row["pu"])) == "gap")
    return {"gaps": gaps, "reseeds": reseeds}


class _FixtureL2FillProbe(Strategy):
    """TEST-ONLY fill harness; raw strategy composition is deferred to WU2C2."""
    def __init__(self, instrument_id, ledger: NativeEventLedger, segment_id: str) -> None:
        super().__init__(StrategyConfig(strategy_id=f"L2-RUNNER-{segment_id}"))
        self.instrument_id, self.ledger, self.submitted, self.boundary = instrument_id, ledger, False, None

    def on_start(self) -> None:
        self.subscribe_trade_ticks(self.instrument_id)

    def on_trade_tick(self, tick: TradeTick) -> None:
        if not self.submitted:
            self.submitted = True
            self.submit_order(self.order_factory.market(self.instrument_id, OrderSide.BUY, Quantity.from_str("2.000")))
        elif self.boundary is None:
            self.boundary = self._censor()

    def on_order_filled(self, event) -> None:
        self.ledger.record_trade({"kind": "fill_leg", "price": float(event.last_px), "quantity": float(event.last_qty), "ts_ns": int(event.ts_event)})

    def censor_l2_segment_boundary(self) -> dict[str, int]:
        return self.boundary if self.boundary is not None else self._censor()

    def _censor(self) -> dict[str, int]:
        from backend_nautilus.backtest.l2_lifecycle import censor_l2_segment_boundary
        return censor_l2_segment_boundary(self)


def _stream_native_batches(engine: BacktestEngine, batches: Iterable[Iterable[Any]]) -> dict[str, int]:
    """Run and clear each bounded batch without resetting engine callbacks or cache."""
    evidence = {"engine_cycles": 0, "max_engine_retained_data": 0, "retained_data_after_clear": 0}
    for batch in batches:
        engine.add_data(list(batch), sort=False)
        evidence["max_engine_retained_data"] = max(evidence["max_engine_retained_data"], len(engine.data))
        engine.sort_data()
        engine.run(streaming=True)
        evidence["engine_cycles"] += 1
        engine.clear_data()
        retained = len(engine.data)
        evidence["retained_data_after_clear"] = max(evidence["retained_data_after_clear"], retained)
        if retained:
            raise RuntimeError("Nautilus engine retained data after streaming clear_data")
    return evidence


def _feed_native_batches(engine: BacktestEngine, batches: Iterable[Any]) -> int:
    """Small test seam; real replay must use `_stream_native_batches`."""
    count = 0
    for batch in batches:
        engine.add_data([batch], sort=False)
        count += 1
    return count



def _bound_cycle_events(instrument, cycle: list[dict[str, Any]], book: dict[str, dict[float, float]]) -> tuple[tuple[Any, ...], tuple[Any, ...], tuple[Any, ...]]:
    """Convert one validated source cycle into CLEAR, auxiliary, and book phases."""
    from backend_nautilus.backtest.l2_replay import L2Delta
    clears, deltas = [], []
    for item in cycle:
        timestamp, kind = int(item["timestamp"]) * 1_000_000, item["kind"]
        if kind in {"clear", "checkpoint"}:
            book["bid"].clear(); book["ask"].clear()
            clears.append(L2Delta("CLEAR", None, None, None, timestamp))
        if kind in {"checkpoint", "diff"}:
            for side in ("bid", "ask"):
                for price, quantity in zip(item[f"{side}_prices"], item[f"{side}_qtys"]):
                    price, quantity = float(price), float(quantity)
                    action = "DELETE" if quantity == 0 else "UPDATE" if price in book[side] else "ADD"
                    if quantity: book[side][price] = quantity
                    else: book[side].pop(price, None)
                    deltas.append(L2Delta(action, side, price, quantity, timestamp))
    events: list[Any] = []
    for item in cycle:
        kind, timestamp = item["kind"], int(item["timestamp"]) * 1_000_000
        if kind == "agg_trade":
            events.append(TradeTick(instrument.id, instrument.make_price(float(item["price"])), instrument.make_qty(float(item["quantity"])), AggressorSide.SELLER if item.get("is_buyer_maker") else AggressorSide.BUYER, TradeId(f"L2-{item.get('source_order', 0)}-{item.get('row_order', 0)}"), timestamp, timestamp))
        elif kind == "bar":
            _, step, aggregation = BAR_SPECS[item["timeframe"]]
            events.append(Bar(BarType(instrument.id, BarSpecification(step, aggregation, PriceType.LAST)), instrument.make_price(float(item["open"])), instrument.make_price(float(item["high"])), instrument.make_price(float(item["low"])), instrument.make_price(float(item["close"])), instrument.make_qty(float(item["quantity"])), timestamp, timestamp))
    return (
        tuple(iter_native_l2_batches(instrument.id, clears)),
        tuple(events),
        tuple(iter_native_l2_batches(instrument.id, deltas)),
    )


def _run_bound_cycle(engine: BacktestEngine, clear: tuple[Any, ...], auxiliary: tuple[Any, ...], native: tuple[Any, ...], *, cycle: list[dict[str, Any]] | None = None, observer: Callable[[BacktestEngine, list[dict[str, Any]]], None] | None = None) -> int:
    """Insert one fully converted cycle in stable source order and always clear it."""
    if clear:
        engine.add_data(list(clear), sort=False)
    for event in auxiliary:
        engine.add_data([event], sort=False)
    if native:
        engine.add_data(list(native), sort=False)
    retained = len(engine.data)
    try:
        engine.sort_data()
        engine.run(streaming=True)
        if observer is not None and cycle is not None:
            observer(engine, cycle)
    finally:
        engine.clear_data()
    return retained

def run_validated_l2_replay(context: ValidatedL2Context, *, evidence_class: str = "captured_market", gate_evidence: dict[str, Any] | None = None, state_observer: Callable[[str, L2Segment, SegmentExecutionState], None] | None = None, cycle_observer: Callable[[BacktestEngine, list[dict[str, Any]]], None] | None = None) -> L2ReplayResult:
    """Run validator-bound source cycles through a fresh real Nautilus engine per segment."""
    if not isinstance(context, ValidatedL2Context) or evidence_class not in {"fixture", "captured_market"}:
        raise ValueError("validated L2 context and evidence class are required")
    _reject_intrabar_evaluation(context)
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import bind_l2_composition, build_raw_actors_and_strategy
    from backend_nautilus.backtest.latency import latency_nanos_from_ms
    from backend_nautilus.registry.adapter import RegistryAdapter
    gate_evidence = {} if gate_evidence is None else dict(gate_evidence)
    failed = sorted(name for name, value in gate_evidence.items() if value == "failed")
    if failed:
        raise RuntimeError(f"L2 replay blocked by failed fidelity gates: {', '.join(failed)}")
    require_native_l2_support()
    execution = context.execution_identity
    segments = [L2Segment(item.segment_id, item.start_ms, item.end_ms) for item in context.bundle.segments]
    minimum_duration = execution["warmup_ms"] + execution["safety_margin_ms"]
    eligible = iter(segment for segment in segments if segment.duration_ms >= minimum_duration)
    streaming = {"engine_cycles": 0, "max_engine_retained_data": 0, "retained_data_after_clear": 0}
    continuity = {"gap_clear_cycles": 0, "reseed_checkpoints": 0}
    states: dict[str, SegmentExecutionState] = {}
    def make_state() -> SegmentExecutionState:
        segment = next(eligible); registry = RegistryAdapter()
        config = BacktestConfig(strategy_file=str(context.bundle.strategy.path), strategy_name=context.loaded_strategy.file_stem, execution_mode="nautilus_l2_fill", maker_fee=execution["maker_fee"], taker_fee=execution["taker_fee"], sizing_mode_override=execution["sizing"]["mode"], fixed_usd_amount_override=execution["sizing"]["value"])
        actors, composition = build_raw_actors_and_strategy(registry=registry, data_dir="", instrument_id=execution["instrument_id"], replay_start_ms=segment.start_ms, strategies_dir=str(context.bundle.strategy.path.parent), backtest_config=config, live_mode=False, validated_l2=context)
        strategy = bind_l2_composition(composition, actors, registry)
        instrument = make_instrument(taker_fee=execution["taker_fee"], maker_fee=execution["maker_fee"])
        engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId(f"L2-PRODUCTIVE-{segment.segment_id}"), logging=LoggingConfig(log_level="ERROR", bypass_logging=True)))
        venue = {"venue": Venue("BINANCE"), "oms_type": OmsType.NETTING, "account_type": AccountType.MARGIN, "base_currency": USDT, "starting_balances": [Money(100_000, USDT)], "default_leverage": Decimal("5"), "bar_execution": False, "trade_execution": True}
        latency = latency_nanos_from_ms(execution["base_latency_ms"], insert_ms=execution["insert_latency_ms"], cancel_ms=execution["cancel_latency_ms"])
        if latency is not None:
            from nautilus_trader.backtest.models import LatencyModel
            venue["latency_model"] = LatencyModel(**latency)
        add_l2_venue(engine, **venue); engine.add_instrument(instrument)
        for actor in actors: engine.add_actor(actor)
        engine.add_strategy(strategy)
        state = SegmentExecutionState(engine, venue["venue"], actors, strategy, strategy._native_ledger); state.instrument = instrument; states[segment.segment_id] = state
        if state_observer is not None:
            state_observer("created", segment, state)
        return state
    def replay(state: SegmentExecutionState, segment: L2Segment) -> Iterable[dict[str, Any]]:
        bundle_segment = next(item for item in context.bundle.segments if item.segment_id == segment.segment_id)
        book = {"bid": {}, "ask": {}}
        for cycle in iter_validated_segment_cycles(context, bundle_segment):
            continuity["gap_clear_cycles"] += sum(item["kind"] == "clear" for item in cycle)
            continuity["reseed_checkpoints"] += sum(
                item["kind"] == "checkpoint" and item.get("segment_role") == "reseed"
                for item in cycle
            )
            clear, auxiliary, native = _bound_cycle_events(state.instrument, cycle, book)
            if not clear and not native:
                if auxiliary:
                    raise RuntimeError("validated L2 cycle has auxiliary data without book data")
                continue
            retained = _run_bound_cycle(state.engine, clear, auxiliary, native, cycle=cycle, observer=cycle_observer)
            if state.engine.data: raise RuntimeError("Nautilus engine retained data after streaming clear_data")
            for key, value in {"engine_cycles": 1, "max_engine_retained_data": retained, "retained_data_after_clear": 0}.items():
                streaming[key] = streaming[key] + value if key == "engine_cycles" else max(streaming[key], value)
        return state.strategy.native_trade_history
    results = run_l2_segments(segments, warmup_ms=execution["warmup_ms"], safety_margin_ms=execution["safety_margin_ms"], make_state=make_state, replay=replay, on_dispose=(lambda segment, state: state_observer("disposed", segment, state)) if state_observer is not None else None)
    hashes = _bundle_source_hashes(context)
    fills = [trade for state in states.values() for trade in state.ledger.native_trade_history]
    macro = [state.strategy.macro_evaluation_observation() for state in states.values()]
    audit = BacktestMetrics.l2_experimental_audit({
        "evidence_class": evidence_class,
        "fixture_vs_production": "fixture_bytes_real_native_engine_mechanics" if evidence_class == "fixture" else "captured_market_bound_real_native_engine_mechanics",
        "execution_mechanics": "real_nautilus_simulated_exchange",
        "manifest_identity": {"manifest_hash": context.bundle.manifest_hash, "binding_hash": context.bundle.binding_hash, "authority_hash": context.bundle.authority_hash, "predecessor_capture_authority_sha256": context.bundle.predecessor_capture_authority_sha256, "capture_receipt_sha256": context.bundle.capture_receipt_sha256, "acquisition_receipt_sha256": context.bundle.acquisition_receipt_sha256, "snapshot_binding_sha256": context.bundle.snapshot_binding_sha256},
        "raw_l2_hashes": {"checkpoint": hashes["checkpoint"], "diff": hashes["diff"]},
        "auxiliary_hashes": {"agg_trade": hashes["agg_trade"]},
        "loaded_strategy_identity": {"file_id": context.bundle.strategy.file_id, "sha256": _file_sha256(context.bundle.strategy.path), "file_stem": getattr(context.loaded_strategy, "file_stem", None), "yaml_name": getattr(context.loaded_strategy, "yaml_name", None), "strategy_names": sorted(getattr(context.loaded_strategy, "strategies", {}).keys())},
        "loaded_config_identity": {"execution_mode": "nautilus_l2_fill", "strategy_name": getattr(context.loaded_strategy, "file_stem", None), "strategy_sha256": _file_sha256(context.bundle.strategy.path)},
        "execution_identity": _plain(context.execution_identity),
        "clean_eligible_segments": [{"segment_id": item.segment_id, "duration_ms": item.duration_ms, "contained_trades": item.contained_trades, "contained_pnl": item.contained_pnl} for item in results if item.eligible],
        "excluded_segments": [{"segment_id": item.segment_id, "duration_ms": item.duration_ms, "reason": item.reason} for item in results if not item.eligible],
        "gap_clear_reseed": continuity,
        "genuine_native_fills": fills,
        "fully_contained_trades": [trade for item in results for trade in item.trades],
        "censorship": {"orders": sum(item.censored_orders for item in results), "positions": sum(item.censored_positions for item in results)},
        "gate_evidence": dict(sorted(gate_evidence.items())),
        "fixed_order_macro_decision_audit": macro,
        "bucket_archive_disclaimer": _BUCKET_DISCLAIMER,
        "queue_warning": _QUEUE_APPROXIMATION,
        "exchange_fifo_claim": "not_claimed",
        "segments": [item.__dict__ for item in results],
        "native_fills": fills,
        "macro": macro,
        "streaming": streaming,
    })
    return L2ReplayResult(audit, json.dumps(audit, sort_keys=True, separators=(",", ":"), default=str).encode())

def run_l2_replay(request: L2ReplayRequest, *, gate_evidence: dict[str, Any]) -> L2ReplayResult:
    """Compose validation, bounded segments, fresh states, and native L2 batches."""
    if request.evidence_class not in {"fixture", "raw"}:
        raise ValueError("L2 evidence_class must be fixture or raw")
    failed = sorted(name for name, value in gate_evidence.items() if value == "failed")
    if failed:
        raise RuntimeError(f"L2 replay blocked by failed fidelity gates: {', '.join(failed)}")
    if request.evidence_class == "raw":
        raise RuntimeError("raw L2 replay requires configured strategy composition (task 2.4)")
    require_native_l2_support()
    manifest = validate_manifest(request.manifest_path, request.authority_path, project_id=request.project_id)
    indexed = list(index_segments(iter_manifest_rows(manifest), manifest.warmup_ms, manifest.safety_margin_ms))
    segments = [L2Segment(f"{item.start_ms:08d}-{item.end_ms:08d}", item.start_ms, item.end_ms) for item in indexed]
    streamed_rows = peak_batch = 0
    streaming = {"engine_cycles": 0, "max_engine_retained_data": 0, "retained_data_after_clear": 0}
    native: dict[str, NativeEventLedger] = {}
    audit_strategy: Strategy | None = None

    def make_state(segment: L2Segment) -> SegmentExecutionState:
        nonlocal audit_strategy
        instrument, ledger = make_instrument(), NativeEventLedger()
        engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId(f"L2-RUNNER-{segment.segment_id}"), logging=LoggingConfig(log_level="ERROR")))
        add_l2_venue(engine, venue=Venue("BINANCE"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN, base_currency=USDT, starting_balances=[Money(100_000, USDT)], default_leverage=Decimal("5"))
        engine.add_instrument(instrument)
        strategy = _FixtureL2FillProbe(instrument.id, ledger, segment.segment_id)
        audit_strategy = strategy
        engine.add_strategy(strategy); native[segment.segment_id] = ledger
        return SegmentExecutionState(engine, Venue("BINANCE"), [], strategy, ledger)

    def bounded_replay(state: SegmentExecutionState, segment: L2Segment) -> Iterable[dict[str, Any]]:
        nonlocal streamed_rows, peak_batch
        rows = (row for row in iter_manifest_rows(manifest) if segment.start_ms <= int(row["timestamp"]) <= segment.end_ms)
        latest_book_batch = None
        def batches():
            nonlocal streamed_rows, peak_batch, latest_book_batch
            for batch in iter_native_l2_batches(state.strategy.instrument_id, translate_l2_rows(rows)):
                latest_book_batch = batch
                streamed_rows += len(batch.deltas); peak_batch = max(peak_batch, len(batch.deltas)); yield (batch,)
        for evidence in (_stream_native_batches(state.engine, batches()),):
            for key, value in evidence.items():
                streaming[key] = max(streaming[key], value) if key != "engine_cycles" else streaming[key] + value
        if latest_book_batch is None:
            raise RuntimeError("eligible L2 segment produced no native order-book batch")
        timestamp = segment.end_ms * 1_000_000 + 999_999
        ticks = ((latest_book_batch, TradeTick(state.strategy.instrument_id, Price.from_str("101.0"), Quantity.from_str("1.000"), AggressorSide.BUYER, TradeId(f"L2-{segment.segment_id}-{index}"), timestamp + index, timestamp + index)) for index in range(2))
        evidence = _stream_native_batches(state.engine, ticks)
        for key, value in evidence.items():
            streaming[key] = max(streaming[key], value) if key != "engine_cycles" else streaming[key] + value
        for order in state.engine.cache.orders():
            state.ledger.record_order_event({"status": order.status.name, "filled": float(order.filled_qty), "leaves": float(order.leaves_qty)})
        return ()

    states = iter(segment for segment in segments if segment.duration_ms > manifest.warmup_ms + manifest.safety_margin_ms)
    results = run_l2_segments(segments, warmup_ms=manifest.warmup_ms, safety_margin_ms=manifest.safety_margin_ms, make_state=lambda: make_state(next(states)), replay=bounded_replay)
    fill_legs = [trade for ledger in native.values() for trade in ledger.native_trade_history]
    order_events = [event for ledger in native.values() for event in ledger.order_events]
    clean = [{"segment_id": item.segment_id, "duration_ms": item.duration_ms, "contained_pnl": item.contained_pnl, "fills": len(native[item.segment_id].native_trade_history)} for item in results if item.eligible]
    excluded = [{"segment_id": item.segment_id, "duration_ms": item.duration_ms, "reason": item.reason} for item in results if not item.eligible]
    audit = BacktestMetrics.l2_experimental_audit({
        "version": manifest.version, "schema": manifest.schema, "source_type": manifest.source_type, "binding_hash": manifest.binding_hash, "authority_hash": manifest.authority_hash, "manifest_hash": manifest.manifest_hash,
        "source_hashes": _source_hashes(manifest), "gate_evidence": dict(sorted(gate_evidence.items())),
        "nautilus_version": nautilus_trader.__version__, "queue_approximation": _QUEUE_APPROXIMATION,
        "fixture_vs_production": "fixture_only_not_production_certification" if request.evidence_class == "fixture" else "raw_manifest_bound_unverified",
        "bucket_archive_disclaimer": _BUCKET_DISCLAIMER, "clean_segments": clean, "excluded_segments": excluded,
        **macro_evaluation_observation_for_audit(audit_strategy),
        "native_fills": fill_legs, "partial_orders": sum(event["status"] == "PARTIALLY_FILLED" for event in order_events), "consumed_levels": sorted({fill["price"] for fill in fill_legs}),
        "censorship": {"orders": sum(item.censored_orders for item in results), "positions": sum(item.censored_positions for item in results), "exposure": sum(item.censored_positions for item in results)},
        "streaming": {"native_events": streamed_rows, "peak_native_batch_events": peak_batch, **streaming}, **_continuity(manifest),
    })
    return L2ReplayResult(audit, json.dumps(audit, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


