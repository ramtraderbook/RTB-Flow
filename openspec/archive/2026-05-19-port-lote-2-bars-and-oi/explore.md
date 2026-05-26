# Explore: Fase 2 Lote 2 — NetPositions + OHLCV + BarStats + OpenInterest + Funding

> Backfilled from engram observation #1032 (the explore agent had no Write tool).
> Change (this proposal): `port-lote-2-bars-and-oi` · Original explore change: `port-lote-2-rest-and-bars` · Date: 2026-05-19

## 1. Indicator Summary Table

| Indicator | Source File (lines) | Input Type | Registry Keys | Reset/Window | Data Available | Effort |
|---|---|---|---|---|---|---|
| OHLCV | `general/ohlcv.py` (96) | TradeTick | `ohlcv_{tf}_{open,high,low,close,volume,current}` — 6 keys x 5 TFs = 30 | Bar boundary (period_start_ms) | aggTrades 2026-01-01...2026-03-10 | S |
| BarStats | `general/bar_stats.py` (304) | TradeTick + OI update | `bar_stats_{tf}_{current,last,avg_volume,avg_delta,avg_oi_change,volume_stddev,delta_stddev,vol_vs_avg_pct,delta_vs_avg_pct}` — 9 keys x 5 TFs = 45 | Bar boundary + OI side-channel | aggTrades only; OI partial (2026-02-13+) | M |
| OpenInterest | `general/open_interest.py` (459) | REST polling 60s | `oi_current`, `oi_trend_1h`, `oi_trend_4h`, `oi_change_{1h,4h,day}_pct`, `oi_{high,low}_24h`, `oi_percentile_{24h,week}`, `oi_divergence`, `oi_flush` — 12 keys | Rolling deques (short=30, long=48, week=336) | Parquet 5m snapshots from 2026-02-13 | M |
| NetPositions | `general/net_positions.py` (296) | REST polling 300s | `net_{ls_ratio,long_pct,short_pct,trend_1h,trend_4h,percentile_7d,divergence}` — 7 keys | Rolling deques (short=100, week=168) | NOT downloaded — zero historical data | L |
| Funding | `general/funding.py` (102) | markPrice WS tick | `funding_{rate_current,rate_annualized,next_funding_time,next_funding_countdown_s,direction,trend,hours_in_zone,prev_settlement,avg_recent,history}` — 10 keys | Sampled 30min -> deque(maxlen=48) | NOT downloaded — zero historical data | M |

## 2. How the OLD backtester feeds OI/Funding/Ratios

**OI**: Loaded at replay startup from `data/btcusdt/oi_history/*.parquet` as `{ts_ms: oi_value}`. Injected via `_get_oi_for_period()` at every `on_period_close()`. `BarStatsCalculator.update_oi()` consumes it. This is the ONLY mechanism — side-channel at bar-close, not through `process_trade_sync()`.

**Funding**: NO backtest mechanism. `FundingTracker.update()` never called during replay. Keys stay at defaults.

**NetPositions**: NO backtest mechanism. `poll()` never executes. Keys stay at defaults.

## 3. REST replay options for Nautilus

**Option A: Custom Data via @customdataclass + catalog** — Load parquet into OISnapshot/FundingSnapshot/RatioSnapshot custom data objects with ts_event. Kernel interleaves them time-ordered with TradeTick. Actor subscribes and receives chronologically.
- Pros: fully deterministic; symmetric live/backtest; Nautilus-native
- Cons: infra cost; overkill for OI which is already proven via lookup dict

**Option B: Pre-loaded lookup dict in Actor (proven, matches old backtester)** — Load parquet -> `{timestamp_ms -> value}` dict -> inject at bar-close time. Exact replica of old backtester pattern.
- Pros: trivial; bit-exact match with old backtester; zero new Nautilus API surface
- Cons: not symmetric with live code path; doesn't generalize naturally to funding/ratios

**Option C: Separate OIReplayActor/OIPollingActor publishing custom Data** — One actor produces OISnapshot objects (parquet in backtest, REST in live). Consumer Actor subscribes identically.
- Pros: maximally symmetric; extensible
- Cons: two actors per REST type; high complexity; overkill

**Recommendation**: Option B for OI (proven), Option A for Funding/NetPositions once data downloaded.

## 4. Data Availability Audit

| Data Type | Available | Coverage |
|---|---|---|
| aggTrades | YES | 2026-01-01 to 2026-03-10 (69 days) |
| OI history (5m) | YES | 2026-02-13 to 2026-03-10 (26 days) |
| Funding rate history | NO | Need /fapi/v1/fundingRate download |
| Top Trader Ratios (5m) | NO | Need /futures/data/topLongShortPositionRatio — Binance keeps only ~30 days |

## 5. Split Recommendation: TWO changes

**Change A: port-lote-2a-bar-indicators** -> OHLCV + BarStats — Pure tick + OI side-channel. All data ready. No REST replay design needed. Ship immediately.

**Change B: port-lote-2b-rest-indicators** -> OpenInterest + Funding + NetPositions — REST data replay design. OI has data; Funding/NetPositions need download tooling first. Order: OI -> Funding -> NetPositions.

> **Scope decision (#1033)**: Ramiro chose to fold OI into this lote (now `port-lote-2-bars-and-oi` = OHLCV + BarStats + OpenInterest) and DEFER Funding + NetPositions to forward live recording.

## 6. Red Flags

1. NetPositions `time.time()` wall-clock leak at `net_positions.py:163` — fidelity violation, must fix before porting. (DEFERRED indicator.)
2. `next_funding_countdown_s` is wall-clock-relative — zero it in backtest. (DEFERRED.)
3. Funding `datetime.now()` at line 55 (countdown) — same issue. Safe to zero. (DEFERRED.)
4. **Binance 30-day limit on topLongShortPositionRatio history** — any data before ~2026-04-20 already expired. Real-day parity for NetPositions on existing 69-day dataset is IMPOSSIBLE via API backfill. Must start recording live going forward.
5. OI/NetPositions divergence metrics require price history — Actor must track current price from TradeTick and inject before divergence computation.
6. OI parquet column: replay reads `row.sum_open_interest` — confirm Actor uses same column name.
