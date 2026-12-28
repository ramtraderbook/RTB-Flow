"""One exchange-time sampling rule for raw-L2 depth in Replay and live.

Replay (``DataLoader.iter_raw_l2`` -> ``DepthL2Reconstructor.reconstruct_book_at``)
samples the reconstructed book on the fixed 100 ms UTC grid: a snapshot at
exchange time ``T`` (a multiple of 100 ms) contains every diff with
``timestamp <= T``.  When several grid slots pass between two diffs Replay
emits the same state again at each slot; if two diffs fall inside one slot it
emits only the merged state at the boundary.

Live used to emit one snapshot per diff at the diff's own (arbitrary)
millisecond.  Pulling and the other book-to-book actors therefore computed
their deltas over a differently sampled sequence and their 5 minute windows
saw different timestamps.

The pure rule lives here.  A live caller feeds diffs in exchange-time order
and emits the boundary snapshots whose completeness is proven by the next
diff: a diff with ``ts > T`` proves that no diff with ``ts <= T`` can still
arrive, so the state accumulated up to ``T`` is the same state Replay
reconstructs at ``T``.  The added delay is at most the spacing to the next
diff (~100 ms on Binance's ``@depth@100ms`` stream), and zero for a boundary
already proven by an earlier diff.
"""
from __future__ import annotations

GRID_STEP_MS = 100


class DepthGridSampler:
    """Pure boundary scheduler for the shared Replay 100 ms sampling rule."""

    def __init__(self, step_ms: int = GRID_STEP_MS) -> None:
        if type(step_ms) is not int or step_ms <= 0:
            raise ValueError("step_ms must be a positive integer")
        self._step_ms = step_ms
        self._next_boundary_ms: int | None = None

    @property
    def step_ms(self) -> int:
        return self._step_ms

    @property
    def next_boundary_ms(self) -> int | None:
        return self._next_boundary_ms

    def reset(self) -> None:
        """Start a new reference episode (seed/resync/reconnect)."""
        self._next_boundary_ms = None

    def _first_boundary_at_or_after(self, ts_ms: int) -> int:
        step = self._step_ms
        ts = int(ts_ms)
        return ((ts + step - 1) // step) * step

    def boundaries_before(self, ts_ms: int) -> list[int]:
        """Return grid boundaries strictly before ``ts_ms`` not yet emitted.

        A diff at ``ts_ms`` proves those boundaries complete (it cannot belong
        to them because ``ts_ms`` is strictly greater).  On the first diff of
        an episode the schedule starts at the first boundary at or after that
        diff, never before the seed that produced the current state.
        """
        ts = int(ts_ms)
        if self._next_boundary_ms is None:
            self._next_boundary_ms = self._first_boundary_at_or_after(ts)
            return []
        step = self._step_ms
        out: list[int] = []
        while self._next_boundary_ms < ts:
            out.append(self._next_boundary_ms)
            self._next_boundary_ms += step
        return out

    def boundaries_through(self, ts_ms: int) -> list[int]:
        """Return pending boundaries whose time is ``<= ts_ms`` (flushes).

        Used when an episode ends (stream close or desync): no later diff can
        change the state of a boundary at or before the last applied diff.
        """
        if self._next_boundary_ms is None:
            return []
        limit = (int(ts_ms) // self._step_ms) * self._step_ms
        out: list[int] = []
        while self._next_boundary_ms <= limit:
            out.append(self._next_boundary_ms)
            self._next_boundary_ms += self._step_ms
        return out
