"""Test diagnóstico — conecta a cada stream de Binance Futures por separado
y reporta cuántos mensajes llegan en 10 segundos. Nos dice cuál stream falla.

Uso:
    python scripts/_diag_binance_streams.py
"""
import asyncio
import json
import websockets


STREAMS = [
    # Futures legacy: desde 2026-04-24 solo /public sigue empujando datos aquí.
    ("FUT LEG", "wss://fstream.binance.com/ws", "btcusdt@aggTrade"),
    ("FUT LEG", "wss://fstream.binance.com/ws", "btcusdt@depth@100ms"),
    ("FUT LEG", "wss://fstream.binance.com/ws", "btcusdt@markPrice@1s"),
    ("FUT LEG", "wss://fstream.binance.com/ws", "btcusdt@forceOrder"),
    # Futures nuevos endpoints oficiales: /market y /public.
    ("FUT MKT", "wss://fstream.binance.com/market/ws", "btcusdt@aggTrade"),
    ("FUT MKT", "wss://fstream.binance.com/market/ws", "btcusdt@markPrice@1s"),
    ("FUT MKT", "wss://fstream.binance.com/market/ws", "btcusdt@forceOrder"),
    ("FUT PUB", "wss://fstream.binance.com/public/ws", "btcusdt@depth@100ms"),
    # Combined endpoint por categoría.
    ("FUT MKT", "wss://fstream.binance.com/market/stream?streams=", "btcusdt@aggTrade"),
    ("FUT MKT", "wss://fstream.binance.com/market/stream?streams=", "btcusdt@markPrice@1s"),
    ("FUT PUB", "wss://fstream.binance.com/public/stream?streams=", "btcusdt@depth@100ms"),
    # Spot (stream.binance.com) — control: si SPOT funciona, el issue es ESPECÍFICAMENTE de FUTURES desde tu IP
    ("SPOT", "wss://stream.binance.com:9443/ws", "btcusdt@aggTrade"),
    ("SPOT", "wss://stream.binance.com:9443/ws", "btcusdt@depth@100ms"),
]


async def test_stream(market: str, base_url: str, stream: str, duration: float = 8.0) -> tuple[str, str, int, str]:
    """Conecta a un stream singular y cuenta mensajes recibidos."""
    if "/stream?streams=" in base_url:
        url = f"{base_url}{stream}"
    else:
        url = f"{base_url}/{stream}"
    count = 0
    error = ""
    start = asyncio.get_event_loop().time()
    try:
        async with websockets.connect(url, ping_interval=20, ping_timeout=10) as ws:
            while asyncio.get_event_loop().time() - start < duration:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    count += 1
                    if count == 1:
                        data = json.loads(msg) if isinstance(msg, str) else msg
                        # Si viene wrapped en {stream, data}, ver el data interno
                        inner = data.get("data", data) if isinstance(data, dict) else data
                        sample_keys = list(inner.keys()) if isinstance(inner, dict) else "non-dict"
                        error = f"keys={sample_keys}"
                except asyncio.TimeoutError:
                    pass
    except Exception as exc:
        error = f"ERROR: {type(exc).__name__}: {exc}"
    return market, stream, count, error


async def main():
    print(f"Testeando {len(STREAMS)} configs (8s cada uno, ~{len(STREAMS)*8}s total)...\n")
    print(f"  {'MARKET':<8} {'STREAM':<32} {'STATUS':<6} {'MSGS':>5}  RATE     INFO")
    print(f"  {'-'*7:<8} {'-'*31:<32} {'-'*5:<6} {'-'*4:>5}  {'-'*7}  {'-'*30}")
    for market, base_url, stream in STREAMS:
        m, s, n, info = await test_stream(market, base_url, stream, duration=8.0)
        rate = n / 8.0
        marker = "OK   " if n > 0 else "DEAD "
        endpoint_kind = "/stream?" if "/stream?" in base_url else "/ws/   "
        print(f"  {m:<8} {s:<32} {marker} {n:>5}  {rate:>5.1f}/s {endpoint_kind}  {info}")


asyncio.run(main())
