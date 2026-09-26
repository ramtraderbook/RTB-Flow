"""Motor de backtesting RTB-Flow v1.0 (LEGACY — RETIRADO, LB-05).

Las clases de ejecución del motor legacy fueron FÍSICAMENTE eliminadas
(LB-05): ``replay``, ``simulator``, ``metrics``, ``report``, ``config`` y
``indicator_cache`` ya no existen, ni tampoco
``backend.execution.backtest_executor``. Cualquier import de esos módulos
falla con ``ModuleNotFoundError`` (pinned por
``backend/tests/test_backtest_deletion_contract.py``).

Submódulos que SÍ permanecen:
- ``backend.backtest.data_loader``
- ``backend.backtest.data_downloader``
- ``backend.backtest.indicator_availability``
- ``backend.backtest.retirement`` (contrato compartido de retiro)

La construcción del registry vive en ``backend.registry_bootstrap``
(``build_backtest_registry`` / ``BacktestRESTStub``).

Este paquete NO ejecuta imports eager: los consumidores retenidos importan
submódulos por camino directo.
"""
