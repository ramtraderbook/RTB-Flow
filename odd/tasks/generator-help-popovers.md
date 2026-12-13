# Generator LLM/AUTO — help popovers instead of inline explanations

Replace long inline explanatory text in the Generator (LLM and AUTO, every tab) with on-demand help popovers.
Frontend only; branch `feat/generator-help-popovers`, worktree `.worktrees/generator-help`, base `acda4367`.

## Specs

- **S1** — «todas estas explicaciones textuales son muy invasivas!!! mejora de una manera profesional!!»
- **S2** — «porque no las ponemos con cajas emergentes que salgan cuando aplasto algo y cuando quito el mouse se vayan....»
- **S3** — «revisa este tema en todo lo que es generator llm/auto»
- **S4** — Reference screenshot (owner): the LLM launch inspector, with the «Objetivos de fitness / FITNESS TARGETS» paragraph («Tus filtros se aplican dos veces. 1) Prefiltro en Cribado … no mide tiempo transcurrido.») marked as the example of invasive text. Other visible examples in the same capture: «Ante falta de créditos de OpenCode Zen, el fallback usa OpenAI gpt-6.1-sol.», «Round-robin sobre todos los arquetipos canónicos (default).», «MIN TRADES mayor que 0 reemplaza el mínimo automático…», «Solo permite que las casi-candidatas lleguen al Replay: nunca aprueba…», «Defaults permisivos para exploración: dan espacio al trade…», «max_hold es el tiempo máximo en posición…», «La configuración de tamaño de posición no está disponible en este formulario LLM.», «El Generator aplica estas reglas antes del Cribado…».

## Tasks

| ID | Specs | Route | Commit |
|---|---|---|---|
| T1 | S1, S2 | Generator-scoped `HelpPopover` component + tests (hover, focus, tap/click, Escape, hoverable, viewport-aware) | fc4a966b |
| T2 | S1–S4 | Launch LLM: `ConfigPanel.tsx` + `launch/*.tsx` (LLM sections) | 424d3d1d |
| T3 | S1, S3 | Launch AUTO: `launch/auto/*.tsx` | 0ef6cd5e |
| T4 | S1, S3 | Live / Results / Detail / Quality / History (LLM + AUTO) | a40fb8f0 |
| T5 | S1–S3 | Browser verification (both modes, 5 tabs, 1366/1920), axe, full Vitest, merge | 6f47d078 |

## Log

- **L1** (owner, verbatim): «vamos continua!! o ya concluimos el tema? ten en cuenta lo siguiente: C:\Users\ADMINI~1\AppData\Local\Temp\2\orca-paste-1797190718181-9317e0c6-11dc-435d-8cfd-07dba4ae5ac2.png todas estas explicaciones textuales son muy invasivas!!! mejora de una manera profesional!! por ejemplo porque no las ponemos con cajas emergentes que salgan cuando aplasto algo y cuando quito el mouse se vayan.... revisa este tema en todo lo que es generator llm/auto»
- **L2** (decision, parent): Placement rule. Moves into a popover: explanations of *how/why* (methodology, defaults rationale, formulas, field semantics). Stays visible, shortened to at most one line, with the full explanation in a popover: statements that change what the run does or how a number must be read — blocking/unavailable states («no disponible», «requiere backend», fallback in use), honesty labels («aprox.», «Cribado», «no es aprobación», «VALIDATED ≠ aprobada/rentable»), errors and warnings. Field labels and values never move. No copy is deleted: every moved sentence remains reachable, verbatim, in its popover.
- **L3** (decision, parent): Interaction contract for S2. Opens on pointer hover and on keyboard focus; closes on pointer leave (with a short grace delay so the pointer can move into the box), blur and Escape. Click/tap toggles a pinned state for touch and for reading long text; click outside closes. The box is hoverable and dismissible (WCAG 1.4.13), uses `role="tooltip"` + `aria-describedby`, stays inside the viewport, follows Neural tokens, ≥11px text, max ~340px wide. The trigger is a 24×24 hit-area «ⓘ» next to the label/section title, with an accessible name. New component lives in `frontend/src/components/generator/`; the shared `frontend/src/components/InfoTooltip.tsx` (used by TRADING) is not modified.
- **L4** (evidence, parent): Real React on Vite 5183 (Lab profile). Fitness popover: opens on hover, closes on leave, pins on click, closes on Escape; original paragraph no longer inline, visible one-liner «Se aplican dos veces: prefiltro en Cribado (aprox.) y aprobación en Replay completo.». Triggers per view at 1920: launch LLM 13, launch AUTO 5, live 6, results 2, quality 2. axe (WCAG 2.0–2.2 A/AA tags) 0 violations in launch LLM/AUTO, live, results, history, quality; no page scroll at 1920 and 1366. Three misplaced triggers found in captures (AUTO review rail full-width boxes from a rail button rule, Piso PF, manual temperature) fixed in 6f47d078 and rechecked: no wide or detached triggers. Full Vitest 202 files / 1716 tests exit 0. No build. Risk: none (frontend copy/presentation inside the Generator; shared InfoTooltip untouched).
