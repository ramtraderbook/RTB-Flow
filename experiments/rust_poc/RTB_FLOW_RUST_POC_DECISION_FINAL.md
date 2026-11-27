# Decisión definitiva del candidato medido: NO_GO_FIDELITY

Job-7, 14 procesos frescos, 6 h 36 min. Se autorizó expresamente medir con constructores activos aceptando ruido. Datos: `results/resume_20261126_134240_344463/`. No volver a ejecutar el lanzador de ff4d0cf3: la reanudación utilizó cambios locales de preservación y cierre por árbol. Mantener el hook fuera de los procesos operativos.

| Comparación sin hashing | Ahorro de pared por par | Mediana |
|---|---|---|
| Python vs fusionado | 22,67 / 24,70 / 23,80 % | 23,80 % |
| Rust anterior vs fusionado | 18,39 / 19,83 / 18,62 % | 18,62 % |

Fidelidad histórica observada: 709.061.630 escrituras A/C, digest 8a9e46f1bb28ecf35e403bb096d2203521289d2495df5b4859304c4268cbebc0. Trades, equity y métricas byte-idénticos en 14 procesos (27 trades). Hash de clave y repr(valor), no ledger completo de fills/timestamps. El par instrumentado ahorró 9,91 % y no se usa para rendimiento. Los jueces y el verificador corroboraron las marcas de los 7 C, 3 B y 4 A. Sin manifiesto inmutable del dataset; sin OI ni liquidaciones, sin funding. Sin certificación Paper/Live, Linux ni Python 3.11.

**Caso diferencial reproducido tras revisión**: tres trades a 70000, 70010 y 70020 con cantidades 1.0, 1.0 y NaN, precio de consulta 70000. En el mismo intérprete y binario medido, `oracle` devuelve clasificación/sesgo `(None,None)` y `enriched` devuelve `('B_SHAPE','SHORT')`. El guard Python compara min(vols) con max(vols); el predicado Rust all(v==best) no es equivalente con NaN. No se observó en la ventana real; sí es una salida distinta de la interfaz del indicador. No se debe sustituir el indicador canónico por este binario. No suprimir el caso ni declarar GO por el PnL. Una corrección posterior debería preservar exactamente el orden/comparaciones de Python y verificar de nuevo el binario; el resultado actual no se transfiere automáticamente.

Economía ilustrativa, PROYECCIÓN_NO_VALIDADA: si una corrida de 300 días durase 40 h y escalase igual, 9,52 h ahorradas por corrida; 95/190/476 h para 10/20/50 corridas mensuales. Un rebuild hipotético de 93 h se compensaría en unas 10 corridas solo en cómputo. No incluye QA, empaquetado y mantenimiento. Ningún rebuild o despliegue autorizado. No se corrió segunda ventana: rechazo por fidelidad. Judgment Day: ESCALATED; dos jueces, además de verificación independiente, sin aprobación de integración. Los problemas del lanzador histórico no invalidan las marcas observadas pero impiden recomendar su reutilización tal cual.

---
## Historial anterior (estados superados)

# Volume Profile fusionado — PAUSADO_POR_RECURSOS (no es un veredicto de integración)

**Recomendación:** no integrar. No hay tiempo medido del candidato C. El único resultado integrado sigue siendo el de B (`compute` sola, 9,0 % mediano frente a A). No prueba nada sobre C.

**Autorización y entorno.** Se utilizó la excepción para escribir fuentes exclusivamente en el worktree `rust-poc`, rama `exp/rust-replay-poc`, partiendo de `1b39995f`. No se compiló ni se instaló nada, no se alteraron servicios, ni se ejecutó Replay ni reconstrucción. No se abrió ningún checkpoint. No se recalculó el code_hash productivo; no se escribió en su superficie. Los resultados anteriores no se sobrescribieron.

**Protección.** Ver `final/CACHE_BUILD_PROTECTION_STATUS.md`: builders observados al inicio y nuevamente al cierre (PID 655604/342020, working sets finales 2.691.305.472 y 2.615.992.320 bytes). Sin evidencia de finalización. Contar archivos no demuestra integridad. 23,59 GiB libres en la muestra inicial no garantizan reserva durante compilación. El preflight estático no establece contención del árbol de procesos ni aislamiento físico completo. Por eso no se gastó el único intento de build.

**Implementación no compilada.** `final/native/` deriva del crate bloqueado en PyO3 0.27.2. Conserva suma por inserción, vector de volúmenes ordenados y expansión de VA. El nuevo tramo encuentra máximos/mínimos estrictos una sola vez, conserva el primer nodo en empates y usa índices para la doble distribución. Existe un par de picos con separación suficiente y valle intermedio si y solo si los picos extremos cumplen esas condiciones. El adaptador restringe la sustitución al tramo trade-based de `get_indicators`; no reemplaza el procesamiento de cierres ni las cachés históricas. Esta descripción del código no certifica su semántica.

**Checks.** Dos tests pequeños del oráculo pasaron; la prueba del candidato falló al importar el módulo ausente. Los cuatro scripts Python nuevos pasaron parsing estático. `final/checks/compare_abc.py` prepara comparaciones con bits y orden y microbench con retorno incluido; no se ejecutó. No se acreditan las 7.372 comparaciones históricas a C. Sin certificación de fronteras temporales, warmup, reconstrucción kline, mutaciones, timestamps, órdenes, fills ni hash del registro para C.

**Reanudación en máquina dedicada:** llevar este commit y el dataset inmutable a un host Windows x64 no operativo con CPython 3.14.4, Nautilus 1.227.0, Rust GNU 1.100.0, linker GNU y dependencias del Cargo.lock preaprovisionadas offline. Usar Python y `CARGO_HOME`, `CARGO_TARGET_DIR`, `TEMP`, `TMP` propios, sin enlaces a producción; `PYO3_PYTHON` apunta a ese Python. Verificar procedencia y ABI del `.pyd` B anterior. Dentro de `final/native`, la única compilación prevista es `cargo build --release --offline --locked -j 1`; no es autorización para ejecutarla en el host compartido sin admisión previa. Guardar DLL como `rtb_vp_fused.pyd` junto al `.pyd` B en un directorio experimental, registrar SHA256/versiones/consumos y correr `python -I -B final/checks/compare_abc.py --bin-dir <directorio>` desde `experiments/rust_poc`. Ampliar verificación de publicaciones y fronteras antes de cualquier Replay. En el host actual, exigir controles comprobados o finalización correcta del caché con cobertura e integridad; no usar mera desaparición de PID. No hay reintento ni benchmark programado.

**Economía y riesgos.** No hay proyección justificada de ahorro a 300 días. Con tiempo base representativo T, ahorro medido s y rebuild R horas, punto de equilibrio computacional = techo(R/(T·s)) Replays. Hoy s es desconocido para C. Integración implica invalidación del caché si se edita el indicador hasheado, soporte binario Windows/Linux y validaciones de determinismo y restauración en cada plataforma. El gap de exits Replay/Paper sigue intacto. No hay revisión favorable, deployment, push ni merge.

## Intento en primer plano con autorización aclarada

Se creó venv independiente y se copiaron registry/target experimentales. Cargo release offline -j 1 a prioridad idle, supervisor con reserva de 12 GiB. RAM inicial 23,58 GiB. La invocación venció a los 30 s compilando dependencias, sin DLL ni diagnóstico sobre el candidato. No se repitió. Verificación posterior: sin procesos cargo/rustc observados; permanecían los dos builders. OracleTests: 2/2 (CPython aislado -I -B). Sin diferencial C ni microbench. Estado: intento de compilación incompleto por tiempo del ejecutor, no fallo de fidelidad ni falta de RAM demostrada.

## Actualización 2026-11-26 — compilación y pruebas pequeñas ejecutadas

**Compilación (autorización aclarada por el owner).** Foreground, `cargo build --release --locked --offline -j 1`, prioridad idle, reserva 12 GiB vigilada, venv/Cargo/target privados en `build/final-session` (ignorados por git). Terminó OK en 28,6 s; sin presión observada; builders del caché intactos. SHA256 `rtb_vp_fused.pyd` = `c8d119df689ae460ffb1b94cab0ed7584d0e10f0235dd24b08644154c1d4a591`; `rtb_rust_poc.pyd` (B) hash `902695d4d6c7a6bd5ba9cdd97bde7783faf9cf5b217f1e5bc11a29059bdd4c3f`.

**Fidelidad (A=Python canónico, B=PoC1 + Python para nodos/forma, C=fusionado), bit a bit, orden de claves y tipos:**
- `test_differential`: 3/3 OK (incluye `enriched` vs oráculo en ~109 perfiles × 4 precios y reset de barra).
- `compare_abc.py`: A=B=C en los mismos casos + 300.000 aggTrades reales del 2026-03-09, comparando cada 997 ticks. Sin diferencias.
- **No cubierto aún:** `install()` sobre `get_indicators` real (publicaciones completas, taps, kline), fronteras día/semana, warmup, mutación de referencias, hash del registro, trades/equity. No se acredita fidelidad de Replay.

**Microbenchmark (publicación completa de un perfil trade, incluye extracción de niveles, conversión, retorno), mediana de 5×30:**

| Niveles | A Python | B (PoC1) | C fusionado | C vs A | C vs B |
|---|---|---|---|---|---|
| 128 | 105,6 µs | 49,9 µs | 7,7 µs | 13,7× | 6,5× |
| 256 | 202,4 µs | 101,5 µs | 16,6 µs | 12,2× | 6,1× |
| 1024 | 790,9 µs | 392,1 µs | 47,2 µs | 16,8× | 8,3× |

B aquí incluye los tramos Python de nodos y forma (publicación completa), por eso no coincide con el 7–9,5× de `compute` sola. El host seguía cargado por el caché (ruido).

**Amdahl, no medición:** fracción exclusiva de las cuatro funciones ≈ 29,3 % (cota superior, incluye trabajo no fusionable). Con s≈12–17 sobre toda la fracción el techo sería ≈27 %; con la mitad de esa fracción accesible, ≈13–14 %. El corte del 15 % **no se puede descartar por matemática**, por lo tanto corresponde el Replay A/B/C después del cacheo.

**Estado:** `PAUSADO_POR_RECURSOS` solo para los Replays (prohibidos mientras corre el caché). Sin decisión GO/NO-GO todavía.

## Actualización — publicación completa (`final/checks/test_publication.py`)

`install()` sustituye `VolumeProfileCalculator.get_indicators` (fuente canónica transformada por `exec` con 4 reemplazos únicos verificados; falla si el código cambia). Prueba: 3 flujos sintéticos con semilla (15.000 trades en total, publicaciones cada 1/7/13 trades, doble llamada consecutiva sobre el mismo estado), cruzando bordes 4h/1D/1W (42 `closed_bars` en el flujo muestreado), klines 1h/1d sembrados, naked VPOC, taps y perfiles kline. Comparación exacta (bits, orden, tipos) de **cada** retorno de `update_trade` y `get_indicators` entre el original y el candidato: **sin diferencias**. Cobertura observada en el flujo semilla 2: 308 `None`, D_SHAPE 1500, B_SHAPE 805, P_SHAPE 613, DOUBLE_DISTRIBUTION 14.774; 34.472 HVN/LVN no nulos. Sesgado a DOUBLE_DISTRIBUTION (perfiles aleatorios); no sustituye el Replay real. Aún no cubierto: hash del registro, trades/equity y warmup real de Nautilus (requieren Replay, diferido por el cacheo).
