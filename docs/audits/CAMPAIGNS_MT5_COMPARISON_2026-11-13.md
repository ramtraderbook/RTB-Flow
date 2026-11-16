# Campañas: cerrar el circuito de investigación antes de ampliar la plataforma

Auditoría de solo lectura, 2026-11-13. RTB-Flow tiene componentes serios de gobierno y validación, pero `/campaigns` no integra todavía un circuito operativo de descubrimiento → validación → paper. RTB-MT5 avanzó considerablemente en la experiencia y orquestación de investigación. Conviene adaptar esos mecanismos, no su motor ni su identidad de trading.

**Recomendación:** reparar las integraciones demostrablemente rotas; conectar un único recorrido vertical con evidencia real; después ampliar interfaz y automatización. El objetivo no es tener más campañas ni más aprobaciones: es descartar hipótesis baratas y encontrar estrategias BTCUSDT cuyo rendimiento sobreviva costos, OOS y ejecución paper.

## Alcance y evidencia

| Fuente | Revisión / resultado |
|---|---|
| RTB-Flow | `3acae6ba3e91c91c335d522196beb3022b16fe56` |
| RTB-MT5 | `605fbd4e0d80b6ce0b0d3717408904799479403c`, revisión `main` consultada por GitHub API |
| Rama de auditoría | `audit/campaigns-mt5-comparison` |
| Worktree | `C:/Users/Administrator/orca/workspaces/RTB-Flow-v1.0/campaigns-mt5-audit` |
| Página real | `http://localhost:5173/campaigns`, título `RTB-Flow v1.0`, carga correctamente |
| API real | `GET http://localhost:8000/api/campaigns` → HTTP 200, `[]` |
| Backend aislado | 143 tests existentes aprobados, en dos selecciones de 18 y 125 |
| Frontend aislado | 11 archivos, 81 tests existentes aprobados |
| Probes adicionales | Reproducciones backend detalladas abajo; 3 aserciones frontend fallan sobre el código actual |

Se inspeccionaron frontend de campañas, API, store, reporting, máquina de estados, driver, gates, aprobación/autoría y conexiones de promoción. La comparación MT5 usa 38 archivos seleccionados de código, tests y documentación, no una auditoría exhaustiva de todo su repositorio ni ejecución de su producción.

No se modificaron fuentes de producto, RTB-MT5, bases productivas, procesos de captura, cache ni superficie de `code_hash`. No se hicieron builds, instalaciones, campañas, Replay, pruebas con capital, commits ni publicaciones. Este informe es el único cambio documental previsto. La revisión estática de Flow está fijada al commit indicado; no se atestó el commit cargado por cada proceso vivo.

Evidencia local ignorada por Git: `results/campaigns-audit/reference-manifest.json`, `reference-mt5/`, `campaigns-desktop.png` y `live-snapshot.txt`. La captura usa el viewport inicial del navegador headless, no certifica diseño responsive. Los logs temporales del verificador frontend no estaban disponibles al intentar copiarlos; sus resultados y reproducciones quedaron en la salida del subagente, no en un log durable dentro de este worktree.

## 1. Estado real de `/campaigns`

La pantalla muestra **«No hay campañas registradas»**. La respuesta vacía de la API confirma que no se trata simplemente de una lista oculta por un fallo visual. No se crearon datos para poblarla.

Es un **visor de gobierno**, deliberadamente de solo lectura:

- Selección campaña → candidato → estado, reporte y transiciones.
- Cinco endpoints GET; sin crear campañas, generar candidatos, ejecutar gates ni promover.
- Evidencia por etapa, hashes, resultado de revalidación y distinción de errores HTTP.
- OOS reservado no se expone como fechas en las lecturas normales.
- Protección contra respuestas tardías que podrían atribuir un reporte al candidato equivocado.

Faltan acciones y orientación para el operador, no solamente gráficos: iniciar investigación, saber qué falta, ejecutar el siguiente trabajo permitido, ver progreso, reanudar y comparar finalistas. La ausencia de escritura no es por sí misma un bug: era el alcance original. Agregarla exige una superficie separada, validada y con autorización adecuada; no convertir los GET en ejecutores.

Fuentes: `frontend/src/components/campaign/CampaignGovernancePanel.tsx:2-10,85-145`, `campaignApi.ts:128-157`, `useCampaignData.ts:170-249`, `backend_nautilus/api/campaign_routes.py`.

**Limitación de observación:** con cero campañas no fue posible recorrer candidatos reales en el navegador. Esos estados se revisaron en código y tests aislados, no con evidencia productiva inventada.

## 2. Hallazgos reproducidos

Prioridad propuesta para una implementación posterior; no se aplicaron correcciones.

### A. `resume` no reanuda la aprobación — prioridad alta para el circuito operativo

`scripts/run_codex_strategy_approval.py:40-49` tiene ramas para `start` y `approve`; tanto `status` como `resume` terminan en `service.status()`.

Reproducción aislada por CLI:

```text
start   → AWAITING_OWNER / GENERATOR_VALIDATED
approve → READY / GENERATOR_VALIDATED
resume  → READY / GENERATOR_VALIDATED
resume  → READY / GENERATOR_VALIDATED
```

Todos salen con código 0; no hay llamadas a etapas posteriores. El comando proporciona staging/checkpoint/consulta, no una ejecución completa hasta paper. El `CampaignDriver` sí existe: el problema es la integración y lo que el comando permite inferir.

**Corrección esperada:** reanudación durable que invoque el siguiente paso permitido y reporte progreso real; si el comando queda como consulta, renombrarlo y documentarlo honestamente. Test por interfaz pública desde inicio hasta un resultado terminal usando ejecutores aislados, sin sustituir toda la orquestación por mocks.

### B. Dos integraciones de aprobación fallan al invocarlas — prioridad alta antes de exponerlas

| Integración | Evidencia |
|---|---|
| `backend_nautilus/approval/bundle.py:119` | `BundleWorkflow.start()` con bundle validado y doble de admisión aislado levanta `AttributeError: 'ApprovalStore' object has no attribute 'start_pending'` |
| `backend_nautilus/approval/revised_campaign.py:64-66` | `verify_staged_yaml()` devuelve `None`, que se pasa a `yaml.safe_load()`; falla con `AttributeError: 'NoneType' object has no attribute 'read'` |

La misma ruta de campaña revisada referencia luego `authoring.project_parameters`, inexistente: hallazgo estático posterior al primer fallo, no una segunda ejecución exitosa del recorrido.

No se demostró que estas rutas sean invocadas actualmente por la pantalla. El defecto es del backend disponible para integrar, no un crash observado en `/campaigns`.

### C. El nombre de estrategia permite escapar del directorio de staging — prioridad alta antes de aceptar nombres externos

`backend_nautilus/approval/bridge.py:23-24` combina el directorio con un nombre sin contener su resolución. El CLI real aceptó `--strategy-name ../escape`, salió 0 y creó `escape.yaml` fuera del staging solicitado. La reproducción quedó enteramente dentro de un scratch aislado.

**Corrección esperada:** validar nombre, exigir ruta final contenida y definir rechazo de traversal/rutas absolutas/enlaces. Una entrada rechazada no debe escribir archivos ni consumir contadores. No se ha demostrado explotación remota ni acceso a credenciales; es una violación local de la frontera de staging.

### D. Evidencia mal tipada pasa gates y obtiene badge de integridad — prioridad media

`SmokeGate` y `CribadoGate` aceptan `total_trades: true` como actividad porque Python considera `bool` una subclase de `int`.

- `backend_nautilus/campaign/gates/backtest_gates.py:263,390`.
- `CampaignDriver.advance()` persiste `CRIBADO_PASSED` con esa evidencia.
- Reporting vuelve a mostrar `PASS` e `integrity_checked=True`.
- El control de mínimo de trades de Replay sí excluye booleanos (`:530`).

En el probe de Cribado, `1` y `true` pasan; `0`, `false`, `-1`, `"1"`, `null` y `1.0` no pasan. La evaluación directa no modificó el hash de DB ni métricas; la transición explícita del driver sólo modificó su DB temporal.

**Corrección esperada:** esquema tipado compartido por productor, gate y reporting. Recalcular con la misma regla defectuosa no es corroboración independiente. Esto no demuestra un bypass de todos los gates ni habilitación de dinero real.

### E. La admisión de aprobación confía demasiado en las etiquetas del caller — prioridad alta para la integración

En la prueba de `ApprovalService.start()`, un candidate ID inexistente y YAML mínimo obtuvieron `GENERATOR_VALIDATED` y `evidence_class: productive` sin verificar evidencia del generador. Un YAML sin `parameters` produce checkpoint `{}`.

Además, `CampaignDriver.mint_candidate()` documenta que no puede demostrar generalmente que `params_json` se derivó del YAML; sólo contrasta la sección `parameters` cuando existe (`backend_nautilus/campaign/driver.py:449-488`).

**Interpretación:** hay bookkeeping que presupone un caller confiable y una brecha de vinculación semántica. No equivalen a aprobación terminal fraudulenta demostrada. Antes de usar ese estado como prueba, ligar candidato, recibo del generador, parámetros realmente ejecutados y hash de YAML.

### F. Interfaz: actualización, teclado y legibilidad — prioridad media/baja

- Los hooks exponen `refresh`, pero el panel no ofrece actualización/reintento ni actualización periódica. Un trabajo externo puede avanzar mientras la pantalla conserva evidencia vieja. `useCampaignData.ts:33-38,62-66,150-163`; `CampaignGovernancePanel.tsx:96-145`.
- Selección de campañas/candidatos mediante `div[role=option]` sin activación/foco por teclado: Tab + Enter no llama a `onSelect`. Dos probes fallan. `CampaignList.tsx:69-72`, `CandidateList.tsx:113-116`.
- Valores anidados en `DetailsBlock.tsx:77` usan `JSON.stringify`: `{pnl_net: 1234.56}` aparece como JSON, no `1.234,56`. Es deuda de presentación respecto del estándar numérico del proyecto, no un error demostrado de cálculo.
- La vista vacía no orienta a un camino soportado de creación/investigación. La explicación de arquitectura ocupa el lugar de instrucciones para operar.

## 3. Qué conservar: Flow no parte de cero

- Máquina de estados, CAS, evidencia persistida, autoría/aprobación y OOS one-look.
- Revalidación de reportes y rechazo ante contradicciones o drift de artefactos.
- WFO, sensibilidad, escenarios, latencia y gates de promoción ya implementados.
- `CampaignDriver` **sí despacha paper, testnet y approved_for_real**, no sólo paper: ver `driver.py:720-738`. Su introducción que limita el recorrido a `APPROVED_FOR_PAPER` está desactualizada. Es soporte de evaluación de evidencia, no prueba de ejecución real aprobada.
- Protección de respuestas frontend fuera de orden y redacción OOS por múltiples superficies.
- Cadena mainnet separada y fail-closed. `APPROVED_FOR_REAL` es evidencia, nunca arming.

Hay una limitación de concurrencia documentada: dos instancias del driver pueden lanzar el mismo replay antes de que CAS rechace una transición. Conserva integridad de estado, pero desperdicia cómputo. Resolver antes de escalar, sin interferir con cache-builds.

## 4. Comparación con RTB-MT5 actual

Las rutas MT5 siguientes son relativas a su repositorio, en el commit fijado. Fuente: https://github.com/ramtraderbook/RTB-MT5/tree/605fbd4e0d80b6ce0b0d3717408904799479403c

| Capacidad | RTB-MT5 inspeccionado | RTB-Flow / adaptación útil |
|---|---|---|
| Configurar campañas | `api/routes/campaigns.py:122-224`: schema + POST; configuración guiada en `CampaignGuidedConfig.tsx:105-173` | Modelo backend existente, pantalla GET-only. Adaptar formulario derivado del esquema, límites y ventanas declaradas |
| Conducir investigación | `api/routes/workflow.py`, `jobs.py:390-421`, MCP `research_workflow.py`: guía, decisiones y trabajos | Driver post-mint existente, aprobación CLI desconectada. Integrar primero un recorrido durable |
| Preflight/readiness | `api/routes/workflow.py:142-390`: bloqueos antes del trabajo caro | Sustituir requisitos de terminal MT5 por cobertura Binance, actores disponibles, calidad/frescura, recursos y cache compatible |
| Revalidación de finalistas | `storage/funnel.py`, `campaign/professional_approval.py`: shortlist/orden/intentos/recibos de Model4 | Adaptar shortlist congelada y replay decisivo. No copiar Model1/Model4 literalmente ni ranking financiero de Cribado |
| Contabilidad de búsqueda | `campaign/usage.py`, `storage/funnel.py`, dossier con costo de búsqueda | Flow requiere `sensitivity_n_trials` del caller (`driver.py:344-370,923-935`). Falta vincularlo demostrablemente a todos los intentos pertinentes |
| Expediente y comparación | `EvaluationDossier.tsx`, `CampaignComparison.tsx`, rutas de resultados finales | Transformar evidencia cruda en tesis, resultados comparables, costos, integridad, bloqueos y siguiente acción |
| Biblioteca reutilizable | `api/routes/strategy_library.py`, `frontend/src/api/strategyLibrary.ts` | Conviene un catálogo versionado de familias/hipótesis Flow, no una colección opaca de YAML aprobados |
| Promoción | Bundle congelado para demo; exportación no instala en terminal (`jobs.py:423+`) | Preservar ladder Binance y validación real de paper. Flow tiene infraestructura de ejecución propia que no debe reemplazarse por el contrato MT5 |

**Corrección importante frente a documentación antigua:** la UI de MT5 ya no es enteramente read-only; hay creación, decisiones, jobs, recuperación y exportación. Algunas proyecciones siguen siendo de lectura y la autoría requiere cliente externo. Eso no demuestra un loop autónomo de trading live.

**No sobreinterpretar estadística:** MT5 tiene proyección de búsqueda por candidato y calibración de shortlist entre campañas; esa tasa no es DSR. Tampoco el `n_trials` local de Flow demuestra contabilización global. Un ledger reduce omisiones, pero el número efectivo de ensayos y su correlación requieren metodología, no sólo sumar filas.

## 5. Lo que realmente acercaría Flow a estrategias rentables

### Un circuito de investigación con identidad propia

```text
Hipótesis de volumen/order flow
  → compatibilidad y cobertura de datos
  → autoría YAML + validación + parámetros vinculados
  → Cribado si es compatible / Replay directo si requiere depth
  → shortlist congelada, sin ranking por PnL aproximado
  → fresh Replay Nautilus + trades verificables
  → robustez, costos y contabilidad de búsqueda
  → OOS controlado una sola vez
  → paper + comparación de fills/operaciones
  → testnet + autorización separada para real
```

El prefiltro financiero de Cribado ya autorizado por el owner puede **descartar** candidatos, nunca aprobarlos, ordenarlos por rentabilidad aproximada ni promoverlos. Depth sin feed no debe pasar por Cribado; su tier SCREENING-only y el carril L2 EXPERIMENTAL siguen siendo no-promotables.

Priorizar pocas familias con fundamento económico explícito: continuación con volumen/delta/CVD; reversión de subasta alrededor de VWAP/VAH/VAL con evidencia de absorción; ruptura fallida con atrapados; condiciones de liquidez cuando sus inputs y actores estén validados. Son hipótesis para falsar, no estrategias con edge demostrado. Indicadores técnicos pueden aportar filtros de contexto, no sustituir la tesis ni multiplicar grados de libertad sin control.

Cada expediente debería responder: qué fenómeno se explota, bajo qué régimen, qué datos estuvieron realmente disponibles, cuánto se buscó, qué costos se modelaron, qué lo invalida y qué evidencia falta. Separar visualmente rentabilidad validada, integridad del artefacto y readiness operativo.

### Superar MT5 donde importa para Binance

1. **Fidelidad por operación:** contrastar señales, entrada, parcial, salida, razón, fees y funding contra observación paper/testnet independiente; no sólo dos salidas del mismo código.
2. **Costos calibrados:** slippage diferenciado por tipo de orden/exit, spread, latencia, funding y llenado parcial cuando exista evidencia; no inventar bps ni cola FIFO desde MBP público.
3. **Identidad de datos:** manifiesto de aggTrades/L2/OI/funding, gaps, reseeds, warmup, calidad y trust tier por candidato. Reutilizar los mecanismos de identidad existentes; no reemplazar el cache.
4. **Eficiencia de investigación:** medir hipótesis evaluadas, descartes baratos, costo por finalista y resultados fuera de muestra; no maximizar la cantidad de YAMLs o de estados verdes.

El gap native brackets de backtest frente a exits legacy bar-close de live sigue siendo una frontera fundamental. Un Replay favorable no es predicción bit-a-bit del live. La infraestructura por sí sola no permite prometer rentabilidad, ni en MT5 ni en Flow.

## 6. Secuencia recomendada y criterios de salida

| Orden | Entrega propuesta | Evidencia mínima para darla por terminada |
|---|---|---|
| 1 | Reparar aprobación/staging/tipado y corregir documentación engañosa | Pruebas públicas que fallen antes del fix; rechazo sin escrituras/consumo ante entradas inválidas; recorrido start/approve/resume real con ejecutores aislados |
| 2 | Conectar un caso vertical generador/autoría → campaña → replay → resultado terminal | Una misma identidad de candidato en todos los artefactos; progreso durable; reanudación sin duplicar trabajo; rechazo/inconcluso tan válido como aprobación |
| 3 | Preflight y presupuesto/ledger de investigación | Cobertura y trust tiers explícitos; todos los intentos relevantes registrados; límites de CPU/jobs; ninguna competencia no autorizada con el cache |
| 4 | Convertir `/campaigns` en consola de investigación | Creación validada, estado de jobs, siguiente acción, actualización, teclado, expediente y comparación; lecturas separadas de acciones protegidas |
| 5 | Demostrar utilidad económica en una familia BTC | Fresh Replay, robustez/OOS, suficiente muestra y costos honestos; luego paper contra verdad independiente. No aprobar por objetivo de entrega |

No empezar por un rediseño grande, añadir todos los indicadores o clonar la autonomía MT5. Tampoco debilitar gates para producir una primera estrategia aprobada.

## 7. Verificación ejecutada y límites

Backend: `.venv-nautilus/Scripts/python.exe -B -m pytest -q -p no:cacheprovider`, con cwd en worktree de auditoría, entorno aislado, bytecode desactivado, fixtures temporales y selección explícita:

- `test_strategy_approval_cli.py`, `test_strategy_approval_service.py`, `test_strategy_approval_bridge.py`, `test_strategy_approval_store.py`, `test_paper_approval_driver.py`, `test_campaign_gate_verdicts.py::TestCribadoGate`: **18 passed**.
- `test_campaign_driver.py`, gates `TestApprovedForPaperGate`, `TestPaperParityGate`, `TestTestnetSeam`, `test_terminal_verdict_store.py`, `test_terminal_guards.py`: **125 passed**.

Frontend, copia temporal aislada con dependencias existentes y red bloqueada:

```text
vitest run src/components/campaign src/pages/CampaignPage.test.jsx
11 files passed; 81 tests passed; exit 0

vitest run src/components/campaign/PresentationContract.audit.test.jsx
1 file failed; 3 tests failed; exit 1
```

Los 3 fallos son probes de auditoría, no tests añadidos al repositorio. Las excepciones backend se capturaron deliberadamente para documentarlas; que el script de diagnóstico salga 0 no significa que el comportamiento auditado sea correcto.

No se ejecutaron: suites completas, builds/typecheck global, productores reales de replay/cache, campañas reales, acciones OOS, sesiones paper/testnet, producción MT5 ni pruebas de rentabilidad. No se demuestra que todas las superficies estén libres de defectos. La API/página vacías se observaron en vivo; los otros hallazgos son de código y ejecución aislada.

Una comprobación auxiliar con JavaScript de navegador falló por sintaxis del comando de auditoría, no por la aplicación; la respuesta API se comprobó luego con GET directo. No se observaron errores JavaScript de aplicación durante la visita.

**Siguiente paso recomendado:** autorizar el primer bloque de reparación acotado, manteniendo esta auditoría separada de la implementación. Cualquier cambio futuro en una superficie que invalide Cribado requiere el gate explícito del owner y evidencia actual de los días afectados; este informe no lo autoriza.
