"""RegistryAdapter — in-memory stub replacing IndicatorRegistry for NautilusTrader actors."""
from __future__ import annotations


class RegistryAdapter:
    """In-memory key/value store that mirrors the flat-key interface of IndicatorRegistry.

    Backed by a plain dict. NOT thread-safe (single-threaded Nautilus kernel).
    """

    def __init__(self) -> None:
        self._values: dict[str, float | str | list | None] = {}
        self._lazy_producers: list = []

    def register_lazy(self, producer) -> None:
        self._lazy_producers.append(producer)

    @property
    def _store(self):
        for producer in self._lazy_producers:
            producer.materialize_publication()
        return self._values

    def set(self, key: str, value: float | str | list) -> None:
        self._values[key] = value

    def get(self, key: str) -> float | str | list | None:
        for producer in self._lazy_producers:
            if producer.owns_publication_key(key):
                producer.materialize_publication()
        return self._values.get(key, None)

    def set_snapshot(self, tf: str, snapshot) -> None:
        """Explode a CVDSnapshot into 11 flat keys for the given timeframe.

        LOCKSTEP: this explosion MUST match CVDSnapshot's field set 1:1. Adding a
        field to CVDSnapshot without exploding it here silently drops the key from
        the Nautilus registry. Guarded by test_cvd_snapshot_lockstep.py.


        Key format matches master's get_all_indicators():
          cvd_{tf}, cvd_percentile_{tf}, cvd_change_{tf}, cvd_direction_{tf},
          cvd_divergence_{tf}, cvd_divergence_{tf}_bars_ago,
          cvd_divergence_{tf}_strength, cvd_divergence_hidden_{tf},
          cvd_divergence_hidden_{tf}_bars_ago, cvd_divergence_hidden_{tf}_strength,
          cvd_history_{tf}.
        """
        self._values[f"cvd_{tf}"] = snapshot.cvd
        self._values[f"cvd_percentile_{tf}"] = snapshot.cvd_percentile
        self._values[f"cvd_change_{tf}"] = snapshot.cvd_change
        self._values[f"cvd_direction_{tf}"] = snapshot.cvd_direction
        self._values[f"cvd_divergence_{tf}"] = snapshot.cvd_divergence
        self._values[f"cvd_divergence_{tf}_bars_ago"] = snapshot.cvd_divergence_bars_ago
        self._values[f"cvd_divergence_{tf}_strength"] = snapshot.cvd_divergence_strength
        self._values[f"cvd_divergence_hidden_{tf}"] = snapshot.cvd_divergence_hidden
        self._values[f"cvd_divergence_hidden_{tf}_bars_ago"] = snapshot.cvd_divergence_hidden_bars_ago
        self._values[f"cvd_divergence_hidden_{tf}_strength"] = snapshot.cvd_divergence_hidden_strength
        self._values[f"cvd_history_{tf}"] = snapshot.cvd_history
