"""Configuración global del backend RTB-Flow v1.0."""

import logging
import os

from pydantic_settings import BaseSettings, SettingsConfigDict

# Standard-library logger (avoids importing backend.utils.logger this early and
# risking a circular import — config is loaded before most of the backend).
_config_logger = logging.getLogger(__name__)

from backend.runtime_limits import (
    DEPTH_FRESHNESS_MAX_AGE,
    WS_CLOSE_TIMEOUT,
    WS_MAX_QUEUE,
    WS_MAX_RECONNECT_DELAY,
    WS_MAX_SIZE,
    WS_PING_INTERVAL,
    WS_PING_TIMEOUT,
    WS_RECONNECT_DELAY,
    WS_SLOW_MESSAGE_WARN_SECONDS,
)


class Settings(BaseSettings):
    """Configuración cargada desde variables de entorno o archivo .env."""

    # Absolute path: the SPE nightly task (and any other scheduled process)
    # may start outside the project root; a relative ".env" was not found
    # from C:\Windows\System32 and the import died with a ValidationError.
    model_config = SettingsConfigDict(
        env_file=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    )

    binance_api_key: str
    binance_api_secret: str
    binance_futures_testnet_api_key: str = ""
    binance_futures_testnet_api_secret: str = ""
    symbol: str = "BTCUSDT"
    use_testnet: bool = False
    backend_host: str = "0.0.0.0"
    backend_port: int = 8000
    anthropic_api_key: str = ""
    # ── Claves de proveedores LLM ──────────────────────────────────────────────
    opencode_zen_api_key: str = ""
    # OpenAI directo (Responses API). openai_base_url vacío = base_url del catalog.
    openai_api_key: str = ""
    openai_base_url: str = ""
    opencode_zen_base_url: str = "https://opencode.ai/zen/v1"
    # ── AI Analysis Engine — API key y modelo dedicados ───────────────────────
    ai_analysis_zen_api_key: str = ""
    ai_analysis_default_model: str = "claude-sonnet-5-5"
    ai_analysis_dump_raw: bool = False
    ai_analysis_throttle_seconds: int = 60
    # ── AI Analysis Engine — horizonte swing (ver docs/AI_MODULE.md) ──────────
    # Piso absoluto de tamano para que un muro DOM sea "estructural". El umbral
    # 3x-promedio es RELATIVO al libro: en un libro delgado, 3x pueden ser 20 BTC.
    ai_analysis_dom_min_wall_btc: float = 50.0
    # Ventana del analisis de muros persistentes (DepthRecorder 30s/SQLite).
    # Maximo aceptado por WallPersistenceAnalyzer/endpoint: 168h (7 dias).
    ai_analysis_persistent_walls_hours: int = 168
    # Rango de precio del analisis de persistencia, en % alrededor del precio.
    ai_analysis_persistent_walls_range_pct: float = 3.0
    # ── Muros persistentes (WallPersistenceAnalyzer, historial DepthRecorder) ──
    # Calibracion por mercado: un operador debe poder tocarlos sin editar codigo.
    # La seleccion es un RANKING por peso sostenido, no un umbral de significancia
    # (el "3x el promedio" es inalcanzable sobre datos promediados en el tiempo —
    # ver el docstring del analyzer). Por eso el piso absoluto en BTC importa: es
    # lo unico que evita listar niveles triviales en un libro flaco.
    wall_persistence_top_n: int = 6
    wall_persistence_min_wall_btc: float = 25.0
    # 0.15, no 0.30: el conteo pasó a ser POR LADO y con 0.30 un nivel que alterna
    # de lado en una semana volatil quedaba descartado de ambos lados.
    wall_persistence_min_appearances_pct: float = 0.15
    # Edad maxima del analisis anterior para memoria narrativa y scorecard.
    # 168h = 7 dias: un call de horizonte semanal no se puede evaluar a las 48h.
    ai_analysis_memory_max_age_hours: float = 168.0
    # ── Configuracion global LLM ───────────────────────────────────────────────
    llm_default_provider: str = "anthropic"
    llm_default_model: str = "claude-sonnet-5-5"
    llm_max_retries: int = 3
    llm_timeout_seconds: float = 120.0
    llm_temperature: float = 0.7
    llm_max_tokens: int = 8192
    # ── Config existente ───────────────────────────────────────────────────────
    frontend_broadcast_pressure_enabled: bool = True
    write_queue_maxsize: int = 256
    write_queue_stats_interval_s: float = 60.0
    # Path al intérprete .venv-nautilus usado para spawnear el worker Nautilus.
    # Se lee del .env (este campo) o de os.environ (fallback para scripts).
    nautilus_venv_path: str = ""

    @property
    def ws_url(self) -> str:
        """URL legacy del WebSocket de Binance Futures.

        Se mantiene por compatibilidad con tooling viejo. Para market data live
        usar `stream_urls`, porque Binance separó Futures en /public y /market.
        """
        if self.use_testnet:
            return "wss://stream.binancefuture.com/ws"
        return "wss://fstream.binance.com/ws"

    @property
    def futures_public_ws_base(self) -> str:
        """Base WS para streams públicos high-frequency de Futures."""
        if self.use_testnet:
            return "wss://stream.binancefuture.com/ws"
        return "wss://fstream.binance.com/public"

    @property
    def futures_market_ws_base(self) -> str:
        """Base WS para market streams regulares de Futures."""
        if self.use_testnet:
            return "wss://stream.binancefuture.com/ws"
        return "wss://fstream.binance.com/market"

    @property
    def rest_url(self) -> str:
        """URL base del REST API de Binance Futures."""
        if self.use_testnet:
            return "https://testnet.binancefuture.com"
        return "https://fapi.binance.com"

    @property
    def stream_url(self) -> str:
        """URL legacy del combined stream con los 4 streams necesarios.

        Desde 2026-04-24 Binance Futures dejó de emitir datos de /market en
        URLs legacy. Mantener esta propiedad evita romper imports externos, pero
        el backend live debe usar `stream_urls`.
        """
        symbol = self.symbol.lower()
        base = self.ws_url.replace("/ws", "")
        streams = (
            f"{symbol}@aggTrade"
            f"/{symbol}@depth@100ms"
            f"/{symbol}@markPrice@1s"
            f"/{symbol}@forceOrder"
        )
        return f"{base}/stream?streams={streams}"

    @property
    def stream_urls(self) -> list[str]:
        """URLs live de Futures separadas por categoría oficial Binance.

        Binance USDⓈ-M Futures separa WebSockets en:
        - /public: depth/bookTicker y otros feeds high-frequency.
        - /market: aggTrade, markPrice, forceOrder, kline, ticker, etc.

        No se deben mezclar depth y market feeds en una URL legacy única porque
        markPrice/aggTrade/forceOrder dejan de empujar datos.
        """
        symbol = self.symbol.lower()

        if self.use_testnet:
            return [self.stream_url]

        market_streams = "/".join(
            (
                f"{symbol}@aggTrade",
                f"{symbol}@markPrice@1s",
                f"{symbol}@forceOrder",
            )
        )
        public_streams = f"{symbol}@depth@100ms"

        return [
            f"{self.futures_market_ws_base}/stream?streams={market_streams}",
            f"{self.futures_public_ws_base}/stream?streams={public_streams}",
        ]

# Constantes del sistema
TIMEFRAMES: dict[str, int] = {
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1D": 86400,
}

# Delta Acumulado — ventana de barras por timeframe
# Cada TF tiene una ventana ajustada a su horizonte operativo:
#   5m  → 96 barras ≈ 8h  (sesión completa Asia+Europa o Europa+NY — contexto de scalping)
#   15m → 64 barras ≈ 16h (día completo con estructura de sesiones — contexto intradía)
#   1h  → 24 barras ≈ 1d  (día operativo completo — sesgo intradía sin volverse macro)
#   4h  → 42 barras ≈ 7d  (semana completa de swings — contexto de posiciones y IA)
#   1D  → 30 barras ≈ 1m  (mes completo — ciclo macro corto para IA)
DELTA_ACCUM_BARS_BY_TF: dict[str, int] = {
    "5m":  96,
    "15m": 64,
    "1h":  24,
    "4h":  42,
    "1D":  30,
}

# Label legible del horizonte por TF (para frontend)
DELTA_ACCUM_LABEL_BY_TF: dict[str, str] = {
    "5m":  "8h",
    "15m": "16h",
    "1h":  "1d",
    "4h":  "7d",
    "1D":  "1m",
}

DOM_GROUP_SIZE: int = 250     # Default de agrupación (el frontend puede cambiarla dinámicamente)
DOM_LEVELS: int = 25          # Niveles de $250 hacia arriba y hacia abajo del precio actual
AGGRESSIVE_THRESHOLD_WHALE: float = 0.1
AGGRESSIVE_THRESHOLD_LARGE: float = 0.01
DOM_REST_INTERVAL: int = 3          # Segundos entre fetch REST del order book profundo
OI_POLL_INTERVAL: int = 60
# Usado por la clase legacy `AggressiveOrders` (backend/engine/aggressive_orders.py).
# El indicador OrderFlow "aggressive" (backend/indicators/orderflow/aggressive.py y su
# contraparte Nautilus backend_nautilus/indicators/orderflow/aggressive.py) NO consume
# esta constante: mantiene su propio cap hardcodeado de 5000 (`deque(maxlen=5000)` +
# `_trim_old`/`_trim_whale_buy`/`_trim_whale_sell` con `max_keep=5000`), mayor a propósito.
# No "corregir" el indicador para que use este 500 — son dos buffers distintos con
# distinto propósito.
MAX_AGGRESSIVE_ORDERS: int = 500
MAX_LIQUIDATIONS: int = 200
# Módulo 3.2 — Profundidad
WALL_THRESHOLD_BTC: float = 5.0           # BTC para considerar un wall
WALL_THRESHOLD_SIGMA: float = 2.0         # desviaciones estándar para wall
PULLING_SIGNIFICANT_BTC: float = 0.5     # BTC para pulling significativo
STACKING_SIGNIFICANT_BTC: float = 0.5    # BTC para stacking significativo
PAY_MOVE_MIN_BTC: float = 1.0            # BTC mínimo para pay up/down
LTHT_THRESHOLD_MINUTES: int = 10         # minutos para clasificar como LTHT
SPOOFING_QTY_MIN_BTC: float = 2.0        # BTC mínimo para spoofing
DEPTH_INDICATOR_THROTTLE_S: float = 0.5  # segundos entre actualizaciones de indicadores
INDICATOR_SCHEDULER_INTERVAL_S: float = 2.0

# Settings are created on first use. Importing constants alone (as Lab's
# research router does) must not require exchange credentials; Data imports
# settings explicitly and therefore retains its fail-fast validation.

# ── Nautilus integration ──────────────────────────────────────────────────────
# Path to the .venv-nautilus Python interpreter used to spawn the Nautilus
# batch worker subprocess.  Resolution order:
#   1. Explicit config: .env (Settings.nautilus_venv_path) or NAUTILUS_VENV_PATH
#      environment variable — used only if it points to an existing executable.
#   2. Auto-detected repo-local venv: <repo_root>/.venv-nautilus/{Scripts/python.exe
#      on Windows | bin/python on POSIX} — so a standard checkout works out of the
#      box without manual .env configuration.
#   3. Empty string if neither resolves (caller must validate and surface a clear
#      error). A stale/incorrect explicit path no longer silently breaks the
#      Nautilus path: it is ignored in favour of the auto-detected venv when present.
# Override only needed for non-standard venv locations:
#   NAUTILUS_VENV_PATH=C:/path/to/.venv-nautilus/Scripts/python.exe
def _resolve_nautilus_venv_path() -> str:
    """Resolve the Nautilus venv Python executable (see resolution order above)."""
    configured = settings.nautilus_venv_path or os.environ.get("NAUTILUS_VENV_PATH", "")
    if configured and os.path.isfile(configured):
        return configured

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    venv_dir = os.path.join(repo_root, ".venv-nautilus")
    candidates = (
        os.path.join(venv_dir, "Scripts", "python.exe"),  # Windows
        os.path.join(venv_dir, "bin", "python"),          # POSIX
    )
    for candidate in candidates:
        if os.path.isfile(candidate):
            if configured:
                # An explicit path was set but does not exist; we are overriding
                # it with the auto-detected repo venv. Surface this — a user who
                # intentionally pointed at a non-standard venv must know it was
                # ignored (the two venvs have different installed packages).
                _config_logger.warning(
                    "NAUTILUS_VENV_PATH '%s' not found; using auto-detected repo venv '%s'",
                    configured, candidate,
                )
            return candidate

    # Neither an existing explicit path nor an auto-detected venv resolved.
    # Returns the configured value AS-IS — which may be empty OR a stale,
    # non-existent path. It is intentionally returned truthy when non-empty so
    # the caller's error message can show what was attempted. Callers MUST
    # validate existence with os.path.isfile, never treat truthiness as "valid".
    return configured


def __getattr__(name: str):
    if name == "settings":
        value = Settings()
    elif name == "NAUTILUS_VENV_PATH":
        globals()["settings"] = globals().get("settings") or Settings()
        value = _resolve_nautilus_venv_path()
    else:
        raise AttributeError(name)
    globals()[name] = value
    return value
