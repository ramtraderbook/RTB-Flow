# Archify program architecture diagram

## Objective
Create a source-backed, reproducible high-level architecture diagram of RTB-Flow with Archify.

## Problem and scope
The program has live analytics and separate Nautilus backtest/paper execution paths. A single visual should clarify their relationships without treating the active `backend/` as entirely legacy.

## Constraints
- Use Archify locally; do not upload project code.
- Author the diagram text in Spanish, as explicitly requested by the user. Keep code identifiers and product names unchanged.
- Show only components and relationships supported by current source.

## Tasks
- [x] T1 — Inspect the current runtime architecture and install a local Archify copy. Evidence: source paths and line references collected; `archify doctor` passed at commit `9e35d2b`.
- [x] T2 — Author an Archify architecture specification and deliver a validated HTML diagram. Evidence: 10 source-backed components and 10 relationships; showcase validation passed all 9 checks with 0 errors and 0 warnings. Delivery verified 12 source references at pinned revision `822f91e94aad84b57356ddda169e6b714a3fea42` in `local-only` link mode. Browser check passed containment and readability at 1440×900, 1600×1000, 1920×1080, and 2048×1320; light/dark captures were inspected at 1440×900.
- [x] T3 — Revise the existing Archify diagram in Spanish with a fuller end-to-end explanation. Evidence: 11 source-backed components, 10 relationships, four guided views and three explanatory cards distinguish continuous processing, recording modes, SCREENING versus fresh replay, simulated paper and optional LLM. Showcase validation passed 9/9 checks with 0 errors and 0 warnings. Delivery verified 16 source references at pinned revision `822f91e94aad84b57356ddda169e6b714a3fea42`; automated browser check passed containment and readability at 1440×900, 1600×1000, 1920×1080 and 2048×1320. Light/dark screenshots at 1440×900 were inspected.

## Acceptance criteria
- Primary live market-data path is visible.
- Nautilus backtest/paper path and local stores are distinguished.
- Archify source JSON and standalone HTML are present and reproducible.
- Spanish labels and explanation distinguish continuous, optional, and user-triggered paths without implying screening equals fresh validation.

## Progress and next step
T1, T2 and T3 complete. The revised Spanish-authored diagram has replaced the earlier English version. Archify supports only English and Chinese for viewer-owned controls, so those controls and the document language fallback remain English; the diagram's authored labels, views and cards are Spanish.

## Verification receipts
- Specification SHA-256: `334eab36e0efdef1a4eabc107b5d480e9cbb6d0ee97a885577709a94b56d2c87` (9,829 bytes).
- HTML SHA-256: `97bbaf1ec3055950a489ba7c06ff3096d39cc783e58d8e1ea36f43007935c57c` (813,343 bytes).
- `visual-check` passed; its screenshot and receipt sidecars remain in `docs/` as untracked verification artifacts.
