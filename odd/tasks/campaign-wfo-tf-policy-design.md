# Diseño para aprobación: política WFO por timeframe

Estado: **propuesta, sin implementar**. B6, S1 y decisiones L6–L7 de
`odd/tasks/campaign-mt5-master-backlog.md`. No certifica edge ni autoriza trading.

## Referencia y base Flow

- `odd/tasks/rtb-mt5-pipeline-gap.md` P1 describe selección por train y
  validación forward; `campaign-true-wfo-design.md` documenta el resolver MT5
  classic: objetivo 6/5/3 folds según TF, mínimo 230 días por fold; true usa
  cuatro ventanas anchored de 545 + 4×182 días. La ruta externa solicitada
  `C:/Users/Administrator/Desktop/RTB-MT5 walkforward/policy.py` no fue accesible;
  estos datos son referencia secundaria, no inspección directa del archivo.
- Flow standalone: 3 folds rolling, IS bruto 10, forward 5, purge 1, embargo 1
  días calendario (`scripts/run_wfo_nautilus.py:94-102`). El generador resta
  purge del IS y avanza por forward (`purged_folds.py:51-160`). True WFO usa
  3 folds, IS bruto `10 + purge`, forward 5 (`campaign/true_wfo.py:13-15`).
  El gate fixed admite `accept_wfo_warning` y concentración opcional
  (`campaign/driver.py:228,472-488`); no son geometría.

## Política candidata `btc-wfo-tf-v1`

La conversión de referencia **230 días bursátiles × 7/5 = 322 días
calendario** preserva aproximadamente el número de semanas, no el número de
sesiones ni de barras: BTC opera 24/7. MT5 no suministra una calibración BTC.
Los horizontes siguientes son fracciones explícitamente propuestas de esos
322 días (aproximadamente 1/7, 2/7 y 4/7), redondeadas a días; no se atribuyen
al código MT5. Todas las filas usan rolling, purge=1 y embargo=1 días.

| TF | folds | IS bruto / efectivo | forward / stride | barras teóricas IS efectivo / forward | mínimo IS campaña |
|---|---:|---:|---:|---:|---:|
| 5m | 6 | 46 / 45 d | 14 d | 12.960 / 4.032 | 131 d |
| 15m | 5 | 92 / 91 d | 28 d | 8.736 / 2.688 | 233 d |
| 1h | 3 | 184 / 183 d | 56 d | 4.392 / 1.344 | 353 d |

Barras teóricas = días × 288/96/24, sin afirmar disponibilidad. El mínimo es
`IS bruto + embargo + folds × forward`, inclusivo; purge ya está dentro del
IS bruto. El OOS final reservado y cualquier warmup previo se agregan fuera de
ese mínimo. Son ventanas más costosas que Flow actual y pueden no caber en el
histórico disponible. El resolver devuelve geometría, versión y thresholds
existentes del gate/report, incluida política WARNING y concentración explícita;
no importa thresholds MT5 ni los afloja. No modificar defaults de WARNING,
concentración, DSR ni severidad dual. Para TF distinto usar geometría Flow actual
3/10/5/1/1 con thresholds existentes y etiqueta de fallback; no fingir que es
una fila calibrada. TF ausente o ambiguo requiere elección explícita.

## Creación, pin y consumo

- Resolver puro recibe TF, versión y modo y devuelve el objeto completo; la UI
  recomienda la fila y muestra fechas, conteo de barras, costos estimados,
  fallback y cobertura, sin ejecutar ni observar resultados de OOS. Comprobar
  la geometría con el generador real y los límites inclusivos.
- Antes de recomendar como disponible, verificar cobertura local continua de
  aggTrades para todos los segmentos Replay y warmup requerido; verificar por
  contenido Cribado para las ventanas train que lo usan, no el estimado por
  nombre. Separar el OOS final reservado: ningún train/forward lo toca y su
  duración se suma al histórico requerido. Informar gaps y origen; cobertura
  desconocida o insuficiente no se presenta como suficiente ni fabrica datos.
- Operador puede sobrescribir geometría con motivo no vacío, validar límites,
  fechas y presupuesto y registrar valores originales, efectivos y motivo.
  Un override no elude cobertura, OOS, integridad ni gates. La recomendación
  no modifica silenciosamente una campaña ya creada.
- Congelar en creación un documento canónico con versión, TF, modo, geometría,
  thresholds, decisión/override, motivo, límites IS/OOS y evidencia de
  cobertura; hash ligado al plan, stage runs y evidencia de ambos modelos.
  Verificación rederiva y rechaza hashes/versiones desconocidas o alteradas;
  cambios posteriores requieren nueva campaña, no mutación histórica. Campañas
  existentes conservan comportamiento y verificación histórica.
- L6 de `campaign-true-wfo.md` sobre geometría fija sigue vigente: fixed WFO
  conserva default actual salvo aplicación explícita del pin de política al
  fixed gate. True WFO usa su geometría actual salvo pin explícito aplicable;
  cuando se aplique, generalizar también presupuesto y validación de folds, no
  solo argumentos. Nunca usar OOS final para selección. Ambos modelos reciben
  el mismo plan y sus verdicts existentes se combinan sin relajarlos.

## Pruebas y riesgos

Pruebas futuras: tabla y fallback; fechas inclusivas y conteos de barras;
bordes de cobertura, huecos, warmup y OOS reservado; TF ambiguo; override con
motivo; pin inmutable y tampering; campañas antiguas; fixed/true explícitos,
presupuesto recalculado y par dual; thresholds y rechazo de gates preservados.

Riesgos: duraciones y folds no calibrados, régimen BTC no estacionario, costos
altos y posible falta de datos; purge/embargo por días no garantizan que un
trade cierre antes de forward. Medir holding y calibrar con evidencia antes de
prometer aislamiento estadístico. No tocar superficie hasheada de Cribado ni
cambiar gates; cualquier necesidad de hacerlo exige autorización separada.
