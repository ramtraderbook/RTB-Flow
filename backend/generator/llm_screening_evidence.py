"""Validación de evidencia privada efímera del micro-run LLM."""
import json
import math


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
        if isinstance(trades, list) and all(
            isinstance(trade, dict) and trade.get("status") != "OPEN" and all(
                isinstance(trade.get(key), (int, float)) and not isinstance(trade[key], bool)
                and math.isfinite(trade[key]) for key in ("entry_fee", "exit_fee")
            ) for trade in trades
        ):
            result["trades"] = trades
        breakdown = evidence.get("by_exit_reason")
        if isinstance(breakdown, dict):
            result["by_exit_reason"] = breakdown
        return result
    except (ValueError, TypeError, AttributeError, OverflowError):
        return {}
