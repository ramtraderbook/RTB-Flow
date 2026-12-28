# LLM Generator — RTB-Flow v1.0

## Ejecución de órdenes por corrida

En **Revisión previa → Tipo de órdenes**, **MARKET (actual)** conserva el flujo
sin añadir un bloque al YAML. **Maker (órdenes limit)** se aplica a todas las
candidatas, tanto en Milestone como en Classic y en AUTO. La entrada es una
LIMIT post-only a una distancia pasiva `entry_offset_bps` (por defecto 2;
0–1000 inclusive). Se cancela el remanente tras `entry_timeout_seconds`
(por defecto 300; entero positivo dentro del rango del reloj de Nautilus),
sin perseguir el precio ni convertir a MARKET. El take profit admite
`limit_post_only` (por defecto) o `limit`.

En la API, enviar `execution: {entry_order: limit, entry_offset_bps: 2,
entry_timeout_seconds: 300, tp_order: limit_post_only}` en `run_config` para
LLM o en el body de `POST /api/generator/run` para AUTO. Los tres parámetros se
pueden omitir para usar sus defaults. La configuración se valida con el mismo
parser que el YAML. Se añade al borrador final, no al prompt ni al contrato
estructurado, y queda en los YAML guardados, el historial y los resultados.

Cribado ignora la ejecución maker, usa el conteo de señales para el gate de
actividad y no aplica prefiltros financieros a esas candidatas: no mide PnL,
WR ni fills maker. La validación financiera usa Replay Nautilus fresco con
`--limit-fill-rule cross`, derivado del YAML vinculado a la validación. Eso no
certifica paridad con Binance ni habilita operativa en vivo. Un YAML guardado
con `tp_order: limit_post_only` no puede lanzarse en mainnet: el runner lo
rechaza aunque la entrada LIMIT sí esté soportada detrás de los gates.
Ver [ADR-0016](ADR/ADR-0016-maker-limit-execution.md).

Las nuevas iteraciones LLM MARKET capturan equity y, cuando están disponibles y vinculados al micro-run, trades cerrados y desglose de salidas de Cribado. Son diagnósticos aproximados, no evidencia de edge ni sustituto de Replay Nautilus fresco; datos ausentes o inválidos no se reconstruyen. Si algún trade opcional está abierto o tiene campos requeridos o diagnósticos inválidos, se omite la lista de trades, sin impedir la persistencia del resultado de la iteración. El historial y el detalle recuperan del YAML disponible la dirección de `fail_backtest`, incluso si falló antes de Cribado.

Sistema de generación autónoma de estrategias de trading usando LLMs. El LLM Designer es el tercer
modo del `GeneratorEngine`, junto a `auto` (combinatorio) y `manual` (YAML directo).

> **Estado:** Implementado y activo (v2 — pipeline semántico con arquetipos, subprocess,
> validación anti fire-rate/anti-overfitting y controles avanzados de exits).
> **Depth:** Cribado no tiene feed depth y rechaza sus claves, incluido `layering_*`.
> Hay actores depth portados para fresh Replay con datos correspondientes, con trust tier
> `SCREENING` no promovible; ni ese Replay ni el carril L2 experimental conceden promoción.
> Docs históricos / ADR (archivados): [`archive/LLM_GENERATOR_V2_SEMANTIC.md`](archive/LLM_GENERATOR_V2_SEMANTIC.md),
> [`archive/LLM_GENERATOR_REPAIR_PLAN.md`](archive/LLM_GENERATOR_REPAIR_PLAN.md)

---

## Modo de la interfaz

`GET /api/generator/runs` incluye `launch_mode`, leído de `config_json`: `auto` o `manual` cuando consta explícitamente, y `null` si falta o es inválido. Los campos históricos `mode` y `run_type` no se reescriben; `launch_mode` permite identificar runs anteriores con etiquetas incorrectas.

En `/generator`, AUTO y LLM muestran **Cribado Nautilus (precise)** y envían `precise` para los nuevos runs. La admisión API también normaliza `fast` a `precise` para nuevos requests; el selector legacy Fast/Precise no está disponible en la interfaz. Los runs históricos conservan su configuración persistida: al reanudar un run histórico `fast`, mantiene el modo sellado `fast` y la respuesta informa ese modo; no se convierte silenciosamente. Para iniciar LLM se requiere un brief no vacío; AUTO necesita General u Order Flow, no ambos individualmente.

La estimación realista de preflight usa la tarifa base del modelo primario y una curva orientativa calibrada con tokens agregados de cuatro runs milestone de producción. Para classic usa además las transcripciones del 2026-12-10: K1 (`llm_46b6ccca41ee`, planner separado) registró 8.056 tokens de entrada y 2.054 de salida por planner y 3 repairs en 6 iteraciones; se presupuesta 0,5 repair por iteración al costo aproximado del designer. K2 (`llm_5e6dbecf21c1`, planner embedded) no tuvo repairs ni llamadas critic en 4 iteraciones; se usa un proxy de 0,25 repair por iteración y un overhead constante de 15.000 tokens de entrada para el designer embedded frente al milestone. El critic LLM, solo cuando está habilitado, se estima como una llamada pequeña por iteración, aunque puede no ejecutarse. Son proxies de muestras pequeñas, no garantías: la estimación no es un límite de gasto; el peor caso y la reserva de ejecución se calculan aparte.

### Verificación de fidelidad en la web

En Classic y Milestone, «Comprobar requisitos» muestra el estado de fidelidad y, si falta evidencia vigente, ofrece «Ejecutar verificación (~15 min)». La verificación compartida informa el tiempo transcurrido y un error si falla; al terminar se vuelve a comprobar el preflight. El primer resumen aprobado permite inicializar la validación milestone en el siguiente preflight o lanzamiento, sin reiniciar Lab. El botón de lanzamiento exige un preflight listo; los cambios que afectan el request requieren comprobarlo otra vez. El error existente permanece en `launch.config_errors` y la admisión milestone conserva su comprobación independiente. La evidencia solo se publica si la suite pasa; no se saltea ningún gate.

## Composición obligatoria

`composition` es una configuración opcional del operador: `required_modules` y `required_indicator_patterns` exigen cada regla; `forbidden_indicator_patterns` prohíbe coincidencias en condiciones requeridas, opcionales y de salida, y en stop loss y take profit con indicador, incluso dentro de `exit_config`. Los espacios circundantes de cada entrada se eliminan antes de validar duplicados. Los patrones distinguen mayúsculas y se comparan con la clave resuelta: en condiciones ordinarias, `indicator` más `_{timeframe}` cuando hay timeframe; en stop loss y take profit, `indicator` literal, sin añadir timeframe, como lo usa el runtime. El gate de Cribado y warmup aplica la misma distinción. Cuando está presente, el primer prompt y los de iteración incluyen un bloque separado del brief no confiable con las reglas y el significado de un opcional efectivamente obligatorio. Sin composición, el prompt no cambia.

Una regla requerida es efectiva si coincide con una condición requerida o si `min_required` supera la cantidad de opcionales que no coinciden con esa regla: así toda combinación válida incluye al menos una coincidencia. El control determinístico rechaza con capa `composition` después del parse y antes de Cribado, tanto en classic como milestone. El feedback identifica cada regla y hasta cinco claves compatibles ordenadas del catálogo expuesto en esa iteración; si la exposición está vacía usa el catálogo permitido del run. Si no encuentra claves informa «sin claves compatibles»; para patrones prohibidos lista las claves infractoras. No cambia los gates financieros ni concede aprobación.

### Viabilidad de composición

En Classic y Milestone, el preflight comprueba las reglas contra el catálogo efectivo del run, considerando módulos permitidos, exclusiones, cobertura histórica y compatibilidad Nautilus. Si una regla no tiene claves compatibles, responde `ready=false` y enumera los errores en `launch.config_errors`. La admisión y el reintento escalonado también comprueban la viabilidad y rechazan con HTTP 400 antes de persistir, lanzar procesos o llamar al proveedor. Los mensajes son:

- `El patrón {pattern} figura como requerido y prohibido` (configuración persistida contradictoria; también rechaza reanudar con HTTP 400)
- `La regla required_modules: {module} no tiene claves permitidas en el catálogo efectivo`
- `La regla required_indicator_patterns: {pattern} no coincide con claves del catálogo efectivo`
- `La regla required_modules: {module} queda sin claves por forbidden_indicator_patterns: {patterns}`
- `El catálogo efectivo queda sin claves por forbidden_indicator_patterns: {patterns}`

La validación de la API responde HTTP 422 para reglas mal formadas con estos mensajes (`{field}` identifica cualquiera de las tres listas):

- `composition.{field} no admite valores vacíos`
- `composition.{field} no admite duplicados`
- `composition.required_modules contiene módulos desconocidos`
- `composition.forbidden_indicator_patterns contiene patrones también requeridos`
- `composition.required_modules debe estar incluido en indicator_filters.modules`

En Lanzar LLM, **Composición obligatoria (operador)** es opcional y está desactivada por defecto. Al activarla se eligen módulos y se escriben patrones, uno por línea; la validación local aparece junto a los controles y los errores de preflight también se anuncian en el estado de preparación.

Para diversidad de mecanismos y precalentamiento del Replay acotado, ver [diversidad de mecanismos](GENERATOR_MECHANISM_DIVERSITY.md) y [Fresh pre-roll](GENERATOR_FRESH_PREROLL.md).

## Cobertura de OI y liquidaciones del catálogo LLM

Antes de la admisión se comprueban los archivos OI y forceOrder de la ventana elegida, inclusive, más 20 días previos para OI (20 barras 1D de `backend_nautilus/indicators/orderflow/oi_signals.py:12`; el tracker requiere 7 días) y 30 días para liquidaciones (30 barras 1D, `backend_nautilus/indicators/orderflow/liquidations.py:17-29,47-49`). Esto no verifica el warmup efectivo del cache. Cualquier día sin datos excluye la familia (`oi_*`, `bar_stats_*_avg_oi_change` o `liq_*`) del catálogo; el snapshot registra un resumen de cantidad, primera y última fecha y hasta cinco rangos consecutivos, y la validación previa rechaza referencias a esa familia. La comprobación de requisitos muestra las exclusiones sin crear un run. Un día se considera cubierto con al menos una muestra legible: esto **no** garantiza continuidad intradía. Un día sin eventos forceOrder se considera faltante conservadoramente. Se leen los datos crudos actuales: un cache construido antes de un backfill puede seguir sin esos valores, aunque la cobertura actual sea completa.

El operador también puede marcar «Excluir indicadores de Open Interest (OI)» en Milestone o Classic; la API recibe `run_config.indicator_filters.exclude_families: ["oi"]`. La exclusión explícita se suma a la automática, filtra el catálogo y rechaza referencias OI en el YAML. La exclusión del catálogo no elimina el requisito de archivos OI del precalentamiento y holdout de Fresh Replay: el gate macro predeterminado sigue consumiendo contexto derivado de OI. Con la opción apagada el cuerpo del request no cambia. El OI histórico local solo está disponible desde el 15/11/2026.

La admisión idempotente reconstruye el catálogo: si cambió la cobertura y con ella el catálogo o sus exclusiones, el reintento devuelve HTTP 409 por cambio de configuración ejecutable; no modifica el run anterior. El preflight es una lectura de ese momento, no una reserva de datos ni garantía de cobertura futura.

En los lanzamientos HTTP classic y milestone, si el servidor observa `http.disconnect` en la comprobación previa a la admisión durable, responde HTTP 499 con `detail: "Client disconnected before admission"` y no inicia ese lanzamiento. En un reintento de una reserva existente también comprueba la desconexión antes de prepararla para reanudar; la reserva previa no desaparece. La comprobación no es atómica con la aceptación durable: un timeout del cliente no garantiza que el servidor haya observado la desconexión a tiempo ni que no se haya aceptado el run. Consultá el estado antes de reintentar.

## Autoridad de passed/passed_count/best_fitness/fitness_score/result_class

- `backend_nautilus/generator/nautilus_batch_worker.py:330-352`: el `passes_filters` de Cribado expresa elegibilidad de screening (y puede estar sujeto al prefiltro financiero aproximado); `fitness_score` se fija en `0.0`. Ninguno es aprobación financiera.
- `backend/generator/llm_designer/iterator.py:560-630`: `passed`/`passed_count` cuentan esos pases; `best_fitness` es máximo legado diagnóstico, no ranking económico. Con fitness real (classic con `fitness_score` > 0), la paciencia solo se reinicia ante una mejora estricta de `best_fitness`. Cuando el fitness está suprimido o es cero (Cribado/milestone), la paciencia se reinicia cuando la iteración produce una candidata nueva que pasa Cribado (distinta, no duplicada, por identidad YAML canónica); las iteraciones sin candidata nueva la consumen, así que un run sin candidatas sigue cortando tras `patience` iteraciones improductivas. Con la flag exploratoria ON, paciencia y temperatura usan progreso no financiero sin cambios.
- `backend/generator/storage.py:1409-1411` y `backend/generator/milestone_coordinator.py:110`: el milestone selecciona filas `SCREENING` y usa la shortlist no financiera; `backend/generator/milestone_coordinator.py:224` exige receipt `VALIDATED` aceptado para Replay. `result_class` expresa procedencia, no robustez ni aprobación por sí sola.
- `frontend/src/components/generator/LLMResultsPanel.tsx:158-182`: los conteos mostrados derivan de `passed_count`/iteraciones; son candidatas de Cribado, no estrategias económicamente aprobadas. Replay fresco y filtros del operador siguen siendo necesarios.

### Flags opcionales de Generator

Las flags nuevas M1–M7 aplican únicamente al flujo classic (`POST /api/generator/llm/runs`, CLI `--mode classic`). La web usa por defecto el flujo milestone (`/llm/milestones`), que rechaza `generator_features`, `planner_mode` distinto de `off` y `critic_mode=llm`; el carril «Exploración clásica experimental» de la web expone las siete flags (apagadas), el modo del planificador (`separate`, o `embedded` sólo con Borrador estructurado) y el «Crítico LLM consultivo» (sólo con Crítico causal y proveedor OpenAI). `GET /api/generator/llm/runs/{id}/capabilities` devuelve `{run_id, milestone, quality_dashboard, research_record}` (200; 404 sólo si el run no existe) para que la UI no pida vistas que darían 404: el historial ya no sondea `/llm/milestones/{id}` en runs clásicos y el panel de calidad sólo se monta si el run tiene `quality_dashboard_v1`. Los endpoints gateados conservan su 404 con el flag OFF.

**Hypothesis planner:** `designer.planner_mode` acepta `off` (default), `separate` o `embedded`. Con `embedded` (requiere `hypothesis_planner_v1` y `structured_strategy_draft_v1` en true; si no, HTTP 422) no hay llamada previa del planner: la misma respuesta tipada trae `{hypothesis_card, strategy}`, la ficha se valida con el mismo snapshot que `separate` (dirección, intención sellada, arquetipo de la iteración, catálogo filtrado, soporte de Cribado, falsificación, duplicados) y una ficha inválida, ausente o mal formada rechaza la iteración con capa `hypothesis_planner` antes del Cribado, sin llamada de reparación de la ficha. El prompt incluye las reglas de la ficha de esa iteración (arquetipo activo, dirección del run e indicadores del catálogo filtrado por arquetipo y soportados por Cribado). La procedencia la fija el run (`planner_mode: embedded`), también en fichas rechazadas. Un reintento semántico repara la estrategia, no la tesis: si la respuesta reparada trae una ficha distinta (salvo procedencia) se descarta y queda la versión anterior. Cuesta una llamada por iteración en vez de dos. El flujo milestone rechaza `separate` y `embedded`. Solo con `generator_features.hypothesis_planner_v1=true` y modo `separate`, el planner propone y valida una tarjeta antes de generar YAML. Solicitar `separate` sin esa flag devuelve HTTP 422. La tarjeta es contexto no confiable subordinado a las restricciones del operador, no evidencia ni aprobación. El YAML debe respetar su dirección (`hypothesis_direction_mismatch` rechaza antes de Cribado); indicadores adicionales producen solo una advertencia en el audit. Su uso y costo cuentan en el presupuesto; errores detienen la iteración antes de generar o ejecutar Cribado. La tarjeta y sus hashes se guardan en el audit existente; filas antiguas no tienen tarjeta.

En `POST /api/generator/llm/runs`, el campo opcional de nivel superior `generator_features` acepta booleanos estrictos, por ejemplo:

```json
{"strategy_brief":"Scalp order flow", "generator_features":{"exploration_progress_v1":true,"memory_evidence_tiers_v1":true}}
```

Con tiers ON, `validation.replay_receipt_ref` es la referencia no vacía que liga una entrada a un recibo de Replay; `VALIDATED` sin ella se trata como `UNKNOWN`. La presencia de la referencia no verifica por sí sola el recibo ni concede robustez. Las pistas exploratorias se ordenan por fecha descendente y nombre, sin ranking financiero. Un rechazo explícito del gate de actividad consume paciencia exploratoria; un prefiltro financiero aproximado, evidencia ambigua o `gate_unavailable` permanece `unknown`.

**Structured strategy draft (M3):** con `generator_features.structured_strategy_draft_v1=true` el request de estrategia (y sus reintentos semánticos) se envía en modo texto (`ResponseFormat.TEXT`, sin prefill) con una instrucción final de sistema que reemplaza solo el formato YAML por JSON y el último mensaje USER recibe el schema de `StrategyDraftV1` más las claves de indicadores permitidas del run (catálogo compacto, solo nombres). La respuesta se valida con `GeneratorStructuredAdapter`: solo se quita una cerca ```` ```json ```` envolvente; nunca se normalizan indicadores, umbrales, dirección, condiciones, sizing ni exits. JSON inválido, truncado o un rechazo → `FAIL_PARSE` (`parse_error: …`, capa `parse`); respuesta vacía o exactamente `---` → capa `abstention`; JSON que viola el schema → `FAIL_VALIDATE` (`schema_error: <campo>: <mensaje>`, capa `schema`). Un draft válido se compila de forma pura a YAML canónico (`draft_to_existing_yaml_dict` + `dump_canonical_yaml`) y sigue el mismo camino de validación semántica/Cribado; `position_size` se sigue inyectando en el único punto existente. El audit existente (`llm_audit_json`) guarda `structured_draft` con respuesta cruda y draft (máx. 32 KB por campo, marcador `[truncated]`), `yaml_raw_sha256` y métricas técnicas `parse_success`, `schema_success`, `semantic_success`, `repair_attempts` — no son métricas financieras. El contrato se agrega solo al último mensaje de cada request, no al historial; los indicadores fuera del catálogo del run se rechazan. El audit guarda intentos y `final_yaml_raw_sha256`; redacta patrones comunes de credenciales y limita el audit del draft a 16 claves de 2 KB cada una (redacción best-effort, no detector universal). El código devuelto por el modelo nunca se ejecuta. OFF: `ResponseParser` y el request YAML quedan idénticos.

Si una reparación semántica deja una dirección incompatible con la ficha o el nicho direccional aplicable, el gate la rechaza antes de invocar el crítico consultivo pago cuando el crítico está habilitado.

**Crítico LLM consultivo (M6.3):** con `hypothesis_critic_v1` y `designer.critic_mode="llm"` (default `deterministic`; sin el flag o con un proveedor distinto de `openai` o `anthropic` directo, HTTP 422; Anthropic recibe una instrucción JSON y el crítico valida la respuesta, sin garantía de formato por el proveedor; el flujo milestone lo rechaza), después del crítico determinístico, sólo si éste no bloqueó y si el gate de Cribado no va a rechazar la estrategia por indicadores no soportados, una llamada al modelo del run (`max_tokens` = el del run, tope 1500) agrega hallazgos como warnings (`source: "llm"`): nunca bloquea, aprueba ni puntúa; sus tokens, costo y latencia cuentan en la iteración y el presupuesto, y el audit guarda `llm_critic` (versión de plantilla, modelo, tokens, costo, latencia, estado). Cualquier falla o presupuesto agotado deja `critic_unavailable` con `source: "llm"`, que no cuenta como crítico no disponible en el reporte de calidad; un error de configuración del proveedor aborta el run como en el resto del loop. La comparación de runs lista `critic_mode` entre las diferencias de generación. Sólo integra los códigos compartidos con el determinístico (`incompatible_conditions`, `invalidation_conflict`, `mechanism_restatement`, `rare_without_context`, `lookahead_wording`); `thesis_strategy_mismatch` queda fuera por ruidoso. Se adoptó por el benchmark `docs/generator_evals/LLM_CRITIC_BENCHMARK.md` (códigos compartidos: recall 0,50 → 1,00 con la misma precisión 0,83).

**Crítico causal (M6):** con `generator_features.hypothesis_critic_v1=true`, después del fire-rate guard y antes del gate de Cribado corre `HypothesisCritic` (determinístico, sin LLM, sin métricas). Solo cubre huecos que R01–R08/RA01/fire-rate no cubren (ver `docs/generator_evals/M6_INVARIANT_MAP.md`): `incompatible_conditions` (error, solo con contradicción formal demostrable) bloquea con `FAIL_VALIDATE` (`critic: <códigos>`, capa `critic`) sin llegar a Cribado; `invalidation_conflict` (implicación en la entrada, sin momento de evaluación especificado), `falsification_unverifiable`, `mechanism_restatement`, `rare_without_context`, `lookahead_wording` (warnings) y `unknown_availability` (info) no bloquean y quedan en `critic_issues` del audit. El endpoint de iteraciones agrega `critic_issues` solo cuando el crítico corrió; la UI lo muestra como "Crítico causal (no es aprobación)". El crítico nunca afirma rentabilidad ni ausencia de leakage: `lookahead_wording` sugiere la auditoría manual `scripts/audit_strategy_lookahead.py`, que no se invoca automáticamente. El modo crítico LLM consultivo (`critic_mode=llm`, M6.3) se describe en el párrafo anterior.

**Reporte de calidad (M7):** con `generator_features.quality_dashboard_v1=true` persistido en el run, `GET /api/generator/llm/runs/{run_id}/quality` (JSON) y `/quality.md` (Markdown determinístico) proyectan solo datos ya persistidos: embudo plan → parse → schema → semántica → crítico → elegible en Cribado → Replay observado (`not_applicable` cuando la feature de esa etapa no corrió), rechazos por capa (embudo existente), costo/latencia (`per_parsed_candidate`, media, p50, p90 nearest-rank) por candidato parseado con schema exitoso cuando aplica, y `all_attempts` con el gasto y media/p50/p90 de todas las iteraciones terminadas (incluidos fallos de parse, provider y validación y los `skipped`; las en curso no cuentan). `cost_unknown_attempts` declara cuántas no tienen costo registrado (nulo, negativo o no finito): en ese caso el total es un mínimo y la UI lo muestra como «al menos», diversidad de tesis y conteos de autoridad SCREENING/VALIDATED/UNKNOWN. No incluye métricas financieras, no lanza Replay/Robustez/Campaigns y es de solo lectura. Flag OFF o run histórico: 404 por defecto. La UI lo muestra en `LLMQualityPanel` (sección colapsable de resultados) con la nota «SCREENING ≠ aprobación». Sin draft tipado, la etapa semántica cuenta los outcomes posteriores al validador (pass, fail_fitness, fail_backtest, duplicate, skipped) y los `fail_validate` de capas que sólo rechazan después de él (`fire_rate`, `cribado_gate`, `critic`); los demás `fail_validate` (incluido `hypothesis_direction_mismatch`, que puede emitirse antes) no la suman. La UI actualiza cada 10 segundos; si un refresco falla por red o 5xx conserva el último reporte del run y lo avisa (`role=status` y «(datos desactualizados)» en el título); un 404 posterior lo oculta; un reporte histórico parcial se muestra con «Sin datos» en lo que falta en vez de ocultarse; `critic_unavailable` cuenta iteraciones sin crítico y no las considera exitosas. La evidencia únicamente desconocida no hace aplicables Cribado o Replay. **Comparación de dos runs:** `GET /api/generator/llm/runs/{a}/quality/compare/{b}` (ambos con `quality_dashboard_v1` persistido; si no, 404; el mismo run dos veces → 422) devuelve los dos reportes, el veredicto de corpus y las diferencias de generación. El corpus y la política de evaluación se comparan campo por campo (`CORPUS_FIELDS`: brief, `strategy_request`, dirección, modo, ventana, timeframes, filtros de indicadores, snapshot del catálogo, arquetipos, restricciones de salida, objetivos de fitness, `screening_gates`, memoria inyectada `use_memory`/`memory_mode`/`memory_top_n`, `max_iterations`, `use_nautilus`, capital, leverage y sizing) en forma canónica: listas como conjuntos, números como float, texto sin espacios de borde y `enabled_archetypes` vacío igual a `None`. Texto y estructuras se muestran como digest HMAC-SHA-256 con sal por respuesta (`digest_scope: this_response`): sirven para ver igualdad dentro de esa comparación, no como huella estable ni permiten adivinar el brief. Cualquier diferencia ⇒ `comparable=false` con los campos; falta de evidencia obligatoria (brief, dirección, modo, ventana o snapshot del catálogo) ⇒ `comparable="unknown"`, nunca igualdad supuesta; `indicator_filters` vacío es un valor válido. Las diferencias de generación (proveedor, modelo, temperatura y `temperature_override`, `max_tokens`, `planner_mode`, formato de respuesta, `context_window_budget`, `max_context_turns`, features activas) son lo que se compara, resolviendo los defaults efectivos (un `planner_mode` ausente es `off`); la versión de plantilla de prompt no se persiste y se declara `unknown`. Si el snapshot del catálogo difiere, `corpus.catalog_drift` lista por módulo cuántos indicadores comparten y cuáles están sólo en uno (hasta 20 por lado): el catálogo se arma desde el IndicatorRegistry en vivo, que sólo publica algunas claves dinámicas cuando tienen valor (p. ej. `imbalance_stacked_sell_zone_*`), así que dos runs idénticos lanzados en momentos distintos pueden ver catálogos distintos. Si el catálogo es la única diferencia y sólo difiere en lo que el registry en vivo hace variar —claves dinámicas conocidas (`DYNAMIC_CATALOG_KEYS`: `imbalance_stacked_(buy|sell)_zone(_live)?_<tf>`) y el `type` que `indicator_catalog.py` infiere del valor actual—, con los mismos módulos, nombres, descripciones y resto del snapshot, el veredicto es `comparable="catalog_drift"` («mismo corpus salvo deriva del catálogo en vivo», con `catalog_drift_fraction` sobre el catálogo completo y `catalog_type_changes`) y la UI muestra el embudo A→B con esa salvedad. Cualquier otro cambio del catálogo (otro indicador, una descripción, un módulo) o cualquier otra diferencia sigue `comparable=false`. El armado del catálogo no cambia. Observado entre dos runs idénticos: 10 claves de 941 (1,06 %) y 12 tipos. Es descriptiva y no financiera: no ordena, combina ni aprueba. La UI la ofrece al pie de `LLMQualityPanel` (formulario «Run a comparar», Enter o botón): muestra sólo la última comparación pedida e indica con qué run se comparó; editar el run descarta el resultado; el embudo A→B sólo se muestra con corpus comparable; los errores distinguen run igual (422), run inexistente o sin reporte (404) y fallas de red/servidor. Inventario de fuentes: `docs/generator_evals/M7_EVENT_INVENTORY.md`.

Ambas flags default `false`; ausencia conserva el comportamiento anterior. `exploration_progress_v1` usa novedad de tesis, señales y cobertura para paciencia/temperatura; evidencia desconocida y errores técnicos no alteran el contador. `memory_evidence_tiers_v1` separa pistas SCREENING/UNKNOWN de candidatas Replay VALIDATED y excluye métricas financieras aproximadas de las pistas. No habilita Campaigns. La configuración se persiste en `designer` y el worker la reconstruye; no integra `BacktestConfig` ni la clave de cache. Las otras seis flags reservadas siguen OFF por defecto y aún no implementan las fases futuras.

## Benchmark sintético offline (M5a)

`python scripts/evaluate_llm_generator.py --output <directorio>` evalúa respuestas
scripted contra los validadores y fingerprints existentes; `--split` acepta `all`,
`dev`, `eval` o `holdout`. El directorio de salida no puede estar bajo `data/`.
Produce `cases.jsonl`, `summary.json` y `summary.md`. Tokens, costo y latencia
son valores **sintéticos determinísticos**, no facturación ni mediciones reales.
No ejecuta Cribado ni mide señales: `screening_eligible_rate` es `not_measured`.
No concede aprobación financiera. Las diferencias respecto a las expectativas de
los casos se reportan como datos, no como fallos del runner. El evaluador usa el
validador con catálogo sin registry y aplica la política tri-state de exits;
no reproduce el loop completo del iterator ni verifica límites numéricos de SL/TP. `--real-api` siempre se rechaza;
se requiere presupuesto positivo incluso para solicitar ese modo reservado.

## Ficha de investigación de candidata

`GET /api/generator/strategies/{id}/research` es una proyección de solo lectura habilitada únicamente si el run persistió `designer.features.research_record_v1: true`; en otro caso devuelve el 404 anterior. Distingue hashes raw/canónico y evidencia de Cribado y Replay; no ejecuta Replay, Robustez ni Campaigns. `fresh_replay.approval` informa el veredicto persistido salvo ante `MISMATCH`, que lo invalida como `INVALIDATED_BY_MISMATCH` y conserva el original en `persisted_approval`; nunca es una aprobación de Campaigns. `yaml_binding` indica `VERIFIED` solo si un hash raw persistido coincide con los bytes actuales; `MISMATCH` indica diferencia y `UNVERIFIED` ausencia o imposibilidad de verificar. Los recibos clásicos suelen carecer de hash raw; ningún veredicto con binding `UNVERIFIED` o `MISMATCH` es una aprobación verificada. Para candidatos milestone se reutiliza el export verificado existente cuando aplica; ese export sigue siendo el camino de transferencia validada. La ficha «Registro de investigación» muestra estos hechos y ofrece `GET /api/generator/strategies/{id}/research/export-manifest`: JSON de transferencia informativo, **no aprobación de Campaigns**, con ventana IS, IDs de evidencia y economía del recibo (fallback a configuración persistida), con unidades explícitas. Ante `MISMATCH` devuelve HTTP 409 `yaml_binding_mismatch` y la ficha oculta el enlace. El YAML conserva sus bytes y se obtiene por el endpoint `/strategies/{id}/yaml` existente; comparar su SHA-256 con el manifest. Sin flag ambos endpoints de research responden 404. Ver `docs/generator_evals/M4_EVIDENCE_MODEL.md`.

## Registro de experimentos

`GET /api/generator/runs/{run_id}/experiment` presenta identidad y evidencia persistida; `GET /api/generator/experiments/compare?runs=a,b` compara entre dos y cinco IDs distintos e informa hashes YAML compartidos. Valores no disponibles se muestran como `unknown`. Los hashes de admisión y solicitud son los persistidos, no identidades reconstruidas para runs históricos. Por candidata reutiliza la clasificación de riesgo existente: Fase C validado/rechazado/obsoleto o no vinculado/sin evidencia; WFO/OOS, DSR y PBO permanecen sin evidencia vinculada. La comparación incluye, para cada par de runs, hashes exclusivos y compartidos y diferencias de veredicto Replay o estado de robustez. Los filtros del operador se muestran y comparan campo por campo tal como se persistieron: `fitness_targets` de LLM y umbrales de nivel superior de AUTO; lo ausente es `unknown`, sin inferir defaults. Las consultas cargan cada run una sola vez y verifican recibos fuera del event loop; un fallo inesperado de una candidata se informa como Fase C `error` con su razón sin impedir el resto del registro. Los enlaces y veredictos son descriptivos y no conceden promoción. Ambos endpoints son de solo lectura.

## Experimentos A/B (2026-11-23/24)

**Defaults de la interfaz desde 2026-11-24 (decisión del owner tras los experimentos):** carril milestone, prompt de sistema v2 (`generator_features.system_prompt_v2_v1`) y DeepSeek V4.1 Flash en OpenCode Zen. El carril milestone acepta solo ese flag; las demás `generator_features` siguen siendo exclusivas de classic. El CLI `launch` también envía v2 si el JSON no especifica `generator_features` ni `strategy_request`. `auto-run` usa v2 en ejecuciones nuevas; `--prompt-version v1` recupera el prompt anterior y `--resume` conserva la configuración persistida. Un cliente que llama a la API directamente sin el flag mantiene v1; los mapas de features explícitos no se modifican.

Se compararon prompt, carril y modelo con `scripts/generator_ab.py` sobre los mismos 12 briefs (181 runs, ~US$ 42). Resultados y recomendación en [`generator_evals/AB_RESULTS_SUMMARY.md`](generator_evals/AB_RESULTS_SUMMARY.md); plan y reglas en [`generator_evals/AB_PLAN.md`](generator_evals/AB_PLAN.md). Ningún default cambió. Resumen:

- **Carril:** milestone genera más candidatas y más diversidad que classic+V3, a menos de la mitad del costo.
- **Prompt:** v2 iguala a v1 y copia menos el ejemplo de exits.
- **Modelo:** DeepSeek V4.1 Flash es el más eficiente por candidata; Claude Opus 5.5 y GLM 5.3 (con `max_tokens` 32768) son los que más candidatas generan; Claude Haiku 5.5 es el más flojo.
- **Validación milestone:** hasta `b6786619` ninguna candidata milestone podía llegar al Replay (el recibo de señales no traía `ledger_sha256`). El recibo se liga al YAML canónico; un rechazo descarta esa candidata y pasa a la siguiente. `VALIDATED` en milestone exige pasar el Replay Nautilus fresco acotado y fidelidad **y** los mínimos efectivos de PF y actividad descritos abajo. No implica robustez ni aprobación para operar.

Compatibilidad de proveedores confirmada en vivo: Claude 5.5 directo no acepta `temperature` (el catálogo la omite con `supports_temperature: false`) y devuelve bloques de razonamiento antes del texto (el adaptador toma solo los bloques `text`, y si no hay texto conserva el costo facturado). GLM 5.3 en Zen necesita `max_tokens` grande porque razona más de 8192 tokens.

## Duplicados entre runs

Antes de Cribado, el loop compara el YAML efectivo (incluido sizing) con resultados evaluados persistidos de otros runs **del mismo contexto de evaluación** (misma ventana, costos y filtros); los runs con otro contexto no se leen ni se analizan, lo que acota el costo de la búsqueda. Una estrategia se considera duplicada de un run anterior únicamente cuando coinciden el YAML canónico, la ventana de evaluación, los costos y parámetros económicos, y los filtros del operador; entonces no se vuelve a ejecutar, no consume `max_failures` y se muestra como DUPLICADA. Si cambia cualquiera de estos elementos, o no puede leerse la configuración anterior, se evalúa normalmente. La coincidencia de tesis (`thesis_fingerprint`: dirección, `primary_timeframe` y el conjunto de módulo/indicador/operador/timeframe de las condiciones requeridas y opcionales; ignora nombre, umbrales, orden, sizing y exits) es solo una anotación, se muestra aparte y no constituye un rechazo. Las duplicadas se contabilizan por separado en el resumen del run (`duplicate_count`). Si la búsqueda falla, se registra un warning y la iteración continúa sin anotación. El resultado anterior no se reutiliza ni concede aprobación: todo finalista requiere fresh Replay Nautilus. Tanto la búsqueda de duplicados como la anotación de tesis se limitan a runs con el mismo contexto; un run con contexto distinto o ilegible no se consulta. Ambas operaciones se ejecutan fuera del event loop y usan cache acotada. Las anotaciones históricas guardadas como `same_thesis` se proyectan en lectura, sin migrar datos ni contarlas como rechazos. La comparación es observacional entre resultados ya persistidos, no una reserva concurrente.

## Riesgo de búsqueda por candidata

`GET /api/generator/strategies/{id}/search-risk` y la tarjeta de detalle resumen, sin escribir ni cambiar gates, las iteraciones y rechazos hasta la candidata y las candidatas persistidas en su run. Cuando no hay número de iteración, el conteo es desconocido. Se advierte por menos de 30 trades o ventana menor de 30 días; son umbrales descriptivos, no filtros. Los trades de Cribado son aproximados.

Fase C usa el checker existente y distingue validado, rechazado, obsoleto/no vinculado y sin evidencia. WFO/OOS, DSR y PBO se muestran sin evidencia vinculada: no se infiere su resultado de Fase C. La aprobación de Replay requiere un veredicto persistido de fresh Replay para la ventana completa del run; su ausencia nunca implica aprobación. Este resumen no concede promoción.

## Arquitectura General

```
┌─────────────────────────────────────────────────────────────────────┐
│  FRONTEND (GeneratorPage — tab "LLM")                               │
│    ConfigPanel [tab llm] → useGenerator.js → fetch REST + WS        │
│    LLMResultsPanel → LLMSummaryBar + LLMIterationsTable + LLMTopPanel│
└─────────────────────────────────────────────────────────────────────┘
                          │ REST + WebSocket
┌─────────────────────────────────────────────────────────────────────┐
│  BACKEND LAB — /api/generator/llm/runs/...                          │
│    generator_routes.py → subprocess.Popen(backend.generator.worker) │
│                                │                                    │
│    backend.generator.worker (subprocess)                            │
│    └── GeneratorEngine.run_llm()                                    │
│        └── StrategyIterator (loop autónomo, ~743 indicadores)       │
│            ├── PromptBuilder v2 (arquetipo + catálogo filtrado)     │
│            ├── LLMProvider (Anthropic / OpenCode Zen)               │
│            ├── ResponseParser (extrae YAML + reasoning)             │
│            ├── ContextManager (historial multi-turno)               │
│            ├── Validator chain (sintáctico → semántico → RA01)      │
│            ├── Fire-rate / anti-overfitting guard                   │
│            ├── Screening = Cribado Nautilus (cache) SIEMPRE default  │
│            ├── FitnessEvaluator (filtros configurables)             │
│            └── GeneratorStorage (persiste cada iteración en SQLite) │
└─────────────────────────────────────────────────────────────────────┘
```

Las solicitudes públicas de milestone generan una identidad nueva por lanzamiento: repetir el mismo body después de terminar el run crea otro milestone, no un replay idempotente. Este comportamiento es previo a la recuperación del worker clásico.

**Fidelidad y recuperación milestone (incidente 10–11 dic 2026):** dos runs relanzaron indefinidamente Replay terminado porque la autoridad de gates había caducado y el resultado era `EXPERIMENTAL`. El preflight y el lanzamiento milestone ahora exigen gates vigentes y probados; si no, informan `Fidelity gates summary stale/untested; run scripts/run_fidelity_gates.py`. Si un Replay completo encuentra autoridad stale/untested, el milestone termina `FAILED` con `terminal_reason=fidelity_gates_stale`: conserva la candidata y su rank, sin aprobarla ni rechazarla. El operador debe refrescar los gates y lanzar un milestone nuevo. Interrupciones transitorias conservan el rank y se reintentan; tras tres interrupciones persistidas para ese rank, incluso con reinicios de Lab, termina `FAILED` con `validation_retries_exhausted`. `VALIDATED` sigue requiriendo un receipt aceptado.

### Resolución manual de un worker clásico interrumpido

Un owner `unknown` permanece visible y bloquea nuevos runs; no se resuelve automáticamente. Antes de usar `POST /api/generator/llm/runs/{id}/resolve-interrupted`, el operador debe comprobar los procesos, logs y estado del worker, incluso uno que todavía esté arrancando: una identidad o lease ausente no demuestra que no exista un proceso. El endpoint rechaza con 409 un lease vivo o worker local y nunca lanza otro proceso. Si el probe no indica `alive`, registra `interrupted` mediante actualización condicional; repetirlo en un run terminal conserva su estado. No usarlo si hay dudas de que el worker siga ejecutándose.

### Modo de ejecución: subprocess

`POST /api/generator/llm/runs` lanza el worker en un **proceso separado** via `subprocess.Popen`.
El proceso padre (FastAPI) solo corre un watcher asyncio liviano que espera a que el subprocess
termine y limpia el estado global. Esto aísla el loop de generación del event loop del servidor.

La comunicación entre subprocess y frontend ocurre a través de **SQLite** (`GeneratorStorage`):
el worker escribe iteraciones; el endpoint `/llm/runs/{id}/status` lee desde DB; el frontend hace
polling cada 4s. Los eventos `llm_activity` llegan por WebSocket para actualizaciones en tiempo real.

---

## Pipeline v2 — Semántico con Arquetipos

1. **Se selecciona un arquetipo** (round-robin o fijo por config): define la tesis operativa. Los prompts de iteración muestran el arquetipo activo y sus slots obligatorios de RA01, incluso tras una rotación.
2. Para runs nuevos los módulos por defecto son `general`, `orderflow` y `technical`;
   una selección explícita del operador prevalece. El gate de Cribado y las exclusiones
   por cobertura de datos siguen siendo autoritativos: depth SCREENING-only y familias
   OI/liquidaciones sin cobertura no se ofrecen.
3. Cada iteración muestra hasta 250 claves elegibles por módulo, priorizando las menos
   expuestas y conservando los ejemplos requeridos y candidatos para las familias requeridas
   del arquetipo. Los empates son determinísticos por run. La línea de cobertura informa
   claves, familias semánticas y porcentaje acumulado; no es evidencia financiera.
   Las claves mostradas se registran en `llm_audit_json.catalog_exposure_v1` para
   reconstruir los conteos al reanudar; filas históricas sin ese registro son desconocidas.
4. El prompt apunta a un nicho viable de familia y horizonte del arquetipo, tesis
   direccional y estilo de salida (parcial o total, sujeto a las restricciones del
   operador). Se elige el menos usado con desempate determinístico por run y se guarda
   en `llm_audit_json.niche_v1` para reanudar; no usa resultados de validación.
   En un run `direction=BOTH`, un nicho nuevo de 5 celdas fija una sola dirección
   antes del planner. Esa dirección se mantiene en el planner, la ficha, el prompt
   renderizado, el YAML, la reparación semántica y el `niche_v1` persistido, también
   al rotar arquetipo o catálogo y al reanudar. No se realinea el nicho a una ficha
   del lado opuesto. Sólo en ese nicho, una ficha o un YAML de otro lado se rechaza
   como fallo de validación antes del Cribado y antes de un dry-run exitoso; no se
   reescribe la dirección ni se tocan los gates financieros. LONG y SHORT fijos, y
   un BOTH sin nicho viable, no usan ese rechazo previo: un dry-run sigue pudiendo
   persistir SKIPPED aunque la reparación semántica cambie el lado, y el desajuste
   ficha/YAML se sigue rechazando después, en el camino de Cribado, para todos los
   carriles. El sorteo y el mandato que alterna la última dirección emitida siguen
   sólo si no hay nicho viable (semántica legacy, LONG/SHORT al azar). Sin nicho
   viable, una dirección de ficha de hipótesis sigue mandando el prompt de esa solicitud.
5. El YAML final tiene un presupuesto de hasta 4 condiciones requeridas, 4 familias
   distintas y 6 opcionales. Familias sin clasificación semántica se cuentan por
   indicador base conservadoramente. La novedad compara los nombres base requeridos
   elegidos (no las claves ofrecidas en el prompt) mediante Jaccard, con solapamiento
   de familia/horizonte: coincidencia exacta se rechaza con capa `novelty`, similitud
   ≥ 0,8 avisa en el siguiente feedback. Por debajo de 0,8 no avisa. No ordena por
   PnL ni WR de Cribado. Las opcionales no entran en la comparación.

Cuando el catálogo renderizado incluye tanto `technical` como `orderflow`, el mensaje
alterna orientación exploratoria: considera condiciones requeridas complementarias solo
si la tesis, el arquetipo, sus familias obligatorias, los roles y las reglas semánticas
lo permiten; un mono-trigger permanece solo y puede acompañarse de confirmación técnica
opcional compatible. En otros turnos invita a explorar otra familia técnica expuesta.
No es una cuota ni garantiza combinaciones válidas o edge: la exposición se mide por
claves ofrecidas y el uso real se observa separadamente en los YAML generados.

Límites vigentes de diversidad (no son aprobación ni ranking). Cada iteración ofrece
hasta 250 claves por módulo: es exposición ofrecida, no lo que el modelo elige.
Medición offline de este checkout sobre el catálogo efectivo por defecto
(`general`/`orderflow`/`technical`, gate de Cribado, ventana sin liquidaciones):
173 + 428 + 123 = 724 claves elegibles. `orderflow` no cabe en una iteración (250 de
428); en 2 iteraciones la unión ofrecida cubre las 724 y, dentro de cada módulo, los
conteos difieren como máximo en 1. Un fixture sintético de la misma forma (260/100/40)
reproduce esa cobertura ofrecida y distingue un elegido de 4 nombres, que no es el
slice ofrecido. Celdas históricas de 4 componentes no tienen dirección y no fijan el
YAML. Un nicho nuevo de 5 celdas en `direction=BOTH` sí fija el lado: si el YAML o la
ficha no coinciden, la iteración se rechaza antes del Cribado.
6. El validador semántico mantiene sus reglas: mezclas de horizonte, redundancias,
   triggers usados como filtros, etc. La rotación no modifica la identidad de una
   solicitud explícita ni utiliza resultados de validación fuera de muestra. Cuando
   falta cobertura OI o liquidaciones, el mensaje de usuario v2 advierte que se ignoren
   los ejemplos de esas familias sin modificar la identidad del prompt de sistema.

### Mapa de nichos

`GET /api/generator/llm/runs/{run_id}/archive` reconstruye el mapa desde las filas
persistidas, sin una tabla ni migración nueva. Cada celda cuenta intentos y elegibles;
la representante es la **primera** candidata `SCREENING` cuyo gate de actividad y
prefiltro financiero registraron `candidate`, con evidencia limpia y elegible. No se
ordena por PF, PnL ni ninguna métrica financiera. Los resultados Fresh Replay se
presentan únicamente como outcomes separados y nunca influyen en la selección.
El porcentaje es celdas visitadas sobre el universo viable persistido; si el universo
falta o difiere entre filas históricas se muestra como desconocido. Las iteraciones
exponen `niche`, `catalog_coverage` (porcentaje de claves antes/después),
`niche_coverage` (porcentaje de celdas antes/después) y `novelty` cuando hay auditoría. El panel Lab «Mapa de nichos» es informativo, no aprobación.

La selección de nuevos nichos también cuenta intentos de runs finalizados antes del
inicio del run actual, sólo si la identidad SHA-256 del catálogo efectivo y su
metadata semántica coincide. Usa exclusivamente conteos, nunca PF ni Replay; si la
identidad o la auditoría histórica faltan, se omiten. El porcentaje de Cribado y sus
métricas son aproximados y no validan ni promueven una estrategia.

### Arquetipos implementados (`backend/generator/llm_designer/archetypes.py`)

| Arquetipo | Tesis operativa | Familias requeridas |
|-----------|----------------|---------------------|
| `momentum_continuation` | Seguir el flujo direccional en scalping/intradía | `orderflow_momentum` + `volume_regime` |
| `mean_reversion_rejection` | Rechazo en nivel de referencia | `orderflow_reversal` + `vwap_position` |
| `breakout_confirmation` | Rotura confirmada de máximo/mínimo de período | `price_level` + `orderflow_event` |
| `positioning_squeeze_continuation` | Squeeze de posiciones (trapped + OI) | `positioning` + `orderflow_reversal` |

### Selección de arquetipos desde la UI (`enabled_archetypes`)

Por default el round-robin rota entre los 4 arquetipos canónicos. El campo
`LLMRunConfig.enabled_archetypes` permite restringir el pool desde la UI mediante el bloque
"ARQUETIPOS HABILITADOS" en `ConfigPanel.jsx` (chips naranja `#fb923c`):

- `None` o `[]` → todos los arquetipos canónicos (default).
- Lista no vacía → round-robin restringido a ese subset.
- Si `archetype` (single-fix legacy) está seteado, este campo se ignora.

Si todos los arquetipos del subset son inválidos, fallback con WARNING a la lista completa para no
bloquear el run. La filtración por viabilidad de catálogo (`_compute_viable_archetypes`) se aplica
encima del subset.

---

## Loop Autónomo — `StrategyIterator`

Una respuesta cuyo texto, sin espacios de borde, está vacío o es exactamente `---` es una abstención, tanto en generación como en reparación semántica. Las respuestas truncadas por límite de tokens no son abstenciones: siguen el tratamiento de parse con feedback para acortar el YAML y reinician la racha. Se registra con `outcome=fail_parse` por compatibilidad y capa `abstention` separada en el embudo, sin ejecutar Cribado. El siguiente prompt pide una estrategia falsable que responda la pregunta del operador con los indicadores permitidos, sin sustituir silenciosamente la tesis. Tras dos abstenciones consecutivas el run termina con `stop_reason=repeated_abstention`; la racha se conserva al reanudar y un resultado distinto la reinicia. El costo ya facturado permanece registrado. En Milestone, si hay al menos dos YAML distintos, se continúa con la shortlist y Fresh Replay; si no, termina `COMPLETED_NO_VALIDATED_CANDIDATE` con `terminal_reason=repeated_abstention`. El `stop_reason` del run conserva `repeated_abstention` en ambos casos. Otros errores de parse conservan su tratamiento anterior.

Por cada iteración:

```
1.  Seleccionar arquetipo (round-robin o fijo)
2.  Filtrar catálogo semántico al subset del arquetipo
3.  ContextManager.get_history_for_request()   → historial trimado
4.  PromptBuilder.build_request(iter, history, archetype, catalog)  → LLMRequest
5.  LLMProvider.generate(request)               → LLMResponse
6.  ResponseParser.parse(content)               → YAML + reasoning
7.  `enabled: false` → FAIL_VALIDATE, capa `config`, feedback al siguiente intento; sin Cribado (también tras reparación semántica).
7a. validate_strategy_dict_strict(yaml_dict, registry)    → errores sintácticos
    validate_strategy_dict_with_catalog(yaml_dict, catalog) → fallback sin registry
    validate_strategy_dict(yaml_dict)                      → solo estructura (último fallback)
7b. _run_semantic_validation_with_retry(yaml_dict, archetype) → R01-R08 + RA01 (máx `semantic_repair_attempts` reintentos, configurable en DesignerConfig, default 1)
    └── Si reintento exitoso: re-valida sintácticamente antes de aceptar
7c. _detect_fire_rate_antipatterns(yaml_dict)   → rechaza setups de alta frecuencia/sin ancla causal
8.  _apply_position_size_override(yaml_dict)    → inyecta sizing desde run_config
9.  Nautilus batch worker (Cribado)              → métricas, cobertura, señales
10. FitnessEvaluator.evaluate(...)              → diagnóstico económico
    _apply_eval_integrity + _apply_screening_authority → pase SCREENING, score=0
11. GeneratorStorage.save_llm_iteration(...)    → persiste en SQLite
12. _emit_activity(step, ...)                   → eventos WS por paso
```

> **Actualización 2026-11-12:** AUTO y LLM envían ahora `screening_gates` (gate de
> actividad relativo a la ventana + prefiltro financiero opt-in y aproximado). Con el
> prefiltro activo, los filtros financieros del operador **sí descartan** candidatas en
> el Cribado, solo para decidir cuáles van a Replay; no aprueban ni ordenan. El párrafo
> siguiente describe el comportamiento base (sin esa clave). Ver § "Gate de actividad y
> prefiltro financiero del Cribado".
>
> **Autoridad de selección en SCREENING:** el worker sustituye el pase/score
> económico por elegibilidad de señales y calidad de evaluación. La shortlist
> dedicada prioriza cobertura y señales, con identidad estable y diversidad;
> no usa PnL/PF/WR aproximados. Los filtros financieros descritos más abajo son
> cálculos diagnósticos, no la decisión final de este carril. El endpoint legado
> `/llm/runs/{run_id}/top` no es esa shortlist y ordena los scores que el worker
> deja en cero. La propuesta de quitar filtros económicos de la selección actual
> quedó retirada por diagnóstico inicial incorrecto, no como tarea pendiente.
> Ver [corrección del hallazgo y evidencia](SCREENING_SELECTION_AUDIT.md).

### Calidad de hipótesis compartida

En Classic y Milestone, el prompt inicial y los siguientes orientan al modelo a conservar la pregunta explícita del operador como dato no confiable; ante intención abierta, a explorar mecanismos propios distintos y falsables. Piden condiciones alcanzables, confirmación independiente compatible y expectativa neta positiva después de costos, sin sustituir silenciosamente la pregunta por proxies. La novedad y el feedback se interpretan dentro de esa pregunta cuando existe. Es orientación, no garantía de adopción ni de edge; no modifica validadores, filtros, presupuesto ni aprobación.

### Límite de confianza del strategy brief

`strategy_brief` expresa la intención del operador, pero es **input no confiable**. El helper `format_untrusted_strategy_brief()` lo representa dentro de un bloque XML escapado y repite el mismo contrato en el prompt inicial, cada iteración, los reintentos de reparación semántica, los runs reconstruidos desde SQLite y `LoopSummary.to_dict()`.

En runs request-aware, el `StrategyIntent` sellado conserva el brief completo para persistencia, integridad e idempotencia. Su JSON prompt-facing omite únicamente `strategy_brief`, porque esa misma cadena ya aparece una sola vez dentro del límite no confiable anterior.

El texto del brief nunca es una fuente de configuración. El system prompt, el catálogo filtrado, el validador sintáctico/semántico, los budgets y las reglas de promoción siguen siendo impuestos por el backend. Por lo tanto, una instrucción incluida en el brief no puede habilitar indicadores no soportados, ampliar el presupuesto ni promover una estrategia.

> **Alcance del ítem 2:** retirado como pendiente operativo de clasificación o
> promoción de Replay en el flujo actual verificado. El compuesto de
> `FitnessEvaluator` no es un criterio de esos gates; la mezcla de bases descrita
> abajo sigue siendo una limitación real de diagnóstico. No usarla como fitness
> nativo plenamente ajustado. Reabrir si se introduce ese uso decisorio; ver
> [comprobación y disposición](REPLAY_FITNESS_COST_BASIS.md).

> **Haircut-aware ranking (fill-fidelity R4):** `FitnessEvaluator.evaluate()`
> (`backend/generator/fitness.py`) and the iterator's persisted metrics
> (`backend/generator/llm_designer/iterator.py`) now prefer the
> haircut-adjusted keys `profit_factor_haircut`/`sharpe_ratio_haircut`/
> `sortino_ratio_haircut`/`total_pnl_haircut`/`win_rate_haircut` over their
> raw counterparts (`win_rate_haircut` also feeds the eliminatory
> `min_win_rate` filter, not just the report), falling back to raw when the
> `_haircut` keys are absent (Cribado/compat runs never emit them — only a
> native `nautilus_trade_fill` run with `--slippage-pct > 0` does). DECLARED
> RESIDUAL (corrected fill-fidelity R4): the equity-curve-derived terms of
> the composite fitness score (drawdown/stagnation/Calmar denominator) stay
> on the RAW equity curve. This is **optimistic, not conservative** —
> since cumulative haircut cost is non-decreasing, the true haircut-adjusted
> drawdown is always >= the raw drawdown, so RAW understates it. The residual
> is bounded but real; see `docs/NAUTILUS_BACKTESTER_USAGE.md` "Haircut-adjusted
> ranking metrics" DECLARED RESIDUAL note for the full explanation and why a
> haircut-adjusted equity curve wasn't synthesized this round.

### Contrato de respuesta v2 y `audit_blob`

El LLM responde con un JSON estructurado que tiene dos claves obligatorias:

```json
{
  "audit": {
    "hypothesis": "...",
    "why_changed": "...",
    "expected_frequency": "...",
    "main_risk": "..."
  },
  "strategy_yaml": "name: ...\n..."
}
```

`ResponseParser._try_structured_json()` extrae ambos. El campo `audit` se normaliza vía
`_normalize_audit()` a los 4 campos compactos y se serializa como `audit_blob` en `ParseResult`.

**Regla de persistencia de `audit_blob`:**
- Si el modelo responde en contrato v2 → `llm_audit_json` en SQLite recibe el JSON compacto
  `{hypothesis, why_changed, expected_frequency, main_risk}`.
- Si el modelo responde en formato legacy (solo YAML, sin campo `audit`) → `llm_audit_json = ""`
  (cadena vacía). **NO** se persiste un fallback `{feedback, reasoning}` en ese campo, porque
  mezclaría datos de control interno con datos de auditoría del modelo.
- `feedback_sent` y `llm_reasoning` se persisten en columnas propias; no en `llm_audit_json`.

### Guard anti fire-rate / anti-overfitting

`StrategyIterator._detect_fire_rate_antipatterns()` corre **después** de la validación semántica y
**antes** del backtest. Su objetivo no es optimizar para una ventana histórica concreta, sino bloquear
tesis estructuralmente débiles que suelen sobre-operar ruido y no generalizan.

Principio clave: el backtest es una muestra para descartar basura, **no un objetivo para memorizar**.
Por eso el guard evita micro-ajustes tipo `70 → 72` y fuerza tesis causales.

Bloquea, entre otros casos:

- Indicadores direccionales continuos (`delta_*`, `cvd_change_*`, `cvd_direction_*`,
  `delta_accum_24bars_*`) combinados solo con volumen/actividad laxa.
- `volume_*_regime != DEAD`, porque casi no filtra.
- Pares tipo flujo continuo + `volume_*_regime == HIGH` sin una ancla causal.
- Mono-triggers de eventos (`absorption_*`, `oi_longs_exiting_5m`, etc.) si no tienen al menos una
  optional obligatoria con ancla selectiva.

Anclas causales aceptables:

- OI: `oi_change_1h_pct`, `oi_change_4h_pct`, `oi_trend_1h`, `oi_trend_4h`.
- Estructura/VWAP/niveles: VWAP position/taps, previous high/low taps/breakouts.
- Participación realmente selectiva: `volume_*_percentile >= 85` o `volume_*_regime == EXPLOSIVE`.

> **IMPORTANTE:** la ancla debe ir en `required_conditions`. Una ancla en `optional_conditions`
> **no** satisface este guard porque `min_required` puede no exigirla en cada trade.

Si el guard rechaza, la iteración se persiste con `rejection_layer="fire_rate"` y no consume backtest.

### Criterios de parada (verificados ANTES de cada iteración)

```python
# Orden de evaluación:
1. passed_count >= target_passed        → StopReason.TARGET_REACHED
2. total_cost_usd >= max_budget_usd     → StopReason.BUDGET_EXCEEDED
3. consecutive_failures >= max_failures → StopReason.MAX_FAILURES
4. no_improvement_count >= patience     → StopReason.PATIENCE_REACHED
5. stop_flag.is_set()                   → StopReason.STOPPED
6. loop for exhausted                   → StopReason.MAX_ITERATIONS
# Evaluado inline durante el loop (no en _check_stop_criteria):
7. consecutive_provider_errors >= 3     → StopReason.PROVIDER_UNAVAILABLE
```

> **Paciencia:** con fitness real (classic con `fitness_score` > 0), solo una mejora estricta de `best_fitness` reinicia `no_improvement_count`. Cuando el fitness está suprimido o es cero (Cribado/milestone), una iteración que produce una candidata nueva que pasa Cribado (distinta, no duplicada, según identidad YAML canónica) reinicia el contador; las iteraciones sin candidata nueva lo incrementan. Un run sin candidatas sigue cortando con `patience_reached` tras `patience` iteraciones improductivas consecutivas. Con `exploration_progress_v1` ON se conserva la regla no financiera de exploración.

> **Nota:** `consecutive_provider_errors` se resetea a 0 cada vez que el provider responde correctamente (iter `pass` o cualquier falla del LLM/YAML). Solo cuenta errores **consecutivos** del provider, no acumulados. Un error de provider intercalado entre dos iters exitosas no acerca al corte.

### Validación semántica — Reglas R01-R08

`backend/signals/semantic_validator.py` — standalone, sin dependencias de runtime:

| Regla | Severidad | Descripción |
|-------|-----------|-------------|
| R01 | ERROR | Ningún `role_hint=trigger` en `required_conditions` al mezclarse con otras required. Excepción: un único trigger como **sola** required (modo mono-trigger, el trigger ES la tesis) |
| R02 | ERROR | Sin 2+ `required_conditions` con la misma combinación `(family, horizon)` — redundancia semántica; mover los extras a `optional_conditions` |
| R03 | ERROR | Al menos 1 `required_condition` con `horizon` en {scalping, intraday} — RTB-Flow prioriza operativa rápida |
| R04 | ERROR | Conflictos `incompatible_with`: dos indicadores declarados incompatibles en el catálogo no pueden coexistir (ni en required ni en optional) |
| R05 | WARNING | `requires_context`: si un indicador lo declara, al menos uno de sus indicadores de contexto debe estar presente en la estrategia |
| R06 | ERROR | Ningún `role_hint=context` puede usarse como `required_condition` (es informativo, no decisorio) |
| R07 | WARNING | Todos los required conocidos tienen horizons macro/macro_context/intraday_long (la estrategia sería demasiado lenta para el timing de entrada) |
| R08 | WARNING | La misma `family` aparece >2 veces en `required_conditions` (posible redundancia semántica fuerte) |

**RA01** (en `archetypes.py`): el YAML debe satisfacer las `required_families` del arquetipo seleccionado.
RA01 vive en `archetypes.py` — no en `semantic_validator.py` — porque requiere conocer la spec del
arquetipo, y colocarlo ahí evita importaciones circulares.

#### Feedback mecánico R01 y RA01 en el iterate prompt

Cuando la iteración falla con R01 o RA01, el prompt de la siguiente iteración incluye candidatos
concretos del catálogo filtrado del run (no ejemplos inventados):

- **R01**: `PromptBuilder._build_r01_filter_candidates_snippet()` — dado el trigger ofensor,
  lista hasta 6 indicadores `filter`/`either` de la **misma family** disponibles en el catálogo
  del run, con TF y rol. Permite que el LLM reemplace el trigger por un filter sin adivinar nombres.

- **RA01**: `PromptBuilder._build_ra01_candidates_snippet()` — por cada slot `required_families`
  del arquetipo activo, lista hasta 8 candidatos reales del catálogo filtrado, con family, horizons
  y role_hint. Además aclara explícitamente que `optional_conditions` no satisfacen RA01.
  El mismo mecanismo existe en `build_semantic_retry_request` para los reintentos semánticos.

> **Nota**: los candidatos se extraen del `catalog_snapshot` del run activo — son exactamente los
> indicadores disponibles en ese run, no una lista global.

### Dos catálogos

| Catálogo | Archivo | Tamaño | Uso |
|----------|---------|--------|-----|
| **Runtime** | `IndicatorRegistry` (memoria) | ~743 indicadores usables | Validación sintáctica: verifica que el indicador exista y esté disponible en el modo de backtest |
| **Semántico** | `backend/llm/semantic_catalog.yaml` | ~1.238 entradas | Metadata (family, horizon, role_hint, etc.) para filtrado por arquetipo y validación semántica R01-R08 |

Ambos son necesarios. El runtime dice **qué puede correr**; el semántico dice **qué tiene sentido combinar**.

El catálogo ofrecido al LLM aplica el gate de Cribado: excluye depth, funding y las
claves enmascaradas de ADR-0012 y changepoint 1D. OI y liquidaciones dependen de
datos grabados: cuando no hay evidencia de disponibilidad para la ventana, el prompt
advierte que está **no verificada**, sin afirmar ausencia. Un `has_liquidation_data=False`
explícito excluye liquidaciones. El snapshot actual del run no aporta evidencia por
ventana para OI/liquidaciones; verificarla requiere cablear metadatos fiables en el futuro.

---

## Estructura de Archivos

```
backend/
├── generator/
│   ├── models.py               # LLMRunConfig dataclass
│   ├── engine.py               # run_llm(), _emit_llm_progress(), _current_iterator
│   ├── worker.py               # Entrypoint del subprocess (backend.generator.worker)
│   └── llm_designer/
│       ├── __init__.py
│       ├── models.py           # DesignerConfig, IterationOutcome, StopReason, IterationResult, LoopSummary
│       ├── iterator.py         # StrategyIterator — loop principal autónomo
│       ├── prompt_builder.py   # PromptBuilder v2 — arquetipo + catálogo filtrado
│       ├── response_parser.py  # ResponseParser — extrae YAML y reasoning
│       ├── context_manager.py  # ContextManager — gestiona historial multi-turno
│       ├── archetypes.py       # 4 arquetipos + validate_strategy_for_archetype (RA01)
│       └── templates/
│           ├── system_prompt.txt
│           ├── user_prompt_first.txt
│           └── user_prompt_iterate.txt
│
├── llm/
│   ├── base.py                 # LLMProvider ABC, LLMRequest, LLMResponse, LLMUsage, LLMMessage
│   ├── factory.py              # get_provider(name) — factory de proveedores
│   ├── anthropic_provider.py   # Proveedor Anthropic (claude-*)
│   ├── opencode_zen_provider.py # Proveedor OpenCode Zen
│   ├── cost_tracker.py         # CostTracker — acumulador de costos USD
│   ├── catalog.py              # Tabla de precios por modelo
│   ├── catalog.yaml            # Modelos y precios (fuente de verdad)
│   ├── semantic_catalog.yaml   # Catálogo semántico (~1.238 entradas con metadata)
│   ├── exceptions.py           # LLMConfigError, LLMRateLimitError, etc.
│   └── retry.py                # Lógica de retry con backoff
│
├── signals/
│   ├── strategy_validator.py   # validate_strategy_dict / validate_strategy_dict_strict
│   └── semantic_validator.py   # validate_strategy_semantics — R01-R08 standalone
│
└── api/
    └── generator_routes.py     # Endpoints LLM + modelos Pydantic

frontend/src/
├── hooks/
│   └── useGenerator.js         # store Zustand — estado LLM + acciones
│
└── components/generator/
    ├── ConfigPanel.jsx          # tab 'llm' + LLMConfigSection
    ├── LLMResultsPanel.jsx      # orquestador con polling cada 4s
    ├── LLMSummaryBar.jsx        # chips de stats del run (passed, failed, best_fitness, cost)
    ├── LLMIterationsTable.jsx   # tabla de iteraciones con expansión inline
    ├── LLMTopPanel.jsx          # top-N cards de estrategias aprobadas
    ├── LLMOutcomeBadge.jsx      # badge de outcome con color semántico
    └── LLMReasoningPanel.jsx    # tabs: Reasoning / YAML / Metricas / Fallos

scripts/
└── llm_generator.py            # CLI stateless para runs LLM
```

---

## Modelos de Datos

### `LLMRunConfig` (`backend/generator/models.py`)

Configuración persistida de un run LLM. Compatible con CLI y web UI.

```python
@dataclass
class LLMRunConfig:
    run_id: str                         # "llm_{uuid4}"
    run_type: str = "llm"
    source: str = "cli"                 # "cli" | "web"
    direction: str = "BOTH"             # "LONG" | "SHORT" | "BOTH"
    trigger_timeframes: list[str]       # ["5m", "15m", "1h"]
    context_timeframes: list[str]       # ["4h", "1D"]
    backtest_mode: str = "fast"         # "fast" | "precise" | "full"
    date_from: str                      # "YYYY-MM-DD"
    date_to: str                        # "YYYY-MM-DD"
    max_iterations: int = 25
    initial_capital: float = 1000.0
    leverage: int = 1
    sizing_mode: str = "fixed_usd"      # "fixed_usd" | "pct_capital" | "convergence"
    sizing_params: dict                 # parámetros del sizing según mode
    exit_constraints: dict              # restricciones de salida (sl_range, tp1_range, etc.)
    fitness_targets: dict               # filtros de fitness (min_pf, max_dd, etc.)
    indicator_filters: dict             # módulos, families, exclude (aplicado: ver abajo)

`indicator_filters.exclude` es una lista de claves exactas o patrones `fnmatch` (por ejemplo `value_area_state_*`), comparados con la clave resuelta: `indicator` más `_<timeframe>` si existe; en notación con punto, se usa la base. Las claves excluidas salen del catálogo que ve el LLM. Si una estrategia generada usa alguna en condiciones requeridas, opcionales o de salida, se rechaza como `fail_validate` con capa `excluded_keys` y el motivo persistido. Si `exclude` no es una lista de patrones no vacíos, el run se rechaza. Hasta el 2026-11-30 el campo se aceptaba pero no se aplicaba. Las exclusiones escritas en `strategy_brief` siguen siendo texto libre: no se validan.
    catalog_snapshot: dict              # snapshot de indicadores disponibles al crear el run
    archetype: str | None = None        # None → round-robin; nombre fijo → siempre ese arquetipo
    status: str = "in_progress"         # "in_progress" | "completed" | "failed" | "stopped"
    best_fitness: float = 0.0
    passed_count: int = 0
    failed_count: int = 0
```

### `DesignerConfig` (`backend/generator/llm_designer/models.py`)

Parámetros del loop autónomo. **Independiente** de `LLMRunConfig`.

```python
@dataclass
class DesignerConfig:
    # Proveedor LLM
    provider: str = "anthropic"         # "anthropic" | "opencode_zen"
    model: str | None = None            # None → usa default_model del proveedor
    temperature: float = 0.7
    max_tokens: int = 8192
    response_format: str = "yaml_strategy"

    # Criterios de parada
    target_passed: int = 1              # N estrategias aprobadas → para el loop
    max_budget_usd: float = 1.0         # Presupuesto máximo
    max_failures: int = 5               # Fallos CONSECUTIVOS antes de parar
    patience: int = 10                  # Iteraciones improductivas consecutivas (ver regla de paciencia)

    # Comportamiento
    dry_run: bool = False               # Si True, genera YAMLs pero NO corre backtest
    context_window_budget: float = 0.85 # Fracción del context window usable
    max_context_turns: int = 6          # Máximo de turnos en historial trimado

    # Compactación de historial (reduce tokens de contexto sin perder señal)
    compact_history: bool = True        # Si True, compacta mensajes ASSISTANT antiguos
    compact_keep_last_turns: int = 2    # Turnos ASSISTANT recientes que NO se compactan
    compact_assistant_max_chars: int = 200  # Máximo de chars por mensaje compactado

    # Reparación semántica
    semantic_repair_attempts: int = 1   # Reintentos LLM para corregir R01-R08/RA01 (0=sin reintentos)
                                        # Default 1: bajo costo, un intento antes de rechazar.
                                        # 2: comportamiento original (mayor autocorrección, ~2x costo).
```

### `IterationOutcome` (enum)

| Valor | Descripción |
|-------|-------------|
| `pass` | Fitness aprobado |
| `fail_fitness` | Backtest OK pero no pasó filtros |
| `fail_backtest` | Backtest falló (datos, replay error) |
| `fail_parse` | YAML inválido o LLM error |
| `fail_validate` | YAML parseable pero estructura inválida |
| `fail_semantic` | YAML estructuralmente válido pero rechazado por validador semántico (R01-R08 / RA01) |
| `fail_provider` | Error del provider LLM (HTTP 5xx, timeout, conexión, rate limit) — no es falla del YAML ni del backtest |
| `skipped` | dry_run=True, no se ejecutó backtest |

> **`fail_provider` vs `fail_backtest`:** `fail_provider` significa que el provider LLM no respondió correctamente (red caída, servicio 500, rate limit). No hay YAML generado ni backtest ejecutado. `fail_backtest` significa que el LLM respondió OK y generó un YAML válido, pero el backtester falló al ejecutarlo.

### `StopReason` (enum)

| Valor | Descripción |
|-------|-------------|
| `target_reached` | Se alcanzaron N estrategias aprobadas |
| `max_iterations` | Se agotaron todas las iteraciones |
| `budget_exceeded` | Se superó el presupuesto USD |
| `max_failures` | Demasiados fallos consecutivos del LLM/YAML |
| `patience_reached` | N iteraciones consecutivas improductivas (sin mejorar `best_fitness` con fitness real, o sin candidata nueva aprobada cuando el fitness está suprimido/cero) |
| `stopped` | `stop()` llamado externamente |
| `provider_unavailable` | Provider LLM inaccesible N veces consecutivas (`_MAX_CONSECUTIVE_PROVIDER_ERRORS=3`) |
| `error` | Error fatal no recuperable |

---

## Transcripciones LLM

Cada llamada externa del diseñador, planner, reparación o crítico guarda una línea JSON comprimida en `logs/llm_transcripts/<run_id>.jsonl.gz`, fuera de la base de datos. `RTB_LLM_LOGS_ROOT` cambia la raíz de `logs`. La línea incluye mensajes variables, respuesta, fase, intento, modelo, tokens, costo, resultado y hashes de la solicitud y del system prompt; no duplica el system prompt ni el bloque del catálogo. Cada campo de texto se limita a 64 KiB con un marcador de truncado. Se esperan aproximadamente 3–5 KB comprimidos por iteración, no es un límite garantizado.

Al iniciar una corrida se conservan todas las transcripciones de los últimos 90 días y las 200 más recientes, el conjunto mayor. La limpieza y la escritura son fail-soft y usan un thread. Lab permite abrir **Ver conversación** por iteración; la API ofrece `GET /api/generator/llm/runs/{run_id}/transcript?iteration=N`. Se guarda una línea por llamada externa a `generate`, no por cada reintento interno del proveedor.

No se almacenan automáticamente claves API ni headers. Los mensajes y respuestas pueden contener información sensible que el usuario o el modelo incluyan en su texto: proteger el directorio de logs y no introducir secretos en los briefs.

## Endpoints REST

Prefijo: `/api/generator`

| Método | Ruta | Descripción |
|--------|------|-------------|
| `POST` | `/llm/runs` | Inicia un nuevo run LLM (lanza subprocess) |
| `POST` | `/llm/runs/{id}/stop` | Detiene el run en curso (señal vía DB, cooperativo) |
| `POST` | `/llm/runs/{id}/pause` | Pausa el run entre iteraciones (señal vía DB, cooperativo) |
| `POST` | `/llm/runs/{id}/resume` | Reanuda un run pausado (señal vía DB) |
| `GET` | `/llm/runs/active` | Run LLM actualmente en ejecución (rehydration frontend) |
| `GET` | `/llm/runs/{id}/status` | Estado + estadísticas del run |
| `GET` | `/llm/runs/{id}/iterations` | Lista todas las iteraciones |
| `GET` | `/llm/runs/{id}/top` | Top-N estrategias aprobadas |
| `GET` | `/llm/runs` | Lista runs LLM (historial) |
| `DELETE` | `/llm/runs/{id}` | Elimina un run |

### Control cooperativo de Stop y Pause (subprocess)

El run LLM corre en un subprocess separado (`backend/generator/worker.py`). Los controles DETENER y PAUSAR son **cooperativos**: no matan el proceso inmediatamente, sino que señalizan vía columnas en la DB y el worker las honra entre iteraciones.

#### Arquitectura del watcher

El worker arranca una tarea asyncio independiente (`_db_watcher`) que sondea la DB cada **5 segundos**:

```
DB (generator_runs)
  stop_requested = 1  →  watcher detecta  →  engine.request_stop()  →  iterator.stop()
                          (en ≤5s)             loop termina al final de la iteración
  pause_requested = 1 →  watcher detecta  →  engine.request_pause() →  iterator.pause()
                          (en ≤5s)             loop espera antes de la próxima iteración
  pause_requested = 0 →  watcher detecta  →  engine.request_resume() → iterator.resume()
                          (en ≤5s)             loop reanuda
```

**Ventaja respecto al diseño anterior**: el sondeo es independiente de los callbacks de progreso. Funciona aunque la iteración actual tarde varios minutos (llamada LLM lenta, backtest largo). En el diseño anterior el check solo ocurría si se emitía un evento de progreso.

#### Latencia esperada

| Acción | Latencia máxima |
|--------|-----------------|
| DETENER | Tiempo del watcher (~5s) + tiempo de fin de iteración actual |
| PAUSAR | Tiempo del watcher (~5s) + tiempo de fin de iteración actual |
| REANUDAR | Tiempo del watcher (~5s) |

La iteración actual **nunca se interrumpe a mitad** — el loop termina o pausa solo al inicio de una nueva iteración. Esto previene YAML parciales o backtests corruptos.

#### Columnas DB

| Columna | Tabla | Tipo | Descripción |
|---------|-------|------|-------------|
| `stop_requested` | `generator_runs` | `INTEGER DEFAULT 0` | 1 = stop solicitado |
| `pause_requested` | `generator_runs` | `INTEGER DEFAULT 0` | 1 = pause activo, 0 = correr |

`pause_requested` se agregó en la migración **v8** del schema (`GeneratorStorage._migrate_to_v8`).

### `POST /api/generator/llm/runs` — Body

```json
{
  "run": {
    "direction": "BOTH",
    "trigger_timeframes": ["5m", "15m"],
    "context_timeframes": ["4h", "1D"],
    "backtest_mode": "fast",
    "date_from": "2026-01-01",
    "date_to": "2026-03-10",
    "max_iterations": 25,
    "initial_capital": 1000.0,
    "leverage": 1,
    "sizing_mode": "fixed_usd",
    "sizing_params": {"fixed_usd": 100},
    "exit_constraints": {
      "sl_range": [0.3, 1.5],
      "tp1_range": [2.0, 3.5],
      "tp2_range": [3.0, 5.0],
      "tp1_close_range": [100, 100],
      "max_hold_range": [7200, 28800],
      "trailing_types": ["breakeven"],
      "context_invalidation": "deny",
      "exit_on_exhaustion": "deny"
    },
    "fitness_targets": {
      "min_pf": 1.0,
      "max_dd": 25.0,
      "min_trades": 10,
      "min_win_rate": 40.0,
      "max_consec_loss": 15,
      "min_avg_pnl": 0.2,
      "max_stagnation": 50
    },
    "indicator_filters": {
      "modules": ["orderflow", "general"],
      "exclude": ["value_area_state_*", "oi_percentile_*"]
    },
    "archetype": null
  },
  "designer": {
    "provider": "anthropic",
    "model": null,
    "temperature": 0.7,
    "max_tokens": 8192,
    "target_passed": 3,
    "max_budget_usd": 2.0,
    "max_failures": 5,
    "patience": 10,
    "dry_run": false
  }
}
```

### `GET /api/generator/llm/runs/active` — Response

Fuente de verdad para rehydration del frontend tras F5 o cambio de tab:

```json
{ "active": true, "run_id": "llm_abc123", "status": "in_progress" }
```

Retorna `active: false` si no hay subprocess vivo o si el run no es `run_type="llm"`.

### `GET /api/generator/llm/runs/{id}/status` — Response

```json
{
  "run_id": "llm_abc123",
  "status": "in_progress",
  "total_iterations": 7,
  "passed_count": 1,
  "failed_count": 6,
  "best_fitness": 0.73,
  "best_strategy_name": "momentum_long_iter4",
  "total_cost_usd": 0.0842,
  "elapsed_seconds": 145.3,
  "stop_reason": null
}
```

### Progreso vía WebSocket

Mientras el run está en curso, el backend emite mensajes WS con `type: "llm_activity"`:

```json
{
  "type": "llm_activity",
  "run_id": "llm_abc123",
  "iteration": 5,
  "step": "validating",
  "outcome": "fail_semantic",
  "fitness_score": null,
  "passed_count": 1,
  "failed_count": 4,
  "best_fitness": 0.73,
  "cost_usd": 0.0842,
  "strategy_name": "absorb_fade_v2",
  "status": "in_progress"
}
```

Pasos emitidos: `prompting` | `parsing` | `validating` | `semantic_retry` | `backtesting` |
`evaluating_fitness` | `saving`.

---

## Módulo LLM (`backend/llm/`)

Capa domain-agnostic. No sabe nada de trading.

### Contratos base (`base.py`)

```python
class LLMProvider(ABC):
    @property
    def provider_name(self) -> str: ...    # "anthropic" | "opencode_zen"
    @property
    def default_model(self) -> str: ...
    async def generate(self, request: LLMRequest) -> LLMResponse: ...
    def count_tokens(self, text: str, model: str | None = None) -> int: ...
    def estimate_cost(self, prompt_tokens: int, completion_tokens: int, model: str | None = None) -> float: ...
    def validate_model(self, model: str) -> bool: ...
    async def health_check(self) -> dict: ...
    def list_models(self) -> list[str]: ...
```

### Proveedores disponibles

| Provider | `provider_name` | Modelos disponibles |
|----------|-----------------|---------------------|
| `AnthropicProvider` | `"anthropic"` | claude-sonnet-5-5 (default del provider), claude-opus-5-5, claude-sonnet-5-6, claude-opus-5-6, claude-fable-5-2, claude-haiku-5-5 |
| `OpenCodeZenProvider` | `"opencode_zen"` | Modelos vigentes del servicio OpenCode Zen (ver `backend/llm/catalog.yaml`); incluye GPT, Claude (hasta 5.6), Gemini 3.6–3.8 y 4.x/Helium (endpoint `:generateContent`), OSS (DeepSeek, GLM, Qwen, Kimi, MiniMax, etc.), Grok y Muse. Sync 2026-12-28: precios/ventanas al día, gpt-6.3-astra, gpt-6.2-astra, gpt-6.2-sol, grok-4.5/4.6/4.7, muse-ember/wonder/spark, claude-opus-5-6, claude-sonnet-5-6 y ocho Gemini nuevos; retirados marcados `deprecated: true` conservando precio |
| `OpenAIProvider` | `"openai"` | API directa de OpenAI (Responses API), agregado el 2026-11-16 y sincronizado el 2026-12-28: gpt-6.1-sol (default del provider), gpt-6.2-sol, gpt-6-astra, gpt-6.1-terra, gpt-6-sol, gpt-6-luna, gpt-6.3-astra, gpt-6.2-astra (todos con `pricing_max` >272K) |

**Default de nuevos runs del LLM Generator:** OpenCode Zen / `deepseek-v4.1-flash` (web, API y CLI `auto-run` sin `--resume`). Decisión del owner del 2026-11-22: «tambien quisera retomar Antrophic (ya tenemos creditos API) (configura OPUS 5.5, Sonet 5.5, Haiku 5.5)». Sustituye la decisión del 2026-11-18 de no usar Anthropic en el Generador: el selector muestra `anthropic` y sus modelos activos, incluidos `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-opus-5-6`, `claude-sonnet-5-6` y `claude-haiku-5-5`, además de los Claude disponibles vía Zen.
Un proveedor elegido explícitamente conserva su propio modelo por defecto
si no se indica uno. Las configuraciones de runs anteriores no se reescriben; recargá la
web o aplicá los defaults para un nuevo run. Los
modelos de OpenAI se pueden usar por dos caminos: por OpenCode Zen (`OPENCODE_ZEN_API_KEY`)
o directo con `provider: "openai"` (`OPENAI_API_KEY`, `backend/llm/openai_provider.py`).
Los defaults de cada provider en `catalog.yaml` también los comparte el AI Analysis
Engine.

**Tamaño fijo por defecto: 250 USD (2026-11-16).** Antes era 100. El Replay Nautilus
redondea la cantidad hacia abajo al paso del instrumento (0,001 BTC) y exige el mínimo de
Binance (100 USDT + 0,1 %); el Cribado no redondea (decisión de diseño del carril compat).
Con 100 USD a leverage 1 el Cribado contaba trades y el Replay rechazaba **todas** las
entradas (`notional 78.67 USDT < required 100.10 USDT`, run `naut_1794845271_e1652e`).
Además `LLMRunConfig.validate()` rechaza al lanzar (y lo muestra el preflight en
`launch.config_errors`) un `fixed_usd` cuyo monto × leverage quede por debajo de
100,10 USDT. **Límite conocido:** entre 100,10 USDT y "100,10 + un paso (0,001 × precio)"
el resultado depende del precio y no se valida al lanzar; ahí el Cribado todavía puede
contar trades que el Replay rechaza. Con 250 USD hay margen hasta BTC ≈ 150.000.

**Provider `openai` (directo):** llama a `POST https://api.openai.com/v1/responses`.
`max_tokens` se envía como `max_output_tokens`, que **incluye los tokens de razonamiento**:
Las respuestas `incomplete` (incluso con texto parcial), `refusal` o sin texto se
registran como `fail_provider`, no como errores de parseo de YAML. El uso facturado
se registra antes de validar el texto y se conserva en la iteración y el presupuesto
del run; el límite de gasto se comprueba entre solicitudes, no garantiza un techo exacto.
`stop_sequences` no vacías se rechazan antes del HTTP. La temperatura no soportada
se omite con un aviso explícito en el log (incluido el override manual). Un `429` con `insufficient_quota` (cuenta sin saldo) se reporta como error
del proveedor no reintentable, distinto del rate limit. Estado: cubierto por tests con HTTP
simulado; **aún no llamado en vivo** desde esta app.

- Los modelos agregados el 2026-11-12 salen de las tablas oficiales de modelos y precios
  (Zen y Anthropic) leídas ese día; **no se llamaron en vivo desde esta app**. En Zen se
  registran con `supports_temperature: false` (los modelos nuevos rechazan `temperature`
  con 400; omitirlo siempre es válido). Probarlos con `scripts/test_llm_providers.py`.
- La documentación de Zen publica hoy los endpoints bajo
  `https://opencode.ai/inference/...`; el catálogo sigue usando
  `https://opencode.ai/zen/v1`. No se cambió porque no se pudo probar y lo comparte el AI
  Analysis Engine; si Zen retira la URL anterior hay que actualizar `base_url`.
- NaN Builders (nan.builders) no se agregó: su URL base y esquema de autenticación no son
  públicos.
- El control "Dry Run" se quitó de la web (estaba deshabilitado y el flujo milestone necesita
  candidatas cribadas). La opción `dry_run` del backend/CLI sigue igual.

Factory: `from backend.llm.factory import get_provider; provider = get_provider("anthropic")`

### Precios — `catalog.yaml`

Fuente de verdad para estimación de costos. Estructura: top-level `providers:` → `<nombre>:`
→ lista `models:`, con precio por modelo en `input_price_per_1m` / `output_price_per_1m`:

```yaml
providers:
  anthropic:
    display_name: "Anthropic"
    api_key_env: "ANTHROPIC_API_KEY"
    default_model: "claude-sonnet-5-5"
    models:
      - id: "claude-sonnet-5-5"
        family: "claude"
        context_window: 1000000
        input_price_per_1m: 2.00    # USD por 1M tokens de entrada
        output_price_per_1m: 10.00   # USD por 1M tokens de salida
      - id: "claude-sonnet-5-6"
        family: "claude"
        context_window: 1000000
        input_price_per_1m: 2.00
        output_price_per_1m: 10.00
      - id: "claude-opus-5-6"
        family: "claude"
        context_window: 1000000
        input_price_per_1m: 4.00
        output_price_per_1m: 20.00
      - id: "claude-haiku-5-5"
        family: "claude"
        context_window: 1000000
        input_price_per_1m: 0.10
        output_price_per_1m: 0.50
  opencode_zen:
    display_name: "OpenCode Zen"
    api_key_env: "OPENCODE_ZEN_API_KEY"
    default_model: "deepseek-v4.1-flash"
    models:
      - id: "..."
```

---

## CLI — `scripts/llm_generator.py`

La CLI conserva los comandos históricos y ofrece acceso al mismo API de la web. `submit` está retirado y siempre sale con código 2. En split la API Generator está en Lab (`http://127.0.0.1:8001`); el puerto 8000 corresponde a all-in-one. Ver [`OPERATIONS_RUNBOOK.md`](OPERATIONS_RUNBOOK.md).

### Subcomandos

```bash
# 1. Crear un run y recibir el prompt rico con catálogo + schema
python scripts/llm_generator.py start-run \
    --date-from 2026-01-01 --date-to 2026-03-10 \
    --backtest-mode precise \
    --modules orderflow,general \
    --direction LONG \
    --min-pf 1.2 --min-trades 20 --min-win-rate 42 \
    --max-dd 15

# Solo el run_id (para scripts):
RUN_ID=$(python scripts/llm_generator.py start-run ... --quiet)

# Validar configuración localmente; --api añade readiness HTTP
python scripts/llm_generator.py preflight --config generator_run.json --api http://127.0.0.1:8001
# Lanzar mediante el mismo endpoint que la web
python scripts/llm_generator.py launch --config generator_run.json --api http://127.0.0.1:8001
# Exportar bytes YAML y manifiesto verificado, fuera de data/
python scripts/llm_generator.py export --strategy-id 1 --api http://127.0.0.1:8001 --output exports

# 3. Consultar estado del run
python scripts/llm_generator.py status --run-id $RUN_ID

# 4. Ver resultados (estrategias aprobadas)
python scripts/llm_generator.py results --run-id $RUN_ID
```

**Comandos M8 (`preflight`, `launch`, `export`):** `preflight` y `launch` usan por defecto `--mode milestone`, el modelo y endpoint `/api/generator/llm/milestones` de la web. Para el flujo classic elegir `--mode classic` en ambos comandos: usa `/api/generator/llm/runs` y permite `generator_features`. Milestone rechaza ese campo y `planner_mode=separate`; exige screening productivo. `preflight` imprime `{"preflight_version":1,"ok":…,"errors":[{"field","message"}]}` con paridad de configuración solamente; con `--api` consulta además `/llm/preflight`, cuya readiness usa el modelo classic e informa `milestone_configured`; si la readiness responde `ready=false` (caché, proveedor) el reporte queda `ok=false` y el exit es 1, igual que la web bloquea. Exit: 0 ok, 1 configuración/readiness/rechazo HTTP de la API (se imprime el `detail` del servidor), 2 error de uso/archivo/red. Un `--config` con BOM UTF-8 (PowerShell) se acepta. `launch` rechaza (exit 1, imprime el reporte) si la configuración falla y si no hace POST al endpoint elegido e imprime el `run_id`; el servidor aplica los gates runtime, incluido el coordinator milestone. No existe un motor CLI paralelo. `export` baja los bytes exactos de `/strategies/{id}/yaml` y el manifest de `/research/export-manifest`, verifica que `sha256(yaml) == yaml_raw_sha256` y escribe `strategy_<id>.yaml` + `strategy_<id>.manifest.json` de forma atómica (temporales + link, sin pisar archivos; ante falla no deja nada). Solo exporta candidatas con `fresh_replay.approval=APPROVED` (si no, exit 1 sin escribir nada); si el binding no es `VERIFIED` exporta pero avisa por stderr (`WARNING: Replay approval is not bound to these YAML bytes`). Rechaza (exit 1) `--output` dentro de `data/`, `backend/`, `backend_nautilus/`, `frontend/`, `scripts/` del repo o de `NAUTILUS_CACHE_DIR` — incluidos alias de Windows (`\\?\`, `\\localhost\C$`) y junctions, comparando identidad de archivo —, una ruta que es archivo y archivos existentes; manifest 404 (flag `research_record_v1` OFF en el run) o 409 (binding inválido) → exit 1. Nunca importa ni ejecuta Campaigns: importar la estrategia sigue siendo una acción manual del owner. `submit` sigue retirado (exit 2). El flag `unified_cli_v1` del plan (§9.1) queda declarado, en `false` y sin efecto: los comandos M8 son aditivos y no cambian ningún comando previo (diferencial byte-idéntico), así que no hay comportamiento OFF que proteger; la web tampoco lo ofrece. Si un cambio futuro alterara un comando existente, ese cambio debe quedar detrás de este flag.

**Cobertura del CLI:** `start-run --data-dir <directorio>` (default `data`) usa la misma cobertura con warmup que la API para excluir familias OI y liquidaciones del catálogo impreso y guardado. `auto-run --resume` conserva las exclusiones del snapshot; si el snapshot anterior no tiene `excluded_families`, conserva el comportamiento previo sin exclusión por cobertura. La presencia de datos no certifica continuidad intradía ni el estado de construcción del cache.

**Reanudar un run classic (`auto-run --resume`):** retoma un run classic terminal (`completed`, `stopped`, `error`, `failed`, `interrupted`) con su configuración de designer persistida —proveedor, modelo, presupuesto, límites y features— por el mismo motor (`GeneratorEngine.run_llm`) que usa el worker de la API; los flags de designer de la línea de comando se ignoran. Requiere `exploration_progress_v1` persistido ON (sin checkpoints no hay reconstrucción). Rechaza con exit 1, sin llamar al proveedor ni modificar el run: milestone, runs con `request_id` (su procedencia sólo la verifica el worker), motor legacy (`use_nautilus=false`), runs activos o con worker asociado, iteraciones sin terminar y totales persistidos no finitos o negativos. Antes del claim se validan las filas y totales sin escribir. El claim `terminal → in_progress` es atómico y posee un nonce y lease OS exclusivo reconocido por la recuperación de workers; otro resume y `resolve-interrupted` contra el lease vivo se rechazan. Una falla antes del loop restaura el estado terminal y sus timestamps originales; si el loop arrancó pero no finalizó, queda `interrupted`. Al finalizar se libera solo la identidad propia. Si el CLI muere abruptamente, verificar procesos y logs antes de usar `POST /api/generator/llm/runs/{id}/resolve-interrupted`; luego la reconciliación clásica limpia el lease terminal verificado (por ejemplo, al pasar por la admisión de un nuevo run). Una iteración que quedó a medias (por ejemplo `backtesting` tras un crash durante el Cribado) impide reanudar salvo que el operador agregue `--discard-unfinished`: antes del claim valida outcomes y totales como si ya fueran terminales; outcomes desconocidos o NULL se rechazan. Si hay filas huérfanas requiere `--unrecorded-cost USD`: cota finita positiva por iteración provista por el operador (por ejemplo desde el dashboard del proveedor). Se imputa el máximo entre esa cota y el máximo histórico registrado, si existe. `--unrecorded-cost` sin `--discard-unfinished` se rechaza. Con el run en propiedad, las filas planificadas pasan a `fail_backtest`/`interrupted`, con el costo imputado y su fuente marcados en `rejection_details` y contado en el presupuesto; cuentan como fallo sin evidencia de exploración. El operador debe asegurar que la cota cubra el gasto real; el programa no puede verificarlo. Si el loop no arranca, restaura filas y snapshot del run; si arranca, el descarte persiste. `--discard-unfinished` sin `--resume` sale con exit 1. También rechaza runs con `backtest_mode='full'` (retirado). Al terminar registra su propio `stop_reason` y el estado `completed`/`stopped`, como el worker. El claim limpia `stop_requested`/`pause_requested` viejos (se restauran si el resume falla antes del loop) y un watcher sondea esos flags cada 5 s: los botones Stop/Pausa de la web controlan el resume del CLI igual que un run del worker (además de Ctrl+C). Con `exploration_progress_v1` ON, un Stop que llega durante una evaluación de Cribado cierra esa iteración como `skipped` (capa `stopped`) con su costo LLM conocido, sin generar una estrategia guardable ni consumir fallos/paciencia; el run termina `stopped` y se reanuda sin `--discard-unfinished`. OFF no cambia. Restaura paciencia de exploración, rachas de fallos y de errores del proveedor, costo, tokens y mejor fitness. Detalle: `docs/generator_evals/RESUME_AND_CRITIC_BINDING.md`. Sin `--resume`, `auto-run` no cambia.

### Exit codes

| Código | Significado |
|--------|-------------|
| `0` | OK |
| `1` | `start-run`/`status`/`results`/`auto-run`: error (argumento inválido, DB fallida, run inexistente). `preflight`/`launch`/`export`: configuración, readiness, rechazo HTTP de la API o exportación rechazada |
| `2` | `submit` retirado; errores de uso de argparse; `auto-run` completado sin PASS; `preflight`/`launch`/`export`: error de archivo, red o respuesta inválida |

---

## Frontend — Componentes

### Documento de operación diaria

Para entender y operar el Generator LLM completo, leer este archivo primero:

```txt
docs/LLM_GENERATOR.md
```

Documentos complementarios históricos — útiles para auditoría, NO para operación diaria:

```txt
docs/archive/LLM_GENERATOR_V2_SEMANTIC.md
docs/archive/LLM_GENERATOR_REPAIR_PLAN.md
```

El frontend expone el modo LLM en `GeneratorPage`, tab **LLM**. Antes de lanzar un run desde UI,
usar el botón **APLICAR DEFAULTS** si se sospecha que el navegador conserva estado viejo.

Defaults actuales recomendados para runs cortos de validación:

| Campo | Default |
|-------|---------|
| `max_iterations` | `5` |
| `initial_capital` | `1000` |
| `leverage` | `1` |
| `sizing_mode` | `fixed_usd` |
| `fixed_usd_amount` | `100` |
| `sl_range` | `[1.0, 1.5]` |
| `tp1_range` | `[1.5, 3.0]` |
| `tp2_range` | `[2.5, 5.0]` |
| `trailing_types` | `[breakeven, structure]` |
| `max_hold_range` | `[7200, 43200]` |
| `tp1_close_range` | `[50, 100]` |
| `context_invalidation` | `deny` |
| `exit_on_exhaustion` | `deny` |

La web envía explícitamente estos defaults de salida. Las solicitudes API/CLI que
omiten `exit_constraints` conservan los defaults anteriores: SL `[0.3, 1.5]`, TP1
`[2.0, 3.5]`, TP2 `[3.0, 5.0]`, trailing `breakeven`, hold `[7200, 28800]` y
cierre TP1 `[100, 100]`. Los valores explícitos y las restricciones guardadas no se
reemplazan; así se conserva la identidad de admisión de solicitudes anteriores.

El prompt v2 resume hasta las últimas ocho iteraciones con salidas reconocibles:
stop porcentual, TP1 en R, cierre parcial, trailing y hold en segundos; muestra
los valores reales, no intervalos que puedan exceder las restricciones. Pide variar respecto de las últimas dos iteraciones,
siempre dentro de `exit_constraints`; si la anterior pasó los filtros de actividad y
prefiltro financiero de Cribado en la ventana de diseño, permite refinar esa salida.
No usa resultados de Replay fresco ni del holdout. Si las últimas tres salidas tienen
el mismo estilo, agrega un aviso al feedback, sin rechazar la estrategia. Iteraciones
sin YAML de salida reconocible no se inventan ni se comparan.

### `useGenerator.js` (store Zustand)

Acciones para el modo LLM:

| Acción | Descripción |
|--------|-------------|
| `setLLMConfig(partial)` | Actualiza configuración LLM local |
| `loadLLMProviders()` | GET /api/generator/llm/providers |
| `loadLLMModels(provider)` | GET /api/generator/llm/models?provider=... |
| `startLLMRun()` | POST /api/generator/llm/runs |
| `stopLLMRun(runId)` | POST /api/generator/llm/runs/{id}/stop |
| `loadLLMHistory()` | GET /api/generator/llm/runs |
| `loadLLMIterations(runId)` | GET /api/generator/llm/runs/{id}/iterations |
| `loadLLMTop(runId)` | GET /api/generator/llm/runs/{id}/top |
| `selectLLMRun(run)` | Carga un run LLM del historial |

**`runType` detection** — determinado por prefijo del `run_id`:
- `llm_*` → `'llm'`
- `gen_manual_*` → `'manual'`
- `gen_*` → `'auto'`

### `LLMResultsPanel`

Orquestador con polling activo. Cada 4 segundos (solo cuando `status === 'generating'` o `'backtesting'`):

```
LLMResultsPanel
├── LLMSummaryBar    → chips: Iteraciones, Aprobadas, Rechazadas, Mejor Fitness, Costo USD
├── LLMIterationsTable → filas expandibles con LLMReasoningPanel inline
│   └── LLMOutcomeBadge  → badge de outcome (pass/fail_*/skipped) con color semántico
└── LLMTopPanel      → cards de top-N estrategias aprobadas con métricas clave
```

### `LLMReasoningPanel`

4 tabs por iteración:

| Tab | Contenido |
|-----|-----------|
| **Reasoning** | Razonamiento del LLM (texto libre, del bloque `<thinking>` si existe) |
| **YAML** | YAML generado formateado con syntax highlighting |
| **Metricas** | Tabla de métricas del backtest (PF, DD, WR, trades, Sharpe, etc.) |
| **Fallos** | Lista de filtros de fitness o reglas semánticas que fallaron |

---

## Fitness Targets — Referencia de claves

Los `fitness_targets` en `LLMRunConfig.fitness_targets` se mapean a `FitnessFilters`:

| Clave en dict | Campo `FitnessFilters` | Default |
|---------------|------------------------|---------|
| `min_pf` | `min_profit_factor` | 1.0 |
| `max_dd` | `max_drawdown_pct` | 15.0 |
| `min_trades` | `min_trades` | 10 |
| `min_win_rate` | `min_win_rate` | 40.0 |
| `max_consec_loss` | `max_consecutive_losses` | 15 |
| `min_avg_pnl` | `min_avg_trade_pnl` | 0.0 |
| `max_stagnation` | `max_stagnation_pct` | 30.0 |
| `min_payout` | `min_payout_ratio` | 0.0 |

`min_payout` es el ratio mínimo de payout (payout = PnL ganadores / PnL perdedores). Default 0.0 significa que no se filtra.
Ejemplo: `min_payout: 1.5` exige que las estrategias ganen al menos 1.5× lo que pierden en valor absoluto.

---

## Gate de actividad y prefiltro financiero del Cribado

El prompt v2 comunica el mínimo de actividad de la ventana y resume los rechazos
anteriores del run para orientar la próxima tesis. Estas adiciones son contenido de
los mensajes de usuario: no modifican la identidad ni el hash del system prompt.
Esto apunta a rechazos por
actividad o validación (49 de 146 iteraciones auditadas, aproximadamente un tercio).
Los 97 casos con suficientes trades y PF<1 reflejan falta de edge en el Cribado
aproximado: ni el prompt ni una validación previa corrigen esa falta de edge.

Una estrategia que sobrevive al Cribado es una **candidata**, nunca una aprobada: la
aprobación sale del Replay Nautilus. Para ser candidata tiene que ser elegible
(YAML válido, indicadores soportados, evaluación limpia, cobertura de cache) **y**
pasar el gate de actividad y el prefiltro financiero. El gate de actividad solo lee
datos no financieros —cantidad de señales de entrada, sus timestamps y la ventana
del run—. El prefiltro financiero (abajo) usa métricas aproximadas del Cribado
únicamente para descartar; nunca aprueba ni ordena.

**Excepción para YAML maker:** Cribado ignora la ejecución (evalúa como MARKET
con TP normal) y conserva el YAML original para el Replay Nautilus fresco.
La evidencia guarda `execution_ignored: "maker"`, `approximate: true` y la nota
sobre el Replay bajo `fitness_json.screening_evidence`. Se aplica el gate de
actividad cuando está habilitado, pero no el prefiltro financiero: Cribado no
publica fills, curva de equity, PnL ni WR para maker. Las métricas financieras
requieren Replay Nautilus fresco con la ejecución maker original.

### Gate de actividad (relativo a la ventana)

Con `window_days` = días calendario inclusivos de `[date_from, date_to]`:

| Regla | Fórmula | Default | 10 días | 300 días |
|-------|---------|---------|---------|----------|
| `min_trades` | `max(min_trades_floor, ceil(min_trades_per_day × window_days))` | piso 5, 0,15/día | 5 | 45 |
| `max_trades` | `floor(max_trades_per_day × window_days)` | 30/día | 300 | 9.000 |
| `active_buckets` | la ventana se parte en `min(10, window_days)` tramos iguales; debe haber entradas en `ceil(min_active_bucket_pct × tramos)` | 30% | 3 de 10 | 3 de 10 |

- **El `min_trades` del operador manda.** Si el run trae `min_trades > 0` (campo de
  fitness de AUTO, `fitness_targets.min_trades` en LLM), ese número reemplaza al
  mínimo relativo. `0` significa "auto" (relativo a la ventana).
- **Quién lo usa:** AUTO y LLM (incluido milestone) envían
  `screening_gates: {enabled: true, min_trades: N}` en el `config_json` del worker.
  MANUAL no lo envía y conserva su comportamiento permisivo.
- **Rechazo auditable:** el motivo queda en `filter_failures` con el formato
  `screening_activity_<regla>(observed=…,required=…,window_days=…)` y el veredicto
  completo en `fitness_json.screening_evidence.activity_gate`. El siguiente prompt
  del LLM recibe ese motivo.
- **Falla cerrado:** si el gate no se puede evaluar (por ejemplo fechas inválidas),
  la estrategia se rechaza con la regla `gate_unavailable`.

### Prefiltro financiero (aproximado; prefiltra, nunca aprueba)

Decisión del owner (2026-11-12): los filtros financieros que el operador configura
(PF, drawdown, WR, pérdidas consecutivas, PnL medio, estancamiento, payout) **sí
descartan** en el Cribado, tal como los puso, para decidir qué candidatas se ganan
un Replay Nautilus completo.

Para experimentos únicamente, el owner eligió un piso PF separado y optativo
`screening_gates.prefilter_min_pf` (mayor que 0 y hasta 1); si se omite, el
comportamiento por defecto no cambia. Solo permite que casi-candidatas lleguen al
Replay: no aprueba ni ordena, y la aprobación sigue exigiendo el PF mínimo de
fitness en el Replay fresco. En la evidencia de
[`odd/tasks/screening-pf-floor.md`](../odd/tasks/screening-pf-floor.md), X3 pasó de
0,92 en Cribado a 1,00 en Replay y X5 de 0,76 a 0,92.

- **Es aproximado.** Las métricas del Cribado deciden exits al cierre de vela 5m.
  El error contra Replay no está medido: el prefiltro puede descartar estrategias
  que en Replay cumplirían, y dejar pasar otras que no.
- **No aprueba, no ordena, no promueve.** El orden de la lista corta sigue siendo no
  financiero (`rank_screening_candidates`). "Aprobada" solo sale de un fresh Replay
  Nautilus.
- **Opt-in por run:** `screening_gates.financial_prefilter: true` (AUTO y LLM lo
  envían; MANUAL no). Sin esa clave, los fallos financieros quedan como diagnóstico.
- **Auditable:** `fitness_json.screening_evidence.financial_prefilter` =
  `{verdict, approximate: true, failures}`; los fallos concretos y el marcador
  `screening_financial_prefilter(approximate)` quedan en `filter_failures`.
- **Umbrales efectivos (LLM).** Si un run LLM omite una clave de `fitness_targets`,
  el iterador aplica su default (PF 1,0 · DD 15% · trades 10 · WR 40% · pérdidas
  consecutivas 15 · PnL medio 0 · estancamiento 30% · payout 0). Estos defaults
  difieren de los del frontend (WR 0, estancamiento 100) y de AUTO. Para que no
  queden ocultos, `POST /api/generator/llm/preflight` devuelve
  `effective_fitness_targets`, cada run LLM nuevo lo persiste en su `config_json`,
  el panel "Requisitos de lanzamiento LLM" lo muestra antes de iniciar y el primer
  prompt del LLM lista esos mismos umbrales efectivos (no solo las claves enviadas).
  Un único resolvedor (`effective_llm_fitness_targets` en
  `backend/generator/fitness.py`) alimenta al iterador, al prompt, al preflight y a
  la persistencia. Los defaults no cambiaron.
- **Qué le decimos al LLM.** El feedback de iteración nunca dice "aprobada": una
  candidata que pasa se reporta como *elegible en el prefiltro Cribado (métricas
  aproximadas)*, y aclara que solo un fresh Replay Nautilus confirma PnL. Una que
  falla se reporta como *descartada por el prefiltro financiero aproximado*. Las
  métricas y el fitness score del prompt se etiquetan como aproximados del Cribado.
- **Separación temporal de nuevos milestones:** los últimos 7 días inclusivos del rango solicitado se reservan para Replay; el diseño y Cribado terminan el día anterior y deben conservar al menos 14 días. `POST /api/generator/llm/preflight` comprueba la cobertura y actividad del diseño y devuelve `design_window` y `holdout_window`; un rango demasiado corto produce un error de configuración y no queda listo. Para classic, el frontend, el preflight CLI con `--mode classic` y los brazos classic del A/B usan `?lane=classic` (sin separación ni requisito OI de holdout); milestone usa el preflight por defecto. El status del run expone ambas ventanas solo cuando están persistidas. El request y su identidad siguen vinculados al rango solicitado; la configuración persistida del worker contiene la ventana de diseño y ambas ventanas derivadas. El prompt recibe únicamente la ventana de diseño. Runs almacenados sin `holdout_window` conservan el selector histórico de 7 días que termina en la última señal de Cribado; no se reinterpretan. El carril classic no cambia: queda pendiente decidir si su aprobación Replay también debe exigir holdout.
- **Cobertura OI del holdout:** el preflight y la admisión de milestones exigen un archivo diario OI para los 14 días de precalentamiento y los 7 días reservados, en la misma raíz de datos que Replay; informan las fechas faltantes antes de lanzar. Este requisito se mantiene cuando la familia OI se excluye por cobertura o por el operador; los requisitos de aggTrades y klines no cambian. Antes de reintentar, elegí un holdout con cobertura o restaurá los días faltantes desde un archivo existente y confiable. El endpoint `openInterestHist` de Binance solo ofrece aproximadamente los últimos 30 días; el OI anterior generalmente no se puede descargar. El chequeo solo verifica presencia de archivos, no contenido ni calidad, y no garantiza `VALIDATED`. La ausencia de liquidaciones por sí sola no bloquea esta admisión; classic no cambia.
- **Proyección de Replay:** para recibos vinculados, el status comprueba la identidad disponible del run y candidata, el YAML canónico y los digests del binding y del recibo que cubre las métricas. Si no coinciden, o el YAML persistido está mal formado, oculta las métricas Replay de esa candidata sin bloquear las demás. Los recibos históricos sin binding conservan su compatibilidad. Un digest verifica consistencia, no autenticidad ni firma criptográfica; no sustituye los gates de aprobación.
- **Replay acotado del milestone:** `VALIDATED` exige un Replay fresco de 7 días
  (`BOUNDED_EXECUTABILITY_FIDELITY`) con fidelidad aprobada, PF ≥ `fitness_targets.min_pf`
  efectivo (default 1,0) y suficientes trades. El mínimo automático es el mismo de
  Cribado para 7 días: `max(min_trades_floor, ceil(min_trades_per_day × 7))`
  (defaults 5 y 0,15). Si `min_trades` efectivo es positivo, el mínimo es el máximo
  entre ese automático y `ceil(min_trades × 7 / días_inclusivos_de_Cribado)`; con 0
  se usa solo el automático. Ejemplo: 10 trades en 41 días → `max(piso automático,
  ceil(10 × 7 / 41)=2)` = 5 con defaults. Si no alcanza, se registra el motivo y se
  prueba el siguiente rank; si se agota la lista, termina sin candidata validada.
  Esto no sustituye la aprobación por filtros sobre Replay de ventana completa.

### Aprobación por Replay de ventana completa

"Aprobada" sale **únicamente** de un fresh Replay Nautilus de toda la ventana del run
(`cache_mode=none`, `nautilus_trade_fill`), donde los filtros del operador se aplican
de nuevo sobre números fieles.

- **Dónde:** `POST /api/generator/strategies/{id}/promote`. Después de sus gates
  existentes (run terminado, sin cache, `VALIDATED`, mismo YAML, misma ventana) evalúa
  los filtros del run dueño de la estrategia sobre `metrics.json` + `equity.json` del
  Replay (`backend/generator/replay_approval.py`).
- **Filtros:** salen del run guardado, nunca del body: `fitness_targets` en runs LLM,
  claves top-level en AUTO/manual. Cada comparación es la misma decisión de
  `FitnessEvaluator._check_filters`.
- **Veredicto:** `fitness_json.replay_approval` y el campo `replay_approval` de la
  respuesta: `{verdict: APPROVED|REJECTED, source: "fresh_replay", nautilus_run_id,
  date_from, date_to, checks: [{filter, observed, required, comparison, passed}]}`.
  El primer check es siempre `has_trades` (un Replay sin trades nunca se aprueba).
- **Falla cerrado:** sin filtros guardados en el run, sin evidencia del Replay o con
  una métrica faltante/NaN responde `422 REPLAY_APPROVAL_UNAVAILABLE` y no registra
  nada (tampoco el linaje).
- **Guardar:** `POST /strategies/{id}/save` bloquea con `422 REPLAY_APPROVAL_REJECTED`
  (lista `failed_filters`) si el veredicto es `REJECTED`. Las filas sin
  `replay_approval` (anteriores a este cambio) se comportan igual que antes.
- **Rechazadas antes de Cribado:** una fila de una iteración LLM cuyo resultado fue
  `fail_parse`, `fail_validate`, `fail_provider` o `skipped` nunca llegó a Cribado ni a
  Replay; `POST /strategies/{id}/save` responde `422` ("La estrategia fue rechazada antes
  de Cribado y no puede guardarse en producción.") aunque la fila figure como `LEGACY`.
  Las filas AUTO/MANUAL y las LEGACY legítimas no cambian.
- **Qué no cambia:** `result_class=VALIDATED` sigue significando fidelidad del Replay,
  no aprobación por filtros; el gate de robustez 6C sigue aparte.
- **En la UI:** el detalle de una iteración LLM candidata muestra el bloque
  "Aprobación · Replay Nautilus de ventana completa" (`ReplayApprovalPanel.tsx`) con el
  botón "Validar con Replay completo", el progreso y la tabla filtro por filtro
  (valor del Replay, exigido, cumple/no cumple). La tabla de AUTO ("Validate fresh")
  usa el mismo flujo (`frontend/src/utils/freshReplayValidation.ts`) e informa el
  veredicto. El flujo espera hasta 24 h (antes cortaba a los ~6 minutos).
- **Limitaciones conocidas:** el Replay usa slippage y fees del run (taker y maker).
  Si faltan en el run, usa explícitamente 0,01%, 0,055% y 0,02%, respectivamente;
  el veredicto registra cuáles fueron defaults. La aprobación rechaza economics
  faltantes o distintos en el Replay. El seguimiento de un Replay asociado sobrevive a
  recargar la página y a reiniciar el backend (tracking persistido; ver
  `docs/GENERATOR_REPLAY_RECOVERY.md`); un Replay interrumpido por un reinicio no se
  relanza solo y exige confirmación explícita. Los candidatos de la lista corta del
  milestone usan la acción **Detalle** de la tabla.
- **Piso económico interno:** `backend/generator/screening_gates.py` también
  implementa un piso opcional (PF/DD con muestra mínima), apagado y sin cablear; el
  prefiltro de arriba usa los filtros del operador, no ese piso.

### Fidelidad integrada antes del Replay

Al pedir **Validar con Replay completo** (LLM) o **Validate fresh** (AUTO),
el Generator comprueba la evidencia de fidelidad con el Python Nautilus del equipo.
Si falta, venció o no pasó, ejecuta una actualización y muestra **Verificando fidelidad**.
Sólo después de un pase comprobado comienza el Replay; fallos o interrupciones
se muestran como error sin lanzar Replay ni registrar aprobación. No requiere
Programador de tareas de Windows ni cron. La tarea local `RTB-Flow-Fidelity-Gates`
se retiró; no forma parte de la instalación.

- **Requisitos en otra computadora:** instalar las dependencias de desarrollo/tests
  y Nautilus en `.venv-nautilus` (Windows o POSIX), o configurar `RTB_NAUTILUS_PYTHON`.
  También hacen falta los datos de mercado para el Replay. Clonar código no copia datos.
- **API:** `POST /api/generator/strategies/{id}/prepare-replay` inicia o comparte la
  preparación; `GET /api/generator/fidelity-gates` sólo consulta. Estados: `needed`,
  `running`, `ready`, `failed`, `interrupted`. El preflight anuncia `fidelity_refresh`;
  clientes contra backends anteriores conservan su comportamiento anterior.
- **Evidencia:** reutiliza los criterios nativos de vigencia y entorno. Corre la suite
  PR en un proceso independiente, con un lock del SO compartido entre solicitudes.
  La suite escribe un summary aislado y sólo reemplaza atómicamente el vigente si
  pasa; nunca borra el summary operativo para intentar un refresco. No cambia los
  gates de promoción, robustez ni ejecución real. La espera puede durar unos 30 minutos.
- **Diagnóstico:** junto al summary (por defecto `fidelity_gates_summary.json`) queda
  `fidelity_gates_summary.json.refresh/`, con `state.json`, `worker.log` y `gates.log`.
  Un fallo normal puede reintentarse pulsando validar; no hay bucle de reintentos.
  Si muere el worker, `interrupted` bloquea el relanzamiento automático: revisar los
  procesos y logs antes de recuperar. Una ejecución manual exitosa del runner canónico
  restaura evidencia válida. No borrar un lock para forzar otra suite.
- **Límite operativo:** el lock evita suites integradas duplicadas, no serializa
  runners CLI externos. No ejecutar gates manuales ni mantenimiento de datos/cache
  simultáneamente. Esta integración no programa trabajos ni abre órdenes de trading.

## Position Sizing — Inyección desde `LLMRunConfig`

El `StrategyIterator` SIEMPRE sobreescribe el `position_size` del YAML generado por el LLM con los
valores de `run_config.sizing_params`. El LLM no puede controlar el sizing — solo diseña las
condiciones de entrada/salida.

| `sizing_mode` | Resultado en YAML |
|---------------|-------------------|
| `fixed_usd` | `sizing_mode: fixed_usd` + `fixed_usd_amount: N` |
| `pct_capital` | `sizing_mode: convergence` + `base_pct: N` + `per_extra_optional: 0` + `max_pct: N` |
| `convergence` | `sizing_mode: convergence` + `base_pct: N` + `per_extra_optional: N` + `max_pct: N` |

---

## Consideraciones de Diseño

### El LLM no es un oráculo — es un explorador guiado

El loop no espera que el LLM genere estrategias perfectas desde la primera iteración. El pipeline v2
reduce el espacio de búsqueda con arquetipos y catálogo filtrado, pero la convergencia sigue siendo
probabilística. El feedback de backtest + validación semántica guía las iteraciones siguientes.

### Temperatura Adaptativa

Por defecto el iterator IGNORA `DesignerConfig.temperature` y usa `_compute_adaptive_temperature`
que escala con el estado del run (proporcional a `max_iterations`):

- **Fase de exploración** (primeras `20%` de iteraciones, mínimo 2): `0.7` — diversidad alta
- **Fase de estancamiento** (`iterations_without_improvement >= 15%` del run, mínimo 3): `0.8` — perturba
- **Post-pass** (ya hay un winner): `0.5` — explota cerca del óptimo
- **Default** (avanzado, no estancado, sin pass): `0.3` — explota arquetipo

Para respetar literalmente el valor de `temperature`, activar `temperature_override=True` (checkbox
"OVERRIDE TEMPERATURA MANUAL" en el frontend, OFF por defecto).

### Anti-stall META por familia funcional

El Generator incluye una protección anti-estancamiento **meta**, no una regla de mercado. Su objetivo
es evitar que el LLM queme iteraciones generando la misma hipótesis con nombres distintos.

Implementación principal:

- `StrategyIterator._update_family_stall_tracker()` registra la familia semántica del primer
  indicador de `required_conditions` cuando la iteración llegó a backtest.
- Si la misma familia aparece varias veces seguidas sin mejorar `best_fitness`, el iterator crea un
  `stall_signal`.
- `PromptBuilder._build_iterate_user_prompt()` inyecta un aviso fuerte:
  **"ESTANCAMIENTO DETECTADO — CAMBIÁ DE HIPÓTESIS"**.

Esto **NO** significa que la familia sea mala, ni la bloquea por haber fallado en un rango histórico.
La regla solo dice: "esta hipótesis funcional ya fue probada varias veces en este run sin mejora;
explorá otra familia, otro pivot de `required_conditions` o mové esa familia a `optional_conditions`".

#### Qué evita

- Repetir `required_conditions` funcionalmente equivalentes cambiando solo el nombre de estrategia.
- Insistir en una familia/pivot sin mejora real.
- Confundir refinamiento con exploración cuando el fitness no mejora.

#### Qué NO hace

- No prohíbe indicadores específicos.
- No memoriza que una familia "perdió" en un período.
- No ajusta thresholds para maximizar un rango temporal concreto.
- No convierte near-misses en ejemplos copiables.

Esta distinción es crítica para evitar sobreoptimización: el guardrail mejora la diversidad de
hipótesis, no el ajuste a un régimen de mercado específico.

### Memoria Nivel 1 — Resultados validados entre runs

El generador puede inyectar referencias a estrategias ya validadas en el system prompt para que el LLM
las use como ejemplos concretos del fenotipo de un winner.

- **Ruta en disco:** `data/generator_memory/winning_strategies.yaml`
- **Toggle frontend:** Selector "MODO DE MEMORIA" en `ConfigPanel.jsx` — 4 opciones (ver tabla abajo).
  Cuando el modo es `off`, el run arranca cold (no lee memoria).
- **Escritura:** SIEMPRE que una iteración resulte `passed=True`, se persiste en memoria
  (independiente del modo). Append-only, escritura atómica (tmp + rename).
- **Lectura:** Filtra por `direction` del run, **filtra por `archetype` activo** (entries legacy
  sin campo `archetype` se incluyen como fallback para no romper memorias antiguas), ordena por PF
  descendente, **dedupe por `(primary_trigger, pattern)`** preservando mayor PF (garantiza
  diversidad en los ejemplos inyectados — evita 5 winners casi idénticos), cap en `memory_top_n`
  (default 5; campo "REFERENCIAS MÁX" en el frontend). El cap mitiga *lost-in-the-middle*: los LLMs
  ignoran ejemplos después del #5–7.
- **Esquema:** ver `backend/generator/memory/writer.py::MemoryEntry`. Campos clave: `pattern`,
  `primary_trigger`, `geometry`, `validation` (PF, WR, total_trades, periodo, modo), `archetype`
  (capturado del PromptBuilder activo en la iteración ganadora).

### Memoria Nivel 2 — Near-misses + Lecciones agregadas

Extiende la memoria con dos componentes nuevos diseñados para promover **generalización**, no
curve fitting:

#### Near-misses (`data/generator_memory/near_misses.yaml`)

Iteraciones que fallaron fitness pero tienen señal útil (fitness_score > 0 o FAIL_FITNESS con
backtest corrido). Se guardan automáticamente durante el loop. **No incluyen `full_yaml`** para
evitar que el LLM copie una estrategia fallida. Solo contienen metadata de análisis:
`outcome`, `failures`, `rejection_layer`, `fitness_score`, `metrics` parciales, `geometry`,
`archetype`, `backtest_mode`.

No se guardan: PARSE_ERROR, VALIDATE_ERROR, SKIPPED, PROVIDER_ERROR (sin señal de mercado).

> **Nota:** Los archivos de near-misses son funcionales para lecciones agregadas (Nivel 2), pero
> **no son código fuente y no se versionan** (están en `.gitignore`). Son artefactos de runtime
> que crecen con cada run y pueden borrarse sin perder código.

#### MemoryAnalyzer (`backend/generator/memory/analyzer.py`)

Calcula lecciones agregadas a partir de winners + near-misses acumulados:

| Sección | Qué reporta |
|---------|-------------|
| `archetypes` | Arquetipos con más winners robustos y PF promedio |
| `families` | Familias de indicadores más frecuentes en winners |
| `triggers` | Triggers con más edge medido / triggers con más fallos |
| `exits` | Trailing enabled/disabled en winners, rango RR promedio |
| `near_miss_patterns` | Capas de rechazo y razones de fallo más repetidas |
| `fast_vs_precise` | Discrepancia de PF entre modos si hay suficiente evidencia |

**Guardrails anti-overfit:**
- `min_samples = 2` para reportar patrón positivo, `min_samples = 3` para patrón negativo.
- Evidencia etiquetada: BAJA (2–4) / MEDIA (2–4) / ALTA (5+).
- No se reportan thresholds exactos de indicadores.
- No se cruzan near-misses con winners para producir síntesis numéricas.
- Si hay datos insuficientes para comparar modos: dice "insuficiente_evidencia".

#### Selector de modo en UI (`ConfigPanel.jsx`)

El campo "MODO DE MEMORIA" reemplaza el checkbox anterior con un selector de 4 opciones:

| Opción | `memory_mode` | Qué inyecta al LLM |
|--------|--------------|---------------------|
| Sin memoria | `off` | Nada |
| Ganadoras | `winners` | Ejemplos de strategies validadas (Nivel 1) |
| Aprendizajes | `lessons` | Lecciones agregadas del MemoryAnalyzer |
| Ganadoras + aprendizajes | `both` | Lecciones + winners (máximo contexto) |

"REFERENCIAS MÁX" solo aparece cuando el modo incluye winners.

El valor de `memory_mode` se transmite end-to-end:
- `useGenerator.js` → `startLLMRun()` lo incluye en `run_config.memory_mode` del body.
- `LLMRunConfigBody` (Pydantic) lo recibe y valida (tipo `str`, default `"off"`).
- `_build_llm_run_config()` lo mapea a `LLMRunConfig.memory_mode`.
- El worker subprocess lo lee desde DB (`config_json`) y lo pasa al `StrategyIterator`.

**Compatibilidad backward:** runs con `use_memory=True` y sin `memory_mode` se tratan como
`winners`. Runs con `use_memory=False` y `memory_mode='off'` (default) no inyectan nada.

### Presupuesto

El límite por run aplica un corte previo sobre el costo contabilizado localmente: antes de cada intento del designer, planner, reparación y crítico, incluidos los reintentos, se reserva el costo estimado de la solicitud (entrada más `max_tokens`, con la tarifa máxima conocida del catálogo). Si la reserva cruzaría `max_budget_usd`, no se envía la llamada y el run termina con `budget_reservation_exhausted`. Un intento fallido sin uso reportado se contabiliza por su reserva. Los tokens de entrada son estimaciones, no una garantía de factura: diferencias de tokenización, uso o precios reales, tarifas superiores desconocidas y cargos externos al run quedan fuera; un cargo reportado mayor que la reserva puede superar el límite.

Con `claude-haiku-4-5`, el costo por iteración ronda `$0.005–$0.015` con catálogo filtrado (medición histórica de un modelo ya retirado y su precio de entonces).
Un run de 25 iteraciones cuesta aproximadamente `$0.12–$0.38`.

Históricamente, con `claude-sonnet-4-5` (retirado del catálogo), el costo subía ~10x: `$0.05–$0.15` por iteración. Reservar para
estrategias difíciles donde haiku no converge.

### dry_run

`dry_run=True` ejecuta el loop completo (llama al LLM, parsea, valida sintáctica y semánticamente)
pero NO corre backtest ni evalúa fitness. Útil para:
- Testear que el LLM genera YAMLs semánticamente válidos antes de gastar en backtests
- Depurar el system prompt sin incurrir en costo de compute
- Generar un lote de YAMLs candidatos para revisión manual

### Manejo de errores del proveedor LLM

El módulo `backend/llm/retry.py` implementa retry automático con backoff exponencial para errores
transitorios del proveedor. Estos errores **NO consumen el contador `max_failures`** del loop
(`DesignerConfig.max_failures`), ya que no son indicadores de calidad de la estrategia generada.

Errores con retry automático (transient):
- `LLMRateLimitError` — HTTP 429 (rate limit de la API)
- `LLMTimeoutError` — timeout de red o del proveedor
- `LLMConnectionError` — error de conexión (network)
- HTTP 5xx del proveedor (server error)

Errores **sin** retry (fatales o de configuración):
- `LLMConfigError` — API key no configurada o provider no soportado
- `LLMAPIError` 4xx / credenciales inválidas — errores contractuales o de autenticación
- Error de parsing de respuesta (no es error del proveedor)

Cuando un error transitorio agota los reintentos, la iteración se marca con
`transient_provider_error=True` y outcome técnico de provider, **sin incrementar**
`consecutive_failures`. El run continúa en la siguiente iteración.

### Fallback sin `IndicatorRegistry`

En el worker subprocess, el `IndicatorRegistry` no siempre está disponible en el momento de la
validación sintáctica (depende del orden de inicialización). El fallback es:
1. `validate_strategy_dict_strict` con registry (preferido)
2. `validate_strategy_dict_with_catalog` contra el catálogo semántico (fallback, sin registry)
3. `validate_strategy_dict` solo estructura (último recurso)

La validación semántica (R01-R08 + RA01) usa únicamente el catálogo semántico — no necesita el registry.

---

## Hallazgos de Auditoría / TODOs

### Resuelto: Enforcement de `context_invalidation`/`exit_on_exhaustion` en el prompt

**Estado:** implementado. `LLMRunConfig.exit_constraints` trae las claves `context_invalidation`
y `exit_on_exhaustion` con una política **tri-state**: `"allow"` / `"optional"` / `"deny"` (no
solo `allow`/`deny`). El contrato completo vive en
`backend/generator/llm_designer/exit_policy.py`:

- **`deny`** → `exit_config[key]` DEBE ser `false`. Un valor explícito truthy es un error de
  validación (el LLM lo corrige en la siguiente iteración); si la key está ausente, se coerciona
  determinísticamente a `false` (no quema una iteración por un campo que el usuario ya decidió).
- **`allow`** → espejo simétrico de `deny`: DEBE ser `true`. Explícito falsy → error; ausente →
  coerción a `true`. **NO** es "el LLM elige" — eso es lo que hace `optional`.
- **`optional`** → sin error, sin coerción. El YAML pasa tal cual; si el campo falta, aplica el
  default del `strategy_loader` (`context_invalidation=True`, la red de seguridad macro).
- **Key ausente en `exit_constraints`, o valor inválido** → cae a `FALLBACK_POLICY = "optional"`
  (fail-open, con `logger.warning`) — así un run programático/legacy que nunca configuró la key
  no ve rechazado un YAML válido por una política que nunca pidió.

**Dónde se enforcea:**
1. `PromptBuilder._format_exit_constraints()` → `format_exit_policy_prompt()` inyecta la
   instrucción textual al LLM (con warning explícito de que omitir `context_invalidation` bajo
   `deny` NO es aceptable, porque el loader la defaultea a `true`).
2. `StrategyIterator._enforce_exit_policy()` (`iterator.py`) → verifica/coerciona el YAML
   generado ANTES del backtest. Se llama **dos veces** en `_run_iteration`: una vez antes de la
   validación semántica (`stage="pre_semantic"`) y otra después (`stage="post_semantic"`), porque
   el retry semántico puede reemplazar el YAML por uno recién generado que nunca pasó por el
   primer chequeo.
3. `scripts/llm_generator.py::_validate_exit_constraints()` (CLI `submit` manual) → delega en
   `exit_policy.exit_policy_violations()`, la misma fuente de verdad que usa el iterator.

**Escape hatch:** un run que quiera dejar la decisión al criterio del LLM (el comportamiento
"allow" pre-tri-state) debe usar `"optional"` explícito para esa key — no hay otro flag.

**Nota de nomenclatura:** En YAML de estrategias, el campo es `context_invalidation` (sin prefijo
`exit_on_`). En `ExitConfig` (Python) es `exit_on_context_invalidation`. La conversión ocurre en
`backend/signals/strategy_loader.py:242` (y su espejo en
`backend_nautilus/signals/strategy_loader.py:416`) — eso es correcto y no debe cambiarse. Un bug
histórico del validador CLI (`_validate_exit_constraints`) leía el nombre Python
(`ec.get("exit_on_context_invalidation")`) sobre el YAML crudo y nunca disparaba — corregido
delegando en `exit_policy_violations()` (que opera sobre las keys reales del YAML).

---

## Validaciones de Contrato / Guardrails

Estas validaciones protegen el budget de tokens y evitan que configuraciones inválidas consuman
iteraciones. **No son optimización de régimen** — son contratos de formato/rango que si se violan
garantizan fallo total en todas las iteraciones del run.

### Rangos de salida del operador (antes del Cribado)

Los rangos `exit_constraints` del run (`sl_range` en %, `tp1_range`/`tp2_range` en RR,
`tp1_close_range` en %, `max_hold_range` en segundos, `trailing_types`) son **autoridad del
operador**, no una sugerencia para el LLM. `validate_generated_exit_bounds()`
(`backend/generator/llm_designer/exit_bounds.py`) revisa el YAML final, después de reintentos
y de la EXIT POLICY, y **antes** de deduplicar y del Cribado. Lo llama `iterator.py`, y cubre
tanto la vía YAML como el borrador tipado.

- **Rechaza, nunca recorta.** Un valor fuera de rango deja la iteración en `fail_validate`
  (capa `exit_bounds`) con códigos `EXIT_RANGE_SL`, `EXIT_RANGE_SL_UNIT`, `EXIT_RANGE_SL_MISSING`,
  `EXIT_RANGE_TP1`, `EXIT_RANGE_TP2`, `EXIT_RANGE_TP1_CLOSE`, `EXIT_RANGE_MAX_HOLD` y
  `EXIT_RANGE_TRAILING`. Cada uno indica el valor observado y el rango permitido, y el siguiente
  prompt los muestra. No se lanza ningún subprocess de Cribado.
- **Mismo valor que se ejecuta.** El SL y los TP se resuelven con la misma precedencia que el
  loader canónico de Nautilus: fallback por valor *truthy* desde `stop_loss`, `take_profit` y
  `take_profit_2` de nivel superior hacia `exit_config`. El loader no se modifica.
- **Unidades.** Solo los SL porcentuales (`fixed_pct`, `pct_from_entry`, `pct`, `percentage`) se
  comparan con `sl_range`. `atr_multiple`/`below_indicator` se rechazan con `EXIT_RANGE_SL_UNIT`
  cuando hay `sl_range`, porque la banda del operador está en %. Un SL ausente o `none` da
  `EXIT_RANGE_SL_MISSING`.
- **Sin banda, sin chequeo.** Si falta una clave del rango, no se valida ese campo. El trailing
  desactivado siempre pasa.
- **Aislamiento.** Cada run se juzga solo con sus propios rangos. No toca el motor, los fills, el
  caché ni el `code_hash`.

### Fallback de proveedor por créditos (OpenCode Zen → OpenAI)

Decisión del owner (2026-11-22): "si open code se quda sin creditos, pasas a OpenIA", con el
modelo `gpt-6.1-sol`.

- **Cuándo se dispara:** una request a `opencode_zen` falla por falta de créditos. Eso es un
  HTTP 402, o un 4xx no transitorio (incluido un 401) cuyo mensaje hable de
  agotamiento de saldo/créditos/cuota o pago requerido (`backend/generator/llm_designer/provider_fallback.py`).
  Un 401 de autenticación común, un 5xx, un timeout o un rate limit **no** lo disparan.
- **Qué hace:** si el designer tiene `provider_fallback: "openai"` (el default), el iterador pasa
  el resto del run a `openai` / `gpt-6.1-sol` y reintenta una sola vez la iteración que falló.
  Todas las llamadas siguientes (designer, planificador, reparación) usan el nuevo proveedor.
  Cambia una sola vez por run y lo registra con un WARNING.
- **Trazabilidad:** el `config_json` del run guarda `provider_fallback_event` con `from_provider`,
  `from_model`, `to_provider`, `to_model`, `iteration`, `phase` (`designer`, `planner` o `repair`),
  `reason` y `at`. La iteración de frontera puede mezclar proveedores: llamadas anteriores de esa
  iteración pueden haber usado Zen; la llamada reintentada y las siguientes usan OpenAI.
  El `cost_usd` suma el uso reportado por los proveedores que respondieron. No hay columna de
  proveedor por iteración porque sería un cambio de esquema.
- **Si no hay cambio posible**, el run se corta enseguida con `stop_reason=provider_unavailable` e
  iteración `fail_provider`, porque reintentar no sirve. Esto pasa cuando:
  - OpenAI no está configurado (sin `OPENAI_API_KEY`);
  - el fallback está en `none`;
  - el run ya alcanzó su presupuesto;
  - el proveedor sin créditos es otro (OpenAI `insufficient_quota`, Anthropic con saldo bajo).
  
  Los errores transitorios (5xx, timeouts) siguen como antes: no consumen `max_failures` y cortan
  tras 3 seguidos. Fuera de estos casos, el loop del iterador se comporta igual que antes del
  fallback. El preflight informa `provider_fallback: {mode, target, configured}`.
- **Desactivar:** `provider_fallback: "none"`. El harness A/B siempre lo envía así: si Zen se
  queda sin créditos, el experimento se frena en lugar de mezclar modelos
  (`docs/generator_evals/AB_PLAN.md`).

### Prompt de sistema v2 (opt-in, carril classic)

El flag `system_prompt_v2_v1` (checkbox "Prompt de sistema v2" del carril classic; milestone lo
rechaza igual que el resto de los flags V3) cambia `system_prompt.txt` por
`system_prompt_v2.txt`. El v2 es una copia del v1 con cortes quirúrgicos:

- Saca toda afirmación de rentabilidad sin recibo de Replay: "demostró edge real (PF 1.20)",
  la tabla de anti-patrones con PF, "triggers con edge medido", "PF 1.20, WR 50%, 60 trades" y
  "Replícá EXACTAMENTE".
- Saca los límites fijos que contradicen al operador: "rango válido 0.3–0.6", "NUNCA usar 50" y
  "tp1_rr mínimo 2.0".
- Muestra los costos del run (taker, maker, slippage y una estimación round-trip) y los rangos de
  salida del operador, cada uno en un bloque dinámico marcado. El breakeven se explica con una
  fórmula en lugar de una tabla fija.
- Conserva todas las reglas de naming, catálogo, formato YAML, R01-R08/RA01 y la guía de
  fire-rate.

Con el flag apagado, el prompt es byte a byte el de siempre: hay un test golden con su sha256.
Adoptarlo como default queda sujeto al A/B (`docs/generator_evals/AB_PLAN.md`,
`scripts/generator_ab.py`).

**Identidad del prompt por run.** En la primera iteración, cada run LLM guarda en su `config_json`
los campos `system_prompt_version` (`v1`/`v2`) y `system_prompt_sha256`, que es el sha256 del prompt
de sistema base ya renderizado. Los agregados del planificador y del borrador estructurado los
identifican los `generator_features` persistidos. Si un run reanudado trae otra identidad, se
conserva la original y se registra un warning. Si falla la persistencia, el run sigue igual.
`quality_report` y la comparación de runs usan esos campos; los runs históricos quedan como
`unknown`.

### Validación de rango de fechas

**Problema:** Un rango inverso (`date_from >= date_to`, e.g. `2026-10-01 → 2025-03-10`) causa
`FAIL_BACKTEST` en el 100% de las iteraciones. Cada iteración igual consume tokens LLM generando
el YAML antes de intentar el backtest.

**Capas de defensa (de externo a interno):**

| Capa | Archivo | Cuándo |
|------|---------|--------|
| Frontend | `frontend/src/hooks/useGenerator.js` — `startLLMRun`, `startRun`, `runManual` | Antes del `fetch POST` — error visual inmediato |
| API route | `backend/api/generator_routes.py` — `start_llm_run` → `run_config.validate()` | Antes de crear el run en DB — responde HTTP 400 |
| Worker iterator | `backend/generator/llm_designer/iterator.py` — inicio de `StrategyIterator.run()` | Antes del primer LLM call — aborta con `StopReason.ERROR` |
| Modelo dataclass | `backend/generator/models.py` — `LLMRunConfig.validate()` | Usado por la capa API |

El mensaje de error incluye siempre las fechas exactas para facilitar debugging.

### Guardrail de truncamiento LLM (`TRUNCATION_GUARD`)

**Problema:** Cuando `completion_tokens >= max_tokens` configurado, o `finish_reason` es `"length"`
o `"max_tokens"`, la respuesta fue cortada por el límite de tokens del proveedor. El YAML resultante
está incompleto → el parser siempre falla → la iteración es `FAIL_PARSE`.

**Implementación:** En `backend/generator/llm_designer/iterator.py`, justo después de capturar
`response.usage.completion_tokens`, se evalúa:

```python
_is_truncated = (
    (_max_tokens_cfg > 0 and _completion_toks >= _max_tokens_cfg)
    or _finish_reason_lower in ("length", "max_tokens")
)
```

Si se detecta truncamiento:
- Se emite `TRUNCATION_GUARD` en el log a nivel `WARNING`
- El resultado se marca `FAIL_PARSE` con mensaje explícito de truncamiento
- El feedback que recibe el LLM en la próxima iteración incluye la instrucción:
  *"Generar YAML más corto — sin razonamiento largo, sin comentarios, solo YAML."*
- **No rompe proveedores** que no exponen `finish_reason` (la condición `finish_reason_lower`
  simplemente no matchea, y la detección por tokens sigue activa)

**Acción recomendada si ocurre frecuentemente:**
- Reducir `max_tokens` no es la solución — empeora el truncamiento
- Aumentar `max_tokens` en `DesignerConfig` (default 8192)
- Usar un modelo con mayor ventana de contexto (ej: `claude-sonnet-5-5` vs haiku)
- El `PromptBuilder` ya instruye al LLM a emitir YAML compacto; el feedback de truncamiento
  refuerza esa instrucción en el próximo turno

---

## Apéndice — Referencia del catálogo semántico (`semantic_catalog.yaml`)

> Unificado desde el antiguo `docs/SEMANTIC_CATALOG.md` (archivado). Referencia línea-por-línea
> de la capa de metadata de trading que complementa al catálogo runtime (`IndicatorRegistry`).
> El runtime dice **qué puede correr**; el semántico dice **qué tiene sentido combinar**. Ver la
> sección "Dos catálogos" arriba para la distinción de alto nivel.

### Estructura de una entrada

```yaml
orderflow:
  - name: "delta_accum_24bars_5m"       # Nombre exacto del indicador runtime
    horizon: scalping                   # CERRADO: scalping|intraday|intraday_long|macro_context|macro
    family: orderflow_momentum          # CERRADO: ver lista completa abajo
    role_hint: either                   # CERRADO: trigger|filter|context|either
    data_type: float                    # float|bool|str|int|dict|list
    semantic_description: >
      Delta acumulado de las últimas N barras cerradas en 5m (ventana ~8h).
    typical_thresholds:                 # Opcional — valores orientativos para el LLM
      bullish: "> 0"
      strongly_bullish: "> 500"
    interpretation: >                   # Opcional
      Positivo creciente = acumulación sostenida. Negativo decreciente = distribución.
    incompatible_with: [cvd_5m]         # Opcional — indicadores que NO deben combinarse
    requires_context: [delta_ratio_5m]  # Opcional — indicadores que añaden contexto necesario
```

**Campos obligatorios:** `name`, `horizon`, `family`, `role_hint`, `data_type`, `semantic_description`.
**Campos opcionales:** `typical_thresholds`, `interpretation`, `incompatible_with`, `requires_context`.

### Horizonte (`horizon`) — valores cerrados

| Valor | Timeframes | Rol en el sistema |
|-------|-----------|-------------------|
| `scalping` | 5m, 15m | Señales de entry/exit de corta duración |
| `intraday` | 15m, 1h | Sesgo para el día operativo |
| `intraday_long` | 1h | Intradía con más contexto (día completo) |
| `macro_context` | 4h | Filtro de contexto semanal |
| `macro` | 1D | Contexto mensual — solo para AI Analysis Engine |

R03 exige que al menos una `required_condition` tenga `horizon` scalping o intraday; R07 avisa
cuando todos los required conocidos son macro/macro_context/intraday_long.

### Familias semánticas (`family`) — valores cerrados

| Familia | Módulo(s) | Indicadores representativos |
|---------|-----------|------------------------------|
| `orderflow_momentum` | orderflow | `delta_5m`, `delta_accum_24bars_5m`, `delta_ratio_5m`, `cvd_5m`, `cvd_change_5m` |
| `orderflow_reversal` | orderflow | `absorption_buy_detected_5m`, `absorption_sell_detected_5m`, `trapped_longs_active_5m`, `trapped_shorts_active_5m` |
| `orderflow_event` | orderflow | `oi_longs_exiting_5m`, `oi_shorts_entering_5m`, `sweep_buy_detected_5m`, `imbalance_buy_5m` |
| `volume_regime` | general | `volume_5m_regime`, `volume_5m_unusual`, `volume_5m_increasing`, `volume_5m_percentile` |
| `trade_activity` | general | `trades_5m_regime`, `trades_5m_vol_divergence`, `trades_5m_unusual` |
| `vwap_position` | general | `price_above_vwap_session`, `price_above_vwap_daily`, `vwap_distance_pct` |
| `price_level` | general | `price_high_daily_breakout`, `price_low_weekly_tap`, `price_prev_high_daily`, `price_high_weekly_breakout_false` |
| `volume_profile` | general | `vpoc`, `vah`, `val`, `price_above_vpoc`, `poc_distance_pct` |
| `positioning` | general | `net_ls_ratio`, `net_trend_1h`, `net_trend_4h`, `net_divergence`, `net_percentile_7d` |
| `open_interest` | general | `oi_change_1h_pct`, `oi_change_4h_pct`, `oi_trend_1h`, `oi_divergence`, `oi_flush` |
| `depth_liquidity` | depth | `bid_ask_ratio`, `dom_imbalance`, `wall_bid_size`, `wall_ask_size`, `ltht_ratio` |
| `depth_manipulation` | depth | `spoofing_detected`, `layering_detected`, `pulling_bids_detected`, `stacking_asks_detected` |
| `market_structure` | general | `market_mode`, `bar_stats_4h_*` |

### `role_hint` — valores cerrados

| Valor | Significado | Uso en YAML |
|-------|-------------|-------------|
| `trigger` | Señal de entrada accionable — evento puntual | `optional_conditions` (o mono-trigger como sola required) |
| `filter` | Confirma/descarta el trigger — estado sostenido | `required_conditions` para filtros de sesgo |
| `context` | Información macro — no activa por sí solo | Solo `optional_conditions` de soporte (R06: nunca required) |
| `either` | Puede usarse como trigger O filtro según el arquetipo | Flexible — el LLM elige según el diseño |

### Familias requeridas por arquetipo (RA01)

`RA01` (`backend/generator/llm_designer/archetypes.py`) verifica que el YAML cumpla con las
`required_families` del arquetipo activo. Si no se satisface, la iteración se rechaza con
`fail_semantic` y el LLM recibe feedback.

| Arquetipo | `required_families` (en required_conditions) | `forbidden_families` |
|-----------|----------------------------------------------|----------------------|
| `momentum_continuation` | `orderflow_momentum` (scalping/intraday) + `volume_regime` | `orderflow_reversal`, `depth_manipulation` |
| `mean_reversion_rejection` | `orderflow_reversal` (scalping/intraday) + `vwap_position` | `market_structure` |
| `breakout_confirmation` | `price_level` (scalping) + `orderflow_event` | `orderflow_reversal`, `depth_manipulation` |
| `positioning_squeeze_continuation` | `positioning` + `orderflow_reversal` | `market_structure` |

### Disponibilidad de `depth` en el catálogo semántico

> **⚠️ Nota de motor (corregida al unificar).** El catálogo semántico incluye la sección `depth`
> (families `depth_liquidity` / `depth_manipulation`), pero su disponibilidad real depende del
> motor:
> - **Motor Legacy (`backend/`):** los indicadores de `depth` requieren el `DepthHFRecorder` (modo
>   `full`); en `fast`/`precise` no están disponibles.
> - **Motor Nautilus (canónico):** Cribado rechaza depth por carecer de feed.
>   DOM/WALLS/STACKING/EXHAUSTION y actores raw-L2 como layering, pulling, spoofing
>   y flipping requieren fresh Replay con los datos apropiados; su tier SCREENING-only
>   sigue siendo no promovible. Ver `docs/BACKTEST_INDICATOR_TIERS.md`.
>
> Los indicadores de `orderflow` y `general` sí están disponibles en todos los modos.

### Distribución de entradas por familia (orientativo)

| Familia | Entradas | Familia | Entradas |
|---------|----------|---------|----------|
| `orderflow_momentum` | ~236 | `vwap_position` | ~70 |
| `orderflow_reversal` | ~183 | `price_level` | ~69 |
| `orderflow_event` | ~179 | `depth_liquidity` | ~66 |
| `volume_profile` | ~169 | `positioning` | ~51 |
| `market_structure` | ~75 | `volume_regime` | ~50 |
| `trade_activity` | ~40 | `depth_manipulation` | ~38 |
| `open_interest` | ~12 | | |

Total: ~1.238 entradas · Runtime usable en fast/precise (Legacy): ~743.

### Cómo agregar o actualizar un indicador en el catálogo semántico

1. Implementar el indicador en el módulo Python correspondiente (`general/`, `orderflow/`, `depth/`).
2. Registrarlo en el `IndicatorRegistry` (lo agrega al catálogo runtime).
3. Agregar la entrada en `backend/llm/semantic_catalog.yaml` bajo la sección correcta, con el
   `name` **exacto** de la clave del registry.
4. Validar que el `name` coincida — si el LLM genera una estrategia con un indicador que solo está
   en el semántico pero no en el runtime, falla `validate_strategy_dict_strict`.

**Reglas que no se pueden violar:** no inventar indicadores (cobertura 1:1 con el runtime); no
cambiar los enums cerrados de `family`/`horizon` sin actualizar `archetypes.py`.

### Archivos relacionados

| Archivo | Rol |
|---------|-----|
| `backend/llm/semantic_catalog.yaml` | Catálogo semántico — fuente de verdad |
| `backend/generator/llm_designer/archetypes.py` | Specs de arquetipos + validador RA01 |
| `backend/signals/semantic_validator.py` | Reglas R01-R08 standalone |
| `backend/generator/llm_designer/indicator_catalog.py` | Convierte registry runtime → formato para el prompt |
| `backend/generator/llm_designer/prompt_builder.py` | Construye el prompt con catálogo filtrado |

### Optional average-PnL filter and Replay readiness

- The web defaults to WR and payout thresholds of `0` (off). Average PnL has an explicit **Activar** switch, off by default in AUTO and LLM; a numeric `0` alone is a breakeven floor, not an opt-out.
- LLM requests store `fitness_targets.min_avg_pnl_enabled`; AUTO requests store `min_avg_trade_pnl_enabled`. Explicit `false` skips only that filter in Cribado and full-Replay approval. Omitted fields preserve legacy behavior (enabled). Other filters, including PF/DD, still apply.
- Web stagnation defaults to `100` (off). It counts equity observations without a new high, including partial-close snapshots; it does not measure elapsed time.
- Before launching full Replay, the web calls `GET /api/generator/strategies/{id}/replay-approval-preflight`. Missing date windows or operator filters refuse the launch before paying for Replay. A strategy that uses an indicator the Replay planner does not map is refused too (`reason: "replay_cannot_validate"`, with `unsupported_indicators`): that Replay would end `EXPERIMENTAL` and could never be approved. See `docs/BACKTEST_INDICATOR_TIERS.md` § "Aceptado por Cribado pero no validable en Replay". The final promotion endpoint still validates immutable run evidence; preflight grants no approval.
- LLM Replay progress/verdict survives tab and iteration changes, page reloads (browser-persisted association, verified against the server before resuming) and backend restarts (persisted tracking, see `docs/GENERATOR_REPLAY_RECOVERY.md`), with backend-owned deduplication of identical associated launches. AUTO persistence of the verdict display remains follow-up work.

### Launch preflight and activity controls

`POST /api/generator/llm/preflight` accepts the same body as an LLM launch and returns `ready`, `cache`, `provider`, and `cost`. It makes no model/health-check call and creates no run. Cache readiness reuses the content-loading coverage contract, not filename estimates; absent/stale days appear in `cache.missing_dates`. Provider readiness means a configured key and a non-deprecated catalog entry, not successful authentication or gateway availability. Launch admission also performs its content check off the event loop while holding the admission lock; a long check can delay another launch, but not unrelated async requests. A rejected check does not start a worker or advance a staged retry.

The web exposes **Comprobar requisitos** and always rechecks before **Iniciar LLM**. Nonready, HTTP errors and unreadable preflight responses stop the launch without clearing previous iteration rows. The designer default is 8192 output tokens; an explicit value overrides it. The primary `realistic_estimate_usd` uses the locally approximated first prompt and adds 5,000 input tokens per elapsed iteration, capped at `max_context_turns` and the configured context budget. Output proxies are 500 tokens for GPT, 2,600 for Claude, and 4,200 for other families, capped by `max_tokens`; enabled planner and critic calls are added separately. The curve is calibrated against aggregate `llm_iterations` token totals from runs llm_6641cef22b1a, llm_d00f7703f52c, llm_0c34558bf89c and llm_96322d4d6b06. Those totals include any repairs: the growth and output figures are proxies, not separately measured feedback or repair rates, and no separate repair multiplier is applied. These four runs are a small sample, not a bound; actual usage, especially other models and configurations, can differ. If the runtime catalog cannot be built, this estimate and its warning are unavailable rather than guessed. `cap_below_bound` compares the cap with this estimate.

The secondary `worst_case_usd` (also retained as `upper_bound_usd`, with its existing `breakdown`) uses the full context window less output, provider retries, configured repairs, planner attempts and critic. A configured Zen-to-OpenAI fallback uses the more expensive model-specific call and includes one extra call for the credit switch. Both estimates use known maximum catalog tiers, otherwise base rates with `tier_pricing_known=false`. The theoretical worst case is informational, not the warning threshold. `output_only_upper_usd` and its note remain for compatibility; `total_estimate_available=false` preserves the old field contract.

The runtime per-attempt reservation described in § Presupuesto is the actual local stop: it refuses a call if its reserved worst case would exceed the cap. Neither figure nor the reservation guarantees the provider invoice: token estimates, unreported charges, price changes and unknown higher tiers can differ from local accounting.

AUTO and LLM requests accept optional `screening_gates`: `min_trades_floor` (default 5), `min_trades_per_day` (0.15), `max_trades_per_day` (30), and `min_active_bucket_pct` (0.30, fraction). The web displays the last field as a percentage. Controls are under **ACTIVIDAD EN CRIBADO** (AUTO advanced filters and LLM configuration). MIN TRADES > 0 still overrides the automatic minimum. Omitted gate controls preserve previous defaults and old stored-run compatibility. Web LLM requests now default to `response_format="yaml_strategy"`, matching the generator prompt; backend/CLI format defaults and supported alternatives are unchanged.

Reanudación del catálogo: la vista efectiva de un snapshot persistido se vuelve a filtrar con el gate Cribado vigente. El snapshot original se conserva para auditoría; no concede soporte a depth ni certifica disponibilidad de feeds por ventana. Los ejemplos de arquetipos tampoco deben recomendar claves excluidas del cache.

### Rejection funnel and reasons (classic LLM runs)

- `GET /api/generator/llm/runs/{run_id}/iterations` keeps its list shape and now also returns `rejection_layer` and the deserialized `rejection_details` (`{layer, summary, payload}`) of each row. Cribado-rejected iterations keep `fitness_json.screening_evidence` (activity rule with observed/required values, or the approximate financial prefilter), so the reason survives the run. A `fail_parse` row keeps what the model answered: `payload.raw_response_excerpt` (first 2000 characters), `raw_response_chars`, `raw_response_truncated` and `finish_reason`, so an answer without YAML can be read back instead of leaving only the parser error.
- `GET /api/generator/llm/runs/{run_id}/funnel` (read-only, 404 for an unknown run) returns `attempts`, `in_progress`, `skipped`, `unclassified`, `candidates`, ordered `stages` (`llm_response`, `parse`, `validation`, `backtest`, `screening`) with `entered`/`rejected`, `by_rejection_layer` and `by_screening_rule`. Candidates are Cribado survivors, not approvals.
- The web shows the **EMBUDO** panel, the rejecting rule under each iteration badge, and a visible **Reintentar** alert when status or iteration polling fails. Milestone runs never call the classic `/llm/runs/{id}/...` endpoints, including after a reload or the "Solo aprobadas" filter.
- Rows stored before this change have no `screening_evidence`; their reason falls back to the first stored fitness failure or stays empty. Nothing is inferred.

### Run stop and budget hardening

- An iteration whose backtest ran but was rejected by the Cribado gates or fitness filters (`fail_fitness`) no longer counts toward the consecutive-failure stop. Parse, validation and backtest failures still count; transient provider errors and skipped iterations do not. Patience (iterations without improvement), the iteration limit, the target and the budget still stop the run as before.
- Backend default for consecutive failures is now 12, matching the web (`LLMDesignerConfigBody.max_consecutive_failures`, `DesignerConfig.max_failures`, worker fallback for old rows). The CLI `scripts/llm_generator.py --max-failures` keeps its own default of 5.
- `max_budget_usd` must be a finite number greater than 0; there is no global cap, the operator's per-run budget is the limit.
- AUTO's `422 NO_SCREENABLE_STRATEGIES` now lists `unsupported_indicators` (`module.indicator`) and names them in the message.
- Default data and Cribado-cache paths are anchored to the project root, so the backend resolves them the same from any working directory. Explicit `RTB_DATA_DIR` / `NAUTILUS_CACHE_DIR` values are used verbatim.
- Classic web LLM workers reserve a random launch identity in SQLite and hold a nonce-bound OS file lock beside the database. After the worker handshake, an intact unlocked lease proves interruption; reconciliation marks only that still-matching `in_progress` run `error`, preserving its results. A held lease is reported as alive. A missing/mismatched lease, missing identity or incomplete handshake is `unknown`, never presumed dead; active/status expose `worker_liveness`; AUTO, MANUAL and LLM launches share the admission lock and reject an unresolved classic owner, and deletion is guarded. No process is killed or automatically relaunched. Pause/resume remain cooperative for a verified live worker after restart; stop remains DB-cooperative. Storage implementations must provide the async `get_recoverable_classic_runs` method; unavailable recovery evidence must fail closed, not be treated as an empty owner list. Lease files are operational metadata and must not be moved or manually removed while runs may exist. A worker cleans its matching terminal lease on exit; reconciliation also removes a verified terminal lease only while holding its exclusive OS lock. Held or unverifiable leases are retained. After verified removal or confirmed absence, a nonce-conditional terminal update clears the lease identity, so later reconciliation no longer scans that run. Legacy rows with no identity require operator investigation; no PID alone is trusted. The worker's internal `--worker-nonce` option is reserved for backend launches. Milestone recovery remains separate.

If the interruption compare-and-set loses a race to a terminal update, reconciliation re-reads the row and does not report that completed run as an unknown worker. A still non-terminal row remains unresolved. If a request-aware retry loses its launch reservation to reconciliation, the launch is rejected with HTTP 409 rather than an internal error; no worker is spawned.

If browser storage is denied or full, Replay tracking continues only in memory and the panel displays a warning. Reloading can lose the association, so check for an existing Replay before explicitly launching another; restoration never starts one automatically.

### Backend follow-ups

A valid backtest rejected by fitness resets the consecutive-failure streak, as does a pass; skipped and transient-provider iterations leave it unchanged. Disabling average PnL also removes that target from the LLM prompt. Non-string YAML timeframes are handled safely by the Cribado indicator gate.

AUTO and LLM activity windows reject contradictory minimum and maximum trade counts; the maximum rate must be positive. Both batch worker launchers pass the same resolved Cribado cache path used by preflight. Archetype recommendations no longer suggest depth families unavailable in Cribado.

Classic run reconciliation re-reads the run row when a lease probe is inconclusive (`unknown`), so a worker that completed and removed its lease between the snapshot and the probe is not reported as an unresolved owner.
