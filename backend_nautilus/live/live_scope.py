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


def mainnet_unsupported_reason(
    loaded_or_strategies: Any, *, native_protection_enabled: bool = False,
) -> str | None:
    """Return a clear mainnet refusal for intrabar modes / FOK-IOC entries.

    The mainnet lane installs their protection behind the closed-by-default
    MAINNET_NATIVE_PROTECTION_ENABLED=true setting; false keeps every refusal.
    """
    if native_protection_enabled:
        return None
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
            "evaluation.mode=bar_close or omit evaluation. This refusal stays "
            "unless MAINNET_NATIVE_PROTECTION_ENABLED=true (the supervised "
            "testnet session has passed with these modes; the setting is one "
            "more lock and opens none of the five gates)."
        )
    if tif:
        problems.append(
            "taker LIMIT FOK/IOC entries (execution.entry_order=limit_fok/limit_ioc) "
            "are not supported on MAINNET (--real/--mainnet-exec): "
            + ", ".join(tif)
            + ". limit_fok/limit_ioc run in paper and testnet only; use "
            "execution.entry_order=market. This refusal stays unless "
            "MAINNET_NATIVE_PROTECTION_ENABLED=true (the supervised testnet "
            "session has passed with these modes; the setting is one more lock "
            "and opens none of the five gates)."
        )
    if not problems:
        return None
    return " | ".join(problems)


def intrabar_native_brackets_reason(
    loaded_or_strategies: Any, *, native_brackets: bool | None,
    lane_label: str = "TESTNET (--testnet-exec)",
    lift: str = (
        "(enabled automatically for interval/on_change on paper/testnet)"
    ),
) -> str | None:
    """One shared native-bracket requirement for intrabar evaluation/FOK-IOC."""
    if native_brackets is not False:
        return None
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
    if not (intrabar or tif):
        return None
    targets = ", ".join(intrabar + tif)
    return (
        f"real order submission on {lane_label} for intrabar evaluation or "
        "taker LIMIT FOK/IOC entries requires native bracket exits: "
        + targets
        + f". Use native brackets (--native-brackets, {lift})."
    )


def testnet_exec_unsupported_reason(
    loaded_or_strategies: Any, *, native_brackets: bool | None = None,
) -> str | None:
    """Return a clear refusal for REAL testnet order submission (--testnet-exec).

    Supervised testnet sessions accept intrabar evaluation (interval/on_change)
    and taker LIMIT FOK/IOC entries only with native brackets. The launcher
    automatically enables native brackets for these modes in paper/testnet and
    installs the data pump, the periodic mass status and the project's
    execution client; callers that spawn it (supervisor) therefore leave
    ``native_brackets`` as None. Passing ``native_brackets=False`` explicitly
    refuses these modes so no path can run them on testnet without brackets.
    Testnet market data with simulated execution (--testnet, API mode=testnet)
    remains paper-like. Mainnet has its own refusal.
    """
    return intrabar_native_brackets_reason(
        loaded_or_strategies, native_brackets=native_brackets,
        lane_label="TESTNET (--testnet-exec)",
        lift="enabled automatically for interval/on_change on paper/testnet",
    )


testnet_unsupported_reason = testnet_exec_unsupported_reason
