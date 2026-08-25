# Proposal: Codex Strategy to Paper Approval

## Intent

Validate and correct the Codex-to-Campaign product path, not search for trading edge. A content-bound Bitcoin strategy MUST traverse the real authorities and finish with an honest terminal verdict: `APPROVED_FOR_PAPER` only when evidence passes every gate, otherwise `PRODUCT_REJECTED`. Either verdict demonstrates the engineering objective when defects are corrected and downstream calls remain zero.

## Scope

### In Scope
- Restart-safe strategy persistence and executable-economics preflight.
- Full-IS cached SCREENING plus cache-free Fresh selected by `screening-signal-trailing-7d/v1`.
- Observational checkpoints and complete sealed-window replay after interruption.
- Real bounded Campaign evidence with unchanged gates.
- Durable terminal approval or product rejection with no-launch guards.
- Correction of product defects exposed before the terminal verdict.

### Out of Scope
- Paper/Testnet/Mainnet launch or capital deployment.
- SCREENING or bounded evidence represented as full-IS performance proof.
- Generating another candidate after a real terminal verdict to force approval.
- Relaxing, bypassing, or reinterpreting failed gates.

## Capabilities

### New Capabilities
- `codex-strategy-paper-approval`: productive orchestration ending honestly at approval or rejection without launch.

### Modified Capabilities
- `strategy-authoring-frontend`: admit a content-bound executable P0-5 candidate.
- `campaign-persistence`: preserve Generator, Fresh, Campaign, terminal-verdict, and downstream-call lineage.

## Approach

Compose Generator, Nautilus, and Campaign without trusting partial state. Execute real cached SCREENING, independent Fresh, and bounded Campaign gates. Operational failures MAY resume the same bound operation after product defects are corrected; they MUST NOT substitute candidates or manufacture evidence. The first productive gate verdict seals `APPROVED_FOR_PAPER` or `PRODUCT_REJECTED`. LEGACY `backend/` remains the Generator boundary; execution remains CANONICAL `backend_nautilus/`. Verdicts exclude wall-clock inputs.

## Affected Areas

| Area | Impact | Description |
|---|---|---|
| repo skill | Modified | Terminal workflow contract |
| `backend/generator/` | Modified | Candidate admission |
| `backend_nautilus/` | Modified | Evidence and terminal lineage |
| `scripts/` | Modified | Productive invocation |

## Risks

| Risk | Likelihood | Mitigation |
|---|---|---|
| Rejection mistaken for product failure | High | Separate engineering acceptance from strategy verdict |
| Approval forced by retries | High | Seal first productive verdict |
| Accidental launch | High | Structural guards and negative tests |

## Rollback Plan

Disable orchestration while retaining append-only evidence; P0-5 stops at `VALIDATED`. Revert additive code without deleting terminal history.

## Dependencies

- P0-5, Nautilus, cache, instrument rules, and historical-price authorities.

## Success Criteria

- [ ] One productive run ends at `APPROVED_FOR_PAPER` or `PRODUCT_REJECTED`.
- [ ] Approval exists only when unchanged gates authorize it.
- [ ] Exposed product defects are corrected and verification passes.
- [ ] No candidate search follows the terminal verdict.
- [ ] Downstream launch calls remain zero.
