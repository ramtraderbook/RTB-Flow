# Proposal: Retire the legacy `use_nautilus=false` Generator path

## Intent

The Nautilus Cribado engine is the canonical, default screening path (`use_nautilus=true` since `ed2ed5b`). The legacy `use_nautilus=false` fallback still routes to the retired Legacy engine, whose fidelity is inferior. It is dead-weight and a fidelity foot-gun: anyone flipping the flag silently runs the wrong engine. Retiring the fallback removes accidental-wrong-engine risk and closes the migration.

## Scope

### In Scope
- Remove legacy dispatch from `backend/api/generator_routes.py` (AUTO ~735/764, MANUAL ~949/1037 + worker subprocess ~1093, LLM ~1779).
- **D1**: Keep the `use_nautilus` API field for backward-compat; `use_nautilus=false` FAILS LOUD (HTTP 400, clear "legacy path retired — Nautilus is the only engine" message). Chosen over field removal (would break saved config contracts) and over silent-coerce (unsafe behavior change for a trading system).
- **D3**: Remove the pinned-`False` in-process LLM path (`generator_routes.py:646`); its own comment confirms it is currently unused.
- **D4**: Remove the frontend toggle (`ConfigPanel.jsx`, `useGenerator.js`, `CachePanel.jsx`) + update `NautilusScreening.test.jsx`.
- **D5**: Read-time handling of saved `generator_runs.config_json` with `use_nautilus=false` → same loud 400 as D1 (consistent single rule).
- Update tests that exercise the legacy path to assert the 400 instead.

### Out of Scope
- **D2 (deferred)**: DELETE of dead `worker_manual.py` + legacy engine paths in `engine.py`. Retiring routing IS the necessity; physical deletion is a separate follow-up (respects CLAUDE.md "backend/ en retiro / no modificar sin necesidad").
- Nautilus engine, indicators, signal engine, AI module — untouched.
- Any re-migration. Migration is done.

## Capabilities

### New Capabilities
- None

### Modified Capabilities
- `generator-screening`: the engine-selection requirement changes — Nautilus becomes the ONLY valid engine; `use_nautilus=false` is a rejected input, not a routing branch.

## Approach

Replace each `if body.use_nautilus:` early-return + legacy `else` with: unconditional Nautilus path, and an explicit guard that raises HTTP 400 when the flag arrives `false` (API body or persisted config). Strip the pinned-False path and frontend toggle. Nautilus dispatch behavior stays byte-for-byte unchanged.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend/api/generator_routes.py` | Modified | Remove 3 legacy branches + subprocess; add 400 guard |
| `backend/generator/engine.py` | Modified | `run_llm` default stays True; drop legacy branch use |
| `frontend/.../ConfigPanel.jsx`, `useGenerator.js`, `CachePanel.jsx` | Modified | Remove toggle UI/state |
| `backend/tests/*`, `tests/*`, `frontend/.../NautilusScreening.test.jsx` | Modified | Assert 400 instead of legacy dispatch |
| `worker_manual.py`, legacy `engine.py` paths | Deferred | Deletion in follow-up |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Saved config with `use_nautilus=false` breaks a run | Med | Loud 400 with actionable message; documented |
| Touching Nautilus dispatch by accident | Low | Only remove legacy branches; parity tests must stay green |
| Hidden caller of pinned-False path | Low | Confirmed unused by comment; grep before delete |

## Rollback Plan

Revert the change commits (chained PRs). No data migration; legacy code remains present until the deferred D2 follow-up, so reverting restores prior routing exactly.

## Dependencies

- None. `scripts/run_llm_auto.py`, `worker.py`, `iterator.py` flag usages reviewed in tasks phase.

## Review Workload Forecast

Likely > 400 changed lines across backend routing + frontend toggle + test updates. Recommend chained PRs (auto-chain): (1) backend routing removal + 400 guard, (2) frontend toggle removal, (3) test updates. D2 deletion = separate future change.

## Success Criteria

- [ ] `use_nautilus=false` (body or saved config) returns HTTP 400 with the retirement message.
- [ ] AUTO / MANUAL / LLM dispatch always run Nautilus; no legacy branch reachable.
- [ ] Frontend toggle removed; UI defaults to Nautilus with no engine choice.
- [ ] Nautilus Cribado dispatch + promotion gates unchanged; parity/determinism tests green.
