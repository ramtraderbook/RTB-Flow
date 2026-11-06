# Passive absorption and pay movement — Replay
Implement two independent raw-L2 Replay actors without changing existing SAT semantics.
Base: 6e93c2da2f34c64d35d6a2f809eb3996abcbd7fe. Branch: feat/depth-passive-pay-replay. Registration remains cache-authorization gated.

## Specs
- S1 — Original request: "porque no seguimos migrando lo que faltw del modulo 3.2?"
- S2 — Authorization question: "¿Autorizás implementar el siguiente bloque: absorción pasiva y pay_movement para Replay Nautilus, manteniendo SCREENING-only y el bloqueo live? La integración en archivos hasheados quedará sujeta al permiso específico de cache." Selected: "Sí, implementar ese bloque" (`authorize_passive_absorption_pay_movement_replay_block`). Selected description: "Código, tests y documentación; sin deploy, trading ni cambios hasheados hasta recibir su autorización específica."
- S3 — Signal contract question: "Para las cinco claves passive_absorption_*, ¿qué correlación de trades autorizás? En ambos casos se preservan los sat_on_* existentes y los umbrales Legacy: 0,5 BTC por actualización calificante, tolerancia de cantidad del 10% y caducidad tras más de 30 segundos sin actualización calificante." Selected: "Precio exacto y lado (recomendado)" (`authorize_passive_exact_price_aggressor_side`). Selected description: "Usar la atribución del RawBookTracker. Evita asignar volumen al lado contrario; documentar que no es equivalencia exacta con Legacy."

## Tasks
- T1 | S1-S3 | in_progress | route: two concurrent bounded writers, independent PassiveAbsorption and PayMovement actor/test/doc units (>100 lines each, disjoint paths); parent seam/self-check assessment | commit: pending, separate behavior slices
- T2 | S2 | blocked | route: parent read-only current-cache preflight and exact owner authorization before any hashed integration; waits for owner cache permission | commit: pending gate evidence
- T3 | S1-S3 | pending | route: parent inline planner/builder/key ownership, coverage and unconditional live rejection integration after T2; no live activation | commit: pending integration slice
- T4 | S1-S3 | pending | route: risk-gated independent verification, bounded aggregate/native delivery checks and documentation closure; no build or full-suite claims | commit: pending closure slice

## Implementation boundaries
- T1 passive surfaces: `backend_nautilus/indicators/depth/passive_absorption_actor.py`, `backend_nautilus/tests/test_passive_absorption_actor.py`, `docs/NAUTILUS_RAW_PASSIVE_ABSORPTION.md`; excluded temporary state only under `tmp/depth-passive-pay/passive/`.
- T1 pay surfaces: `backend_nautilus/indicators/depth/pay_movement_actor.py`, `backend_nautilus/tests/test_pay_movement_actor.py`, `docs/NAUTILUS_RAW_PAY_MOVEMENT.md`; excluded temporary state only under `tmp/depth-passive-pay/pay/`.
- Workers do not edit this tracker, shared helpers, Legacy code, existing actors/tests, planner/builder, coverage, live runner or other documentation. No commits, installs, external scratch or production/data access.
- Reuse existing `RawBookTracker` validation, event-time attribution, gap/reseed/overflow behavior; follow existing raw actor subscriptions/lifecycle and values-only `RegistryAdapter` public interface. No global clock monkeypatching or wall-clock-derived detector output.
- Passive owns exactly `passive_absorption_active`, `passive_absorption_levels`, `passive_absorption_volume_bid`, `passive_absorption_volume_ask`, `passive_absorption_direction`. All `sat_on_*` remain untouched. Preserve other Legacy rules; S3 explicitly changes trade attribution only.
- Pay owns exactly `pay_up_detected`, `pay_up_last`, `pay_up_count_5m`, `pay_down_detected`, `pay_down_last`, `pay_down_count_5m`, `pay_movement_direction`. Derive precise matching, boundary, duplicate and expiry rules from existing `PayMovementDetector`, not generic prefix labels.
- Standalone actor completion is not Replay registration, CLI acceptance, live startup, calibrated fills, PnL validation or promotion. Preserve legacy semantics/thresholds except the explicit S3 attribution change and necessary exchange-time substitution.
- Existing `.venv-nautilus/Scripts/python.exe` only; synthetic in-memory data, bounded local isolated HOME/TMP/APPDATA, no bytecode or pytest cache. Behavioral RED then GREEN; setup/import errors do not count as RED. No network, real sessions, archive/cache reads by workers, builds or dependency changes.
- Forecast: approximately 700-1100 authored lines across two actor units, integration and docs/checks. Cached delivery strategy: auto-chain / feature-branch-chain; one coherent behavior per roughly400-line slice (advisory, never omit tests or minify). No push/merge is included in the current work plan.
- Prospective risk: item4 for multi-stream callback state/serialization; later integration may also touch items2/3. Existing configured verifier was previously unusable under bounded in-project scratch constraints; report unavailable proof rather than repeating full-copy attempts or changing global definitions.

## Log
- L1 — User request verbatim: "porque no seguimos migrando lo que faltw del modulo 3.2?"
- L2 — Owner answered S2 with "Sí, implementar ese bloque" (`authorize_passive_absorption_pay_movement_replay_block`).
- L3 — Read-only explorer `mw51khx2-19-cy87` mapped independent actors and SAT ownership collision. Parent spot-check confirmed five distinct passive keys, seven actual pay keys, exact-side attribution difference and unchanged existing SAT owner. Explorer's claim of strictly increasing trade timestamps was corrected: RawBookTracker compares trades with the last snapshot, not the prior trade.
- L4 — Owner answered S3 with "Precio exacto y lado (recomendado)" (`authorize_passive_exact_price_aggressor_side`). No source changes preceded this choice. New feature branch created from clean master6e93c2d; former funding/depth feature remains closed.
