"""Study D — Gap / half-gap (spec.md "Secondary Study Pack (A, C, D, E)").
Wires ``features/session_structure.py`` + ``events/detector.py``'s
``detect_gap_event`` + ``outcomes/labels.py``'s ``label_gap_event`` into the
study registry (design.md Decision J).
"""
from __future__ import annotations

from backend.probability.events import specs_phase1
from backend.probability.studies.registry import register_study
from backend.probability.types import StudyDefinition

STUDY_ID = "D"
STUDY_VERSION = "1.0.0"

STUDY_D = StudyDefinition(
    id=STUDY_ID,
    family="D",
    version=STUDY_VERSION,
    description=(
        "Today's open vs D-1's finalized close; P(touch gap) and "
        "P(touch half-gap) stratified by opening type (GAP_UP/GAP_DOWN). "
        "NO_GAP days are honestly skipped, not fabricated (spec.md "
        "'Secondary Study Pack' — Study D)."
    ),
    required_features=("session_gap",),
    event_spec=specs_phase1.GAP_EVENT_SPEC,
    outcome_specs=specs_phase1.GAP_OUTCOME_KEYS,
    strata=(),
    min_n=50,
    lookback_policy="d_minus_1_finalized",
    no_lookahead_rules=(
        "prior_close resolves to D-1's LAST finalized 5m snapshot only",
        "touch checks only consider bars with ts >= open_ts_ms",
    ),
)

register_study(STUDY_D)
