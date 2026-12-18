# T8 — comparación L2 aislada (S14)

**Solo el parent puede ejecutar `live`, una vez.** El intento no se repite aunque quede incompleto. No arrancar ni reiniciar servicios; no usar credenciales, descargar datos históricos ni tocar producción. T8 no cambia el fallo de S6 ni habilita T1/T2/T4, promoción o despliegue.

## Ejecución por el parent en Windows

Desde `D:/RTB-Flow/.worktrees/rtb-l2-alignment`, con el venv existente de Nautilus. El operador provisiona `D:/Temp` como directorio local real, fuera de Git, en un volumen con hard links (p. ej. NTFS). Verificar espacio holgado por encima de 100 GiB: el launcher exige además 768 MiB antes de crear la sesión. Dejar **sin crear** `D:/Temp/rtb-l2-t8-01`. Si ese nombre ya está ocupado no se reutiliza. No redirigir nada a datos, staging o resultados de producción.

```powershell
& 'D:/RTB-Flow/.venv-nautilus/Scripts/python.exe' -B scripts/compare_l2_live_isolated.py live --capture-live --session 'D:/Temp/rtb-l2-t8-01'
```

No se necesitan variables de configuración ni credenciales (ni siquiera dummy para `live`). El launcher pasa a ambos hijos únicamente `SYSTEMROOT` / `WINDIR` si están presentes y fija `TEMP`, `TMP`, `TMPDIR` al directorio de sesión. Los hijos no cargan `.env`, la configuración de Data ni la app. Cada uno mantiene su propia conexión directa a `wss://fstream.binance.com/public/ws/btcusdt@depth@100ms` por **600 s** desde su apertura y pide una sola vez el REST público de hasta 1000 niveles por lado. No autenticación, proxy, redirecciones ni reintentos. El estudio mide el solapamiento real; no supone dos aperturas simultáneas. Apertura y REST tienen 5 s de límite, silencio WS 5 s y cierre 2 s; el supervisor da 645 s para la pareja incluyendo persistencia local. Ante error de un hijo, detiene el otro sin reintentar.

La rama RTB usa `parse_depth`, `DepthAlignment`, `DOMProcessor` y `DepthL2RawRecorder` reales con `level_cap=0`, checkpoint cada 5 s de event time y flush final. El bridge queda plegado en el checkpoint inicial y no se inventa un `pu`. El testigo se ejecuta en otro proceso invocando `scripts/capture_l2_witness.py` sin modificación y con el hash T7 fijado. Un gap, desconexión, seed no alineable, descarte, fallo de flush, fallo de disco o ausencia de evidencia completa no se recupera con otro segmento. El piso de 100 GiB también se comprueba durante la escritura; no es una reserva contra terceros. El uso de recursos queda acotado por los topes de mensajes, journal, cola, niveles y shards; el informe contiene los límites de verificación aplicados. No reutilizar ni limpiar un intento parcial para volver a ejecutar.

## Lectura y recheck offline

Conservar `rtb.log`, `witness.log`, `rtb-wire.jsonl`, `rtb.json`, `witness/`, los shards `rtb/btcusdt/depth_l2_raw/` y, si fueron escritos, `seal.json` y `report.json`. Un intento interrumpido puede dejar archivos parciales; **ausencia de `seal.json` significa que no hay una pareja completa para recheck**. El sello registra hashes y tamaños de journals, manifiestos y shards, y los hashes del código usado. No es una firma externa. El recheck lee el sello y esos artefactos, no confía en un `report.json` previo, no escribe archivos ni abre red:

```powershell
& 'D:/RTB-Flow/.venv-nautilus/Scripts/python.exe' -B scripts/compare_l2_live_isolated.py recheck --session 'D:/Temp/rtb-l2-t8-01'
```

Se reconstruye el testigo desde los decimales del REST/WS crudo y se compara con el libro RTB reconstruido desde Parquet. Solo cuentan `u` finales idénticos dentro del solapamiento alineado; nunca se interpola un ID interior ni se usa tolerancia de precio/cantidad. Se reportan timestamps del exchange/observación del bridge, tiempos locales de REST y WS, duración de solapamiento de transporte y de libros, `u` compartidos/exclusivos, faltantes entre el primer/último `u` compartido, coincidencias y divergencias top 10. Se usa el peor nivel de cada lado del REST como límite de cobertura: si el top 10 sale de esos bordes no se considera probado. Los clocks locales se informan como `[monotonic_ns, utc_ns]`; el solapamiento alineado empieza cuando RTB publicó su bridge y el testigo ya observó su bridge y REST, y termina en la última observación común posible (el menor timestamp de los últimos mensajes). No representa el tiempo de llegada en el exchange.

Dentro del único segmento RTB se parte del checkpoint persistido post-bridge, se revisa la cadena `U/u/pu` de los diffs contra el journal y se compara **todo el libro** de cada checkpoint posterior contra el replay continuo sin volver a sembrar desde ese checkpoint. El primero es la semilla persistida, no una prueba de transición intra-segmento. El informe acota detalles a 30 por tipo y conserva los contadores completos. El recheck tiene un presupuesto cooperativo de 180 s; ese reloj no interrumpe una llamada de disco ya bloqueada.

Exit `0` requiere mínimo 590 s de solapamiento alineado y 590 s entre coincidencias cubiertas, sin faltantes internos de ID final, discrepancias top 10 ni cobertura insuficiente en IDs compartidos, y al menos un checkpoint posterior verificado sin divergencias. Los IDs no emparejados de borde se cuentan por separado, sin imputar igualdad. Exit `1` indica fallo o evidencia incompleta; los fallos de comparación con inputs completos traen JSON y los errores duros se notifican en stderr. Exit `2` indica uso incorrecto del CLI. Un pass solo acredita esta muestra y este pipeline aislado, no el histórico ni cobertura total del libro del exchange.
