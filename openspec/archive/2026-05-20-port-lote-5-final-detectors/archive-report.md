# Archive Report — Fase 2 Lote 5 (port-lote-5-final-detectors)

**Status: COMPLETE** · Archivado 2026-05-20 · Branch `migrate/nautilus`

## Resumen
Portados level_rejection + oi_signals. **liquidations DIFERIDO a forward** (data en disco = 3 días May 2026, sin overlap con ventana aggTrades Ene-Abr). Cierra TODOS los indicadores tick-based parity-testeables de Fase 2.

## Componentes
| Indicador | Notas |
|---|---|
| OISignalsActor | bar-close; OILookup (Lote 2) + delta del RegistryAdapter; squeeze/alignment/position keys |
| LevelRejectionActor | PRIMER cross-reading; lee footprint vpoc/vah/val + naked_vpoc_nearest + vwap_session del RegistryAdapter; update() per-trade throttle 5s; 6 keys |

## Acceptance — cumplidos
- ✅ oi_signals byte-exact + <1e-9 real-day [2026-02-13+] + squeeze
- ✅ level_rejection byte-exact (6 keys) + real-day + lifecycle + cross-read ordering
- ✅ wall-clock leak tests (ambos)
- ✅ `git diff master -- backend/` vacío

## Tests: 9/9 apply + 9/9 re-run

## Patrón nuevo establecido
**Cross-read entre Actors**: el consumidor (level_rejection) lee del RegistryAdapter compartido los valores que publicaron los productores (footprint, vwap), arma reference_levels y los inyecta al calc. Orden determinístico garantizado por single-thread Nautilus (consumidor registrado después de productores). Reutilizable para cualquier indicador compuesto futuro.

## Diferido a forward
liquidations (665L) — stream forceOrder, sin data overlap. Bucket forward con Funding + NetPositions. Requieren grabación live para acumular data con overlap antes de poder parity-testear.

## HITO — Fase 2 tick-based COMPLETA
**19 indicadores portados** con paridad byte-exact, master intacto:
CVD, Delta, Aggressive, VolumeAnalyzer, TradeActivity, OHLCV, BarStats, OpenInterest, Imbalance, Absorption, Trapped, Sweep, VWAP, PriceLevels, Footprint, VolumeProfile, VwapMultiperiod, LevelRejection, OISignals.

**Restante de Fase 2 (forward-only)**: Funding, NetPositions, liquidations.

**Próximo**: Fase 3 — intérprete YAML (convergence + market_mode + exit_manager) como Nautilus Strategy.
