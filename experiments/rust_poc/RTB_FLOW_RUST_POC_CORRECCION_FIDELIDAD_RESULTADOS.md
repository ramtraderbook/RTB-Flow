# C2 medido: NO_GO_FIDELITY como reemplazo general

**Decisión sobre el artefacto medido.** Sí acelera Replay con floats nativos en CPython 3.14.4. No es intercambiable con la interfaz Python para todas las entradas aceptadas. El problema inicial de NaN está corregido. No desplegar.

**Segunda ventana preseleccionada (12–21 marzo).** Evidencia `results/resume_20261127_025012_371953/`. Tres pares sin hashing: 3584,62/2350,93; 3589,56/2416,83; 3234 aprox./2195,44 s A/C2. Ahorros 34,42 / 32,67 / 32,13 %, mediana 32,67 %. La mediana de pared por lado fue 59,74 frente a 39,18 min. En ambos lados, memoria pico mediana alrededor de 2,9 GB. El par instrumentado fue 0,15 % más lento con C2 y no participa en el cálculo. Igualdad registrada sobre 1.791.356.690 escrituras (SHA256 3e0fb1981acf92ff522c345be8bfc5769711abf34fad2b441b4335f1a0462fa9), 115 señales y 478 fills (event hash 5443f71c9872d5772f2ae5ab9894e762c6059952a8b02d30d6a107691fc12fad). Ver CPU/pared/picos individuales en los summary.json. No se midió 300 días.

**Judgment Day: ESCALATED.** Dos jueces ciegos más verificación independiente confirmaron sobre el binario C2: cantidades numpy o subclases float aceptadas por Python pueden producir TypeError en C2; para precios de consulta no exactamente float, convertir a f64 antes de calcular distancia puede cambiar el HVN. Caso numpy.float32(1e9): Python publica 999999910.0 y C2 999999930.0 con dos picos empatados bajo aritmética float32. Hallazgo crítico confirmado: falta despacho compatible para tipos no nativos en la interfaz experimental. Son entradas diferentes de los floats nativos generados por el actor Replay; no invalidan el tiempo medido. Ambos jueces verificaron los modos efectivos en logs. No hubo ronda de corrección ni aprobación de integración. Límites: repr no preserva payloads NaN en el digest del Replay; eventos no incluyen trigger_price ni on_order_updated. Las dos ventanas empatan en bytes de trades/equity y métricas estables, no certifican todos los eventos posibles. Falta atestación por corrida de dataset/binario, telemetría completa de presión, guard fail-closed para PID/RAM inválidos y compatibilidad fuera de CPython 3.14.4 Windows. No reutilizar el lanzador como garantía de protección.

**Economía hipotética, PROYECCIÓN_NO_VALIDADA.** Con 34–40 h de base y 27,94–32,67 % de ahorro, serían 9,50–13,07 h/Replay; 95–131/190–261/475–653 h al mes para 10/20/50 Replays. Con un rebuild ilustrativo de 93 h serían 8–10 Replays solo para recuperar cómputo. No suma ingeniería, distribución, regresión o validación Paper/Linux. El beneficio observado permite estudiar una frontera explícita de tipos con respaldo canónico, no desplegar este adaptador, ni crear un alias de hash. No hubo integración, rebuild ni push.

---
## Historial del experimento (estados transitorios superados)
# C2 — estado provisional: compilación pendiente de recursos

## A–C. Resultado, defecto y parche
HEAD original 6ccee4f8, CPython 3.14.4, rustc 1.100.0 GNU, SHA256 C `c8d119df689ae460ffb1b94cab0ed7584d0e10f0235dd24b08644154c1d4a591`. Binario anterior conservado. En `final/native/src/lib.rs:150` la prueba all-equal no reproduce `min(vols) == max(vols)` de Python. El parche inicia mínimo y máximo con el primer volumen y solo los cambia con comparación estricta, en el recorrido ascendente ya existente. Sin saneamiento ni otro recorrido; no cambia suma, selección de nodos ni cierres.

## D. Matriz RED (oráculo y binario anterior, sin tolerancia)
Comando desde el worktree: `experiments/rust_poc/build/final-session/venv/Scripts/python.exe -I -B experiments/rust_poc/final/checks/check_extrema.py experiments/rust_poc/build`. Precios 70000+20·i, compras, consulta 70000 o 70030. Compara estructura y bits incluso de NaN; semilla 316279, controles de subnormales, desbordamiento y permutaciones. Exit 1 esperado, no GREEN.

```text
(1.0, 1.0, nan) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': nan}, None, None, None, None)) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': nan}, None, None, 'B_SHAPE', 'SHORT')) False
(nan, 1.0, 1.0) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': nan}, None, None, 'B_SHAPE', 'SHORT')) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': nan}, None, None, 'B_SHAPE', 'SHORT')) True
(1.0, nan, 1.0) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': nan}, None, None, None, None)) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': nan}, None, None, 'B_SHAPE', 'SHORT')) False
(nan, nan, nan) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': nan}, None, None, 'B_SHAPE', 'SHORT')) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': nan}, None, None, 'B_SHAPE', 'SHORT')) True
(0.0, 0.0, nan) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': nan}, None, None, None, None)) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': nan}, None, None, None, None)) True
(1.0, 1.0, inf) ('ok', ({'vpoc': 70040.0, 'vah': 70040.0, 'val': 70040.0, 'total_volume': inf}, None, None, 'P_SHAPE', 'LONG')) ('ok', ({'vpoc': 70040.0, 'vah': 70040.0, 'val': 70040.0, 'total_volume': inf}, None, None, 'P_SHAPE', 'LONG')) True
(1.0, 1.0, -inf) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': -inf}, None, None, 'B_SHAPE', 'SHORT')) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': -inf}, None, None, 'B_SHAPE', 'SHORT')) True
(inf, 1.0, 1.0) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': inf}, None, None, 'B_SHAPE', 'SHORT')) ('ok', ({'vpoc': 70000.0, 'vah': 70000.0, 'val': 70000.0, 'total_volume': inf}, None, None, 'B_SHAPE', 'SHORT')) True
(-inf, 1.0, 1.0) ('ok', ({'vpoc': 70020.0, 'vah': 70020.0, 'val': 70020.0, 'total_volume': -inf}, None, None, 'D_SHAPE', 'NEUTRAL')) ('ok', ({'vpoc': 70020.0, 'vah': 70020.0, 'val': 70020.0, 'total_volume': -inf}, None, None, 'D_SHAPE', 'NEUTRAL')) True
(0.0, -0.0, 0.0) ('ok', ({}, None, None, None, None)) ('ok', ({}, None, None, None, None)) True
comparisons 2020 differences 12
```

## E–L. Verificaciones pendientes
Sin binario C2. Reserva vigente de 12 GiB; mediciones libres 4,45 y 5,57 GiB y dos builders activos. No se autorizó una excepción a la reserva. Replay, publicaciones/eventos, tiempos, segunda ventana, Judgment Day y economía de C2 sin verificar. No extrapolar el 23,80 % anterior. Ventana secundaria preseleccionada: 12–21 de marzo, sujeta a cobertura. Siguiente paso: build controlado con identidad separada y GREEN antes de cualquier Replay. Sin integración.

## Actualización: build y diferencial C2
Con 21,35 GiB libres y ambos builders activos, release offline -j1 controlado: 10,65 s. SHA256 C2 `0c980be0de3e3771e195544c5768af69e1ac3135260a87bb3f2ca28d665c2499`, en `build/c2-277b2d8f/`; C original preservado. DIFFERENTIAL_PARITY_EXACT_PASS en batería dirigida: 0/2020 diferencias, cuatro pruebas de diferencial/publicación OK y 300.000 trades históricos en compare_abc. Evidencia en results/c2_green/. Job-8: par instrumentado A/C2, seguido únicamente si pasa por tres pares sin hashing. Sin veredicto integrado todavía.

## Ventana 1 — 9–11 marzo, resultados C2 (job-8)
Fuente: results/resume_20261126_223837_371084/. REPLAY_PARITY_EXACT_PASS para las observaciones instrumentadas: 709.061.630 escrituras con reloj de simulación, SHA256 a69129a801d90cb02540ca4c986cd309421b4fbff01410dc8d4420411e992f5f; eventos f9ab91560d050398c72418df2a4ca56997f6726412344184efe0479039470094 (27 señales, 140 fills, 27 cierres). PARITY_OK en artefactos económicos, 27 trades. Tiempos A/C2 sin hashing: 1283,68/909,03; 1168,48/842,03; 1171,61/844,89 segundos. Ahorros 29,19 / 27,94 / 27,89 %, mediana 27,94 %. Par instrumentado separado (12,92 %). Sin extrapolar a 300 días. Segunda ventana preseleccionada lanzada con ambos lados instrumentados y tres pares de tiempos condicionados a paridad. P2 reportó Done 150 días, no certifica el caché entero; P1 sigue activo. Decisión global pendiente.
