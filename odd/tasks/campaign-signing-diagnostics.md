# Campaign signing diagnostics
Follow-up to campaign-optional-fixes, scoped to operator diagnostics.

## Specs
- S1: La pantalla del Lab, al cargar evidencia, sigue mostrando solo "unsigned"; la explicación sale únicamente por la línea de comandos.
- S2: Si la clave de firma no está disponible, el registro del error se reescribe en cada publicación del snapshot (cada medio segundo).
- S3: Otros detalles de robustez del registro de error, poco probables en Windows.

## Tasks
- T1 [S2, S3]: Final-only diagnostic and bounded reader; worker; verified; commit `51605944`.
- T2 [S1]: Surface safe diagnostics through evidence API and UI; worker; verified; commit `51605944`.

## Log
- L1: resuelve: tencias que quedan como información, sin bloquear:
  - La pantalla del Lab, al cargar evidencia, sigue mostrando solo "unsigned"; la explicación sale únicamente por la línea de comandos.
  - Si la clave de firma no está disponible, el registro del error se reescribe en cada publicación del snapshot (cada medio segundo).
  - Otros detalles de robustez del registro de error, poco probables en Windows.
- L2: Preserve trust rules, signing attempts with an available key, mainnet and trading behavior. Use restricted, operator-readable explanations, never arbitrary exception contents in HTTP. Final diagnostics remain bound to exact bytes; diagnostic failure never influences evidence acceptance.
- L3: Independent review caught missing terminal-refusal wiring, mainnet sidecar cleanup, and optional diagnostic metadata blocking evidence path checks. All three corrected and independently reverified. Focused backend 104 passed; evidence UI 13 passed; compatibility comparison 27 HTTP client cases and 4 replay path cases matched baseline. No live/browser E2E, build, publish, or Lab restart. The POSIX directory fsync branch was not run on the Windows host.
- Risk: item 2 (signature evidence and path guards), item 3 (shared API helpers).
