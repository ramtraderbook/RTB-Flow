"""Probability Book schema — dataclasses matching Requirement "Probability
Book Schema" (spec.md) verbatim, plus the `StudyDefinition` registry entry
(design.md Decision J).

Pure stdlib + `stats.descriptives.Descriptives` — this module MUST NEVER
import `nautilus_trader`, directly or transitively (design.md §3; it is on
the presenter path read by `book_store.py`/`research_routes.py`).

`to_dict()`/`from_dict()` are hand-written (not `dataclasses.asdict`) so
`ProbabilityBook.from_dict` can reconstruct the correct nested dataclass
types from a loaded JSON book — needed for round-trip fidelity in
`book_store.py` and for `test_probability_book_store.py`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from backend.probability.session_va_book import SessionVAStats
    from backend.probability.session_states_book import SessionStatesStats
    from backend.probability.session_null_book import SessionNullStats

from backend.probability.stats.descriptives import Descriptives

CELL_STATUS_OK = "OK"
CELL_STATUS_INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
CELL_STATUS_DEGRADED = "DEGRADED"
_VALID_CELL_STATUSES = frozenset(
    {CELL_STATUS_OK, CELL_STATUS_INSUFFICIENT_DATA, CELL_STATUS_DEGRADED}
)


def _descriptives_to_dict(d: Descriptives | None) -> dict[str, float] | None:
    if d is None:
        return None
    return {"mean": d.mean, "std": d.std, "p50": d.p50, "p90": d.p90}


def _descriptives_from_dict(data: dict[str, Any] | None) -> Descriptives | None:
    if data is None:
        return None
    return Descriptives(mean=data["mean"], std=data["std"], p50=data["p50"], p90=data["p90"])


@dataclass(frozen=True)
class OutcomeStats:
    """Cell-level `outcomes{p_hat, ci_low, ci_high, method, n_success}`
    (spec.md). Mirrors `stats.proportion.WilsonResult` minus the redundant
    `n` (already carried by `Cell.n`). All fields are `None` for a cell under
    `min_n` — see `insufficient()` — NEVER a fabricated 0.0/placeholder
    (spec.md "Below-threshold cell never shows false precision")."""

    p_hat: float | None
    ci_low: float | None
    ci_high: float | None
    method: str | None
    n_success: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "p_hat": self.p_hat,
            "ci_low": self.ci_low,
            "ci_high": self.ci_high,
            "method": self.method,
            "n_success": self.n_success,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OutcomeStats":
        return cls(
            p_hat=data.get("p_hat"),
            ci_low=data.get("ci_low"),
            ci_high=data.get("ci_high"),
            method=data.get("method"),
            n_success=data.get("n_success"),
        )

    @classmethod
    def insufficient(cls) -> "OutcomeStats":
        """Honest empty outcome for a cell below `min_n`."""
        return cls(p_hat=None, ci_low=None, ci_high=None, method=None, n_success=None)


@dataclass(frozen=True)
class CellDescriptives:
    """`descriptives{mfe_bps, mae_bps, time_to_touch_min}` — each a
    `Descriptives` (`{mean, std, p50, p90}`) or `None` when not computable."""

    mfe_bps: Descriptives | None
    mae_bps: Descriptives | None
    time_to_touch_min: Descriptives | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "mfe_bps": _descriptives_to_dict(self.mfe_bps),
            "mae_bps": _descriptives_to_dict(self.mae_bps),
            "time_to_touch_min": _descriptives_to_dict(self.time_to_touch_min),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CellDescriptives":
        return cls(
            mfe_bps=_descriptives_from_dict(data.get("mfe_bps")),
            mae_bps=_descriptives_from_dict(data.get("mae_bps")),
            time_to_touch_min=_descriptives_from_dict(data.get("time_to_touch_min")),
        )

    @classmethod
    def empty(cls) -> "CellDescriptives":
        return cls(mfe_bps=None, mae_bps=None, time_to_touch_min=None)


@dataclass(frozen=True)
class Cell:
    """A single Probability Book cell (spec.md "Probability Book Schema")."""

    cell_key: str
    filters: dict[str, Any]
    n: int
    outcomes: OutcomeStats
    descriptives: CellDescriptives
    status: str

    def __post_init__(self) -> None:
        if self.status not in _VALID_CELL_STATUSES:
            raise ValueError(
                f"Cell.status={self.status!r} not in {sorted(_VALID_CELL_STATUSES)}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "cell_key": self.cell_key,
            "filters": self.filters,
            "n": self.n,
            "outcomes": self.outcomes.to_dict(),
            "descriptives": self.descriptives.to_dict(),
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Cell":
        return cls(
            cell_key=data["cell_key"],
            filters=data["filters"],
            n=data["n"],
            outcomes=OutcomeStats.from_dict(data["outcomes"]),
            descriptives=CellDescriptives.from_dict(data["descriptives"]),
            status=data["status"],
        )


@dataclass(frozen=True)
class PriorDayVP:
    """Finalized D-1 Value Area (vah/val/vpoc) of the LAST day in a book's
    `data_range`, plus its `source_date` (`YYYY-MM-DD`) — for a
    daily-refreshed book this IS the live day's true D-1. Stored on the
    book artifact so the live Scenario Board (`live_context.py`) classifies
    the CURRENT live price against the SAME finalized D-1 VA the book's
    cells were mined against, instead of the Legacy registry's
    TODAY-forming `vah_1D`/`val_1D`/`vpoc_1D` (JD Round 1 CRITICAL fix —
    see `architecture/setup-probability-engine-jd-round1` apply-progress
    notes). `source_date` lets a consumer detect a STALE book (one not
    refreshed since `source_date`) and degrade honestly instead of
    asserting freshness (spec.md 'Stale registry degrades honestly')."""

    vah: float
    val: float
    vpoc: float
    source_date: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "vah": self.vah,
            "val": self.val,
            "vpoc": self.vpoc,
            "source_date": self.source_date,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PriorDayVP":
        return cls(
            vah=data["vah"], val=data["val"], vpoc=data["vpoc"], source_date=data["source_date"]
        )


@dataclass(frozen=True)
class ProbabilityBook:
    """Immutable Probability Book artifact (spec.md "Probability Book
    Schema"; design.md Decision F — one JSON file per `book_id`)."""

    book_id: str
    study_id: str
    study_version: str
    symbol: str
    built_at: str
    data_range: str
    code_hash: str
    feature_hash: str
    calendar_config: dict[str, Any]
    min_n: int
    cells: list[Cell]
    global_notes: list[str] = field(default_factory=list)
    live_prior_day_vp: PriorDayVP | None = None
    session_va: SessionVAStats | None = None
    session_states: SessionStatesStats | None = None
    session_null: SessionNullStats | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "book_id": self.book_id,
            "study_id": self.study_id,
            "study_version": self.study_version,
            "symbol": self.symbol,
            "built_at": self.built_at,
            "data_range": self.data_range,
            "code_hash": self.code_hash,
            "feature_hash": self.feature_hash,
            "calendar_config": self.calendar_config,
            "min_n": self.min_n,
            "cells": [c.to_dict() for c in self.cells],
            "global_notes": list(self.global_notes),
            "live_prior_day_vp": (
                self.live_prior_day_vp.to_dict() if self.live_prior_day_vp is not None else None
            ),
        }
        if self.session_va is not None:
            payload["session_va"] = self.session_va.to_dict()
        if self.session_states is not None:
            payload["session_states"] = self.session_states.to_dict()
        if self.session_null is not None:
            payload["session_null"] = self.session_null.to_dict()
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProbabilityBook":
        from backend.probability.session_va_book import SessionVAStats
        from backend.probability.session_states_book import SessionStatesStats
        from backend.probability.session_null_book import SessionNullStats

        if ("session_null" in data) != (data.get("study_id") == "I"):
            raise ValueError("session_null is required only for study I")
        null = SessionNullStats.from_dict(data["session_null"]) if "session_null" in data else None
        if null is not None:
            null.validate_min_n(data["min_n"])
        if ("session_states" in data) != (data.get("study_id") == "H"):
            raise ValueError("session_states is required only for study H")
        states = SessionStatesStats.from_dict(data["session_states"]) if "session_states" in data else None
        if states is not None:
            states.validate_min_n(data["min_n"])
        live_vp_data = data.get("live_prior_day_vp")
        if ("session_va" in data) != (data.get("study_id") == "G"):
            raise ValueError("session_va is required only for study G")
        return cls(
            book_id=data["book_id"],
            study_id=data["study_id"],
            study_version=data["study_version"],
            symbol=data["symbol"],
            built_at=data["built_at"],
            data_range=data["data_range"],
            code_hash=data["code_hash"],
            feature_hash=data["feature_hash"],
            calendar_config=data["calendar_config"],
            min_n=data["min_n"],
            cells=[Cell.from_dict(c) for c in data["cells"]],
            global_notes=list(data.get("global_notes", [])),
            live_prior_day_vp=PriorDayVP.from_dict(live_vp_data) if live_vp_data else None,
            session_va=SessionVAStats.from_dict(data["session_va"]) if "session_va" in data else None,
            session_states=states,
            session_null=null,
        )


@dataclass(frozen=True)
class StudyDefinition:
    """Registry entry (design.md Decision J) — adding a study requires ZERO
    core-runner edits: a new module defines a `StudyDefinition` and calls
    `studies.registry.register_study()` at import time (proof: Study F,
    Batch 5)."""

    id: str
    family: str
    version: str
    description: str
    required_features: tuple[str, ...] = ()
    event_spec: Any = None
    outcome_specs: tuple[Any, ...] = ()
    strata: tuple[str, ...] = ()
    min_n: int = 50
    lookback_policy: str = "d_minus_1_finalized"
    no_lookahead_rules: tuple[str, ...] = ()
