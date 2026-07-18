"""Study A — Overnight range (ONH/ONL) (spec.md "Secondary Study Pack (A,
C, D, E)"). Wires ``features/session_structure.py`` +
``events/detector.py``'s ``detect_overnight_event`` +
``outcomes/labels.py``'s ``label_overnight_event`` into the study registry
(design.md Decision J).
"""
from __future__ import annotations

from backend.probability.events import specs_phase1
from backend.probability.studies.registry import register_study
from backend.probability.types import StudyDefinition

STUDY_ID = "A"
STUDY_VERSION = "1.0.0"

STUDY_A = StudyDefinition(
    id=STUDY_ID,
    family="A",
    version=STUDY_VERSION,
    description=(
        "Open vs D-1's overnight-window (config-driven, default last 8h) "
        "high/low (ABOVE_ONH / BELOW_ONL / INSIDE_ON_RANGE); P(break >=1 "
        "ON extreme), P(break only one), P(break both), and the "
        "directional failed-break-then-touch-opposite-extreme pair "
        "(spec.md 'Secondary Study Pack' — Study A)."
    ),
    required_features=("overnight_high_low",),
    event_spec=specs_phase1.OVERNIGHT_EVENT_SPEC,
    outcome_specs=specs_phase1.OVERNIGHT_OUTCOME_KEYS,
    strata=(),
    min_n=50,
    lookback_policy="overnight_window_d_minus_1",
    no_lookahead_rules=(
        "ONH/ONL resolve only from D-1's overnight-window snapshots",
        "features freeze strictly <= event_ts_ms",
    ),
)

register_study(STUDY_A)
