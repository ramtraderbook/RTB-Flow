"""Comisiones configuradas en paper, también tras cada carga de instrumentos."""
from __future__ import annotations

from decimal import Decimal
from typing import Any


def pin_paper_fees(node: Any, maker_fee: float, taker_fee: float, log: Any) -> int:
    """Hace que los proveedores de datos del nodo entreguen las comisiones configuradas.

    El proveedor de Binance carga (y recarga) el instrumento con su tarifa de
    tier 0, que reemplaza al pre-sembrado en la caché y en el Sandbox. Solo paper.
    """
    fees = {"maker_fee": str(Decimal(str(maker_fee))), "taker_fee": str(Decimal(str(taker_fee)))}
    engine = getattr(getattr(node, "kernel", None), "data_engine", None)
    pinned = 0
    for client in list(getattr(engine, "_clients", {}).values()):
        provider = getattr(client, "_instrument_provider", None)
        if provider is None:
            continue

        def add(instrument: Any, _add: Any = provider.add) -> None:
            kind = type(instrument)
            _add(kind.from_dict({**kind.to_dict(instrument), **fees}))

        provider.add = add
        for instrument in provider.list_all():
            provider.add(instrument)
        pinned += 1
    if pinned:
        log.info("Paper fees pinned on instrument loads: taker=%s maker=%s",
                 fees["taker_fee"], fees["maker_fee"])
    else:
        log.warning("No instrument provider found: instrument loads may replace paper fees.")
    return pinned
