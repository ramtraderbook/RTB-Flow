"""Study E — 14-session volatility-normality baseline (spec.md "Secondary
Study Pack (A, C, D, E)" — Study E; "Study E filters A-D cells" scenario).

Exposes ``classify_volatility_regime()`` — a reusable, study-agnostic
confirmation-filter callable (design.md Decision J spirit: any study can
import and apply it). Phase 1's OWN Study E book APPLIES it on top of
Study A's overnight-break event/outcome pipeline as an extra
``vol_regime`` stratum (documented Phase 1 simplification: the scenario
"Study E filters A-D cells" is demonstrated concretely for Study A here;
wiring the SAME already-generic ``classify_volatility_regime()`` into
Study C/D's own books is a natural follow-up, not a Batch-5 blocker, since
the classification function itself has zero A-specific assumptions).

"Current value" = D-1's whole-session average bar-range (bps) — the most
recently COMPLETED session's realized volatility, known at D's open (past-
only). "Baseline" = up to ``BASELINE_SESSIONS`` sessions strictly BEFORE
D-1 (i.e. D-2 .. D-(1+BASELINE_SESSIONS)), each measured the SAME way.
Comparing "most recent completed session" against its own multi-session
history is a well-defined, past-only regime check available exactly at
D's open (spec.md "No-Look-Ahead Feature Freeze").

Pure stdlib — MUST NEVER import ``nautilus_trader`` (design.md §3).
"""
from __future__ import annotations

from backend.probability.events import specs_phase1
from backend.probability.studies.registry import register_study
from backend.probability.types import StudyDefinition

STUDY_ID = "E"
STUDY_VERSION = "1.0.0"

BASELINE_SESSIONS = 14
MIN_PRIOR_SESSIONS = 5
ABNORMAL_Z_THRESHOLD = 1.0

REGIME_NORMAL = "normal"
REGIME_ABNORMAL = "abnormal"


def classify_volatility_regime(
    current_value: float | None, baseline_values: list[float]
) -> tuple[str | None, float | None]:
    """Z-score ``current_value`` against ``baseline_values`` (past sessions
    only); returns ``(bucket, z)``.

    ``bucket=None`` (never fabricated) when: ``current_value`` is missing,
    fewer than ``MIN_PRIOR_SESSIONS`` baseline values are available (warmup
    guard, mirrors ``flow_volatility.py``'s ``MIN_PRIOR_BARS`` convention),
    or the baseline is degenerate (zero variance).
    """
    if current_value is None or len(baseline_values) < MIN_PRIOR_SESSIONS:
        return None, None
    mean = sum(baseline_values) / len(baseline_values)
    variance = sum((v - mean) ** 2 for v in baseline_values) / len(baseline_values)
    std = variance ** 0.5
    if std == 0.0:
        return None, None
    z = (current_value - mean) / std
    bucket = REGIME_ABNORMAL if abs(z) > ABNORMAL_Z_THRESHOLD else REGIME_NORMAL
    return bucket, round(z, 4)


STUDY_E = StudyDefinition(
    id=STUDY_ID,
    family="E",
    version=STUDY_VERSION,
    description=(
        "14-session volatility-normality baseline (mean 5m bar-range bps, "
        "past-only) applied as an extra `vol_regime` confirmation stratum "
        "on top of Study A's overnight-break event/outcome pipeline "
        "(spec.md 'Study E filters A-D cells')."
    ),
    required_features=("overnight_high_low", "session_volatility_baseline"),
    event_spec=specs_phase1.OVERNIGHT_EVENT_SPEC,
    outcome_specs=specs_phase1.OVERNIGHT_OUTCOME_KEYS,
    strata=("vol_regime",),
    min_n=50,
    lookback_policy="14_session_baseline_past_only",
    no_lookahead_rules=(
        "baseline uses only sessions strictly BEFORE D-1, never D-1 or D itself",
        "features freeze strictly <= event_ts_ms",
    ),
)

register_study(STUDY_E)
