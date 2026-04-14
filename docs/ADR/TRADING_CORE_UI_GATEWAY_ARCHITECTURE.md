# RTB-Flow — Arquitectura Objetivo: Trading Core + UI Gateway + Workers

## Objetivo

Definir una arquitectura profesional para RTB-Flow que permita:

1. proteger el camino crítico de trading en vivo,
2. mantener paridad entre backtesting y operativa real,
3. desacoplar la presión visual y tareas pesadas del motor de señales.

---

## Problema Actual

El runtime monolítico actual mezcla en un mismo proceso:

- ingestión crítica de Binance (`aggTrade`, `depth`, `markPrice`, `forceOrder`),
- cálculo de indicadores,
- evaluación de señales,
- snapshots y broadcasts al frontend,
- persistencia y flushes pesados,
- tareas auxiliares no críticas.

Esto introduce riesgo real para trading live, porque el canal visual y las tareas auxiliares compiten por CPU/event loop con el camino crítico de mercado.

### Evidencia observada

- backlog de `aggTrade` y `markPrice`,
- event loop lag elevado,
- snapshots/broadcasts UI costosos,
- fallos de concurrencia al leer snapshots,
- presión cruzada entre visualización y procesamiento crítico.

---

## Principios de Diseño

### 1. El core de trading manda
Nada visual debe poder retrasar decisiones, riesgo o ejecución.

### 2. Live y backtest usan el mismo cerebro
Los módulos de indicadores y señales deben ser idénticos. Solo cambia la fuente de datos y el sink de órdenes.

### 3. Los canales descartables deben ser descartables de verdad
Frontend, snapshots, alertas visuales y reportes no deben bloquear el procesamiento del mercado.

### 4. Los contratos entre procesos deben ser explícitos
Todo intercambio de información debe estar versionado y tener semántica estable.

---

## Arquitectura Objetivo

```text
Binance WS/REST
   │
   ▼
[ trading-core ] ── OrderIntent/ExecutionReport ──► Binance
   │
   ├── MarketEvent/BarClose/IndicatorSnapshot ──► [ ui-gateway ] ──► React
   │
   └── Append-only audit/event log + Parquet/SQLite ──► [ workers/persistencia ]
                                         ▲
                                         └── backtest/replay/AI/recorder
```

---

## Componentes

## 1. `trading-core`

Proceso crítico. Es el único autorizado a decidir trades y ejecutar órdenes.

### Responsabilidades

- Conectarse a Binance WS/REST.
- Normalizar eventos del mercado.
- Mantener orden y prioridad del hot path.
- Ejecutar `IndicatorRegistry`.
- Ejecutar `SignalEngine`, `ExitManager`, `FreshnessTracker`.
- Generar `OrderIntent` y procesar `ExecutionReport`.
- Publicar snapshots/eventos resumidos para consumidores externos.

### No debe hacer

- WebSocket directo al navegador.
- Serialización pesada para UI.
- Renderizado o lógica de dashboard.
- Persistencia costosa en el hot path.
- Reportes y tareas auxiliares no críticas.

### Regla

Si algo no afecta una decisión o una orden en vivo, no pertenece al hot path del `trading-core`.

---

## 2. `ui-gateway`

Proceso read-only orientado a observabilidad y frontend.

### Responsabilidades

- Exponer FastAPI / WebSocket para React.
- Consumir snapshots/eventos publicados por `trading-core`.
- Filtrar payloads para UI.
- Coalescer mensajes, limitar frecuencia y tamaño.
- Mantener telemetría visual.
- Construir snapshots para paneles sin tocar Binance ni señales.

### No debe hacer

- Tomar decisiones de trading.
- Ejecutar órdenes.
- Recalcular indicadores críticos.
- Bloquear al core.

---

## 3. `workers / persistencia`

Proceso(s) auxiliares para tareas pesadas o de largo plazo.

### Responsabilidades

- DepthRecorder / DepthHFRecorder.
- Persistencia SQLite/Parquet.
- Backtest/replay.
- AI Analysis Engine.
- Reportes y exportaciones.
- Limpieza y housekeeping.

### No deben hacer

- Decidir señales live.
- Interferir con el hot path.
- Convertirse en dependencia crítica del core para operar.

---

## Contrato de Datos Entre Procesos

El sistema debe compartir un contrato único versionado:

```python
EventEnvelope = {
  "schema_version": 1,
  "type": "MarketEvent | BarClose | IndicatorSnapshot | SignalDecision | OrderIntent | ExecutionReport | HealthEvent",
  "symbol": "BTCUSDT",
  "source": "aggTrade|depth|markPrice|forceOrder|replay",
  "seq": 123456,
  "ts_exchange_ms": 0,
  "ts_ingest_ms": 0,
  "payload": {...}
}
```

### Tipos principales

#### `MarketEvent`
Evento normalizado del mercado.

#### `BarClose`
Cierre de barra con datos agregados relevantes para indicadores y contexto.

#### `IndicatorSnapshot`
Estado resumido y filtrado de indicadores.

#### `SignalDecision`
Resultado del motor de señales.

#### `OrderIntent`
Intención idempotente de orden emitida por el core.

#### `ExecutionReport`
Confirmación o rechazo de ejecución.

#### `HealthEvent`
Estado de frescura, lag, backlog, degradación o alertas operativas.

---

## Paridad Live vs Backtest

## Se mantiene idéntico

- `backend/indicators/*`
- `backend/signals/*`
- YAMLs de estrategias
- scoring
- sizing
- exit logic
- contexto y freshness semántico

## Solo cambia

### Fuente de datos
- live: Binance
- backtest: `ReplayAdapter`

### Sink de órdenes
- live: `BinanceOrderSink`
- backtest: `SimulatedOrderSink`

### Clock
- live: reloj del exchange / ingestión
- backtest: reloj del replay

## Regla de oro

El motor debe decidir sobre eventos normalizados, no sobre detalles del transporte.

---

## Interfaces Recomendadas

```python
class MarketDataSource:
    async def stream(self) -> AsyncIterator[EventEnvelope]: ...

class OrderSink:
    async def submit(self, intent: EventEnvelope) -> EventEnvelope: ...

class SnapshotPublisher:
    async def publish(self, event: EventEnvelope) -> None: ...
```

Esto permite cambiar live por replay sin tocar indicadores o señales.

---

## Mínima Separación Viable

Antes de paper/live serio, lo mínimo profesional es:

### 1. `trading-core`
### 2. `ui-gateway`

Solo con esa separación ya se obtiene:

- protección del hot path,
- desacople del browser,
- reducción de riesgo operativo,
- telemetría más limpia,
- camino sano a paper/live.

Los workers auxiliares pueden salir después, pero el frontend debe dejar de vivir en el mismo runtime crítico.

---

## Roadmap de Migración

## Etapa 1 — Contratos e interfaces

### Objetivo
Preparar el código para desacoplar sin reescribir todo.

### Trabajo

- Introducir `EventEnvelope`.
- Introducir `MarketDataSource`, `OrderSink`, `SnapshotPublisher`.
- Separar adapters de transporte de la lógica de negocio.

### Riesgo
Bajo.

---

## Etapa 2 — Extraer `ui-gateway`

### Objetivo
Eliminar al frontend del hot path.

### Trabajo

- mover FastAPI/WS visual a otro proceso,
- hacer que consuma snapshots/eventos del core,
- mantener frontend actual apuntando al gateway.

### Riesgo
Medio.

### Ganancia
Alta.

---

## Etapa 3 — Sacar persistencia pesada

### Objetivo
Que el core deje de competir con recorders y flushes.

### Trabajo

- mover DB flushes,
- mover recorders,
- mover reportes y tareas batch.

### Riesgo
Medio.

---

## Etapa 4 — Paper/live hardening

### Objetivo
Proteger ejecución real.

### Trabajo

- introducir `OrderIntent` y `ExecutionReport`,
- garantizar idempotencia,
- revisar kill switch,
- revisar risk manager,
- validar latencia real del core sin dashboard.

### Riesgo
Alto, pero obligatorio antes de live.

---

## Riesgos y Tradeoffs

## Riesgo: más complejidad operativa

Habrá más procesos, contratos y debugging.

### Mitigación
Migrar por etapas y con contratos simples.

## Riesgo: inconsistencia entre procesos

### Mitigación
- `seq`
- timestamps
- heartbeats
- payloads idempotentes

## Riesgo: sobreingeniería temprana

### Mitigación
Aplicar solo la mínima separación viable primero.

## Riesgo: perder paridad entre live y backtest

### Mitigación
No duplicar lógica de indicadores ni señales. Solo cambiar source y sink.

---

## Beneficios Esperados

- menor backlog en streams críticos,
- menor riesgo para live trading,
- dashboard desacoplado del core,
- telemetría más confiable,
- posibilidad de tener múltiples consumidores visuales sin castigar el motor,
- base profesional para paper trading y producción.

---

## Veredicto Final

Esta arquitectura NO es sobreingeniería para el objetivo final de RTB-Flow.

Es la evolución natural desde un prototipo monolítico hacia una plataforma de trading seria.

### Conclusión práctica

Para seguir desarrollando estrategias y backtests, el sistema actual puede seguir funcionando.

Pero antes de paper trading serio o live trading real, la separación mínima entre:

- `trading-core`
- `ui-gateway`

debe considerarse obligatoria.

La separación de workers auxiliares debe venir inmediatamente después.
