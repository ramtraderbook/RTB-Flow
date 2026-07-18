"""Deterministic Book Rebuild — same range/config/seed twice must produce a
byte-identical book.

Requirement "Deterministic Book Rebuild" (spec.md), Decision D
(`np.random.SeedSequence(seed).spawn` per study, bit-stable sorts).

RED until Batch 2 creates `backend/probability/runner.py` and Study B's
fixtures — the module does not exist yet, so this fails at import time.
"""
from __future__ import annotations

from backend.probability.runner import build_book


def test_two_rebuilds_of_the_same_range_config_seed_are_byte_identical() -> None:
    kwargs = dict(study_id="B", date_from="2026-01-01", date_to="2026-01-02", seed=1)

    book_a = build_book(**kwargs)
    book_b = build_book(**kwargs)

    assert book_a.to_dict() == book_b.to_dict()
    assert book_a.book_id == book_b.book_id
