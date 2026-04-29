"""Test final — usa el método SUBSCRIBE explícito en lugar de URL embedded.

Algunos endpoints de Binance Futures pueden requerir SUBSCRIBE message
después de conectar al endpoint base, en lugar de pasar el stream en la URL.

Doc oficial:
    https://binance-docs.github.io/apidocs/futures/en/#websocket-market-streams
"""
import asyncio
import json
import websockets


# Streams a probar con SUBSCRIBE explícito
STREAMS = [
    "btcusdt@aggTrade",
    "btcusdt@depth@100ms",
    "btcusdt@markPrice@1s",
    "btcusdt@forceOrder",
]


def endpoint_for_stream(stream: str) -> str:
    """Endpoint Futures correcto según categoría oficial Binance."""
    if "depth" in stream or "bookTicker" in stream:
        return "wss://fstream.binance.com/public/ws"
    return "wss://fstream.binance.com/market/ws"


async def test_subscribe(stream: str, duration: float = 8.0) -> tuple[str, int, str]:
    """Conecta a /ws (vacío) y suscribe via mensaje SUBSCRIBE."""
    url = endpoint_for_stream(stream)
    count = 0
    error = ""
    sub_response = ""
    start = asyncio.get_event_loop().time()

    try:
        async with websockets.connect(url, ping_interval=20, ping_timeout=10) as ws:
            # Enviar SUBSCRIBE message (formato oficial Binance)
            sub_msg = {
                "method": "SUBSCRIBE",
                "params": [stream],
                "id": 1,
            }
            await ws.send(json.dumps(sub_msg))

            while asyncio.get_event_loop().time() - start < duration:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    data = json.loads(msg) if isinstance(msg, str) else msg

                    # El primer mensaje suele ser la confirmación de SUBSCRIBE: {"result": null, "id": 1}
                    if isinstance(data, dict) and "id" in data and "result" in data:
                        sub_response = f"sub_ok={data['result']}"
                        continue

                    count += 1
                    if count == 1:
                        keys = list(data.keys()) if isinstance(data, dict) else "non-dict"
                        error = f"keys={keys}"
                except asyncio.TimeoutError:
                    pass
    except Exception as exc:
        error = f"ERROR: {type(exc).__name__}: {exc}"

    return stream, count, f"{sub_response} {error}".strip()


async def main():
    print(f"Test con SUBSCRIBE message explícito (8s/stream, ~32s total)...\n")
    print(f"  {'STREAM':<32} {'STATUS':<6} {'MSGS':>5}  RATE      ENDPOINT   INFO")
    print(f"  {'-'*31:<32} {'-'*5:<6} {'-'*4:>5}  {'-'*8}  {'-'*8}  {'-'*40}")
    for stream in STREAMS:
        s, n, info = await test_subscribe(stream, duration=8.0)
        rate = n / 8.0
        marker = "OK   " if n > 0 else "DEAD "
        endpoint = "/public" if "public" in endpoint_for_stream(stream) else "/market"
        print(f"  {s:<32} {marker} {n:>5}  {rate:>5.1f}/s   {endpoint:<8} {info}")


asyncio.run(main())
