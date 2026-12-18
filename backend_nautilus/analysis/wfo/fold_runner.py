"""Orquestador side-effectful: corre IS/OOS por subprocess y arma un FoldResult.

Unico modulo de `wfo/` que hace I/O real (subprocess + filesystem). Mirror de
`_run_compat_baseline_for_parity` (`scripts/run_backtest_nautilus.py:1031-1066`),
pero hard-codeando el modo canonico `nautilus_trade_fill` en vez de compat.

Ver design.md §4. Los guardrails de fidelidad #1 (argv) y #2 (read-back) viven
aca y son `raise WfoError` explicito — NUNCA `assert` (los asserts se strippean
bajo `python -O`).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date

from backend_nautilus.analysis.contracts import RobustnessInputError
from backend_nautilus.analysis.loader import load_run
from backend_nautilus.analysis.wfo.contracts import (
    FoldResult,
    FoldSpec,
    SegmentMetrics,
    WfoError,
)

_admission_context = threading.local()


class _AdmissionStopped(Exception):
    pass


_REPLAY_SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
    "scripts",
    "run_backtest_nautilus.py",
)


def _build_replay_argv(
    python_exe: str,
    script_path: str,
    *,
    strategy: str,
    date_from: str,
    date_to: str,
    capital: float,
    leverage: int,
    slippage_pct: float,
    fees_pct: float,
    symbol: str,
    data_dir: str,
    strategies_dir: str,
    output_dir: str,
    legacy_bar_exits: bool = False,
) -> list[str]:
    """Construye el argv de un Replay Nautilus canonico para un segmento.

    Unica fuente de verdad de los guardrails de fidelidad #1: el flag
    `--use-nautilus-cache` NO es parametro de esta funcion — no se puede
    inyectar de ninguna forma. `--execution-mode nautilus_trade_fill` y
    `--mode precise` estan hard-codeados.
    """
    argv = [
        python_exe,
        script_path,
        "--strategy", strategy,
        "--from", date_from,
        "--to", date_to,
        "--mode", "precise",
        "--capital", str(capital),
        "--leverage", str(leverage),
        "--slippage-pct", str(slippage_pct),
        "--fees-pct", str(fees_pct),
        "--symbol", symbol,
        "--data-dir", data_dir,
        "--strategies-dir", strategies_dir,
        "--output", output_dir,
        "--execution-mode", "nautilus_trade_fill",
    ]
    if legacy_bar_exits:
        argv.append("--legacy-bar-exits")
    # Guardrail de fidelidad #1 — belt-and-suspenders explicit raise (nunca
    # bare assert): el argv jamas puede llevar el flag de cache ni faltarle
    # el modo canonico.
    if "--use-nautilus-cache" in argv or "nautilus_trade_fill" not in argv:
        raise WfoError(
            "_build_replay_argv: fidelity guard #1 violated — cache flag present "
            "or canonical execution mode missing from argv"
        )
    return argv


def _scoped_rmtree(path: str, allowed_root: str, *, context: str) -> None:
    """rmtree with the same realpath+startswith scope guard used in
    `scenarios/runner.py::_scoped_rmtree` / `wfo/optimizer.py::_scoped_rmtree`
    — explicit `raise WfoError`, NEVER a bare assert (G5, judgment-day
    round 1: harden `run_segment` itself, the shared seam both scenarios
    and WFO folds funnel through, instead of relying on each caller to
    pre-clean)."""
    def canonical(value):
        resolved = os.path.realpath(value)
        # Windows realpath can add the extended prefix only to the path that
        # happens to exist while parallel folds are creating the output root.
        if os.name == 'nt':
            if resolved.startswith('\\\\?\\UNC\\'):
                resolved = '\\\\' + resolved[8:]
            elif resolved.startswith('\\\\?\\'):
                resolved = resolved[4:]
            resolved = os.path.normcase(resolved)
        return resolved

    resolved_root = canonical(allowed_root)
    resolved_path = canonical(path)
    # judgment-day round 3 re-judge (FIX 4): require STRICT containment —
    # the previous `and resolved_path != resolved_root` allowance let
    # `_scoped_rmtree(root, root)` delete the ENTIRE allowed root without
    # raising. Runs UNCONDITIONALLY, before the existence check below (FIX
    # 5 dedup precedent — a not-yet-created escaped path must be caught too).
    if not resolved_path.startswith(resolved_root + os.sep):
        raise WfoError(
            f"{context}: path '{resolved_path}' escapes allowed root "
            f"'{resolved_root}' — refusing rmtree outside the expected output tree"
        )
    if not os.path.isdir(path):
        return
    shutil.rmtree(path, ignore_errors=True)
    # E3 (judgment-day round 2): `ignore_errors=True` silently swallows a
    # locked-file error (common on Windows) — the dir can survive rmtree
    # non-empty while every downstream caller assumes a fresh, empty dir.
    # Never proceed on stale residue: raise loudly instead.
    if os.path.isdir(path) and os.listdir(path):
        raise WfoError(
            f"{context}: '{path}' still exists and is non-empty after rmtree "
            "— a locked file likely prevented cleanup; refusing to proceed on stale residue"
        )


def run_segment(
    *,
    seg_from: str,
    seg_to: str,
    strategy: str,
    capital: float,
    leverage: int,
    slippage_pct: float,
    fees_pct: float,
    symbol: str,
    data_dir: str,
    strategies_dir: str,
    output_dir: str,
    out_root: str,
    seconds_per_day: float,
    timeout_safety: float,
    fixed_overhead_s: float,
    python_exe: str,
    fold_id: int,
    segment_label: str,
    legacy_bar_exits: bool = False,
    verify_exit_model: bool = False,
) -> SegmentMetrics:
    # G5 (judgment-day round 1, hardened in round 2) — pre-clean, mirroring
    # `scenarios/runner.py`'s `_scoped_rmtree`. `os.makedirs(..., exist_ok=True)`
    # alone never removes a stale `metrics.json`/`trades.json` left over from
    # a prior run of this exact (deterministic, timestamp-free) output_dir —
    # this guarantees the fresh replay always writes into an empty dir.
    #
    # Round-2 fix: scoping against `output_dir`'s OWN parent (derived from the
    # same, possibly-bad, input) is near-vacuous — it only catches a leaf
    # symlink, never a wrong-but-real path, because the "unrelated directory"
    # IS the scope itself in that case. Scope against `out_root`, an
    # INDEPENDENT run root supplied by the caller (same pattern as
    # `optimizer.py::_scoped_rmtree` and `scenarios/runner.py::_scoped_rmtree`),
    # so a bad `output_dir` genuinely has to escape a directory it was not
    # derived from to be caught.
    output_dir_abs = os.path.abspath(output_dir)
    _scoped_rmtree(
        output_dir_abs, out_root, context=f"fold {fold_id} {segment_label}: pre-clean"
    )
    os.makedirs(output_dir, exist_ok=True)

    argv = _build_replay_argv(
        python_exe,
        _REPLAY_SCRIPT,
        strategy=strategy,
        date_from=seg_from,
        date_to=seg_to,
        capital=capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        fees_pct=fees_pct,
        symbol=symbol,
        data_dir=data_dir,
        strategies_dir=strategies_dir,
        output_dir=output_dir,
        legacy_bar_exits=legacy_bar_exits,
    )

    from backend_nautilus.campaign.maker_replay import maker_metrics, maker_replay_argv_for_strategy
    argv += maker_replay_argv_for_strategy(strategies_dir, strategy)

    seg_days = (date.fromisoformat(seg_to) - date.fromisoformat(seg_from)).days + 1
    # Fixed overhead (data load, warmup, indicator seeding) is amortized in
    # multi-day runs but dominates short (e.g. 1-day) replays: a real 1-day
    # replay timed out at 483s (= 1 * 161 * 3), because the per-day-only
    # formula assumed startup cost scales with seg_days when in reality it is
    # a roughly constant term. See fix/paso6-wfo-followups.
    timeout_s = fixed_overhead_s + seg_days * seconds_per_day * timeout_safety

    try:
        admission = getattr(_admission_context, 'value', None)
        if admission is None:
            result = subprocess.run(
                argv, capture_output=True, text=True, timeout=timeout_s,
                encoding="utf-8", errors="replace",
            )
        else:
            lock, stop, children = admission
            with lock:
                if stop.is_set():
                    raise _AdmissionStopped()
                try:
                    process = subprocess.Popen(
                        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, encoding="utf-8", errors="replace",
                    )
                    children.add(process)
                except BaseException:
                    stop.set()
                    raise
            try:
                with process:
                    try:
                        stdout, stderr = process.communicate(timeout=timeout_s)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate()
                        raise
                    except BaseException:
                        process.kill()
                        raise
                    result = subprocess.CompletedProcess(argv, process.poll(), stdout, stderr)
            finally:
                with lock:
                    children.discard(process)
    except subprocess.TimeoutExpired as exc:
        raise WfoError(
            f"fold {fold_id} {segment_label}: replay timed out after {timeout_s:.0f}s "
            f"(seg_days={seg_days})"
        ) from exc
    except (FileNotFoundError, OSError) as exc:
        raise WfoError(
            f"fold {fold_id} {segment_label}: could not launch replay subprocess "
            f"(bad interpreter or script path: {python_exe!r} / {_REPLAY_SCRIPT!r}): {exc}"
        ) from exc
    except UnicodeDecodeError as exc:
        raise WfoError(
            f"fold {fold_id} {segment_label}: replay subprocess output could not be "
            f"decoded as utf-8: {exc}"
        ) from exc

    if result.returncode != 0:
        stderr_tail = (result.stderr or "")[-1000:]
        raise WfoError(
            f"fold {fold_id} {segment_label}: replay failed rc={result.returncode}: {stderr_tail}"
        )

    try:
        # require_fidelity=False: this call site runs its OWN guardrail #2
        # right below (execution_mode/validation_status + stale-file
        # cross-check against the requested strategy/window), with more
        # specific WfoError messages. Deferring to loader.load_run's generic
        # fail-closed default here would just wrap the same check in a less
        # specific error before this function's own checks ever run.
        run_inputs = load_run(output_dir, capital_override=capital, require_fidelity=False)
    except RobustnessInputError as exc:
        raise WfoError(
            f"fold {fold_id} {segment_label}: could not load replay outputs from "
            f"'{output_dir}': {exc}"
        ) from exc

    m = run_inputs.metrics

    # Guardrail de fidelidad #2 — read-back post-run, HARD FAIL, no skippable
    # por ningun flag. Cierra el escape hatch de --planner-mode warn.
    #
    # Extension stale-file: los output dirs son deterministicos (sin
    # timestamp) y `os.makedirs(..., exist_ok=True)` nunca los limpia, asi
    # que un `metrics.json` valido pero VIEJO (de un run anterior con otro
    # strategy/segmento) podria aceptarse silenciosamente si el subprocess
    # actual fallara en escribir de nuevo. Cross-check explicito contra el
    # segmento/strategy PEDIDOS.
    metrics_strategy = m.get("strategy")
    metrics_date_from = m.get("date_from")
    metrics_date_to = m.get("date_to")
    if metrics_strategy != strategy or metrics_date_from != seg_from or metrics_date_to != seg_to:
        raise WfoError(
            f"fold {fold_id} {segment_label}: stale metrics.json mismatch in '{output_dir}' — "
            f"requested strategy={strategy!r} date_from={seg_from!r} date_to={seg_to!r}, "
            f"but read back strategy={metrics_strategy!r} date_from={metrics_date_from!r} "
            f"date_to={metrics_date_to!r} — refusing a possibly-stale fresh replay read-back"
        )

    expected_exit_model = "bar_close_heuristic" if legacy_bar_exits else "native_bracket"
    if verify_exit_model and m.get("exit_model") != expected_exit_model:
        raise WfoError(
            f"fold {fold_id} {segment_label}: exit_model={m.get('exit_model')!r} "
            f"does not match requested {expected_exit_model!r}"
        )

    execution_mode = m.get("execution_mode")
    if execution_mode != "nautilus_trade_fill":
        raise WfoError(
            f"fold {fold_id} {segment_label}: execution_mode={execution_mode!r} "
            "— refusing Cribado/compat PnL in a WFO verdict"
        )
    validation_status = m.get("validation_status")
    if validation_status != "VALIDATED":
        raise WfoError(
            f"fold {fold_id} {segment_label}: validation_status={validation_status!r} "
            "— warn/blocked run must not feed a WFO verdict"
        )

    result_class = m.get("result_class")
    if result_class != "VALIDATED":
        raise WfoError(
            f"fold {fold_id} {segment_label}: result_class={result_class!r} "
            "— only validated replay results may feed a WFO verdict. Common causes: "
            "a missing/stale (>7 days) or environment-mismatched fidelity-gates "
            "summary (regenerate with scripts/run_fidelity_gates.py --gate-scope pr) "
            "or a non-promotable actor plan (depth SCREENING-tier indicators)"
        )
    days_missing = m.get("days_missing", [])
    if days_missing != []:
        raise WfoError(
            f"fold {fold_id} {segment_label}: days_missing={days_missing!r} "
            "— incomplete replay must not feed a WFO verdict"
        )

    # WU2 (C1/H4/H5/M1/M5 fidelity fix) — Guardrail de fidelidad #3: cada
    # replay nautilus_trade_fill DEBE ahora traer el haircut post-hoc de
    # ejecucion (WU1). Su ausencia significa un artefacto stale/pre-haircut
    # (metrics.json de un run_backtest_nautilus.py viejo) — aceptarlo en
    # silencio reintroduciria exactamente el bug que este fix cierra: el
    # stress slippage_5x volveria a ser un no-op para modo native. FAIL
    # CLOSED, sin fallback tolerante (a diferencia de profit_factor/
    # calmar_ratio arriba, que SI son campos legitimamente opcionales).
    _hc = m.get("execution_haircut")
    _total_pnl_haircut = m.get("total_pnl_haircut")
    if _hc is None or _total_pnl_haircut is None or "total_pnl_pct_haircut" not in m:
        raise WfoError(
            f"fold {fold_id} {segment_label}: execution_mode=nautilus_trade_fill "
            "but metrics.json is missing execution_haircut/total_pnl_haircut/"
            "total_pnl_pct_haircut — this artifact predates the WU1 execution-haircut "
            "fix (or was produced by a stale script); a fresh replay always carries "
            "these keys. Refusing to feed un-haircut PnL into a WFO verdict (would "
            "silently make the slippage stress a no-op again)."
        )

    # Guardrail de fidelidad #4: cross-check que el metrics.json leido de vuelta
    # fue efectivamente producido con el slippage/fees PEDIDOS para este segmento
    # — cierra el escape hatch de un output_dir reusado/stale que pasara el check
    # de strategy/date_from/date_to (arriba) pero llevara un slippage_pct distinto
    # (p.ej. un cell cacheado de un run baseline reusado para el run stressed).
    _FLOAT_TOL = 1e-9
    metrics_slippage_pct = m.get("slippage_pct")
    metrics_fees_pct = m.get("fees_pct")

    # judgment-day round 1, FIX 7: a malformed artifact value (e.g. a
    # non-numeric string smuggled into a corrupted/hand-edited metrics.json)
    # must raise `WfoError` with a clear message, consistent with this file's
    # fail-CLOSED discipline — not a raw ValueError/TypeError from a bare
    # float() call that a caller might not expect/catch.
    def _safe_float_or_raise(value, *, field: str):
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise WfoError(
                f"fold {fold_id} {segment_label}: malformed '{field}' in "
                f"'{output_dir}' metrics.json — expected a number, got {value!r}: {exc}"
            ) from exc

    if metrics_slippage_pct is None or (
        abs(
            _safe_float_or_raise(metrics_slippage_pct, field="slippage_pct")
            - _safe_float_or_raise(slippage_pct, field="slippage_pct (requested)")
        )
        > _FLOAT_TOL
    ):
        raise WfoError(
            f"fold {fold_id} {segment_label}: stale metrics.json mismatch in '{output_dir}' — "
            f"requested slippage_pct={slippage_pct!r}, but read back "
            f"slippage_pct={metrics_slippage_pct!r} — refusing a possibly-stale fresh "
            "replay read-back (this would silently no-op the slippage stress)"
        )
    if metrics_fees_pct is None or (
        abs(
            _safe_float_or_raise(metrics_fees_pct, field="fees_pct")
            - _safe_float_or_raise(fees_pct, field="fees_pct (requested)")
        )
        > _FLOAT_TOL
    ):
        raise WfoError(
            f"fold {fold_id} {segment_label}: stale metrics.json mismatch in '{output_dir}' — "
            f"requested fees_pct={fees_pct!r}, but read back "
            f"fees_pct={metrics_fees_pct!r} — refusing a possibly-stale fresh replay read-back"
        )

    return SegmentMetrics(
        # WU2: total_pnl/total_pnl_pct now carry the HAIRCUT-ADJUSTED (fitness)
        # PnL — this is what makes the slippage_5x stress actually bite for
        # WFO/scenario verdicts. Raw (venue-faithful) values preserved below.
        total_pnl_pct=_safe_float_or_raise(m.get("total_pnl_pct_haircut", 0.0), field="total_pnl_pct_haircut"),
        total_pnl=_safe_float_or_raise(_total_pnl_haircut, field="total_pnl_haircut"),
        total_trades=int(m.get("total_trades", 0)),
        win_rate=float(m.get("win_rate", 0.0)),
        sharpe_ratio=float(m.get("sharpe_ratio", 0.0)),
        execution_mode=str(execution_mode),
        validation_status=str(validation_status),
        source_dir=os.path.abspath(output_dir),
        # Familia B (Optuna fitness_metric candidates) — same tolerant
        # `.get(..., 0.0)` pattern as the pre-6B fields above; 0.0 when the
        # key is absent from metrics.json (e.g. an older replay artifact).
        profit_factor=float(m.get("profit_factor", 0.0)),
        calmar_ratio=float(m.get("calmar_ratio", 0.0)),
        max_drawdown_pct=float(m.get("max_drawdown_pct", 0.0)),
        # G1 residual — disclosure-only, no fidelity gate: which exit
        # model (native_bracket vs bar_close_heuristic) produced this
        # segment's PnL. run_backtest_nautilus.py already defaults to
        # native_bracket_exits=True; this just makes it auditable downstream.
        exit_model=str(m.get("exit_model", "")),
        # WU2: raw (venue-faithful, pre-haircut) PnL preserved for audit/
        # reconciliation — never fed into fitness/decay math.
        total_pnl_raw=float(m.get("total_pnl", 0.0)),
        total_pnl_pct_raw=float(m.get("total_pnl_pct", 0.0)),
        haircut_roundtrip_bps=float(_hc.get("roundtrip_bps", 0.0)),
        **maker_metrics(m),
    )


def _fold_result(spec: FoldSpec, is_metrics: SegmentMetrics, oos_metrics: SegmentMetrics) -> FoldResult:
    """`decay_pct` stays 0.0 here: `report.py::build_report` computes the real value."""
    return FoldResult(
        fold_id=spec.fold_id,
        is_metrics=is_metrics,
        oos_metrics=oos_metrics,
        decay_pct=0.0,
        is_window=[spec.is_from, spec.is_to],
        oos_window=[spec.oos_from, spec.oos_to],
        gap_days=int(spec.gap_days),
    )


def run_folds(
    specs: list[FoldSpec],
    *,
    workers: int,
    out_root: str,
    seconds_per_day: float = 161.0,
    timeout_safety: float = 3.0,
    fixed_overhead_s: float = 600.0,
    python_exe: str = sys.executable,
    **replay_kwargs,
) -> list[FoldResult]:
    """Run every fold segment, at most `workers` at a time; return folds in order.

    Each segment is an isolated replay subprocess with its own output
    directory, so concurrency cannot change a result. With ``workers == 1``
    this is exactly the sequential `run_fold` loop. With more workers, the
    first error in (fold, IS then OOS) order is raised once the segments
    already running have finished; segments not yet started are skipped.
    """
    if workers < 1:
        raise ValueError("workers must be >= 1")
    timing = dict(
        seconds_per_day=seconds_per_day,
        timeout_safety=timeout_safety,
        fixed_overhead_s=fixed_overhead_s,
        python_exe=python_exe,
    )
    if workers == 1:
        return [run_fold(spec, out_root=out_root, **timing, **replay_kwargs) for spec in specs]

    if any(key.upper().startswith("RTB_FRESH_") for key in os.environ):
        raise WfoError("parallel WFO refuses inherited RTB_FRESH_ environment")
    from scripts.run_replays_parallel import available_memory_gib

    _, available = available_memory_gib()
    required = 3.0 * min(workers, 2 * len(specs)) + 2.0
    if available is None or not (available >= required):
        raise WfoError(f"parallel WFO: insufficient or unknown available memory (need {required:.1f} GiB)")

    stop = threading.Event()
    admission_lock = threading.Lock()
    children = set()

    def stop_admission():
        with admission_lock:
            stop.set()

    def run_one(spec: FoldSpec, label: str) -> SegmentMetrics | None:
        if stop.is_set():
            return None
        _admission_context.value = (admission_lock, stop, children)
        try:
            return run_segment(
                seg_from=getattr(spec, f"{label}_from"),
                seg_to=getattr(spec, f"{label}_to"),
                output_dir=os.path.join(out_root, f"fold_{spec.fold_id}_{label}"),
                out_root=out_root,
                fold_id=spec.fold_id,
                segment_label=label,
                verify_exit_model=True,
                **timing,
                **replay_kwargs,
            )
        except _AdmissionStopped:
            return None
        except BaseException:
            stop_admission()
            raise
        finally:
            del _admission_context.value

    segments = [(spec, label) for spec in specs for label in ("is", "oos")]
    pool = ThreadPoolExecutor(max_workers=workers)
    futures = []
    pending = set()
    try:
        while pending or (len(futures) < len(segments) and not stop.is_set()):
            while len(pending) < workers and len(futures) < len(segments) and not stop.is_set():
                spec, label = segments[len(futures)]
                future = pool.submit(run_one, spec, label)
                futures.append(future)
                pending.add(future)
            if pending:
                _, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
    except BaseException:
        with admission_lock:
            stop.set()
            active = list(children)
        for future in futures:
            future.cancel()
        for process in active:
            try:
                process.terminate()
            except OSError:
                pass
        deadline = time.monotonic() + 5.0
        for process in active:
            try:
                process.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
            except OSError:
                pass
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    for future in futures:
        error = future.exception()
        if error is not None:
            raise error
    metrics = [future.result() for future in futures]
    return [_fold_result(spec, metrics[2 * i], metrics[2 * i + 1]) for i, spec in enumerate(specs)]


def run_fold(
    spec: FoldSpec,
    *,
    strategy: str,
    capital: float,
    leverage: int,
    slippage_pct: float,
    fees_pct: float,
    symbol: str,
    data_dir: str,
    strategies_dir: str,
    out_root: str,
    seconds_per_day: float = 161.0,
    timeout_safety: float = 3.0,
    fixed_overhead_s: float = 600.0,
    python_exe: str = sys.executable,
    legacy_bar_exits: bool = False,
) -> FoldResult:
    """Corre IS y luego OOS de un fold via subprocess, arma el `FoldResult`.

    `decay_pct` se deja en 0.0 aca (placeholder) — la aritmetica real vive en
    `report.py::build_report`, que recalcula sobre `decay_metric` (single
    responsibility: la matematica pura no vive en el modulo side-effectful).
    """
    is_dir = os.path.join(out_root, f"fold_{spec.fold_id}_is")
    oos_dir = os.path.join(out_root, f"fold_{spec.fold_id}_oos")

    is_metrics = run_segment(
        seg_from=spec.is_from,
        seg_to=spec.is_to,
        strategy=strategy,
        capital=capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        fees_pct=fees_pct,
        symbol=symbol,
        data_dir=data_dir,
        strategies_dir=strategies_dir,
        output_dir=is_dir,
        out_root=out_root,
        seconds_per_day=seconds_per_day,
        timeout_safety=timeout_safety,
        fixed_overhead_s=fixed_overhead_s,
        python_exe=python_exe,
        fold_id=spec.fold_id,
        segment_label="is",
        verify_exit_model=True,
        legacy_bar_exits=legacy_bar_exits,
    )
    oos_metrics = run_segment(
        seg_from=spec.oos_from,
        seg_to=spec.oos_to,
        strategy=strategy,
        capital=capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        fees_pct=fees_pct,
        symbol=symbol,
        data_dir=data_dir,
        strategies_dir=strategies_dir,
        output_dir=oos_dir,
        out_root=out_root,
        seconds_per_day=seconds_per_day,
        timeout_safety=timeout_safety,
        fixed_overhead_s=fixed_overhead_s,
        python_exe=python_exe,
        fold_id=spec.fold_id,
        segment_label="oos",
        verify_exit_model=True,
        legacy_bar_exits=legacy_bar_exits,
    )

    return _fold_result(spec, is_metrics, oos_metrics)
