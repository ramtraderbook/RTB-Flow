"""Study registry — adding a study requires ZERO core-runner edits
(design.md Decision J; extensibility proven by Study F in Batch 5).

A plain dict keyed by `study_id`, populated by each `studies/<name>.py`
module calling `register_study()` at import time. Pure stdlib.
"""
from __future__ import annotations

from backend.probability.types import StudyDefinition

_REGISTRY: dict[str, StudyDefinition] = {}


class DuplicateStudyError(RuntimeError):
    """Raised when two DIFFERENT `StudyDefinition`s register the same
    `study_id`. Re-registering the SAME instance (e.g. a module re-imported)
    is a no-op, not an error."""


def register_study(study: StudyDefinition) -> None:
    existing = _REGISTRY.get(study.id)
    if existing is not None and existing != study:
        raise DuplicateStudyError(
            f"study_id={study.id!r} already registered with a different "
            f"StudyDefinition (existing version={existing.version!r}, "
            f"new version={study.version!r})"
        )
    _REGISTRY[study.id] = study


def get_study(study_id: str) -> StudyDefinition | None:
    return _REGISTRY.get(study_id)


def list_studies() -> list[StudyDefinition]:
    """Stable-sorted by `study_id` — deterministic iteration order."""
    return [_REGISTRY[key] for key in sorted(_REGISTRY)]


def clear_registry() -> None:
    """Test-only helper — reset the module-global registry between test
    cases so studies registered by one test don't leak into another."""
    _REGISTRY.clear()
