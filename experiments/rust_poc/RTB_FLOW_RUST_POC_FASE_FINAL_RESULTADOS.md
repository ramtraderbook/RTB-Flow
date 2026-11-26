# Fase final — decisión: INCONCLUSIVE

No integrar ni iniciar otra campaña. No existe un candidato fusionado medido. El NO_GO de la primera PoC sigue vigente para `compute` sola; no es un resultado para esta variante.

## Evidencia recuperada
Worktree rust-poc en 414f4206, con d447c39f como implementación previa. Se localizaron los dos timers, las comparaciones de unidad, micro y los dos resúmenes de Replay originales. Entorno histórico: CPython 3.14.4, Nautilus 1.227.0, PyO3 0.27.2, Rust 1.100 GNU; no se revalidó el toolchain completo. Se observaron procesos del builder sin intervenirlos; una muestra de CPU acumulada no prueba avance ni bloqueo.

## Diferencial A/B/C
A: Python reutiliza los niveles ya ordenados; no hay tres ordenamientos que eliminar. B: una llamada Rust por perfil para compute; mediana histórica de ahorro frente a A del 9,0 %. C: propuesta no ejecutada. En `volume_profile.py:1138–1164`, para cada perfil trade maduro, scan y shape materializan cada uno los volúmenes y evalúan los mismos extremos estrictos. Una implementación fusionada podría usar los volúmenes de compute: hasta dos extracciones y un escaneo redundante menos por perfil (seis y tres respectivamente en una publicación con tres perfiles maduros). El cruce Python→Rust seguiría siendo uno por perfil. No se elimina la suma en orden de inserción ni la expansión contigua del área de valor. El cierre de barra usa compute con perfil; no debe enriquecerlo. En klines los candidatos se invalidan al reconstruir, y nearest reutiliza la caché a precio corriente: no trasladar esos tres perfiles a la misma ruta. El chequeo de naked VPOC por trade no comparte la entrada.

## Techo y límites
Tiempos exclusivos históricos: (282,7 + 149,1 + 93,9 + 45,3) / 1946,7 = 29,3 % del Replay instrumentado. Es una cota superior: incluye selección nearest en klines, cierres y otras llamadas no fusionables. No sumar el actor inclusivo ni el 4,3 % de check_touched. Sin desglose por sitio no se puede asignar un porcentaje exacto al tramo fusionable. No hay nueva medición de speedup, de FFI ni de RAM.

## Bloqueo y decisión
La ruta de implementación se detuvo ante las reglas del proyecto sobre compilación y parada previa de Lab. No se modificaron servicios para sortearlas. La ruta de pruebas no produjo un harness ni un resultado. No hubo fallo numérico observado: no se ejecutó la comparación. Sin C no hay tres pares, hashes propios, medición económica ni base para recomendar GO o declarar NO_GO por debajo del 15 %. Los artefactos originales permanecen en su ubicación. No hubo Judgment Day, integración, reconstrucción, push ni merge. Una integración productiva tocaría superficie hasheada, exigiría presupuestar el rebuild y validar Windows/Linux y Paper por separado; el gap de exits conocido sigue abierto.
