# Plan A/B del Generador

El corpus `scripts/generator_ab_corpus/briefs_v1.json` fija 12 briefs (6 LONG y 6 SHORT), la ventana 2026-07-25 a 2026-08-05 y su hash SHA-256 sobre JSON UTF-8 canónico (`sort_keys`, separadores compactos, `ensure_ascii=False`). Cada par usa el mismo brief y restricciones; uno prueba contradicción y otro rangos ajustados. Modelo DeepSeek V4.1 Flash, temperatura 0,7 explícita, ocho iteraciones máximas, memoria apagada y presupuesto de USD 0,15 por run por defecto.

- Experimento 1: classic v1 frente a classic v2, dos repeticiones: 48 runs, máximo 384 iteraciones.
- Experimento 2: milestone frente al paquete classic+V3, una repetición: 24 runs, máximo 192 iteraciones. No atribuye efectos a funciones individuales: eso requiere ablaciones.

Ejemplo de plan sin HTTP: `python scripts/generator_ab.py --experiment exp1 --dry-plan --out <directorio>`.
Cuando el owner autorice runs reales y Lab esté libre: `python scripts/generator_ab.py --experiment exp1 --base-url http://127.0.0.1:8001 --out <directorio> --max-total-usd 6`. `--max-run-usd` cambia el presupuesto uniforme por run. Cada inicio verifica preflight; no se inicia otro mientras el anterior no termina, incluso durante Replay propio del milestone. El límite reserva el presupuesto del próximo run, pero el proveedor puede exceder su presupuesto intrarun: no es una garantía de facturación dura. Los resultados y el hash permiten reanudar: `launched` guarda el run_id antes del polling y se vuelve a consultar sin relanzar. Un run no encontrado se marca `launch_failed`; `--retry-failed` permite un nuevo intento explícito. Si la solicitud de inicio queda interrumpida antes de recibir el run_id, permanece `launching` y exige reconciliación manual: puede haber arrancado y consumido presupuesto. No compartir directorio entre operadores concurrentes.

Estimación: hasta USD 7,20 para exp1 y USD 3,60 para exp2 según topes por run; el tope global por defecto de USD 6 puede detenerlos antes. El costo real y duración son variables; milestone puede tardar muchas horas por sus Replay acotados. El harness no ejecuta Replay por cuenta propia.

El denominador de iteraciones es el número de filas devueltas por la API. `valid_final` cuenta outcomes `pass`, `fail_fitness`, `fail_backtest`, `duplicate` y `skipped`, tras reintentos; no afirma validez al primer intento. `first_pass_valid` es desconocido salvo evidencia explícita expuesta para todas las filas. Llegar a Cribado cuenta `pass`, `fail_fitness` y `fail_backtest`; su porcentaje divide por todas las filas. Las candidatas usan exclusivamente `screening_evidence.activity_gate.verdict=candidate`, incluso si el prefiltro financiero rechazó después; evidencia ausente implica `unknown`, no PnL ni WR. Los rechazos se agrupan por capa; la diversidad usa huellas de tesis. El proxy de exits copiados divide los YAML de las iteraciones que alcanzaron Cribado, y es desconocido si falta alguno; el numerador cuenta los cuyo exit efectivo coincide con stop 0,4 % desde entrada, TP1 RR 2,5, cierre TP1 100 %, máximo 14.400 s y trailing desactivado; se usa la resolución de precedencia y defaults del validador de rangos. Ausencia de evidencia se informa como `unknown`, nunca como cero.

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

Cada brief usa el promedio de sus repeticiones. Un brief con alguna métrica requerida `unknown` queda excluido. Con menos de 10 briefs utilizables de 12, el veredicto es **inconcluso**. El resumen también informa el signo brief por brief (`better`/`tie`/`worse` en candidatas) por transparencia, pero no exige que gane cada brief: muchos briefs empatan en 0 rechazos por rangos.

No se cambian defaults automáticamente.

**Reanudación:** cada run lleva el label único `ab:<manifest8>:<experimento>:<brief>:<brazo>:<repetición>`. Si se corta el POST de lanzamiento, al retomar se busca ese label en los runs recientes. Si aparece, se sigue ese run; si no, queda `launch_failed` (`not_created`) y solo se relanza con `--retry-failed`. Si el servidor responde con error, queda `launch_failed` (`http_<código>`).

Limitaciones: LLM estocástico; deduplicación e historial de DB compartida pueden sesgar resultados pese al orden alternado; Cribado aproxima exits y no valida PnL/WR. Replay no es criterio de comparación. El costo por run suma `cost_usd` de cada iteración; si falta algún importe es `unknown` y detiene nuevos lanzamientos. Tokens suman `tokens_in` + `tokens_out`; los cocientes dividen el costo o tokens del run entero por YAML final válido o candidata de actividad, respectivamente. Costos, tokens, huellas y configuración del prompt pueden ser desconocidos cuando la API no expone evidencia completa.
