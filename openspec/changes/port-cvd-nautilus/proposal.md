# Proposal: Port CVD to NautilusTrader (Pilot Indicator, Fase 1)

**Change:** `port-cvd-nautilus`
**Worktree:** `C:\Users\ramir\Desktop\RTB-Flow-nautilus` (branch `migrate/nautilus`)
**Status:** Proposed
**Date:** 2026-05-19

## 1. Intent

### Problem

Migrar todo RTB-Flow al kernel de NautilusTrader es un riesgo grande: ~80 indicadores, Signal Engine, backtester custom y supervisores. Antes de comprometernos, necesitamos validar empíricamente que un indicador real (no un toy) puede portarse a Nautilus con paridad byte-a-byte respecto al sistema actual, y medir el esfuerzo concreto del glue (subscripciones, resets temporales, warmup, publicación).

### Why CVD as pilot

- Lógica no trivial: acumulación trade-by-trade, 5 timeframes, historial rolling, divergencia, dirección, resets daily/weekly/quarterly, seed histórico.
- Cero dependencias en otros indicadores (Delta no se reusa).
- 35 keys publicadas → ejercita la pregunta de "cómo expone Nautilus valores al consumidor".
- Si CVD porta clean con paridad exacta, el template sirve para los 80 restantes. Si rompe, descubrimos lo que falta sin haber migrado todo.

### Success

1. Un `CVDActor` corriendo bajo el kernel Nautilus produce las 35 keys de CVD con **valores byte-exact** vs el `CVDCalculator` actual sobre el mismo input.
2. Test A/B automatizado (pytest) que corre en CI sobre stream sintético + 1 día real BTCUSDT-PERP.
3. Un template documentado para portar los próximos indicadores (Delta, VPOC, etc.) en Fase 2.

## 2. Scope

### In scope (Fase 1)

- **Una sola clase:** `CVDActor(Actor)` en `backend_nautilus/indicators/cvd_actor.py`.
- **Reutilización de `CVDCalculator`:** copiar el archivo (`backend_nautilus/indicators/_legacy/cvd_calculator.py`) en vez de importar del master path. Razón: aísla la rama `migrate/nautilus` de cualquier futuro cambio upstream; el master queda completamente intacto y la rama es self-contained. Trade-off: si el master arregla un bug del CVDCalculator, hay que portarlo a mano. Aceptable en Fase 1 porque el código está estable.
- **Subscripciones:**
  - `TradeTick` para `BTCUSDT-PERP.BINANCE`
  - 5 `BarType`: 5m, 15m, 1h, 4h, 1D (LAST, EXTERNAL aggregation porque los bars vienen del feed, no se computan en Nautilus)
- **Resets temporales** via `self.clock.set_time_alert()` schedulado en `on_start()`:
  - Daily 00:00 UTC → `reset_daily()` (5m, 15m)
  - Weekly Mon 00:00 UTC → `reset_weekly()` (1h)
  - Quarterly Jan/Apr/Jul/Oct 1st 00:00 UTC → `reset_quarterly()` (4h, 1D)
- **Warmup** via `self.request_bars(bar_type, limit=N)` para cada TF, con N = `CVD_HISTORY_BARS[tf]`. Aproximación `taker_buy_base_vol - (volume - taker_buy_base_vol)` idéntica a `seed_from_klines`.
- **Publicación:** ver decisión §4.3.
- **`RegistryAdapter` STUB:** clase mínima en `backend_nautilus/registry/adapter.py` con `set(key, value)` y `get(key)`, backed por dict in-memory. El `CVDActor` la recibe en `__init__`. Diseño completo del registry queda fuera de scope.
- **A/B test harness:**
  - `backend_nautilus/tests/test_cvd_parity.py` — pytest
  - Caso 1: stream sintético determinístico (5k trades, seed=1337) → byte-exact en las 35 keys
  - Caso 2: 1 día real BTCUSDT-PERP post-warmup → max abs diff < 1e-9 en todas las keys numéricas, igualdad estricta en strings (RISING/FALLING/BULLISH/etc.)

### Out of scope (Fase 1 — explícito)

- ❌ Portar cualquier otro indicador (Delta, VPOC, OI, etc.)
- ❌ Diseño completo del `IndicatorRegistry` pub/sub adapter
- ❌ Integración con Signal Engine
- ❌ Frontend / WS bridging
- ❌ Módulo 3.2 (Depth)
- ❌ Live trading o paper trading con CVDActor
- ❌ Performance optimization más allá del target de §5

## 3. Approach (decided)

**Approach B — `CVDActor(Actor)` monolítico**, alineado con la recomendación del explore.

### Por qué B y no A o C

- **B vs A (Indicator-por-TF):** A es más idiomático Nautilus, pero requiere coordinar 5 instancias + un Actor host que igual va a tener que existir para los resets y el seed. En Fase 1 no estamos optimizando "Nautilus-idiomático", estamos optimizando "minimizar puntos donde la paridad pueda romperse". B reutiliza el `CVDCalculator` casi as-is.
- **B vs C:** C es intermedio pero non-idiomatic en ambas dimensiones. Pierde lo bueno de A (registry automático) y lo bueno de B (estado co-localizado en un host).

### Concerns honestos sobre B (que el explore no enfatizó)

1. **Deuda de portabilidad a Fase 2.** Si en Fase 2 decidimos ir Approach A para los 80 indicadores, el `CVDActor` queda como excepción arquitectónica. Mitigación: aceptamos esto explícitamente; CVDActor es el "prototipo del template", no necesariamente el patrón final.
2. **Resets via TimeEvent en backtest.** Nautilus dispara `TimeEvent` en backtest replay, pero hay un edge case: si el primer trade del día llega ANTES del TimeEvent de 00:00 UTC (cuestión de microsegundos de ordering), el trade se acumula con el balance del día anterior. El sistema viejo no tiene este problema porque chequea el cruce de fecha en cada trade. **Decisión:** en `handle_trade_tick`, además del TimeEvent, validar cruce de día comparando `ts_event // NS_PER_DAY` contra el último visto. Doble red de seguridad.
3. **Warmup via `request_bars`.** Igual que hoy, NO es byte-exact con el stream tick-by-tick. El test A/B "1 día real" debe arrancar las comparaciones **después** del warmup completo, no desde el primer tick.

## 4. Key decisions

### 4.1 Project structure

```
RTB-Flow-nautilus/
├── backend/              # mirror del master (read-only ref, NO se toca)
├── backend_nautilus/     # ← NUEVO código Nautilus (todo lo de Fase 1)
│   ├── indicators/
│   │   ├── _legacy/
│   │   │   └── cvd_calculator.py    # copia de master/backend/indicators/orderflow/cvd.py
│   │   └── cvd_actor.py             # CVDActor(Actor)
│   ├── registry/
│   │   └── adapter.py               # RegistryAdapter stub
│   └── tests/
│       └── test_cvd_parity.py
├── poc/                  # Fase 0 (intacto)
└── openspec/changes/port-cvd-nautilus/
```

**Justificación:** `backend_nautilus/` paralelo a `backend/` hace que el cut-over futuro sea un rename (`backend_nautilus` → `backend`) sin tocar imports cruzados. No mezclamos código nuevo en árboles existentes; PRs de la rama `migrate/nautilus` son auditables visualmente (todo lo nuevo bajo un solo prefijo).

### 4.2 Copia vs import del `CVDCalculator`

**Decisión: copiar.** Self-contained branch. El cost de mantener sync con master es bajo porque CVD está estable y el alcance Fase 1 es corto.

### 4.3 `publish_signal` vs `publish_data`

**Decisión: `publish_data` con un `@customdataclass CVDSnapshot` por TF.**

```python
@customdataclass
class CVDSnapshot(Data):
    timeframe: str
    cvd: float
    cvd_change: float
    direction: str          # RISING/FALLING/FLAT
    divergence: str | None  # BULLISH/BEARISH/None
    divergence_bars_ago: int | None
    divergence_strength: str | None  # STRONG/WEAK/None
    history: list           # rolling snapshots
```

**Por qué:** 35 signals individuales serían 35 subscribes en el consumidor (Signal Engine). Un `CVDSnapshot` por TF (5 mensajes en lugar de 35) es más limpio Y permite consistencia atómica (todas las keys del mismo TF se publican juntas). El stub `RegistryAdapter` recibe el snapshot, lo "explota" en las 35 keys flat para compat con el lookup viejo (`registry.get("cvd_5m")`).

### 4.4 Warmup

`request_bars(bar_type, limit=CVD_HISTORY_BARS[tf])` para cada TF en `on_start()`. Misma fórmula `taker_buy_base_vol - (volume - taker_buy_base_vol)` que `seed_from_klines`. Marca `is_warmed_up = True` cuando los 5 TFs completaron.

## 5. Acceptance criteria

1. **Paridad sintética:** Stream determinístico (5k trades, seed=1337, fechas que cruzan al menos un reset diario y uno semanal) → las 35 keys producen valores idénticos al `CVDCalculator` viejo. Comparación: `==` estricto para strings, `math.isclose(a, b, abs_tol=0, rel_tol=0)` para floats (byte-exact).
2. **Paridad real:** 1 día de aggTrades reales BTCUSDT-PERP (data ya descargada en `data/btcusdt/aggTrades/`), warmup con `request_bars` sobre los días previos → max abs diff por key < 1e-9, igualdad estricta en strings.
3. **Test automatizado:** `pytest backend_nautilus/tests/test_cvd_parity.py` pasa sin flakiness en 3 corridas consecutivas.
4. **Performance:** backtest de 1 día completo con `CVDActor` activo termina en < 5s wall en máquina dev (referencia Fase 0 PoC: ~268k ticks/día).
5. **Cero cambios en master:** `git diff` de `backend/` (en el worktree) vacío respecto a master.

## 6. Risks (con mitigación)

1. **Polaridad `aggressor_side` invertida** → CVD acumularía en dirección opuesta. *Mitigación:* primer test del A/B harness es 4 trades sintéticos (2 buys, 2 sells) con valores triviales; si la suma no da el esperado, paramos antes de continuar.
2. **Resets temporales asincrónicos vs trade order** → ver §3 concerns. *Mitigación:* doble red — TimeEvent + chequeo de cruce de día en `handle_trade_tick`.
3. **Warmup divergente** → primeros N bars del test "1 día real" pueden diferir. *Mitigación:* documentar punto-de-corte post-warmup; comparaciones byte-exact arrancan después.

## 7. Migration safety

- Cero modificaciones en `C:\Users\ramir\Desktop\RTB-Flow-v1.0`.
- Todo escrito en `RTB-Flow-nautilus` bajo `backend_nautilus/`.
- Rama `migrate/nautilus` aislada.
- Si Fase 1 falla, descartamos la rama sin impacto en master.

## 8. Next phases

- **sdd-spec:** formalizar inputs/outputs del `CVDActor`, signature del `RegistryAdapter` stub, schema de `CVDSnapshot`, contract del A/B test.
- **sdd-design:** detalle técnico de subscripciones, scheduling de TimeEvents (con edge cases de timezone), seed loop, mecanismo de "warmup done" gating.
- **sdd-tasks → sdd-apply → sdd-verify → sdd-archive** después.
