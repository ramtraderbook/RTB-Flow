"""Cliente REST async para Binance Futures API usando httpx."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from backend.utils.logger import get_logger

logger = get_logger(__name__)

RATE_LIMIT_THRESHOLD = 1000
REQUEST_TIMEOUT = 10.0
MAX_RETRIES = 3


class BinanceRESTClient:
    """Cliente asíncrono para el REST API de Binance Futures.

    Maneja rate limits leyendo el header X-MBX-USED-WEIGHT-1M y
    hace retry con backoff exponencial en errores 429 y 5xx.
    """

    def __init__(self, api_key: str, base_url: str) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._client: httpx.AsyncClient | None = None
        self._used_weight: int = 0

    async def __aenter__(self) -> BinanceRESTClient:
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers={"X-MBX-APIKEY": self._api_key},
            timeout=REQUEST_TIMEOUT,
        )
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    async def close(self) -> None:
        """Cierra el cliente HTTP."""
        if self._client:
            await self._client.aclose()
            self._client = None

    async def _request(self, method: str, path: str, *, raw: bool = False, **kwargs: Any) -> Any:
        """Ejecuta una request con retry y manejo de rate limits.

        Args:
            method: Método HTTP ('GET', 'POST', etc.).
            path: Ruta relativa al base_url.
            raw: Si True, retorna los bytes crudos de la respuesta (`response.content`)
                 en vez de parsear JSON — permite diferir el parseo fuera del event
                 loop (H5, ver `get_depth_raw`). Default False preserva el contrato
                 existente de todos los callers actuales.
            **kwargs: Parámetros adicionales para httpx.

        Returns:
            JSON parseado de la respuesta, o bytes crudos si raw=True.

        Raises:
            httpx.HTTPStatusError: Si falla después de todos los reintentos.
        """
        assert self._client is not None, "Cliente no inicializado; usar como context manager"

        delay = 1.0
        for attempt in range(1, MAX_RETRIES + 1):
            # Throttle si estamos cerca del rate limit
            if self._used_weight >= RATE_LIMIT_THRESHOLD:
                logger.warning(
                    "Rate limit cercano (%d). Esperando 2s.", self._used_weight
                )
                await asyncio.sleep(2.0)

            try:
                response = await self._client.request(method, path, **kwargs)

                # Actualizar peso consumido
                weight_header = response.headers.get("X-MBX-USED-WEIGHT-1M", "0")
                self._used_weight = int(weight_header) if weight_header.isdigit() else 0

                if response.status_code == 429:
                    retry_after = float(response.headers.get("Retry-After", delay))
                    logger.warning("Rate limit (429). Esperando %.1fs.", retry_after)
                    await asyncio.sleep(retry_after)
                    delay = min(delay * 2, 60.0)
                    continue

                response.raise_for_status()
                return response.content if raw else response.json()

            except httpx.HTTPStatusError as exc:
                if exc.response.status_code >= 500 and attempt < MAX_RETRIES:
                    # Incluir status code y path: sin ellos el operador no puede
                    # saber QUÉ endpoint está fallando ni con qué código.
                    logger.warning(
                        "Error 5xx (HTTP %d) en %s, intento %d/%d. Reintentando en %.1fs.",
                        exc.response.status_code, path, attempt, MAX_RETRIES, delay,
                    )
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 60.0)
                else:
                    raise

            except httpx.RequestError as exc:
                if attempt < MAX_RETRIES:
                    # Un httpx.RequestError pelado (ej. RequestError("")) formatea
                    # a string vacío, produciendo un log inútil "... intento 1/3: .".
                    # Siempre exponemos la clase de la excepción; si str(exc) está
                    # vacío caemos a repr, y además surfaceamos exc.__cause__ (httpx
                    # suele encadenar el OSError/error ssl subyacente) para no dejar
                    # el detalle en un opaco "RequestError()".
                    exc_detail = str(exc)
                    exc_detail = (
                        f"{type(exc).__name__}: {exc_detail}"
                        if exc_detail
                        else repr(exc)
                    )
                    if exc.__cause__ is not None:
                        exc_detail = f"{exc_detail} (causa: {exc.__cause__!r})"
                    # Incluir path: sin él no se sabe qué endpoint está flapeando.
                    logger.warning(
                        "Error de red en %s, intento %d/%d: %s. Reintentando en %.1fs.",
                        path, attempt, MAX_RETRIES, exc_detail, delay,
                    )
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 60.0)
                else:
                    raise

        raise RuntimeError(f"Fallaron {MAX_RETRIES} intentos para {path}")

    async def get_open_interest(self) -> dict:
        """Obtiene el Open Interest actual de BTCUSDT.

        Returns:
            Dict con 'oi' (float) y 'timestamp' (int ms).
        """
        data = await self._request("GET", "/fapi/v1/openInterest", params={"symbol": "BTCUSDT"})
        return {
            "oi": float(data["openInterest"]),
            "timestamp": int(data["time"]),
        }

    async def get_oi_history(self, period: str = "5m", limit: int = 30) -> list[dict]:
        """Obtiene historial de Open Interest.

        Args:
            period: Periodo de agrupación ('5m', '15m', '1h', etc.).
            limit: Número de registros a retornar (máx 500).

        Returns:
            Lista de dicts con 'oi', 'oi_value' y 'timestamp'.
        """
        data = await self._request(
            "GET",
            "/futures/data/openInterestHist",
            params={"symbol": "BTCUSDT", "period": period, "limit": limit},
        )
        return [
            {
                "oi": float(item["sumOpenInterest"]),
                "oi_value": float(item["sumOpenInterestValue"]),
                "timestamp": int(item["timestamp"]),
            }
            for item in data
        ]


    async def get_top_position_ratio_history(self, period: str = "5m", limit: int = 30) -> list[dict]:
        """Obtiene historial de Top Trader Long/Short Ratio (Posiciones/Dinero).

        Args:
            period: Periodo ('5m', '15m', '1h', etc.).
            limit: Número de registros (máx 500).

        Returns:
            Lista de dicts con 'longAccount', 'shortAccount', 'longShortRatio', 'timestamp'.
        """
        data = await self._request(
            "GET",
            "/futures/data/topLongShortPositionRatio",
            params={"symbol": "BTCUSDT", "period": period, "limit": limit},
        )
        return data

    async def get_depth(self, symbol: str = "BTCUSDT", limit: int = 500) -> dict:
        """Obtiene el order book completo hasta limit niveles por lado.

        Args:
            symbol: Par de trading.
            limit: Profundidad (5, 10, 20, 50, 100, 500, 1000). Weight: 500->10.

        Returns:
            Dict con listas bids y asks de [precio, qty].
        """
        data = await self._request(
            "GET",
            "/fapi/v1/depth",
            params={"symbol": symbol, "limit": limit},
        )
        bids = [[float(p), float(q)] for p, q in data.get("bids", [])]
        asks = [[float(p), float(q)] for p, q in data.get("asks", [])]
        return {"bids": bids, "asks": asks}

    async def get_depth_raw(self, symbol: str = "BTCUSDT", limit: int = 500) -> bytes:
        """Igual a `get_depth` pero retorna los BYTES crudos de la respuesta (H5).

        Permite diferir el `json.loads` + conversión a float FUERA del event
        loop (ver `backend.main._parse_depth_snapshot`), evitando bloquear el
        loop con el parseo CPU-bound (~5-20ms) de un resync de emergencia del
        libro DOM. Uso EXCLUSIVO del carril live (`_periodic_depth_rest_fetch`)
        — no participa en ningún path de backtest/replay determinístico.

        Args:
            symbol: Par de trading.
            limit: Profundidad (5, 10, 20, 50, 100, 500, 1000).

        Returns:
            Bytes crudos del body de la respuesta REST (JSON sin parsear).
        """
        return await self._request(
            "GET",
            "/fapi/v1/depth",
            params={"symbol": symbol, "limit": limit},
            raw=True,
        )

    async def get_klines(
        self,
        interval: str = "5m",
        limit: int = 100,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> list:
        """Obtiene klines (OHLCV) de BTCUSDT Futures.

        Args:
            interval: Intervalo temporal ('1m', '5m', '1h', etc.).
            limit: Número de velas a retornar.
            start_ms: Timestamp de inicio en ms (opcional, para rango histórico).
            end_ms: Timestamp de fin en ms (opcional, para rango histórico).

        Returns:
            Lista de listas con datos OHLCV de Binance.
        """
        params: dict[str, Any] = {"symbol": "BTCUSDT", "interval": interval, "limit": limit}
        if start_ms is not None:
            params["startTime"] = int(start_ms)
        if end_ms is not None:
            params["endTime"] = int(end_ms)
        return await self._request("GET", "/fapi/v1/klines", params=params)
