# Exploration: Port CVD to NautilusTrader as Pilot Indicator

> Backfilled from engram `sdd/port-cvd-nautilus/explore` (obs #1016).

## 1. Sistema viejo — Cómo funciona CVD hoy

**Archivo core:** `backend/indicators/orderflow/cvd.py` — clase `CVDCalculator`

**Dependencias:** Ninguna en Delta. CVD es independiente; acumula su propio delta `buy - sell` trade-by-trade. Delta y CVD comparten la misma lógica de acumulación pero son instancias separadas con historia independiente.

**Ciclo de vida de un trade:**
1. `process_trade_sync(trade)` en `OrderFlowModule` → `self.cvd.add_trade(trade)`
2. `add_trade` suma/resta `qty` al `_cvd[tf]` de TODOS los timeframes simultáneamente
3. Al cierre de barra: `on_period_close_sync(tf)` → `self.cvd.close_period(tf, period_start)` → snapshot en `_history[tf]`
4. `_update_period_indicators(tf)` → `self.cvd.get_all_indicators(tf)` → publica en el registro interno del módulo (`self._set(k, v)`)

**Keys publicadas al registry (por TF, ejemplo "5m"):**
- `cvd_5m` — running total
- `cvd_change_5m` — delta de la última barra cerrada
- `cvd_direction_5m` — RISING / FALLING / FLAT (últimas 3 barras)
- `cvd_divergence_5m` — BULLISH / BEARISH / None
- `cvd_divergence_5m_bars_ago` — int
- `cvd_divergence_5m_strength` — STRONG / WEAK / None
- `cvd_history_5m` — lista de hasta 50 snapshots `{timestamp, cvd_value, price}`

Total: 7 keys × 5 TFs = 35 keys publicadas por CVD.

**TFs manejados:** 5m, 15m, 1h, 4h, 1D
**Historial por TF:** `CVD_HISTORY_BARS = {5m: 96, 15m: 64, 1h: 24, 4h: 42, 1D: 30}`

**Resets:**
- `reset_daily()` — 5m, 15m → 0 en 00:00 UTC
- `reset_weekly()` — 1h → 0 (lunes 00:00 UTC)
- `reset_quarterly()` — 4h, 1D → 0

**Seed histórico:** `seed_from_klines(tf, klines)` — pre-carga desde klines REST de Binance al arrancar. Cada kline: `taker_buy_base_vol - (volume - taker_buy_base_vol)`.

**Reloj:** `BaseIndicatorModule._now_ms()` — backtest: `_last_trade_ts_s * 1000`; live: `datetime.now(UTC)`.

**Throttle:** Keys CVD se publican al cierre de barra (no en hot path).

## 2. Nautilus Indicator/Actor API — Capacidades relevantes

- `Indicator` (Cython): `handle_trade_tick`, `handle_quote_tick`, `handle_bar`, `reset`. Sin acceso a Clock ni MessageBus.
- Strategy/Actor registra: `register_indicator_for_trade_ticks(instrument_id, indicator)` / `register_indicator_for_bars(bar_type, indicator)`.
- Warmup: `request_trade_ticks(limit=N)` o `request_bars(limit=N)`.
- Publicación: `publish_signal(name, value)` (primitivo) o `publish_data(DataType, data)` (custom).
- Tiempo: ns epoch UTC; `ts_event // 1_000_000` → ms.
- No hay CVD built-in en Nautilus.
- Para multi-TF: 5 instancias Indicator, o un Actor que enruta internamente.

## 3. Mapping conceptos viejo → nuevo

| Viejo | Nautilus |
|---|---|
| `process_trade_sync(trade: dict)` | `handle_trade_tick(tick: TradeTick)` |
| `on_period_close_sync(tf, ...)` | `handle_bar(bar: Bar)` |
| `registry._set(key, value)` | `publish_signal(key, value)` o `publish_data(...)` |
| `_now_ms()` | `tick.ts_event // 1_000_000` |
| `reset_daily/weekly/quarterly` | `TimeEvent` schedulado en `on_start()` |
| `seed_from_klines()` | `request_bars(limit=N)` + handle en `on_start()` |
| `TIMEFRAMES` strings | `BarType` objects |
| `OrderFlowModule` | `Actor` con sub-calculadores |

## 4. Gotchas

1. **ns vs ms.** Convertir en todos los lugares que almacenan timestamps.
2. **`is_buyer_maker` vs `aggressor_side`.** Lógica invertida; `is_buyer_maker=False` ↔ `aggressor_side=BUYER`.
3. **Resets temporales.** Requieren `TimeEvent` registrado en `on_start()`.
4. **35 keys.** Considerar `publish_data` con dataclass agrupada vs 35 signals individuales.
5. **Indicator vs Actor.** Indicator recibe UN tipo de dato. Actor puede multi-subscribir.
6. **Seed via klines vs ticks.** Klines = eficiente pero aproximado; ticks = exacto pero millones.
7. **No hay IndicatorRegistry central.** Necesario adapter custom.

## 5. Approaches

- **A — Indicator por TF (×5):** idiomático, pero fanout manual y coordinación compleja.
- **B — CVDActor monolítico:** reutiliza `CVDCalculator` casi as-is; menos idiomático pero mínima superficie de error.
- **C — Indicator multi-TF con dict interno:** intermedio, no idiomático.

**Recomendación: Approach B** para Fase 1. Objetivo es paridad byte-a-byte, no idiomático puro.

## 6. Open questions (resueltas por orquestador)

1. **Orden cronológico:** sí, single-thread kernel garantiza Bar close después del último TradeTick.
2. **Ticks/día:** ~268,966 (Fase 0 PoC). Warmup vía `request_bars` (paridad con `seed_from_klines`).
3. **RegistryAdapter:** STUB en Fase 1 (in-memory dict).

## Affected Areas

- `RTB-Flow-v1.0/backend/indicators/orderflow/cvd.py` (read-only)
- `RTB-Flow-v1.0/backend/indicators/base.py` (read-only)
- `RTB-Flow-v1.0/backend/indicators/orderflow/module.py` (read-only)
- `RTB-Flow-nautilus/backend_nautilus/` (destino)

## Risks

1. Polaridad `is_buyer_maker` → `aggressor_side` invertida.
2. Resets temporales no automáticos en Nautilus.
3. Seed via klines preserva sólo aproximación → definir punto post-warmup para test A/B.
