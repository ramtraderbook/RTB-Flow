"""Validación de evidencia privada efímera del micro-run LLM."""
import json
import math


def _number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and (not isinstance(value, int) or -(2**63) <= value < 2**63)
            and math.isfinite(value))


def _trade_valid(trade):
    if not isinstance(trade, dict) or trade.get("status") == "OPEN":
        return False
    if not all(_number(trade.get(key)) for key in ("entry_time", "entry_price", "entry_fee", "exit_fee")):
        return False
    for key in ("entry_time", "exit_time", "id"):
        value = trade.get(key)
        if value is not None and (not _number(value) or not -(2**63) <= int(value) < 2**63):
            return False
    for key in ("exit_price", "pnl_gross", "pnl_net", "pnl_pct", "duration_seconds",
                "max_favorable", "max_adverse", "convergence_score", "position_size_usdt", "leverage"):
        value = trade.get(key)
        if value is not None and not _number(value):
            return False
    for key in ("strategy_name", "direction", "exit_reason", "market_mode"):
        value = trade.get(key)
        if value is not None:
            if not isinstance(value, str):
                return False
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                return False
    return True


def extract_evidence(row: dict | None, run_id: str, strategy_name: str) -> dict:
    if not isinstance(row, dict) or row.get("run_id") != run_id or row.get("strategy_name") != strategy_name:
        return {}
    try:
        payload = row.get("fitness_json")
        payload = json.loads(payload) if isinstance(payload, str) else payload
        evidence = payload.get("_llm_evidence_v1")
        if not isinstance(evidence, dict) or evidence.get("run_id") != run_id or evidence.get("strategy_name") != strategy_name:
            return {}
        result = {}
        trades = evidence.get("trades")
        if isinstance(trades, list) and all(_trade_valid(trade) for trade in trades):
            result["trades"] = trades
        breakdown = evidence.get("by_exit_reason")
        if isinstance(breakdown, dict):
            result["by_exit_reason"] = breakdown
        return result
    except (ValueError, TypeError, AttributeError, OverflowError):
        return {}
