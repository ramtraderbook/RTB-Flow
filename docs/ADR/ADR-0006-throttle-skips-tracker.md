# ADR-0006 — Throttle de WallActor/StackingActor corta antes de tocar el tracker (desviación SCREENING aceptada)

**Estado:** Accepted
**Fecha:** 2026-07 (JD Round 3, G10)
**Contexto:** `backend_nautilus/indicators/depth/wall_actor.py`, `stacking_actor.py`, `bucket_delta_tracker.py`
**Change:** `nautilus-depth-walls-stacking-screening` (ver `design.md` §ADR-6)
**Trust tier:** SCREENING-only (Cribado — nunca VALIDATED/paper/real hasta fills book-aware "P1.3")

---

## Contexto

`WallActor.on_data()` y `StackingActor.on_data()` aplican un throttle de 0.5s: un `return` temprano
cuando el snapshot entrante cae dentro de la ventana de throttle. Ese `return` corta **ANTES de tocar
cualquier estado** — el snapshot descartado NO se aplica ni parcialmente al tracker.

Para STACKING esto significa que `BucketDeltaTracker.update()` **nunca ve los snapshots saltados**.
Los deltas de liquidez ocurridos entre dos snapshots descartados se COLAPSAN en un único delta "lump"
en la próxima publicación, en vez de resolverse snapshot a snapshot.

El detector STACKING legacy en vivo corre por-tick (~100ms, sin gate de 0.5s) sobre el stream crudo de
trades. Por lo tanto, cuando el feed de entrada llega más rápido que el throttle, la **resolución de
delta acá es más gruesa que en vivo**.

---

## Decisión

Aceptar esta desviación como un tradeoff deliberado de nivel **SCREENING**. El throttle vive donde
vive (short-circuit antes del tracker) por costo/perf; la resolución de delta más gruesa es una
consecuencia asumida, NO un gap silencioso.

### Nota 2026-12 (event-trading-live S4)

El throttle de `LayeringActor` es configurable por estrategia con `evaluation.l2_update_ms`
(100, 200, 300, 400 o 500 ms; solo en `evaluation.mode: interval` y `on_change`). El default sigue
siendo 500 ms (`DEPTH_INDICATOR_THROTTLE_S`) y conserva la comparación float existente byte-idéntica;
con 100 ms se publica cada muestra raw-L2 de 100 ms usando milisegundos enteros. El short-circuit
sigue ocurriendo antes del tracker: con 100 ms no se saltea ninguna muestra de la grilla, pero
cualquier muestra que caiga dentro de una ventana configurada más larga se sigue descartando igual
que antes. `WallActor`, `StackingActor`, `ExhaustionActor` y los actores bucketed conservan su
throttle fijo de 0.5 s; el tier SCREENING-only y la ausencia de promoción no cambian.

Condiciones que hacen esto aceptable:

1. **Trust tier SCREENING-only.** Estos actores solo alimentan el Cribado (filtrar candidatos, "¿genera
   señales?"). Su output nunca promueve una estrategia a VALIDATED/paper/real — eso exige fills
   book-aware ("P1.3", Phase 5), que reemplazarían este path.
2. **Documentado en el código** — el docstring del actor lo declara explícitamente.
3. **La parity contra legacy ya es un chequeo suelto por diseño** (mismo orden de magnitud sobre las
   keys derivadas de deltas), no igualdad exacta — `StackingActor` usa además un umbral z-score-MAD
   adaptativo distinto al legacy estático (ver `test_stacking_parity.py`).

---

## Consecuencias

- La resolución de delta de STACKING/WALLS en backtest Cribado es más gruesa que la del detector legacy
  en vivo cuando el feed supera el throttle de 0.5s. Aceptado para SCREENING.
- Si en el futuro estos detectores se promueven más allá de SCREENING, este short-circuit debe
  revisarse (aplicar el delta al tracker antes de decidir publicar, o mover el throttle a la capa de
  publicación en vez de la de ingesta).

---

## Referencias

- `openspec/changes/nautilus-depth-walls-stacking-screening/design.md` (ADR-6)
- `docs/BACKTEST_INDICATOR_TIERS.md` — sección Módulo 3.2 STACKING (apunta acá)
- `backend_nautilus/indicators/depth/bucket_delta_tracker.py`
