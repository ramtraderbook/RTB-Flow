"""Inventory coverage against an empirical full-plan registry snapshot."""
import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "data_indicator_contract"
CONSUMERS = ("trading_ui_components", "trading_ui_signals", "ai_snapshot",
             "legacy_signal_engine", "rest_endpoints")
CLASSES = {"renamed", "missing", "derived-by-consumer", "event-dependent",
           "not-a-registry-key", "consumer-dead"}


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def expanded(inventory, section):
    result = set()
    for item in inventory[section]:
        key = item["key"]
        if "{tf}" in key:
            result.update(key.replace("{tf}", tf) for tf in item.get("timeframes", inventory["timeframes"]))
        else:
            result.add(key)
    return result


def gaps_by_consumer():
    result = {consumer: {} for consumer in CONSUMERS}
    for path in sorted(FIXTURES.glob("known_gaps*.json")):
        entries = json.loads(path.read_text(encoding="utf-8"))
        suffix = path.stem.removeprefix("known_gaps")
        if suffix:
            consumer = suffix.removeprefix("_")
            assert consumer in result, f"unknown gap consumer: {path}"
            for key, entry in entries.items():
                assert key not in result[consumer], (consumer, key)
                result[consumer][key] = entry
        else:
            for key, entry in entries.items():
                assert entry.get("consumers"), key
                for consumer in entry["consumers"]:
                    assert consumer in result and key not in result[consumer], (consumer, key)
                    result[consumer][key] = entry
    return result


@pytest.mark.parametrize("consumer", CONSUMERS)
def test_consumed_keys_are_observed_or_documented(consumer):
    inventory = load(consumer)
    consumed = expanded(inventory, "keys") - expanded(inventory, "depth_keys")
    missing = consumed - load("nautilus_keys").keys() - gaps_by_consumer()[consumer].keys()
    assert not missing, f"{consumer}: {len(missing)} undocumented keys: {sorted(missing)}"


def test_known_gaps_are_absent_and_described():
    observed = load("nautilus_keys").keys()
    for consumer, gaps in gaps_by_consumer().items():
        consumed = expanded(load(consumer), "keys") - expanded(load(consumer), "depth_keys")
        for key, entry in gaps.items():
            assert key in consumed, (consumer, key, "not consumed")
            assert key not in observed, (consumer, key, "stale gap")
            assert entry.get("reason") and entry.get("legacy_source"), (consumer, key)
            assert entry["class"] in CLASSES, (consumer, key)
            assert entry["class"] != "missing", (consumer, key, "legacy-produced key missing in Nautilus")
