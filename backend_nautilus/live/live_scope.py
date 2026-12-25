"""Shared live-lane scope policy for intrabar evaluation and taker limit entries.

Kept free of nautilus_trader imports so CLI, API and the system-Python trading
supervisor can all apply the same fail-closed mainnet refusal before any node
or network work.
"""
from __future__ import annotations

from typing import Any

INTRABAR_MODES = ("interval", "on_change")
LIMIT_TIF_ORDERS = ("limit_fok", "limit_ioc")


def _strategies(values: Any) -> list[Any]:
    if values is None:
        return []
    strategies = getattr(values, "strategies", None)
    if strategies is not None:
        return list(strategies.values()) if hasattr(strategies, "values") else list(strategies)
    if isinstance(values, dict):
        return list(values.values())
    return list(values)


def uses_intrabar_evaluation(strategy: Any) -> bool:
    return getattr(getattr(strategy, "evaluation", None), "mode", "bar_close") in INTRABAR_MODES


def uses_limit_tif_entry(strategy: Any) -> bool:
    execution = getattr(strategy, "execution", None)
    entry_order = getattr(execution, "entry_order", None)
    if entry_order in LIMIT_TIF_ORDERS:
        return True
    return bool(getattr(execution, "uses_limit_tif_entry", False))


def requires_intrabar_native_brackets(loaded_or_strategies: Any) -> bool:
    """True when any strategy in the run uses interval/on_change evaluation."""
    return any(uses_intrabar_evaluation(s) for s in _strategies(loaded_or_strategies))


def mainnet_unsupported_reason(loaded_or_strategies: Any) -> str | None:
    """Return a clear mainnet refusal for intrabar modes / FOK-IOC entries.

    Mainnet keeps refusing them until the supervised testnet session passes and
    a later task installs their protection in the mainnet lane.
    """
    strategies = _strategies(loaded_or_strategies)
    intrabar = []
    for strategy in strategies:
        evaluation = getattr(strategy, "evaluation", None)
        mode = getattr(evaluation, "mode", "bar_close")
        if mode in INTRABAR_MODES:
            name = getattr(strategy, "name", "?")
            detail = f"'{name}' (evaluation.mode={mode}"
            if mode == "interval":
                detail += f", interval_seconds={getattr(evaluation, 'interval_seconds', None)}"
            detail += ")"
            intrabar.append(detail)
    tif = []
    for strategy in strategies:
        execution = getattr(strategy, "execution", None)
        order = getattr(execution, "entry_order", None)
        if uses_limit_tif_entry(strategy):
            name = getattr(strategy, "name", "?")
            detail = f"'{name}' (execution.entry_order={order or 'limit_tif'}"
            detail += ")"
            tif.append(detail)
    problems = []
    if intrabar:
        problems.append(
            "intrabar evaluation (evaluation.mode=interval/on_change) is not "
            "supported on MAINNET (--real/--mainnet-exec): "
            + ", ".join(intrabar)
            + ". interval/on_change run in paper and testnet only; use "
            "evaluation.mode=bar_close or omit evaluation. This refusal is "
            "lifted only after a supervised testnet session passes with these "
            "modes and a later task installs their protection in the mainnet lane."
        )
    if tif:
        problems.append(
            "taker LIMIT FOK/IOC entries (execution.entry_order=limit_fok/limit_ioc) "
            "are not supported on MAINNET (--real/--mainnet-exec): "
            + ", ".join(tif)
            + ". limit_fok/limit_ioc run in paper and testnet only; use "
            "execution.entry_order=market. This refusal is lifted only after a "
            "supervised testnet session passes with these modes and a later task "
            "installs their protection in the mainnet lane."
        )
    if not problems:
        return None
    return " | ".join(problems)


def testnet_exec_unsupported_reason(loaded_or_strategies: Any) -> str | None:
    """Return a clear refusal for REAL testnet order submission (--testnet-exec).

    Testnet market data with simulated execution (--testnet, API mode=testnet)
    is paper-like and accepts these modes; only real testnet submission is
    closed, lifted by a supervised testnet session that passes with them.
    """
    strategies = _strategies(loaded_or_strategies)
    intrabar = []
    for strategy in strategies:
        evaluation = getattr(strategy, "evaluation", None)
        mode = getattr(evaluation, "mode", "bar_close")
        if mode in INTRABAR_MODES:
            name = getattr(strategy, "name", "?")
            detail = f"'{name}' (evaluation.mode={mode}"
            if mode == "interval":
                detail += f", interval_seconds={getattr(evaluation, 'interval_seconds', None)}"
            detail += ")"
            intrabar.append(detail)
    tif = []
    for strategy in strategies:
        if uses_limit_tif_entry(strategy):
            execution = getattr(strategy, "execution", None)
            order = getattr(execution, "entry_order", None)
            name = getattr(strategy, "name", "?")
            tif.append(f"'{name}' (execution.entry_order={order or 'limit_tif'})")
    problems = []
    if intrabar:
        problems.append(
            "real order submission on TESTNET (--testnet-exec) is closed for "
            "intrabar evaluation (evaluation.mode=interval/on_change): "
            + ", ".join(intrabar)
            + ". This refusal is lifted by a supervised testnet session that "
            "passes with these modes; use paper. Use --testnet without "
            "--testnet-exec for simulated execution on testnet market data, or "
            "evaluation.mode=bar_close."
        )
    if tif:
        problems.append(
            "real order submission on TESTNET (--testnet-exec) is closed for "
            "taker LIMIT FOK/IOC entries "
            "(execution.entry_order=limit_fok/limit_ioc): "
            + ", ".join(tif)
            + ". This refusal is lifted by a supervised testnet session that "
            "passes with these modes; use paper. Use --testnet without "
            "--testnet-exec for simulated execution on testnet market data, or "
            "execution.entry_order=market."
        )
    if not problems:
        return None
    return " | ".join(problems)


testnet_unsupported_reason = testnet_exec_unsupported_reason
