# Campaign: guía de operación

Campaign no lanza sesiones paper ni testnet y no arma mainnet. El PnL de Cribado solo puede ordenar qué puntos reciben Replay en la optimización pre-mint y dentro de cada train de true WFO; nunca decide aprobación ni verdict. `APPROVED_FOR_REAL` es solo evidencia: el armado real sigue la cadena manual separada de cinco gates de `CLAUDE.md`. Una aprobación o exit 0 no garantiza rentabilidad.

## Eventos y watchdog bajo demanda

```sh
"$PY" -B scripts/run_campaign.py watchdog --db "$DB" --campaign-id "$CAMPAIGN"
"$PY" -B scripts/run_campaign.py watchdog --db "$DB" --campaign-id "$CAMPAIGN" --dry-run
"$PY" -B scripts/run_campaign.py events --db "$DB" --campaign-id "$CAMPAIGN"
```

`watchdog` evalúa solo al invocarlo, devuelve JSON y sale con código 0 incluso con alertas. Una lease o deadline vencida no demuestra que el proceso haya muerto; `uncertain` señala datos o política insuficientes. El CLI no configura un umbral de heartbeat ni budgets por etapa: declara esa incertidumbre, sin inventar una duración. `--now-ms` permite inspección determinista. Cada apertura de stall se registra una sola vez; una línea de log identifica la alerta nueva. `events` lista el historial; la historia anterior a la instalación puede estar incompleta. `GET /api/campaigns/{campaign_id}/observability` consulta eventos y alertas registradas sin evaluar ni escribir.

`--dry-run` calcula alertas sin registrar episodios. Las lecturas puras usan modo inmutable cuando no existe WAL y leen el WAL cuando existe; el watchdog normal sigue siendo una escritura. En bases anteriores a `campaign_events`, `events` devuelve una lista vacía con `events_table: "absent (database predates campaign events)"`. El watchdog y el endpoint calculan alertas actuales sin guardarlas e indican `recorded: false` con la misma nota; la inspección no migra la base. Una escritura posterior de Campaign agrega la tabla sin backfill.

El watchdog no cambia estado, claims ni procesos, no cancela ni relanza y no envía mensajes externos. La recuperación sigue siendo manual: verifique identidad de dueño e hijo y siga las reglas existentes de `jobs`/`release-run`; una alerta por sí sola no autoriza liberar ni relanzar.

## Monte Carlo opcional

Si el brief omite `maker_fees_pct` o `fees_pct`, Monte Carlo usa la tasa correspondiente registrada en `metrics.json` del Replay; si falta allí también, el resultado es INCONCLUSIVE. Una tasa declarada debe coincidir con la del Replay.

Agregar al JSON de `approve-parameters` un objeto `monte_carlo` antes de correr; sustituya las cifras ilustrativas y la fuente por supuestos documentados del operador, no son calibración BTC:

```json
{"monte_carlo":{"seed":7,"n_sims":1000,"dropout":0.1,"method":"moving_block","block_length":5,"cost_ranges":{"source":"supuesto ilustrativo del operador; sustituir por fuente y fecha","maker_fee":[0,0],"taker_fee":[0,0],"slippage":[0,0]},"policy":{"version":"pilot-v1","min_trades":30,"drawdown_percentile":90,"max_drawdown_pct":30,"min_profit_p10_pct":0}}}
```

Los rangos son tasas adicionales por notional y por leg. Declarar `funding` requiere exposición por settlement verificable, hoy ausente; sin ella el resultado es INCONCLUSIVE. Sin `funding`, el stress de funding no se aplica. El cómputo esperado es de segundos, no medido como garantía, y no ejecuta Replays adicionales; depende de trades y simulaciones. Ver [pipeline](CAMPAIGN_PIPELINE.md).


Preflight deriva el primer día de OI de los archivos locales e informa los días IS faltantes; no revela fechas OOS. Comprueba también cada liquidación de funding de 8 horas en IS y advierte el número y rango de las faltantes. Ambos avisos conservan los gates existentes. Para evaluar el smoke agregue `--smoke-from YYYY-MM-DD --smoke-to YYYY-MM-DD` a `preflight`: menos de tres días genera un aviso porque cero trades no es concluyente; prefiera una ventana de varios días dentro de IS.

Antes de Replay, OOS o WFO, el checkout que ejecuta Campaign necesita un resumen de fidelity gates vigente y aprobado: `scripts/run_fidelity_gates.py --gate-scope pr`. Asegure cobertura `oi_history` para las ventanas IS y OOS; preflight revisa solo IS y no revela OOS. Un resumen ausente, obsoleto o fallido bloquea preflight.

## Optimización opcional antes del mint

Incluya en el JSON de `approve-parameters` por ejemplo `{"optimization":{"parameters":{"required_conditions.0.value":{"step":3,"n_steps":1}},"max_points":100,"shortlist_k":3,"min_trades":10}}`. Los ejes no pueden modificar el mapping `parameters` superior del YAML; si existe, debe coincidir con los parámetros aprobados. Cribado descarta y ordena solo para elegir la lista corta (base siempre incluida + los `shortlist_k - 1` mejores supervivientes por PnL de Cribado); Replay fresco elige por `total_pnl_haircut / max_drawdown_abs`. Cada punto ejecutado cuenta como trial DSR. El ganador reemplaza el YAML antes del mint; los ejemplos ligados a la base se aceptan mediante linaje auditado. No es aprobación financiera.

Para optar por mesetas, agregue al objeto `optimization` el campo `"shortlist_policy":"cribado-plateau-v1"`, por ejemplo `{"optimization":{"parameters":{"required_conditions.0.value":{"step":3,"n_steps":1}},"shortlist_policy":"cribado-plateau-v1","shortlist_k":3}}`. Sin ese campo se conserva `cribado-rank-v2`. La meseta solo ordena Replays; puede devolver menos de K y registra el fallback cuando no hay centros. Consulte el pipeline para sus diagnósticos y distancia.

El wrapper de optimización recibe automáticamente `--run-timeout-s × (shortlist_k + 1 + ceil(puntos de grilla / 10))`. Con OAT, el wrapper de sensibilidad recibe `--run-timeout-s × (puntos OAT + 1)` (puntos OAT excluye la baseline). Para ajustar estos presupuestos sin cambiar los demás procesos, use respectivamente `--optimization-timeout-s` y `--sensitivity-timeout-s`, positivos y en segundos. Sin la declaración correspondiente se mantiene el presupuesto original. Consulte [pipeline](CAMPAIGN_PIPELINE.md).

## Recomendación WFO por timeframe (provisional)

La respuesta lista huecos por fuente y warmup por carril. Replay no reproduce
aggTrades anteriores al inicio: muestra pre-roll 0 y `ok: false`; la existencia
por nombre de klines 1m previas no prueba que todos los actores estén calientes.
Cribado muestra por día la metadata de warmup solicitada y lograda y el inicio
del chunk; faltantes, degradados o menos de los 60 días recomendados por
ADR-0012 son huecos. El resultado global permanece `ok: false` por Replay.
Campañas nuevas sellan el pin o un marcador sin pin al crearse; no edite luego
el brief: la verificación y el dispatch lo rechazan. Campañas anteriores sin
sello siguen su comportamiento histórico (legacy-unpinned).

`"$PY" -B scripts/run_campaign.py recommend-wfo --brief "$BRIEF"` imprime una
recomendación JSON sin crear campaña ni ejecutar un gate. También acepta
`--db "$DB" --campaign-id "$CAMPAIGN"` o `--db "$DB" --config-id "$CONFIG"`.
Consulta solo la ventana IS: usa el tramo continuo más largo con OI, aggTrades
y cache Cribado validado por contenido. La salida declara `cribado_engine_selection`
y `cribado_code_hash`; los rechazos stale se resumen en una sola advertencia.
Seleccione `RTB_NATIVE_ENGINE` igual que el cache; cobertura no disponible produce error. El fallback 3×10/5 no
afirma que esa geometría quepa. Los mínimos son provisionales y no constituyen
aprobación.

Para aceptar, copie el objeto JSON completo de `recommend-wfo` al campo
`wfo_policy` del brief JSON **antes de `import-yaml`**; importe ese brief y
cree Campaign con el `config_id` resultante. Para cambiar geometría, modifique
el objeto y agregue `override_reason` con un motivo no vacío. La creación vuelve
a consultar cobertura y compara con la recomendación vigente: sin motivo un
cambio se rechaza; versión, timeframe, thresholds e identidad/cobertura Cribado
no son overrideables. La geometría debe caber en el tramo validado y conservar
purge/embargo=1. Un fallback que no quepa no se puede fijar.

El brief congela versión, geometría, límites IS utilizables, cobertura/identidad
del cache, thresholds y eventual motivo. El WFO fijo usa esos límites y parámetros;
ambos modelos de salida registran versión, SHA-256 canónico del bloque y límites.
La verificación de evidencia completa y recuperación los rederiva del brief y
rehúsa discrepancias. True WFO no cambia. Sin `wfo_policy`, no se consulta
cobertura adicional al crear y se mantienen la serialización, argv y evidencia
históricos.

## True WFO opt-in

El ledger de despachos es estado confiable de la base de datos y no es evidencia independiente contra manipulación: quien pueda editar la base y los archivos puede falsificar una aceptación. Cada despacho true WFO registra el modelo de salida; evidencia histórica que dependa de filas sin ese campo falla cerrada y requiere una nueva ejecución. Por decisión del owner, toda fila true WFO sin binding verificable cuenta individualmente, exista o no una marca de binding, incluso sin identidad Replay y aunque sea un reintento; puede sobrecontar y hacer el DSR más estricto. El owner confirmó que true WFO aún no tiene filas históricas en producción. Nunca se elimina la identidad Replay cuando el plan no la liga.

Para añadir true WFO después del WFO dual fijo, apruebe ambas secciones juntas en `PARAMS`, por ejemplo:

```json
{"optimization":{"parameters":{"required_conditions.0.value":{"step":3,"n_steps":1}},"max_points":50,"shortlist_k":2,"min_trades":10},"true_wfo":{"holding_bound_days":1,"purge_days":1,"embargo_days":1,"budget_margin":0.2}}
```

La grilla real debe caber en 50 puntos; `shortlist_k` es 2, `embargo_days >= holding_bound_days`, y el holding máximo declarado en el YAML no puede exceder ese bound. Train/forward son ventanas IS, no el OOS reservado. El presupuesto del wrapper es `--run-timeout-s` del comando `run`, por proceso, no global. Antes de despachar se rechaza si supera ese límite la proyección `3 × (puntos × 20 + ((K + 1) × 10 + 2 × 5) × 161 + (K + 3) × 600) × (1 + budget_margin)` segundos: Cribado por punto, K Replays train nativos, un train legacy y dos forwards. Los 161 s/día y 600 s por Replay son los defaults del estimador del WFO fijo; Cribado estima 20 s por punto. Para L6 (50 puntos, K=2, tres folds 10/5) son `31.320 × (1 + budget_margin)` segundos: con margen 0,1, configure al menos 34.452 s; con el 0,2 del ejemplo, al menos 37.584 s. Deje margen adicional para variaciones y arranque: es una estimación, no garantía de plazo. El presupuesto también afecta otros procesos del comando.

Cada forward se comprueba por hash y duración de trades; una posición abierta al final no puede validarse porque su hora de entrada no se exporta. Si una ejecución iniciada termina INCONCLUSIVE antes de completar todos los folds, conserva evidencia parcial sellada: el informe muestra el fold, la etapa y la causa, y verifica los sellos de los despachos iniciados. El fold incompleto no publica resultados forward; esos despachos siguen contando como validación. Un error de integridad no confiable es ENGINE_ERROR. Ante interrupción, revise y reanude con el mismo plan e identidad: `progress.json` bajo el directorio `_campaign_true_wfo` de `RESULTS` conserva los pasos y solo reutiliza evidencia cuyo hash y bindings verifican. Antes de reintentar confirme que no quedan procesos hijos activos; el progreso no prueba por sí mismo que hayan terminado. Véase [pipeline](CAMPAIGN_PIPELINE.md) para verdicts y contabilidad.

## Un candidato

Use el Python Nautilus como `PY`, una DB existente `DB`, YAML y SHA-256 verificado (`YAML`, `SHA`), brief completo JSON (`BRIEF`), parámetros aprobados (`PARAMS`), ejemplos semánticos (`EXAMPLES`), IDs `CONFIG`, `CAMPAIGN`, `CANDIDATE`, directorios `STAGING`, `RESULTS` y fechas IS inclusivas `FROM`, `TO`. `TS` es un timestamp actual en milisegundos; el import devuelve el `config_id`. Los ejemplos deben tener ventanas UTC de días completos dentro de IS. Los ejemplos usan sintaxis shell; sustituya todas las variables por valores propios.

Ejecute los comandos CLI de Campaign con `RTB_NATIVE_ENGINE` configurado con la misma selección que construyó el cache de Cribado (Lab usa la lista de 27 slots de `scripts/start_lab.cmd`); de lo contrario, preflight rechaza el cache Rust como stale.

Cribado, Replay, OOS y WFO corren con la economía declarada en el brief. Se toma el capital de `reference_capital` o de `execution.capital`; si están las dos, tienen que coincidir. También se leen `execution.leverage`, `fees_pct`, `maker_fees_pct` y `slippage_pct`. Cribado sigue en `compat_fixed_slippage`. Su evaluador de caché no acepta `maker_fees_pct`, así que los fills maker usan el default de 0,02%. El gate de Cribado no juzga PnL. La optimización previa al mint solo usa el PnL de Cribado para filtrar y armar la lista corta; el ganador sale de un Replay fresco, que sí recibe la maker declarada, igual que OOS. `execution: null` también se rechaza. Si el brief declara `execution_mode` o `mode`, debe ser `nautilus_trade_fill`. Un campo ausente usa el default del CLI: 500 USDT, leverage 5, taker 0,055%, maker 0,02% y slippage 0,01%. Un valor `null`, inválido o contradictorio hace terminar la etapa en `ENGINE_ERROR` antes de lanzar procesos. Lo mismo ocurre con un `maker_fees_pct` distinto de 0,02% en WFO, porque `run_wfo_nautilus.py` no puede reenviarlo. Hasta el 2026-11-29 la Campaign ignoraba esos campos y corría siempre con los defaults: las campañas anteriores se ejecutaron así, aunque su brief declarara otro capital.

```sh
"$PY" -B scripts/run_campaign.py import-yaml --yaml "$YAML" --expected-sha256 "$SHA" --strategy-id "$STRATEGY" --brief "$BRIEF" --db "$DB"
"$PY" -B scripts/run_campaign.py create --db "$DB" --config-id "$CONFIG" --campaign-id "$CAMPAIGN" --candidate-id "$CANDIDATE" --ts-ms "$TS"
"$PY" -B scripts/run_campaign.py approve-parameters --db "$DB" --config-id "$CONFIG" --campaign-id "$CAMPAIGN" --candidate-id "$CANDIDATE" --params "$PARAMS" --expected-yaml-sha256 "$SHA" --ts-ms "$TS"
"$PY" -B scripts/run_campaign.py preflight --db "$DB" --campaign-id "$CAMPAIGN" --candidate-id "$CANDIDATE" --stage cribado
```

Ejecute/reanude el siguiente comando, inspeccionando `status` y `state` en cada respuesta. Elija `DSR_MIN` y presupuestos positivos; `--wfo-max-fold-profit-share` es opcional, sin default. No use `--ts-ms` salvo pruebas deterministas con `--max-steps 1`.

```sh
"$PY" -B scripts/run_campaign.py run --db "$DB" --config-id "$CONFIG" --campaign-id "$CAMPAIGN" --candidate-id "$CANDIDATE" --staging-root "$STAGING" --results-root "$RESULTS" --examples "$EXAMPLES" --smoke-from "$FROM" --smoke-to "$TO" --actor operator --run-timeout-s "$RUN_TIMEOUT" --cleanup-timeout-s "$CLEANUP_TIMEOUT" --max-steps 20 --dsr-min "$DSR_MIN"
```

El recorrido es validación estática, smoke, semántica y mint → Cribado → Replay fresco → WFO → true WFO (si declarado) → sensibilidad → Monte Carlo (si declarado) → escenarios → latencia → OOS → `APPROVED_FOR_PAPER`. Escenarios y latencia requieren evidencia existente; no se fabrica. Preflight se repite antes de cada spawn IS, incluido smoke/semántica; cobertura OOS se difiere al gate de una sola mirada. Si hace falta, agregue al comando `--wfo-max-fold-profit-share "$MAX_SHARE"`. Si los replays del WFO abortan por timeout (`replay timed out after ...`, ENGINE_ERROR no terminal), agregue `--wfo-seconds-per-day` y `--wfo-fixed-overhead-s` (solo amplian el tiempo de espera de `run_wfo_nautilus.py`; nunca cambian el veredicto). Referencia medida 2026-11-23: ~340 s por dia de replay y >2.000 s de arranque por replay; por ejemplo `--wfo-seconds-per-day 450 --wfo-fixed-overhead-s 2400`.

Para producir evidencia del candidato minted, obtenga `STAGED_NAME` del campo `staged_strategy_name` de `run_campaign.py status` y use `STAGED_DIR`, el directorio que contiene su YAML. Con el `--results-root "$RESULTS"` del comando anterior, ambos gates buscan allí por defecto: escenarios en `scenarios_<STAGED_NAME>_*/scenarios.json` y latencia en `<STAGED_NAME>_*/summary.json`. Si usa `--scenarios-results-root` o `--latency-results-root`, sustituya la raíz correspondiente. Elija un sufijo único `SUFFIX` y un `SCENARIO_WORK` vacío o previamente propiedad de la herramienta:

```sh
"$PY" -B scripts/run_scenarios_nautilus.py --strategy "$STAGED_NAME" --strategies-dir "$STAGED_DIR" --from "$FROM" --to "$TO" --work-root "$SCENARIO_WORK" --output "$RESULTS/scenarios_${STAGED_NAME}_${SUFFIX}/scenarios.json" --yes
"$PY" -B scripts/latency_stress_sweep.py --python "$PY" --strategy "$STAGED_NAME" --strategies-dir "$STAGED_DIR" --from "$FROM" --to "$TO" --output-base "$RESULTS/${STAGED_NAME}_${SUFFIX}"
```

`--python "$PY"` asegura que los Replay hijos usen ese intérprete y no el `.venv-nautilus` local del checkout. Los receipts ligan nombre y SHA-256 del YAML; no edite el YAML durante los replays. Para directorios staged, el sweep exige celdas frescas, rechaza `--skip-existing` y publica `summary.json` solo al completar el sweep. Los receipts no son aprobación por sí mismos.

Opcionalmente agregue `--wfo-workers N` con un entero positivo para limitar los segmentos WFO concurrentes; sin la opción se conserva el default secuencial de WFO (1). No combine `--wfo-workers` con `--wfo-json-path`: la evidencia existente no ejecuta WFO. Es un ajuste operativo, no cambia la identidad del candidato ni los gates; dimensione N según los recursos disponibles.

La política de DSR decidida por el owner cuenta identidades de trials entre campañas del mismo símbolo con ventanas IS superpuestas. Sin `--sensitivity-n-trials` se usa `max(2, ledger global)`; un override no puede ser inferior. El umbral DSR debe ser explícito.

Tras `APPROVED_FOR_PAPER` obtenga el nombre staged y la sugerencia de lanzamiento, y lance paper **fuera** de Campaign:

```sh
"$PY" -B scripts/run_campaign.py status --db "$DB" --config-id "$CONFIG" --campaign-id "$CAMPAIGN" --candidate-id "$CANDIDATE" --staging-root "$STAGING"
"$PY" -B scripts/run_campaign.py ingest-evidence --db "$DB" --campaign-id "$CAMPAIGN" --candidate-id "$CANDIDATE" --kind paper --session-dir "$PAPER_SESSION" --replay-dir "$REPLAY_DIR" --evidence-root "$RESULTS"
```

La ingestión web de evidencia sin firma responde HTTP 409 con `{"detail":"unsigned"}`; opcionalmente el header `X-RTB-Evidence-Signing-Cause` identifica `key_unavailable`, `signing_failed`, `signing_disabled` o `signature_missing`. La UI muestra una explicación fija en español; servidores anteriores o causas desconocidas conservan `unsigned`. Es un diagnóstico, no cambia la aceptación ni sustituye la verificación de firma.

Cada `snapshot.json` necesita su `snapshot.json.sig`; Campaign verifica la firma al ingerir y al revalidar. La clave local está en `%LOCALAPPDATA%/RTB-Flow/evidence_hmac.key` (Windows DPAPI); `RTB_EVIDENCE_KEY_PATH` permite otra ubicación. En otros sistemas el default es `~/.local/share/RTB-Flow/evidence_hmac.key` con permisos 0600. Resguarde la clave de forma segura: cambiar de máquina o usuario invalida la verificación salvo que se restaure una clave que pueda descifrarse; DPAPI la vincula al usuario/máquina. La firma prueba posesión de la clave, no la verdad operativa de la sesión.

Repita `run` hasta `PAPER_PASSED`. El operador ejecuta sesiones testnet fuera de Campaign; ingiera cada una y repita `run` añadiendo la política explícita, por ejemplo `--testnet-min-sessions 20 --testnet-max-age-days 30`:

```sh
"$PY" -B scripts/run_campaign.py ingest-evidence --db "$DB" --campaign-id "$CAMPAIGN" --candidate-id "$CANDIDATE" --kind testnet --session-dir "$TESTNET_SESSION" --evidence-root "$RESULTS"
```

En `TESTNET_PASSED`, revise la evidencia y repita `run` con `--allow-real-approval-evidence` para registrar `APPROVED_FOR_REAL`; no habilita órdenes. `--results-root` y `--evidence-root` deben coincidir; ambos default a `<repo>/results`. La evidencia paper activa puede reemplazarse antes de veredicto terminal con `ingest-evidence --supersede EVIDENCE_ID --supersede-reason TEXT` junto con los demás argumentos de ingestión.

## Funnel de variantes

Si el ganador es rechazado después del Replay y aún no se reservó OOS, el próximo intento reconcilia el funnel: conserva el PASS y agrega `REJECTED_DOWNSTREAM`, y exige un Replay fresco del siguiente finalista. Sin finalistas queda `NONE_PASS`. Si OOS ya fue reservado o consumido, no se avanza; el ganador rechazado no es elegible para OOS.

Importe cada YAML y brief como arriba. Cree el primer candidato y, antes de añadir variantes, opcionalmente abra el funnel con K elegido; `add-variant` abre K=2 automáticamente si no existe:

```sh
"$PY" -B scripts/run_campaign.py funnel open --db "$DB" --campaign-id "$CAMPAIGN" --k "$K"
"$PY" -B scripts/run_campaign.py add-variant --db "$DB" --campaign-id "$CAMPAIGN" --candidate-id "$VARIANT" --config-id "$VARIANT_CONFIG"
"$PY" -B scripts/run_campaign.py funnel status --db "$DB" --campaign-id "$CAMPAIGN"
"$PY" -B scripts/run_campaign.py funnel freeze --db "$DB" --campaign-id "$CAMPAIGN"
"$PY" -B scripts/run_campaign.py funnel discard --db "$DB" --campaign-id "$CAMPAIGN" --candidate-id "$VARIANT" --reason "$REASON"
```

Apruebe parámetros y ejecute preflight/run para cada variante con sus propios IDs y SHA. Descarte solo mientras OPEN; freeze espera resultados Cribado pendientes y puede ocurrir automáticamente. El orden congelado usa actividad verificada y luego ID, nunca métricas financieras. El Replay decisivo es fresco y secuencial; solo el ganador llega a OOS. Continúe con ese ganador como en el flujo individual.

## Diagnóstico y recuperación

Exit 0 significa invocación terminada, no PASS; 2 error; 3 BUSY; 4 PREFLIGHT_BLOCKED; 5 espera aprobación, evidencia u owner. Revise el JSON y corrija la causa antes de reanudar. Para trabajos persistidos:

```sh
"$PY" -B scripts/run_campaign.py jobs --db "$DB" --candidate-id "$CANDIDATE"
"$PY" -B scripts/run_campaign.py release-run --db "$DB" --run-id "$RUN_ID" --confirm-no-child
```

Solo libere tras comprobar independientemente que ningún hijo queda activo; la expiración del lease no prueba limpieza. Ante `cleanup_unconfirmed`, no relance a ciegas. La UI pierde el historial de jobs al reiniciar; los stage runs durables son la autoridad.

Durante optimization, true WFO, smoke y reproducción semántica, el registro identifica el wrapper exterior contenido por PID y tiempo de creación; no identifica cada worker anidado. Mientras espera el árbol, el controlador renueva el heartbeat aproximadamente cada 20 segundos en el mismo hilo. Una identidad no verificable o limpieza incierta exige recuperación conservadora; un heartbeat o PID por sí solo no prueba que todo el árbol haya terminado. Esta observabilidad no repara ejecuciones históricas.

Para activar OAT, incluya en el `params.json` usado por `approve-parameters`:

```json
{"oat": {"parameters": {"required_conditions.0.value": {"step": 3, "n_steps": 1}}, "max_points": 50}}
```

Después de pasar DSR, cada punto requiere un Replay IS fresco, secuencial y reanudable; OOS nunca se usa. La baseline debe ser rentable y tener al menos 10 trades; los puntos inválidos o problemas de evidencia son no terminales y permiten reintento. Baseline no rentable falla; sin puntos inválidos se exige `robust_fraction >= --oat-min-robust-fraction` (opción de `run_campaign.py run`, default 0.5). Consulte [pipeline](CAMPAIGN_PIPELINE.md); ningún resultado arma trading.

Opcionalmente agregue `"criterion": "distribution-v1"` dentro de `oat`, con `"min_profitable_fraction": 0.8` y `"min_median_retention": 0.5` opcionales. Exige fracción rentable y mediana sobre esos umbrales, y P25 de PnL estrictamente positivo (cuantiles empíricos tipo 7). La omisión conserva `retention-v1`; evidencia inválida sigue siendo inconclusa. Es OAT, no una grilla completa.

## Consola web

En `/campaigns`, use las acciones protegidas para crear/agregar variantes, aprobar parámetros, preflight, run/resume, gestionar funnel e ingerir o reemplazar evidencia; el job se consulta por polling. Las lecturas son GET públicas. Las mutaciones requieren token `RTB_LIVE_API_TOKEN` por header o Bearer si está configurado; si no, peer y Host loopback. Siempre exigen `X-RTB-Campaign-Action: 1`, JSON y Origin permitido si se envía. Rutas de ejecución deben quedar bajo results; evidencia bajo results o `logs/sessions`. El CLI sigue siendo necesario para `release-run`.
