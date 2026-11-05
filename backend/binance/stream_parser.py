"""Funciones de parseo para cada stream de Binance Futures."""

from __future__ import annotations


def parse_agg_trade(data: dict) -> dict:
    """Parsea un mensaje del stream aggTrade.

    Args:
        data: Payload del stream (campo 'data' del mensaje combinado).

    Returns:
        Dict con timestamp, price, quantity, is_buyer_maker, trade_id.
    """
    return {
        "timestamp": int(data["T"]),
        "price": float(data["p"]),
        "quantity": float(data["q"]),
        "is_buyer_maker": bool(data["m"]),
        "trade_id": int(data["a"]),
    }


def parse_depth(data: dict) -> dict:
    """Parsea un mensaje del stream depth@100ms.

    Args:
        data: Payload del stream con bids, asks e IDs de secuencia.

    Returns:
        Dict con bids, asks, timestamp y IDs de secuencia (U/u/pu) para
        validar continuidad del libro local frente a gaps de Binance.
    """
    bids = [[float(p), float(q)] for p, q in data.get("b", [])]
    asks = [[float(p), float(q)] for p, q in data.get("a", [])]
    return {
        "bids": bids,
        "asks": asks,
        "timestamp": int(data.get("T", data.get("E", 0))),
        "first_update_id": int(data.get("U", 0)),   # U
        "final_update_id": int(data.get("u", 0)),   # u
        "prev_final_update_id": int(data.get("pu", -1)),  # pu (-1 = ausente)
    }


def parse_mark_price(data: dict) -> dict:
    """Parsea un mensaje del stream markPrice@1s.

    Args:
        data: Payload del stream con mark price y funding rate.

    Returns:
        Dict con mark_price, funding_rate y next_funding_time.
    """
    return {
        "mark_price": float(data["p"]),
        "funding_rate": float(data["r"]),
        "next_funding_time": int(data["T"]),
        "timestamp": int(data["E"]),
        # Raw identity metadata for the private mark-source export. These are
        # passed through untouched (never coerced) so a malformed `s`/`E`
        # is checked independently. Legacy conversions above may still raise;
        # the WS worker invalidates the export before dropping that event.
        "raw_mark_price": data.get("p"),
        "raw_symbol": data.get("s"),
        "raw_event_time_ms": data.get("E"),
    }


def parse_force_order(data: dict) -> dict:
    """Parsea un mensaje del stream forceOrder (liquidaciones).

    Args:
        data: Payload del stream con datos de la orden liquidada.

    Returns:
        Dict con timestamp, price, quantity, side y order_type.
        side='BUY' indica liquidación de short; side='SELL' de long.
    """
    order = data.get("o", data)
    return {
        "timestamp": int(order.get("T", data.get("E", 0))),
        "price": float(order["ap"]),          # precio de ejecución promedio
        "quantity": float(order["q"]),
        "side": str(order["S"]),               # BUY o SELL
        "order_type": str(order.get("o", "LIMIT")),
    }
