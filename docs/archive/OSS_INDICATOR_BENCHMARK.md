# OSS Indicator Benchmark — RTB-Flow vs GitHub

> **Benchmark estratégico Fase 1** (2026-06-30): mapeo de indicadores y repos open-source con tracción real frente al stack RTB-Flow (Módulos 3.0 / 3.1 / 3.2).
>
> **No es una auditoría forense** — no clonó ni comparó código línea a línea. Sirve para decidir **qué agregar**, **dónde ya vas fuerte** y **qué validar después**.
>
> **Referencias internas:**
> - Inventario técnico completo: [`manual/INDICATOR_MODULES_3X.md`](../manual/INDICATOR_MODULES_3X.md)
> - Indicadores usables en YAML hoy: [`docs/BACKTEST_INDICATOR_TIERS.md`](BACKTEST_INDICATOR_TIERS.md)
> - Deuda Nautilus / depth: [`docs/NAUTILUS_STATUS.md`](NAUTILUS_STATUS.md)
> - Fidelidad y ladder: [`docs/STRATEGY_PROMOTION_WORKFLOW.md`](STRATEGY_PROMOTION_WORKFLOW.md)

---

## 1. Respuesta corta

**RTB-Flow está por encima de casi todo el OSS en order flow agresivo + depth pasivo.** No hay un error conceptual grave en la arquitectura (registry, módulos paralelos, horizontes unificados delta/CVD/absorción, listener pattern en BookTracker).

**Deudas reales:** depth en Nautilus, VPIN/OFI académico, señales binarias en depth, footprint intra-barra, umbrales sin validar (Paso 6).

**ROI inmediato:** cerrar fidelidad Nautilus + validar umbrales **antes** de copiar más repos o sumar indicadores.

---

## 2. Metodología (qué sí / qué no)

### Qué sí se hizo

| Paso | Implicación |
|------|-------------|
| Lectura de `INDICATOR_MODULES_3X.md` | Inventario real 3.0 / 3.1 / 3.2 |
| Búsqueda GitHub (`gh search`) | order flow, footprint, CVD, VPIN, OFI, depth, sweep… |
| ~30 repos revisados | stars, forks, descripción, actividad |
| Contraste por **familias** | no solo nombres: “¿absorción automática o solo chart?” |
| Revisión código a nivel módulo | sub-calculadores en `general/` y `orderflow/` |

### Qué NO se hizo (Fase 2 pendiente)

| Falta para auditoría profunda | Por qué importa |
|-------------------------------|-----------------|
| Clonar repos y leer cada algoritmo | Saber si tu absorción percentil v3 es mejor/peor que NT8 kit |
| Comparar fórmulas archivo por archivo | “Está bien” vs “está mal” con evidencia numérica |
| Backtests cruzados mismos datos | Única prueba dura de mejor/peor |
| Cobertura exhaustiva GitHub | Solo repos relevantes por búsqueda + tracción |
| Papers (VPIN, OFI) vs implementación | Saber si conviene portar y cómo |

> [!NOTE]
> Los conteos de ⭐ son **punto en el tiempo** (jun 2026). Actualizar si se reutiliza el doc meses después.

---

## 3. Qué maneja RTB-Flow (resumen)

| Módulo | Enfoque | Sub-sistemas clave |
|--------|---------|-------------------|
| **3.0 General** | Contexto precio/volumen | VWAP multi-período, Volume Profile (VPOC/VAH/VAL), VolumeAnalyzer, TradeActivity (WHALE/RETAIL), OI, Top Trader L/S, Funding, PriceLevel + 48 indicadores breakout |
| **3.1 Order Flow** ⭐ | Flujo agresivo (`aggTrade`) | Delta, CVD + divergencias, Absorción (percentil v3 + clusters), Imbalance footprint 3:1, Whales, Sweeps, Trapped, Liquidaciones, Level Rejection, Footprint por barra |
| **3.2 Depth** | Orderbook pasivo (100ms) | BookTracker, Walls, PassiveLevels (MAD), Spoofing, Stacking/Pulling, LTHT, Layering, Exhaustion, Passive Absorption, Flipping, PayMovement |

**Diferenciador:** 90+ indicadores con convergencia YAML — la mayoría de repos OSS solo cubren visualización o 2–3 métricas (delta/CVD/footprint).

---

## 4. Repositorios GitHub por categoría

### Tier A — Alta tracción (infra / plataforma)

| Repo | ⭐ (aprox.) | Overlap con RTB-Flow |
|------|------------|----------------------|
| [freqtrade/freqtrade](https://github.com/freqtrade/freqtrade) | 51.9k | Bot genérico; **no** order flow nativo. Referencia arquitectura live/backtest |
| [nautechsystems/nautilus_trader](https://github.com/nautechsystems/nautilus_trader) | 24.3k | Motor canónico RTB-Flow; indicadores técnicos 3.3, **no** stack 3.1/3.2 completo |
| [hummingbot/hummingbot](https://github.com/hummingbot/hummingbot) | 19.0k | Market making / arb; microestructura limitada vs depth module |
| [Tucsky/aggr](https://github.com/Tucsky/aggr) | 1.1k | CVD, delta, liquidaciones, heatmaps — **visualización** terminal pro |
| [flowsurface-rs/flowsurface](https://github.com/flowsurface-rs/flowsurface) | 1.6k | DOM, heatmap, tape — UX Rust, **no** motor de señales |
| [Tucsky/aggr-server](https://github.com/Tucsky/aggr-server) | 207 | Backend aggr multi-exchange |

### Tier B — Order flow funcional (Python / crypto)

| Repo | ⭐ | Overlap / uso como referencia |
|------|---|------------------------------|
| [gbzenobi/CSharp-NT8-OrderFlowKit](https://github.com/gbzenobi/CSharp-NT8-OrderFlowKit) | 336 | Delta, footprint, absorción, imbalances — concepto muy parecido, otro stack |
| [murtazayusuf/OrderflowChart](https://github.com/murtazayusuf/OrderflowChart) | 243 | Footprint Plotly — solo charting |
| [DegenSugarBoo/OpenBook](https://github.com/DegenSugarBoo/OpenBook) | 168 | Depth heatmap + tape (Rust) |
| [trading-code/ninjatrader-freeorderflow](https://github.com/trading-code/ninjatrader-freeorderflow) | 147 | Delta, CVD, footprint NT8 — retail pro |
| [jialuechen/flowpylib](https://github.com/jialuechen/flowpylib) | 138 | Inferencia order flow + TCA académico |
| [tysonwu/stack-orderflow](https://github.com/tysonwu/stack-orderflow) | 135 | GUI footprint (finplot) |
| [AndreaFerrante/Orderflow](https://github.com/AndreaFerrante/Orderflow) | 131 | Pipeline tick data — no detectores |
| [yt-feng/VPIN](https://github.com/yt-feng/VPIN) | 104 | **VPIN — no lo tenemos** |
| [hanxixuana/flowrisk](https://github.com/hanxixuana/flowrisk) | 99 | VPIN + riesgo de flujo |
| [python-telegramBot/crypto-liquidity-ai-trading-bot](https://github.com/python-telegramBot/crypto-liquidity-ai-trading-bot) | 92 | Sweep + depth + LOB Binance — overlap parcial 3.1/3.2 |
| [tiagosiebler/orderflow](https://github.com/tiagosiebler/orderflow) | 74 | Utilidades Node.js |
| [srlcarlg/srl-ctrader-indicators](https://github.com/srlcarlg/srl-ctrader-indicators) | 67 | TPO, Weis/Wyckoff, order flow ticks |
| [srlcarlg/srl-python-indicators](https://github.com/srlcarlg/srl-python-indicators) | 43 | TPO + footprint Python |
| [txu2014/binance_orderflow](https://github.com/txu2014/binance_orderflow) | 34 | Delta ticks Binance — **subset** de 3.1 |
| [Azhagesan-dev/OrderFlowMap](https://github.com/Azhagesan-dev/OrderFlowMap) | 26 | CVD, VP, walls, DOM — Bookmap-lite HTML |
| [kostyafarber/crypto-lob-data-pipeline](https://github.com/kostyafarber/crypto-lob-data-pipeline) | 25 | **OFI-LOB** vía Kafka — distinto al imbalance footprint |
| [ajcutuli/OFI_NN_Project](https://github.com/ajcutuli/OFI_NN_Project) | 23 | OFI + ML — research |
| [nssanta/quant-order-book](https://github.com/nssanta/quant-order-book) | 16 | CVD, delta, heatmap multi-exchange |
| [mahmoud20138/OrderFlow-Analysis-Pro](https://github.com/mahmoud20138/OrderFlow-Analysis-Pro) | 15 | Footprint + delta + VP + patterns (Bybit) |
| [PhamNhinh/kline-orderbook-chart](https://github.com/PhamNhinh/kline-orderbook-chart) | 12 | Footprint + liq heatmap + OB |
| [endegenaassefa/footprint_analyzer](https://github.com/endegenaassefa/footprint_analyzer) | 7 | POC, delta, VA ticks (Sierra Chart style) |
| [nssanta/Elite-Metrics-Trade-Bybit](https://github.com/nssanta/Elite-Metrics-Trade-Bybit) | 0 | 30+ métricas Polars (CVD, imbalance, exhaustion) — spec sólida |

### Tier C — Depth / LOB / simulación

| Repo | ⭐ | Overlap |
|------|---|---------|
| [devmenon23/Limit-Order-Book](https://github.com/devmenon23/Limit-Order-Book) | 43 | LOB C++ HFT — matching, no retail |
| [0xd3lbow/aggr.template](https://github.com/0xd3lbow/aggr.template) | 55 | Plantillas delta para aggr |

### Tier D — Liquidity sweep SMC (no equivalente)

Repos tipo NadirAliAliOfficial/trading-scanner, jcornierfra/* — sweeps en price action / swings, **no** barridas tick-level como `SweepDetector`. No son equivalentes.

### Índice rápido por familia (Fase 2)

| Familia | Repos referencia |
|---------|------------------|
| Absorción / footprint / imbalance | gbzenobi NT8 kit, ninjatrader-freeorderflow, footprint_analyzer |
| Delta / CVD crypto | txu2014/binance_orderflow, Tucsky/aggr |
| VPIN | yt-feng/VPIN, hanxixuana/flowrisk |
| OFI-LOB | kostyafarber/crypto-lob-data-pipeline, ajcutuli/OFI_NN_Project |
| Depth metrics | nssanta/Elite-Metrics-Trade-Bybit, nssanta/quant-order-book |
| TCA / académico | jialuechen/flowpylib |
| Terminal UX | Tucsky/aggr, flowsurface-rs/flowsurface |

---

## 5. Comparación dimensional

```text
┌ Repos OSS populares ─┐                      ┌ RTB-Flow ─────────────────────────────┐
│ aggr / flowsurface   │                      │ 3.0 General ──┐                       │
│ footprint charts   │  visualiza             │ 3.1 Order Flow ├──▶ Motor Señales YAML │
│ VPIN / OFI libs    │                      │ 3.2 Depth ─────┘                       │
└──────────────────────┘                      └───────────────────────────────────────┘
```

| Dimensión | RTB-Flow | aggr / flowsurface (1k–1.6k⭐) | freqtrade / hummingbot (19k–52k⭐) |
|-----------|----------|-------------------------------|-----------------------------------|
| Delta / CVD multi-TF | ✅ Completo + seed klines | ✅ Visualización excelente | ❌ No nativo |
| Absorción + clusters | ✅ Percentil v3 + consecutividad | ⚠️ Básico o manual | ❌ |
| Imbalance footprint 3:1 stacked | ✅ | ✅ En charts | ❌ |
| Trapped traders | ✅ | ❌ Raro en OSS | ❌ |
| Sweeps tick-level | ✅ | Parcial (tape) | ❌ |
| Spoofing / stacking / pulling | ✅ Módulo 3.2 completo | ⚠️ Walls en heatmap | ❌ |
| Whale / aggressive tracking | ✅ | ✅ Tape filters | ❌ |
| VPIN / toxicidad informada | ❌ | ❌ | ❌ |
| OFI desde LOB (académico) | ❌ | ❌ | ❌ |
| Market Profile / TPO sesión | ❌ (tenemos VP, no TPO clásico) | ❌ | ❌ |
| Motor señales + backtest fiel | ✅ Nautilus (parcial) | ❌ Solo UI | ✅ Bot, sin tu OF |
| Iceberg / hidden liquidity | ❌ | ❌ | ❌ |

> En profundidad de **detectores**, RTB-Flow supera al ~95% del OSS. Donde no compite: **UI terminal** (aggr/flowsurface/Bookmap) y **métricas académicas** (VPIN, OFI).

---

## 6. Huecos externos — indicadores que OSS tiene y RTB-Flow no (o no equivalente)

> Solo **huecos nuevos** — no mejoras de lo existente (intrabar exits, umbrales spoofing, etc.). **TPO descartado** por decisión de producto.

### Prioridad alta — edge real en crypto

| # | Pendiente | Qué responde | Referencia | Datos / módulo |
|---|-----------|--------------|------------|----------------|
| 1 | **VPIN** (toxicidad flujo) | ¿Hay trading informado / veneno en el flujo? | yt-feng/VPIN, flowrisk | aggTrades → 3.1 |
| 2 | **OFI-LOB** | Presión desde cambios en el book, no trades agresivos | crypto-lob-data-pipeline, OFI_NN_Project | depth → 3.2 |
| 3 | **Gradiente presión bid/ask** | Liquidez concentrada cerca del spread | Elite-Metrics | depth → 3.2 |
| 4 | **Depth proxy** (cerca vs lejos) | Book “pesado” arriba/abajo o solo lejos | Elite-Metrics | depth → 3.2 |
| 5 | **Spread en bps** | Costo de cruzar el mercado | Elite-Metrics | depth → 3.2 (hoy: `dom_spread` sin bps) |
| 6 | **POI** (Point of Imbalance) | Nivel frágil footprint — opuesto al POC | gbzenobi NT8 kit | aggTrades → 3.1 / footprint |

> **OFI-LOB ≠ imbalance footprint 3:1** — son complementarios.

### Prioridad media

| # | Pendiente | Notas |
|---|-----------|-------|
| 7 | Flow EMA | Elite-Metrics `flow_ema_*` |
| 8 | Trade velocity Z-score | Parcial overlap: `TradeActivityAnalyzer` `trades_{tf}_percentile` |
| 9 | Exhaustion % cuantitativo book | Parcial overlap: `ExhaustionDetector` (ratio 0.2×avg) |
| 10 | Change-point bayesiano (régimen) | flowpylib |
| 11 | Index α (quant book) | quant-order-book |
| 12 | Patrones automáticos order flow | OrderFlow-Analysis-Pro — research |
| 13 | Mapa liquidaciones históricas por nivel | PhamNhinh, aggr — extensión `LiquidationTracker` |

### Prioridad baja / investigación

| # | Pendiente | Por qué baja |
|---|-----------|--------------|
| 14 | Metaórdenes / iceberg | Difícil con aggTrades públicos |
| 15 | Price impact / Kyle's lambda | TCA, no señal entrada |
| 16 | Slippage / TCA | Post-trade |
| 17 | ML sobre OFI | Research; validar mucho |
| 18 | Multi-exchange | Binance-first |

### Ya tenemos (no duplicar)

| Ellos lo nombran | RTB-Flow |
|------------------|----------|
| CVD, delta, absorción | Módulo 3.1 |
| VWAP + desviación | 3.0 `price_vs_vwap_*` |
| Whale / large trades | AggressiveOrderTracker + WHALE/RETAIL |
| Volumen inusual / Z-score | VolumeAnalyzer + TradeActivity |
| POC / VAH / VAL footprint | FootprintCalculator |
| Liquidaciones (eventos) | LiquidationTracker |
| Imbalance footprint 3:1 | ImbalanceCalculator |

---

## 7. Deudas internas — gaps de fidelidad y calidad (no “estás mal vs GitHub”)

### Prioridad alta (edge + fidelidad)

| Gap | Por qué importa | Referencia |
|-----|-----------------|------------|
| **Módulo 3.2 en Nautilus** | Estrategias depth ciegas en backtest canónico | `CLAUDE.md`, `NAUTILUS_STATUS.md` |
| **Footprint intra-barra** | Imbalances solo al cierre de vela | `INDICATOR_MODULES_3X.md` §9.1 |
| **VPIN / OFI** | Ver §6 | Repos Tier B |
| **Granularidad depth (no booleano)** | Spoofing 2 BTC = 50 BTC hoy | §9.1 + §7.2 manual |

### Prioridad media (calidad de señal)

| Gap | Detalle |
|-----|---------|
| Umbrales CVD divergencia | “2 barras = STRONG” — heurística; **Paso 6** pendiente |
| Imbalance sin seed histórico | Arranque en frío vs delta/CVD con seed klines |
| Depth @100ms | Sweeps/spoofing sub-100ms se pierden |
| **PayMovementDetector** | Existe; **no integrado** al registry / motor |
| Market Profile / TPO | **Descartado** — no backlog |
| Iceberg detection | Ningún OSS lo hace bien; Bookmap comercial |

### Prioridad baja (producto)

| Gap | Detalle |
|-----|---------|
| UI tipo aggr/flowsurface | Monitoreo/debug, no señales |
| Multi-exchange | Binance-first |

### Deficiencias documentadas (severidad)

| Tipo | Evidencia | Severidad |
|------|-----------|-----------|
| Fidelidad backtest | 3.2 depth no en Nautilus; Cribado PnL no confiable | **Alta** |
| Latencia datos | depth@100ms, OI poll 60s | Media |
| Señales binarias depth | spoofing, sat_on_bid sin fuerza/duración | Media |
| Detectores inmaduros | Exhaustion, Flipping — §10.2 baja confiabilidad | Media |
| Parálisis por análisis | 90+ indicadores sin scoring cross-module unificado | Media |
| Heurísticas sin validar | Absorción / CVD — Paso 6 | Media |

---

## 8. Fortalezas RTB-Flow vs OSS

- **Absorción v3 percentil** — OSS suele usar z-score fijo o visual manual
- **Trapped + Sweep + Liquidaciones** en un solo pipeline Python
- **Depth pasivo** (spoofing, stacking, pulling, LTHT, layering) — casi inexistente en OSS abierto
- **Convergencia YAML** required/optional — aggr/footprint no tienen motor de señales
- **Seed histórico delta** desde klines Binance al arranque

### No es error — contexto a tener claro

- Comparar con **Bookmap / ATAS / Sierra** (comercial) en UX y L2 full no es justo
- Sweeps **SMC TradingView** ≠ `SweepDetector` microestructural
- **freqtrade 52k⭐** = comunidad bot, no mejor order flow

---

## 9. Niveles de confianza por tipo de conclusión

| Conclusión | Confianza |
|------------|-----------|
| Order flow agresivo mejor que casi todo OSS | **Alta** |
| No hay error conceptual grave | **Alta** |
| Faltan VPIN / OFI / footprint intrabar | **Media-alta** |
| Delta/CVD/absorción mejor que repo X | **Media** (por categoría, no código lado a lado) |
| Umbral CVD divergencia (2 velas) es óptimo | **Baja** — requiere Paso 6 / backtest |

---

## 10. Roadmap recomendado

| Orden | Acción | Tipo |
|-------|--------|------|
| 1 | Portar **Módulo 3.2 Depth** a Nautilus | Fidelidad |
| 2 | **Footprint intra-barra** | Fidelidad / señal |
| 3 | **VPIN + OFI-LOB** | Hueco externo |
| 4 | **Scoring no-binario** depth | Deuda interna |
| 5 | **Paso 6** — validar umbrales antes de más indicadores | Calidad |

> [!TIP]
> El siguiente paso con más ROI **no es copiar otro repo**: es cerrar fidelidad Nautilus + Paso 6.

---

## 11. Fases de trabajo pendientes

| Fase | Alcance | Estado |
|------|---------|--------|
| **Fase 1** | Mapeo OSS (este documento) | ✅ Hecho |
| **Fase 2A** | Matriz indicador-por-indicador vs `backend/indicators/` | Pendiente |
| **Fase 2B** | Forense selectivo: Absorción → Imbalance/POI → Delta/CVD (2 repos/familia + diff numérico aggTrades) | Pendiente |
| **Fase 3** | Implementar huecos + Replay Nautilus para PnL | Pendiente |

### Metodología Fase 2B (evitar explosión de tokens)

- **1 familia** a la vez
- **2 repos** referencia por familia
- **Diff numérico** en ventana corta aggTrades
- Matriz técnica: fórmula, ventana, reset, seed, salida (bool vs score)

---

## 12. Veredicto final

| Pregunta | Respuesta |
|----------|-----------|
| ¿Atrasados vs GitHub? | **No** en detectores 3.1/3.2; **sí** en VPIN/OFI y UI terminal |
| ¿Bugs conceptuales? | **No evidentes**; sí gaps de fidelidad (depth en Nautilus) |
| ¿Qué incorporar primero? | Depth Nautilus → intrabar → VPIN/OFI → scoring depth |
| ¿Documentación coherente? | **Sí** — `INDICATOR_MODULES_3X.md` documenta limitaciones §7–9 |

---

## Changelog

| Fecha | Cambio |
|-------|--------|
| 2026-06-30 | Benchmark Fase 1 — investigación Composer + consolidación docs |