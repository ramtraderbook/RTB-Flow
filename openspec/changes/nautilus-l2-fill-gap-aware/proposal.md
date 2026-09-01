# Proposal: Gap-Aware Native Nautilus L2 Fills

## Intent and Business Value

Add backtest-only `EXPERIMENTAL` `nautilus_l2_fill` so sensitivity uses market-by-price liquidity without overstating data or weakening existing modes.

## Scope

### In Scope
- Feed NautilusTrader 1.227.0 `BookType.L2_MBP` with `OrderBookDelta(s)` from checkpoints and absolute-quantity diffs; enable liquidity consumption and conservative queue position.
- Use an explicit read-only manifest spanning declared project-owned archive and active roots. No discovery, copying, or blind mixing.
- On a gap, CLEAR immediately and suppress matching until checkpoint reseed; never fall back to L1 or trade fills.
- Start fresh execution state per eligible segment. At boundaries cancel/censor orders and exposure without an economic close; aggregate only segment-contained trades.
- Derive eligibility from declared warmup plus a bounded safety margin; report excluded short segments.
- Reuse native orders, brackets, latency, positions, fees, and ledger; preserve existing modes.

### Out of Scope
- Cache, WFO, campaigns, promotion, paper, testnet, live, or LEGACY `backend/` changes beyond its deterministic reconstructor contract.
- `VALIDATED` classification; promotion requires later independent economic evidence.

## Capabilities

### New Capabilities
- `nautilus-l2-fill-replay`: Manifest, segments, native matching, censorship, and audit metadata.

### Modified Capabilities
- `execution`, `ui-operator-contract`, `nautilus-professional-foundation`, `nautilus-ui-advanced-controls`: Replace canonical hard rejection with explicit backtest-only opt-in and no-fallback guardrails.
- `fidelity`, `reporting-honesty`: Define L2-specific proof and sensitivity-only reporting.

## Approach and Proof Chain

Manifest -> checkpoint -> continuous absolute diffs -> native matcher -> segment ledger -> censored report. Gap/reseed, queue/liquidity, boundary, metadata, and regression tests precede replay evidence. The 113-day `$100` bucketed archive is sensitivity-only and cannot seed matching; raw segments are intentionally discontinuous.

## Affected Areas

| Area | Impact |
|---|---|
| `backend_nautilus/backtest/`, `scripts/run_backtest_nautilus.py` | Feed, segments, matching, evidence |
| `backend_nautilus/api/`, `frontend/src/components/nautilus/` | Opt-in and honest status |
| `openspec/specs/`, fidelity gates | Replace rejection; define proof |

## Risks and Dependencies

| Risk | Mitigation |
|---|---|
| Optimistic fills or gap leakage | Conservative queueing; fail closed until reseed; deterministic tests |
| Boundary PnL distortion | Censor exposure; exclude cross-segment trades |
| Corpus ambiguity | Versioned manifest, hashes, source provenance, exclusions |

Depends on NautilusTrader 1.227.0, raw checkpoint/diff schema, and native ledger.

## Rollback

Remove the opt-in and manifest path, restore hard rejection, and retain unchanged compat/`nautilus_trade_fill`; evidence is disposable.

## Success Criteria

- [ ] `GapSafety`: gaps clear the book and produce zero fills before reseed.
- [ ] `SegmentIsolation`: state never crosses boundaries and censored exposure has no synthetic close.
- [ ] `NativeMatching`: replay exercises L2 liquidity and conservative queueing deterministically.
- [ ] `HonestEvidence`: outputs identify sources, exclusions, censored trades, clean duration, fills, regimes, and remain `EXPERIMENTAL`.
- [ ] `Compatibility`: existing compat and `nautilus_trade_fill` regression suites remain unchanged and green.
