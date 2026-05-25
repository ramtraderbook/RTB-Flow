# Verify Report — Fase 3a: Signal parity (YAMLSignalStrategy)

**Status: PASS** · Verificado por el orquestador con A/B real cross-env (NO rubber-stamp).

**Fecha:** 2026-05-25 · **Branch:** `migrate/nautilus`

## Resultado A/B real (viejo vs nuevo, 2026-03-10, 2.8M trades)
- Mismatch OLD→NEW: **0.00%** (7/7 señales OLD matcheadas, avg_delta 77ms, max 257ms — dentro de ±5s).
- `vwap_session_tap` **byte-idéntico** entre OLD y NEW en t+600s (paridad exacta de indicador + tap timing).
- 18 tests estructurales + 13 unit (registry_bridge + signal_parity) GREEN.
- byte-exact de indicadores intacto (17/17 parity tests).
- Master intacto (`git diff master -- backend/` vacío).

## El A/B de integración encontró 3 bugs reales (que los tests per-indicador NO caçaron)
1. **BUG-1** (fix 63b4486): OHLCVActor publicaba `ohlcv_close` cada tick → solo on_bar.
2. **BUG-2** (fix 15d4fb0): `bar_stats_4h_history` no se publicaba → market mode roto.
3. **BUG-3** (fix 1121389 + 5c9a639): cadencia de evaluación — master evalúa 1x/segmento de 300s (replay.py:919-953), no cada 5s. Fix: eval en on_bar(5min) + startup gate natural.

## Las 2 señales "extra" en NEW — explicadas, NO son bug
Causa raíz con evidencia (engram 1086): el motor viejo tiene un position gate (`engine.py:421-426`: `if self._current_position is not None: break`) que saltea estrategias restantes cuando hay posición abierta. En t+600s y ~t+67200s, otra estrategia abre posición primero y bloquea `vwap_tap_fidelity`. Fase 3a es SOLO señales (sin position management) → evalúa libre → 2 señales extra. **Se eliminan naturalmente en Fase 3b** (que implementa el position gate). NO es divergencia de indicadores ni de timing.

## Hallazgo estratégico para Fase 6
El backtester viejo evalúa cada 300s (coarse), 60x más que el scheduler live (2s). El sistema viejo YA tenía un gap backtest↔live de cadencia. Lo replicamos fiel para el cut-over. En Fase 6 hay que decidir deliberadamente la cadencia de eval en live (engram 1084).

## Lección central
La paridad byte-exact de VALORES por indicador NO garantiza paridad de SEÑALES — la cadencia de evaluación y el timing de disponibilidad importan tanto como los valores. El A/B de integración es lo que lo caça; los tests per-indicador tienen ese punto ciego.

## Veredicto
PASS. Signal parity probada. Las 2 extras son artefacto conocido del scope de 3a (sin posiciones), resuelto en 3b. Safe to archive.
