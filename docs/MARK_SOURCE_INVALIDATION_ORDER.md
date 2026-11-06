# Orden de invalidación del export mark-source

El endpoint privado `/api/internal/mark-source` no debe recuperar un `200` al
procesar un evento que ya estaba en la FIFO antes de una invalidación posterior.
Esto también aplica cuando el evento inválido no tiene `E` o contiene `E="bad"`:
no existe un timestamp válido con el que adelantar el highwater.

`AppState` conserva un contador de invalidaciones fuera de banda. Cada mark
encolado captura ese contador en el sobre de la FIFO, sin modificar su payload.
El callback de invalidación avanza el contador sólo para la generación actual y
todavía elegible; un callback atrasado de otra generación no bloquea eventos
actuales. Al consumir la FIFO, una versión anterior omite exclusivamente el
export privado. El procesamiento legacy de precio, funding e indicadores continúa.

Un mark válido recibido después de la invalidación captura la versión nueva y
puede recuperar el export sin reconectar, sujeto a las validaciones existentes de
identidad, generación y tiempo. Las invalidaciones detectadas dentro de la propia
FIFO siguen su orden normal: no descartan eventos válidos posteriores ya encolados.
No cambian los siete campos HTTP, `Cache-Control: no-store`, los contadores del WS,
los latches por errores internos ni la política de desconexión/reconfiguración.

Verificación sintética: `test_mark_source_integration.py::TestInvalidationFIFO`
recorre transporte simulado, parser, callback, FIFO y endpoint HTTP reales. No
conecta a Binance, no es evidencia empírica live/testnet ni certificación de fills.

```sh
.venv-nautilus/Scripts/python.exe -B -m pytest --noconftest -p no:cacheprovider backend/tests/test_mark_source_helper.py backend/tests/test_mark_source_integration.py -q
```
