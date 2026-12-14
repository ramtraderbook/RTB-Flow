# RTB-MT5 pipeline gap review — 2026-12-09

Scope S2/S3. Source: parent-provided read-only shallow copy `results/mt5-src/`, reported at `dbf753fe`; Flow paths refer to this worktree. Parent fetched and confirmed origin/main. Date-based baseline `50072778c88e5e9941426d9562314916e88780e3` (2026-11-23 16:58:41 -0500), last commit before 2026-11-24 00:00 -0500; ancestor verified. Full reachable inventory including merges follows. The previous port document does not itself pin an MT5 hash.

**Important correction:** MT5 sensitivity is **OAT**, explicitly rejects cross-product (`backend/src/rtb/sensitivity/grid.py:1-18`). The earlier report incorrectly presented cross-product sensitivity as an MT5 feature. MT5's **optimization** grid is the cross-product. Flow master already ships staged optimization (`scripts/run_campaign_optimization.py:13-16,44,117-129`) and distribution-v1 **OAT** (`scripts/run_campaign_sensitivity.py:16,248`; `docs/CAMPAIGN_PIPELINE.md:65`). Do not re-port either as absent.

## Recommended sequence

All estimated sizes concern Campaign/analysis/report integration; none inherently touches the Cribado hashed surface. Any changes to hashed data/actor/replay files or hash-sensitive config require the separate owner authorization. These are research proposals, not financial approvals.

1. **P1 — Campaign fold-selection WFO, L, no inherent hash impact.** MT5 `backend/src/rtb/walkforward/professional.py:148-193,362-444,533-536` confines selection to each train window, tests the selected parameters in the next window, pins the staged shortlist and checkpoints trials/selection/validation. Optional funnel producer `backend/src/rtb/orchestrator/producers.py:2041,2349` integrates it before final OOS. Verdict: aggregate forward profit > 0, profitable-fold fraction >= declared threshold, maximum positive-fold share <= declared limit; any forward fold below min trades is INCONCLUSIVE. Defaults: 10 trades, 0.6 profitable, 0.65 share (`walkforward/config.py:43-67`); a recommendation for eligible M15/M30/H1 history uses four anchored windows, train 545d, forward/step 182d, 10 trades, 0.75 profitable, 0.50 share (`walkforward/policy.py:24-40`). These are MT5 policy examples, **not validated BTC defaults**. Flow Campaign spawns fixed-parameter dual WFO without `--optimize` (`backend_nautilus/campaign/driver.py:1997-2032`); standalone per-fold Optuna exists (`scripts/run_wfo_nautilus.py:136-139`, `backend_nautilus/analysis/wfo/optimizer.py:1-7`). Value: tests selection stability across time rather than merely fixed-parameter stability; preserve train-only selection, purge/embargo, dual exit-model proof and final OOS sealing.
2. **P1 — Neighborhood-aware shortlist/selection, L, no inherent hash impact.** MT5 `backend/src/rtb/optimization/promotion.py:64-123` scores selectable Model1 screening points: normalize axes by frozen bounds, radius 0.5 Euclidean zone, include self, rank by median objective then own objective then canonical parameters; prefer a point with another supported neighbor, otherwise fall back to best available. Further points use farthest normalized distance; if first objective positive, require >= 50% of it; minimum K fails closed. v2 radius/floor fixed 0.5 (`optimization/config.py:298-304,404-408`); Model1 screening is not approval (`optimization/models.py:51`); shortlisted finalists are revalidated in Model4 (`orchestrator/producers.py:1304-1358`). Flow `backend_nautilus/campaign/optimization_policy.py:63-76` chooses baseline plus highest approximate Cribado PnL survivors for up to three fresh Replays, whose objective alone selects the winner (`docs/CAMPAIGN_PIPELINE.md:5-7`). Value: mitigate brittle peaks and increase parameter diversity; do not treat Cribado as performance evidence or widen the owner exception. A Replay-measured zone is safer but needs more fresh runs and honest trial counts.
3. **P2 — Multi-axis joint sensitivity, L, no inherent hash impact.** This is **new research**, not a missing MT5 port. MT5 OAT has baseline + independent perturbations (`sensitivity/grid.py:8-18`); each point uses a terminal backtest, persists result including trades, PnL, PF, drawdown and backtest ID, can resume, and insufficient point trades is inconclusive (`sensitivity/runner.py:129-205`). Its optional distribution-v1 requires positive baseline, profitable-neighbor fraction >= 0.8, median >= 0.5 baseline, P25 > 0; type-7 quantiles (`sensitivity/profile_config.py:26-57`, `campaign/sensitivity_gate.py:310-324`). Flow has the same OAT distribution criterion (`backend_nautilus/campaign/oat_policy.py:50-53,152-153`, `docs/CAMPAIGN_PIPELINE.md:55-65`), not a full sensitivity cross-product. Value: detect parameter interactions OAT misses. Propose bounded fresh IS Replay per joint point, sealed point evidence, resumability and accounting; do not mistake the optimization grid for a sensitivity gate.
4. **P2 — Cross-database prior research accounting, L, no inherent hash impact.** MT5 reads registered external sources via verified SQLite snapshots, looks up the same fingerprint and reports measured count and unverified sources (`backend/src/rtb/flow/prior_sources.py:144-172,175-235`); this is family prior-attempt memory, **not proof** that external grid dispatches are added to the Campaign DSR ledger. MT5 attempt memory counts declared grid sizes and cautions that correlated configurations violate independence (`analytics/sharpe.py:45-65`). Flow ledger derives eligible configurations from same-DB campaigns with same symbol and overlapping IS (`backend_nautilus/campaign/search_cost.py:34-79,131`, `docs/CAMPAIGN_PIPELINE.md:67-73`). Value: expose repeated searches and undercount across isolated databases. Need explicit provenance, duplicate identity and overlap rules, unreadable-source handling, and no OOS leakage; do not blindly sum family counts into DSR.
5. **P2 — Persist stress assumptions, M, no inherent hash impact.** MT5 `backend/src/rtb/robustness/costs.py:1-10,147-185` pins versioned sourced additional spread and swap stress, an economic approximation, not historical reconstruction; declared cost must precede resampling (`robustness/config.py:257-274`). Flow has MC stress and fee/slippage scenarios, but does not persist stress parameters in the current sensitivity artifact (`docs/CAMPAIGN_PIPELINE.md:55`, `docs/STRATEGY_PROMOTION_WORKFLOW.md:301,392-395`). Value: reproducible cost fragility checks; adapt to observed maker/taker fees, funding and calibrated slippage on 24/7 perps, not FX swap or fabricated fill evidence.
6. **P3 — Results dossier, M–L, no inherent hash impact.** MT5 `backend/src/rtb/api/routes/edge_reference.py:64-101` and commits `1931a8df`, `e96caebd`, `acbfeaed` expose optimization, sensitivity and WFO views; Flow has verified performance projection and fold summaries (`docs/CAMPAIGN_PIPELINE.md:35-45`, `backend_nautilus/campaign/performance.py:526-532`). Value: make weak samples, shape and provenance visible; diagnostic only, never promotion.

## DSR, PBO, regime and OOS

Both implementations use per-observation Sharpe, raw skew/kurtosis and PSR Φ((SR−SR*)√(n−1)/√(1−skew·SR+(kurt−1)SR²/4)). Both estimate the selection benchmark with an expected maximum of independent draws and null dispersion √(1/(n−1)), **not empirical cross-trial Sharpe dispersion**: MT5 `backend/src/rtb/analytics/sharpe.py:16-31,200-214,255,379-446`; Flow `backend_nautilus/analysis/stats/dsr.py:170-238`. Their counts/scopes and degenerate handling differ; therefore no assumed numerical equivalence. MT5 explicitly warns correlated grid cells and differing trial sample sizes produce biases of mixed sign (`analytics/sharpe.py:34-65`); Flow requires at least two trials and reports insufficient otherwise (`dsr.py:190-205`). Flow PBO is explicitly non-gating single-config diagnostic, not CSCV (`backend_nautilus/analysis/contracts.py:239-253`). Scoped MT5 Python-source search found no PBO/CSCV implementation or `*pbo*` file: absence is bounded to that search, not a proof over all assets. A multi-configuration PBO is an independent research proposal, not an MT5 port.

No dedicated named bull/bear/regime-stress test was found in the scoped MT5 Python source search; classic WFO's adverse-fold tolerance (`backend/src/rtb/campaign/walk_forward_gate.py:217`) is not a classified regime suite. Both have one-look protection: MT5 `backend/src/rtb/campaign/service.py:1-35`, Flow `docs/CAMPAIGN_PIPELINE.md:19-27`. No OOS superiority is established. Generator is separate: approximate Cribado prefilter cannot rank/approve and Replay is required (`docs/LLM_GENERATOR.md:22-25,959-992`); its save robustness policy defers on absent evidence (`backend/api/generator_routes.py:2494-2567`). Never apply Campaign's shortlist exception to Generator.

MT5 paths above are relative to `results/mt5-src/`; Flow paths are repository-relative. Review is static; no tests, campaigns or market sessions run.

## Complete commit inventory

Command: `git -C C:/Users/Administrator/Desktop/RTB-MT5 log --format="%h %ad %s" --date=short 50072778c88e5e9941426d9562314916e88780e3..dbf753fe` (exit 0, untruncated; newest first; includes merges):

```text
dbf753fe 2026-12-09 Merge pull request #295 from ramtraderbook/docs/deferred-r10-and-release-record
3324284a 2026-12-09 docs(odd): close release 1.2.0 task record
71653b91 2026-12-09 docs(deferred): record fast native engine deferral (R10)
12193e81 2026-12-09 Merge pull request #294 from ramtraderbook/docs/release-1.2.0
a8bd3dca 2026-12-09 docs(odd): record release 1.2.0 task evidence
af38e5ce 2026-12-09 chore(release): bump version to 1.2.0
f307c5d0 2026-12-09 docs: document final-results report UI and align CLAUDE.md with changes since 1.1.0
63ad53d4 2026-12-09 Merge pull request #293 from ramtraderbook/fix/final-results-report-layout
418a7996 2026-12-09 fix(final-results): widen report and repair cramped controls, matrix and tables
d7efd4db 2026-12-09 fix(final-results): apply reference bar widths through CSSOM under CSP
dfdde04a 2026-12-09 Merge pull request #292 from ramtraderbook/feat/final-results-optimization-surface
d77d1e5e 2026-12-09 docs(design): add optimization stage design artboards
1931a8df 2026-12-09 feat(final-results): redesign optimization stage as plateau surface and decision dossier
d6032350 2026-12-09 Merge pull request #291 from ramtraderbook/docs/sensitivity-pro-design
cb3f186c 2026-12-09 docs(design): add sensitivity stage design artboards
58a2704e 2026-12-08 Merge pull request #290 from ramtraderbook/feat/final-results-sensitivity-panel
be4807dc 2026-12-08 Merge branch 'main' into feat/final-results-sensitivity-panel
a2c7ff39 2026-12-08 docs(odd): record sensitivity matrix task evidence
0b6775fe 2026-12-08 Merge pull request #289 from ramtraderbook/feat/final-results-equity-terminal
c5b9d1d0 2026-12-08 docs(design): add equity curve design artboards and prototype engine
cfb7e311 2026-12-08 fix(final-results): keep sensitivity reading visible on narrow screens and group parameter values
871c18f9 2026-12-08 fix(final-results): show unavailable visible trade P/L instead of zero
f9a077f7 2026-12-08 fix(final-results): correct sensitivity matrix intensity, legend, tooltips and narrow layout
ce41fea3 2026-12-08 fix(final-results): separate chart-point and trade readings and endpoint range delta
042ec9a8 2026-12-08 fix(final-results): align equity data window, ruler and stagnation labels after re-audit
8dad87f6 2026-12-08 fix(final-results): equity terminal scales, theme recolor, labels and hit targets from audit
e96caebd 2026-12-08 feat(final-results): add sensitivity stability matrix and KPI header
e354a16f 2026-12-08 feat(final-results): serve sensitivity matrix stylesheet
3e59a8d6 2026-12-08 feat(final-results): direction-aware grouped sensitivity reference table
6e7098ea 2026-12-08 fix(final-results): resolve intraday hover, visible counts and scoped shortcuts in equity terminal
b128f736 2026-12-08 fix(final-results): scope balance tick suppression to the balance scale
3344bc3a 2026-12-08 style(final-results): polish equity terminal rail, axis labels and data window
095695c7 2026-12-08 fix(final-results): restore drawdown percentage, reposition P/L heading and make Z zoom in
80f755aa 2026-12-08 fix(final-results): correct equity terminal ruler, toolbar fit, drawdown pane and stagnation labels
1a0f06b5 2026-12-08 feat(final-results): add ruler, export, fullscreen and keyboard tools to equity terminal
462407d9 2026-12-08 feat(final-results): rank and label equity stagnation periods
b653cf9a 2026-12-08 feat(final-results): add y-axis drag scaling and drawdown bar mode
1ffbb175 2026-12-08 feat(final-results): add equity terminal workspace and chart panes
9f0e4ff3 2026-12-08 feat(report): show evidence provenance in summary reference panels
7aeb9349 2026-12-08 fix(report): address final-results summary UI audit findings
372beee7 2026-12-08 fix(report): project funnel search cost and exact parameter values in final results
d666a1b0 2026-12-08 docs(design): add classic walk-forward design directions
48c4f1d3 2026-12-08 feat(report): place classic walk-forward verdict in overview and pair fold charts
4d7cbcd1 2026-12-08 fix(report): address optimization section UI audit findings
d67486fb 2026-12-08 docs(design): mark optimization grid handoff as delivered
3b81e860 2026-12-08 docs: record parallel multi-terminal deferral and design artboards
40b3b5e8 2026-12-08 docs(config): make v2 the default for new terminal preparation
799855d1 2026-12-08 feat(config): prepare new terminal missions with zone median selection
b37cdf7e 2026-12-08 feat(optimization): report measured grids and select supported finalists
15cdbc17 2026-12-08 docs: forbid manual changes to the shared venv and isolate worktree envs
b383406d 2026-12-08 docs(odd): record final suite evidence
e91582a3 2026-12-08 docs(odd): record visual audit evidence
8ad6f289 2026-12-08 fix(frontend): readable walk-forward recommendations and evidence per visual audit
a6882605 2026-12-08 fix(orchestrator): stop re-emitting the initial in-sample report on funnel re-drives
9452ff78 2026-12-07 docs(odd): record walk-forward validation policy evidence
eb8be349 2026-12-07 docs: document walk-forward policy, funnel trial count and funnel true walk-forward
68c39a2e 2026-12-07 feat(frontend): show and apply funnel true walk-forward recommendation and evidence
91c63cf4 2026-12-07 fix(walkforward): harden funnel true walk-forward authority, budget and policy per judgment day
2dc39df9 2026-12-07 feat(orchestrator): run opt-in true walk-forward in funnel-v1 before final OOS
51dd8873 2026-12-07 feat(frontend): show funnel trial count and deflated significance in dossier
53221d64 2026-12-07 feat(walkforward): add opt-in funnel true walk-forward pin and policy with fail-closed guard
a5c581f7 2026-12-07 feat(frontend): offer recommended walk-forward policy in campaign creation
8286ce26 2026-12-07 feat(search-cost): report funnel trial count and deflated significance as visible evidence
eb73c5e9 2026-12-07 feat(walkforward): add per-timeframe classic walk-forward policy resolver
397cb3a9 2026-12-08 fix(report): keep breakdown labels and trade scroll cue readable on narrow screens
d1a44b44 2026-12-08 fix(report): firmer dark profit/loss colors and readable breakdown chart labels
a0c9589f 2026-12-07 fix(orchestrator): keep the profile-bound Model1 dispatcher transparent to introspection
a804cfe7 2026-12-07 fix(orchestrator): refuse conflicting Model1 account requests and keep historical replay errors
05aea835 2026-12-07 fix(orchestrator): dispatch Model1 backtests with the campaign profile account
2e6d9f0f 2026-12-07 feat(report): add equity curve, results breakdowns and trade list to final-results rail
6bfbe778 2026-12-07 docs(deferred): record reoptimizing walk-forward, WF matrix and M1 currency gap
feee5629 2026-12-07 fix(report): keep walk-forward chart labels at body text size
9f22de15 2026-12-07 fix(report): make walk-forward chart and fold table legible on desktop and mobile
e34cd525 2026-12-07 fix(report): link walk-forward chart, currency and dates to persisted fold identity
87b0aa84 2026-12-07 fix(report): keep unlinked walk-forward folds visible and label drawdown percent truthfully
acbfeaed 2026-12-07 feat(report): enrich classic walk-forward section with fold table, consistency stats and cumulative chart
e127977e 2026-12-07 docs(readme): recapture report index and sensitivity screenshots in dark theme
6d8bb586 2026-12-07 docs(readme): recapture pipeline diagram screenshots in dark theme
59525adf 2026-12-07 Merge remote-tracking branch 'origin/main' into fix/evidence-precision
9df65d01 2026-12-07 docs(design): keep edge reference redesign directions
d5397d2d 2026-12-07 fix(report): keep full recorded precision in expanded evidence
a40a612d 2026-12-07 docs(diagrams): refresh pipeline atlas, add interactive module explorer and update README
84702eb1 2026-12-07 docs(odd): record final-results polish audit and verdict
dfe43ff7 2026-12-07 fix(report): resolve re-audit findings on wrapping, labels and decimals
cd1277d6 2026-12-07 fix(report): remove duplicated disclaimers, labels and headline metrics
70c5711f 2026-12-07 fix(report): fold technical notes, align stat cards and add rail scroll cues
d18aa1b1 2026-12-07 fix(report): unify human number formats and group currency caveats
0b78f4a7 2026-12-07 fix(report): separate currency caveats from values and unify catalogue money
1cd21635 2026-12-07 fix(report): make the Monte Carlo band chart fill its card
4a52ec35 2026-12-07 docs(odd): record redesign Judgment Day verdict
995da935 2026-12-07 feat(report): add sensitivity and Monte Carlo views to the Resumen stage
c1d76701 2026-12-07 feat(report): redesign edge reference panels as compact unified tables
4a0e222a 2026-12-07 Merge remote-tracking branch 'origin/main'
9a0fb5b4 2026-12-07 feat(research): add EA31337 Stochastic EA, preflight tests, and run closures
da271ed0 2026-12-07 fix(process-inventory): retry transient PowerShell thread-start failures
6f3eed5d 2026-12-06 docs(odd): trim trailing blank line
9e836ab8 2026-12-06 fix(analytics): fail closed on malformed sessions and ambiguous bar counts
cb933bfe 2026-12-06 fix(analytics): correct trade metric sessions, months and positions
db5d6171 2026-12-06 fix(report): qualify Resumen runs, capital and neutral drawdown deltas
1a4b9a5e 2026-12-06 fix(storage): harden post-commit callbacks and operational backups
bd8cea1a 2026-12-06 fix(storage): keep trade metrics context fresh without upgrade regressions
b9ddcbff 2026-12-06 docs(odd): track judgment day follow-ups
d291847d 2026-12-06 fix(storage): correct trade metrics inputs and bump formula to v3
099bd0ba 2026-12-06 Merge branch 'main' into feat/edge-reference-sheet
eba277b3 2026-12-06 fix(report): polish edge reference panels and use observed integer quantiles
8d1b7b31 2026-12-06 feat(report): show edge reference tables in final-results stages
1a1d7028 2026-12-06 feat(api): expose read-only edge reference for final results
0cb13bbc 2026-12-06 feat(sensitivity): add read-only Original/Median reference table
bb9c8493 2026-12-06 feat(robustness): add read-only SQX-style Monte Carlo reference table
1e5b9965 2026-12-06 fix(report): restore sign colors and polish the Resumen summary
e957e605 2026-12-06 docs(odd): record run trade metrics verification and decisions
1c15d026 2026-12-06 fix(storage): enforce positive trade metrics ids across upgrades
595f0891 2026-12-06 fix(storage): close trade metrics write-once and hot-journal gaps
31817808 2026-12-06 feat(report): dense Resumen summary with IS, OOS and comparison
9ace18b1 2026-12-06 feat(report): add Resumen stage scaffold to the final-results rail
9af684b0 2026-12-06 feat(api): expose per-run trade metrics
c4c47cd2 2026-12-06 feat(storage): backfill trade metrics through verified upgrade paths
93e70f67 2026-12-06 feat(storage): compute trade metrics after ingest commit
f1ed53b4 2026-12-06 feat(storage): add write-once derived trade metrics table
5e37f9ba 2026-12-06 feat(analytics): add per-run trade metrics
1a58b1a4 2026-12-06 docs(odd): track run trade metrics feature
5a99308b 2026-12-06 chore(release): prepare 1.1.0
2faeb6a1 2026-12-06 test: isolate capture and mission tests from host terminals and prior sources
5bb519ec 2026-12-06 feat: add EA31337 Pinbar research EA and record M15/H1 runs
aed20780 2026-12-06 fix(report): resolve review findings on stage panels
ff103c11 2026-12-06 fix(report): use the resolved IS run in the combined period view
092b481a 2026-12-06 feat(report): design narrow-screen stage bar
e0b80bdf 2026-12-06 fix(report): keep stage rail and phase selector in sync
8854072d 2026-12-06 docs(odd): track final-results stage panels follow-ups
4c249b71 2026-12-05 feat(report): left stage rail with one panel per stage
e965f986 2026-12-05 feat(report): compact final-results notes and chart stats
6455d2d3 2026-12-05 docs(readme): add modules and phases guide with atlas and sensitivity screenshots
33eb68fc 2026-12-05 docs(diagrams): refresh pipeline atlas for positive-inconclusive, creation pins, modes and library source
b92963a3 2026-12-04 test: verify DEMA report membership and record H1 batch outcomes
de17e787 2026-12-04 docs: record EA31337 DEMA task commits
3dd892d7 2026-12-04 feat: add EA31337 DEMA research EA and record EURUSD M15/H1 runs
4b160be7 2026-12-04 Merge branch 'fix/cross-mission-prior-attempts'
aee4f0db 2026-12-04 docs: record EA31337 MFI research runs and closure
4ad3cd67 2026-12-03 fix: name confirmed prior matches first in stop reasons
fd32e2e7 2026-12-03 fix: keep legacy runner path defaults and bound prior stop reasons
4163893a 2026-12-03 fix: harden cross-mission prior-attempt policy and sources
9d72b37e 2026-12-03 fix: fail closed on unresolved prior-attempt sources
0c3268a0 2026-12-03 feat: check prior attempts across isolated mission databases
c4eeea1b 2026-12-03 docs: record XAUUSD H1 outcome and close cross-asset batch
a4de4f5a 2026-12-03 docs: record tester fix and XAUUSD rerun
d3684403 2026-12-03 fix(tester): retry transient terminal IPC failures in market-data reads
27a0ec05 2026-12-03 docs: record XAUUSD H1 repeated M1 probe failure
784b57b9 2026-12-03 docs: record XAUUSD H1 technical stop
834b73d1 2026-12-03 docs: record XAUUSD spread ceiling decision
a5b0bac8 2026-12-03 docs: record EA31337 RSI H1 cross-asset outcomes
3292d190 2026-12-02 docs: record EA31337 RSI H1 asset batch technical stops
1ca3ef73 2026-12-02 docs: record EA31337 RSI EURUSD H1 outcome
e6a799d7 2026-12-02 docs: record EA31337 RSI EURUSD M15 outcome
8cd80d76 2026-12-02 fix: declare admissible sensitivity bounds for RSI research EA
f3814760 2026-12-02 fix: emit reserved RSI diagnostics and robust acceptance examples
f2cd5c5a 2026-12-02 feat: add portable EA31337-style RSI research EA
90eb634c 2026-12-02 docs: record sessionbreak M15 cross-market outcomes
0d8947f9 2026-12-01 docs: record sessionbreak EURUSD M15 and H1 outcomes
bc9a099a 2026-12-01 feat: add chart-relative Asian range breakout research EA
7af34f16 2026-12-01 docs: record approved sessionbreak research protocol
6e0efbc7 2026-12-01 docs: close isolated FRC-05 browser verification
7fedc8ae 2026-11-30 fix(privacy): run the pre-push tree scan as a plain script, not pytest
a020007d 2026-11-30 test: isolate drive admission tests from the real research terminal
43976318 2026-11-30 docs(research): index EA10 and EA13 sources
ca7bb36c 2026-11-30 docs(research): record EA13 hastoch multi-asset H1/H4 evaluation
209a031a 2026-11-30 docs(research): record EA13 hastoch EURUSD M15/H1 evaluation
81ad9ff3 2026-11-30 fix(strategies): admit EA13 StochLevel grid and sensitivity neighbours
1cb1cc7d 2026-11-30 fix(strategies): centre EA13 MinCounterBars default on the approved grid
d3f82e6f 2026-11-30 feat(strategies): add portable EA13 hastoch source
f82e2af2 2026-11-30 docs(odd): record the cleanup, Judgment Day outcome and test isolation finding
49c5d2fd 2026-11-30 docs(backtesting): keep current behaviour in section 11 and archive its delivery status
5268f99d 2026-11-30 docs: fix stale and contradictory statements found by Judgment Day
ee122463 2026-11-30 fix(privacy): scan the commits being pushed, not only the working tree
6a2e1527 2026-11-30 docs: current-reference sensitivity, config and strategy READMEs; archive completed proof
5b5b7ad8 2026-11-30 docs(report): reduce the report README to current contracts
55ad03f3 2026-11-30 docs(deferred-work): list only open deferrals and archive closed items
cfe77e68 2026-11-30 docs(roadmap): keep a current 1.0.0 index and archive the delivery history
00864462 2026-11-30 chore(repo): archive unused strategy declarations and describe the diagram sources
87fe3856 2026-11-30 chore(privacy): add a pre-push hook that runs the privacy test
b4f0092b 2026-11-30 docs(research): record EA10 rsi2 multi-asset H1/H4 evaluation
1b8e5b77 2026-11-30 docs(research): record EA10 rsi2 EURUSD evaluation
92dea5ca 2026-11-30 fix(strategies): make EA10 no-trade examples discriminating
ba94ad6e 2026-11-30 feat(strategies): add portable EA10 rsi2 source
f5722393 2026-11-30 docs: record the 1.0.0 release, index EA11 source and fix archived links
414a163e 2026-11-30 chore(repo): merge EA11 bbrevert research
81e30e40 2026-11-30 docs(odd): record EA catalogue summary loading work
8ba9ac93 2026-11-30 chore(repo): ignore machine-local agent tooling and scratch output
9af4f35e 2026-11-29 chore(release): date the 1.0.0 changelog entry
b6e48ac9 2026-11-29 docs(research): record EA11 XAUUSD M15 evaluation
b3a09a9a 2026-11-29 docs(release): record public repository publication
9085b485 2026-11-29 docs(contributing): document the public privacy rules
428eb88f 2026-11-29 test(privacy): guard tracked text against machine-specific private data
46840b40 2026-11-29 docs(research): record EA11 four-asset M15 batch
12ee83c1 2026-11-29 docs(research): record EA11 bbrevert EURUSD evaluation
d46f9363 2026-11-29 docs(release): record final local verification
7f0d07ba 2026-11-29 test(e2e): keep the default browser gate independent of report servers
eb5067da 2026-11-29 fix(strategies): freeze EA11 ADX regime threshold
039b8a8a 2026-11-29 docs(privacy): remove private repository references and index EA09 source
31d459b4 2026-11-29 test(release): align migration, catalogue and browser checks with current contracts
534758e7 2026-11-29 Merge commit 'b064c7bd' into docs/public-release-1.0
4e82f6da 2026-11-29 feat(strategies): add portable EA11 bbrevert source
b064c7bd 2026-11-29 docs(research): record EA09 failbreak V0 six-RUN evaluation
969dedaa 2026-11-29 fix(strategies): make EA09 trend-block examples single-sided
9fa1ecaf 2026-11-29 feat(strategies): add portable EA09 failbreak V0 source
01ceea95 2026-11-29 chore(privacy): sanitize merged research records
ddeb443d 2026-11-29 Merge branch 'main' into docs/public-release-1.0
71c788fa 2026-11-29 chore(repo): merge EA08 setforget research
e77089a6 2026-11-29 docs(research): close EA08 setforget evaluation and delivery evidence
02c5c821 2026-11-29 docs(release): record second judgment follow-up
3fd10f52 2026-11-29 docs(research): link measured revisions and clarify source limitations
9220ad22 2026-11-29 docs(research): record pre-existing library preflight failure on main
91190f43 2026-11-29 docs(catalogue): describe inline EA qualifications
30452b56 2026-11-29 fix(frontend): show EA qualifications directly in the catalogue
0e5f31da 2026-11-29 chore(repo): integrate verified strategy catalogue caches
ad7f3a26 2026-11-29 fix(kernel): preserve strict STOP identity alongside tester LIMIT proofs
8f189486 2026-11-29 fix(strategy-library): bind schema validation to the SQLite snapshot
394a8c7b 2026-11-29 docs(research): record EA08 mainline delivery gate
bc3c0f7d 2026-11-29 docs(testing): record final LIMIT cancellation evidence
9b53dce2 2026-11-29 fix(kernel): settle the last verified tester LIMIT cancellation
20679b0f 2026-11-29 docs(performance): record verified live catalogue latency
60bbd557 2026-11-29 docs: restore the documented local quality gates
cc36c012 2026-11-29 docs(release): record follow-up fixes after judgment day
15247992 2026-11-29 docs(research): link every result to its EA source and correct README claims
5d6d6701 2026-11-29 docs(claude): restore current operator, pipeline and kernel rules lost in the rewrite
2466aff3 2026-11-29 chore(privacy): drop session ids, hostname and credential account from records
c6801d9c 2026-11-29 fix(strategy-library): keep origin schema reuse across WAL index updates
3cfc6d5d 2026-11-29 chore(privacy): remove operator name and broker legal identity from records
5cf7c0d4 2026-11-29 docs(release): record public release readiness evidence
2f6a327f 2026-11-29 docs(claude): rewrite CLAUDE.md as a lean current guide and archive its history
3d51aa2b 2026-11-29 chore(release): prepare 1.0.0 with AGPL-3.0, changelog and public README
05206a8c 2026-11-29 docs(research): add public results ledger from the final-results catalogue
d07c2a93 2026-11-29 fix(strategy-library): refuse cached durable loads whose records became unreadable
da6f3615 2026-11-29 docs: archive completed records and add documentation index
46076a71 2026-11-29 chore(privacy): sanitize broker, account and workstation details
ecb18fc2 2026-11-29 docs(release): track public release readiness
406368a6 2026-11-29 perf(strategy-library): reuse unchanged durable version loads
7c582dea 2026-11-29 perf(strategy-library): reuse unchanged origin schema checks
c6f4e349 2026-11-29 fix(strategy-library): restore catalogue and test block positions
04e188ae 2026-11-29 fix(strategy-library): authenticate reused LIMIT targets by their selected bake at dispatch
47ff9657 2026-11-29 revert(kernel): keep the minted kernel bytes; volume identity stays absolute
0d53bd45 2026-11-29 fix(research): pin the selected LIMIT bake in post-mint grants and bound volume identity relatively
c3ddd2e0 2026-11-29 feat(research): qualify minted LIMIT versions and keep reused targets native
ef0dc210 2026-11-29 fix(orchestrator): read the minted LIMIT code digest from the design row
e18c569b 2026-11-29 fix(kernel): settle server-cancelled unexecuted tester LIMITs as no-fill
ed04c20f 2026-11-29 feat(kernel): annotate LIMIT terminal settlement refusals for diagnostics
3ee1fb9f 2026-11-29 fix(kernel): compare pending LIMIT volumes within broker fixed-point precision
b1ab3d60 2026-11-28 feat(research): admit audited LIMIT and publish verified provenance
36c1fd05 2026-11-28 feat(flow): require sealed baked LIMIT diagnostics before mint
62e03499 2026-11-28 fix(storage): recheck the compound generation seed authority
b0c0ca22 2026-11-28 feat(orchestrator): enforce mandatory LIMIT proof on driver entry
ac1c41b5 2026-11-28 feat(orchestrator): verify selected LIMIT generation artifacts
63e1bed3 2026-11-28 feat(orchestrator): carry the LIMIT pin through owned producers
500630dd 2026-11-28 feat(flow): verify the exact baked LIMIT source
813e0b9e 2026-11-28 fix(tester): bind LIMIT dispatch namespace to the verified binary
73a438a3 2026-11-28 feat(flow): enforce LIMIT proof in pre-mint verification
ae8604f8 2026-11-28 feat(flow): isolate static inspection for bound LIMIT verification
1d5003b2 2026-11-28 feat(flow): bind the private LIMIT selector to authored lifecycle
3476ac85 2026-11-28 test(strategy): verify controlled EA08 signal decisions
a56c6520 2026-11-28 feat(strategy): author portable tester-only EA08 setforget
1dfff861 2026-11-28 fix(kernel): size tester LIMIT admission by projected loss
f1355a3a 2026-11-28 feat(flow): carry mandatory LIMIT completion through native adapters
d05d22ca 2026-11-28 feat(flow): bind authored LIMIT builds in an isolated receipt version
d9f180ab 2026-11-28 test(kernel): prove sealed LIMIT expiry in H1 with Model4 requested
f5fc3fcf 2026-11-28 feat(flow): bind tester LIMIT declarations to exact authored source
3b28c186 2026-11-28 feat(kernel): authenticate tester LIMIT settlement before sealing results
658a1818 2026-11-28 feat(kernel): arm LIMIT expiry on the fourth observed bar
a2635902 2026-11-28 feat(kernel): prepare checked GTC LIMIT placement
74696e51 2026-11-28 feat(kernel): record LIMIT arming intents without enabling dispatch
373c3a70 2026-11-28 feat(kernel): distinguish tester LIMIT intents from legacy STOP intents
b8b6a8a6 2026-11-28 feat(kernel): prepare no-replace tester LIMIT completion seals
5e4c9fb1 2026-11-28 feat(tester): bind LIMIT mode to program-owned tester inputs
6d7afd6c 2026-11-28 feat(tester): refuse LIMIT reports without a matching completion seal
a7ca8883 2026-11-28 test(kernel): prove tester-only limit expiry across session gaps
f611d93f 2026-11-28 chore(repo): merge EA07 NR7 research
ed2df308 2026-11-28 docs(research): record verified EA07 NR7 evaluations
c8188f6d 2026-11-28 feat(research): expose NR7 semantic verification observations
9dfe0ac0 2026-11-28 feat(research): expose bounded NR7 stop sensitivity
66b94633 2026-11-28 feat(research): prepare EA07 NR7 source with H1 mode
b6ec72fc 2026-11-28 fix(strategy-library): keep valid origins beyond stale references
a8c2eb97 2026-11-28 perf(strategy-library): open EA qualification on demand
0bb7546e 2026-11-28 perf(strategy-library): defer proof behind compact catalogue reads
1cd616d0 2026-11-27 docs(research): close EA06 squeeze revision one evaluations
c13a8ea7 2026-11-27 feat(research): record channel retest trials and V2 strategy
eb859100 2026-11-26 docs(odd): record donchian-breakout-ema-regime rev1 four-asset H1 RUN closures
1e8b5e15 2026-11-25 docs(odd): record donchian-breakout-ema-regime rev1 EURUSD M15/H1 RUN closures
14101147 2026-11-25 docs(odd): close trendpull-ema21-pullback topic
923047be 2026-11-25 docs(odd): close emacross-ema100-bias topic
0c2ba27d 2026-11-25 docs(odd): record emacross-ema100-bias rev1 RUN closures across five assets
5c2e4b61 2026-11-24 docs(odd): record ict-sweep-mss-fvg rev1/rev2 RUN closures across five assets
```
