"""Script de prueba rápida de conexión a Binance Futures.

Ejecutar desde la raíz del proyecto:
    python scripts/test_connection.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# Asegurar que el proyecto esté en el path
sys.path.insert(0, str(Path(__file__).parent.parent))

import httpx
import websockets
from dotenv import load_dotenv

# Cargar variables de entorno desde .env en la raíz del proyecto
load_dotenv(Path(__file__).parent.parent / ".env")

API_KEY = os.getenv("BINANCE_API_KEY", "")
SYMBOL = os.getenv("SYMBOL", "BTCUSDT")
USE_TESTNET = os.getenv("USE_TESTNET", "false").lower() == "true"

if USE_TESTNET:
    WS_BASE = "wss://stream.binancefuture.com"
    REST_BASE = "https://testnet.binancefuture.com"
else:
    WS_BASE = "wss://fstream.binance.com"
    REST_BASE = "https://fapi.binance.com"

TRADE_STREAM_URL = f"{WS_BASE}/ws/{SYMBOL.lower()}@aggTrade"


def fmt_timestamp(ms: int) -> str:
    """Formatea un timestamp en ms a string legible UTC."""
    dt = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


async def test_websocket() -> bool:
    """Conecta al stream aggTrade y recibe 10 trades."""
    print(f"\n{'='*60}")
    print(f"[WS] Conectando a: {TRADE_STREAM_URL}")
    print(f"{'='*60}")

    try:
        async with websockets.connect(TRADE_STREAM_URL, open_timeout=10) as ws:
            print("[WS] Conexión establecida. Esperando 10 trades...\n")

            count = 0
            async for raw in ws:
                data = json.loads(raw)
                ts = int(data["T"])
                price = float(data["p"])
                qty = float(data["q"])
                is_buyer_maker = bool(data["m"])
                side = "SELL" if is_buyer_maker else "BUY "

                print(
                    f"[TRADE] {fmt_timestamp(ts)} | {side} | "
                    f"Price: {price:>12,.2f} | "
                    f"Qty: {qty:.4f} BTC"
                )

                count += 1
                if count >= 10:
                    break

        print("\n[WS] Test completado exitosamente.")
        return True

    except websockets.exceptions.WebSocketException as exc:
        print(f"\n[ERROR] Fallo en WebSocket: {exc}")
        print("  Verifica tu conexión a internet y que Binance Futures esté accesible.")
        return False
    except OSError as exc:
        print(f"\n[ERROR] Error de red: {exc}")
        return False


async def test_open_interest() -> bool:
    """Consulta el Open Interest actual vía REST."""
    print(f"\n{'='*60}")
    print("[REST] Consultando Open Interest...")
    print(f"{'='*60}")

    url = f"{REST_BASE}/fapi/v1/openInterest"
    headers = {"X-MBX-APIKEY": API_KEY} if API_KEY else {}

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params={"symbol": SYMBOL}, headers=headers)
            resp.raise_for_status()
            data = resp.json()

        oi = float(data["openInterest"])
        print(f"[OI] Open Interest: {oi:>12,.3f} BTC")
        return True

    except httpx.HTTPStatusError as exc:
        print(f"[ERROR] HTTP {exc.response.status_code}: {exc.response.text[:200]}")
        return False
    except httpx.RequestError as exc:
        print(f"[ERROR] Error de red al consultar OI: {exc}")
        return False


async def test_price() -> bool:
    """Consulta el precio actual vía REST."""
    print(f"\n{'='*60}")
    print("[REST] Consultando precio actual...")
    print(f"{'='*60}")

    url = f"{REST_BASE}/fapi/v1/ticker/price"
    headers = {"X-MBX-APIKEY": API_KEY} if API_KEY else {}

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, params={"symbol": SYMBOL}, headers=headers)
            resp.raise_for_status()
            data = resp.json()

        price = float(data["price"])
        print(f"[PRICE] {SYMBOL}: ${price:>12,.2f}")
        return True

    except httpx.HTTPStatusError as exc:
        print(f"[ERROR] HTTP {exc.response.status_code}: {exc.response.text[:200]}")
        return False
    except httpx.RequestError as exc:
        print(f"[ERROR] Error de red al consultar precio: {exc}")
        return False


async def main() -> None:
    """Ejecuta todos los tests de conexión en secuencia."""
    print("\nRTB-Flow v1.0 — Test de Conexión a Binance Futures")
    print(f"Símbolo: {SYMBOL} | Testnet: {USE_TESTNET}")

    if not API_KEY:
        print("\n[WARN] BINANCE_API_KEY no encontrada en .env. Los endpoints públicos seguirán funcionando.")

    results: dict[str, bool] = {}

    results["websocket"] = await test_websocket()
    results["open_interest"] = await test_open_interest()
    results["price"] = await test_price()

    # Resumen
    print(f"\n{'='*60}")
    print("RESUMEN DE TESTS:")
    for name, passed in results.items():
        status = "OK" if passed else "FALLO"
        print(f"  {name:<20} {status}")
    print(f"{'='*60}")

    if all(results.values()):
        print("\nTodos los tests pasaron. El backend está listo para iniciar.")
    else:
        failed = [k for k, v in results.items() if not v]
        print(f"\nFallaron: {failed}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
