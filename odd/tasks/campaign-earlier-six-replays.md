# Earlier-market BTCUSDT Campaign search: at most six native replays
Isolated branch `research/earlier-campaign-six-replays` on `285efdb0`. Separate research, not the fallback of any rejected Campaign.
No production, providers, published changes, holdout scoring, or owner approval without an exact accepted packet.

## Specs

- S1: "pues consiguelo: Campaign operativa sigue bloqueada hasta tener un candidato distinto que supere el Replay y parámetros aprobados para ese YAML exacto. L"
- S2: "Hasta 6 Replays frescos (recomendado)" — "Hasta tres finalistas de menor rotación, con dos tramos cada uno. Cribado solo por actividad; sin tocar holdouts."

## Tasks

- [ ] T1 [S1,S2] Pre-register, freeze and byte-validate six distinct low-turnover hypotheses; exact cache availability and Cribado activity-only shortlist. Route: isolated public evaluator. Commit: pending. Status: in progress.
- [ ] T2 [S1,S2] At most three finalists, maximum six fresh `nautilus_trade_fill` calls across 2 blocks, sequential, no retry or reassignment to new YAMLs. Verify both economic and provenance gates, stop at first qualifying. Commit: pending.
- [ ] T3 [S1,S2] For a verified winner only, create the isolated unapproved Campaign linkage, present exact YAML hash/parameter packet for actual human approval. Otherwise document bounded failure and no downstream. Commit: pending.

## Log

- L1 (user, visual line padding omitted): "pues consiguelo: Campaign operativa sigue bloqueada hasta tener un candidato distinto que supere el Replay y\n parámetros aprobados para ese YAML exacto. L"
- L2 (user): selected "Hasta 6 Replays frescos (recomendado)". The prior bounded cohort is closed: `c6b52e00` recorded VPIN earning 0.76 bps gross against 12.97 bps cost after 70 entries; no modification, re-entry or continuation of any prior rejected hypothesis. 205 contiguous prior daily aggTrades filenames inventoried, not yet an assertion of content or unused market history.
- L3 (pre-registration before scores): BTCUSDT activity discovery 2026-05-01–05-14 inclusive. Native block A 2026-05-18–05-24 and B 2026-06-08–06-14, disjoint from each other and discovery. Prospective Campaign IS 2026-05-01–06-14, OOS 2026-06-15–07-12 strictly reserved, future claim is cohort independence only. No evaluation of August through October or any previously reserved July/August/September dates; do not open any tick files outside a selected block. Auxiliary dated seed inputs cut off at end of each block, funding copy cut by UTC timestamp.
- L4 (pre-registration): Six distinct rules, each leveraging a directed, declared threshold plus higher-TF context. Long/short absorption reversal on percentile >=85, opposite 4h value-area extremes, 1h ADX <25 in RANGE/TRANSITION; long/short ADX<20 range RSI <=24/>=76 inside 4h value area; long whale buy share >=90% above 4h value with 1h ADX>=25; short 5m ROC <= -0.003, 1h MACD histogram <0 with ADX>=25 below 4h value. Snapshot value-area states are not clock-close events. No VWAP rule, trapped longs, VPIN, OI squeeze, hidden CVD or depth. Fixed 333.33 USDT notional, 0.5% stop, 1.8R single full exit, 2h max hold, 60m cooldown, three trades/day, context invalidation on, no trailing. Capital 5000 virtual, leverage 1, taker 0.055%, maker 0.020%, haircut 0.01% per side. Same assumptions across windows.
- L5 (pre-registration): Cribado min 5 distinct booked entries distributed over at least 3 days, daily cap reached on at most a third of active days. Screen only activity and canonical integrity/existence; never read profit metrics for selection. Rank by active days descending, then fewer booked entries (lower rotation tie), then fixed YAML family order (absorption long/short, RSI long/short, whale long, ROC short); shortlist min(3, survivors). No additions after a cutoff. Each A must independently pass before B: ≥3 distinct native booked entries across ≥2 days and strictly positive audited haircut-adjusted net, no liquidation/open boundary excess/unverified funding crossing or unresolved tape sample. Both windows pass and total ≥10 distinct; no cheaper fill assumptions, cache results, or netting losing and winning windows. Reconcile exact YAML/mode/input hashes/fidelity, ledger and sampled fills. No candidate receives owner approval, OOS, WFO or execution as part of research.
