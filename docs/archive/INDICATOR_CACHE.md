# Indicator Stream Cache

> **⚠️ ARCHIVADO — motor LEGACY.** Este doc describe el Indicator Stream Cache del motor `backend/` (en retiro). El cache canónico para hunt de edge es el Cribado Nautilus → ver `docs/NAUTILUS_BACKTESTER_USAGE.md`. Se conserva solo como referencia histórica.
>
> **🪦 RETIRADO Y FÍSICAMENTE BORRADO (retiro del backtester legacy, LB-07 — ver `docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md`).** El subsistema completo ya no existe como código en el repo: `backend/backtest/indicator_cache.py` (con `DailyCacheBuilder`/`CacheBuilder`/`CacheReader`), `replay_strategy_from_cache`, el endpoint `POST /api/cache/build` y el script `build_cache_incremental.py` fueron **eliminados**. Nada de lo que este doc describe (workflows, capas de read, integraciones con `BacktestReplay`/`GeneratorEngine`, tests) es ejecutable hoy; los comandos y APIs que siguen son **solo historia**.
>
> **🚫 LOS COMANDOS DE ESTE DOC YA NO CORREN (retiro 3.8b).** Todo lo que diga
> `python scripts/build_cache_incremental.py ...` o `POST /api/cache/build` está
> **muerto**: el script fue borrado y el endpoint eliminado. Copiarlos da un
> error de "archivo no encontrado" / 404, no un bug. Lo mismo aplica a sus flags
> (`--workers`, `--chunk-days`, `--warmup-days`, `--dry-run`), que solo existían
> en ese script, y a los tiempos de build que este doc promete.
>
> **🚫 TAMPOCO CORRE EL ÚLTIMO PRODUCTOR QUE ESTE DOC MENCIONABA.**
> `scripts/run_backtest.py --build-cache-dir` ya no existe: el backtester legacy
> completo está retirado (HTTP 410 en run/cancel, exit 2 en CLI, engine borrado).
> No hay forma de producir ni de leer este cache desde el código. `GET
> /api/cache/status` sigue solo como lector de metadatos que cuenta días por
> nombre de archivo (`coverage_method=filename_estimate`).

Sistema de cacheo del stream de indicadores para evaluar miles de strategies sin recomputar todo desde cero en cada una.

## Para qué sirve

**Problema**: el backtester normal (`BacktestReplay`) procesa todos los aggTrades históricos y recalcula todos los indicadores (delta, CVD, footprint, VWAP, VPOC, etc.) por cada strategy evaluada. Para 1 strategy sobre 6 meses precise: ~30 min. Para 1000 strategies: 21 días wall. Impractical para hunt de edge.

**Solución**: separar **compute de indicadores** (caro, determinístico, igual para todas las strategies) del **eval de strategy** (barato, único por strategy). Cachear el stream de indicadores en disco una sola vez, después las strategies se evalúan contra el cache en segundos.

**Speedup real**: 1000 strategies × 6 meses pasa de **~21 días wall → ~2 horas** (~250x sobre workflow real).

## Cuándo usarlo

Siempre que vayas a evaluar **más de unas pocas strategies** sobre un mismo rango de fechas. En particular:

- Sweeps masivos del LLM Generator
- Modo AUTO del generator
- Iteración manual de un YAML (probar variantes)
- Comparar performance de N strategies sobre mismo período

**No tiene sentido si**: vas a correr una sola strategy una sola vez sobre un rango único. Para ese caso el full replay es comparable (el cache build cuesta lo mismo que el primer replay).

## Workflow operativo

### 1. Build inicial del cache (una vez por rango)

```bash
# Construir cache para el rango completo de tus datos
python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-06-30
```

- **Idempotente**: re-ejecutarlo NO rebuildea días ya cacheados, solo agrega los faltantes.
- **Skipea días sin data**: si no hay aggTrades parquet para un día, lo saltea con warning.
- **Tiempo**: ~140s por día. 6 meses → ~7 horas. Lo dejás corriendo de noche.
- **Storage**: ~3-7 MB por día. 6 meses → ~900 MB. Manejable.

Por default el cache se escribe en `data/indicator_cache/btcusdt_precise/` con un archivo por día (`YYYY-MM-DD.pkl.gz`).

**Dry-run** para ver qué se construiría sin ejecutar:
```bash
python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-06-30 --dry-run
```

### Chunks continuos + warmup (CRÍTICO para fidelity cross-day)

El cache se construye en **chunks** de N días consecutivos. Dentro de cada chunk el replay es **continuo** (single process) → los indicadores acumulan history cross-day igual que en live. Antes el cache se construía día por día independientemente y eso rompía fidelity silenciosamente: indicadores tipo `volume_15m_percentile`, `vwap_weekly`, `vwap_monthly`, `volume_*_zscore` necesitan history acumulada y venían `None` cuando se construían como "1 día aislado". Strategies que dependían de esos indicadores daban 0 trades en backtest aunque debieran disparar en live.

**Warmup**: cada chunk arranca con `--warmup-days W` días previos al `chunk_from`. Esos días se replayan pero NO se escriben al cache (`DailyCacheBuilder.min_save_day` los filtra). El registry queda caliente con history válida antes de empezar a guardar.

**Paralelismo**: los chunks corren en paralelo (`--workers N`). Cada worker procesa UN chunk completo de forma continua. Trade-off: chunks chicos = más paralelismo pero más overhead de warmup; chunks grandes = menos overhead pero menos paralelismo.

```bash
# Defaults: chunks de 30 días + warmup 14d + 8 workers
python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-06-30 --workers 8

# Custom: chunks más chicos para más paralelismo
python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-06-30 \
    --chunk-days 15 --warmup-days 14 --workers 8

# Sin warmup (rápido pero indicators cross-day pueden venir None los primeros días)
python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-01-31 --warmup-days 0
```

Cada día sigue siendo un archivo independiente (`YYYY-MM-DD.pkl.gz`). El cache reader inyecta `daily_reset` entre archivos (signal_engine.reset_daily) automáticamente. Validación bit-exact: cache continuo con warmup ≡ live mode end-to-end.

**Performance estimada** (192 días, depende de hardware):

| Config | Wall-clock | Cross-day correcto |
|---|---|---|
| chunk=30 + warmup=14 + workers=8 | ~3h | ✅ |
| chunk=15 + warmup=14 + workers=8 | ~2.5h | ✅ |
| chunk=60 + warmup=14 + workers=4 | ~3.5h | ✅ |
| **(viejo) per-day + workers=8** | ~1h | ❌ ROTO |

Desde el UI del Generator (panel "Indicator Cache"), los campos **Workers / Chunk dias / Warmup dias** envían los valores al endpoint `/api/cache/build`. Defaults: 8 / 30 / 14.

### 2. Mantenimiento incremental (cuando descargás data nueva)

Mismo comando — solo agrega los días que falten:
```bash
# Después de descargar data hasta 2026-07-31
python scripts/build_cache_incremental.py --from 2026-01-01 --to 2026-07-31
# Solo buildea los 31 días de Julio, no toca los anteriores
```

Pensado para correr nightly (cron/scheduled task) sobre los últimos N días.

### 3. Uso transparente desde el Generator

Con cache presente en `data/indicator_cache/{symbol}_{mode}/`, **el GeneratorEngine lo detecta automáticamente**. No tenés que hacer nada extra:

- Manual / Auto / LLM runs → cada strategy se evalúa contra cache en ~0.05-0.5s/strategy (modo precise solamente).
- Si el cache NO cubre el rango pedido, fallback automático a full replay (sin perder fidelity).

Override del directorio del cache:
```python
config = GeneratorConfig(
    ...,
    cache_dir="ruta/custom/al/cache/",  # opcional, override del auto-detect
)
```

### 4. Eval programática desde código (HISTÓRICO — API borrada)

> La API Python de abajo (`replay_strategy_from_cache`, `CacheReader`, Capas 1/2/3)
> fue **borrada** con el retiro del motor legacy. Se conserva solo como referencia
> del diseño original.

Tres niveles de API según volumen:

```python
from backend.backtest.indicator_cache import (
    replay_strategy_from_cache,         # Capa 1: 1 strategy
    evaluate_strategies_from_cache,     # Capa 2: N strategies single core
    evaluate_strategies_parallel,       # Capa 3: N strategies multi-core
)

# Capa 1 — 1 strategy
result = await replay_strategy_from_cache(
    cache_path="data/indicator_cache/btcusdt_precise/",
    strategy_yaml_path="path/a/strategy.yaml",
    config=config,
    date_from="2026-01-01", date_to="2026-06-30",   # opcional, filtra el cache
)
# result = {"metrics": {...}, "trades": [...], "equity_curve": [...]}

# Capa 2 — N strategies single core (mejor hasta ~100 strategies)
results = await evaluate_strategies_from_cache(
    cache_path="data/indicator_cache/btcusdt_precise/",
    strategy_yaml_paths=[path1, path2, ..., pathN],
    config=config,
    date_from="2026-01-01", date_to="2026-06-30",
)
# results = {strategy_name: {"metrics": ..., "trades": ..., "equity_curve": ...}}

# Capa 3 — N strategies multi-core (mejor para sweeps masivos >100 strategies)
results = evaluate_strategies_parallel(
    cache_path="data/indicator_cache/btcusdt_precise/",
    strategy_yaml_paths=strategies_list,
    config=config,
    date_from="2026-01-01", date_to="2026-06-30",
    n_workers=8,  # default = cpu_count() - 1
)
# results = {strategy_name: {"metrics": ..., "n_trades": int}}
# Note: trades detallados NO se devuelven para minimizar IPC overhead.
# Para detallar winners, re-eval con Capa 1.
```

## Performance esperada

Mediciones reales sobre Jan 1-2 2026 precise (1.62M trades Jan 2 = día pesado):

| Operación | Wall time |
|---|---|
| Full replay (1 strategy × 1 día) | ~140s |
| Cache build (1 día) | ~140s (1% overhead) |
| Capa 1: 1 strategy × 1 día cacheado | ~0.5s |
| Capa 1: 1 strategy × 2 días cacheados | ~0.9s |
| Capa 2: 20 strategies × 2 días (1 core) | ~1s |
| Capa 2: 200 strategies × 2 días (1 core) | ~79s |
| Capa 3: 200 strategies × 2 días (8 cores) | ~17s |
| Capa 3: 200 strategies × 2 días (16 cores) | ~15s |

**Sweet spot para Capa 3**: 8-16 workers en Windows. Más workers tiene rendimientos decrecientes por overhead de spawn.

**Threshold para usar Capa 3 vs Capa 2**: ~100 strategies. Por debajo de eso Capa 2 single core es mejor (spawn overhead > beneficio paralelo).

## Garantías de fidelity

Tests automáticos validan que:

1. **Cache replay === full replay** trade-por-trade. Misma strategy contra cache da los MISMOS trades (mismos timestamps, prices, pnl) que contra full replay. Test: `backend/tests/test_indicator_cache_fidelity.py`.

2. **Multi-strategy === single-strategy isolated**. Una strategy evaluada en batch contra otras 19 da resultados idénticos a evaluarla sola. No hay cross-contamination de state. Test: `backend/tests/test_indicator_cache_multi.py`.

3. **Determinismo bit-exact**. Mismas inputs (cache + strategy + config) → mismo output absoluto. Repetir un eval no varía resultados. Garantizado por la regla "sim-time como reloj único" del sistema (ver "Fidelity Backtester ↔ Live/Paper/Real" en CLAUDE.md).

Si alguno de estos tests falla, el cache no es confiable. **NO usar en hunt de edge**.

## Limitaciones MVP

- **Solo modo `precise`**. Modo `full` (con depth dinámico) no soportado todavía. Usa full replay para indicadores Tier 3 (depth).
- **Solo BTCUSDT**. Multi-symbol no implementado (es trivial extender pero no fue prioridad).
- **Sin invalidation automática por cambio de código**. El cache se estampa con git short SHA al construir. Si el código del pipeline de indicadores cambia, el cache viejo emite warning pero no se rebuildea solo. **Rebuildear manualmente** si tocás `backend/indicators/*` con cambios que afecten valores.
- **Trades stripped en Capa 3**. Por overhead de IPC entre procesos, Capa 3 solo devuelve `metrics + n_trades` por strategy. Para inspeccionar trades de winners, re-eval con Capa 1.

## Arquitectura interna

### Formato del cache

Un archivo `YYYY-MM-DD.pkl.gz` por día UTC. Cada archivo contiene:

```python
{
    "metadata": {
        "version": 1,
        "code_hash": "abc1234",        # git short SHA al momento del build
        "symbol": "btcusdt",
        "mode": "precise",
        "day": "2026-01-01",
        ...
    },
    "events": [
        # Eventos cronológicos. 3 tipos:
        {"type": "seg", "ts_first": ..., "ts_last": ..., "seg_high": ..., "seg_low": ..., "seg_close": ...},
        {"type": "eval", "ts": ..., "snapshot": {module: {indicator: value}}},
        {"type": "daily_reset"},
    ],
}
```

**Eventos `seg`**: snapshot de OHLC del segmento de 5 min. Necesario para que el cache replay haga las MAE/MFE checks y triggee SL/TP en el simulator igual que el full replay.

**Eventos `eval`**: snapshot completo del registry en cada momento que el signal_engine va a evaluar (cada 5 segundos sim por default, alineado con segment boundary). Es lo que el strategy.evaluate() lee.

**Eventos `daily_reset`**: marcador de cruce de día UTC. El cache replay llama `registry.reset_daily() + signal_engine.reset_daily()` al consumirlo.

### Tres capas de read (HISTÓRICO — API borrada con el motor legacy)

| Capa | API | Cuándo usar |
|---|---|---|
| 1 | `replay_strategy_from_cache` | 1 strategy, debugeo, inspección detallada de trades |
| 2 | `evaluate_strategies_from_cache` | N strategies (1-100), iteración interactiva |
| 3 | `evaluate_strategies_parallel` | N strategies (>100), sweeps masivos |

Capa 1 itera el cache una vez. Capa 2 itera el cache una vez pero evalúa N strategies en cada evento (no N pasadas). Capa 3 hace lo mismo que Capa 2 pero distribuye los strategies entre N procesos.

### Integración con `BacktestReplay` (HISTÓRICO — módulo borrado)

`BacktestReplay.run()` y `_replay_precise()` aceptan parámetro opcional `cache_builder`. Si no es None, en cada segment boundary / daily_reset / evaluate, también lo registran al builder. El builder serializa cuando se llama `finalize()` (o auto-flushea por día con `DailyCacheBuilder`).

### Integración con `GeneratorEngine` (HISTÓRICO — resolver retirado)

`GeneratorEngine._backtest_single()`:
1. Resuelve cache_dir (explicit config.cache_dir > auto-detect en `data/indicator_cache/{symbol}_{mode}/`).
2. Si existe y cubre el rango (chequea día por día), usa Capa 1 (`replay_strategy_from_cache`).
3. Si no, fallback a full `BacktestReplay.run()` con watchdog (sin pérdida de fidelity).

## Tests

### Backend (fidelity)

```bash
# Fidelity bit-exact cache vs full replay (~2.5 min)
pytest backend/tests/test_indicator_cache_fidelity.py

# Fidelity bit-exact Capa 2 vs Capa 1 (~2.5 min)
pytest backend/tests/test_indicator_cache_multi.py
```

Ambos son slow tests (corren backtest real). Marcarlos con `--keep-going` si vas a correr el suite completo y querés que no aborten al primer error.

### Frontend (UI)

```bash
cd frontend && npm test
```

Cubre `CachePanel.jsx` con 11 tests (~1.3s total):

- Loading state inicial antes del primer fetch
- Render correcto de cobertura (cached/missing/size/rangos)
- Warning visible cuando `code_hash` mismatch
- Botón "Buildear faltantes" aparece solo si hay gaps
- Click "Buildear rango" → POST `/api/cache/build` con params del form
- Click "Buildear faltantes" → POST con rango completo de data
- Job activo renderiza badge `RUNNING` y log_tail
- Botón cancelar visible solo cuando job está running
- Error rojo si el endpoint falla

Setup: Vitest + Testing Library + jsdom. Config en `frontend/vite.config.js` (sección `test`) + `frontend/src/test/setup.js`.
