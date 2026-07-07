# ADR-0010 — Arquitectura de dos motores (Legacy `backend/` vs Canónico `backend_nautilus/`)

**Estado:** Accepted
**Fecha:** 2026 (registro consolidado; la decisión precede a este ADR)
**Contexto:** `backend/` (motor Legacy), `backend_nautilus/` (motor Nautilus canónico)
**Relacionado:** `docs/NAUTILUS_STATUS.md` (estado/roadmap/gates), `docs/DEPRECATION_BACKEND_OLD.md`, `docs/archive/MIGRACION_NAUTILUS.md`

> Registro autoritativo de la decisión "dos motores". `CLAUDE.md` mantiene un resumen operativo
> (secciones "AVISO: Arquitectura de dos motores" + "Terminología canónica de backtesting"); este ADR
> es la fuente de verdad de la decisión y su racional.

---

## Contexto

RTB-Flow arrancó con un motor Python puro escrito desde cero (`backend/`). Ese motor corre indicadores,
señales, backtest (fast/precise/full), supervisor 24/7, FastAPI, AI Analysis Engine y el LLM Generator.
Su backtester valida estrategias que eventualmente operan con **capital real**, lo que hace de la
fidelidad backtest ↔ live/paper/real la regla más importante del proyecto. El motor legacy no garantiza
esa fidelidad con paridad de kernel: su simulador de fills es propio y su path de live no comparte kernel
con el de backtest.

Se evaluó (1) endurecer el motor legacy, (2) reescribir desde cero, (3) adoptar NautilusTrader como
backbone. Ver `docs/NAUTILUS_STATUS.md` §2 para la comparativa NautilusTrader vs hftbacktest.

---

## Decisión

**Adoptar NautilusTrader (`backend_nautilus/`) como el motor CANÓNICO** — mismo kernel, mismos adapters
y mismo código de estrategia en backtest, paper y futura ejecución real — y poner el motor Legacy
(`backend/`) **en retiro**. Todo desarrollo nuevo va en Nautilus.

### Motor Legacy (`backend/`) — en retiro, pero parcialmente vivo

NO se elimina de golpe. Sigue vivo para:

- **Supervisor 24/7** (backend + HFRecorder + frontend).
- **FastAPI** (rutas live, DOM, recorders).
- **AI Analysis Engine** (lectura personal de Ramiro; NO alimenta el Motor de Señales).
- **Rutas del LLM Generator** (código en `backend/generator/`, pero el screening default ya rutea a
  Cribado Nautilus).
- **Módulo 3.2 Depth COMPLETO** (live + AI Engine) vía `BookTracker`.

El AI Engine, el supervisor y FastAPI NO afectan la fidelidad del backtest. El LLM Generator SÍ influía,
por eso su screening default se migró a Nautilus Cribado. NO modificar el motor legacy sin necesidad.

### Motor Nautilus (`backend_nautilus/`) — canónico, UN motor con 3 modos

Es **UN solo motor** (`BacktestEngine`) que comparte todo el stack y expone **3 modos** (no son 3
motores):

| Modo | Qué hace | Flag | Fidelidad |
|------|----------|------|-----------|
| **Cribado (cache)** | Filtro rápido desde snapshots 5m. Solo "¿genera señales?"; NUNCA confiar PnL/WR | `--use-nautilus-cache` | ❌ aproximado (exits al cierre de vela 5m, gap by-design) |
| **Replay compat** | Ticks→indicadores; fills con `TradeSimulator` (baseline/debug) | `--execution-mode compat_fixed_slippage` | ⚠️ baseline, no fiel a real |
| **Replay Nautilus** | Ticks→indicadores; fills del `SimulatedExchange` | default (`nautilus_trade_fill`) | ✅ el fiel a paper/real |

**Ladder de promoción:** Cribado (filtrar candidatos) → Replay Nautilus (validar PnL de finalistas) →
paper → testnet → real. Replay compat = solo debug/baseline.

### Terminología crítica (evita confusión)

- **DOS `simulator.py`:** `backend/backtest/simulator.py` es el simulador del **motor Legacy**;
  `backend_nautilus/backtest/simulator.py` (`TradeSimulator`) es un **modelo de fills DENTRO de
  Nautilus** (rol compat/baseline). `TradeSimulator` NO es el motor Legacy.
- **Modos legacy `fast`/`precise`/`full`** están en retiro — no usar para estrategias nuevas.

---

## Guardrail crítico ("migration complete")

La migración NO se considera completa hasta que `YAMLSignalStrategy` envíe órdenes Nautilus y los
fills/PnL salgan del `SimulatedExchange`/eventos Nautilus. El `TradeSimulator` es modo
compatibilidad/paridad, no la ejecución final. Los criterios formales de "migration complete" viven en
`docs/NAUTILUS_STATUS.md` §5.

---

## Consecuencias

- Coexisten dos árboles de código durante el retiro. Regla de oro: **todo lo nuevo en Nautilus; Legacy
  solo mantenimiento**.
- Los módulos de indicadores y el Motor de Señales son **agnósticos al origen de datos** — el mismo
  código corre en live y backtest; solo cambia de dónde vienen los datos y a dónde van las órdenes.
- El Módulo 3.2 Depth queda partido: COMPLETO en Legacy; PARCIAL en Nautilus (DOM/WALLS/STACKING/
  EXHAUSTION SCREENING-only). Ver `docs/NAUTILUS_STATUS.md` y `docs/BACKTEST_INDICATOR_TIERS.md`.

---

## Referencias

- `docs/NAUTILUS_STATUS.md` — estado, roadmap por fases, fidelity gates, criterios de migration-complete
- `docs/DEPRECATION_BACKEND_OLD.md` — qué del motor Legacy sigue vivo y qué está en retiro
- `docs/STRATEGY_PROMOTION_WORKFLOW.md` — ladder backtest → screening → paper → testnet → real
- `docs/archive/MIGRACION_NAUTILUS.md` — narrativa histórica de la migración
