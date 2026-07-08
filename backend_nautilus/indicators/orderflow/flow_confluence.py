"""Flow Confluence Score — composite read-only aggregation of published flow indicators.

Pure function that reads already-published GENERAL + ORDERFLOW registry keys and
produces a per-cycle 0-5 count per side plus a directional label. It is a
convenience/context primitive: it does NOT consume raw trades, does NOT retain
state across cycles, and does NOT read wall-clock time — sim-time deterministic
by construction (no `time.time()`/`datetime.now()` anywhere in this module).

Duplicated BYTE-IDENTICAL in `backend/indicators/orderflow/flow_confluence.py`
(mirrors the `divergence_confluence()` precedent in `cvd.py`). Do NOT paraphrase
or diverge either copy — `test_flow_confluence_parity.py` enforces equality.
"""
from __future__ import annotations

# Signal threshold: a side needs at least this many points (out of 5) AND to
# strictly exceed the other side to produce a directional LONG/SHORT signal.
FLOW_CONFLUENCE_THRESHOLD = 3

# Uniform per-component weight today. Kept as an explicit constant (not a
# hardcoded literal) so per-component weights can become non-uniform later
# without an API break.
FLOW_CONFLUENCE_WEIGHT = 1


def flow_confluence_score(get) -> tuple[int, int, str]:
    """Compute the flow confluence score from a single-arg registry getter.

    Args:
        get: callable `get(key: str) -> Any`, reading the current-cycle
            registry snapshot (flat Nautilus `RegistryAdapter.get(key)`, or a
            bound `lambda k: registry.get(module, k)` closure in legacy).

    Returns:
        (long, short, signal) — `long`/`short` are always `int` in `0..5`
        (NEVER `None`, a missing/None input simply contributes 0 points), and
        `signal` is one of `"LONG"`, `"SHORT"`, `"NEUTRAL"`.

    Pure: no side effects, no state, no wall-clock reads. Missing/None/
    unrecognized input values fail every `==` comparison below and therefore
    contribute 0 points, which is what makes the "all inputs None" case fall
    out naturally as `(0, 0, "NEUTRAL")` with no special-casing.
    """
    long = short = 0

    # Component 1 — CVD direction agreement: BOTH 1h AND 4h must agree.
    cvd_1h = get("cvd_direction_1h")
    cvd_4h = get("cvd_direction_4h")
    if cvd_1h == "RISING" and cvd_4h == "RISING":
        long += FLOW_CONFLUENCE_WEIGHT
    if cvd_1h == "FALLING" and cvd_4h == "FALLING":
        short += FLOW_CONFLUENCE_WEIGHT

    # Component 2 — delta dominance (15m).
    delta_dominance = get("delta_dominance_15m")
    if delta_dominance == "BUYERS":
        long += FLOW_CONFLUENCE_WEIGHT
    elif delta_dominance == "SELLERS":
        short += FLOW_CONFLUENCE_WEIGHT

    # Component 3 — value area state (4h).
    value_area_state = get("value_area_state_4h")
    if value_area_state == "ABOVE_VA":
        long += FLOW_CONFLUENCE_WEIGHT
    elif value_area_state == "BELOW_VA":
        short += FLOW_CONFLUENCE_WEIGHT

    # Component 4 — VWAP session position (global, no TF suffix).
    vwap_position = get("vwap_session_position")
    if vwap_position == "ABOVE":
        long += FLOW_CONFLUENCE_WEIGHT
    elif vwap_position == "BELOW":
        short += FLOW_CONFLUENCE_WEIGHT

    # Component 5 — activity confirms the prevailing side (no intrinsic
    # direction of its own): absorption_active_15m, falling back to
    # volume_15m_unusual when absorption is unavailable (None). When truthy,
    # add +1 to whichever side of components 1-4 has strictly more points. A
    # tie (including 0-0) is a no-op — component 5 never breaks a tie.
    confirm = get("absorption_active_15m")
    if confirm is None:
        confirm = get("volume_15m_unusual")
    if confirm:
        if long > short:
            long += FLOW_CONFLUENCE_WEIGHT
        elif short > long:
            short += FLOW_CONFLUENCE_WEIGHT
        # tie: add nothing to either side

    # Signal thresholding: a side must reach FLOW_CONFLUENCE_THRESHOLD AND
    # strictly exceed the other side. Both sides >= threshold (tie) → NEUTRAL.
    if long >= FLOW_CONFLUENCE_THRESHOLD and long > short:
        signal = "LONG"
    elif short >= FLOW_CONFLUENCE_THRESHOLD and short > long:
        signal = "SHORT"
    else:
        signal = "NEUTRAL"

    return long, short, signal
