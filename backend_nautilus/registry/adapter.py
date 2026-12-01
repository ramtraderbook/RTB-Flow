"""RegistryAdapter — in-memory stub replacing IndicatorRegistry for NautilusTrader actors."""
from __future__ import annotations


class RegistryAdapter:
    """In-memory key/value store that mirrors the flat-key interface of IndicatorRegistry.

    Backed by a plain dict. NOT thread-safe (single-threaded Nautilus kernel).
    """

    def __init__(self) -> None:
        self._store: dict[str, float | str | list | None] = {}

    def set(self, key: str, value: float | str | list) -> None:
        self._store[key] = value

    def set_many(self, values) -> None:
        """Write every (key, value) of a mapping, in its iteration order.

        Equivalent to ``for k, v in values.items(): self.set(k, v)``: a single
        ``dict.update`` gives the same final store and the same insertion order
        for new keys, without one Python call per key. Subclasses that override
        ``set`` (tracers, spies) keep receiving every individual call.
        """
        if type(self).set is RegistryAdapter.set:
            self._store.update(values)
        else:
            for key, value in values.items():
                self.set(key, value)

    def get(self, key: str) -> float | str | list | None:
        return self._store.get(key, None)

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
        self._store[f"cvd_{tf}"] = snapshot.cvd
        self._store[f"cvd_percentile_{tf}"] = snapshot.cvd_percentile
        self._store[f"cvd_change_{tf}"] = snapshot.cvd_change
        self._store[f"cvd_direction_{tf}"] = snapshot.cvd_direction
        self._store[f"cvd_divergence_{tf}"] = snapshot.cvd_divergence
        self._store[f"cvd_divergence_{tf}_bars_ago"] = snapshot.cvd_divergence_bars_ago
        self._store[f"cvd_divergence_{tf}_strength"] = snapshot.cvd_divergence_strength
        self._store[f"cvd_divergence_hidden_{tf}"] = snapshot.cvd_divergence_hidden
        self._store[f"cvd_divergence_hidden_{tf}_bars_ago"] = snapshot.cvd_divergence_hidden_bars_ago
        self._store[f"cvd_divergence_hidden_{tf}_strength"] = snapshot.cvd_divergence_hidden_strength
        self._store[f"cvd_history_{tf}"] = snapshot.cvd_history
