# Diseño para aprobación: eventos y watchdog de Campaign

Estado: **propuesta, sin implementar**. B11, S1 y decisiones L8–L9 de
`odd/tasks/campaign-mt5-master-backlog.md`. Solo observabilidad; no habilita
trading, recuperación automática ni mensajes externos.

## Situación actual

`backend_nautilus/api/campaign_actions.py:140-187` guarda jobs en memoria y
lanza threads: un reinicio pierde ese registro, no demuestra que un hijo haya
terminado. `backend_nautilus/campaign/schema.py:128-131` persiste heartbeat,
lease y deadline por stage run; existen también estado, inicio y finalización.
`scripts/data_freshness_monitor.py` y `scripts/supervisor_watchdog.py` son
monitores Data independientes, no un watchdog de campañas.

## Eventos append-only

Agregar solo esquema: tabla `campaign_events` con id secuencial DB, versión,
campaign/candidate y stage_run cuando corresponda, tipo, timestamp UTC en ms
inyectado, clave de deduplicación y payload JSON canónico versionado. Tipos:
`start`, `stage_transition`, `verdict`, `ENGINE_ERROR`, `stall_detected`,
`stall_cleared`. Escribir desde driver/biblioteca, no solo el wrapper web, para
cubrir CLI y consumidores de biblioteca. Integrar eventos con la transacción
existente del cambio durable cuando corresponda; unicidad de identidad y
reintentos idempotentes evitan duplicados. Registrar ENGINE_ERROR como error
operacional, no FAIL financiero. No almacenar secretos ni salida cruda.

Inyectar reloj al paquete y al evaluador: ningún nuevo uso de time/datetime o
random en `backend_nautilus/campaign/`; adaptadores CLI/API proveen tiempo.
Misma entrada, snapshot y reloj => misma evaluación. Una falla de escritura no
se disfraza de evento registrado; preservar contratos existentes y no crear
una segunda fuente de verdad de estados. Migración aditiva compatible con DB
históricas, sin backfill que invente eventos; reportar historia parcial.

## Detección sin recuperación

Un evaluador toma snapshot consistente de runs activos (`SPAWNING`/`RUNNING`),
instante inyectado y política versionada de budgets por etapa. Evalúa
`now >= lease_expires_at_ms`, edad de heartbeat contra umbral explícito,
`deadline_at_ms` si existe y `created_at_ms + budget` si hay presupuesto
configurado. Proponer umbrales y budgets configurables y registrados: no
inventar una duración universal ni afirmar que una lease vencida prueba muerte.
Heartbeat futuro, timestamps malformados, reloj retrocedido o política ausente
se muestran como incertidumbre diagnóstica, no como salud confirmada.

El watchdog **solo lee** campañas/runs/claims y agrega eventos de alerta; no
modifica estados, claims, lease ni procesos, no cancela ni relanza. La alerta
identifica run, intento, motivos, tiempos observados y versión de política.
Una transacción serializada revalida el snapshot antes de insertar, deduplica
por run/intento/episodio y emite una sola detección por episodio; cambios de
motivos se muestran en evaluación actual sin multiplicar alertas. Al desaparecer
todas las condiciones o terminar el run, emitir `stall_cleared` una vez,
indicando causa observada; esto no afirma recuperación ni éxito. Múltiples
pollers concurrentes y reinicios deben preservar idempotencia. Recuperación
sigue siendo manual bajo reglas de identidad y claims existentes.

## Operación y UI

Comando CLI on-demand de inspección y endpoint API explícito invocados bajo
demanda; la UI de campañas hace polling del endpoint y presenta lista de
alertas activas e historial, stage/run, edad, motivos y enlace a instrucciones
de recuperación manual. El endpoint de evaluación puede insertar únicamente
`stall_*`; lectura de historial es separada. No nuevo daemon ni canal externo.
Sin polling/ejecución no se detecta en tiempo real; permisos de API y límites
de tasa deben seguir el modelo local existente. Líneas estructuradas de log
para start/transición/verdict/error y apertura/cierre de alerta con IDs, tipo,
instante y motivos, sin credenciales ni datos de estrategia sensibles.

## Pruebas y riesgos

Pruebas futuras: migración aditiva y DB previa; transacciones y eventos desde
CLI/biblioteca; reloj inyectado reproducible; lease, heartbeat, deadline y
presupuesto en límites exactos; valores faltantes, inválidos y reloj regresivo;
fin de run y clear; polling concurrente, repetición y reinicio sin duplicados;
fallo de persistencia visible; API/UI y logs sin secretos; comparación antes y
después prueba que estados, claims y procesos no cambian ni se relanzan.

Riesgos: proceso hijo vivo con heartbeat vencido, falsos positivos por carga o
reloj, presupuesto no calibrado y polling detenido. Alertas son observaciones,
no autoridad de recuperación, ni evidencia de que una campaña sea válida.
