# Explore — Lote 4a: vwap + price_levels + footprint

> Backfill del explore INLINE original (engram id 1050, que cubría los 5 indicadores
> de price/levels). Aquí scopeado a los 3 indicadores de Lote 4a. La exploración
> original fue inline (el sub-agente murió por créditos), por eso no había explore.md.

## Contexto

Lote 4a de la Fase 2 (migración a NautilusTrader). Tercer batch de indicadores tras
Lote 3 (Order Flow detectors). Base parcial de `level_rejection` (diferido a post-4b).

**Worktree (write):** `C:\Users\ramir\Desktop\RTB-Flow-nautilus` (branch `migrate/nautilus`)
**Master (read-only):** `C:\Users\ramir\Desktop\RTB-Flow-v1.0`

## Fuentes en master (read-only)

| Indicador | Archivo | Líneas | Clases | Effort |
|---|---|---|---|---|
| VWAP | `backend/indicators/general/vwap.py` | 228 | `VWAPMultiPeriod` + `_VwapTapTracker` | S/M |
| PriceLevels | `backend/indicators/general/price_levels.py` | 444 | `PriceLevelTracker` + `_BreakoutTracker` + `_TapTracker` | M |
| Footprint | `backend/indicators/orderflow/footprint.py` | 629 | `FootprintCalculator` + `NakedVPOCTracker` | L |

## Corrección importante respecto al explore original (id 1050)

El explore original describía `vwap.py` como "VWAPCalculator + VWAPMultiPeriod". **Falso.**
`vwap.py` contiene UNA sola clase pública: `VWAPMultiPeriod`, que YA hace:
- VWAP de sesión intradiaria (reset diario interno por fecha del trade)
- VWAP 1m / 6m / 1y desde klines diarios (deques 30/180/365)
- bandas std de sesión (±1σ, ±2σ)
- tap trackers sobre los 5 niveles de sesión (vwap_session ± bands)

El archivo `vwap_multiperiod.py` (568L, Lote 4b) es un calculador DISTINTO y más rico
(daily/weekly/monthly/semiannual/annual con anchors). NO se solapa con `vwap.py`.
**Lote 4a porta el VWAP de sesión + 1m/6m/1y; Lote 4b porta los anchors multi-período.**

## Hallazgos clave (NO re-investigar)

- **NO wall-clock leaks productivos.** Los matches a `datetime.now()` / `time.time()` son:
  - Comentarios FIDELITY documentando fixes previos.
  - Fallbacks defensivos cuando `ts_ms == 0` (nunca ocurre en replay, que siempre trae sim-time).
  En Nautilus el sim-time viene de `tick.ts_event` / `bar.ts_event`, así que los fallbacks
  quedan como dead-paths inofensivos. Mantenerlos para parity byte-exact.
- **NO deps de depth/DOM.** `footprint:333` `dominant_side` es cálculo de delta, no depth.
- **NO inter-deps de runtime.** Los 3 son calculadores independientes; cada uno seedea de
  klines directo. No se leen entre sí. `naked_vpoc` lo provee `volume_profile` (Lote 4b),
  NO `price_levels` ni `footprint` (footprint tiene su propio `NakedVPOCTracker` interno,
  distinto del de volume_profile).
- **DATA OK.** `data/btcusdt/klines_1m/` tiene 470 días (2025-01-01 → 2026-04-15). >1 año →
  el annual de PriceLevels (365 velas 1D) ES seedeable agregando 1m→1D. Sin bloqueo de datos.

## Patrones de driving (cómo corren en master)

- **VWAP**: `update_trade(trade)` por trade (reset diario interno por `now.date()`),
  `on_daily_close(kline)` al cerrar vela 1D, `get_indicators()` para snapshot.
- **PriceLevels**: `update(price, ts_ms)` por trade (tap + level-crossing del breakout SM),
  `get_breakout_indicators(ts_ms)` por trade (estado tap/breakout), `on_bar_close(tf, close,
  high, low, ts)` por barra cerrada (confirma/rechaza breakout en TF de confirmación).
- **Footprint**: `add_trade(trade)` por trade (acumula bucket vivo por TF),
  `open_period(tf, start_ms)` + `close_period(tf, start)` por barra (el agregador es la
  autoridad del cambio de periodo), `seed_live_bar_from_klines(tf, klines_1m)` al warmup,
  `get_all_indicators(tf)` para snapshot del último cerrado.

## Edits de copia esperados (igual que Lotes previos)

- `from backend.config import TIMEFRAMES` → inline el dict TIMEFRAMES (footprint).
- `get_logger` → `logging.getLogger(__name__)` (ya está así en footprint y price_levels).
- Ningún REST decouple necesario en estos 3 (eso era de vwap_multiperiod → 4b).

## Decisión split (de id 1050)

- **Lote 4a** = vwap + price_levels + footprint (~1300L). ← ESTE
- **Lote 4b** = volume_profile (981L) + vwap_multiperiod (568L) (~1550L, los pesados).
- Razón del split: applies resumibles ante cortes de crédito; volume_profile tiene seed
  multi-source (1d/1h/trade_based 4h/1D/1W) que es el más complejo de todos.

## Desbloqueo de level_rejection

Lote 4a cubre: `footprint VPOC/VAH/VAL` + `vwap_session`.
Falta: `naked_vpoc` (de volume_profile, Lote 4b).
→ `level_rejection` se porta DESPUÉS de 4b.
