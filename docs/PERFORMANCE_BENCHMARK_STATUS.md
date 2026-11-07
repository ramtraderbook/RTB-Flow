# Rendimiento: estado parcial del ítem 6

**Pendiente real, parcialmente avanzado; no resuelto ni retirado.**
El usuario aceptó registrar este estado y publicar la documentación. El objetivo de
100 estrategias × 30 días sigue bloqueado por caché compatible insuficiente. No se
ha establecido un criterio estable de aceptación para esa carga; los 90 segundos
mencionados antes fueron una estimación histórica, no un resultado ni un SLA validado.

## Qué se completó

Medición preliminar autorizada de **100 estrategias × 2 días**, 2026-08-31–2026-09-01,
usando la API serial de Cribado sobre código `1465f752d5aa2738bfd191528b89bf32950a0278`.
Se seleccionaron determinísticamente 100 reglas distintas de una cohorte AUTO de 180.
No es una medición del Generator completo, de generación IA ni de Replay Nautilus.

| Pasada | Tiempo de evaluación |
|---|---:|
| 1 | 13,20 s |
| 2 | 12,89 s |
| 3 | 12,71 s |
| Mediana | **12,89 s** |

- Capital exclusivamente virtual: 5.000 USDT; leverage 5, comisión 0,055%, slippage 0,01%.
- 100 resultados SCREENING; 36 estrategias con operaciones y 244 registros por pasada.
  Los registros pueden incluir parciales; no se afirman 244 posiciones independientes.
- Métricas idénticas entre las tres pasadas y la llamada perfilada. Caché y YAMLs
  conservaron sus hashes. Los conteos no validan PnL/WR ni habilitan promoción.
- La primera configuración, con 500 USDT virtuales, también tardó unos 13 s pero no
  generó trades: se observaron órdenes de 25 USDT rechazadas bajo el mínimo de 100 USDT.
  Se preservó ese resultado. Sólo se cambió el capital de la comparación para ejercitar
  órdenes ejecutables, siguiendo el protocolo previo de la misma cohorte; no YAMLs,
  filtros, comisiones, leverage ni configuración de producción.

Entorno de esta medición: Windows Server 2022, Python 3.14.4, NautilusTrader 1.227.0,
20 CPUs lógicas reportadas, evaluación serial. El caché ya había sido leído durante
el preflight: **no es una prueba de disco frío**. Tres muestras no establecen un p95
estable. Los tiempos de tabla excluyen imports, selección, preflight y perfilado.

## Cuello de botella observado, sin optimización aplicada

Un perfil separado e instrumentado tardó 51,32 s; ese valor **no forma parte** de la
mediana de 12,89 s. `_feed_snapshot` acumuló unos 48,35 s de los 51,27 s del batch
perfilado, aproximadamente el 94%. Hubo unas 78,6 millones de llamadas a
`RegistryAdapter.set`; la lectura del caché acumuló unos 1,24 s, aproximadamente el 2,4%.

El costo dominante observado fue alimentar/publicar valores por estrategia y snapshot,
no la lectura del caché en esta carga previamente calentada. Son proporciones del perfil
instrumentado, no porcentajes exactos del tiempo sin instrumentación; no sumar tiempos
exclusivos y acumulativos. No se midió aquí el paralelo Capa 3, que ya existe.

## Qué falta y por qué sigue pendiente

El preflight estricto del rango 2026-08-03–2026-09-01, con contexto
`code_hash=1f15e06d72896c4a`, encontró sólo 2 días compatibles en el caché local de la
auditoría: faltan 28. Los archivos de ese rango en el checkout Desktop se rechazaron
para este contexto por `code_hash=d3697f55891fac28`. Hay diferencias reales en entradas
hasheadas del código; no era sólo una diferencia de nombre o fin de línea.

Es evidencia puntual de ese checkout/contexto, **no una invalidación universal del caché**
para otras versiones ni prueba de que falten los datos históricos originales. No se
reconstruyó ni reetiquetó caché, no se cambió de versión y no se tocó superficie hasheada.

Para cerrar el ítem: disponer de 30 días compatibles, medir la carga representativa con
repeticiones y condiciones declaradas, y acordar/verificar un límite de aceptación.
Antes de modificar código por velocidad, comparar también el paralelo existente bajo
la misma carga; cualquier optimización debe conservar fidelity bit-exact. Esta entrega
no implementa un gate de performance ni marca completa la migración por rendimiento.

## Evidencia y alcance de publicación

Los artefactos locales, no versionados, quedan conservados en
`results/benchmark_100x2_1465f75/` (resumen, informes de ambas configuraciones y perfil)
y `results/benchmark_100x30_1465f75/preflight.json`. Engram registra medición y cierre
preliminar en #14964/#14966, y el bloqueo en #14956/#14957.

Esta publicación incorpora sólo el estado documental; no datos, cachés, logs completos,
helpers temporales ni perfiles binarios. Las 8 pruebas aisladas del harness pasaron en
la investigación anterior; validan su estructura con stubs, no este rendimiento real.
No se ejecutaron builds, nuevos replays ni operaciones live para esta publicación.
