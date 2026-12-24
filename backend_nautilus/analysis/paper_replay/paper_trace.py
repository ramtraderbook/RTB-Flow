"""Run the paper lane in-process with the shared read-only trace observer."""
from __future__ import annotations

import logging
import os
import sys
from typing import Any

_LOGGER = logging.getLogger("analysis.paper_replay.paper_trace")

_FORBIDDEN = ("--testnet", "--testnet-exec", "--real", "--mainnet-exec")


def assert_paper_only_argv(argv: list[str]) -> None:
    """Reject testnet/mainnet flags and their long-option abbreviations."""
    for token in argv:
        if not isinstance(token, str) or not token.startswith("--") or token == "--":
            continue
        name = token.split("=", 1)[0]
        for bad in _FORBIDDEN:
            if name == bad or (len(name) >= 3 and bad.startswith(name)):
                raise ValueError(
                    f"paper-only: refusing {token!r} (matches {bad}); run-paper refuses "
                    "testnet/mainnet flags and abbreviations before importing the launcher"
                )


def build_paper_argv(args: Any) -> list[str]:
    """Build the paper-lane launcher argv from already validated options."""
    argv: list[str] = []
    if getattr(args, "strategy", None):
        argv.extend(["--strategy", str(args.strategy)])
    if getattr(args, "strategies_dir", None):
        argv.extend(["--strategies-dir", str(args.strategies_dir)])
    if getattr(args, "data_dir", None):
        argv.extend(["--data-dir", str(args.data_dir)])
    if getattr(args, "state_file", None):
        argv.extend(["--state-file", str(args.state_file)])
    if getattr(args, "session_id", None):
        argv.extend(["--session-id", str(args.session_id)])
    if getattr(args, "capital", None) is not None:
        argv.extend(["--capital", str(args.capital)])
    if getattr(args, "leverage", None) is not None:
        argv.extend(["--leverage", str(args.leverage)])
    if getattr(args, "fees_pct", None) is not None:
        argv.extend(["--fees-pct", str(args.fees_pct)])
    if getattr(args, "maker_fees_pct", None) is not None:
        argv.extend(["--maker-fees-pct", str(args.maker_fees_pct)])
    if getattr(args, "heartbeat", None) is not None:
        argv.extend(["--heartbeat", str(args.heartbeat)])
    if getattr(args, "l2_depth_levels", None) is not None:
        argv.extend(["--l2-depth-levels", str(args.l2_depth_levels)])
    for attr, flag in (
        ("allow_latency_unvalidated", "--allow-latency-unvalidated"),
        ("allow_robustness_unvalidated", "--allow-robustness-unvalidated"),
        ("allow_screening_depth_live", "--allow-screening-depth-live"),
        ("native_brackets", "--native-brackets"),
        ("verbose", "--verbose"),
    ):
        if getattr(args, attr, False):
            argv.append(flag)
    argv.extend(["--execution-mode", "nautilus_trade_fill"])
    return argv


def run_traced_paper(
    paper_argv: list[str],
    trace_path: str,
    *,
    l2_depth_levels: int | None = None,
    clock_ms=None,
) -> int:
    """Run `scripts/run_live_nautilus.py` in-process (paper lane only)."""
    # Refuse unsafe lanes BEFORE importing the live launcher (and its network stack).
    assert_paper_only_argv(paper_argv)
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(
                ctypes.windll.kernel32.GetCurrentProcess(), 0x4000,  # BELOW_NORMAL
            )
        except Exception:
            pass

    from .observer import SessionObserver, TraceWriter, install_observer

    writer = TraceWriter(trace_path)
    observer = SessionObserver(
        writer, side="paper", clock_ms=clock_ms, l2_depth_levels=l2_depth_levels,
    )
    handle = None
    old_argv = list(sys.argv)
    code = 0
    try:
        from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
        from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
        try:
            handle = install_observer(
                YAMLSignalStrategy, writer=writer, side="paper",
                observer=observer, evaluator_cls=TriggerEvaluator,
            )
        except Exception as exc:
            _LOGGER.warning("run-paper observer install failed (ignored): %s", exc)
        import scripts.run_live_nautilus as live

        sys.argv = ["scripts/run_live_nautilus.py", *paper_argv]
        try:
            live.main()
        except SystemExit as exc:
            if isinstance(exc.code, int):
                code = exc.code
            elif exc.code is None:
                code = 0
            else:
                code = 1
    finally:
        sys.argv = old_argv
        if handle is not None:
            try:
                handle.uninstall()
            except Exception as exc:
                _LOGGER.warning("run-paper observer uninstall failed (ignored): %s", exc)
        writer.close()
    return code


def forced_entry_schedule(paper: Any) -> list[dict[str, Any]]:
    """Paper entries as given: unique (decision time, side) entries sorted."""
    groups: dict[tuple[int, str], list[Any]] = {}
    for leg in getattr(paper, "trades", ()) or ():
        key = (int(leg.entry_intended_time_ms), str(leg.side))
        groups.setdefault(key, []).append(leg)
    schedule = []
    for idx, key in enumerate(sorted(groups.keys())):
        legs = groups[key]
        price = None
        for leg in legs:
            if leg.decision_price is not None:
                price = leg.decision_price
                break
        if price is None:
            for leg in legs:
                if leg.entry_price is not None:
                    price = leg.entry_price
                    break
        schedule.append({
            "index": idx,
            "time_ms": int(key[0]),
            "side": str(key[1]),
            "decision_price": float(price) if price is not None else None,
        })
    return schedule
