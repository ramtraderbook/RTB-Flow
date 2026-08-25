---
name: create-bitcoin-strategy
description: Orchestrate one bound Bitcoin strategy from Codex to APPROVED_FOR_PAPER or PRODUCT_REJECTED. Project validation, not edge search.
---

# Create Bitcoin Strategy

## Hard Rules

- The purpose is **project validation, not edge search**. One bound candidate ends honestly at `APPROVED_FOR_PAPER` or `PRODUCT_REJECTED`.
- Never edit, replace, or relocate staged YAML.
- After a verified productive WFO failure, use `CodexFallbackBundle` only when the exact fallback-round checkpoint is accepted. Keep `provider=none`; the server owns a maximum four immutable, content- and semantic-distinct candidates and their ordinals.
- Infrastructure failure resumes the same ordinal. Only productive rejection advances. A second round or replenishment must not be requested or admitted.
- `PRODUCTIVE` evidence may commit a terminal. `INJECTED` evidence is test-only; `INFRASTRUCTURE_ERROR` is nonterminal and permits **same-binding recovery**.
- On either terminal, do not generate a replacement, search, retry a gate, approve another candidate, or launch downstream work.
- Historical `CodexFallbackBundle` rows remain readable as non-authoritative compatibility evidence. Their former `provider=none`, maximum four, same ordinal on infrastructure failure, and second round must-not rules do not authorize any post-terminal allocation.

## Stop Condition

On either terminal, report the immutable receipt and stop.

Return operation id, state, status, evidence class, pending checkpoint or terminal receipt, and the explicit statement `downstream_calls=0`.
