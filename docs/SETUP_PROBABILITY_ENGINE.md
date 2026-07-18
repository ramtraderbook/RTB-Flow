# Setup Probability Engine (SPE) — motor de investigación de probabilidades condicionales

El Setup Probability Engine responde preguntas del tipo *"SI el precio abre dentro de la Value Area del día anterior Y rompe el VAH con delta confirmado → ¿qué pasó históricamente, con qué muestra y qué intervalo de confianza?"*. Mina la estructura histórica de BTCUSDT en **Probability Books** versionados y deterministas (P̂ + N + intervalo Wilson por celda condicional), y expone un **Scenario Board** en vivo que clasifica el contexto de apertura del día y muestra las celdas del book que matchean.

---

## 1. Qué ES y qué NO ES

**SPE ES:**
- Una capa de **investigación + lectura humana**. Todo el output está pensado para que Ramiro lea y diseñe YAMLs mejor informado.
- **Probabilidades empíricas medidas sobre datos propios de BTCUSDT** (P̂ = frecuencia observada, no una edge en vivo ni un backtest de PnL).
- Determinista: mismo rango + misma config + mismo seed → book byte-idéntico.
- Honesto ante datos insuficientes: `min_n=50` por defecto → celdas con menos muestra publican `INSUFFICIENT_DATA`, nunca un número fabricado.

**SPE NO ES:**
- **NUNCA se conecta al Motor de Señales, a los bots, ni a la cadena AI→señales.** No existe ningún import de `backend/probability/` ni de `backend/api/research_routes.py` hacia `signals/` o `backend_nautilus/signals/` — invariante **merge-blocking**, verificado con un test de aislamiento (`Requirement "Signal Engine Isolation"`, spec.md) y un import-guard que corre en subproceso limpio (`backend/tests/test_research_routes_import_guard.py`) para confirmar que `backend.api.research_routes` no arrastra `nautilus_trader` a ningún `sys.modules`.
- **NO es el PnL/WR del Cribado.** P̂ es una probabilidad de ocurrencia de un evento estructural (rompe/no rompe, toca/no toca), no un resultado de trading. No se rankean ni promueven estrategias con SPE.
- **NO es edge de trading en vivo.** Es frecuencia histórica, no una garantía de repetición.
- Cada respuesta del router `/api/research` incluye un campo `disclaimer` de pie de página recordando exactamente esto — no es un detalle cosmético, es una barrera de honestidad activa en cada request.

> Regla de oro del proyecto (ver `CLAUDE.md`): "Módulo AI nunca se conecta al Motor de Señales". SPE hereda la misma regla — es investigación de solo-lectura, igual que el AI Analysis Engine, y ambos viven fuera de la cadena de ejecución.

---

## 2. Fuente de datos: klines_1m primario, Cribado opcional (pivot Batch 8)

**Decisión del owner (design.md §2 Decisión B REVISADA):** el autor de referencia calcula sus probabilidades de nivel/estructura intradía a partir de OHLC (High/Low/Open/Close de día previo + sesión/overnight) sobre una muestra de varios años — **NO a partir de order-flow tick a tick**. `klines_1m` (Binance Data Vision) da años de historia, refresh diario barato (segundos, no los ~20-30min del tick-caching), y N más grande. Por eso, desde Batch 8, `klines_1m` es la **espina primaria** de TODA la mina — el Cribado tick-cache queda **degradado a enriquecimiento opcional** de order-flow, solo para el estrato de confirmación `volume_z`/`delta_z`.

`runner.build_book(source=...)` acepta tres valores (`backend/probability/runner.py`, `backend/probability/features/klines_spine.py`):

| `source` | Qué usa | VAH/VAL/VPOC | Confirmación `volume_z`/`delta_z` |
|----------|---------|---------------|-------------------------------------|
| **`"klines"` (DEFAULT)** | `klines_1m` para TODO — OHLC de cada barra 5m Y la Value Area del día previo | Aproximación por binning de precio típico (`VolumeProfileCalculator.seed_trade_based`, split 50/50 buy/sell) — etiquetada honestamente como tal en `global_notes` | **No disponible** (`None`/honestamente ausente — nunca fabricado) |
| **`"klines+flow"`** | `klines_1m` sigue siendo la espina (define qué barras existen); si el día TAMBIÉN está en el Cribado cache, se enriquece con VP/order-flow tick-exact | Tick-exact cuando el día está cacheado; klines-aproximado si no | Disponible SOLO en los días cacheados; honestamente ausente en el resto |
| **`"cache"`** | Cribado únicamente (modo legacy pre-pivot) | Tick-exact; sin cache → `INSUFFICIENT_DATA` (sin fallback klines para las barras propias del día) | Disponible cuando el día está cacheado |

Todos los studies (A-F) minan un book **completo y válido usando SOLO klines** — sin excepción, sin tick-cache requerido (`backend/tests/test_probability_klines_primary.py` lo prueba end-to-end para Study B y Study C). `code_hash`/`book_id` incorporan `source`, así que un book `klines` y un book `klines+flow` sobre el MISMO rango nunca colisionan silenciosamente (mismo patrón que el override de `calendar_config`).

Con la VAH/VAL/VPOC de D-1 resueltos (por la vía que corresponda), el evento de apertura de D se clasifica en una de cuatro categorías: `INSIDE_PRIOR_VA`, `ABOVE_PRIOR_VAH`, `BELOW_PRIOR_VAL`, `INSIDE_PRIOR_RANGE`. Todas las features del evento se congelan **estrictamente ≤ el timestamp del evento** (mismo patrón que `backend/ai_analysis/percentiles.py`) — verificado por un test dedicado de no-look-ahead, y el módulo `klines_spine.py` solo pide klines de UN día a la vez (nunca puede filtrarse el día D dentro de la VP de D-1, por construcción).

Los `events/detector.py`/`outcomes/labels.py`/`features/session_structure.py` existentes **no cambiaron ni una línea** con este pivot — ya eran agnósticos a la fuente (consumen únicamente la forma `Snapshot = (ts_ms, values)`, sin importar de dónde salió).

---

## 3. Defaults de sesión y calendario

- **Día = UTC, límite a las 00:00.** `backend/probability/calendar.py` calcula el boundary como `now_ms // 86_400_000` — no hay sesión de equities US hardcodeada. Cripto es 24/7.
- Las ventanas de **overnight** (Study A), **Initial Balance** (Study C, default 60 minutos) y **gap** (Study D) son **configurables** vía `CalendarConfig`, no hardcodeadas al concepto de sesión de acciones.
- Un override de calendario (p. ej. IB=30m en vez de 60m) **re-clavija las celdas**: `code_hash`/`book_id` incorporan la config de calendario, así un book con override nunca colisiona silenciosamente con el book default.

---

## 4. Studies A–F

| Study | Qué mide | Notas |
|-------|----------|-------|
| **A — Overnight** | ONH/ONL: P(rompe ≥1 extremo), P(rompe solo uno), P(rompe ambos), y el caso simétrico "falla romper ONL → toca ONH" | Ventana overnight configurable vía `CalendarConfig` |
| **B — Value Area del día anterior (PRIMARIO)** | Apertura dentro/fuera de la VA de D-1 → P(rompe un extremo), P(rompe ambos), P(recorre la VA de punta a punta); estrato opcional de confirmación por `volume_z`/`delta_z` | Ver §2. Es el vertical slice de referencia — el resto de los studies siguen su mismo patrón `StudyDefinition` |
| **C — Initial Balance** | Primeros 60 minutos (configurable): P(rompe el rango), P(extiende 0.5×/1×/1.5×/2×) por dirección | Comparte ventanas de sesión con A/D vía `features/session_structure.py` |
| **D — Gap / half-gap** | Gap vs cierre previo: P(toca el gap completo), P(toca el half-gap), por tipo de apertura | Idem C |
| **E — Filtro dinámico de volatilidad-normalidad** | Baseline de 14 sesiones (rango/volumen/delta) aplicado como estrato adicional (`vol_regime`) sobre el pipeline de Study A | **Limitación Fase 1, documentada honestamente:** la función `classify_volatility_regime` es genérica y ya funciona con Study A end-to-end; el wiring concreto sobre C/D queda como follow-up natural — la función en sí no tiene ninguna asunción específica de A |
| **F — Estacional / prueba de extensibilidad** | Buckets de mes/día-de-semana/hora (octubre incluido) sobre retorno y hit-rate, leyendo `klines_1m` directo (sin cache) | **Honestamente delgado con la historia actual (~180 días).** Sirve como prueba concreta de que el registry escala sin tocar el runner: en el mismo run, el bucket horario ya alcanza `OK` a 60 muestras mientras mes/día-de-semana siguen `INSUFFICIENT_DATA` — el study **se va llenando solo a medida que crece el histórico**, sin cambiar código |

Cada study es una `StudyDefinition` registrada en `backend/probability/studies/registry.py` — ver §8 para el checklist de cómo agregar uno nuevo.

---

## 5. Cómo construir books

### CLI (recomendado para rangos puntuales)

**Desde Batch 8, la fuente de datos default es `klines_1m`** — corre en CUALQUIER venv, sin `.venv-nautilus`, sin Cribado cache. Pasar `--enrich-flow` (o `--source klines+flow`) para enriquecer opcionalmente con order-flow tick-exact donde el rango YA esté cacheado (ahí sí conviene `.venv-nautilus` para el import lazy real de `backend_nautilus`, aunque también degrada honestamente en el venv default):

```bash
# Default: klines_1m solamente, corre en cualquier venv
python scripts/build_probability_book.py \
    --study B --from 2026-01-01 --to 2026-06-30 --seed 1

# Con umbral de muestra más chico + verbose
python scripts/build_probability_book.py \
    --study B --from 2026-03-01 --to 2026-03-31 --min-n 30 --verbose

# Enriquecido con order-flow tick-exact donde el rango esté cacheado (opcional)
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/build_probability_book.py \
    --study B --from 2026-01-01 --to 2026-06-30 --enrich-flow

# Modo legacy pre-pivot (Cribado únicamente, sin fallback klines)
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/build_probability_book.py \
    --study B --from 2026-01-01 --to 2026-06-30 --source cache
```

Flags: `--study` (A/B/C/D/E/F), `--from`/`--to` (YYYY-MM-DD), `--seed` (default 1, determinista via `SeedSequence`), `--symbol` (default `btcusdt`), `--min-n` (default 50), `--source` (`klines`/`klines+flow`/`cache`, default `klines`), `--enrich-flow` (atajo de `--source klines+flow`), `--data-dir`/`--cache-dir` overrideables.

Es **read-only sobre el cache** — nunca lo reconstruye ni lo bloquea, así que es seguro correrlo en paralelo con un build de Cribado en otro proceso. El book resultante es idempotente: re-correr con el mismo rango/config/seed produce el mismo `book_id` byte-idéntico (nunca sobreescribe un book previo con contenido distinto).

### API + UI (recomendado para uso interactivo)

`POST /api/research/books/build` lanza un **job de larga duración** que spawnea el mismo CLI como subproceso sobre `.venv-nautilus` (patrón `_CacheJob`+`_JOBS`+`_watch()`, igual que `backend/api/cache_routes.py`) — el proceso FastAPI del venv default nunca importa `nautilus_trader` en proceso. Se monitorea con `GET /api/research/jobs/{job_id}`.

En el frontend: página `/setup-probability` → tab **Books/Build** (`BooksBuildTab.tsx`) tiene el mismo flujo con feedback de progreso.

---

## 6. Runbook — Refresh diario a cierre de vela (freshness model, Batch 8 klines-primary)

**El Scenario Board en vivo (`/live/context`, `/live/scenarios`) SIEMPRE es tiempo real** — lee el registry en vivo del motor Legacy (`vah_1D`/`val_1D`/`vpoc_1D`, `volume_{tf}_zscore`, delta z derivado de `delta_history_{tf}`), nunca el cache ni klines.

**El book, en cambio, es una estimación estadística estable que se refresca a cierre de día.** El book que ves hoy fue calculado con el cierre UTC de ayer — no es "en vivo" en el mismo sentido que el Scenario Board, y no pretende serlo (decisión explícita: ver Engram `architecture/setup-probability-engine-freshness`).

**Desde Batch 8 (pivot klines-primario), el refresh diario YA NO necesita el tick-caching de 20-30min como paso obligatorio** — el paso default es descargar `klines_1m` de ayer (segundos), y el tick-cache queda como enriquecimiento opcional.

### El script: `scripts/refresh_probability_books.py`

Orquestador idempotente, corre en CUALQUIER venv para el path default (klines):

```bash
# Refresca todos los studies, ventana default de 180 días hacia atrás desde ayer (UTC)
python scripts/refresh_probability_books.py

# Solo Study B, ventana más corta
python scripts/refresh_probability_books.py --studies B --window-days 90

# Con enriquecimiento opcional de order-flow tick-exact (extiende el Cribado cache primero)
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/refresh_probability_books.py --studies A,C,D --enrich-flow

# Ver el plan sin ejecutar nada (cero subprocess, cero writes)
python scripts/refresh_probability_books.py --dry-run
```

Flags: `--studies` (`all` default, o lista `A,C,D`), `--window-days` (default 180), `--from` (override del inicio de ventana), `--no-klines-refresh` (saltea B0), `--enrich-flow` (activa B1, opt-in, default OFF), `--dry-run`, `--seed`, `--symbol`, `--min-n`, `--cache-dir`, `--data-dir`, `--books-root`, `--verbose`.

**Cadena diaria (`date_to` siempre = ayer en UTC):**

1. **B0 (NUEVO default, primario) — refrescar la cola de `klines_1m`.** Invoca el `scripts/download_history.py --mode fast` YA existente como subproceso list-form (nunca un string de shell) — segundos, no las ~20h del backfill de aggTrades. Si falla por cualquier motivo (exit no-cero, timeout, excepción) se loguea como WARNING y **NUNCA aborta el refresh** — cada study sigue minando con lo que YA haya en disco (degrade honesto, B2).
2. **B1 (OPCIONAL, solo con `--enrich-flow`) — extender el cache tick-exact.** Invoca el `scripts/build_cache_nautilus.py` YA existente con `--allow-partial` como subproceso list-form (nunca `--force`). Ese script ya es idempotente/read-only para días ya cacheados correctamente, así que es seguro correrlo junto a otro build de cache en otro proceso. Solo se intenta cuando se pide enriquecimiento; si falla, se loguea como WARNING y el refresh sigue con `source="klines+flow"` degradando honestamente día a día a la aproximación por klines.
3. **B2 (fallback, ya existente, sin código nuevo)** — el degrade honesto que cada study YA tiene en `runner.build_book()`: sin `klines_1m` para un día → ese día se saltea honestamente (`INSUFFICIENT_DATA`); con `--enrich-flow` y sin cache para un día → cae a la aproximación klines de ese día, nunca fabricado.
4. Cada study se **reconstruye completo y determinista** en el rango `[date_from, date_to]` (nunca un merge incremental) y se escribe vía el `book_store.save_book()` inmutable existente (books previos se conservan; re-guardar contenido idéntico es un no-op). `source` (`"klines"` default, `"klines+flow"` con `--enrich-flow`) queda plegado en `code_hash`/`book_id`.

### Cómo programarlo — Windows Task Scheduler (~00:15 UTC)

El script **NO está wireado al supervisor** (riesgo más bajo, decisión explícita) — se invoca desde el scheduler del sistema operativo, separado del proceso 24/7. La build manual (CLI o botón de la UI) sigue disponible en cualquier momento.

Ejemplo de tarea programada con `schtasks` (ajustar la hora local equivalente a las 00:15 UTC según tu huso horario del servidor):

```
schtasks /create /tn "SPE_Refresh_Daily" /tr "C:\Users\ramir\Desktop\RTB-Flow-v1.0\.venv-nautilus\Scripts\python.exe C:\Users\ramir\Desktop\RTB-Flow-v1.0\scripts\refresh_probability_books.py" /sc daily /st 00:15 /ru SYSTEM
```

O manualmente en Task Scheduler:
1. **Crear tarea básica** → nombre `SPE_Refresh_Daily`.
2. **Disparador:** diario, 00:15 (hora local equivalente a 00:15 UTC).
3. **Acción:** iniciar programa → `.venv-nautilus\Scripts\python.exe`, argumentos: ruta absoluta a `scripts\refresh_probability_books.py`, directorio de inicio: raíz del repo.
4. **Configuración:** "ejecutar tanto si el usuario inició sesión como si no", habilitar reintento si falla.

### Vintage y badge de staleness en la UI

Cada book carga `data_range` (`"{date_from}_{date_to}"`) y `built_at` (`f"{date_to}T23:59:59+00:00"`, sin wall-clock) — ambos campos ya existían desde Batch 1/2 y no requirieron un campo nuevo. `BookMeta.tsx` deriva el "datos al cierre de `<fecha>`" y el badge de staleness client-side a partir del componente final de `data_range`. Si el job diario se atrasa o falla, el badge lo muestra explícitamente — nunca se simula frescura.

---

## 7. Cómo leer P̂ / N / CI / status

Toda respuesta con contenido probabilístico (celda de book, `/live/scenarios`) trae siempre **P̂, N y CI juntos** — nunca un número solo:

- **P̂** — proporción medida (`n_success / n`), con *add-one smoothing* para que nunca sea exactamente 0 o 1.
- **N** — tamaño de muestra de la celda.
- **CI (intervalo Wilson)** — `ci_low`/`ci_high` calculados con el score interval de Wilson (no Wald — Wald se comporta mal justo en el régimen de N chico/P̂ extremo que es el caso típico de SPE). `method: "wilson"` queda estampado en cada celda.
- **status** — uno de tres valores:
  - `OK` — celda con `n ≥ min_n` (default 50), P̂/CI confiables dentro de la muestra medida.
  - `INSUFFICIENT_DATA` — `n < min_n`. La UI renderiza un badge explícito, **nunca** un número fabricado.
  - `DEGRADED` — el contexto en vivo está stale (WS reconectando, snapshot viejo): la clasificación honestamente no matchea celdas, `degraded: true`.
- **disclaimer** — presente en cada respuesta del router (§1), recordatorio permanente de que esto es investigación, no señal.

---

## 8. Cómo agregar un study nuevo

El patrón de registro (`StudyDefinition` + `studies/registry.py`) es lo que mantiene A–F uniformes y hace que agregar un study sea barato — sin tocar el core del runner. Checklist (siguiendo Study F como ejemplo concreto de extensibilidad, Decisión J del design):

1. **Feature(s):** si el study necesita algo nuevo, agregarlo en `backend/probability/features/` (reusar `volume_profile.py`/`session_structure.py`/`flow_volatility.py` cuando aplique — nunca forkear cálculo de VP).
2. **Event spec:** agregar la clasificación de evento en `backend/probability/events/specs_phase1.py`.
3. **Outcome specs:** agregar las labels de resultado en `backend/probability/outcomes/labels.py` (reusar los engines genéricos `_mfe_mae_bps_from_reference`/`_time_to_first_touch_min_generic` cuando el patrón calce).
4. **`studies/<nombre>.py`:** definir el `StudyDefinition` (id, family, version, description, required_features, event_spec, outcome_specs, strata, min_n, lookback_policy, no_lookahead_rules).
5. **Registrar en `studies/registry.py`.**
6. **Miner dispatch:** agregar la entrada correspondiente a `_STUDY_MINERS` en `runner.py` (una función `_mine_study_<x>` — el shell genérico de `build_book()` — rango de fechas, seeding RNG, hashing, ensamblado del book — no cambia).
7. **Test:** `backend/tests/test_probability_study_<x>.py` cubriendo el escenario propio del study + el caso de `INSUFFICIENT_DATA` honesto bajo poca muestra.

Ningún paso de arriba requiere tocar `book_store.py`, `research_routes.py`, ni el frontend genérico (`ScenarioBoard`/`StudyExplorer` ya son data-driven contra la lista de studies del registry).

---

## 9. Nota sobre el 80% de Dalton (y cualquier folklore similar)

Ninguna probabilidad "de libro" (por ejemplo la regla del 80% de Dalton sobre reversión a la Value Area) está hardcodeada en SPE. Todo P̂ se **mide** sobre datos propios de BTCUSDT. Un número de texto puede aparecer, como mucho, como **footnote de comparación post-medición** ("nuestra medida da P̂=X, el folklore dice ~80%") — nunca como valor asumido, default, ni sustituto de una celda con `INSUFFICIENT_DATA`.

---

## 10. Referencias

- `openspec/changes/setup-probability-engine/{proposal,design,tasks}.md` — diseño completo, decisiones arquitectónicas (§2), boundary de imports (§3), threat matrix (§7).
- `backend/probability/` — paquete del engine (calendar, stats, features, events, outcomes, studies, runner, book_store, live_context).
- `backend/api/research_routes.py` — router `/api/research`.
- `scripts/build_probability_book.py` — CLI de minado puntual.
- `scripts/refresh_probability_books.py` — orquestador de refresh diario.
- `frontend/src/pages/SetupProbabilityPage.tsx` + `frontend/src/components/setupProbability/` — UI (Scenario Board, Study Explorer, Books/Build).
