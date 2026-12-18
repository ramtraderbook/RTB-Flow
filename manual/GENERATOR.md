# Generador de Estrategias — RTB-Flow v1.0

> **Manual completo del StrategyGenerator**
>
> Este documento explica cómo funciona el generador automático y manual de estrategias,
> qué algoritmos utiliza, cómo combina indicadores, y cómo usarlo para descubrir
> estrategias con ventaja estadística.

---

## 1. Visión General

El **StrategyGenerator** es una herramienta que explora automáticamente el espacio
de posibles estrategias de trading combinando indicadores del sistema y evaluándolas
contra datos históricos.

**Modos de operación:**

| Modo | Descripción | Caso de uso |
|------|-------------|-------------|
| **AUTO** | Genera combinaciones automáticas de indicadores según restricciones | Descubrir estrategias nuevas que no habías pensado |
| **MANUAL** | Backtestea un YAML que tú escribes directamente | Validar una idea específica antes de ponerla en producción |

**Tipo de órdenes (AUTO y LLM):** en **Revisión previa**, elegí **MARKET (actual)**
o **Maker (órdenes limit)**. Maker coloca una entrada LIMIT post-only a una
distancia pasiva (por defecto 2 bps, rango 0–1000), cancela el remanente al
vencer la espera (por defecto 300 segundos enteros) y permite elegir un TP
`limit_post_only` (por defecto) o `limit`. La opción aplica a todos los YAML
de la corrida y se conserva al guardarlos. En Cribado solo cuenta la actividad
de señales: no hay fills ni PnL maker. Para validar resultados financieros,
los finalistas necesitan Replay Nautilus fresco con regla de cruce
(`--limit-fill-rule cross`). El bloque lo añade el Generator con los ajustes
del operador; el contrato estructurado del LLM no cambia. El Replay no valida
fills live ni autoriza el lanzamiento del YAML en mainnet.
Ver [Ejecución de órdenes por corrida](../docs/LLM_GENERATOR.md#ejecución-de-órdenes-por-corrida).

**Arquitectura general:**

```
┌─────────────────────────────────────────────────────────────────────┐
│                         StrategyGenerator                            │
│                                                                      │
│   ┌─────────────┐    ┌─────────────┐    ┌─────────────────────┐    │
│   │ Combinator  │───→│   Engine    │───→│   FitnessEngine     │    │
│   │             │    │             │    │                     │    │
│   │ • Catálogo  │    │ • Ejecuta   │    │ • Profit Factor     │    │
│   │ • Filtros   │    │   backtests │    │ • Drawdown          │    │
│   │ • Combos    │    │ • Progreso  │    │ • Win Rate          │    │
│   └─────────────┘    └─────────────┘    └─────────────────────┘    │
│          │                                   │                       │
│          ▼                                   ▼                       │
│   ┌────────────────────────────────────────────────────────────┐  │
│   │                    GeneratorStorage (SQLite)                │  │
│   │  Guarda runs, estrategias generadas, métricas, YAMLs       │  │
│   └────────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────┘
```

---

## 2. Generator vs SignalEngine: ¿Cuál es la diferencia?

> **Ruta actual:** AUTO y MANUAL despachan desde `backend/api/generator_routes.py` a un
> subprocess de **Nautilus Cribado**. El backtester Legacy está retirado: `use_nautilus=false`
> recibe HTTP 400 y el worker también rechaza ese valor persistido; no hay fallback Legacy.
> El LLM Designer es otro camino de generación: ver [`LLM Generator`](../docs/LLM_GENERATOR.md).
>
> Cribado sirve para filtrar por señales; su PnL, WR y fitness son aproximados y no prueban edge
> ni deben usarse para rankear o promover finalistas. Confirmá el PnL con un **Replay Nautilus
> fresco** antes de guardar; ver [uso de Nautilus](../docs/NAUTILUS_BACKTESTER_USAGE.md) y
> [ladder de promoción](../docs/STRATEGY_PROMOTION_WORKFLOW.md).

Generator y SignalEngine cumplen **roles distintos**; SignalEngine no es un motor de backtest
separado que el Generator ejecute in-process:

### 2.1 SignalEngine — El ejecutor

**Propósito:** Evalúa estrategias YAML y decide si hay señal de entrada/salida.

**Cuándo se usa:**
- En **live trading** (cada 5 segundos evalúa las estrategias cargadas)
- En **backtest** (recorre datos históricos aplicando las reglas del YAML)

**Input:** Archivo YAML de estrategia (ej: `momentum_long.yaml`)  
**Output:** Señales LONG/SHORT/HOLD + gestión de salidas

```
SignalEngine
    │
    ├── Lee estrategias YAML de backend/signals/strategies/
    ├── Evalúa cada 5s: ¿se cumplen condiciones?
    ├── Si sí → emite señal LONG/SHORT
    └── Gestiona salidas (SL, TP, trailing)
```

### 2.2 StrategyGenerator — El inventor/descubridor

**Propósito:** **Crea** nuevas estrategias YAML combinando indicadores automáticamente.

**Cuándo se usa:**
- En fase de **desarrollo/descubrimiento** (buscar estrategias nuevas)
- Para **validar** una idea manual antes de ponerla en producción

**Input:** Configuración de qué indicadores combinar y reglas  
**Output:** Nuevos archivos YAML listos para ser evaluados por el SignalEngine

```
StrategyGenerator
    │
    ├── Combinator genera combos de indicadores
    ├── Para cada combinación → crea un YAML temporal
    ├── Despacha al subprocess de Nautilus Cribado
    ├── Registra señales y métricas aproximadas de screening
    └── Si pasa filtros → guarda en base de datos
```

### 2.3 La relación entre ambos

Durante la **generación**, el Generator crea candidatas y Nautilus Cribado filtra por
señales. El Motor de Señales evalúa las reglas YAML; no es un backtester Legacy alternativo.

```
Generator → YAML candidato → subprocess Nautilus Cribado → señales
                                  ↓
                     finalista → Replay Nautilus fresco → evaluar PnL
                                  ↓
                     guardar YAML → gates posteriores de promoción
```

Guardar un YAML no arma mainnet ni reemplaza los gates de paper, testnet y real.

### 2.4 Analogía simple

| | **StrategyGenerator** | **SignalEngine** |
|---|---|---|
| **Rol** | Arquitecto que diseña la casa | Constructor que construye la casa |
| **Fase** | Diseño/descubrimiento | Ejecución/operación |
| **Pregunta** | ¿Qué estrategia podría funcionar? | ¿Debo entrar ahora según esta estrategia? |
| **Input** | "Busca combos con delta + absorción" | YAML específico con reglas exactas |
| **Output** | Nuevos YAMLs candidatos | Decisiones de trading (LONG/SHORT/HOLD) |

### 2.5 En resumen

1. **El Generator NO genera señales de trading** — genera **estrategias** (archivos YAML)

2. **El SignalEngine NO genera estrategias** — ejecuta/evalúa estrategias existentes

3. **Durante la generación**, AUTO/MANUAL usan Nautilus Cribado en un subprocess; no existe fallback al backtester Legacy.

4. **Después**, los finalistas requieren Replay Nautilus fresco y los gates operativos correspondientes; guardar el YAML no habilita trading real.

---

## 3. Algoritmo del Generador (Modo AUTO)

El **modo AUTO (combinator)** que describe esta sección **NO usa algoritmos genéticos ni
machine learning**: es un sistema **combinatorio puro** que explora exhaustivamente (o muestrea
aleatoriamente) el espacio de combinaciones posibles.

> **Nota:** esto aplica al combinator AUTO. El **LLM Designer** (tercer modo del generador,
> ver `docs/LLM_GENERATOR.md`) SÍ usa un LLM que diseña estrategias guiado por arquetipos
> semánticos y feedback iterativo — no es combinatorio puro. Y en ambos casos el backtest
> concreto lo corre el motor Nautilus (Cribado), no el SignalEngine in-process (ver §2).

El brief del LLM Designer se interpreta únicamente como intención de trading; se conserva en inicio, iteraciones, reparaciones, reanudaciones y reporte final como input no confiable, incapaz de cambiar catálogo, indicadores, budgets o promoción porque el backend impone esos controles.

### 3.1 Filosofía combinatoria

```
Estrategia = Required (1) + Optionals (0-N) + Parámetros (SL, TP, etc.)

El generador:
1. Toma 1 indicador de la lista "required"
2. Le agrega 0-N indicadores de la lista "optional" (sin repetir familia)
3. Combina con diferentes valores de SL (grid)
4. Genera un YAML completo
5. Lo backtestea
6. Si pasa los filtros → lo guarda
```

### 3.2 Pasos del algoritmo

**Paso 1: Filtrar el catálogo**
```
Entrada: CombinatorConfig (módulos, timeframes, dirección, modo backtest)

Catálogo filtrado = Catálogo completo
    ├─ Solo indicadores de los módulos solicitados
    ├─ Solo indicadores que pasan el filtro de catálogo para backtest_mode
    ├─ Solo indicadores con timeframe compatible
    └─ Solo indicadores con dirección compatible (LONG/SHORT/BOTH)
```

**Paso 2: Separar en pools**
```
Pool Required = Indicadores con role="required" del catálogo filtrado
Pool Optional = Indicadores con role="optional" del catálogo filtrado
```

**Paso 3: Generar combinaciones**
```python
Para cada dirección en [LONG, SHORT] (según config):
    Para cada required en Pool Required:
        Para cada num_optionals en range(min_optionals, max_optionals + 1):
            Generar todas las combinaciones de num_optionals desde Pool Optional
            (sin repetir indicadores de la misma familia)
            
            Para cada combo de optionals:
                Para cada valor de SL en el grid:
                    Crear estrategia YAML completa
                    
                    Si ya generamos max_strategies → detener
```

**Paso 4: Intercalado por dirección**

Para evitar que todas las estrategias LONG se generen antes que las SHORT (y potencialmente
agotar el límite antes de probar SHORT), el generador usa **round-robin**:

```
LONG + required_1
SHORT + required_1
LONG + required_2
SHORT + required_2
...
```

**Paso 5: Backtest y filtrado**

Cada estrategia generada se ejecuta en el backtester con los parámetros configurados:
- Rango de fechas (date_from, date_to)
- Capital inicial, apalancamiento, fees, slippage

Luego se calculan las métricas de fitness como diagnóstico. En la ruta SCREENING,
la elegibilidad final la decide la evidencia de señales y calidad de evaluación,
no esos filtros económicos (ver §6.0).

---

## 4. Catálogo de Indicadores

El catálogo está definido en `backend/generator/combinator.py`. Cada indicador tiene:

### 4.1 Campos de un indicador

| Campo | Descripción | Ejemplo |
|-------|-------------|---------|
| `name` | Nombre del indicador en el registry | `"delta_current"`, `"sat_on_bid"` |
| `module` | Módulo al que pertenece | `"orderflow"`, `"depth"`, `"general"` |
| `role` | Tipo de condición | `"required"` (core) o `"optional"` (supporting) |
| `direction` | Dirección válida | `"LONG"`, `"SHORT"`, `"BOTH"` |
| `timeframes` | Timeframes disponibles | `["5m", "15m"]`, `[None]` (sin timeframe) |
| `available_in` | Metadata histórica de modos Legacy, no disponibilidad ejecutable | `["fast", "precise", "full"]` o `["full"]` |
| `family` | Grupo para evitar duplicación | `"delta"`, `"absorption"`, `"vwap"` |
| `data_type` | Tipo de dato que retorna | `"bool"`, `"float"`, `"signal"` |

Los valores `fast`/`precise`/`full` de `available_in` son metadata histórica del catálogo,
no modos Legacy ejecutables. En AUTO/MANUAL el `backtest_mode` de runtime es `precise`;
la disponibilidad efectiva y los límites de depth se describen en §9.4.

### 4.2 Ejemplos de indicadores por rol

**Required (Core):**

| Indicador | Módulo | Dirección | Timeframes | Available In |
|-----------|--------|-----------|------------|--------------|
| `absorption_sell_count` | orderflow | LONG | 5m, 15m | precise, full |
| `absorption_buy_count` | orderflow | SHORT | 5m, 15m | precise, full |
| `level_rejection_long` | orderflow | LONG | None | precise, full |
| `level_rejection_short` | orderflow | SHORT | None | precise, full |
| `delta_current` | orderflow | BOTH | 5m, 15m | fast, precise, full |
| `sweep_direction` | orderflow | BOTH | None | precise, full |
| `aggressive_burst_detected` | orderflow | BOTH | None | precise, full |
| `dom_imbalance_pct` | depth | BOTH | None | full |
| `price_above_vwap_session` | general | BOTH | None | all |
| `price_high_daily_breakout` | general | LONG | None | all |
| `price_low_daily_breakout` | general | SHORT | None | all |

**Optional (Supporting):**

| Indicador | Módulo | Dirección | Timeframes |
|-----------|--------|-----------|------------|
| `sat_on_bid` | depth | BOTH | None |
| `sat_on_offer` | depth | BOTH | None |
| `passive_absorption_active` | depth | BOTH | None |
| `vwap_session_tap` | general | BOTH | None |
| `volume_5m_unusual` | general | BOTH | 5m |
| `trades_5m_vol_divergence` | general | BOTH | 5m |
| `oi_divergence.signal` | general | BOTH | None |
| `oi_flush.detected` | general | BOTH | None |
| `vpoc_4h_tap` | general | BOTH | 4h |
| `net_divergence.signal` | general | BOTH | None |

### 4.3 Regla de familia (anti-duplicación)

El generador **no permite** que una estrategia tenga dos indicadores de la misma familia.
Esto evita combinaciones redundantes como:

```yaml
# ❌ Esto NO se generará (ambos son de familia "delta")
required: delta_current_5m
optional: delta_current_15m

# ✅ Familias diferentes (ejemplo de la regla, no de compatibilidad con Cribado)
required: delta_current_5m
optional: sat_on_bid  # familia "depth"; disponibilidad efectiva: ver §9.4
```

---

## 5. Configuración del Generador

### 5.1 CombinatorConfig (restricciones de generación)

```python
@dataclass
class CombinatorConfig:
    # ── Indicadores ──────────────────────────────────────────────────────────
    modules: list[str] = ["orderflow", "depth", "general"]
    """Módulos permitidos: orderflow, depth, general."""
    
    num_indicators: tuple[int, int] = (2, 3)
    """Rango (min, max) de indicadores por estrategia (required + optional)."""
    
    direction: str = "LONG"
    """LONG | SHORT | BOTH"""
    
    timeframes: list[str] = ["5m", "15m"]
    """Timeframes permitidos para indicadores con sufijo."""
    
    # ── Contexto ─────────────────────────────────────────────────────────────
    allowed_market_modes: list[str] = ["TRENDING_BULLISH", "RANGE"]
    backtest_mode: str = "precise"  # único modo de runtime Nautilus
    
    # ── Stop Loss ────────────────────────────────────────────────────────────
    sl_range: tuple[float, float] = (0.3, 0.8)
    """Rango de SL en % (0.3 = 0.3%)."""
    
    sl_step: float = 0.1
    """Paso del grid de SL. Ej: (0.3, 0.8, 0.1) → [0.3, 0.4, 0.5, 0.6, 0.7, 0.8]"""
    
    # ── Take Profit ──────────────────────────────────────────────────────────
    tp_type: str = "rr_ratio"  # rr_ratio | fixed_pct
    tp1_range: tuple[float, float] = (1.0, 2.0)
    tp2_range: tuple[float, float] = (2.0, 3.5)
    """Se usa el midpoint como valor fijo."""
    
    # ── Gestión de posición ──────────────────────────────────────────────────
    max_hold_range: tuple[int, int] = (1200, 3600)
    trailing_enabled: bool = True
    trailing_type: str = "structure"  # structure | breakeven | percentage
    
    # ── Position Sizing ──────────────────────────────────────────────────────
    sizing_mode: str = "convergence"  # convergence | fixed_usd
    base_pct: float = 5.0
    per_extra_optional: float = 2.0
    max_pct: float = 10.0             # base 5 + 3 extras × 2, cappado a 10
    fixed_usd_amount: float = 100.0
    # NOTA: estos son los defaults del dataclass (backend/generator/models.py).
    # El body Pydantic de la API REST (/api/generator/run) usa OTROS defaults
    # más conservadores: base_pct=1.0, per_extra_optional=0.25, max_pct=2.5.
    
    # ── Control ───────────────────────────────────────────────────────────────
    max_strategies: int = 50
    """Límite máximo de estrategias a generar."""
```

### 5.2 GeneratorConfig (configuración completa)

```python
@dataclass
class GeneratorConfig:
    mode: str = "auto"  # auto | manual
    manual_yaml: str | None = None  # Solo en modo manual
    combinator: CombinatorConfig = CombinatorConfig()
    
    # ── Backtest ────────────────────────────────────────────────────────────
    date_from: str = "2026-01-01"
    date_to: str = "2026-03-10"
    initial_capital: float = 500.0
    leverage: int = 5
    slippage_pct: float = 0.01
    taker_fee: float = 0.00055  # 0.055%
    maker_fee: float = 0.00020  # 0.020%
    
    # ── Filtros de fitness ──────────────────────────────────────────────────
    min_profit_factor: float = 1.0
    max_drawdown_pct: float = 15.0
    min_trades: int = 10
    min_win_rate: float = 40.0
    max_consecutive_losses: int = 15
    min_avg_trade_pnl: float = 0.0
    max_stagnation_pct: float = 30.0
    
    # ── Control ─────────────────────────────────────────────────────────────
    seed: int | None = None  # Para reproducibilidad
    shuffle: bool = True  # Mezclar estrategias antes de backtest
```

---

## 6. Filtros de Fitness

Después de generar una estrategia, Cribado produce métricas aproximadas. El
`FitnessEvaluator` calcula filtros y un score **económicos de diagnóstico**; ese resultado
intermedio no es la decisión final de SCREENING ni demuestra edge.

### 6.0 Decisión final de SCREENING

El worker aplica `_apply_eval_integrity()` y después `_apply_screening_authority()`:
esta última función sustituye `passes_filters` por la elegibilidad de la evidencia y
pone `fitness_score=0.0`. Exige validez y soporte de indicadores, clase SCREENING,
evaluación limpia, cobertura positiva y señales de entrada positivas; no exige PnL,
PF, WR ni el mínimo económico de trades para ese pase.

La shortlist dedicada usa `rank_screening_candidates()`: cobertura y señales, con
identidad estable y manejo de diversidad, **no ganancias aproximadas**. El endpoint
legado `/llm/runs/{run_id}/top` no es esa shortlist: ordena el campo fitness que el
worker deja en cero para SCREENING.

Por eso, **quitar filtros económicos de la selección actual no es un pendiente**:
la recomendación inicial confundió el diagnóstico con la autoridad final. Esta
separación ya existía en el código auditado; no fue un cambio de la auditoría.
Ver [corrección y evidencia](../docs/SCREENING_SELECTION_AUDIT.md). Los finalistas
siguen necesitando Replay Nautilus fresco y los gates de promoción correspondientes.

> **Actualización 2026-11-12 — prefiltro financiero opt-in.** Lo anterior describe el
> comportamiento base. Por decisión del owner, los runs AUTO y LLM envían ahora
> `screening_gates.financial_prefilter: true`: con esa clave, los filtros financieros del
> operador **sí descartan** candidatas en el Cribado (métricas aproximadas), únicamente
> para decidir cuáles se ganan un Replay Nautilus completo. No aprueba ni ordena: el
> orden de la shortlist sigue siendo no financiero y "aprobada" solo sale de un fresh
> Replay. Sin la clave (MANUAL, configs anteriores) rige lo descrito arriba. Ver
> `docs/LLM_GENERATOR.md` § "Gate de actividad y prefiltro financiero del Cribado".

### 6.1 Métricas evaluadas

| Métrica | Descripción | Umbral típico |
|---------|-------------|---------------|
| **Profit Factor** | Gross Profit / Gross Loss | > 1.0 (mínimo), > 1.2 (bueno) |
| **Max Drawdown** | Pérdida máxima desde peak | < 15% (conservador), < 25% (agresivo) |
| **Win Rate** | % de trades ganadores | > 40% (mínimo), > 50% (bueno) |
| **Total Trades** | Número de operaciones | ≥ 10 (default del filtro; 30+ es más robusto) |
| **Consecutive Losses** | Máxima racha de pérdidas | < 15 |
| **Avg Trade PnL** | PnL promedio por trade | > $0 (breakeven mínimo) |
| **Stagnation** | % de puntos de la curva de capital sin nuevo máximo | < 30% |

### 6.2 Cálculo de fitness score

Aunque los filtros son binarios (pasa/no pasa), se calcula un **fitness score** numérico
en `[0.0, 1.0]` (`FitnessEvaluator._calc_fitness_score`,
`backend/generator/fitness.py`):

```python
rdr_score  = min(max(ret_dd_ratio, 0.0), 10.0) / 10.0   # Return/DD ratio, cap 10
pf_score   = min(max(profit_factor, 0.0), 5.0) / 5.0     # Profit Factor, cap 5
stag_score = 1.0 - stagnation_pct / 100.0                # anti-estancamiento
dd_score   = 1.0 - min(abs(max_dd_pct), 50.0) / 50.0     # anti-drawdown

fitness_score = (
    rdr_score  * 0.30 +
    pf_score   * 0.25 +
    stag_score * 0.25 +
    dd_score   * 0.20
)
```

No intervienen `win_rate` ni `log(total_trades)`. Los cuatro componentes se ponderan
30/25/25/20 y el resultado se clampea a `[0.0, 1.0]`.

> **Piso duro por muestra insuficiente:** si `total_trades < min_trades`, el score se
> fuerza a `0.0` directamente (sin calcular la fórmula). Sin volumen estadístico mínimo
> no hay edge medible, aunque el único trade haya sido ganador.

**Interpretación:** el score describe la fórmula sobre las métricas disponibles; en Cribado
es aproximado y no califica estrategias ni justifica ordenar o promover finalistas.

La mezcla de bases al proporcionar métricas nativas quedó [retirada como pendiente
operativo del Replay actual](../docs/REPLAY_FITNESS_COST_BASIS.md), no corregida como
fórmula. Su limitación matemática permanece documentada; reabrir antes de habilitar
ese compuesto para comparar o aprobar finalistas.

### 6.3 Filtros eliminatorios

**Los 8 filtros del evaluador económico son binarios (pass/fail).** Cada fallo agrega
una entrada a `filter_failures` y marca `passes_filters=False` en ese resultado
intermedio. El score se calcula por separado (§6.2), con el piso por muestra insuficiente
allí descrito. En SCREENING el worker sustituye después ese pase y score según §6.0;
(salvo con el prefiltro financiero opt-in de §6.0, que sí los vuelve eliminatorios en Cribado)
no interpretar estos filtros diagnósticos como rechazo final de Cribado ni como gates
suficientes de promoción (`FitnessEvaluator._check_filters`, `backend/generator/fitness.py`):

```
Filtros eliminatorios (cualquiera que falle → passes_filters=False)
  ├─ Profit Factor       < min_profit_factor        → FAIL
  ├─ |Drawdown|          > max_drawdown_pct          → FAIL
  ├─ Total Trades        < min_trades                → FAIL
  ├─ Win Rate            < min_win_rate              → FAIL
  ├─ Consecutive Losses  > max_consecutive_losses    → FAIL
  ├─ Avg Trade PnL       < min_avg_trade_pnl         → FAIL
  ├─ Stagnation          > max_stagnation_pct        → FAIL
  └─ Payout Ratio        < min_payout_ratio  (si > 0)→ FAIL
```

---

## 7. API REST del Generador

**Base URL:** `/api/generator`

### 7.1 Endpoints principales

| Método | Endpoint | Descripción |
|--------|----------|-------------|
| POST | `/run` | Inicia generación en modo AUTO |
| POST | `/run-manual` | Backtestea un YAML manual |
| POST | `/stop` | Detiene el run en curso |
| POST | `/pause` | Pausa el run |
| POST | `/resume` | Reanuda el run pausado |
| GET | `/status` | Estado del generador (idle/running) |
| GET | `/runs` | Lista historial de runs |
| GET | `/runs/{run_id}` | Detalle de un run |
| GET | `/runs/{run_id}/strategies` | Estrategias de un run |
| GET | `/strategies/{id}` | Detalle de una estrategia |
| GET | `/strategies/{id}/yaml` | Descargar YAML de la estrategia |
| POST | `/strategies/{id}/save` | Guardar YAML sujeto a gates; no arma mainnet |
| DELETE | `/runs/{run_id}` | Eliminar un run |
| GET | `/catalog` | Catálogo de indicadores disponibles |

### 7.2 Ejemplos de uso

**Iniciar generación AUTO (LONG, orderflow, 10 estrategias):**

```bash
curl -X POST http://localhost:8000/api/generator/run \
  -H "Content-Type: application/json" \
  -d '{
    "mode": "auto",
    "combinator": {
      "modules": ["orderflow"],
      "direction": "LONG",
      "backtest_mode": "precise",
      "max_strategies": 10,
      "sl_range": [0.3, 0.8],
      "sl_step": 0.1,
      "tp1_range": [1.5, 2.0],
      "tp2_range": [2.5, 3.5]
    },
    "date_from": "2026-01-01",
    "date_to": "2026-03-01",
    "min_profit_factor": 1.2,
    "min_trades": 20,
    "min_win_rate": 45
  }'
```

**Backtest manual de un YAML:**

```bash
curl -X POST http://localhost:8000/api/generator/run-manual \
  -H "Content-Type: application/json" \
  -d '{
    "yaml_content": "name: mi_estrategia\ndirection: LONG\nrequired_conditions:\n  - module: orderflow\n    indicator: delta_current\n    timeframe: 5m\n    operator: \">\"\n    value: 50\n    description: Delta positivo 5m\nstop_loss:\n  type: fixed_pct\n  value: 0.5\ntake_profit:\n  type: rr_ratio\n  value: 2.0",
    "date_from": "2026-01-01",
    "date_to": "2026-02-01"
  }'
```

**Ver progreso en tiempo real:**

```bash
# Conectarse al WebSocket y escuchar mensajes type='generator_progress'
# Los eventos incluyen:
# - total_strategies: Total a generar
# - tested: Ya backtesteadas
# - passed: Que pasaron filtros
# - failed: Que fallaron
# - current_strategy: Nombre de la actual
# - elapsed_seconds: Tiempo transcurrido
```

**Guardar estrategia después del Replay fresco y los gates aplicables:**

```bash
curl -X POST http://localhost:8000/api/generator/strategies/42/save
# Copia el YAML a backend/signals/strategies/
```

> **⚠️ HARD GATE (SCREENING → producción):** `POST /strategies/{id}/save` **rechaza con HTTP 422**
> cualquier estrategia con `result_class="SCREENING"` que no tenga un Replay Nautilus fresco
> validado — es decir, salvo que `fitness_json.promoted_to_nautilus_run_id` esté registrado
> (`backend/api/generator_routes.py`). El Cribado (SCREENING) da PnL/WR aproximados y NO se puede
> confiar para producción. Acción requerida: correr "Validate fresh" (Replay Nautilus,
> `cache_mode=none`) sobre esa estrategia; recién con la promoción registrada el save se permite.
> El gate es **fail-closed**: si la fila no se puede leer, el save se rechaza (HTTP 500) en lugar
> de saltarse la verificación.

### 7.3 Progreso vía WebSocket

El generador emite eventos en tiempo real:

```json
{
  "type": "generator_progress",
  "run_id": "gen_1712345678",
  "status": "running",
  "total_strategies": 50,
  "tested": 23,
  "passed": 5,
  "failed": 18,
  "current_strategy": "delta_sat_vwap_0.5",
  "elapsed_seconds": 145.3,
  "estimated_remaining_seconds": 189.7
}
```

---

## 8. Flujo de Trabajo Recomendado

### 8.1 Descubrimiento de estrategias (Modo AUTO)

```
PASO 1: Configurar búsqueda amplia
  └─ modules: [orderflow, general]  # compatibles con Cribado según catálogo
  └─ direction: LONG (o SHORT)
  └─ max_strategies: 100 (o más)
  └─ sl_range: [0.3, 0.8] con step 0.1
  └─ Filtros permisivos: min_profit_factor=1.0, min_win_rate=40%

PASO 2: Ejecutar generación
  └─ POST /api/generator/run
  └─ Monitorear progreso vía WebSocket

PASO 3: Filtrar candidatas por señales generadas
  └─ GET /api/generator/runs/{run_id}/strategies
  └─ No rankear por PnL, WR ni fitness aproximados de Cribado

PASO 4: Validar finalistas
  └─ Ejecutar Replay Nautilus fresco (Validate fresh, cache_mode=none)
  └─ Evaluar PnL y trades; verificar consistencia entre períodos (walk-forward)

PASO 5: Guardar si corresponde
  └─ POST /api/generator/strategies/{id}/save, sujeto a sus gates
  └─ Guardar el YAML no arma mainnet; seguir el ladder de promoción
```

### 8.2 Validación de idea (Modo MANUAL)

```
PASO 1: Escribir YAML con la lógica deseada

PASO 2: Ejecutar backtest manual
  └─ POST /api/generator/run-manual
  └─ Filtros desactivados (pasan todos)

PASO 3: Comprobar señales
  └─ GET /api/generator/strategies/{id}
  └─ No inferir edge del PnL, WR ni fitness aproximados de Cribado

PASO 4: Validar con Replay Nautilus fresco y evaluar PnL
  └─ Si corresponde, guardar sujeto a gates; si no, ajustar YAML y repetir
```

---

## 9. Limitaciones y Consideraciones

### 9.1 No es un sistema genético (modo AUTO)

> Aplica al **combinator AUTO**. El **LLM Designer** (ver `docs/LLM_GENERATOR.md`) opera distinto:
> un LLM diseña las estrategias con arquetipos y feedback iterativo. Ninguno de los dos usa
> algoritmos genéticos ni ML clásico.

El combinator AUTO **NO usa**:
- ❌ Algoritmos genéticos (crossover, mutación, selección natural)
- ❌ Machine learning (redes neuronales, random forests)
- ❌ Optimización bayesiana
- ❌ Grid search inteligente

El generador **SÍ usa**:
- ✅ Combinaciones exhaustivas (o muestreo aleatorio)
- ✅ Backtesting real contra datos históricos
- ✅ Filtros estadísticos tradicionales

**Ventaja:** Más simple, interpretable, no requiere entrenamiento.
**Desventaja:** No aprende de estrategias previas, puede generar combinaciones similares.

### 9.2 Complejidad combinatoria

El número de estrategias posibles crece exponencialmente:

```
Estrategias = Required_disponibles × 
              (Combinaciones_optionales_0 + Combinaciones_optionales_1 + ...) ×
              Valores_SL

Ejemplo:
  5 required × (1 + 10 + 45 + 120) combos × 6 SL = 5,280 estrategias
```

Por eso existe `max_strategies` — para limitar la búsqueda.

### 9.3 Overfitting

⚠️ **Advertencia:** Generar muchas estrategias y quedarse con la que mejor backtestea
en el período elegido es **overfitting**.

**Mitigaciones:**
- Usar períodos largos (mínimo 2-3 meses)
- Validar walk-forward (entrenar en Ene-Feb, validar en Mar)
- Requerir mínimo de trades (>30, idealmente >50)
- No ajustar filtros hasta que "salga una buena"

### 9.4 Disponibilidad de indicadores

`available_in` conserva etiquetas históricas Legacy, no una matriz de modos ejecutables.
El runtime Nautilus usa `precise`. **Cribado no tiene feed depth** y rechaza fail-closed
estrategias que lo requieren; no recurras a `full`, que está retirado. Las claves depth
soportadas requieren **Replay Nautilus fresco** con los datos correspondientes; su trust tier
SCREENING-only sigue siendo no promovible, incluso después de ese replay. Consultá claves,
feeds y límites actuales en [Backtest Indicator Tiers](../docs/BACKTEST_INDICATOR_TIERS.md).

---

## 10. Catálogo Completo de Indicadores

Endpoint para obtener el catálogo dinámico:

```bash
curl http://localhost:8000/api/generator/catalog
```

Respuesta ilustrativa: `available_in` contiene metadata histórica Legacy, no modos ejecutables
ni garantía de disponibilidad en Nautilus (ver §9.4).

```json
[
  {
    "name": "delta_current",
    "module": "orderflow",
    "role": "required",
    "direction": "BOTH",
    "timeframes": ["5m", "15m"],
    "data_type": "float",
    "available_in": ["fast", "precise", "full"],
    "family": "delta",
    "description": "Delta (compras - ventas) del timeframe"
  },
  {
    "name": "sat_on_bid",
    "module": "depth",
    "role": "optional",
    "direction": "BOTH",
    "timeframes": [null],
    "data_type": "bool",
    "available_in": ["full"],
    "family": "depth",
    "description": "Comprador institucional activo en DOM"
  }
]
```

---

## 11. Ejemplo Completo: Workflow de Descubrimiento

### Configuración para encontrar estrategias LONG en tendencia alcista:

```json
{
  "mode": "auto",
  "combinator": {
    "modules": ["orderflow", "general"],
    "num_indicators": [2, 4],
    "direction": "LONG",
    "timeframes": ["5m", "15m"],
    "allowed_market_modes": ["TRENDING_BULLISH", "RANGE"],
    "backtest_mode": "precise",
    "sl_range": [0.3, 0.6],
    "sl_step": 0.1,
    "tp1_range": [1.5, 2.0],
    "tp2_range": [2.5, 3.5],
    "max_hold_range": [1800, 3600],
    "trailing_enabled": true,
    "trailing_type": "structure",
    "max_strategies": 100,
    "sizing_mode": "convergence",
    "base_pct": 1.0,
    "per_extra_optional": 0.25,
    "max_pct": 2.5
  },
  "date_from": "2026-01-01",
  "date_to": "2026-03-15",
  "initial_capital": 500,
  "leverage": 5,
  "min_profit_factor": 1.2,
  "max_drawdown_pct": 20,
  "min_trades": 25,
  "min_win_rate": 45,
  "seed": 42,
  "shuffle": true
}
```

### Resultado esperado:

- Genera ~100 estrategias combinando indicadores orderflow + general
- Backtestea cada una en el período Enero-Marzo 2026
- Aplica filtros: PF>1.2, DD<20%, WR>45%, Trades>25
- Guarda las que pasan en SQLite con sus métricas
- Permite revisar señales; no rankear por fitness de Cribado ni promover por sus métricas
- Exige Replay Nautilus fresco para evaluar PnL antes de guardar, sujeto a gates

---

*Documento generado: 3 de abril 2026*
*Versión: RTB-Flow v1.0*
