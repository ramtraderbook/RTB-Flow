"""Feature-adapter interface (design.md §3 module layout).

A feature adapter resolves ONE named feature family (prior-day VP levels,
volume/delta z-scores, ...) for a study, always returning an honest
``FeatureResult`` — ``values=None`` when neither the cache nor any fallback
has coverage, NEVER a fabricated number (spec.md "Honest Data-Absence
Handling"). Concrete adapters: ``features/volume_profile.py`` (Cribado-cache
+ klines fallback), ``features/flow_volatility.py`` (volume_z/delta_z — no
cache I/O of its own, reads already-frozen snapshot values).

Pure stdlib — this module MUST NEVER import ``nautilus_trader``, directly or
transitively (design.md §3). Concrete adapters that DO touch the cache keep
their nautilus import lazy, inside function bodies (see
``features/volume_profile.py``).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

FEATURE_SOURCE_CACHE = "cache"
FEATURE_SOURCE_KLINES_FALLBACK = "klines_fallback"
FEATURE_SOURCE_REGISTRY_SNAPSHOT = "registry_snapshot"
FEATURE_SOURCE_UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class FeatureResult:
    """Uniform feature-adapter return shape.

    ``values=None`` + ``source="unavailable"`` is the honest empty case —
    callers MUST treat it as INSUFFICIENT_DATA, never substitute a guess
    (spec.md "Honest Data-Absence Handling").
    """

    values: dict[str, Any] | None
    source: str

    @property
    def available(self) -> bool:
        return self.values is not None

    @classmethod
    def unavailable(cls) -> "FeatureResult":
        return cls(values=None, source=FEATURE_SOURCE_UNAVAILABLE)


class FeatureAdapter(Protocol):
    """Structural interface every feature adapter satisfies.

    Duck-typed (``typing.Protocol``, no forced inheritance) — concrete
    adapters stay plain module-level functions; a thin wrapper object
    implementing this Protocol is only needed where a study wants to treat
    several adapters uniformly (e.g. a future generic study iterator).
    """

    name: str

    def resolve(self, date: str, **kwargs: Any) -> FeatureResult:
        ...
