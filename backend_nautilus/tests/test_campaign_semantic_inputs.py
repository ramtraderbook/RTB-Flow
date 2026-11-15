import hashlib
import json

import pytest

from backend_nautilus.campaign import library
from backend_nautilus.campaign.authoring import StrategyBrief, load_acceptance_examples
from backend_nautilus.campaign.errors import (
    AcceptanceExamplesContentMismatch,
    AcceptanceExamplesInvalid,
    CampaignNotFound,
    WindowOverlapsReservedOos,
)
from backend_nautilus.campaign.intake import create
from backend_nautilus.campaign.semantic_inputs import (
    ReplayDayWindow,
    SemanticInputs,
    load_semantic_inputs,
)
from backend_nautilus.campaign.store import CampaignStore


YAML = b"name: semantic-days\n"
SHA = hashlib.sha256(YAML).hexdigest()


def snapshot(store, db):
    return (
        dict(store.get_campaign_full("campaign")),
        dict(store.get_candidate_full("candidate")),
        store.get_oos_status("campaign"),
        [dict(row) for row in store.list_transitions("candidate")],
        [dict(row) for row in store.list_gate_results("candidate")],
        store.list_strategies(),
        library.list_strategy_configs(store),
        tuple(p.read_bytes() if p.exists() else None for p in
              (db, db.with_name(db.name + "-wal"))),
    )


@pytest.fixture
def store(tmp_path, capsys):
    db = tmp_path / "campaign.db"
    brief = StrategyBrief(
        symbol="BTCUSDT", timeframe="5m", directions="both",
        reference_capital=1000, sizing={}, execution={}, parameters={},
        is_from="2023-01-01", is_to="2024-03-31",
        oos_from="2024-04-10", oos_to="2024-04-20", logic="fixture",
    )
    with CampaignStore(str(db)) as opened:
        opened.ensure_schema()
        version = library.import_strategy_version(opened, "strategy", YAML, SHA)
        config = library.register_strategy_config(opened, version, brief)
    create(str(db), config, "campaign", "candidate", 0)
    with CampaignStore(str(db)) as opened:
        before = snapshot(opened, db)
        yield opened
        assert snapshot(opened, db) == before
        captured = capsys.readouterr()
        assert captured.out == captured.err == ""


def document(start, end):
    return {
        "schema_version": 1,
        "meta": {"strategy_yaml_sha256": SHA, "generated_at": "2024-01-01T00:00:00Z"},
        "examples": [{
            "example_id": "authored", "description": "Explicit no-signal example",
            "window": {"from": start, "to": end},
            "expectation": "no_signal", "count_min": 0, "count_max": 0,
        }],
    }


def load(store, payload, *, campaign_id="campaign", expected_hash=SHA):
    calls = []

    def read(path):
        calls.append(path)
        return json.dumps(payload).encode()

    try:
        return load_semantic_inputs(
            store, campaign_id=campaign_id, path="examples.json",
            expected_yaml_sha256=expected_hash, read_bytes=read,
        )
    finally:
        assert calls == ["examples.json"]


@pytest.mark.parametrize("start,end,last", [
    ("2024-01-10", "2024-01-11", "2024-01-10"),
    ("2024-01-31", "2024-02-01", "2024-01-31"),
    ("2023-04-30", "2023-05-01", "2023-04-30"),
    ("2024-02-29", "2024-03-01", "2024-02-29"),
    ("2023-02-28", "2023-03-01", "2023-02-28"),
    ("2023-12-31", "2024-01-01", "2023-12-31"),
    ("2023-01-01", "2024-04-01", "2024-03-31"),
])
def test_exact_whole_days_preserve_authored_examples(store, start, end, last):
    payload = document(start + "T00:00:00Z", end + "T00:00:00Z")
    expected = load_acceptance_examples(
        "examples.json", expected_yaml_sha256=SHA,
        read_bytes=lambda _: json.dumps(payload).encode(),
    )
    assert load(store, payload) == SemanticInputs(
        expected, (ReplayDayWindow("authored", start, last),)
    )
    assert payload["examples"][0]["window"]["to"] == end + "T00:00:00Z"


@pytest.mark.parametrize("start,end", [
    ("2024-01-01T01:00:00Z", "2024-01-02T00:00:00Z"),
    ("2024-01-01T00:00:00Z", "2024-01-01T23:59:59Z"),
    ("2024-01-01T00:00:00", "2024-01-02T00:00:00Z"),
    ("2024-01-01T00:00:00Z", "2024-01-02T00:00:00"),
    ("0000-01-01T00:00:00Z", "0000-01-02T00:00:00Z"),
    ("٢٠٢٤-٠١-٠١T00:00:00Z", "٢٠٢٤-٠١-٠٢T00:00:00Z"),
])
def test_non_cli_day_windows_are_refused_without_changing_legacy_loader(store, start, end):
    payload = document(start, end)
    original = load_acceptance_examples(
        "examples.json", expected_yaml_sha256=SHA,
        read_bytes=lambda _: json.dumps(payload).encode(),
    )
    assert original.examples[0].window_from == start
    assert original.examples[0].window_to == end
    with pytest.raises(AcceptanceExamplesInvalid) as error:
        load(store, payload)
    assert str(error.value) == (
        "'examples.json': example 'authored' requires ASCII UTC-midnight "
        "[from, to) bounds with years 0001..9999; intraday windows are unsupported"
    )


@pytest.mark.parametrize("start,end", [
    ("2022-12-31", "2023-01-02"),
    ("2024-03-31", "2024-04-02"),
    ("2024-04-09", "2024-04-12"),
    ("2024-04-21", "2024-04-22"),
])
def test_whole_days_outside_is_are_refused_without_revealing_oos(store, start, end):
    with pytest.raises(WindowOverlapsReservedOos) as error:
        load(store, document(start + "T00:00:00Z", end + "T00:00:00Z"))
    assert "2024-04-10" not in str(error.value)
    assert "2024-04-20" not in str(error.value)


def test_all_examples_use_the_persisted_guard_with_inclusive_dates(store, monkeypatch):
    payload = document("2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")
    second = document("2024-02-28T00:00:00Z", "2024-03-01T00:00:00Z")["examples"][0]
    second["example_id"] = "second"
    payload["examples"].append(second)
    calls = []
    original = store.assert_window_is_in_sample

    def guard(**kwargs):
        calls.append(kwargs)
        original(**kwargs)

    monkeypatch.setattr(store, "assert_window_is_in_sample", guard)
    plan = load(store, payload)
    assert plan.day_windows == (
        ReplayDayWindow("authored", "2024-01-01", "2024-01-01"),
        ReplayDayWindow("second", "2024-02-28", "2024-02-29"),
    )
    assert calls == [
        dict(campaign_id="campaign", window_from="2024-01-01", window_to="2024-01-01"),
        dict(campaign_id="campaign", window_from="2024-02-28", window_to="2024-02-29"),
    ]
    second["window"]["to"] = "2024-04-02T00:00:00Z"
    with pytest.raises(WindowOverlapsReservedOos):
        load(store, payload)
    assert len(calls) == 4


def test_yaml_binding_and_unknown_campaign_refuse_without_mutations(store):
    payload = document("2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")
    with pytest.raises(AcceptanceExamplesContentMismatch):
        load(store, payload, expected_hash="0" * 64)
    with pytest.raises(CampaignNotFound):
        load(store, payload, campaign_id="missing")


def test_original_loader_object_is_retained(store, monkeypatch):
    from backend_nautilus.campaign import semantic_inputs

    original = semantic_inputs.load_acceptance_examples
    seen = []

    def tracked(*args, **kwargs):
        authored = original(*args, **kwargs)
        seen.append(authored)
        return authored

    monkeypatch.setattr(semantic_inputs, "load_acceptance_examples", tracked)
    plan = load(store, document(
        "2024-01-01T00:00:00Z", "2024-01-04T00:00:00Z",
    ))
    assert len(seen) == 1
    assert plan.examples_file is seen[0]


def test_shared_conversion_preserves_loaded_plan_contract(store):
    plan = load(store, document("2024-02-28T00:00:00Z", "2024-03-02T00:00:00Z"))
    assert plan.day_windows == (ReplayDayWindow("authored", "2024-02-28", "2024-03-01"),)
    assert plan.examples_file.strategy_yaml_sha256 == SHA
    assert plan.examples_file.examples[0].window_to == "2024-03-02T00:00:00Z"
    assert plan.examples_file.examples[0].count_max == 0
