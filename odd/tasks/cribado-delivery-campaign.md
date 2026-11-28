# Cribado delivery and a new Campaign candidate
Remote `ramtraderbook/RTB-Flow-v1.0`, base `master`, observed HEAD `84e249b9`. Delivery in an isolated worktree; Lab deployment and venue operations are separate.

## Specs

- S1: "comit pusd y merge."
- S2: "luego resuelve: Lo que sigue bloqueado: una Campaign operativa necesita un candidato elegible y parámetros aprobados por vos. No reabrí el VWAP rechazado ni puntué su holdout. Tampoco publiqué, reinicié Lab ni cambié sus defaults."

## Tasks

- [x] T1 [S1] Land the clock-scan correction separately; isolated local PR gates and GitHub #287 merged; commit `367959b4`, merge `9dc35bdd`.
- [x] T2 [S1] Land the requested Cribado transport and evidence, scoped away from unrelated inherited work. PR #288 merged `285efdb0`; commits `803ecd6b`, `1a340c25`.
- [ ] T3 [S2] Freeze and validate one distinct research candidate with the real gates. If eligible, reach owner exact-byte/parameter approval with no self-approval; route: isolated research, then Campaign intake. Status: in progress.

## Log

- L1 (user, visual line padding omitted): "comit pusd y merge. luego resuelve:
 Lo que sigue bloqueado: una Campaign operativa necesita un candidato elegible y parámetros
 aprobados por vos. No reabrí el VWAP rechazado ni puntué su holdout. Tampoco publiqué, reinicié
 Lab ni cambié sus defaults."
- L2: Actual remote job-44 confirmed private target, default `master`, head `84e249b9`, branch not protected, no open PRs to that base. Local branch head `f7aa7846` inherits eight extra commits (929 raw diff lines). Publish only the requested feature plus the independent already-proven clock prerequisite, not all inherited history. No raw local databases/reports or new historical strategy results in a PR. GitHub fidelity workflow dispatch is manual-only; pre-push / fidelity spec local PR checks apply. Existing baseline `job-5` failed only on observational `data/source_manifest.py` wall clock, resolved by `c770b699` keeping imports and bytes of moved implementation unchanged. Rename-aware stats: 317 lines. Keep gate untouched.
- L3 (T1 candidate): cherry-pick `367959b4`, cache hash `ccbd18b643bcba36`. `job-46` exited 2 on harness invocation typo `--output`; corrected to documented `--summary`, with no candidate change. `job-47` exit 0: all PR fidelity gates (189 passed, 1 skipped, 18 deselected) and 73 manifest tests passed. Static independent review `mx0uiphq-o-ru3t` found no code blocker, not remote delivery evidence. `job-48` pushed exact SHA and created PR #287 successfully. The first metadata check `job-49` exited 1 before writing because this `gh` lacks `pr view.baseRefOid`; `job-50` uses the REST PR base SHA plus the remote default branch head and the exact PR head.
- L4 (T1 close): `job-50` exit 0, exact matching PR #287 MERGED as `9dc35bdd8e93ca64365bf3ccc72978a521f5684b`; remote `master` confirmed. No hosted checks were configured on that PR; local fidelity checks passed.
- L5 (T2 candidate): exact transport cherry-pick `803ecd6b` on merged #287; curated evidence `1a340c25`. 201 changed lines, no extra code history. `job-52` exit 0: 51 focused tests and all PR gates (189 passed, 1 skipped, 18 deselected); cache hash remained `ccbd18b643bcba36`. `job-53` pushed exact candidate and opened #288.
- L6 (T2 close): `job-54` exit 0, PR #288 MERGED as `285efdb0b3e89c17443f59fdddf975016b6143c2`; also verified as current remote `master`. No hosted checks attached; local fidelity gates and affected tests green. Lab not changed.
- L7 (T3 pre-registration before outcomes): One new non-VWAP entry hypothesis `btcusdt_trapped_long_unwind_short_5m` (5m trapped longs and closed 5m delta < 0, RANGE/TRANSITION). No candidate search, tuning, replacement, venue, or owner approval. BTCUSDT development 2026-08-03–2026-09-01 UTC inclusive; separately reserve 2026-09-02–2026-09-26 UTC without scoring, excluding the older strategy's reserved 2026-09-27–2026-10-26. No causal claim from market mode without context. Gate 1 ≥10 distinct accepted/booked short entries in Cribado (activity only). Gate 2 if eligible: fresh native `nautilus_trade_fill`, no cache, exact YAML/window, ≥10 distinct native entries, positive haircut-adjusted PnL, no liquidation halts, and independent trade sample plus ledger reconciliation. These are pre-approval research criteria, not universal Campaign import rules. Capital 5000 USDT virtual, leverage 1, taker 0.055%, maker 0.020%, haircut slippage 0.01%; fixed USD 333.33, SL 0.3%, TP 1.5R only, 30m max hold. If each passes, stage an isolated `IDEA` with `{}` params for owner review; do not mint/approve or access OOS. A research rejection is not an official Campaign terminal.