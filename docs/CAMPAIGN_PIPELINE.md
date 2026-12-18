# Campaign pipeline: current intake safety

## Recomendación WFO provisional

`recommend-wfo` resuelve `btc-wfo-tf-v1` como consulta de solo lectura sobre
el tramo continuo validado de IS (OI, aggTrades y cache Cribado). Objetivos
5m/15m/1h: 6/6/5 folds; mínimos de forward 3/5/10 días, provisionales.
El fallback 3×10/5 queda etiquetado y no demuestra cobertura suficiente. El
operador puede copiar la recomendación completa a `wfo_policy` en el brief;
una geometría distinta requiere `override_reason` no vacío y debe caber en la
cobertura validada. La creación vuelve a resolver la recomendación y no permite
cambiar versión, timeframe, thresholds ni identidad/límites de cobertura.

El WFO fijo usa geometría y límites congelados en un sello de creación inmutable,
incluido su marcador explícito cuando no hay pin. El hash del sello entra en el
plan; dispatch, evidencia y recuperación rechazan cambios posteriores del brief
contra ese sello, y comprueban los folds exactos para pins nuevos. Las campañas
anteriores sin fila de sello conservan su comportamiento histórico (legacy-unpinned).
La recomendación informa warmup por carril: Replay tiene cero pre-roll de
aggTrades y solo comprueba nombres de archivos de klines previas; su `ok` sigue
siendo falso. Para Cribado expone la metadata de cada día y señala como huecos
provenance faltante, degradada o con menos de los 60 días recomendados por
ADR-0012. Esto no aprueba trading ni modifica true WFO. Ver `CAMPAIGN_OPERATOR_RUNBOOK.md`.

## Ejecución maker en Campaign

Las estrategias con `execution.entry_order: limit` o `execution.tp_order: limit_post_only`
usan `--limit-fill-rule cross` en cada Replay Nautilus fresco: smoke y ejemplos
semánticos, optimización, ambos carriles de Replay y WFO, true WFO, sensibilidad
OAT, escenarios, latencia y OOS. Campaign fija `cross`; no ofrece un selector
`touch`. Sin opt-in maker no agrega el flag ni cambia las métricas. Se conservan
los gates y la cantidad de carriles de cada etapa: Replay/WFO siguen exigiendo
nativo y `--legacy-bar-exits`, y OOS sigue siendo una sola mirada.

Cribado maker devuelve `execution_ignored: maker` y `entry_times`; no devuelve
PnL, WR ni conteos de fills. El gate de actividad y el funnel cuentan esas
señales. En la optimización pre-mint y en el train de true WFO no hay prefiltro
financiero ni ranking de Cribado para maker: entra `p0000` y se completan los
lugares por orden de grilla. La evidencia registra `shortlist_reason:
maker_screening_signals_only`. Solo el Replay fresco decide ganador y resultado.
Monte Carlo reutiliza los dos Replay IS sellados y no
lanza un Replay adicional; si la evidencia no permite verificar los costos o la
exposición solicitados, permanece INCONCLUSIVE.

Escenarios y latencia consumen recibos de sus herramientas existentes, no
lanzan un trabajo desde el gate. El sweep de latencia maker usa `--latency-ms`
como retardo común (sin extras distintos de inserción y cancelación) y no
publica un recibo si la celda maker no confirma esa configuración. Los recibos
y las vistas de Replay muestran `limit_entry` cuando hay entrada LIMIT y
`limit_execution` para la ejecución maker, con fills, comisiones por pata y
fallbacks de TP. Son métricas del simulador, no evidencia de prioridad FIFO real
ni autorización para operar en vivo.

## Monte Carlo opt-in

Después de sensibilidad y antes de escenarios, `monte_carlo` reutiliza los trades IS de ambos Replay Nautilus frescos, nunca Cribado ni OOS. `mc-v1` autentica ambos inputs antes de decidir: evidencia insuficiente en cualquier modelo es INCONCLUSIVE; con evidencia completa, cualquier violación es FAIL; ambos deben pasar. El piloto exige al menos 30 trades por modelo, DD P90 ≤ 30% del capital y profit P10 ≥ 0%; ruina (equity ≤ 50% del capital) se informa, no gatea. No autoriza trading.

El evaluador ejecuta también bootstrap IID con la misma semilla y streams derivados, como comparación diagnóstica etiquetada; solo el bloque declarado decide el veredicto. IID pierde dependencia temporal y no es una garantía conservadora. El reporte reejecuta ambos métodos determinísticos desde evidencia y configuración ligadas por hash y rechaza discrepancias. Publica percentiles DD y profit, probabilidad de ruina, rachas y expectancy; son distribuciones condicionales, no garantía de edge. El block bootstrap conserva orden dentro de bloques; longitud fija declarada es heurística no calibrada. Los costos adicionales declarados no reemplazan fees ni haircut base. Si se declara stress de funding, sin exposición por settlement verificable el resultado es INCONCLUSIVE; sin declaración el stress no se aplica, nunca se presume exposición cero.

Los Replay nuevos exportan `funding_windows` por trade. Al declarar stress de funding, Monte Carlo compara cada tasa con la tabla de funding local, valida la cantidad abierta y reconstruye `accrued_funding` con las mismas sumas secuenciales del ledger (no `sum()` ni tolerancia); solo entonces aplica el costo incremental al notional de cada settlement. Tabla ausente o inválida, tasa cero (no permite verificar el precio proxy a partir del flujo), registros ausentes, inconsistentes o incompletos mantienen `not_applied` con motivo. La tabla es un input local cacheado y no está ligada por hash al receipt; su disponibilidad o cambios pueden afectar la rederivación. Para una salida por condición al cierre o por el cierre de fin de Replay (`end_of_data_force_close`), el settlement se admite hasta `exit_decision_ms` (también cuando coincide con la medianoche inmediatamente posterior al último día): el orden MARKET se decide al cierre de vela, aunque el fill simulado pueda llevar el timestamp del último tick anterior. Se exige que la decisión esté alineada a 5 minutos, sea posterior o igual al fill, diste como máximo una vela y corresponda a un motivo de condición. Para brackets se usa el timestamp del fill; un marcador ADR-0008 no extiende ese límite y se contrasta contra el motivo y contador sellado. Si falta o contradice la evidencia, se rechaza. La cantidad se verifica sin división: cada fila conserva la cantidad de apertura independiente, cada `entry_quantity` coincide con ella y la cadena parcial exige `before - closed_quantity == after`. Trades anteriores sin la evidencia de apertura o parciales degradan a `not_applied`. Para el timing se usa `exit_fill_time_ms` sin compararlo con `exit_time` redondeado, que puede perder un milisegundo. Archivos históricos sin el campo no fabrican exposición.

El cierre `end_of_data_force_close` debe ser el último trade y coincidir con `replay_end_decision_ms` en `metrics.json`, el cierre real de la última vela ligado por hash; un receipt anterior sin ese dato no aplica el stress de funding. Ningún fill ni decisión puede superar esa vela. El rango permite cierres y settlements en la medianoche inmediatamente posterior a `--to` inclusivo, pero no entradas en ese instante.

## Optimización pre-mint

En el JSON de `approve-parameters`, declare por ejemplo `{"campaign_oos_policy":{"version":1,"min_trades":10,"min_total_pnl_haircut_exclusive":0},"optimization":{"parameters":{"required_conditions.0.value":{"step":3,"n_steps":1}},"max_points":100,"shortlist_k":3,"min_trades":10}}`. Los ejes nunca pueden tocar el mapping `parameters` de nivel superior. Si el YAML contiene ese mapping, el JSON aprobado debe coincidir con él después de excluir exclusivamente la política reservada `campaign_oos_policy`.

Para estrategias sin opt-in maker, la grilla completa corre Cribado solo para descartar puntos sin trades suficientes o con pérdida; la lista corta es la baseline `p0000` (siempre) más los `shortlist_k - 1` supervivientes con mayor PnL de Cribado (empates por orden de grilla). Ese orden solo elige qué recibe Replay (excepción del owner 2026-11-24 en `CLAUDE.md`): no es evidencia ni aprobación. Replay Nautilus fresco decide el ganador por `total_pnl_haircut / max_drawdown_abs`, nunca el PnL de Cribado. Cada configuración completa cuenta como un trial DSR a través de Cribado, Replay y validación dual; despachos históricos incompletos conservan conteo separado por fase. Antes del mint el ganador reemplaza el YAML del candidato por una versión inmutable; los ejemplos semánticos ligados a la base se aceptan mediante el linaje auditado. La optimización no aprueba trading.

Para estrategias sin opt-in maker, la política opcional `"shortlist_policy":"cribado-plateau-v1"` ordena los centros por soporte de vecinos, mediana, PnL propio y orden de grilla; usa vecindad Chebyshev de un paso, soporte mínimo 0,5 y distancia Chebyshev mínima 0,25 frente a todos los elegidos, incluida la base. La distancia normaliza cada eje por sus bounds completos: `abs(delta_offset) / (2 * n_steps)`; un eje constante contribuye cero. Sin centro elegible usa `cribado-rank-v2` y registra `no_plateau`; si se agota la diversidad puede ejecutar menos de K. Los diagnósticos son solo selección, ligados al artefacto y rederivados desde métricas; no son evidencia de rendimiento. La omisión conserva `cribado-rank-v2` y el default K=3.

El costo comprende toda la grilla más hasta tres Replays IS. `--run-timeout-s` limita el proceso wrapper completo que ejecuta muchos replays, no cada replay por separado: dimensione el presupuesto para el conjunto. El reporte revalida el artefacto y sus métricas ligadas.

## True walk-forward opt-in (`true-wfo-v1`)

Después del WFO dual fijo y antes de sensibilidad, la declaración aprobada `true_wfo` agrega un gate post-mint; sin ella permanece el recorrido fijo existente. Son tres folds rolling de 10 días efectivos de train y 5 de forward, con stride de 5 días, purge y embargo por días calendario. Todo train y forward está dentro del IS de Campaign: forward **no es** el OOS final reservado. El embargo declarado debe ser al menos el holding bound. La geometría no demuestra por sí sola ausencia de fuga.

En cada train, la grilla aprobada (máximo 50 puntos, K=2) corre Cribado solo para ordenar qué puntos reciben Replay fresco, con la política de shortlist aprobada y baseline `p0000` (maker: baseline y orden de grilla, sin ranking financiero); nunca decide ganador ni verdict. Replay native selecciona el mayor `total_pnl_haircut / max_drawdown_abs` entre puntos válidos, con empate por orden de grilla. El ganador congelado corre forward con ambos modelos y otro Replay train legacy aporta el denominador de decay comparable. Cada forward exige al menos 10 trades cerrados y evidencia verificable; una posición abierta al final no puede validarse porque no se exporta su hora de entrada, y un holding mayor al bound invalida la evidencia.

Por modelo, decay es `(forward_pct - train_pct) / abs(train_pct)`: PASS exige al menos 2 folds positivos y mediana mayor que -0,40; al menos uno positivo y mediana mayor que -0,60 es INCONCLUSIVE; lo demás es FAIL. Train no positivo, muestra insuficiente o métricas inválidas son inconclusos. Se verifica integridad de ambos modelos antes de combinar por severidad (`FAIL > ENGINE_ERROR > INCONCLUSIVE > PASS`); evidencia inválida falla técnicamente, no se transforma en rechazo financiero. La estabilidad entre parámetros elegidos es diagnóstico normalizado, no gate.

La evidencia liga campaña, candidato, YAML, declaración, plan, ventanas y hashes de métricas/trades; el reporte rederiva selección y verdict y rehúsa discrepancias. Al aceptar evidencia sellada, el gate guarda en la misma transacción `PASS` solo para despachos verificados y aún sin resultado, también al recuperar; ese `PASS` significa ejecución aceptada, no verdict financiero. Cuando se observa un exit no-cero de un hijo iniciado, se escribe `ENGINE_ERROR`; `outcome_at_ms` es el timestamp lógico de invocación de True WFO, no la hora real observada del exit; interrupciones y salidas no verificadas permanecen sin resultado. Ese registro es independiente de la transacción posterior de la etapa. Despachos ajenos o ya registrados no se reescriben. Publica ventanas solo IS, objetivo train, forward por modelo, agregados, estabilidad y trials de selección. El ledger cuenta configuraciones seleccionadas por ventana, incluso despachos interrumpidos, y deduplica retries idénticos; los forward y el par de exit models son validación, no trials extra. La cuenta alimenta DSR, no prueba independencia estadística ni concede aprobación.

## Dual exit-model validation

Until testnet proves live parity for native brackets, live defaults to bar-close exits. Campaign therefore runs both fresh Replay and WFO twice per candidate: once with native bracket exits and once with `--legacy-bar-exits`. Each model must pass the same stage gate (Replay requires VALIDATED and the declared minimum trades); metrics, equity, trades, digests and result directories are sealed separately per model. Missing Replay evidence companions fail the stage closed with `ENGINE_ERROR`.

For verified, matching dual evidence, the combined verdict is the most severe model verdict: `FAIL > ENGINE_ERROR > INCONCLUSIVE > PASS` (native wins ties). Missing, unverifiable or mismatched paired evidence yields retryable `ENGINE_ERROR`, never rejection. New results record `dual_verdict_rule=severity-v1`; historical results without that marker retain their original first-non-PASS interpretation.

Funnel winner selection and later stages require verified dual Replay proof (`dual_replay_required`); sensitivity, scenarios, latency and OOS also require verified dual WFO proof (`dual_wfo_required`). A nonwinner OOS request is denied with `dual_replay_required` before reveal. Before the transition, recovery reuses a verified sealed WFO pair or reruns both models. After a successful transition but before stage completion, resume revalidates the committed dual receipt and seals the interrupted stage without respawning; unverifiable evidence fails closed. The dual exit-model pair adds no search-cost trials; complete matching Cribado, Replay and optimization evidence share one trial per candidate configuration. Cribado is unchanged; sensitivity, scenarios, latency and OOS retain their single configurations.

## Replay and OOS verdicts

Non-validated evidence caused by fidelity gates, missing historical feed coverage or truncated data is INCONCLUSIVE and retryable; unknown causes are also INCONCLUSIVE. Strategy validation WARNING or non-promotable strategies are FAIL. These outcomes do not grant promotion. Preflight checks fidelity freshness for Replay/OOS/WFO and IS OI coverage for Replay/OOS; it never reveals OOS dates.

New parameter approvals must explicitly declare `"campaign_oos_policy":{"version":1,"min_trades":10,"min_total_pnl_haircut_exclusive":0}` (the authoring template). The full declaration is bound by `approved_params_sha256`; `campaign_oos_policy` is reserved for campaign policy and forbidden as a YAML strategy parameter; a legacy strategy parameter named `oos` remains unchanged. Only a fidelity PASS proceeds to this floor: fewer than 10 OOS trades is INCONCLUSIVE; at least 10 with haircut-adjusted PnL ≤ 0 is FAIL; at least 10 and positive haircut PnL is PASS. Missing or malformed metrics are ENGINE_ERROR. Policy and approval binding are resolved before OOS reveal, and the report re-derives the outcome. Historical approvals without `campaign_oos_policy` retain their former behavior and are never rewritten; a new approval must declare the policy.

## Funnel

A winner terminally rejected downstream before any OOS reservation is reconciled to the next frozen finalist, with an append-only `REJECTED_DOWNSTREAM` audit event preserving the original PASS. The decisive boundary advances, so the next finalist requires its own fresh admitted Replay; exhaustion yields `NONE_PASS`. A reserved or consumed OOS look prevents advancement, and a rejected winner is never OOS-eligible.

The `campaign.funnel.FunnelStore` library freezes up to K Cribado PASS candidates by descending activity count from hash-verified Cribado artifact bytes, then candidate ID (historical trade count for MARKET; `entry_times` signal count for maker). Invalid or missing artifacts are discarded with a reason. PnL, win rate and Sharpe never order or approve candidates; the discard-only financial prefilter available elsewhere is not offered in campaigns v1. Pending, INCONCLUSIVE and ENGINE_ERROR results prevent freezing; terminal rejected candidates do not. Operators can call `FunnelStore.discard(campaign_id, candidate_id, reason, now_ms)` while OPEN to exclude a variant that cannot screen. Frozen members are evaluated sequentially using transition-backed Replay evidence with an artifact hash, newer than both freeze and the preceding decisive attempt. FAIL advances, PASS selects the winner, and inconclusive or engine errors remain retryable. Rejected candidates are discarded before pending checks and ranking, including those with earlier PASS or inconclusive evidence. A terminal rejected frozen member is recorded as SKIPPED with the campaign's current maximum gate ID as its boundary; the next turn starts after that boundary. Decisive Replay evidence must carry the driver's `funnel_decisive` admission marker matching the member position and current boundary; unmarked or mismatched evidence is ignored during reconciliation and refused by direct recording. Only the winner is OOS-eligible when a funnel exists. Opening a new funnel after a Replay result or OOS reservation, or while Replay/OOS is in flight, is refused. Funnels frozen without a recorded boundary (possible only with an unreleased intermediate build) fail closed. This is an RTB-MT5 funnel-v1 analogue, adapted for Nautilus.

The driver attempts freeze automatically after every Cribado result. Before Replay or OOS enforcement it reconciles committed gate evidence under a single transaction, repairing interrupted freeze or decisive-attempt recording. Replay refuses with BUSY (`funnel_not_frozen`, `not_shortlisted`, `funnel_out_of_order`, or `funnel_closed`); A nonwinner OOS request refuses with `dual_replay_required` before reveal. Only the winner can reveal OOS. These BUSY refusals use CLI exit 3. Reconciliation does not itself execute Replay or grant approval.

Manage an existing database with `python scripts/run_campaign.py funnel open --db DB --campaign-id ID [--k N]`, `funnel freeze --db DB --campaign-id ID`, and `funnel status --db DB --campaign-id ID`. Use `funnel discard --db DB --campaign-id ID --candidate-id ID --reason REASON` while OPEN for variants that will never screen, such as depth-routed or preflight-blocked variants. Commands return JSON; refusals exit 2 on stderr. Freeze refuses while Cribado results remain pending.

### Variants

`python scripts/run_campaign.py add-variant --db EXPLICIT.db --campaign-id ID --candidate-id ID --config-id ID [--ts-ms INTEGER]` adds a library-linked IDEA to an existing campaign. K is fixed when the funnel opens. `add-variant` auto-opens a funnel with K=2; run `funnel open --k N` before the first `add-variant` to choose another K. Variants share its brief, windows and single OOS look; additions are refused after OOS reservation or funnel freeze, and exact duplicate YAML is refused. Each variant follows the normal pre-mint checkpoint and Cribado path; adding one does not mint or approve it.

## Performance report

`GET /api/campaigns/{campaign_id}/candidates/{candidate_id}/performance` is a read-only projection of hash-verified, YAML-bound Replay, WFO and OOS evidence. Replay and OOS snapshot sibling `equity.json` and `trades.json` as content-addressed companion artifacts. A missing or failed Replay companion fails the stage closed; OOS companion availability does not change its gate verdict. Replay series are labelled `snapshot_verified` when the companion hash verifies and its provenance is proven, `digest_verified` for historical snapshots that only prove their own content digest, `source_bound` for legacy rows whose source metrics still match the recorded hash, or `unavailable` when neither source is usable. Provenance: new Nautilus backtests stamp `companion_sha256` (`trades`, `equity`) in `metrics.json` with the digest of the exact companion bytes they wrote; because the gate hash-verifies `metrics.json`, a companion that does not match the sealed digest is refused with 409. Every companion is also checked for consistency against the hash-verified metrics (trade count, PnL, winners/losers, gross profit/loss, capital and drawdown); runs without the sealed digest rely on that consistency check and the stored binding, which is not proof of provenance. OOS exposes only its status and numeric metrics, never its dates or series. These reports do not grant trading approval.

Legacy source reads are confined to the resolved campaign results root; paths resolving outside it are unavailable and are not read. Replay window dates must be valid, strictly formatted `YYYY-MM-DD` dates inside the campaign IS window. Invalid dates cause a 409 performance response and an integrity error on the results-page summary. Declared OOS companion hashes are also verified, without exposing their contents.

### Public projection and OOS privacy

Campaign reports verify integrity against internal stored rows and artifacts before projecting public output; this does not alter gate verdicts or transitions. Stage `artifact_path` is null publicly; the UI displays the artifact SHA-256. Public stage details use stage-specific known fields, finite numeric values, typed flags, closed status labels and validated digests; unknown fields and free-form strings are omitted. Companion references expose availability plus SHA-256, never paths. Sensitivity diagnostics retain the finite numeric `bootstrap_pnl_ci_low` and `mc_p_value` criteria. Recognized parameter axes include `required_conditions.<int>.value` and `optional_conditions.<int>.value`, including OAT points; unsupported parameter labels may be unavailable. Static validation exposes error counts and recognized rule codes, semantic verification exposes example and matched counts, and testnet exposes only the session count. Nested scenario details retain closed receipt verdicts. Transition actors are exposed only when they match the bounded safe identifier syntax; reserved-date redaction still applies. Public gate reasons are fixed messages or known codes rather than raw diagnostics. Newly spawned OOS failures persist a fixed reason; child diagnostics remain in logs.

The candidate list's `inferred_parameters_approved` is true only when the stored owner checkpoint matches the current parameter hash; a timestamp alone is not approval. Evidence projections include `superseded` independently of `superseded_by`: an invalid replacement digest is not exposed, but the old evidence remains inactive. Ingest responses are projected and redacted against the campaign window in the ingest transaction.

`/performance` uses closed vocabularies for execution models, breakdown labels and trade labels; unknown labels become `other`. `/run-report` projects smoke metrics with typed counts and flags and closed status values. Parameter declarations expose only recognized numeric fields and explicit strategy axes; unsupported content is unavailable, never echoed. A final read-path pass redacts the campaign's actual reserved dates in ISO and `YYYYMMDD` forms from nested keys and strings in campaign reports, transitions, results, executions and stage-runs. A redaction failure returns 409, never the unredacted payload. Nonempty funnel or stage-run evidence without its campaign is refused with 409; empty reads remain empty. These projections are read-only and do not reveal or consume the OOS look.

## WFO concentration

WFO reports the share of positive OOS fold profit from the largest profitable fold as a diagnostic, without changing its verdict. `run --wfo-max-fold-profit-share` optionally gates this share (range `(0,1]`): above the declared limit fails, missing share is inconclusive. RTB-MT5 references 0.65; no threshold is applied by default. WFO inputs are Replay, never Cribado PnL.

## Diagnósticos de sensibilidad en el informe

El informe muestra DSR, umbral, PBO diagnóstico y ensayos registrados, más Monte Carlo estrés leído del artefacto de sensibilidad verificado por hash y ligado al YAML. Los parámetros de estrés no se guardan en el artefacto actual. OAT es opt-in y gatea sensibilidad después de pasar DSR; sin declaración se conserva el comportamiento anterior.

Declare en el `params.json` entregado a `approve-parameters`, junto a otros parámetros si corresponde:

```json
{"oat": {"parameters": {"required_conditions.0.value": {"step": 3, "n_steps": 1}}, "max_points": 50}}
```

Cada punto cuesta un Replay IS fresco; los puntos se ejecutan secuencialmente y son reanudables si sus artefactos verifican. Nunca se usa OOS. La baseline debe ser rentable y tener al menos 10 trades; puntos inválidos o evidencia ambiental faltante producen resultado no terminal y reintento. Baseline no rentable falla; con baseline suficiente y sin puntos inválidos, PASS requiere `robust_fraction >= --oat-min-robust-fraction` en `run_campaign.py run` (default 0.5); de lo contrario FAIL. Cada punto usa mínimo 10 trades y retención 0.5. El reporte re-hashea el artefacto y re-deriva el veredicto sin ejecutar Replay; discrepancias rehúsan el reporte. Esto no concede aprobación de trading.

El `oat.criterion` opcional admite `retention-v1` (default) o `distribution-v1`. Este último exige fracción de vecinos con PnL positivo ≥ `min_profitable_fraction` (default 0.8), mediana PnL ≥ `min_median_retention` (default 0.5) por PnL baseline, y P25 > 0; cuantiles empíricos tipo 7. Ambos umbrales están en [0,1]. El reporte muestra los valores re-derivados. Es sensibilidad OAT, no grilla completa.

## Search cost and DSR

Search cost unions historical gate-derived identities with ledger selection identities whose outcome is `ENGINE_ERROR` or absent after a crash. `PASS`, `FAIL`, and `INCONCLUSIVE` ledger rows are represented by their gate results; `not_started` never counts. Across sources and campaigns, matching canonical identity hashes deduplicate; incomplete historical identities retain their existing conservative treatment. Fixed WFO, sensitivity, scenarios, latency and OOS validation runs are reported separately and never enter DSR trials. Dual Replay and identical retries share an identity. Each campaign is labelled `historical` if it has no ledger rows, otherwise `ledger+historical`. The count spans campaigns with the same symbol and overlapping IS windows. The report states: "search cost counts this database only"; cross-database search is not included.

Trial identity is restricted to the YAML content hash (including strategy parameters), evaluated window and candidate economics: capital, leverage, fees and slippage. These economics are retained because different campaign execution settings can define different candidate configurations. The projection is scoped to the campaign symbol; arbitrary producer fields cannot split a trial. Complete hash-bound optimization dispatches use the same identity across optimization phases and subsequent Cribado/Replay/dual validation; historical or interrupted dispatches without a complete configuration retain conservative separate phase identities. Campaigns previously double-counted can now have fewer trials and a less conservative DSR correction. PBO here is a single-configuration proxy and does not consume this trial count; WFO DSR uses its own Optuna count. Only payloads carrying `identity_version: 2` may merge trials; unversioned payloads count on their own (keyed by gate result). Partial configuration remains in the identity; evidence with no configuration is counted separately per gate result. Artifact bytes are hash-checked against the verdict before extracting configuration; changed or missing bytes count as separate unknown evidence. Historical gate evidence is reconstructed from committed results; the dispatch ledger itself records starts before execution.

When spawning sensitivity without an explicit trial count, the driver uses `max(2, ledger trials)`. An explicit override must meet both the ledger count and the DSR minimum of 2; lower values are refused before spawn. This replaces the previous requirement to always provide a count. Every supplied, recovered or freshly generated robustness artifact must echo an integer `overfit_stats.n_trials` of at least 2 and at least the current ledger count at evaluation; otherwise sensitivity returns `ENGINE_ERROR` and cannot pass. Sensitivity stage plans bind the resolved trial count, so a changed count prevents reuse of an older output. Gate details record the echoed count, ledger count and source. The ledger is search accounting, not financial approval; Cribado PnL/WR is never a promotion criterion.


`python scripts/run_campaign.py import-yaml --yaml STRATEGY.yaml --expected-sha256 SHA256 --strategy-id ID --brief BRIEF.json --db EXPLICIT.db` registers exact YAML bytes and a complete `StrategyBrief` JSON request. It does not create or advance a Campaign, mint, evaluate, approve, read market data, or run the driver. The database is always explicit. The version and configuration are separate transactions: if configuration registration fails after version registration, the version exists (it may already have existed); retry with identical inputs. Parameters are kept as requested, including an empty mapping; no parameter approval is implied.

The library-only Python intake `campaign.library.import_strategy_version` accepts a caller-supplied logical strategy identity, exact YAML bytes and their SHA-256. The content hash identifies an immutable version: exact duplicates under the same identity reuse it, while the same bytes under another identity are refused. Changed bytes can form another version under the same identity; no name-based or semantic deduplication is attempted. `CampaignStore` lists identities and version metadata and retrieves hash-checked original bytes. These records confer no approval or financial evidence. `campaign.library.register_strategy_config` persists a validated `StrategyBrief` request snapshot bound to an existing version; `get_strategy_config` and `list_strategy_configs` verify the request identity and YAML version before returning request metadata. Exact version/brief duplicates reuse a configuration; changed requests do not inherit approval. The snapshot is not a resolved runtime configuration or proof of execution. `attach_config_to_candidate`, `get_config_candidate_link` and `list_config_candidate_links` associate a request with an existing campaign candidate, revalidating references in a coherent transaction. A candidate has at most one association; exact repeats are idempotent. A single-link lookup rejects a missing or empty candidate identity with `ValueError`; an unknown valid identity returns `None`. `REQUESTED_UNVERIFIED` means no candidate YAML hash is persisted; `YAML_HASH_MATCH` means only that the persisted hash matches the stored version. Neither proves successful mint, evaluation, fills or approval. Parameter comparison applies only to a top-level YAML parameters mapping after a hash match; absence of that mapping does not prove derivation. The current entry cadence remains 5m, not 15m/1h, regardless of a strategy's timeframe fields.

`python scripts/run_campaign.py create --config-id ID --campaign-id ID --candidate-id ID --ts-ms INTEGER --db EXPLICIT.db` atomically creates an IDEA candidate and REQUESTED_UNVERIFIED link. It does not mint, run gates, execute or grant financial approval. Duplicate identities are refused rather than adopted. Empty parameters remain pending the existing owner checkpoint; explicit parameters retain authoring semantics. The bounded library-bound CLI `run` starts or resumes persisted progress; see [execution](CAMPAIGN_EXECUTION.md).

Smoke and MARKET Cribado reject boolean, missing or non-integer `total_trades` as technical errors, not financial failures. Maker Cribado instead validates the `entry_times` signal list. Reports recheck the linked artifact bytes and activity count; Cribado also checks its minted YAML binding and the recorded result class and signal flag. Missing or inconsistent evidence prevents the report from rendering. Existing zero-count behavior and Replay thresholds remain unchanged.

The revised Campaign coordinator projects parameters from the same staged YAML bytes whose hash it verifies; its existing candidate-specific owner checkpoint continues to bind parameters, YAML, semantic, economics and window hashes. This is not financial approval. Its shared `campaign.pre_mint.advance_pre_mint_step` dispatches only one existing IDEA, static, smoke or semantic step; unsupported states return control without side effects. The caller remains responsible for verified input, candidate creation and approval/mint. This helper does not yet provide orchestration or a CLI. The legacy multi-candidate bundle repair is deferred.

`campaign.library_runner.advance_library_step` resolves an already-created, linked candidate and advances at most one pre-mint transition or mint, then returns control. It uses the candidate's own persisted owner checkpoint, including timestamp zero; an absent checkpoint waits without constructing a driver. It does not infer approval or change the existing mint parameter-derivation gap when YAML has no parameters mapping. The caller supplies the controlled staging root, gate implementations, smoke results and acceptance examples. The staged basename is `campaign_` plus SHA-256 of the JSON-encoded config/campaign/candidate identity tuple, not a raw ID; verified staged bytes feed parsing and mint. Injected gates do not establish productive evidence by themselves. Post-mint states return control without execution. Staging and state transition are not a single filesystem/database transaction, and this API provides no cross-process execution lease; the higher-level execution service composes the loop, bounded smoke and CLI.

## Semantic examples: opt-in UTC-day preparation

`campaign.semantic_inputs.load_semantic_inputs` is a pure preparation API, not an executor. Supply the campaign identity, the hash of already-verified YAML, and an injected examples-file byte reader. It reuses the existing examples loader once and returns `SemanticInputs`: the unchanged `AcceptanceExamplesFile` plus an ordered tuple of `ReplayDayWindow` values. Every window is checked against persisted IS using the existing store guard; no reserved OOS dates are returned or revealed.

This opt-in contract requires ASCII timestamps with explicit `Z`, years 0001–9999, and midnight bounds **`[from, to)`**: the start is included and the end is excluded. For example, `2024-01-01T00:00:00Z` through `2024-01-04T00:00:00Z` produces CLI dates `2024-01-01` through `2024-01-03`, both inclusive. A single day is valid, including the final IS day. Intraday, naive or noncanonical bounds raise `AcceptanceExamplesInvalid`; they are never truncated or widened. Dates outside persisted IS raise the existing `WindowOverlapsReservedOos` without revealing the reserved dates. Loader/hash failures retain their existing exception types.

The original examples are not rewritten into synthetic date-only examples. Existing loader consumers keep their prior contract. This preparation API does not execute Replay; the higher-level execution service composes bounded subprocesses and CLI resumption. It does not change the 5m entry cadence, engine, cache, approvals or financial evidence.

### Opt-in semantic day reproduction

`approval.semantic_reproducer.NautilusReproductionRunner(..., semantic_inputs=plan)` accepts the complete prepared plan, not an arbitrary date override. It rejects foreign YAML, missing/duplicate/reordered associations, altered dates and unknown or changed examples before creating output directories or invoking its executor. The same pure converter checks canonical bounds again without rewriting the original examples. CLI arguments and receipt validation use the same inclusive dates. Each opted-in call has a fresh safe output directory under the explicit output root, preserving the original public example ID without using it as a filename or reusing old receipts. The default runner contract and output naming remain unchanged when this argument is omitted.

A plan is constructible data, not an approval or execution token. The caller must prepare it for the actual campaign and revalidate campaign/link ownership before execution; this adapter has no campaign identity, timeout, cancellation or cross-process lease. Existing subprocess and receipt refusals remain fail-closed. Tests use injected executors, not productive Replay.

The strategy approval CLI admits only a candidate present in the same Campaign database with the exact supplied YAML SHA-256 and a nonterminal post-mint state: `MINTED`, `CRIBADO_PASSED`, `REPLAY_PASSED`, `WFO_PASSED`, `SENSITIVITY_PASSED`, `SCENARIOS_PASSED`, `LATENCY_PASSED`, `OOS_PASSED`, `APPROVED_FOR_PAPER`, `PAPER_PASSED` or `TESTNET_PASSED`. Pre-mint, rejected, terminal and unknown states are refused. Missing databases, missing or mismatched bindings exit 2 before creating a database, operation, receipt or staged file. Staging does not launch or approve a Campaign. `status` and `resume` expose the pending checkpoint ID, kind and subject hash when exactly one exists; multiple pending checkpoints return `AMBIGUOUS_PENDING`, list their IDs and kinds, and request `resolve_ambiguity` instead of approval. Neither waiting case advances anything. `resume` returns a committed terminal receipt unchanged, executes one real step when runtime inputs are available, and otherwise reports `BLOCKED`.

For `start`, supply `--strategy-name` as a single portable filename without the `.yaml` extension. Path separators, Windows reserved names and invalid filename characters are rejected, as are symlink destinations. An unsafe target returns exit code 2 with `unsafe strategy artifact` on stderr before approval state is created. A YAML hash mismatch also exits 2 before state creation, with `YAML hash does not match staged candidate` on stderr. The results root must be controlled by the operator and not modified concurrently by untrusted processes.


## Contención de procesos Windows (primitiva interna)

`approval.windows_process.WindowsJobProcess` contiene únicamente los procesos que crea: un wrapper Python aislado espera hasta quedar asignado a un Job Object no heredable con kill-on-close; recién entonces lanza el comando, sin shell ni breakaway. El wrapper usa la imagen real del intérprete actual (`GetModuleFileNameW`), no el redirector del venv que podría crear un hijo antes de la asignación; el ejecutable solicitado para el payload se conserva. No es un sandbox, otro job manager, una aprobación ni un lease entre procesos.

Exige `run_timeout_s` y `cleanup_timeout_s` finitos y positivos, sin defaults. `wait()` espera el árbol completo y aplica el plazo desde la liberación del comando; `terminate()`/`close()` solicitan terminación y esperan dentro del presupuesto de limpieza. No existe watchdog autónomo: el caller debe llamar `wait()` o `close()`; creación/asignación nativas no tienen garantía hard-real-time. La incertidumbre de limpieza se informa como `ProcessCleanupError`: llamadas posteriores a `wait()`/`poll()`/`terminate()`/`close()` y la salida del contexto relanzan el mismo error, incluso si el handle ya se cerró; no reintentan operaciones nativas ni confirman la muerte del árbol. Los streams se heredan o se redirigen a archivos del caller; `PIPE` para captura se rechaza, evitando esperar EOF de descendientes.

El watchdog de Campaign es independiente del watchdog de proceso anterior: `run_campaign.py watchdog` evalúa bajo demanda leases y deadlines, registra episodios y nunca recupera ni relanza. Con la política CLI actual sin umbral de heartbeat ni budgets por etapa, informa incertidumbre en vez de inventar límites. `events` y el endpoint de observabilidad exponen historial y alertas registradas; sin polling no hay detección en tiempo real. Ver [runbook](CAMPAIGN_OPERATOR_RUNBOOK.md).

El PID identifica el wrapper propio, no necesariamente el CLI interno. Plataformas distintas de Windows fallan antes de lanzar procesos. La prueba usa únicamente procesos Python sintéticos; no certifica Replay, señales, dinero ni recuperación tras reinicio del controlador. El adaptador sync descrito abajo reutiliza esta primitiva. La composición actual usa procesos acotados y claims persistidos; ver [execution](CAMPAIGN_EXECUTION.md).

### Callback síncrono acotado para reproducción semántica

`approval.bounded_subprocess.BoundedSubprocessRunner(run_timeout_s=..., cleanup_timeout_s=...)` se puede inyectar como `run_process` de `NautilusReproductionRunner`. Ambos presupuestos son obligatorios, finitos y positivos. Acepta exclusivamente el contrato actual `text=True, capture_output=True, check=False`; otras opciones se rechazan antes de crear capturas o lanzar procesos. No reemplaza el executor por defecto ni ejecuta campañas al construirse.

Captura stdout/stderr en archivos temporales propios, espera el árbol y cierra su contención antes de devolver `subprocess.CompletedProcess`. Conserva argumentos/código de salida, incluso no-cero; decodifica con el encoding por defecto y saltos universales, como `subprocess.run(text=True)`. Los archivos se cierran también ante errores. Propaga el timeout o la incertidumbre de limpieza sin traducirlos a éxito, sin retries y sin adjuntar salida parcial al timeout. Sólo Windows; no hay fallback sin contención. El plazo limita al proceso, no a la posterior lectura/decodificación; no se impone aquí un límite de bytes capturados.

No concede aprobación, propiedad persistida ni un lease. La prueba de integración utiliza un CLI sintético y recibos temporales ligados al YAML/ventana: no es un Replay productivo ni evidencia financiera.


### Recovering interrupted bundle screening

An expired screening claim is not proof that a subprocess or thread stopped. Automatic
recovery requires the original and replacement workflows to declare
`screening_in_process=True`, an expired lease, and proof the original process identity
is gone. The default is false; never declare this for a runner that can leave work outside
its process. Unknown or inaccessible identities fail closed.

After independently verifying that **all** screening work, including children, has stopped,
an operator can run `python scripts/run_codex_strategy_approval.py --db <db> --results-root
<results-root> release-screening --operation-id <id> --confirm-no-screening`. The command
refuses a live or unprobeable recorded owner; legacy claims without an owner require the
same explicit confirmation. The release and proof receipt are committed atomically.
