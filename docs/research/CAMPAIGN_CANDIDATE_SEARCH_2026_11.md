# Búsqueda de candidatas para Campaign — noviembre 2026

**Resultado:** ninguna de las 7 candidatas que llegaron a Replay superó el Replay
Nautilus fresco con PnL neto positivo después de costos en todos sus tramos. No se
pidió ni se registró aprobación de parámetros, no se acuñó ninguna candidata y
no se puntuó ningún holdout reservado.

Este registro existe para dos cosas: que nadie vuelva a probar estas hipótesis
como si fueran nuevas, y que una Campaign futura pueda declarar el **costo de
búsqueda** sobre los mismos datos (BTCUSDT, julio–agosto 2026).

## Reglas comunes

- Investigación offline sobre BTCUSDT, capital virtual 5.000 USDT, leverage 1,
  taker 0,055%, maker 0,020% y haircut de 0,01% por lado. No hubo órdenes,
  proveedores pagos ni cambios en la superficie hasheada del caché.
- Cada cohorte se preinscribió antes de ver resultados: YAML congelado por SHA-256,
  ventanas disjuntas, umbrales y presupuesto. Ningún YAML rechazado se retocó.
- El **Cribado** se usó solo para medir actividad: entradas distintas, días activos
  y saturación del cupo diario. Nunca se usaron su PnL ni su WR.
- Una candidata solo era elegible si pasaba el **Replay fresco** `nautilus_trade_fill`,
  sin caché, con resultado `VALIDATED`. También debía reconciliar el ledger y el
  equity, verificar muestras de fills contra aggTrades y cerrar con PnL positivo
  después del haircut.
- Las cohortes de dos tramos exigían pasar **ambos** de forma independiente. El
  tramo B solo corría si pasaba el A.

## Resultado por cohorte

| # | Hipótesis (YAML) | Ventana nativa | Entradas | Neto tras haircut | Veredicto |
|---|---|---|---:|---:|---|
| 1 | VWAP reclaim long 5m (`0d6daf60…`) | 2026-08-03 → 09-01 | 41 | −14,20 USDT | Rechazada |
| 2 | Short por longs atrapados + delta 5m < 0 (`e4ccbf60…`) | 2026-08-03 → 09-01 | 120 | −64,35 USDT | Rechazada |
| 3 | Long en calma VPIN + delta 5m (`b4c0d764…`) | 2026-08-03 → 08-09 | 70 | −27,50 USDT | Rechazada; no corrió B |
| 4 | Absorción extrema long (`1dd0e913…`) | 2026-05-18 → 05-24 | 2 | −2,93 USDT | No admisible: `EXPERIMENTAL` |
| 5 | Cuatro reglas de tendencia (pullback RSI/MACD, presión DI) | — | 0 en Cribado | — | Sin finalistas |
| 6a | Short por divergencia CVD 15m + estocástico alto (`4eae3ec0…`) | A 2026-08-01 → 08-07 / B 2026-08-12 → 08-18 | 8 / 7 | +0,86 / −3,19 USDT | Rechazada en B |
| 6b | Short por sobrecompra + flujo vendedor 5m (`52b3c743…`) | A 2026-08-01 → 08-07 | 8 | −3,90 USDT | Rechazada; no corrió B |
| 7 | Short contra squeeze de liquidaciones 15m + estocástico 1h alto (`ca2b1c56…`) | A 2026-09-18 → 09-24 | 1 | +1,72 USDT | Rechazada por actividad; no corrió B |

### Qué se aprendió de cada rechazo

1. **VWAP reclaim.** Bruto +2,51 USDT contra 14,11 de comisiones. La auditoría
   reconcilió los 41 trades y los 4 primeros toques de bracket.
2. **Longs atrapados.** WR 20%, PF 0,12; 97 de 120 salidas fueron por tiempo
   máximo. El Cribado marcó 4 entradas por día en los 30 días: mucha actividad
   no implica ventaja.
3. **VPIN.** Bruto de 0,76 bps por trade contra unos 12,97 bps de comisiones y
   haircut sobre el nocional. Reglas de alta rotación con movimientos chicos no
   cubren el costo.
4. **Absorción + `value_area_state_4h`.** El Cribado calcula la clave, pero el
   planner del Replay nativo no la mapea, y además faltaba OI en mayo–junio. El
   Replay terminó `EXPERIMENTAL`: no sirve ni para aprobar ni para rechazar
   económicamente. El owner decidió diferir el arreglo (ver
   [tiers](../BACKTEST_INDICATOR_TIERS.md)). Se consumió 1 Replay del tope de 6.
5. **Tendencia.** Los cuatro planes nativos eran válidos y el OI estaba completo,
   pero el clasificador de contexto marcó 1.535 snapshots `RANGE`, 385
   `TRANSITION`, 96 `TRENDING_BULLISH` y 0 `TRENDING_BEARISH`. Los shorts nunca
   fueron admitidos, y los longs no cumplieron sus condiciones en las 96 barras
   alcistas.
6. **Reversión en rango/transición.** Cuatro reglas con `allowed_market_modes:
   [RANGE, TRANSITION]`; pasaron actividad dos shorts. La divergencia CVD ganó en
   A (bruto +4,04, neto +0,86 con 6 de 6 muestras de cinta resueltas) y perdió en B
   (bruto −0,47, neto −3,19). La de sobrecompra perdió en A (neto −3,90). Con
   7–8 trades por tramo, un tramo positivo aislado no es evidencia de ventaja.
7. **Septiembre–octubre.** Ventana sin puntuar, con régimen más equilibrado:
   44% `RANGE`, 29% `TRANSITION`, 17% bajista y 11% alcista. Se probaron dos
   reversiones tras liquidaciones extremas y dos acumulaciones de OI a favor de
   tendencia; solo una superó actividad (7 entradas en 6 días). En A hizo un único
   trade (+1,72 USDT) y no alcanzó el mínimo de 3 entradas en 2 días.
   `oi_percentile_24h` mostró valores entre −9,5 y 115, fuera de su rango
   declarado de 0 a 100: no usarla hasta revisar el actor.

## Presupuesto de Replays

El owner autorizó hasta 6 Replays frescos para la búsqueda en datos anteriores.
Se usaron 4: uno `EXPERIMENTAL` en la cohorte 4 y tres en la 6. La cohorte 5 no
generó finalistas y no consumió llamadas. Para septiembre–octubre autorizó
hasta 4 Replays nuevos: se usó 1 y quedan 3.

## Generador LLM y primera Campaign real (2026-11-29/30)

- **Campaign operativa** `cvd_short_ops_20261129` con el short CVD (6a), aprobada por el owner: pasó static, smoke, semántica, Cribado y Replay, y terminó `CANDIDATE_REJECTED` por WFO FAIL. Fold OOS: +8,40, +3,55 y −23,72 USDT. Fue la primera ejecución completa del circuito con datos reales.
- **Generador LLM** (carril milestone, tope del owner de 10 USD, ventana 2026-09-02 → 10-12): tres corridas, 60 iteraciones y 0,86 USD en total, sin candidata validada. Las dos primeras propusieron reglas de alta rotación con PF de 0,29 a 0,81 y repitieron familias excluidas en el brief, porque esas exclusiones eran solo texto. Desde #300, `indicator_filters.exclude` se aplica por código. En la tercera, con `exclude` y máximo de 1 trade por día, la mejor idea —short en ruptura del mínimo diario con CVD bajista— tuvo PnL positivo con solo 5 trades en 41 días. No alcanza el mínimo de 10 y no es evidencia.
- **Límite actual:** Replay solo valida con OI completo, y el OI local existe desde 2026-07-25; Binance no sirve histórico de más de unos 30 días. Una estrategia de baja rotación no junta suficientes trades en ese horizonte. Hace falta acumular más historia de OI antes de validar ese tipo de reglas.

## Funding

La tabla de funding de Lab tenía datos solo hasta el 2026-09-02 08:00 UTC; los
backtests posteriores no cubrían ese costo. Se actualizó el 2026-11-29 con
`scripts/download_funding_history.py`: pasó de 734 a 998 filas. Las filas viejas
no cambiaron y quedó un backup. Antes de confiar en `funding_modeled` para una
ventana reciente, revisar la última fila de la tabla.

## Antes de la próxima búsqueda

- Verificar en el YAML exacto que `plan_for_strategies(...).is_promotable` sea
  verdadero, con 100% de claves mapeadas. Comprobar también el contenido de OI y
  aggTrades del tramo, no solo que existan los archivos.
- Medir el régimen real de la ventana de descubrimiento antes de congelar reglas
  que dependan de un modo. `RANGE` y `TRANSITION` admiten long y short.
- Las claves como `stoch_15m_k` se escriben sin `timeframe`: el resolver
  concatena `indicador_timeframe`.
- El costo de ida y vuelta, con comisiones y haircut, ronda los 13 bps. Una regla
  necesita un movimiento esperado bastante mayor por trade.

## Datos reutilizados y ventanas reservadas

Agosto 2026 se evaluó con Replay nativo en varias cohortes: 1–3 (Aug 3 → Sep 1,
Aug 3 → 9) y la 6 (Aug 1–7, Aug 12–18). Es la misma muestra de mercado, así que
estos ensayos cuentan como costo de búsqueda en cualquier inferencia posterior
(por ejemplo, el número de ensayos del DSR), no como confirmación independiente.

Ventanas reservadas sin puntuar en esta búsqueda: 2026-06-15 → 07-12 (cohorte 4),
2026-08-20 → 08-23 (cohortes 5–6) y 2026-10-13 → 10-26 (cohorte 7). Los holdouts
de las cohortes 1 y 2 (2026-09-02 → 10-26) se liberaron con acuerdo del owner para
la cohorte 7, porque esas candidatas ya estaban rechazadas y nunca se puntuaron. La ventana 2026-08-24 → 09-01 fue reserva
provisoria de la cohorte 3, pero ya formaba parte del desarrollo de las cohortes 1
y 2: no es mercado sin ver.

## Evidencia

Los YAML congelados, los registros ODD y los recibos JSON viven en ramas locales
de investigación (`research/*`) y en Engram (#15573, #15593, #15594, #15595, #15596, #15597, #15598 y #15601). Los
recibos incluyen `activity.json`, `fresh-comparison.json`,
`independent-audit.json`, `native-content-admission.json` y
`macro-decision-trace.json`. Este documento resume esa evidencia y no la reemplaza.
