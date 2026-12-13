# Neural theme — global palette migration

Apply the Neural chrome palette to the whole web (TRADING and Lab) without changing layouts, density, copy or behaviour; data colours keep the style guide.
Branch `feat/neural-theme` in worktree `D:/RTB-Flow/.worktrees/neural-theme`. Source of the palette: `design/generator-neural/00-paleta-neural.html`.

## Specs

- **S1 — Whole web.** Owner: "toda la web!!". Every route of both profiles (TRADING `/`; Lab `/generator`, `/analysis`, `/indicator-cache`, `/nautilus`, `/nautilus/live`, `/nautilus/compare`, `/robustness`, `/setup-probability`, `/fleet`, `/campaigns`, campaign report) shows the Neural chrome.
- **S2 — Palette only, now.** Owner: "ahorita solo el tema/paleta de colores? y luego nos dedicamos a auditar y mejorar todas las demas secciones que faltan? y asi nos concentarmos en terminar de pulir/mejorar/corrgir solo el frontend de generator llm?". Only colours and chrome tokens change in this feature: no layout, spacing, density, copy, data or behaviour changes. Auditing/improving other sections and rebuilding the Generator LLM are later features.
- **S3 — Chrome Neural, data from the guide.** Owner accepted ("si acepto....") the rule: "adoptar de Neural los fondos, superficies, textos, primario y foco, y conservar los colores de datos de la guía (verde, rojo, ámbar, timeframes, bid y ask)". Chrome tokens: bg `#0B1026`, surface-1 `#121A3A`, surface-2 `#18224A`, surface-3 `#1F2B5C`, inset `#080C1D`, borders `#1A2450` / `#263366` / `#3A4A8C`, text `#F8F8FB` / `#B9C0DE` / muted `#8E97C0`, primary `#4F46E5` (hover `#6058F0`), focus `#A5B4FC`. Data colours unchanged per `docs/FRONTEND_STYLE_GUIDE.md` (positive `#22c55e`, negative `#ef4444`, warning `#f59e0b`, neutral `#94a3b8`, timeframe colours, DOM bid/ask, signals, market modes, depth signals, verdict/safety states). Classify by use, never replace by hex value.
- **S4 — Readability.** Normal text ≥ 4.5:1 and large text ≥ 3:1 against its surface; where `#ef4444` falls below 4.5:1 as small text, keep the hue and use normal text plus a red marker. Colour is never the only cue.
- **S5 — Audits on the real React.** Owner chose: "Sobre el React real, no sobre las láminas (recomendado)" — "Las dos auditorías se corren sobre lo que realmente se publica: primero sobre la paleta global aplicada a toda la web, después sobre el Generator LLM implementado." Run rtb-financial-ui-audit and Judgment Day on this feature before merge.
- **S6 — Project constraints.** No application build (CLAUDE.md); run Vitest. Frontend is outside the Cribado cache hash surface. Existing tests that pin data/safety colours must stay unchanged; tests pinning old chrome values are updated with the change.
- **S7 — Generator scope in this feature.** The Generator page is rebuilt next; here only its theme layer (`generator-theme.css` aligned to the global tokens) and page shell change, not its component literals.

## Tasks

| ID | Specs | Unit | Route | Commit |
|---|---|---|---|---|
| T1 | S1 S3 S4 S6 | Token layer + shell: `styles/globals.css`, `styles/generator-theme.css` (alias to global tokens), `App.tsx`, `components/Header.tsx`, `components/layout/`, style-guide doc | writer | bdd0741b (+ follow-ups: zebra/surface-2/info tokens, wordmark) |
| T2 | S1–S4 S6 | Local themes and pages: `robustnessTheme.ts`, `setupProbabilityTheme.ts`, `campaignTheme.ts`, `CampaignReport.css`, `pages/*.tsx` chrome | writer | |
| T3 | S1–S4 S6 | Trading A: `AIAnalysisPanel`, `WhalePercentiles`, `VolumeAnalysisTable`, `TradeActivityTable`, `PassiveLevelsTable` | writer | |
| T4 | S1–S4 S6 | Trading B: `DomTable`, `SweepTable`, `DeltaEnhancedTable`, `ImbalanceTable`, `DepthSignalsPanel`, `TrappedTradersTable`, `AggressiveOrders`, `AbsorptionTable` | writer | |
| T5 | S1–S4 S6 | Trading C: remaining root components (`OBDepthTable`, `CVDTable`, `PersistentWallsTable`, `FootprintLiveTable`, `VwapMultiTable`, `OrderBookChangesTable`, `VolumeProfileTable`, `PriceLevelsTable`, `DepthAlertsPanel`, `OITable`, others with chrome literals) | writer | |
| T6 | S1–S4 S6 | Nautilus components chrome | writer | |
| T7 | S1–S4 S6 | Canvas/SVG chart chrome: `LiquidityHeatmap` (resolved colours, repaint), OHLC and equity charts, Monte Carlo, setup-probability charts | writer | |
| T8 | S5 | Before/after captures per route, rtb-financial-ui-audit, Judgment Day | parent + judges | |
| T9 | S1 | Merge to master and cleanup | parent | |

## Log

- **L1** (owner, verbatim): "toda la web!! ahorita solo el tema/paleta de colores? y luego nos dedicamos a auditar y mejorar todas las demas seccione que faltan? y asi nos concentarmos en terminar de pulir/mejorar/corrgir solo el frontend de generator llm? pues si ya deberiamos commitear, push merge, limpieza si ya terminamos el tema...? si auditaste con rtb-financial-ui-audit: y skill dai del juicio?"
- **L2** Owner accepted the data-colour rule ("si acepto....") and chose audits on the real React.
- **L4** Independent verifier on T1 (bdd0741b vs 5c7d5d88): data tokens byte-identical; focused tests 45/45 green in a clean checkout of bdd0741b. Findings: (a) several Nautilus badges used `--color-focus-ring` (old #3b82f6) as an INFO colour → new data token `--color-info #3b82f6`, those usages move to it (T6); (b) Header wordmark fell to 2,71:1 on indigo text → wordmark uses text tokens; (c) small red data text on row-alt (4,08:1) and selected rows.
- **L5** Parent decision (S4, systemic): instead of per-cell red markers, `--color-row-alt` (zebra rows) becomes `#0D1330` (red ≈ 4,8:1) and the Neural elevated surface gets its own token `--color-surface-2 #18224A` (Generator `elevated` aliases it). Red-marker rule remains only for surface-2/surface-3 and selected/hover wash rows.
- **L6** Parent decision (S3): muted/secondary text used for loading, empty and "no data" states, and chart grids/ticks, is chrome text and follows the new text tokens (old muted #475569 also failed contrast). Status/verdict/info colours are data.
- **L7** Audit findings to resolve in T8: Fleet STOPPED/offline status grey `#64748b` ≈ 3,6:1 on the new panel; small red data text over data-tinted backgrounds in `VolumeAnalysisTable.tsx:328–339` and `TradeActivityTable.tsx:321–335` (pre-existing data rendering, contrast unmeasured); suppressed Nautilus metrics use 0.5 opacity with the info tone (`MetricsGrid.tsx`), contrast to measure.
- **L8** T8 measurement (axe-core 4.10, branch dev server, 11 routes, 1920x1080): colour-contrast failures on every route come from old greys `#475569` (2,24:1) and `#64748b` (3,57:1) still used for low/neutral/dead/no-data/offline/stopped states, disabled controls and header captions. Parent decision: those status values map to the data neutral `#94a3b8` (≈ 7:1), disabled text and captions to the muted/secondary text tokens; tests pinning those greys are updated explicitly. Resolves the Fleet STOPPED item of L7. Non-palette axe findings kept for the later sections audit (S2): missing input labels and select names (Trading, Nautilus), scrollable regions without keyboard focus (Trading), nested interactive buttons (Nautilus), small target sizes (DOM controls).
- **L3** Inventory (rg, non-test files under `frontend/src`): 2.277 lines with hex/rgb literals in 128 files; heaviest: `components/generator` 589 hex lines (out of scope per S7), `components/nautilus` 218, components root (Trading) ~1.100 across ~30 files, `Header.tsx` 49, `pages` 73. 59 literal lines in 13 test files. Many literals are data colours.
