# Verify Report — Fase 2 Lote 5 (port-lote-5-final-detectors)

**Status: PASS** · 0 CRITICAL · Verificado INLINE por el orquestador.

**Fecha:** 2026-05-20 · **Branch:** `migrate/nautilus`

## Tests
| Suite | Resultado |
|---|---|
| Apply (Lote 5) | 9/9 GREEN |
| Re-run independiente | **9/9 GREEN** (115s) |
| level_rejection synthetic (6 keys) + real-day | byte-exact / <1e-9 |
| **level_rejection cross-read ordering** | GREEN |
| level_rejection lifecycle (proximity/watching/TTL) | GREEN |
| level_rejection wall-clock leak | GREEN |
| oi_signals synthetic + real-day [2026-02-13] | byte-exact / <1e-9 |
| oi_signals squeeze + wall-clock | GREEN |

## Integridad
- Master intacto (`git diff master -- backend/ frontend/` vacío).
- Copy fidelity: level_rejection.py **0 edits**, oi_signals.py solo import TIMEFRAMES.
- Cross-read: Actor lee RegistryAdapter compartido (footprint vpoc/vah/val + naked_vpoc_nearest + vwap_session), orden determinístico single-thread.

## Commits
- `48e8e49` oi_signals + parity tests
- `fa72ae8` level_rejection + cross-read + parity tests

## Findings
- CRITICAL: ninguno.
- WARNING: ninguno material. passive_absorbed siempre False (depth Fase 5, deferido correctamente).
- SUGGESTION: perf real dentro de BacktestEngine en lote futuro.

## Veredicto
PASS. **Cierra todos los indicadores tick-based parity-testeables de Fase 2 (19 portados).** Restante = forward-only (Funding, NetPositions, liquidations).
