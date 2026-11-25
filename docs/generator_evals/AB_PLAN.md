# Plan A/B del Generador

El corpus `scripts/generator_ab_corpus/briefs_v1.json` fija 12 briefs (6 LONG y 6 SHORT), la ventana 2026-07-25 a 2026-08-05 y su hash SHA-256 sobre JSON UTF-8 canónico (`sort_keys`, separadores compactos, `ensure_ascii=False`). Cada par usa el mismo brief y restricciones; uno prueba contradicción y otro rangos ajustados. Modelo DeepSeek V4.1 Flash, temperatura 0,7 explícita, ocho iteraciones máximas, memoria apagada y presupuesto de USD 0,15 por run por defecto.

- Experimento 1: classic v1 frente a classic v2, dos repeticiones: 48 runs, máximo 384 iteraciones.
- Experimento 2: milestone frente al paquete classic+V3, una repetición: 24 runs, máximo 192 iteraciones. No atribuye efectos a funciones individuales: eso requiere ablaciones.

Ejemplo de plan sin HTTP: `python scripts/generator_ab.py --experiment exp1 --dry-plan --out <directorio>`.
Cuando el owner autorice runs reales y Lab esté libre: `python scripts/generator_ab.py --experiment exp1 --base-url http://127.0.0.1:8001 --out <directorio> --max-total-usd 6`. `--max-run-usd` cambia el presupuesto uniforme por run. Cada inicio verifica preflight; no se inicia otro mientras el anterior no termina, incluso durante Replay propio del milestone. El límite reserva el presupuesto del próximo run más `--reserve-margin-usd` (USD 0,10 por defecto), para exceso de la última iteración o reparación; el proveedor aún puede exceder esa reserva, que no garantiza un límite duro de facturación. Los resultados y el hash permiten reanudar: `launched` guarda el run_id antes del polling y se vuelve a consultar sin relanzar. Si un run ya lanzado desaparece (404), queda marcado `lost`: nunca se relanza, ni siquiera con `--retry-failed`, y como su gasto queda desconocido no se lanza ningún run más. `--retry-failed` solo reintenta rechazos definitivos del servidor (HTTP 4xx), que prueban que no se creó ningún run. Un timeout, un 5xx o un `not_created` pueden haber creado el run más tarde. Esos nunca se reintentan solos y quedan para revisión manual en el journal. Mientras cualquier otra clave del journal siga sin resolverse (en curso, en el Replay de milestone o con un lanzamiento ambiguo), no se lanza nada nuevo.

Para compartir un único tope, poné el journal original y los reintentos en directorios hermanos bajo el mismo directorio padre y usá el mismo `--max-total-usd`. La CLI suma el gasto de esos journals sin reescribirlos; un run hermano sin resolver o un costo desconocido sin estimación impide lanzar otro. `.generator-ab-budget.lock` serializa los CLI que comparten ese padre, y `.lock` protege cada `--out`. Si una invocación se cortó, borrá su lock solo si confirmaste que no hay otra activa. Cada evento se escribe con `fsync`.

`--only S05:milestone` se puede repetir; todos los selectores deben coincidir con el plan. El informe filtrado se guarda como `summary.only.json` y `summary.only.md`, sin tocar `summary.json` ni `summary.md`. Un timeout de reparación semántica sin uso reportado deja el costo real como desconocido; su estimación se suma al gasto conocido solo para decidir si se puede lanzar otro run. La estimación no es facturación ni una cota garantizada.

Los registros heredados de versiones anteriores sin `launching_at` tampoco se reintentan nunca. Hay un caso en classic en que el servidor responde 409 después de guardar la fila: la reserva del worker falla antes de lanzarlo, así que esa fila queda sin worker y sin gasto. Reintentarla no duplica ningún gasto.

**Riesgos residuales aceptados** (fuera del control del script, documentados por la verificación independiente):
- Usar `--base-url` contra el Lab directo, nunca detrás de un proxy: un 4xx de un intermediario podría no ser definitivo.
- La durabilidad de la entrada de directorio de un journal recién creado ante un corte de energía depende del sistema de archivos (NTFS registra los metadatos en su journal).
- Si se borra a mano un `.lock` que está en uso, se rompe la serialización.
- Si el Lab arranca un Replay pero falla al arrancar su vigilante, el script puede considerar terminado un milestone cuyo Replay sigue activo. Es un bug del Lab, no del harness.

**Limitaciones aceptadas:** no se soporta usar dos `--out` distintos al mismo tiempo, retroceder el reloj del sistema durante el experimento, ni borrar runs a mano mientras el experimento corre. La reconciliación consulta los últimos 100 runs, que es el máximo de la API.

**Advertencia sobre el tope:** `--max-total-usd` es una cota conservadora, no una garantía de facturación. Con contabilidad completa, como mucho el último run puede superar su reserva. Los reintentos del proveedor sin uso reportado tampoco quedan acotados. Fijá el tope por debajo de lo que estás dispuesto a gastar. Ante un fallo de POST se reconcilia inmediatamente por label; si no se puede demostrar la cobertura del historial o hay múltiples matches, exige reconciliación manual. No compartir directorio entre operadores concurrentes.

Estimación: hasta USD 7,20 para exp1 y USD 3,60 para exp2 según topes por run; el tope global por defecto de USD 6 puede detenerlos antes. El costo real y duración son variables; milestone puede tardar muchas horas por sus Replay acotados. El harness no ejecuta Replay por cuenta propia.

El denominador de iteraciones es el número de filas devueltas por la API. `valid_final` cuenta outcomes `pass`, `fail_fitness`, `fail_backtest`, `duplicate` y `skipped`, tras reintentos; no afirma validez al primer intento. `first_pass_valid` es desconocido salvo evidencia explícita expuesta para todas las filas. Llegar a Cribado cuenta `pass`, `fail_fitness` y `fail_backtest` solo sin capa de rechazo; su porcentaje divide por todas las filas. Las candidatas usan exclusivamente `screening_evidence.activity_gate.verdict=candidate`, incluso si el prefiltro financiero rechazó después; evidencia ausente implica `unknown`, no PnL ni WR. Los rechazos se agrupan por capa; la diversidad usa huellas de tesis. El proxy de exits copiados divide los YAML de las iteraciones que alcanzaron Cribado, y es desconocido si falta alguno; el numerador cuenta los cuyo exit efectivo coincide con stop 0,4 % desde entrada, TP1 RR 2,5, cierre TP1 100 %, máximo 14.400 s y trailing desactivado; se usa la resolución de precedencia y defaults del validador de rangos. Ausencia de evidencia se informa como `unknown`, nunca como cero.

Regla preregistrada, evaluada sobre los totales pareados de los briefs utilizables:

- **Experimento 1:** v2 pasa si cumple las cuatro condiciones:
  - candidatas del Cribado ≥ 90 % de las de v1;
  - diversidad ≥ la de v1;
  - menos rechazos por rangos de salida que v1;
  - un proxy de exits copiados menor que el de v1.
- **Experimento 2:** el paquete V3 pasa si cumple las tres condiciones:
  - más candidatas que milestone;
  - más diversidad que milestone;
  - un costo ≤ 1,5 veces el de milestone.

Cada brief usa el promedio de sus repeticiones. Si cualquiera de los 12 briefs tiene alguna métrica requerida `unknown`, el veredicto es **inconcluso**; de lo contrario se usan los totales pareados de los 12. El resumen también informa el signo brief por brief (`better`/`tie`/`worse` en candidatas) por transparencia, pero no exige que gane cada brief: muchos briefs empatan en 0 rechazos por rangos.

No se cambian defaults automáticamente.

## Experimento 3 — comparación descriptiva de modelos

El mismo corpus de 12 briefs se ejecuta una vez por brazo, con orden intercalado y primer brazo rotativo: 60 runs, hasta 480 iteraciones. Todos usan classic, prompt v1, temperatura 0,7 solicitada explícitamente y memoria apagada. Los modelos y presupuestos por run, calculados del catálogo con 8 × 2 llamadas × (16.000 tokens de entrada + 8.192 de salida) × precios y margen del 25 %, redondeados hacia arriba al centavo, son:

| Brazo | Proveedor / modelo | USD por run |
|---|---|---:|
| zen_deepseek | opencode_zen / deepseek-v4.1-flash | 0,30 |
| openai_sol | openai / gpt-6.1-sol | 2,28 |
| claude_sonnet | anthropic / claude-sonnet-5-5 | 2,28 |
| claude_haiku | anthropic / claude-haiku-5-5 | 0,12 |
| claude_opus | anthropic / claude-opus-5-5 | 4,56 |

La suma presupuestada es USD 114,48; con la reserva adicional predeterminada de USD 0,10 por run, la estimación reservada es USD 120,48. Estos presupuestos son reservas conservadoras para el lanzamiento, no costos esperados. Son estimaciones, no garantías de facturación ni de que las ocho iteraciones quepan si el consumo real supera los supuestos. El tope global sigue siendo configurable y por defecto USD 6; `--max-run-usd` solo aplica a exp1/exp2. El preflight verifica cada proveedor y modelo antes del lanzamiento. Antes de Exp3, los tres Claude directos requieren una prueba real exitosa. La API de Anthropic rechazó `temperature` en el smoke; el catálogo marca `supports_temperature: false` para Claude Sonnet, Haiku y Opus 5.5 directos. Tampoco se envía en gpt-6.1-sol. Solo DeepSeek en Zen usa la temperatura fijada; esta diferencia limita la atribución de los resultados a un modelo por sí solo.

El resumen es descriptivo: totales y promedios por brief de candidatas, diversidad, YAML finales válidos, rechazos por capa, exit_bounds, costo y costo por válido/candidata; muestra ranking de candidatas por brief. No hay regla de aprobación ni cambio de defaults. Métricas sin evidencia son `unknown`.

### Exp3b — modelos adicionales (pedido del owner, 2026-11-23)

Mismo corpus, mismas reglas y métricas descriptivas que exp3, como tanda separada (`--experiment exp3b`, 48 runs): `openai_sol62` (OpenAI `gpt-6.2-sol`, US$ 2,28 por run), `openai_terra` (OpenAI `gpt-6.1-terra`, US$ 1,14), `zen_glm53` (Zen `glm-5.3`, US$ 3,34) y `zen_glm53_flash` (Zen `glm-5.3-flash`, US$ 0,38). Los dos GLM razonan más de 8192 tokens de salida antes de escribir el YAML (smoke 2026-11-23: `finish_reason=length` en todas las llamadas), así que, con aprobación del owner, solo esos brazos usan `max_tokens` 32768 y su reserva se calcula con ese límite. Es una diferencia de condición respecto del resto de los modelos y hay que leerla así. Los presupuestos son la misma reserva conservadora de exp3. Se compara contra exp3 porque usa los mismos briefs, la misma ventana y las mismas reglas, pero corre en otro momento; tomarlo en cuenta al leer diferencias chicas. gpt-6.2-sol no acepta reasoning effort `none` (la app no lo envía) y, como gpt-6.1-sol, no recibe temperatura.

**Fallo de proveedor (todos los experimentos):** cada run envía `provider_fallback: "none"`. Cuando el iterador detecta créditos o cuota agotados (Zen, OpenAI `insufficient_quota` o Anthropic con saldo bajo), corta el run enseguida con `provider_unavailable`. Lo mismo pasa tras 3 errores de proveedor seguidos. Si el run termina con `provider_unavailable`, se registra `provider_failure: true` y no se lanza nada más, incluso al reanudar. Un `fail_provider` aislado del que el run se recuperó (por ejemplo, un timeout) no frena el experimento. En exp1 y exp3, `target_passed` vale 8 para que ningún run termine antes de sus 8 iteraciones. En exp2 queda en 3 en ambos carriles. Las métricas para el veredicto de exp1/exp2 quedan desconocidas y el resultado es inconcluso.

**Reanudación:** `session.json` guarda un nonce único por directorio; se rehúsa reanudar resultados sin ese archivo. Cada label es `ab:<nonce8>:<manifest8>:<experimento>:<brief>:<brazo>:<repetición>`. Ante cualquier fallo del POST se buscan hasta 200 runs recientes desde 120 segundos antes de `launching_at`. Un match se reanuda; ninguno queda `launch_failed` (`http_<código>` o `transport`); historial insuficiente o matches múltiples requieren reconciliación manual. Un `launching` interrumpido se reconcilia al reanudar; sin match queda `not_created` y solo se relanza con `--retry-failed`.

Limitaciones: LLM estocástico; deduplicación e historial de DB compartida pueden sesgar resultados pese al orden alternado; Cribado aproxima exits y no valida PnL/WR. Replay no es criterio de comparación. El costo por run suma `cost_usd` de cada iteración; si falta algún importe es `unknown` y detiene nuevos lanzamientos. Tokens suman `tokens_in` + `tokens_out`; los cocientes dividen el costo o tokens del run entero por YAML final válido o candidata de actividad, respectivamente. Costos, tokens, huellas y configuración del prompt pueden ser desconocidos cuando la API no expone evidencia completa.
