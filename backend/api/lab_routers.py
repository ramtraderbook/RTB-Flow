"""Routers compartidos por el backend Data y la aplicación Lab."""

import ipaddress

from backend.api.cache_routes import router as cache_router

try:
    from backend_nautilus.api.backtest_routes import router as nautilus_backtest_router
    _NAUTILUS_API_AVAILABLE = True
except ImportError:
    _NAUTILUS_API_AVAILABLE = False
    nautilus_backtest_router = None

try:
    from backend_nautilus.api.live_routes import router as nautilus_live_router
    _NAUTILUS_LIVE_AVAILABLE = True
except ImportError:
    _NAUTILUS_LIVE_AVAILABLE = False
    nautilus_live_router = None

try:
    from backend_nautilus.api.fleet_routes import router as nautilus_fleet_router
    _NAUTILUS_FLEET_AVAILABLE = True
except ImportError:
    _NAUTILUS_FLEET_AVAILABLE = False
    nautilus_fleet_router = None

try:
    from backend_nautilus.api.robustness_routes import router as nautilus_robustness_router
    _NAUTILUS_ROBUSTNESS_AVAILABLE = True
except ImportError:
    _NAUTILUS_ROBUSTNESS_AVAILABLE = False
    nautilus_robustness_router = None

try:
    from backend_nautilus.api.wfo_routes import router as nautilus_wfo_router
    _NAUTILUS_WFO_AVAILABLE = True
except ImportError:
    _NAUTILUS_WFO_AVAILABLE = False
    nautilus_wfo_router = None

try:
    from backend_nautilus.api.scenarios_routes import router as nautilus_scenarios_router
    _NAUTILUS_SCENARIOS_AVAILABLE = True
except ImportError:
    _NAUTILUS_SCENARIOS_AVAILABLE = False
    nautilus_scenarios_router = None

try:
    from backend_nautilus.api.campaign_routes import router as nautilus_campaign_router
    _NAUTILUS_CAMPAIGN_AVAILABLE = True
except ImportError:
    _NAUTILUS_CAMPAIGN_AVAILABLE = False
    nautilus_campaign_router = None


def available_lab_routers():
    """Devuelve los routers disponibles en el orden de montaje original."""
    return [router for router in (
        cache_router, nautilus_backtest_router, nautilus_live_router,
        nautilus_fleet_router, nautilus_robustness_router, nautilus_wfo_router,
        nautilus_scenarios_router, nautilus_campaign_router,
    ) if router is not None]


def warn_if_live_api_unprotected(host: str, token: str, logger) -> None:
    """Advierte si la API live queda expuesta sin token de autenticación."""
    normalized_host = host.strip().lower()
    try:
        is_loopback = ipaddress.ip_address(normalized_host).is_loopback
    except ValueError:
        is_loopback = normalized_host == "localhost"

    if not is_loopback and not token:
        logger.warning(
            "RTB_LIVE_API_TOKEN está vacío y el backend escucha en host no loopback (%s); "
            "configure el token antes de exponer la API live.",
            host,
        )
