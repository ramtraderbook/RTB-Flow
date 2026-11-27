# A. Resumen — D no supera el gate de fidelidad
Base 58b891ca. Variante D = dispatcher SHA256 9a8588d1fed738564a28556edb91c53ea13d11e5db212babe0848477a897dd73 + C2 SHA256 0c980be0de3e3771e195544c5768af69e1ac3135260a87bb3f2ca28d665c2499. Sin cambio nativo ni recompilación. La conclusión se limita a este candidato y este contrato.

## B. Arquitectura
`hybrid/hybrid_adapter.py` transforma únicamente la publicación experimental trade-based. En una publicación no elegible siguen en su sitio las llamadas originales a compute, búsqueda de nodos y clasificación. No hay normalización ni captura de errores nativos inesperados. Contadores agregados y motivo por fallback; sin caché de elegibilidad. Un binario no importable deja Python disponible, con error de importación registrado y motivo explícito. No es un mecanismo de despliegue.

## C. Contrato intentado
CPython 3.14.4, calculador exacto, sin overrides de instancia de compute/sort, estructuras esperadas, precio y buckets float positivos menores que 1e12, volúmenes float no negativos menores que 1e100, constantes canónicas, niveles cacheados ordenados alineados con el perfil. Se inspecciona el estado actual sin convertir valores. Buy/sell no se consumen en el tramo fusionado. Tipos no nativos, perfiles vacíos, NaN e infinitos se derivan al original. Guard determinista pero insuficiente para acreditar estabilidad durante los pasos posteriores.

## D. Pruebas diferenciales
Suite reproducible: con CPython 3.14.4 `-I -B`, incluir en sys.path el worktree, `experiments/rust_poc/{hybrid,final/native,build/c2-277b2d8f,hybrid/checks}` y correr `unittest discover -s experiments/rust_poc/hybrid/checks`. Resultado final: 6 tests, 5 aprobados y 1 fallo, código 1. No se emite DIFFERENTIAL_PARITY_EXACT_PASS.

## E. Defectos anteriores
Revisión independiente: con numpy.float32(1e9), A y D publican HVN 999999910 por fallback; C2 devuelve 999999930. Las cantidades NumPy y subclases ordinarias verificadas conservaron la semántica canónica. El NaN de C2 sigue corregido y el guard de D lo excluye. Sin aprobación universal de tipos.

## F. Secuencias y mutación
La revalidación independiente posterior a los fixes localizados pasó 40/40 probes de regresión y 1/1 sin binario. En seis probes de estado mixto/evaluación diferida solo pasó el control de revalidación entre timeframes. Contraejemplo conservado en `hybrid/checks/test_order_regression.py`: `_position` instrumentado aplana el perfil después de compute y antes de `_classify_shape`; A devuelve None, D ya calculó D_SHAPE. Otros probes con helpers sustituidos cambiaron nodo, excepción o estado de caché. Este caso usa un callback modificado; no se afirma que ocurra en un Replay normal. Primera revisión: 8 diferencias en 43 casos; correcciones locales a inspección de tipos, rebuild de caché, overrides y globals. Un error transitorio de sintaxis del factory fue corregido antes de las pruebas finales.

## G. Microbenchmark
`hybrid/checks/microbench.py`, publicación sintética en microsegundos/llamada: A 90,98; C2 12,38; D 81,73; D con fallback 93,64. Guard 65,66; adaptador nativo incluyendo conversión y retorno 6,21. Diagnóstico acotado (no distribución representativa); conversión/retorno no desglosados. Los totales agregados del micro (600 Rust, 3.000 fallback) no son porcentaje de Replay.

## H–I. Replay y rendimiento integrado
No ejecutados: el requisito previo falló. Sin porcentaje de fallback histórico ni ahorro de Replay para D. El 27,94/32,67 % de C2 en dos ventanas pertenece a otro candidato. No se completó la matriz de microbench por frecuencia/tamaño ni se lanzó la campaña histórica.

## J. Verificación independiente
Verificador read-only reprodujo el defecto tras los fixes y el constructor lo confirmó con unittest. Judgment Day solo correspondía antes de un posible GO, no se ejecutó. Evitar una cadena de nuevos guards para callbacks/monkeypatches; preservar el orden arbitrariamente dinámico requiere una frontera de pureza garantizada o dejar esas etapas en Python. No se probó que toda implementación híbrida sea imposible.

## K–M. Operación, caché y economía
No se modificaron modos operativos, modelos de salida ni binarios productivos. No hay certificación Windows/Linux cruzada ni Paper/Live. La potencial integración tocaría `backend_nautilus/indicators/general/volume_profile.py`, superficie hasheada; no hay autorización ni recomendación de rebuild o alias. Sin medición integrada de D no hay base para proyectar 300 días, amortización ni escenarios de 10/20/50/100 Replays.

## N. Decisión: NO_GO_FIDELITY
El dispatcher resolvió incompatibilidades numéricas originales, pero no preserva el orden observable de lectura ante mutaciones intermedias. La regla de corte impide un benchmark favorable como sustituto de fidelidad.

## O. Próximos pasos
Cerrar la campaña. Mantener Python canónico y preservar la evidencia. Sin propuesta de despliegue, push ni merge.
