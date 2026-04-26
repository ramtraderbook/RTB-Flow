# Propuesta de Arquitectura — RTB-Flow v1.0

## Objetivo

Documentar la arquitectura actual del sistema y proponer una reorganización para soportar los 9 bloques funcionales que el proyecto necesita:
1. Data + conexiones API
2. Motor de indicadores (3.0 General, 3.1 OrderFlow, 3.2 Depth)
3. Motor de señales
4. Position Sizing + ExitManager
5. Backtesting manual
6. Generador automático/manual de estrategias
7. Análisis de sensibilidad y robustez
8. Paper Trading
9. Operativa Real

---

## 1. Diagrama de Arquitectura Propuesta

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                           CAPA DE DATOS (backend/binance/)                      │
│  ┌─────────────┐    ┌─────────────┐    ┌─────────────┐    ┌─────────────┐      │
│  │ WS Manager  │    │ REST Client │    │Aggregator   │    │ DOMProcessor│      │
│  │ (raw data)  │    │ (polling)   │    │ (bars)      │    │ (L2 book)   │      │
│  └──────┬──────┘    └──────┬──────┘    └──────┬──────┘    └──────┬──────┘      │
└─────────┼──────────────────┼──────────────────┼──────────────────┼───────────────┘
          │                  │                  │                  │
          ▼                  ▼                  ▼                  ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│                     INDICATOR REGISTRY (backend/indicators/)                     │
│  ┌─────────────────────────────────────────────────────────────────────────┐    │
│  │                    ~750+ indicadores unificados                         │    │
│  │  Módulo 3.0 General │ Módulo 3.1 Order Flow │ Módulo 3.2 Depth          │    │
│  └─────────────────────────────────────────────────────────────────────────┘    │
└─────────────────────────────┬───────────────────────────────────────────────────┘
                              │
          ┌───────────────────┼───────────────────┐
          │                   │                   │
          ▼                   ▼                   ▼
┌─────────────────┐  ┌─────────────────┐  ┌─────────────────────────────────┐
│  MOTOR DE       │  │  AI ANALYSIS    │  │  FRONTEND (monitoreo/debug)      │
│  SEÑALES        │  │  ENGINE         │  │  - Live tables                  │
│  (Paso 4)       │  │  (solo lectura) │  │  - Charts                       │
│                 │  │                 │  │  - Signal history               │
│  - SignalEngine │  │  - Claude API   │  └─────────────────────────────────┘
│  - ExitManager  │  │  - DOM SQLite   │
│  - ContextEval  │  │  - Análisis LN  │
│  - TriggerEval  │  │    (semanas)    │
│  - Freshness    │  └─────────────────┘
│  - MarketMode   │
└────────┬────────┘
         │
         │ Señal LONG/SHORT/HOLD
         │
         ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│                        EXECUTOR LAYER (Paso 8 — PENDIENTE)                        │
│                                                                                  │
│  ┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐               │
│  │  BacktestExecutor│   │ PaperExecutor   │    │ LiveExecutor   │               │
│  │  (simulado)     │    │  (simulado)     │    │  (Binance API) │               │
│  │                 │    │                 │    │                 │               │
│  │  TradeSimulator │    │ TradeSimulator  │    │ OrderManager   │               │
│  │  (memoria)      │    │ (memoria)       │    │ PositionTracker│               │
│  └────────┬────────┘    └────────┬────────┘    └────────┬────────┘               │
│           │                      │                      │                         │
│           └──────────────────────┼──────────────────────┘                         │
│                                  ▼                                                │
│                    ┌─────────────────────────────┐                                │
│                    │    POSITION MANAGER         │                                │
│                    │    (compartido)             │                                │
│                    │                             │                                │
│                    │    - Position sizing        │                                │
│                    │    - ExitManager            │                                │
│                    │    - Risk checks            │                                │
│                    └─────────────────────────────┘                                │
└─────────────────────────────────────────────────────────────────────────────────┘
                                  │
                                  ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│                         GENERATOR (Paso 7 — EXISTE)                              │
│                                                                                  │
│  ┌──────────────────────────────────────────────────────────────────────────┐   │
│  │  GeneratorEngine                                                         │   │
│  │                                                                          │   │
│  │  1. StrategyCombinator → genera combinaciones de indicadores            │   │
│  │  2. BacktestReplay (interno) → backtestea cada combinación              │   │
│  │  3. FitnessEvaluator → filtra por métricas                             │   │
│  │  4. GeneratorStorage → persiste estrategias ganadoras                  │   │
│  └──────────────────────────────────────────────────────────────────────────┘   │
│                                                                                  │
│  NOTA: El Generator usa BacktestReplay que internamente usa SignalEngine +      │
│        ExitManager + TradeSimulator. Es un "backtester programático".           │
└─────────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Estado Actual — Qué Existe y Qué Falta

### ✅ Existe y Funciona

| Bloque | Ubicación | Estado | Notas |
|--------|-----------|--------|-------|
| **Data Layer** | `backend/binance/`, `backend/engine/` | ✅ Completo | WS Manager, REST Client, Aggregator, DOM Processor |
| **Indicators 3.0** | `backend/indicators/general/` | ✅ Completo | VWAP, VPOC, OI, VolumeAnalyzer, TradeActivity, PriceLevels |
| **Indicators 3.1** | `backend/indicators/orderflow/` | ✅ Completo | Delta, CVD, Absorption, Imbalance, Trapped, Sweep |
| **Indicators 3.2** | `backend/indicators/depth/` | ✅ Completo | DOM, Pulling, Stacking, Walls, LTHT, Spoofing |
| **IndicatorRegistry** | `backend/indicators/base.py` | ✅ Completo | Bus unificado de ~110 indicadores |
| **SignalEngine** | `backend/signals/engine.py` | ✅ Completo | Evaluador de estrategias YAML |
| **ExitManager** | `backend/signals/exit_manager.py` | ✅ Completo | SL/TP/Trailing/Context/MAX Hold |
| **ContextEvaluator** | `backend/signals/context_evaluator.py` | ✅ Completo | Evaluador de contexto macro 4H |
| **TriggerEvaluator** | `backend/signals/trigger_evaluator.py` | ✅ Completo | Evaluador de triggers entry |
| **FreshnessTracker** | `backend/signals/freshness.py` | ✅ Completo | Detecta datos stale |
| **MarketModeClassifier** | `backend/signals/market_mode.py` | ✅ Completo | HH/HL, LH/LL para modo de mercado |
| **BacktestReplay** | `backend/backtest/replay.py` | ✅ Completo | 3 modos: fast/precise/full |
| **TradeSimulator** | `backend/backtest/simulator.py` | ✅ Completo | Tracker puro (no decide) |
| **GeneratorEngine** | `backend/generator/engine.py` | ✅ Completo | Generación automática de estrategias |
| **AI Analysis** | `backend/ai_analysis/` | ✅ Completo | Claude-sonnet-4-6, solo lectura |
| **DepthRecorders** | `backend/recorder/` | ✅ Completo | 30s SQLite + 1s Parquet |
| **Supervisor** | `scripts/supervisor.py` | ✅ Completo | 24/7 con auto-restart |

### ❌ No Existe (Pendiente)

| Bloque | Descripción | Prioridad | Dependencias |
|--------|-------------|-----------|--------------|
| **PositionManager** | Gestor de tamaño de posición, risk per trade, account equity | ALTA - Paso 8 | None (nuevo) |
| **LiveExecutor** | Ejecución real vía Binance API (orders, positions) | ALTA - Paso 8 | PositionManager |
| **PaperExecutor** | Simulación en vivo (sin capital real) | ALTA - Paso 9 | PositionManager, LiveExecutor skeleton |
| **SensitivityAnalysis** | Monte Carlo, Walk-Forward, Stress Testing | MEDIA - Paso 6 | BacktestReplay existente |
| **Dashboard Avanzado** | TradingView charts, multi-bot | BAJA - Paso 11 | None |

---

## 3. Contratos Entre Módulos

### 3.1 IndicatorRegistry — El "Bus" de Datos

**Responsabilidad:** Centralizar todos los indicadores para que cualquier consumidor pueda leerlos.

**Contrato:**
```python
class IndicatorRegistry:
    def get(self, name: str) -> Optional[IndicatorValue]: ...
    def get_all(self) -> Dict[str, IndicatorValue]: ...
    def get_value(self, name: str) -> Optional[float]: ...  # conveniencia
```

**Consumidores actuales:**
- `SignalEngine` — evalúa condiciones contra valores del registry
- `ContextEvaluator` — evalúa contexto macro contra registry
- `TriggerEvaluator` — evalúa triggers entry contra registry
- `ExitManager` — lee indicadores para context invalidation
- `AI Analysis` — lee indicadores para prompts de Claude
- `Frontend WS` — broadcast de indicadores para UI

### 3.2 SignalEngine — Evaluador de Estrategias

**Responsabilidad:** Leer YAMLs de estrategias y evaluar condiciones contra IndicatorRegistry. Emitir Signal o HOLD.

**Lo que NO es:** NO es un bus de señales. NO publica eventos de mercado. NO es un repositorio de indicadores.

**Contrato de entrada:**
```python
class SignalEngine:
    def __init__(self, registry: IndicatorRegistry): ...
    def load_strategies_from_dir(self, path: str) -> None: ...
    def evaluate(self, now_ms: int, price: float) -> EvaluationResult: ...
```

**Contrato de salida:**
```python
@dataclass
class EvaluationResult:
    signal: Optional[Signal]    # LONG/SHORT o None (HOLD)
    context: ContextState       # snapshot del contexto macro
    evaluations: Dict[str, Any] # debug info
```

**Consumidores:**
- `BacktestReplay` — llama `evaluate()` en cada tick de precio
- `LiveExecutor (futuro)` — llamará `evaluate()` cada 5s en live

### 3.3 ExitManager — Gestor de Salidas

**Responsabilidad:** Dado un `OpenPosition` y el `IndicatorRegistry`, decidir si cerrar posición. Retorna `ExitSignal` o `None`.

**Contrato:**
```python
class ExitManager:
    def __init__(self, registry: IndicatorRegistry, freshness_tracker: FreshnessTracker): ...
    
    def check_exit(
        self,
        position: OpenPosition,
        price: float,
        now_ms: int
    ) -> Optional[ExitSignal]: ...
```

**Importante:** ExitManager es IGUAL para backtest, paper y live. La lógica de decisión es la misma. Lo que cambia es quién ejecuta el cierre.

**Consumidores:**
- `BacktestReplay` — llama `check_exit()` después de cada price update
- `LiveExecutor (futuro)` — llamará `check_exit()` en cada ciclo de evaluación

### 3.4 TradeSimulator — Tracker de Backtest

**Responsabilidad:** Registrar aperturas y cierres de posiciones en memoria. Calcular MAE/MFE, equity curve, drawdown. NO decide cuándo cerrar.

**Contrato:**
```python
class TradeSimulator:
    def open_position(self, signal: Signal, price: float, now_ms: int) -> int: ...
    def on_exit_signal(self, exit_signal: ExitSignal, price: float, now_ms: int) -> SimulatedTrade: ...
    def on_price_update(self, price: float, now_ms: int) -> None: ...  # solo actualiza MAE/MFE
    def get_trades(self) -> List[SimulatedTrade]: ...
    def get_equity_curve(self) -> List[Tuple[int, float]]: ...
```

**Lo que NO hace:** NO evalúa SL/TP. NO llama a ExitManager. Solo registra lo que le dicen.

### 3.5 BacktestReplay — Orquestador de Backtests

**Responsabilidad:** Cargar datos históricos, pasarlos por indicadores, evaluar estrategias con SignalEngine, y registrar trades con TradeSimulator.

**Flujo interno:**
```
DataLoader → aggTrades/klines
    ↓
Indicators (update en cada tick)
    ↓
SignalEngine.evaluate() → Signal o None
    ↓
TradeSimulator.open_position() (si señal)
    ↓
ExitManager.check_exit() (en cada price update)
    ↓
TradeSimulator.on_exit_signal() (si cierre)
```

**Contrato:**
```python
class BacktestReplay:
    async def run(
        self,
        config: BacktestConfig,
        strategies_dir: str,
        db: Optional[Database] = None
    ) -> dict: ...
```

**Retorna:** `{metrics, trades, equity_curve, report_dir, run_id}`

---

## 4. Arquitectura del PositionManager (NUEVO)

### 4.1 Justificación

Actualmente:
- `SignalEngine` tiene `position_open: Optional[str]` y `position_strategy: Optional[str]` (primitivos)
- `BacktestReplay` crea un `TradeSimulator` por backtest
- NO existe un componente que gestione:
  - Tamaño de posición dinámico según convergencia
  - Account equity tracking
  - Risk management (max drawdown, daily loss limit)
  - Exposicion multi-estrategia

### 4.2 Propuesta de Diseño

```python
# backend/execution/position_manager.py

@dataclass
class AccountState:
    """Estado de la cuenta para position sizing."""
    equity: float              # Equity actual (balance + unrealized PnL)
    balance: float             # Balance disponible (sin unrealized)
    unrealized_pnl: float      # PnL no realizado de posiciones abiertas
    margin_used: float         # Margen en uso
    daily_pnl: float          # PnL del día (para limites de pérdida diaria)
    

@dataclass
class PositionConfig:
    """Configuración de position sizing."""
    base_pct: float = 1.0          # % base del capital
    per_extra_optional: float = 0.25  # % extra por opcional cumplida
    max_pct: float = 2.5           # Máximo % del capital
    max_positions: int = 1          # Posiciones simultáneas (por ahora 1)
    allow_pyramiding: bool = False  # NO implementa aún
    

class PositionManager:
    """Gestiona sizing, riesgo y account state.
    
    Compartido por:
    - BacktestReplay (mutation del simulador)
    - PaperExecutor (simulación en vivo)
    - LiveExecutor (Binance API)
    """
    
    def __init__(
        self,
        account_state: AccountState,
        position_config: PositionConfig
    ):
        self.account = account_state
        self.config = position_config
        self._position: Optional[OpenPosition] = None
    
    def calculate_size(
        self,
        signal: Signal,
        price: float,
        convergence_score: int
    ) -> float:
        """Calcula el tamaño de posición según convergencia."""
        ...
    
    def can_open_position(self, signal: Signal) -> bool:
        """Validaciones de riesgo antes de abrir."""
        ...
    
    def on_position_opened(self, position: OpenPosition) -> None:
        """Actualiza account state después de abrir."""
        ...
    
    def on_position_closed(self, trade_pnl: float, trade_notional: float) -> None:
        """Actualiza account state después de cerrar."""
        ...
    
    def get_position(self) -> Optional[OpenPosition]:
        """Retorna la posición abierta actual."""
        ...
```

### 4.3 Ubicación Propuesta

```
backend/
├── execution/                    # NUEVO — Paso 8
│   ├── __init__.py
│   ├── position_manager.py       # AccountState, PositionConfig, PositionManager
│   ├── executor_base.py          # Clase abstracta para executors
│   ├── backtest_executor.py      # Wrapper que usa BacktestReplay + PositionManager
│   ├── paper_executor.py         # Simulación en vivo
│   └── live_executor.py          # Binance API orders
```

---

## 5. Flujo de Datos en Backtest vs Live

### 5.1 Flujo Actual (Backtest)

```
BacktestConfig + Estrategias YAML
    ↓
DataLoader.agg_trades(from_date, to_date)
    ↓
for each trade in agg_trades:
    Indicators.update(trade)          → IndicatorRegistry
    SignalEngine.evaluate()           → Signal | None
    if Signal:
        TradeSimulator.open_position()
    ↓
for each price update:
    TradeSimulator.on_price_update()  → actualiza MAE/MFE
    ExitManager.check_exit()           → ExitSignal | None
    if ExitSignal:
        TradeSimulator.on_exit_signal()
    ↓
BacktestMetrics.calculate(trades)
```

### 5.2 Flujo Propuesto (Live/Paper)

```
Binance WebSocket (live data)
    ↓
Indicators.update(trade)             → IndicatorRegistry
    ↓
SignalEngine.evaluate(now_ms, price) → Signal | None
    ↓
if Signal AND PositionManager.can_open():
    PositionManager.calculate_size()  → notional_usd
    LiveExecutor.open_position()      → Binance order
    PositionManager.on_position_opened()
    ↓
[loop cada 5s mientras posición abierta]
    ExitManager.check_exit()          → ExitSignal | None
    if ExitSignal:
        LiveExecutor.close_position() → Binance order
        PositionManager.on_position_closed()
```

**Diferencia clave:** En live, `LiveExecutor` reemplaza a `TradeSimulator`. Pero `ExitManager` y `PositionManager` son IGUALES.

---

## 6. Qué Mover (No Reescribir)

### 6.1 Sin Cambios Necesarios

- `IndicatorRegistry` — ya es el bus correcto
- `SignalEngine` — ya es agnóstico al origen de datos
- `ExitManager` — ya es independiente de backtest/live
- `ContextEvaluator`, `TriggerEvaluator`, `FreshnessTracker` — todos agnósticos
- `BacktestReplay` — funciona como está

### 6.2 Refactoring Menor

| Archivo | Cambio | Razón |
|---------|--------|-------|
| `backend/signals/engine.py` | Mover `position_open`, `position_strategy` a `PositionManager` | Separar estado de trading de evaluación de señales |
| `backend/signals/models.py` | `PositionSizeConfig` ya existe — usarlo en `PositionManager` | Reutilizar |
| `backend/main.py` | Inicializar `PositionManager` en AppState | Preparar para Paso 8 |

### 6.3 Código Nuevo

| Archivo | Descripción |
|---------|-------------|
| `backend/execution/position_manager.py` | AccountState, PositionConfig, PositionManager |
| `backend/execution/executor_base.py` | Abstract base class para executors |
| `backend/execution/backtest_executor.py` | Wrapper que integra BacktestReplay + PositionManager |
| `backend/execution/live_executor.py` | Binance API integration (Paso 8) |
| `backend/execution/paper_executor.py` | Simulación live sin capital real (Paso 9) |

---

## 7. Prioridad de Implementación

### Fase 1 — Preparar Paso 8 (Semanas 1-2)
1. Crear `backend/execution/` con `PositionManager`
2. Refactorizar `SignalEngine` para usar `PositionManager` en lugar de primitivos
3. Crear `BacktestExecutor` como wrapper de `BacktestReplay` + `PositionManager`
4. Tests de integración

### Fase 2 — LiveExecutor (Paso 8) (Semanas 3-4)
1. `LiveExecutor` con Binance API (orders REST)
2. WebSocket para position updates
3. Kill switch y safety checks
4. Paper trading mode flag

### Fase 3 — Paper Trading (Paso 9) (Semanas 5-6)
1. `PaperExecutor` (simulación en vivo)
2. Dashboard de paper trading
3. Métricas de paper vs live

### Fase 4 — Sensibilidad (Paso 6) (Semana 7+)
1. Monte Carlo sobre trades backtested
2. Walk-forward validation
3. Stress testing (caídas de conexión, slippage extremo)

---

## 8. Preguntas para el Usuario

Antes de proceder, necesito confirmar:

1. **¿La arquitectura propuesta coincide con tu visión de los 9 bloques?**
   - Especialmente el bloque 4 (Position Sizing + ExitManager) como componente compartido.

2. **¿El PositionManager debe soportar múltiples posiciones simultáneas?**
   - Por ahora diseño para 1 posición a la vez. Si necesitas pyramiding en el futuro, hay que diseñarlo desde el inicio.

3. **¿Prefieres que el LiveExecutor use REST API o WebSocket para órdenes?**
   - REST es más simple pero tiene latencia. WebSocket es más rápido pero más complejo.

4. **¿Qué nivel de riesgo implementamos primero?**
   - Opciones: max position size, max daily loss, max drawdown, correlation filter.

---

## 9. Próximos Pasos Inmediatos

Si el usuario aprueba esta arquitectura:

1. **Crear `backend/execution/position_manager.py`** con clases `AccountState`, `PositionConfig`, `PositionManager`.
2. **Refactorizar `SignalEngine`** para que use `PositionManager` en lugar de `position_open` y `position_strategy` como primitivos.
3. **Crear `BacktestExecutor`** que integre `PositionManager` con el backtest existente.
4. **Actualizar tests** para validar que el refactoring no rompe nada.
5. **Guardar en Engram** la decisión arquitectónica.

---

**Autor:** Arquitecto Senior (Claude)
**Fecha:** 2026-04-03
**Estado:** Propuesta pendiente de aprobación del usuario.
