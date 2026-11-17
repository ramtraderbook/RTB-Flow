import pytest
from pydantic import ValidationError
from backend.generator.llm_designer.hypothesis import HypothesisCard, fingerprint_card, card_sha256


def card(**changes):
    data = dict(thesis_id='a', title='test', mechanism='Volume 10 rises', market_condition='active', expected_behavior='up', falsification_condition='falls', direction='LONG', horizon='scalping', archetype='momentum_continuation', indicator_requirements=['delta'], novelty_rationale='new', risks=[], provenance={})
    data.update(changes)
    return HypothesisCard(**data)


def test_strict_and_hashes():
    a = card()
    b = card(title='other', mechanism=' volume 20  rises ')
    assert fingerprint_card(a) == fingerprint_card(b)
    assert card_sha256(a) != card_sha256(b)
    with pytest.raises(ValidationError):
        card(extra=1)
    with pytest.raises(ValidationError):
        card(thesis_id=1)


def test_fingerprint_maps_indicators_to_catalog_families():
    catalog = {'delta': {'family': 'flow'}, 'cvd': {'family': 'flow'}}
    a, b = card(), card(indicator_requirements=['cvd'])
    assert fingerprint_card(a, catalog) == fingerprint_card(b, catalog)
    assert fingerprint_card(a) != fingerprint_card(b)
