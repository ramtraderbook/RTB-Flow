"""OBDepthCalculator — liquidez a distintos porcentajes del precio."""
from __future__ import annotations
import time

from backend.utils.poller_health import PollerHealth


class OBDepthCalculator:
    """Calcula liquidez disponible a 1%, 2%, 5%, 10% del precio actual."""

    def __init__(self, rest_client=None) -> None:
        self.rest_client = rest_client
        self._deep_bids: dict[float, float] = {}
        self._deep_asks: dict[float, float] = {}
        self._last_rest_update: float = 0.0
        self._indicators: dict = {}
        # H9.2: `update_rest_depth` traga sus propias excepciones (silencioso
        # por diseño — un fallo puntual no debe tumbar el indicador), así que
        # el health tiene que registrarse ACÁ, en el mismo try/except que ve
        # el error real — un wrapper externo (ej. el loop de DepthModule)
        # nunca vería la excepción propagarse y quedaría siempre en "success".
        self.health = PollerHealth("ob_depth")

    def update(self, bids: dict[float, float], asks: dict[float, float], mid_price: float) -> None:
        """Actualiza métricas con snapshot actual del DOM."""
        if not mid_price:
            return

        pct_levels = [1, 2]
        result: dict = {}

        for pct in pct_levels:
            low = mid_price * (1 - pct / 100)
            high = mid_price * (1 + pct / 100)

            bid_depth = sum(qty for price, qty in bids.items() if price >= low)
            ask_depth = sum(qty for price, qty in asks.items() if price <= high)
            total = bid_depth + ask_depth
            ratio = bid_depth / ask_depth if ask_depth > 0 else 0.0

            result[f"ob_depth_bid_{pct}pct"] = bid_depth
            result[f"ob_depth_ask_{pct}pct"] = ask_depth
            result[f"ob_depth_ratio_{pct}pct"] = ratio
            result[f"ob_depth_total_{pct}pct"] = total

        # 5% and 10% use deep book if available, else current snapshot
        for pct in [5, 10]:
            low = mid_price * (1 - pct / 100)
            high = mid_price * (1 + pct / 100)

            deep_b = self._deep_bids if self._deep_bids else bids
            deep_a = self._deep_asks if self._deep_asks else asks

            bid_depth = sum(qty for price, qty in deep_b.items() if price >= low)
            ask_depth = sum(qty for price, qty in deep_a.items() if price <= high)
            total = bid_depth + ask_depth
            ratio = bid_depth / ask_depth if ask_depth > 0 else 0.0

            result[f"ob_depth_bid_{pct}pct"] = bid_depth
            result[f"ob_depth_ask_{pct}pct"] = ask_depth
            result[f"ob_depth_ratio_{pct}pct"] = ratio
            result[f"ob_depth_total_{pct}pct"] = total

        # Pressure based on 5% ratio
        ratio_5 = result.get("ob_depth_ratio_5pct", 1.0)
        if ratio_5 > 1.3:
            pressure = "BID_HEAVY"
        elif ratio_5 < 0.7:
            pressure = "ASK_HEAVY"
        else:
            pressure = "BALANCED"
        result["ob_depth_pressure"] = pressure

        self._indicators = result

    async def update_rest_depth(self, rest_client) -> bool:
        """Refresca orderbook profundo via REST (limit=1000).

        Retorna True si el refresh REST realmente actualizó el deep book
        (H9.2: antes de exponer `.health`, el llamador de este método no
        tenía forma de distinguir un refresh real de uno silenciosamente
        fallido — el `except Exception: pass` original nunca dejaba
        escapar la excepción, así que un wrapper externo que hiciera
        `try/except` alrededor de la llamada SIEMPRE caía en su rama de
        éxito, tocara o no freshness sobre un dato que en realidad no se
        actualizó).
        """
        try:
            data = await rest_client.get_order_book(limit=1000)
            if data:
                self._deep_bids = {float(b[0]): float(b[1]) for b in data.get("bids", [])}
                self._deep_asks = {float(a[0]): float(a[1]) for a in data.get("asks", [])}
                self._last_rest_update = time.time()
                self.health.record_success()
                return True
            # C4: respuesta falsy (`{}`/None — proxy degradado, body 200
            # vacío) = poll que NO produjo datos usables → cuenta como fallo
            # del poller para que el panel muestre la degradación. Freshness
            # NO se toca en este path (correctamente queda stale — el touch
            # depende del return value en DepthModule).
            self.health.record_error(RuntimeError("empty/None REST response"))
            return False
        except Exception as exc:
            self.health.record_error(exc)
            return False

    def get_indicators(self) -> dict:
        return dict(self._indicators)
