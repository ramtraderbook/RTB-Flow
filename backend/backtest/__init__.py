"""Motor de backtesting RTB-Flow v1.0 (LEGACY — en retiro).

Este paquete NO ejecuta imports eager: los consumidores retenidos importan
submódulos por camino directo (``backend.backtest.data_loader``,
``backend.backtest.indicator_availability``, ...). El bootstrap del registry
vive en ``backend.registry_bootstrap`` (LB-03); las clases de ejecución
legacy (``replay``/``simulator``/``metrics``/``report``/``config``) se
importan explícitamente solo donde se usan.
"""
