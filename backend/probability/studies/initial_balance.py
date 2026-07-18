"""Study C — Initial Balance (IB) extension (spec.md "Secondary Study Pack
(A, C, D, E)"). Wires ``features/session_structure.py`` +
``events/detector.py``'s ``detect_initial_balance_event`` +
``outcomes/labels.py``'s ``label_initial_balance_event`` into the study
registry (design.md Decision J).

Calendar-config-sensitive (spec.md "Calendar override changes windows" —
e.g. ``CalendarConfig(ib_minutes=30)``): the SAME registered
``StudyDefinition`` is mined against whatever ``calendar_config`` is passed
to ``runner.build_book()``; only the runner call site re-keys the IB
window, never this module.
"""
from __future__ import annotations

from backend.probability.events import specs_phase1
from backend.probability.studies.registry import register_study
from backend.probability.types import StudyDefinition

STUDY_ID = "C"
STUDY_VERSION = "1.0.0"

STUDY_C = StudyDefinition(
    id=STUDY_ID,
    family="C",
    version=STUDY_VERSION,
    description=(
        "D's Initial Balance (config-driven, default first 60m) high/low; "
        "P(break IB) and P(extend 0.5x/1x/1.5x/2x the IB range) stratified "
        "by break direction (spec.md 'Secondary Study Pack' — Study C)."
    ),
    required_features=("initial_balance_high_low",),
    event_spec=specs_phase1.INITIAL_BALANCE_EVENT_SPEC,
    outcome_specs=specs_phase1.INITIAL_BALANCE_OUTCOME_KEYS,
    strata=("direction",),
    min_n=50,
    lookback_policy="ib_window_same_day",
    no_lookahead_rules=(
        "IB high/low resolve only from bars strictly inside the IB window",
        "break/extension checks only consider bars with ts >= ib_end_ms",
    ),
)

register_study(STUDY_C)
