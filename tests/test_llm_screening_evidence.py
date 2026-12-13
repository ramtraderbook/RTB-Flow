import json

import pytest

from backend.generator.llm_screening_evidence import extract_evidence


@pytest.mark.parametrize("change", ["row_run", "row_name", "envelope_run", "envelope_name", "corrupt"])
def test_rejects_unbound_or_corrupt_evidence(change):
    evidence = {"run_id": "r__iter1", "strategy_name": "s", "trades": [], "by_exit_reason": {}}
    row = {"run_id": "r__iter1", "strategy_name": "s"}
    if change == "row_run": row["run_id"] = "other"
    if change == "row_name": row["strategy_name"] = "other"
    if change == "envelope_run": evidence["run_id"] = "other"
    if change == "envelope_name": evidence["strategy_name"] = "other"
    row["fitness_json"] = "{" if change == "corrupt" else json.dumps({"_llm_evidence_v1": evidence})
    assert extract_evidence(row, "r__iter1", "s") == {}


@pytest.mark.parametrize("patch", [
    {"entry_time": None}, {"entry_time": "bad"}, {"entry_time": 10**30},
    {"entry_price": None}, {"entry_price": float('nan')},
    {"exit_time": "bad"}, {"id": []}, {"pnl_net": {}},
    {"direction": []}, {"entry_fee": None}, {"status": "OPEN"},
    *[{key: "bad\ud800json"} for key in ("strategy_name", "direction", "exit_reason", "market_mode")],
])
def test_invalid_trade_does_not_discard_breakdown(patch):
    trade = {"entry_time": 1234, "entry_price": 50000.0, "entry_fee": 0.0, "exit_fee": 1.0}
    trade.update(patch)
    evidence = {"run_id": "r", "strategy_name": "s", "trades": [trade], "by_exit_reason": {"stop_loss": {"count": 1}}}
    row = {"run_id": "r", "strategy_name": "s", "fitness_json": json.dumps({"_llm_evidence_v1": evidence})}
    assert extract_evidence(row, "r", "s") == {"by_exit_reason": evidence["by_exit_reason"]}


def test_valid_unicode_trade_is_preserved():
    trade = {"entry_time": 1234, "entry_price": 50000.0, "entry_fee": 0.0, "exit_fee": 1.0,
             "strategy_name": "estrategia ñ", "direction": "LONG", "exit_reason": "salida ✓", "market_mode": "rango"}
    evidence = {"run_id": "r", "strategy_name": "s", "trades": [trade]}
    row = {"run_id": "r", "strategy_name": "s", "fitness_json": json.dumps({"_llm_evidence_v1": evidence})}
    assert extract_evidence(row, "r", "s") == {"trades": [trade]}


def test_missing_envelope_compatible():
    assert extract_evidence({"run_id": "r", "strategy_name": "s", "fitness_json": "{}"}, "r", "s") == {}
