# Design: CVD Divergence Multi-TF Confluence

## Technical Approach

Add two non-TF-suffixed scalar booleans — `cvd_divergence_bullish_confluence` and
`cvd_divergence_bearish_confluence` — derived from the already-published per-TF
divergence keys. Aggregation-only; no new actor, no per-TF divergence change. A single
pure function does the counting; each engine wires it at its existing CVD publish site
and reads the cross-TF inputs from the shared registry (the only place all three TFs
coexist within one cycle). Boolean, default `False` (LOCKED — overrides the proposal's
tri-state `None` recommendation).

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|----------|--------|----------|-----------|
| Aggregation logic home | One pure module-level fn `divergence_confluence(regular, hidden, tfs=(15m,1h,4h))` duplicated identically in both `cvd.py` | New aggregation actor; inline logic per engine | Keeps the rule in one testable place per engine; parity test locks them together. cvd.py is already a ported twin (byte-exact parity suite exists) |
| Cross-TF source | Read published values from the registry (`registry.get(f"cvd_divergence_{t}")` / `..._hidden_{t}`) | Recompute all 3 TFs in-memory via `check_divergence(t)` | Only ONE TF's snapshot is fresh per `on_bar`/`_update_period_indicators` call. Recomputing the other 2 mid-bar would read un-closed history → diverge from the published bar-close value and between engines. Registry read = exact published state. Precedent: `level_rejection` reads cross-keys at `module.py:614-625` |
| Warmup semantics | `False` when `< 2` agree, including when source reads are `None` | Tri-state `None` (P1b `_reclaim` precedent, proposal rec) | LOCKED by orchestrator. Per-TF `None` = "no contribution" — `None != "BULLISH"` so it counts toward neither direction naturally. Overloaded (warmup vs genuine no-divergence) but indistinguishable and acceptable |
| Publish gating | Inside the existing `if need_cvd:` block | Always publish | `cvd_divergence_*_confluence` matches `_needs_any("cvd_")`, so gating already fires when a strategy references the key |
| Catalog family | `orderflow_event`, `role_hint: filter`, `data_type: bool` | `orderflow_reversal` (exploration rec); `orderflow_momentum` | Booleans fire on regular(reversal) OR hidden(continuation). Tagging reversal repeats the exact bug p2a avoided (`cvd_divergence_hidden` comment at catalog:816-819): a mean-reversion archetype would falsely claim a pure-hidden fire as reversal confirmation. Momentum is the mirror error. Closed taxonomy has no neutral bucket → `orderflow_event` keeps it out of both directional archetype auto-selection paths |

## Data Flow

    bar close (sim-time) ─→ per-TF cvd_divergence_{tf} / _hidden_{tf}  ─→ registry
                                                                            │
    on_bar / _update_period_indicators                                      │ get(15m,1h,4h)
       └─→ divergence_confluence(regular, hidden) ──→ 2 scalar bools ──→ registry.set

Same event-ordered, bar-close-driven inputs → deterministic. No `time.*`/wall-clock;
staleness class = the last of the 3 TFs to close (standard per-bar snapshot).

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend/indicators/orderflow/cvd.py` | Modify | Add `CONFLUENCE_TFS` + pure `divergence_confluence()` |
| `backend_nautilus/indicators/orderflow/cvd.py` | Modify | Identical helper (parity twin) |
| `backend/indicators/orderflow/module.py` | Modify | In `_update_period_indicators`, right after the `if need_cvd:` publish (~L655-659): read registry regular+hidden for 3 TFs, call helper, `self._set(key, val)` (global scalar, no `timeframe=`) |
| `backend_nautilus/indicators/orderflow/cvd_actor.py` | Modify | In `on_bar` after `set_snapshot` (L436): read registry, call helper, 2× `self._registry.set(...)`. No `CVDSnapshot`/`adapter.py` edit |
| `backend/llm/semantic_catalog.yaml` | Modify | 2 entries (`orderflow_event`, filter, bool, `requires_context` lists the 6 per-TF sources) |
| `backend/signals/strategies/p2b_cvd_confluence_reference.yaml` | Create | `enabled: false`, one `required_conditions`, "not tuned / not backtested" note |
| `backend_nautilus/tests/test_cvd_parity.py` | Modify | Parity + unit + determinism tests |

## Interfaces / Contracts

    CONFLUENCE_TFS = ("15m", "1h", "4h")

    def divergence_confluence(regular: dict, hidden: dict, tfs=CONFLUENCE_TFS) -> tuple[bool, bool]:
        def _count(d): return sum(1 for t in tfs if regular.get(t) == d or hidden.get(t) == d)
        return _count("BULLISH") >= 2, _count("BEARISH") >= 2   # (bullish, bearish)

Per-TF OR (a TF fires once even if regular AND hidden both match); `None` → no contribution.

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit | exactly-2-TFs mixed regular/hidden → True; 1 TF → False; all-None → False; one TF with BOTH regular+hidden bullish counts once (1 such TF → False); bearish mirror; determinism (repeat calls identical) | Call `divergence_confluence` on crafted dicts |
| Parity (fn) | Legacy vs Nautilus `divergence_confluence` identical outputs over an input matrix | Import both, assert equal |
| Parity (wiring) | Extend synthetic/real-day harness: at each comparison point assert actor-published booleans == expected from master's per-TF divergence | Add 2 keys to snapshot dicts |

## Migration / Rollout

No migration/state. Additive keys, consumed only by the disabled reference YAML.
Post-merge: rebuild Cribado cache (`scripts/build_cache_nautilus.py`) — cvd.py edit
changes `code_hash`.

## Open Questions

- [ ] Family `orderflow_event` chosen over exploration's `orderflow_reversal` for
  archetype safety (closed taxonomy, no neutral bucket). Confirm in sdd-tasks.
