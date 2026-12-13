# Generator LLM/AUTO — fix the rtb-financial-ui-audit findings

Fix every finding of the read-only `rtb-financial-ui-audit` run on master `fce902a7` (Lab 5173, 2026-12-13; provisional 77/100, coverage 67%).
Frontend only; branch `feat/generator-audit-findings`, worktree `.worktrees/generator-audit-findings` (base `c5fc4fc0`).

## Specs

- **S1** — «ya pues soluciona todos los hallazgos!!»
- **S2** (finding P1, run status) — The same run shows different states per tab. API for `llm_d5c289c9781d`: `status=completed`, `milestone_state=VALIDATING`, `/llm/runs/active` → `active=false`; UI: En vivo strip «Detenida», phase «VALIDATING» (raw enum), Resultados summary and Historial «En curso». Classic `llm_e40b476a272e`: Historial «Completada», Resultados summary «Detenida». Every view must derive the state from the same API fields with the same Spanish labels.
- **S3** (finding P1, candidate detail) — At 1920×1080, clicking «Ver detalle» on a candidate renders the detail in a small box at the top right with its content clipped (Métricas, Tesis), pushes the strategies table down and leaves a large empty area.
- **S4** (finding P2, results table) — At 1440 and 1920 the results table needs horizontal scroll; candidate identity, Replay column and actions cannot be read together. Artboard `design/generator-neural/05-resultados.html` specifies sticky identity and action columns.
- **S5** (finding P2, decimals) — Numeric inputs show dot decimals (`0.15`, `1.5`, `0.3`, `3.5`) while the rest of the page uses European format (comma). Payload values must not change.
- **S6** (finding P2, TF colours) — AUTO launch «Resumen de la búsqueda» shows `5m · 15m` without the mandatory timeframe colours (`docs/FRONTEND_STYLE_GUIDE.md`; artboard `09-lanzar-auto.html` colours each TF).
- **S7** (finding P3, accessibility best practice) — axe best-practice: `label-title-only` ×26 on Lanzar LLM (inputs named only by `title`), `heading-order` ×1 on En vivo and ×1 on Resultados, `landmark-unique` ×1 on Calidad.
- **S8** (finding P3, space/density) — At 2560×1440 the lower half of Lanzar is empty; classic Resultados/Iteraciones empty states take almost the whole viewport; Historial rows are very dense/small.

## Tasks

| ID | Specs | Route | Commit |
|---|---|---|---|
| T1 | S2 | Shared run-status mapping used by En vivo, Resultados, Historial | 21eaa6f3, ca1d9407 |
| T2 | S3, S4, S8 (results empty states) | Results workspace layout: detail panel, sticky columns, empty states | 210039ad |
| T3 | S5, S6, S7 (launch), S8 (2560 launch) | Launch LLM/AUTO: decimal display, TF colours, accessible names, wide layout | 0b874b49, a8b29773, 4da3b5c9 |
| T4 | S7 (live/results/quality), S8 (history density) | Heading order, unique landmarks, history readability | 3da36aa8, 4da3b5c9 |
| T5 | S1 | Browser re-audit (same checks), full Vitest, merge | this commit |

## Log

- **L1** (owner, verbatim): «ya pues soluciona todos los hallazgos!!»
- **L2** (evidence, parent): audit captures and measurements in session temp `generator-audit-final/`; Engram «Audit Generator UI with rtb-financial-ui-audit (master fce902a7)».
- **L4** (incident, parent): the first worktree was never created (a `master == origin/master` guard failed after PR #375 landed and the chained command hid it), so the first three writers edited the main checkout `D:/RTB-Flow` and read the unrelated `odd/tasks/generator-audit-fixes.md` there. Their uncommitted changes (21 tracked files + `runStatus.ts/.test.ts`, `launch/DecimalInput.tsx/.test.tsx`) were transferred byte-identically (ignoring CR) into this worktree and the main checkout was restored to clean `master`. T3 was cancelled mid-work (TF colours done; decimals partial). This document was renamed to avoid the clash. T1 left one raw enum in the History loading toast.
- **L5** (evidence, parent + independent verifier): Risk: item 3 (launch payload values pass through the new DecimalInput parser; status labels shared by three views). First independent verification of 0b874b49 found S2/S5 blockers (scientific notation rejected and stale value posted; invalid text did not block launch; History without `active`; classic opened from History showed «Desconocido»; raw unknown reasons). Fixed in a8b29773 and ca1d9407; recheck on ca1d9407: 15/15 probes pass, four full store/POST digests equal to base c5fc4fc0; probes committed as `AuditRecheck.status.test.jsx` and `AuditRecheck.decimal.test.jsx`. Full Vitest 207 files / 1762 tests exit 0 before the probes were added. Browser re-audit on Vite 5184 with real Lab data: same Spanish state in En vivo/Resultados/Historial («Validación sin terminar»; classic «Completada»), no raw enums, detail in the preview column, 41 sticky cells, 44 decimal fields with comma, `1e-3` → `0,001`, invalid text reverts, axe (WCAG + best-practice) 0 in six views, no page scroll at 1366/1920/2560. No build.
- **L3** (decision, parent): S5 — keep payload numbers unchanged; inputs may display and accept comma decimals (text input with `inputMode="decimal"` and a parser that accepts `,` or `.`), but the store/payload receive the same numeric values as today; invalid text keeps the previous valid value and shows the existing validation. S2 — one helper maps API fields (`status`, `milestone_state`, active flag, terminal reason) to one Spanish label set; no backend change, no new state invented; an inactive run is never shown as «En curso».
