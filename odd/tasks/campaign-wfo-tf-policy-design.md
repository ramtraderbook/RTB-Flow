# Diseño para aprobación: política WFO por timeframe

Estado: **propuesta, sin implementar**. B6, S1 y decisiones L6–L7 de
`odd/tasks/campaign-mt5-master-backlog.md`. No certifica edge ni autoriza trading.

## Referencia y base Flow

- `odd/tasks/rtb-mt5-pipeline-gap.md` P1 describe selección por train y
  validación forward; `campaign-true-wfo-design.md` documenta el resolver MT5
  classic: mínimo 230 días por fold; true usa cuatro ventanas anchored de
  545 + 4×182 días. La ruta externa solicitada no fue accesible en esta sesión;
  los objetivos 6/6/5 son los valores suministrados por el owner, no una
  inspección directa del archivo.
- Flow standalone: 3 folds rolling, IS bruto 10, forward 5, purge 1, embargo 1
  días calendario (`scripts/run_wfo_nautilus.py:94-102`). El generador resta
  purge del IS y avanza por forward (`purged_folds.py:51-160`). True WFO usa
  3 folds, IS bruto `10 + purge`, forward 5 (`campaign/true_wfo.py:13-15`).
  El gate fixed admite `accept_wfo_warning` y concentración opcional
  (`campaign/driver.py:228,472-488`); no son geometría.

## Política candidata `btc-wfo-tf-v1`

L10 reemplaza la tabla fija: MT5 usa folds de 230 días, pero no aporta
calibración BTC. Los objetivos suministrados por el owner son 6/6/5 folds
para 5m/15m/1h. `usable_IS_days` cuenta días calendario consecutivos dentro
de la intersección de la ventana IS congelada y cobertura validada de OI,
aggTrades y, para el tramo Cribado, cache validado por contenido. Ante huecos
se usa un tramo continuo explícito, nunca se suman días separados; el OOS
final reservado queda fuera y warmup se verifica por separado.

| TF | objetivo | min_fold_days | forward mínimo |
|---|---:|---:|---:|
| 5m | 6 | 10 | 3 días |
| 15m | 6 | 16 | 5 días |
| 1h | 5 | 31 | 10 días |

Estos mínimos son **provisionales**: 3/5/10 días aportan respectivamente
864/480/240 barras forward teóricas en mercado 24/7, sin prometer actividad,
independencia estadística ni edge. Se recalibrarán con mayor historia OI.
`folds = min(target_TF, floor(usable_IS_days / min_fold_days_TF))`;
`forward = floor((usable_IS_days - 1) / (folds + 2))`, `IS bruto = 2 ×
forward`, rolling, purge=1, embargo=1, stride=forward. Así `IS bruto +
embargo + folds × forward <= usable_IS_days`; purge está dentro del IS bruto.
Si no cabe ni un fold mínimo, usar la geometría Flow etiquetada fallback
3×10/5, purge 1, embargo 1, sin afirmar que esta cabrá o que la cobertura es
suficiente. TF distinto también usa fallback; TF ausente o ambiguo exige
selección explícita. Desconocimiento o huecos de cobertura no autorizan a
fabricar historia. El resolver conserva thresholds existentes del gate/report,
WARNING y concentración; no importa thresholds MT5 ni relaja severidad dual.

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
  fixed gate. True WFO conserva su geometría actual; esta política no la modifica.
  Nunca usar OOS final para selección. Ambos modelos reciben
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
