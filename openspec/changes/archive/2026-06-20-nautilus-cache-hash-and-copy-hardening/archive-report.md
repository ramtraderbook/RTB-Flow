# Archive Report: nautilus-cache-hash-and-copy-hardening

**Archived:** 2026-06-20
**Status:** CLOSED — scope already implemented in merged code (superseded). This change
never ran `sdd-apply` / `sdd-verify`; its two latent findings were closed by the merged
fidelity work, so it is archived as done rather than executed through the apply flow.

## Why this is closed without a separate apply

The proposal targeted two LATENT findings (no active bug at the time). Both are now
present in `master`, verified by reading the code on 2026-06-20:

| Finding | Remediation | Evidence in current code |
|---|---|---|
| **A — `code_hash` gap for `actor_planner.py`** (dependency-planning logic not hashed) | A3 (hash + guard) | `actor_planner.py` IS in `_compute_hash_for_backend_nautilus()` — `backend_nautilus/backtest/cache.py:188`. Plus `assert_full_canonical_plan()` guard called in both builders (`nautilus_cache.py:331`, `scripts/build_cache_nautilus.py:213`). |
| **B — `snapshot_copy` shallow one-level copy** (nested-mutation bleed-through) | Better than B1 + B2 | `snapshot_copy()` now applies `isolate_containers()` — full RECURSIVE isolation of nested dict/list/set/tuple — `backend_nautilus/backtest/cache.py:313-352`. Tripwire test present: `backend_nautilus/tests/test_cache_snapshot_isolation.py`. |

Both remediations are stronger than the proposal's recommended minimum (A2 / B2): Finding A
got the hash bump AND the builder guard; Finding B got recursive isolation AND the test.

## Delta specs NOT merged into `openspec/specs/` (deliberate)

- `specs/cache-key-integrity/spec.md` — already covered by the authoritative
  `openspec/specs/cache-key-integrity/spec.md` merged from the predecessor change
  (`nautilus-cache-hash-wallclock-fidelity`). Re-merging would duplicate/conflict.
- `specs/snapshot-isolation/spec.md` — left un-merged because the invariant landed outside
  this change's apply/verify cycle. The behavior and its tripwire test already exist in code;
  promote this delta to an authoritative spec only if/when desired.

## Companion work (same review, same day)

The active (non-latent) findings from the same Judgment-Day review were fixed and shipped
separately — commit `eab0f3b` (`fix(nautilus-cache): align spot-check warmup seeding and
harden build honesty`): spot-check warmup seed alignment, facade `chunk_days` default
(15→30), per-day corrupt-skip guard, CLI cached-day counting, log/docstring/message cleanups.

No code change is required by archiving this proposal.
