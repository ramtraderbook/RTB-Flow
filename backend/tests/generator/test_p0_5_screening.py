from __future__ import annotations

from copy import deepcopy

from backend.generator.screening_priority import (
    build_screening_evidence,
    canonical_yaml_sha256,
    diversity_fingerprint,
    rank_screening_candidates,
)
from backend.generator.llm_designer.iterator import _summarize_metrics_for_feedback


def _candidate(strategy_id: int, signals: int, coverage: int, family: str) -> dict:
    return {
        "strategy_id": strategy_id,
        "yaml_sha256": f"{strategy_id:064x}",
        "diversity_key": family,
        "screening_evidence": build_screening_evidence(
            {
                "result_class": "SCREENING",
                "eval_clean": True,
                "coverage_observed": coverage,
                "coverage_expected": 100,
                "total_trades": signals,
            },
            semantic_valid=True,
            indicators_supported=True,
        ),
        "profit_factor": 99.0,
        "win_rate": 99.0,
        "net_profit": 1_000_000.0,
    }


def test_financial_fields_cannot_change_shortlist_membership_or_order():
    candidates = [_candidate(1, 8, 100, "a"), _candidate(2, 5, 90, "b")]
    mutated = deepcopy(candidates)
    mutated[0].update(profit_factor=0.0, win_rate=0.0, net_profit=-999_999.0)
    mutated[1].update(profit_factor=999.0, win_rate=100.0, net_profit=999_999.0)

    original = rank_screening_candidates(candidates)
    changed = rank_screening_candidates(mutated)

    assert [item.strategy_id for item in original] == [1, 2]
    assert [item.strategy_id for item in changed] == [1, 2]
    assert [item.priority_key for item in original] == [item.priority_key for item in changed]


def test_diversity_round_precedes_repeated_family_and_ties_are_stable():
    candidates = [
        _candidate(30, 10, 100, "same"),
        _candidate(20, 9, 100, "same"),
        _candidate(10, 9, 100, "different"),
    ]

    ranked = rank_screening_candidates(candidates)

    assert [item.strategy_id for item in ranked] == [30, 10, 20]
    assert [item.rank for item in ranked] == [1, 2, 3]


def test_unclean_or_signal_free_screening_is_ineligible():
    clean = _candidate(1, 1, 100, "a")
    unclean = _candidate(2, 5, 100, "b")
    unclean["screening_evidence"]["eval_clean"] = False
    silent = _candidate(3, 0, 100, "c")

    ranked = rank_screening_candidates([unclean, silent, clean])

    assert [item.strategy_id for item in ranked] == [1]


def test_yaml_identity_is_format_stable_but_diversity_tracks_hypothesis():
    yaml_a = "name: alpha\ndirection: LONG\nentry:\n  all:\n    - indicator: cvd\n"
    yaml_b = "direction: LONG\nentry: {all: [{indicator: cvd}]}\nname: alpha\n"
    yaml_c = "name: beta\ndirection: SHORT\nentry: {all: [{indicator: imbalance}]}\n"

    assert canonical_yaml_sha256(yaml_a) == canonical_yaml_sha256(yaml_b)
    assert diversity_fingerprint(yaml_a) != diversity_fingerprint(yaml_c)


def test_screening_feedback_excludes_financial_metrics():
    summary = _summarize_metrics_for_feedback(
        {
            "screening_evidence": {
                "eval_clean": True,
                "coverage_ppm": 1_000_000,
                "entry_signal_count": 7,
                "eligible": True,
            },
            "profit_factor": 99.0,
            "win_rate": 88.0,
            "total_pnl": 12345.0,
        }
    )

    assert summary == {
        "eval_clean": True,
        "coverage_ppm": 1_000_000,
        "entry_signal_count": 7,
        "eligible": True,
    }
