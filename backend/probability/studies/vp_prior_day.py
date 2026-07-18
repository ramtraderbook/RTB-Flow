"""Study B — Prior-Day Value Area (spec.md "Study B — Prior-Day Value Area
(Primary)"). The PRIMARY vertical slice: wires
``features/volume_profile.py`` + ``features/flow_volatility.py`` +
``events/detector.py`` + ``outcomes/labels.py`` into the study registry
(design.md Decision J).

``StudyDefinition.id`` is ``"B"`` (matches spec.md's requirement title and
the `runner.build_book(study_id="B", ...)` call convention exercised by
``test_probability_determinism.py``).
"""
from __future__ import annotations

from backend.probability.events import specs_phase1
from backend.probability.studies.registry import register_study
from backend.probability.types import StudyDefinition

STUDY_ID = "B"
STUDY_VERSION = "1.0.0"

STUDY_B = StudyDefinition(
    id=STUDY_ID,
    family="B",
    version=STUDY_VERSION,
    description=(
        "Opening context vs D-1's finalized prior-day Value Area "
        "(INSIDE_PRIOR_VA / ABOVE_PRIOR_VAH / BELOW_PRIOR_VAL / "
        "INSIDE_PRIOR_RANGE); P(break one extreme), P(break both), "
        "P(VA walk end-to-end), optional volume_z confirmation stratum "
        "(spec.md 'Study B — Prior-Day Value Area')."
    ),
    required_features=("prior_day_vp", "volume_z", "delta_z"),
    event_spec=specs_phase1.VP_PRIOR_DAY_EVENT_SPEC,
    outcome_specs=specs_phase1.VP_PRIOR_DAY_OUTCOME_KEYS,
    strata=("volume_z_bucket",),
    min_n=50,
    lookback_policy="d_minus_1_finalized",
    no_lookahead_rules=(
        "prior-day VP resolves to D-1's LAST finalized 5m snapshot only",
        "features freeze strictly <= event_ts_ms",
    ),
)

register_study(STUDY_B)
