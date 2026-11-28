# Rendimiento de Cribado: 100 estrategias × 30 días medido

**Mediana serial: 283,67 s (4 min 44 s)** para BTCUSDT, del 2026-08-03 al 2026-09-01
inclusive. La medición cerró el bloqueo de cobertura del ítem 6. No fija un SLA:
los 90 s mencionados antes eran una estimación, no un resultado previo.

## Medición del 2026-11-28

| Pasada serial | Tiempo de evaluación | Estrategias completadas | Con operaciones | Registros |
|---|---:|---:|---:|---:|
| 1 | 275,55 s | 100 | 42 | 3.379 |
| 2 | 284,88 s | 100 | 42 | 3.379 |
| 3 | 283,67 s | 100 | 42 | 3.379 |

- Checkout de prueba `c770b699`; caché instalado `ccbd18b643bcba36`, validado por
  contenido para los 30 días. Se conservaron los SHA-256 de los 30 archivos y de los
  100 YAML de la cohorte histórica. Las tres pasadas produjeron el mismo hash de métricas.
- Mismos parámetros virtuales que el preliminar: capital 5.000 USDT, leverage 5,
  comisión 0,055% y slippage 0,01%. Los registros pueden incluir salidas parciales.
- Pico del proceso: **1,03 GiB** de working set. Los tiempos incluyen carga y evaluación;
  no incluyen el preflight ni el reporte. Las lecturas de preflight impiden tratarlo
  como benchmark de disco frío. No se midió paralelo ni se estima p95 con tres pasadas.
- Es una medición de Cribado: no mide el Generator completo, no valida PnL/WR ni confirma edge.

## Medición preliminar histórica de 100 × 2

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

## Qué sigue pendiente

Si se necesita un límite de aceptación, definirlo primero. Para decidir si vale la pena
optimizar, comparar luego el paralelo existente con esta misma carga y exigir fidelidad
bit-exact. No hay un gate de performance ni un objetivo de latencia acordado.

El bloqueo anterior era específico del checkout `1465f752d5aa2738bfd191528b89bf32950a0278`:
su lector sólo aceptaba 2 de los 30 días, con `code_hash=1f15e06d72896c4a`. No era una
invalidación universal ni una falta de ticks históricos. El caché actualmente instalado
permitió medir los 30 días sin reconstruir ni reetiquetar nada durante el benchmark.

## Evidencia

- Informe local `results/post_install_84e249b9/t1-benchmark/report.json` en el worktree
  de validación; medición y bloqueo anterior registrados en Engram #14956.
- Histórico local: `results/benchmark_100x2_1465f75/` (dos configuraciones y perfil) y
  `results/benchmark_100x30_1465f75/preflight.json` (preflight de la versión anterior).
