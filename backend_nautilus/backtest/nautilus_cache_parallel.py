"""Strategy-partitioned parallel wrapper for the Cribado batch evaluator.

Design: docs/CRIBADO_BATCH_PARALLEL_DESIGN.md (Capa 3 / B3 PR4).

Non-negotiable requirement: results from ``batch_evaluate_parallel`` must be
**bit-identical** to ``batch_evaluate_from_nautilus_cache`` (the serial lane),
for the same inputs. This is verified by
``backend_nautilus/tests/test_cribado_batch_parallel_equivalence.py``.

How bit-exactness is achieved (by construction, not by luck):

1. Partition axis = STRATEGY, never day/snapshot. Per-strategy state (open
   position, ``_daily_count``, equity curve, ``last_4h_boundary_ms``, ...) is
   cross-day but never cross-strategy (see design doc §"Serial mechanics").
   Partitioning by strategy therefore needs ZERO merge/serialize logic for
   live state — each partition is a fully independent whole-range replay.
2. Each worker calls the UNCHANGED serial
   ``batch_evaluate_from_nautilus_cache`` on its contiguous sublist of
   strategy names. The evaluation code path is not touched or reimplemented
   here — this module only fans work out and merges results back.
3. Reassembly is by-key (strategy_name), then re-inserted into the ORIGINAL
   ``strategy_names`` order — never by completion order (``imap_unordered``
   completes non-deterministically), so downstream dict iteration is
   identical to the serial lane's dict iteration.

Windows spawn safety mirrors ``scripts/build_cache_nautilus.py::_build_chunk_worker``:
the worker function is module-level (picklable), its argument tuple contains
only primitives (str/int/float/bool/list[str]), and heavy imports
(``nautilus_trader`` via ``nautilus_cache_evaluator``) are lazy, inside the
worker body, so they only pay import cost in processes that actually use them.

``YAMLSignalStrategy``/``TradeSimulator`` instances (locks, engine handles)
never cross the process boundary. Workers return plain-old-data
(``trades``, ``metrics``, ``equity_curve``, and scalar signal fields); the
parent wraps equity and signals in the tiny ``_SlimResult`` shim so callers
written against ``strategy_obj._sim.equity_curve`` or ``strategy_obj.signals``
(``backend_nautilus/generator/nautilus_batch_worker.py``) keep working
unmodified.
"""

from __future__ import annotations

import logging
import math
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_SignalFields = tuple[str | None, int | float | None]
_SlimPayload = tuple[list[dict], dict, list[dict], list[_SignalFields], dict | None]

_log = logging.getLogger(__name__)

# Default cap on process count — mirrors build_cache_nautilus.py's workers knob.
DEFAULT_MAX_WORKERS = 8


class _SlimSim:
    """Inert stand-in for the simulator fields consumed by the batch worker."""

    __slots__ = ("equity_curve", "min_notional_rejections")

    def __init__(self, equity_curve: list[dict], min_notional_rejections: dict | None):
        self.equity_curve = equity_curve
        self.min_notional_rejections = min_notional_rejections


class _SlimResult:
    """Inert strategy view for equity and canonical entry-signal serialization."""

    __slots__ = ("_sim", "signals")

    def __init__(self, equity_curve: list[dict], signal_fields: list[_SignalFields],
                 min_notional_rejections: dict | None):
        self._sim = _SlimSim(equity_curve, min_notional_rejections)
        # Keep the serializer responsible for accepted sides and timestamp
        # conversion; IPC carries only the two fields it actually reads.
        self.signals = [
            SimpleNamespace(type=SimpleNamespace(value=side), timestamp=timestamp)
            for side, timestamp in signal_fields
        ]


def _partition_names(strategy_names: list[str], n_partitions: int) -> list[list[str]]:
    """Split ``strategy_names`` into ``n_partitions`` contiguous chunks, input order.

    Pure function of ``(strategy_names, n_partitions)`` — the same inputs always
    produce the same partitions, which is required for the reassembly-by-key
    step to be deterministic and for the equivalence test's partition-boundary
    checks (workers=2 vs workers=3) to be meaningful.
    """
    n = len(strategy_names)
    if n == 0:
        return []
    n_partitions = max(1, min(n_partitions, n))
    chunk_size = math.ceil(n / n_partitions)
    return [
        strategy_names[i : i + chunk_size]
        for i in range(0, n, chunk_size)
    ]


def _partition_worker(
    args_tuple: tuple,
) -> tuple[str, dict[str, _SlimPayload] | None, str | None]:
    """Module-level, Windows-spawn-safe worker.

    Runs the UNCHANGED serial ``batch_evaluate_from_nautilus_cache`` on a
    contiguous sublist of strategy names — bit-exactness is inherited by
    construction, not reimplemented here.

    Args:
        args_tuple: ``(names_sublist, date_from, date_to, initial_capital,
            leverage, fees_pct, slippage_pct, strategies_dir, cache_dir_str,
            execution_mode, symbol, imbalance_warmup_enabled,
            imbalance_warmup_lookback_days, partition_label)`` — primitives
            only, so multiprocessing (spawn mode on Windows) can pickle it.

    Returns:
        ``(partition_label, slim_results_or_None, error_traceback_or_None)``.
        ``slim_results`` maps each strategy to trades, metrics, equity, and
        scalar signal fields — no engine objects. On exception, ``slim_results`` is
        ``None`` and ``error_traceback`` carries the formatted traceback; the
        parent NEVER treats a partition error as an empty/partial result.
    """
    (
        names_sublist,
        date_from,
        date_to,
        initial_capital,
        leverage,
        fees_pct,
        slippage_pct,
        strategies_dir,
        cache_dir_str,
        execution_mode,
        symbol,
        imbalance_warmup_enabled,
        imbalance_warmup_lookback_days,
        partition_label,
    ) = args_tuple

    try:
        # Lazy heavy import — Windows spawn re-executes this module fresh in
        # each child process; importing nautilus_trader et al. at module
        # import time would tax every child's bootstrap even in tests that
        # exercise this worker in-process without ever touching Nautilus.
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            batch_evaluate_from_nautilus_cache,
        )

        result = batch_evaluate_from_nautilus_cache(
            strategy_names=names_sublist,
            date_from=date_from,
            date_to=date_to,
            initial_capital=initial_capital,
            leverage=leverage,
            fees_pct=fees_pct,
            slippage_pct=slippage_pct,
            strategies_dir=strategies_dir,
            cache_dir=cache_dir_str,
            execution_mode=execution_mode,
            symbol=symbol,
            imbalance_warmup_enabled=imbalance_warmup_enabled,
            imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
            verbose=False,
        )
        slim: dict[str, _SlimPayload] = {}
        for name, (trades, metrics, strategy) in result.items():
            sim = getattr(strategy, "_sim", None)
            equity_curve = (
                list(getattr(sim, "equity_curve", []) or []) if sim is not None else []
            )
            signal_fields = [
                (getattr(getattr(signal, "type", None), "value", None),
                 getattr(signal, "timestamp", None))
                for signal in getattr(strategy, "signals", ())
            ]
            rejections = getattr(sim, "min_notional_rejections", None)
            slim[name] = (trades, metrics, equity_curve, signal_fields,
                          dict(rejections) if rejections is not None else None)
        return (partition_label, slim, None)
    except Exception as exc:  # noqa: BLE001 - must propagate to the parent, never swallow
        import traceback as _tb

        return (partition_label, None, f"{exc}\n{_tb.format_exc()}")


def batch_evaluate_parallel(
    strategy_names: list[str],
    date_from: str,
    date_to: str,
    *,
    initial_capital: float = 500.0,
    leverage: int = 5,
    fees_pct: float = 0.055,
    slippage_pct: float = 0.01,
    strategies_dir: str = "",
    cache_dir: str | Path = "",
    execution_mode: str = "compat_fixed_slippage",
    symbol: str = "btcusdt",
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
    verbose: bool = False,
    workers: int | None = None,
    serial_fallback_threshold: int | None = None,
) -> dict[str, tuple[list[dict], dict, Any]]:
    """Strategy-partitioned parallel wrapper around ``batch_evaluate_from_nautilus_cache``.

    Bit-identical to the serial function for the same inputs (see module
    docstring for how). Never reimplements evaluation logic — only fans
    ``strategy_names`` out to a ``multiprocessing.Pool`` of workers, each
    running the untouched serial function on a contiguous sublist, then merges
    results back by strategy_name in the ORIGINAL input order.

    Args:
        workers: process count. Defaults to ``min(8, os.cpu_count() or 4)``.
            ``workers=1`` always takes the serial fast-path (no Pool spawn).
        serial_fallback_threshold: below this many strategies, call the serial
            function directly instead of spawning a Pool — spawn overhead
            dominates for small N. Defaults to ``2 * resolved_workers`` (i.e.
            at least 2 strategies per worker before parallelizing pays off);
            pass an explicit int to override (e.g. for tests that want to
            force the Pool path even at small N).

    Raises:
        ValueError: duplicate strategy names, or unsupported ``execution_mode``
            — raised BEFORE any partitioning or cache load, same as serial.
        RuntimeError: any worker partition raised an exception. The batch
            fails loudly as a whole — partial results are never returned
            silently.
    """
    # Lazy import: keeps this module importable without nautilus_trader for
    # anything that only needs _partition_names/_SlimResult (e.g. unit tests
    # of the partitioning logic run in-process).
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _raise_if_depth_actors_required,
        _raise_if_intrabar_evaluation_required,
        batch_evaluate_from_nautilus_cache,
    )

    # ---- Guards, run ONCE, BEFORE partitioning — same fail-fast contract as
    # the serial function (one bad strategy aborts the WHOLE batch, never a
    # partial run over the survivors). ----
    seen: set[str] = set()
    dupes: list[str] = [n for n in strategy_names if n in seen or seen.add(n)]  # type: ignore[func-returns-value]
    if dupes:
        raise ValueError(f"strategy_names contains duplicates: {sorted(set(dupes))}")

    if execution_mode != "compat_fixed_slippage":
        raise ValueError(
            "batch_evaluate_parallel requires execution_mode="
            f"compat_fixed_slippage; got {execution_mode!r}."
        )

    if not strategies_dir:
        root = Path(__file__).resolve().parent.parent.parent
        strategies_dir = str(root / "backend" / "signals" / "strategies")

    _raise_if_depth_actors_required(strategy_names, strategies_dir)
    _raise_if_intrabar_evaluation_required(strategy_names, strategies_dir)

    n = len(strategy_names)
    if n == 0:
        return {}

    resolved_workers = workers if workers is not None else min(
        DEFAULT_MAX_WORKERS, os.cpu_count() or 4
    )
    resolved_workers = max(1, resolved_workers)

    threshold = (
        serial_fallback_threshold
        if serial_fallback_threshold is not None
        else 2 * resolved_workers
    )

    use_serial = resolved_workers == 1 or n < threshold

    cache_dir_str = str(Path(cache_dir)) if cache_dir else ""

    if use_serial:
        if verbose:
            print(
                f"[cribado-parallel] N={n} strategies, workers={resolved_workers}, "
                f"threshold={threshold} -> serial fast-path (no Pool)"
            )
        return batch_evaluate_from_nautilus_cache(
            strategy_names=strategy_names,
            date_from=date_from,
            date_to=date_to,
            initial_capital=initial_capital,
            leverage=leverage,
            fees_pct=fees_pct,
            slippage_pct=slippage_pct,
            strategies_dir=strategies_dir,
            cache_dir=cache_dir,
            execution_mode=execution_mode,
            symbol=symbol,
            imbalance_warmup_enabled=imbalance_warmup_enabled,
            imbalance_warmup_lookback_days=imbalance_warmup_lookback_days,
            verbose=verbose,
        )

    partitions = _partition_names(strategy_names, resolved_workers)

    worker_args = [
        (
            partition,
            date_from,
            date_to,
            initial_capital,
            leverage,
            fees_pct,
            slippage_pct,
            strategies_dir,
            cache_dir_str,
            execution_mode,
            symbol,
            imbalance_warmup_enabled,
            imbalance_warmup_lookback_days,
            f"{partition[0]}..{partition[-1]} (n={len(partition)})",
        )
        for partition in partitions
    ]

    import multiprocessing as _mp

    if verbose:
        print(
            f"[cribado-parallel] Dispatching {len(partitions)} partition(s) "
            f"to {resolved_workers} worker(s)..."
        )

    merged: dict[str, tuple[list[dict], dict, Any]] = {}
    failed_partitions: list[str] = []

    with _mp.Pool(processes=resolved_workers) as pool:
        for label, slim_result, err in pool.imap_unordered(_partition_worker, worker_args):
            if err is not None:
                failed_partitions.append(f"[{label}] {err}")
                continue
            for name, (trades, metrics, equity_curve, signal_fields, rejections) in slim_result.items():
                merged[name] = (trades, metrics, _SlimResult(equity_curve, signal_fields, rejections))

    if failed_partitions:
        # Fail LOUDLY for the whole batch — never return a silent partial
        # result when a worker crashed (design doc "Error handling").
        raise RuntimeError(
            "batch_evaluate_parallel: one or more worker partitions failed — "
            "no partial results returned:\n" + "\n".join(failed_partitions)
        )

    # Deterministic reassembly: re-insert in the ORIGINAL strategy_names order
    # so downstream dict iteration matches the serial lane exactly,
    # independent of imap_unordered completion order.
    #
    # Guard (FIX 3, JD round): a partition's slim_result dict could in
    # principle omit a requested name (e.g. nautilus_batch_worker.py's
    # comment on a candidate "vanishing from batch_result") without that
    # partition being reported as failed above. Reassembling via a bare
    # dict-comprehension `merged[name]` would then raise an uninformative
    # KeyError deep in this line, silently diverging from whatever the
    # serial lane does with the same gap (it may legitimately return a
    # partial dict). Fail loudly and name the missing strategies instead of
    # crashing opaquely.
    missing = [name for name in strategy_names if name not in merged]
    if missing:
        raise RuntimeError(
            "batch_evaluate_parallel: reassembly failed — the following "
            f"strategies never produced a result from any worker partition: "
            f"{missing}. This means a worker returned a slim_result dict "
            "missing one or more requested names without the partition "
            "itself being reported as failed — investigate "
            "batch_evaluate_from_nautilus_cache for a name silently dropped "
            "from its return value."
        )
    return {name: merged[name] for name in strategy_names}
