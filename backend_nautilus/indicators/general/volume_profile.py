"""VolumeProfileCalculator: VPOC, VAH, VAL, Position, Tap y Naked VPOCs.

Arquitectura por timeframe:
- 4h/1D/1W: trades en vivo (update_trade)
- 1M: klines 1h históricos (720 klines), actualizado al cierre diario
- 6M: klines 1D históricos (180 klines), actualizado al cierre diario
- 1Y: klines 1D históricos (365 klines), actualizado al cierre diario
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
import functools

from backend_nautilus.indicators.errors import MissingSimTimeError
from typing import Literal

logger = logging.getLogger(__name__)

# ─── Constantes ───────────────────────────────────────────────────────────────
TICK_SIZE = 10.0         # Bin de $10
VALUE_AREA_PCT = 0.70    # 70% del volumen para VAH/VAL

# HVN/LVN noise gates: fracción del volumen del VPOC (price/scale invariant).
# HVN: un pico local debe tener >= 30% del volumen del nodo dominante para
# calificar como estructura relevante (no ruido menor).
# LVN: un valle local debe tener <= 20% del volumen del nodo dominante para
# calificar como zona de baja liquidez genuina (no una simple fluctuación).
HVN_MIN_VPOC_FRACTION = 0.30
LVN_MAX_VPOC_FRACTION = 0.20

# Profile shape thresholds: vpoc_position = (vpoc_price - min_price) /
# (max_price - min_price) in [0,1], price-range-normalized (not
# index-normalized) so gaps in the histogram don't distort the region test.
# Symmetric +-0.15 around the midpoint -> lower/middle/upper thirds.
# Heuristic, tunable defaults (p2c).
PROFILE_SHAPE_UPPER_THRESHOLD = 0.65
PROFILE_SHAPE_LOWER_THRESHOLD = 0.35
# Minimum bin separation (in profile bucket indices) between two HVN peaks to
# qualify as a genuine DOUBLE_DISTRIBUTION (not adjacent noise). ~$30 at the
# $10 tick size.
PROFILE_SHAPE_MIN_PEAK_SEPARATION = 3

# Timeframes: (period_seconds, source, tap_cooldown_seconds)
# source: "trade" = trades en vivo, "kline_1h" = klines 1h, "kline_1d" = klines 1d
TIMEFRAMES_VP: dict[str, tuple[int, Literal["trade", "kline_1h", "kline_1d"], int]] = {
    "4h":  (14_400,  "trade",    60),
    "1D":  (86_400,  "trade",   180),
    "1W":  (604_800, "trade",   300),
    "1M":  (0,       "kline_1h", 300),
    "6M":  (0,       "kline_1d", 600),
    "1Y":  (0,       "kline_1d", 600),
}

# Naked VPOC: máximo almacenado por timeframe
# B2 fix: "4h" and "daily" (1D) are now INDEPENDENT storage categories (each
# with its own FIFO + cap) — 4h closes 6x/day and was previously sharing one
# FIFO(30) with 1D under a single "daily" bucket, so a burst of 4h VPOCs
# would `pop(0)` out still-unvisited 1D naked VPOCs (fidelity bug: a 1D VPOC
# should only be evicted by cap pressure from OTHER 1D VPOCs, never by a
# faster-forming 4h one). The "naked_vpocs_daily" / "naked_vpoc_daily_tap"
# PUBLIC output keys still fold 4h+daily together (unchanged external
# contract) — only the internal storage/eviction is split.
MAX_NAKED_VPOCS: dict[str, int] = {
    "4h":      30,
    "daily":   30,
    "weekly":  12,
    "monthly":  6,
}

# Tolerancia absoluta para detectar "toque" de un nivel ($5 = 0.5 * TICK_SIZE)
_TAP_TOLERANCE = 0.5 * TICK_SIZE  # $5


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _bucket(price: float) -> float:
    """Redondea precio al tick size (piso)."""
    return math.floor(price / TICK_SIZE) * TICK_SIZE


def _is_new_week(ts_ms: int, current_week_start: int) -> bool:
    """Detecta si el timestamp pertenece a una semana nueva (lunes 00:00 UTC)."""
    return _week_start_ms(ts_ms) > current_week_start


def _week_start_ms(ts_ms: int) -> int:
    """Calcula el inicio de semana UTC (lunes 00:00) para un timestamp."""
    dt = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
    monday = dt - timedelta(days=dt.weekday())
    monday_start = monday.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(monday_start.timestamp() * 1000)


def _is_new_month(ts_ms: int, current_month_start: int) -> bool:
    """Detecta si el timestamp pertenece a un mes nuevo."""
    dt = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
    first_of_month = dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return int(first_of_month.timestamp() * 1000) > current_month_start


def _period_start_ms(ts_ms: int, duration_s: int) -> int:
    """Calcula el inicio del período para un timestamp dado (duración en segundos)."""
    return (ts_ms // 1000 // duration_s) * duration_s * 1000


def _pct_diff(price: float, level: float) -> float | None:
    """Distancia porcentual de `price` respecto a `level`: (price - level) / level * 100.

    Retorna None si `level` o `price` son falsy (evita división por cero).
    Defensivo, no un sentinel de warmup: dentro de `if vp:` vpoc/vah siempre
    son buckets positivos reales.
    """
    if not level or not price:
        return None
    return (price - level) / level * 100


def _find_nearest_nodes(
    profile: dict, price: float, sorted_levels: list | None = None
) -> tuple[float | None, float | None]:
    """Encuentra el High-Volume Node y Low-Volume Node más cercanos a `price`.

    Escanea `sorted_levels = sorted(profile.items())` (bins ascendentes por
    precio) buscando extremos locales estrictos con ventana=1 (sin
    price-gap awareness). Los bins de borde (i=0, i=n-1) nunca califican.

    HVN candidato: `vol[i] > vol[i-1] and vol[i] > vol[i+1]` y
    `vol[i] >= HVN_MIN_VPOC_FRACTION * vpoc_vol`.
    LVN candidato: `vol[i] < vol[i-1] and vol[i] < vol[i+1]` y
    `vol[i] <= LVN_MAX_VPOC_FRACTION * vpoc_vol`.

    Selección: el candidato más cercano a `price` vía
    `min(candidates, key=lambda p: abs(price - p))`. Empates resuelven al
    precio más bajo (orden ascendente + primer-match de `min()`).

    Returns:
        (hvn_price, lvn_price) — None por lado si no hay candidato calificado,
        o si el perfil tiene <3 bins, o si el volumen del VPOC es <= 0
        (perfil plano/vacío → sin extremo interior real).

    `sorted_levels`, si se pasa, debe ser exactamente `sorted(profile.items())`
    (las calculadoras lo cachean para no reordenar el perfil en cada publicación).
    """
    if not price:
        return None, None
    if sorted_levels is None:
        sorted_levels = sorted(profile.items())
    return _nearest_from_candidates(_scan_node_candidates(sorted_levels), price)


def _scan_node_candidates(sorted_levels: list) -> tuple[list[float], list[float]] | None:
    """Candidatos HVN/LVN de `_find_nearest_nodes`; no depende del precio actual.

    Returns None cuando no hay extremo interior posible (<3 bins o VPOC <= 0).
    """
    n = len(sorted_levels)
    if n < 3:
        return None

    vols = [v["vol"] for _, v in sorted_levels]
    vpoc_vol = max(vols)
    if vpoc_vol <= 0:
        return None

    hvn_candidates: list[float] = []
    lvn_candidates: list[float] = []
    for i in range(1, n - 1):
        vol_i = vols[i]
        prev_vol = vols[i - 1]
        next_vol = vols[i + 1]
        price_i = sorted_levels[i][0]
        if vol_i > prev_vol and vol_i > next_vol and vol_i >= HVN_MIN_VPOC_FRACTION * vpoc_vol:
            hvn_candidates.append(price_i)
        if vol_i < prev_vol and vol_i < next_vol and vol_i <= LVN_MAX_VPOC_FRACTION * vpoc_vol:
            lvn_candidates.append(price_i)
    return hvn_candidates, lvn_candidates


def _nearest_from_candidates(
    candidates: tuple[list[float], list[float]] | None, price: float
) -> tuple[float | None, float | None]:
    """Candidato más cercano a `price` por lado; empates al precio más bajo."""
    if candidates is None:
        return None, None
    hvn_candidates, lvn_candidates = candidates
    hvn = min(hvn_candidates, key=lambda p: abs(price - p)) if hvn_candidates else None
    lvn = min(lvn_candidates, key=lambda p: abs(price - p)) if lvn_candidates else None
    return hvn, lvn


def _classify_shape(
    profile: dict, vpoc_price: float | None, sorted_levels: list | None = None
) -> tuple[str | None, str | None]:
    """Clasifica la FORMA del histograma de Volume Profile y deriva un bias.

    Pure function sobre el perfil `$10`-bucketizado ya calculado (no consulta
    trades, klines ni otro estado de indicador). Sin lecturas de wall-clock —
    determinístico.

    Algoritmo (ver design.md "Classifier Algorithm"):
    1. Guards de warmup/degenerado -> (None, None): <3 bins poblados,
       `vpoc_price` falsy, volumen del VPOC <= 0, perfil plano
       (`min(vols) == max(vols)`), o rango de precio cero
       (`max_price == min_price`).
    2. DOUBLE_DISTRIBUTION (override, se chequea PRIMERO): reusa el scan de
       extremos locales estrictos de `_find_nearest_nodes` (HVN/LVN) para
       encontrar >=2 picos HVN separados por >= `PROFILE_SHAPE_MIN_PEAK_SEPARATION`
       bins, con un valle LVN entre ellos -> `("DOUBLE_DISTRIBUTION", "NEUTRAL")`.
    3. Si no hay bimodalidad: `vpoc_position = (vpoc_price - min_price) /
       (max_price - min_price)` en `[0,1]` (normalizado por rango de precio,
       no por índice — así los gaps del histograma no distorsionan el test):
       - `>= PROFILE_SHAPE_UPPER_THRESHOLD` -> `("P_SHAPE", "LONG")`
         (bulge arriba — letra "P" — short-covering rally).
       - `<= PROFILE_SHAPE_LOWER_THRESHOLD` -> `("B_SHAPE", "SHORT")`
         (bulge abajo — letra "b" — long-liquidation).
       - de lo contrario -> `("D_SHAPE", "NEUTRAL")` (balanceado, centrado).

    Returns:
        `(shape, bias)` donde `shape` ∈ {P_SHAPE, B_SHAPE, D_SHAPE,
        DOUBLE_DISTRIBUTION} y `bias` ∈ {LONG, SHORT, NEUTRAL}, o
        `(None, None)` en warmup/degenerado. Nunca un shape/bias default.
    """
    if not vpoc_price:
        return None, None
    if sorted_levels is None:
        sorted_levels = sorted(profile.items())
    n = len(sorted_levels)
    if n < 3:
        return None, None

    vols = [v["vol"] for _, v in sorted_levels]
    vpoc_vol = max(vols)
    if vpoc_vol <= 0 or min(vols) == max(vols):
        return None, None

    prices = [p for p, _ in sorted_levels]
    min_price, max_price = prices[0], prices[-1]
    if max_price == min_price:
        return None, None

    # 1. DOUBLE_DISTRIBUTION (override): >=2 picos HVN (extremo local
    # estricto, vol >= HVN_MIN_VPOC_FRACTION*vpoc_vol) separados por
    # >= PROFILE_SHAPE_MIN_PEAK_SEPARATION índices de bin, con un valle LVN
    # (vol <= LVN_MAX_VPOC_FRACTION*vpoc_vol) en algún índice entre ellos.
    hvn_indices: list[int] = []
    lvn_indices: list[int] = []
    for i in range(1, n - 1):
        vol_i = vols[i]
        prev_vol = vols[i - 1]
        next_vol = vols[i + 1]
        if vol_i > prev_vol and vol_i > next_vol and vol_i >= HVN_MIN_VPOC_FRACTION * vpoc_vol:
            hvn_indices.append(i)
        if vol_i < prev_vol and vol_i < next_vol and vol_i <= LVN_MAX_VPOC_FRACTION * vpoc_vol:
            lvn_indices.append(i)

    if len(hvn_indices) >= 2:
        for a in range(len(hvn_indices)):
            for b in range(a + 1, len(hvn_indices)):
                lo, hi = hvn_indices[a], hvn_indices[b]
                if hi - lo < PROFILE_SHAPE_MIN_PEAK_SEPARATION:
                    continue
                if any(lo < lvn_i < hi for lvn_i in lvn_indices):
                    return "DOUBLE_DISTRIBUTION", "NEUTRAL"

    # 2. Posición del VPOC normalizada por rango de precio.
    vpoc_position = (vpoc_price - min_price) / (max_price - min_price)
    if vpoc_position >= PROFILE_SHAPE_UPPER_THRESHOLD:
        return "P_SHAPE", "LONG"
    if vpoc_position <= PROFILE_SHAPE_LOWER_THRESHOLD:
        return "B_SHAPE", "SHORT"
    return "D_SHAPE", "NEUTRAL"


# ─── _TapTracker ──────────────────────────────────────────────────────────────

@functools.lru_cache(maxsize=4096)
def _parse_date_formed(date_formed: str) -> datetime:
    """`datetime.fromisoformat` de la fecha de un naked VPOC, cacheado.

    Función pura del string: la misma fecha se re-parseaba en cada publicación
    (~58 veces por publicación). Los errores no se cachean y se propagan igual.
    """
    return datetime.fromisoformat(date_formed.replace("Z", "+00:00"))


class _TapTracker:
    """Rastrea eventos de tap por nivel con cooldown por timeframe.

    Un "tap" es el primer toque de un nivel. Después del primer toque,
    el nivel entra en cooldown antes de poder generar otro tap.
    """

    def __init__(self) -> None:
        self._last_tap_time: dict[str, float] = {}   # key → timestamp en segundos del último tap
        self._cooldowns: dict[str, int] = {}          # key → cooldown en segundos

    def register_cooldown(self, key: str, cooldown_s: int) -> None:
        """Registra el cooldown para una key dada."""
        self._cooldowns[key] = cooldown_s

    def check_tap(self, key: str, price: float, level: float, tolerance: float, now_s: float) -> bool:
        """Verifica si price acaba de tocar un nivel.

        Returns:
            True si es un tap nuevo (no está en cooldown).
            False si está en cooldown o el precio no tocó el nivel.
        """
        if abs(price - level) > tolerance:
            return False
        last = self._last_tap_time.get(key, 0)
        cooldown = self._cooldowns.get(key, 180)
        if now_s - last < cooldown:
            return False
        self._last_tap_time[key] = now_s
        return True

    def is_active(self, key: str, now_s: float) -> bool:
        """Verifica si un tap está activo (aún dentro de la ventana de cooldown)."""
        last = self._last_tap_time.get(key, 0)
        cooldown = self._cooldowns.get(key, 180)
        return (now_s - last) < cooldown and last > 0


# ─── _VPCalculator ────────────────────────────────────────────────────────────

class _SortedLevelsMixin:
    """Cachea `sorted(self._profile.items())` mientras no cambie el set de buckets.

    Las entradas referencian los dicts vivos de cada bucket, así que las sumas
    in-place de volumen se ven sin reordenar. El set de buckets solo crece (los
    trades agregan claves) salvo en los métodos que limpian y rellenan el perfil,
    que invalidan el cache ANTES de recalcular; el chequeo de longitud cubre las
    claves nuevas. Las listas devueltas son de solo lectura.
    """

    _levels_cache: list | None = None

    def _sorted_levels(self) -> list:
        levels = self._levels_cache
        if levels is None or len(levels) != len(self._profile):
            levels = self._levels_cache = sorted(self._profile.items())
        return levels


class _VPCalculator(_SortedLevelsMixin):
    """Calcula VP para un timeframe basado en trades en vivo.

    Mantiene un perfil de volumen por bin de precio y calcula
    VPOC, VAH y VAL cuando se le solicita.
    """

    def __init__(self, timeframe: str, max_bars: int = 50) -> None:
        self.timeframe = timeframe
        self.max_bars = max_bars
        self._profile: dict[float, dict] = defaultdict(
            lambda: {"vol": 0.0, "buy": 0.0, "sell": 0.0}
        )
        self._bar_profiles: deque[dict] = deque(maxlen=max_bars)
        self._bar_start_ms: int = 0

    def add_trade(self, price: float, qty: float, is_maker: bool) -> None:
        """Agrega un trade al perfil del período actual."""
        key = _bucket(price)
        self._profile[key]["vol"] += qty
        if is_maker:
            self._profile[key]["sell"] += qty
        else:
            self._profile[key]["buy"] += qty

    def compute(self, include_profile: bool = True) -> dict:
        """Calcula VPOC, VAH, VAL del perfil actual.

        El algoritmo de Value Area expande desde el VPOC
        hacia arriba y abajo hasta acumular 70% del volumen total.

        Args:
            include_profile: incluye el perfil completo por bucket. Es costoso y
                solo hace falta para snapshots/debug; los indicadores publicados
                usan únicamente niveles escalares.
        """
        if not self._profile:
            return {}

        sorted_levels = self._sorted_levels()
        total_vol = sum(v["vol"] for v in self._profile.values())

        if total_vol == 0:
            return {}

        # VPOC = nivel con mayor volumen. Tie-break determinístico por precio:
        # sorted_levels está ordenado ascendente por precio, y max() retorna el
        # PRIMER máximo en caso de empate, por lo que ante volumen igual gana
        # el precio más bajo — elección del proyecto para determinismo (no hay
        # convención universal de POC tie-break: plataformas difieren entre
        # lowest/highest/closest-to-mid), no el orden de arribo.
        vpoc_price = max(sorted_levels, key=lambda x: x[1]["vol"])[0]

        # Value Area: expandir desde VPOC hasta 70%
        target = total_vol * VALUE_AREA_PCT
        included = {vpoc_price}
        accumulated = self._profile[vpoc_price]["vol"]
        prices = [p for p, _ in sorted_levels]

        vpoc_idx = prices.index(vpoc_price)
        up_idx = vpoc_idx + 1
        dn_idx = vpoc_idx - 1

        while accumulated < target:
            up_vol = self._profile.get(prices[up_idx], {}).get("vol", 0) if up_idx < len(prices) else 0
            dn_vol = self._profile.get(prices[dn_idx], {}).get("vol", 0) if dn_idx >= 0 else 0
            if up_vol == 0 and dn_vol == 0:
                break
            if up_vol >= dn_vol:
                if up_idx < len(prices):
                    accumulated += up_vol
                    included.add(prices[up_idx])
                    up_idx += 1
            else:
                if dn_idx >= 0:
                    accumulated += dn_vol
                    included.add(prices[dn_idx])
                    dn_idx -= 1

        vah = max(included)
        val = min(included)

        result = {
            "vpoc": vpoc_price,
            "vah": vah,
            "val": val,
            "total_volume": round(total_vol, 4),
        }
        if include_profile:
            result["profile"] = [
                {
                    "price": p,
                    "volume": round(v["vol"], 4),
                    "buy_vol": round(v["buy"], 4),
                    "sell_vol": round(v["sell"], 4),
                }
                for p, v in sorted_levels
            ]
        return result

    def seed_from_klines(self, klines: list[dict]) -> None:
        """Pre-carga el perfil desde klines históricos.

        Cada kline aporta su volumen al bin de su precio typical.
        Se usa al arranque para tener un perfil representativo
        del período actual sin esperar al primer cierre de barra.

        Args:
            klines: Lista de dicts con high, low, close, volume.
        """
        self._profile.clear()
        self._levels_cache = None
        for k in klines:
            h = k.get("high", 0)
            l = k.get("low", 0)
            c = k.get("close", 0)
            v = k.get("volume", 0)
            if h > 0 and l > 0 and c > 0 and v > 0:
                tp = (h + l + c) / 3
                key = _bucket(tp)
                self._profile[key]["vol"] += v
                # Can't distinguish buy/sell from klines, split 50/50
                self._profile[key]["buy"] += v * 0.5
                self._profile[key]["sell"] += v * 0.5

    def on_bar_close(self) -> dict:
        """Cierra la barra actual, guarda su perfil y resetea el buffer."""
        result = self.compute()
        if result:
            self._bar_profiles.append({**result, "bar_start_ms": self._bar_start_ms})
        self._profile = defaultdict(lambda: {"vol": 0.0, "buy": 0.0, "sell": 0.0})
        self._levels_cache = None
        return result


# ─── _KlineVPCalculator ────────────────────────────────────────────────────────

class _KlineVPCalculator(_SortedLevelsMixin):
    """Calcula VP para timeframes basados en klines históricos (1M, 6M, 1Y).

    Cada kline aporta su volumen al bin correspondiente a su precio typical.
    No mantiene barras cerradas internamente — recibe actualizaciones de klines
    desde module.py vía update_from_klines_1h / update_from_klines_1d.
    """

    def __init__(
        self,
        timeframe: str,
        kline_source: Literal["kline_1h", "kline_1d"],
        max_klines: int,
    ) -> None:
        self.timeframe = timeframe
        self.kline_source = kline_source
        self.max_klines = max_klines
        self._profile: dict[float, dict] = defaultdict(
            lambda: {"vol": 0.0, "buy": 0.0, "sell": 0.0}
        )
        self._klines: deque[dict] = deque(maxlen=max_klines)
        self._current: dict = {}
        # Candidatos HVN/LVN: el perfil kline solo cambia en _build_profile.
        self._node_candidates: tuple | None = None
        self._node_candidates_valid = False

    def _typical_price(self, kline: dict) -> float:
        """Precio typical = (H + L + C) / 3."""
        h = kline.get("high", 0)
        l = kline.get("low", 0)
        c = kline.get("close", 0)
        return (h + l + c) / 3

    def _build_profile(self) -> dict:
        """Construye el perfil de volumen desde los klines acumulados."""
        if not self._klines:
            return {}

        self._profile.clear()
        # Invalidar ANTES de rellenar: _compute() corre dentro de este método.
        self._levels_cache = None
        self._node_candidates_valid = False
        for k in self._klines:
            tp = self._typical_price(k)
            vol = k.get("volume", 0)
            if tp > 0 and vol > 0:
                key = _bucket(tp)
                self._profile[key]["vol"] += vol

        return self._compute()

    def _compute(self) -> dict:
        """Calcula VPOC, VAH, VAL a partir del perfil acumulado."""
        if not self._profile:
            return {}

        sorted_levels = self._sorted_levels()
        total_vol = sum(v["vol"] for v in self._profile.values())

        if total_vol == 0:
            return {}

        # Tie-break determinístico por precio (ver comentario en _VPCalculator.compute).
        vpoc_price = max(sorted_levels, key=lambda x: x[1]["vol"])[0]

        target = total_vol * VALUE_AREA_PCT
        included = {vpoc_price}
        accumulated = self._profile[vpoc_price]["vol"]
        prices = [p for p, _ in sorted_levels]

        vpoc_idx = prices.index(vpoc_price)
        up_idx = vpoc_idx + 1
        dn_idx = vpoc_idx - 1

        while accumulated < target:
            up_vol = self._profile.get(prices[up_idx], {}).get("vol", 0) if up_idx < len(prices) else 0
            dn_vol = self._profile.get(prices[dn_idx], {}).get("vol", 0) if dn_idx >= 0 else 0
            if up_vol == 0 and dn_vol == 0:
                break
            if up_vol >= dn_vol:
                if up_idx < len(prices):
                    accumulated += up_vol
                    included.add(prices[up_idx])
                    up_idx += 1
            else:
                if dn_idx >= 0:
                    accumulated += dn_vol
                    included.add(prices[dn_idx])
                    dn_idx -= 1

        vah = max(included)
        val = min(included)

        return {
            "vpoc": vpoc_price,
            "vah": vah,
            "val": val,
            "total_volume": round(total_vol, 4),
        }

    def update_from_klines_1h(self, klines: list[dict]) -> dict:
        """Actualiza el perfil con klines 1h (para 1M).

        Args:
            klines: Lista de dicts con high, low, close, volume, timestamp.
                    Se esperan 720 klines (30 días).

        Returns:
            Dict con vpoc, vah, val del perfil reconstruido.
        """
        self._klines.clear()
        for k in klines:
            self._klines.append(k)
        self._current = self._build_profile()
        return self._current

    def update_from_klines_1d(self, klines: list[dict]) -> dict:
        """Actualiza el perfil con klines 1D (para 6M y 1Y).

        Args:
            klines: Lista de dicts con high, low, close, volume, timestamp.
                    Se esperan 180 (6M) o 365 (1Y) klines.

        Returns:
            Dict con vpoc, vah, val del perfil reconstruido.
        """
        self._klines.clear()
        for k in klines:
            self._klines.append(k)
        self._current = self._build_profile()
        return self._current

    def nearest_nodes(self, price: float) -> tuple[float | None, float | None]:
        """Igual a `_find_nearest_nodes(self._profile, price)`, sin reescanear el perfil."""
        if not price:
            return None, None
        if not self._node_candidates_valid:
            self._node_candidates = _scan_node_candidates(self._sorted_levels())
            self._node_candidates_valid = True
        return _nearest_from_candidates(self._node_candidates, price)

    def get_current(self) -> dict:
        """Retorna el último cálculo de VPOC/VAH/VAL calculado."""
        return self._current

    def get_profile(self) -> dict:
        """Retorna el perfil de volumen actual (para REST API, no para WebSocket)."""
        return self._current


# ─── NakedVPOCTracker ────────────────────────────────────────────────────────

class NakedVPOCTracker:
    """Rastrea VPOCs que el precio no ha tocado desde su formación.

    Cada VPOC tiene: price, timeframe, date_formed, age_days.
    Se limita el almacenamiento por timeframe:
    - 4h: max 30 (FIFO independiente de "daily", ver B2 fix / MAX_NAKED_VPOCS)
    - daily (1D): max 30 (FIFO independiente de "4h")
    - weekly: max 12
    - monthly: max 6

    NOTA: el output público "naked_vpocs_daily" mergea las categorías
    internas "4h" + "daily" (cada una con su propio cap de 30) — por lo
    tanto ese output puede contener hasta 60 entradas, NO 30.
    """

    _TOLERANCE_BY_TF: dict[str, float] = {
        "4h":  0.0003,   # 0.03% → ~$27 en $90k
        "1D":  0.0005,   # 0.05% → ~$45 en $90k
        "1W":  0.0010,   # 0.10% → ~$90 en $90k
        "1M":  0.0010,   # 0.10% → ~$90 en $90k
        "6M":  0.0015,   # 0.15% → ~$135 en $90k
        "1Y":  0.0020,   # 0.20% → ~$180 en $90k
    }

    def __init__(self) -> None:
        self._vpocs: dict[str, list[dict]] = {
            "4h": [],
            "daily": [],
            "weekly": [],
            "monthly": [],
        }

    def _get_tolerance(self, timeframe: str, vpoc_price: float) -> float:
        """Tolerancia absoluta en USD basada en porcentaje por TF.

        `check_touched` repite esta misma cuenta inline (corre en cada trade);
        mantener ambas idénticas.
        """
        pct = self._TOLERANCE_BY_TF.get(timeframe, 0.0005)
        return vpoc_price * pct

    def _max_for_tf(self, tf_category: str) -> int:
        """Máximo de VPOCs almacenables por categoría."""
        return MAX_NAKED_VPOCS.get(tf_category, 30)

    def add(self, price: float, timeframe: str, date_formed: str, volume: float) -> None:
        """Agrega un naked VPOC al tracking.

        Args:
            price: Precio del VPOC.
            timeframe: Timeframe original (4h, 1D, 1W, 1M, 6M, 1Y).
            date_formed: Fecha de formación ISO.
            volume: Volumen total del perfil.
        """
        # Clasificar por categoría para el límite. B2 fix: "4h" and "1D" now
        # get INDEPENDENT FIFOs (see MAX_NAKED_VPOCS comment) — a 4h VPOC
        # can never evict a 1D one anymore, and vice versa.
        if timeframe in ("4h",):
            category = "4h"
        elif timeframe in ("1D",):
            category = "daily"
        elif timeframe in ("1W",):
            category = "weekly"
        else:
            category = "monthly"

        vpocs = self._vpocs[category]
        if len(vpocs) >= self._max_for_tf(category):
            vpocs.pop(0)

        vpocs.append({
            "price": round(price, 2),
            "timeframe": timeframe,
            "date_formed": date_formed,
            "volume": round(volume, 2),
        })

    def check_touched(self, current_price: float) -> tuple[list[dict], list[dict]]:
        """Verifica y remove VPOCs tocados.

        Returns:
            (removed, remaining_by_category) — VPOCs removidos y estado actual.
        """
        all_removed: list[dict] = []
        remaining: dict[str, list[dict]] = {}
        # Corre en cada trade: misma cuenta que _get_tolerance, inline.
        tolerance_by_tf = self._TOLERANCE_BY_TF

        for category, vpocs in self._vpocs.items():
            still_valid = []
            for vpoc in vpocs:
                vpoc_price = vpoc["price"]
                tol = vpoc_price * tolerance_by_tf.get(vpoc["timeframe"], 0.0005)
                if abs(current_price - vpoc_price) <= tol:
                    all_removed.append(vpoc)
                else:
                    still_valid.append(vpoc)
            remaining[category] = still_valid

        self._vpocs = remaining
        return all_removed, remaining

    def get_all_by_category(self) -> dict[str, list[dict]]:
        """Retorna todos los VPOCs por categoría."""
        return {cat: list(vpocs) for cat, vpocs in self._vpocs.items()}

    def get_all_flat(self) -> list[dict]:
        """Retorna todos los VPOCs aplanados en una lista."""
        result = []
        for vpocs in self._vpocs.values():
            result.extend(vpocs)
        return result

    def get_nearest(
        self, current_price: float, now_ts_s: float | None = None
    ) -> dict | None:
        """Encuentra el naked VPOC más cercano al precio actual.

        Args:
            current_price: precio actual.
            now_ts_s: sim-time del momento del query (en segundos, epoch).
                Requerido (>0) — el Actor siempre lo inyecta. Si es None/0
                se lanza MissingSimTimeError (ya NO cae a wall-clock).

        Returns:
            Dict con price, timeframe, date_formed, distance_usd, age_days
            o None si no hay VPOCs.
        """
        all_vpocs = self.get_all_flat()
        if not all_vpocs:
            return None

        nearest = min(all_vpocs, key=lambda v: abs(current_price - v["price"]))
        distance = abs(current_price - nearest["price"])

        # FIDELITY: requiere now_ts_s (sim-time) — el Actor siempre lo inyecta.
        if now_ts_s is None or now_ts_s <= 0:
            raise MissingSimTimeError(
                "VolumeProfileCalculator.get_nearest() requiere now_ts_s "
                "(sim-time) > 0. El Actor siempre lo inyecta desde "
                "current_ts_ms/1000 — recibir None/0 indica un wiring bug."
            )
        try:
            formed = datetime.fromisoformat(nearest["date_formed"].replace("Z", "+00:00"))
            now_dt = datetime.fromtimestamp(now_ts_s, tz=timezone.utc)
            age_days = (now_dt - formed).days
        except (ValueError, TypeError):
            age_days = 0

        return {
            "price": nearest["price"],
            "timeframe": nearest["timeframe"],
            "date_formed": nearest["date_formed"],
            "distance_usd": round(distance, 2),
            "age_days": age_days,
        }

    def check_naked_vpoc_tap(
        self,
        current_price: float,
        now_s: float,
        tap_tracker: _TapTracker,
    ) -> dict[str, bool]:
        """Detecta si el precio actual toca algún naked VPOC.

        Returns:
            Dict con naked_vpoc_{tf}_tap para cada timeframe de naked VPOC.
        """
        result: dict[str, bool] = {
            "naked_vpoc_daily_tap": False,
            "naked_vpoc_weekly_tap": False,
            "naked_vpoc_monthly_tap": False,
        }

        all_vpocs = self.get_all_flat()
        for vpoc in all_vpocs:
            key = f"naked_{vpoc['timeframe']}"
            if tap_tracker.check_tap(
                key, current_price, vpoc["price"], _TAP_TOLERANCE, now_s
            ):
                if vpoc["timeframe"] in ("4h", "1D"):
                    result["naked_vpoc_daily_tap"] = True
                elif vpoc["timeframe"] == "1W":
                    result["naked_vpoc_weekly_tap"] = True
                else:
                    result["naked_vpoc_monthly_tap"] = True

        return result


# Keep the original calculators available as a parity oracle. The native
# artifact identity is also recorded in this cache-hashed file so a repin
# necessarily changes the Cribado code hash.
PyVPCalculator = _VPCalculator
PyKlineVPCalculator = _KlineVPCalculator
PyNakedVPOCTracker = NakedVPOCTracker

from backend_nautilus.native.vp_native import (
    PINNED_SHA256 as _NATIVE_VP_PIN,
    RustVPCalculator as _VPCalculator,
    RustKlineVPCalculator as _KlineVPCalculator,
    RustNakedVPOCTracker as NakedVPOCTracker,
)

if _NATIVE_VP_PIN != "eb9988b9eb816d16d2836838b5922a111e38d402f95513341d455c6954834d28":
    raise RuntimeError("native VP pin differs from the cache-hashed indicator pin")

# ─── VolumeProfileCalculator ───────────────────────────────────────────────────

def _windowed_valid_kline_rows(klines: list, maxlen: int) -> list:
    """Replicate deque(maxlen) windowing, THEN the Python build-profile skip.

    Mirrors `_KlineVPCalculator`: rows enter the bounded window unfiltered and
    `_build_profile` ignores rows whose typical price or volume is not > 0
    (False for NaN). Order of operations matters for bit-identical output.
    """
    windowed = klines[-maxlen:] if len(klines) > maxlen else klines
    kept = []
    for k in windowed:
        tp = (k.get("high", 0) + k.get("low", 0) + k.get("close", 0)) / 3
        if tp > 0 and k.get("volume", 0) > 0:
            kept.append(k)
    return kept


class VolumeProfileCalculator:
    """Coordinador principal del Volume Profile.

    Gestiona:
    - _VPCalculator para 4h, 1D, 1W (trades en vivo)
    - _KlineVPCalculator para 1M, 6M, 1Y (klines históricos)
    - NakedVPOCTracker para naked VPOCs
    - _TapTracker para detectar taps con cooldown
    """

    def __init__(self) -> None:
        # --- Trade-based calculators (4h, 1D, 1W) ---
        self._trade_calcs: dict[str, _VPCalculator] = {}
        for tf in ("4h", "1D", "1W"):
            self._trade_calcs[tf] = _VPCalculator(tf)

        # --- Kline-based calculators (1M, 6M, 1Y) ---
        self._kline_calcs: dict[str, _KlineVPCalculator] = {
            "1M": _KlineVPCalculator("1M", "kline_1h", max_klines=720),
            "6M": _KlineVPCalculator("6M", "kline_1d", max_klines=180),
            "1Y": _KlineVPCalculator("1Y", "kline_1d", max_klines=365),
        }

        # --- Naked VPOC tracker ---
        self._naked = NakedVPOCTracker()

        # --- Tap tracker ---
        self._tap = _TapTracker()
        # Registrar cooldowns por timeframe
        for tf, (_, _, cooldown) in TIMEFRAMES_VP.items():
            self._tap.register_cooldown(f"vpoc_{tf}", cooldown)
            self._tap.register_cooldown(f"vah_{tf}", cooldown)
            self._tap.register_cooldown(f"val_{tf}", cooldown)
        # Cooldowns para naked VPOCs (usando el del timeframe original)
        for tf in ("4h", "1D"):
            self._tap.register_cooldown(f"naked_{tf}", TIMEFRAMES_VP["1D"][2])  # 180s
        self._tap.register_cooldown("naked_1W", TIMEFRAMES_VP["1W"][2])          # 300s
        self._tap.register_cooldown("naked_1M", TIMEFRAMES_VP["1M"][2])          # 300s
        self._tap.register_cooldown("naked_6M", TIMEFRAMES_VP["6M"][2])          # 600s
        self._tap.register_cooldown("naked_1Y", TIMEFRAMES_VP["1Y"][2])          # 600s

        # --- Estado interno ---
        self._current_price: float = 0.0
        self._current_ts_ms: int = 0
        # _calc_age_days: datetime de _current_ts_ms, recalculado solo si cambia.
        self._age_now_ts_ms: int | None = None
        self._age_now_dt: datetime | None = None
        self._bar_starts: dict[str, int] = {tf: 0 for tf in ("4h", "1D", "1W")}
        self._week_start_ms: int = 0
        self._month_start_ms: int = 0
        self._kline_1h_loaded: bool = False
        self._kline_1d_loaded: bool = False

    # ─── Carga histórica (SQLite) ─────────────────────────────────────────────

    def load_history(self, bar_profiles: list[dict], naked_vpocs: list[dict]) -> None:
        """Restaura el estado desde SQLite al iniciar el backend.

        Args:
            bar_profiles: Barras cerradas cargadas de DB (para naked VPOCs).
            naked_vpocs:  Naked VPOCs activos cargados de DB.
        """
        # TFs válidos para naked VPOCs (filtrar datos viejos de TFs eliminados como "1h")
        valid_tfs = {"4h", "1D", "1W", "1M", "6M", "1Y"}
        skipped = 0

        # Restaurar naked VPOCs
        for v in naked_vpocs:
            tf = v.get("timeframe", "")
            if tf not in valid_tfs:
                skipped += 1
                continue
            self._naked.add(
                price=v["price"],
                timeframe=tf,
                date_formed=v["date_formed"],
                volume=v.get("volume", 0.0),
            )

        if skipped:
            logger.info("VP: filtrados %d naked VPOCs con TF obsoleto", skipped)

        logger.info(
            "VP history restaurado: %d naked VPOCs (de %d en DB)",
            len(naked_vpocs) - skipped, len(naked_vpocs),
        )

    # ─── Actualización con trades (trade-based TFs) ──────────────────────────

    def update_trade(self, trade: dict) -> dict:
        """Actualiza con un trade. Solo actúa sobre TFs trade-based (4h, 1D, 1W).

        Returns:
            Dict con naked_vpocs_removed, closed_bars, new_naked_vpocs
            para persistencia en SQLite.
        """
        ts_ms = trade["timestamp"]
        price = trade["price"]
        qty = trade["quantity"]
        is_maker = trade.get("is_buyer_maker", False)
        self._current_price = price
        self._current_ts_ms = ts_ms

        now_s = ts_ms / 1000

        # Detectar naked VPOCs tocados
        removed, _ = self._naked.check_touched(price)

        closed_bars: list[dict] = []
        new_naked: list[dict] = []

        def _closed_period_label(tf: str, closed_bar_start_ms: int) -> str:
            dt = datetime.fromtimestamp(closed_bar_start_ms / 1000, tz=timezone.utc)
            if tf == "4h":
                return dt.strftime("%Y-%m-%d %H:%M")
            return dt.strftime("%Y-%m-%d")

        # ── 4h ────────────────────────────────────────────────────────────────
        closed_4h = self._update_trade_tf("4h", ts_ms, price, qty, is_maker)
        if closed_4h:
            date_str = _closed_period_label("4h", closed_4h["bar_start_ms"])
            closed_4h_bar = closed_4h["closed"]
            self._naked.add(closed_4h_bar["vpoc"], "4h", date_str, closed_4h_bar["total_volume"])
            closed_bars.append({
                "tf": "4h",
                "bar_start_ms": closed_4h["bar_start_ms"],
                "vpoc": closed_4h_bar["vpoc"],
                "vah": closed_4h_bar["vah"],
                "val": closed_4h_bar["val"],
                "total_volume": closed_4h_bar["total_volume"],
                "date_formed": date_str,
            })
            new_naked.append({
                "price": closed_4h_bar["vpoc"],
                "timeframe": "4h",
                "date_formed": date_str,
                "volume": closed_4h_bar["total_volume"],
            })

        # ── 1D ────────────────────────────────────────────────────────────────
        closed_1d = self._update_trade_tf("1D", ts_ms, price, qty, is_maker)
        if closed_1d:
            date_str = _closed_period_label("1D", closed_1d["bar_start_ms"])
            closed_1d_bar = closed_1d["closed"]
            self._naked.add(closed_1d_bar["vpoc"], "1D", date_str, closed_1d_bar["total_volume"])
            closed_bars.append({
                "tf": "1D",
                "bar_start_ms": closed_1d["bar_start_ms"],
                "vpoc": closed_1d_bar["vpoc"],
                "vah": closed_1d_bar["vah"],
                "val": closed_1d_bar["val"],
                "total_volume": closed_1d_bar["total_volume"],
                "date_formed": date_str,
            })
            new_naked.append({
                "price": closed_1d_bar["vpoc"],
                "timeframe": "1D",
                "date_formed": date_str,
                "volume": closed_1d_bar["total_volume"],
            })

        # ── 1W ────────────────────────────────────────────────────────────────
        closed_1w = self._update_trade_tf("1W", ts_ms, price, qty, is_maker)
        if closed_1w:
            date_str = _closed_period_label("1W", closed_1w["bar_start_ms"])
            closed_1w_bar = closed_1w["closed"]
            self._naked.add(closed_1w_bar["vpoc"], "1W", date_str, closed_1w_bar["total_volume"])
            closed_bars.append({
                "tf": "1W",
                "bar_start_ms": closed_1w["bar_start_ms"],
                "vpoc": closed_1w_bar["vpoc"],
                "vah": closed_1w_bar["vah"],
                "val": closed_1w_bar["val"],
                "total_volume": closed_1w_bar["total_volume"],
                "date_formed": date_str,
            })
            new_naked.append({
                "price": closed_1w_bar["vpoc"],
                "timeframe": "1W",
                "date_formed": date_str,
                "volume": closed_1w_bar["total_volume"],
            })

        return {
            "naked_vpocs_removed": removed,
            "closed_bars": closed_bars,
            "new_naked_vpocs": new_naked,
        }

    def _update_trade_tf(
        self,
        tf: str,
        ts_ms: int,
        price: float,
        qty: float,
        is_maker: bool,
    ) -> dict | None:
        """Actualiza un timeframe específico con un trade.

        Detecta cierre de barra y retorna los datos de la barra cerrada.
        """
        calc = self._trade_calcs[tf]
        period_s = TIMEFRAMES_VP[tf][0]

        if tf == "1W":
            # Semanal: detectar inicio de semana (lunes 00:00 UTC)
            if self._bar_starts[tf] == 0:
                self._bar_starts[tf] = _week_start_ms(ts_ms)
                calc._bar_start_ms = self._bar_starts[tf]
            if _is_new_week(ts_ms, self._bar_starts[tf]):
                closed_bar_start = self._bar_starts[tf]
                closed = calc.on_bar_close()
                self._bar_starts[tf] = _week_start_ms(ts_ms)
                calc._bar_start_ms = self._bar_starts[tf]
                calc.add_trade(price, qty, is_maker)
                if closed:
                    return {"closed": closed, "bar_start_ms": closed_bar_start}
                return None
        else:
            # 4h y 1D: cálculo estándar por duración
            ps = _period_start_ms(ts_ms, period_s)
            if self._bar_starts[tf] == 0:
                self._bar_starts[tf] = ps
                calc._bar_start_ms = ps
            if ps > self._bar_starts[tf]:
                closed_bar_start = self._bar_starts[tf]
                closed = calc.on_bar_close()
                self._bar_starts[tf] = ps
                calc._bar_start_ms = ps
                calc.add_trade(price, qty, is_maker)
                if closed:
                    return {"closed": closed, "bar_start_ms": closed_bar_start}
                return None

        calc.add_trade(price, qty, is_maker)
        return None

    # ─── Actualización con klines (kline-based TFs) ─────────────────────────
    # JD round 2 (JD-A-006 residual): the Python `_KlineVPCalculator` kept every
    # row inside its deque window and only skipped invalid rows in
    # `_build_profile` (`tp > 0 and vol > 0`, False for NaN). To stay
    # bit-identical, the native path must WINDOW FIRST and filter SECOND —
    # filtering before the window would shift which rows the window holds.

    def update_from_klines_1h(self, klines: list[dict]) -> None:
        """Actualiza el perfil 1M (monthly) con klines 1h.

        Args:
            klines: Lista de dicts con high, low, close, volume, timestamp.
                    Se esperan 720 klines (30 días).
        """
        if not klines:
            return
        self._kline_calcs["1M"].update_from_klines_1h(_windowed_valid_kline_rows(klines, 720))
        self._kline_1h_loaded = True
        logger.debug("VP 1M actualizado con %d klines 1h", len(klines))

    def update_from_klines_1d(self, klines: list[dict]) -> None:
        """Actualiza los perfiles 6M y 1Y con klines 1D.

        Args:
            klines: Lista de dicts con high, low, close, volume, timestamp.
                    Se esperan 180+ klines.
        """
        if not klines:
            return
        self._kline_calcs["6M"].update_from_klines_1d(_windowed_valid_kline_rows(klines, 180))
        self._kline_calcs["1Y"].update_from_klines_1d(_windowed_valid_kline_rows(klines, 365))
        self._kline_1d_loaded = True
        logger.debug("VP 6M/1Y actualizado con %d klines 1D", len(klines))

    def seed_current_bar(self, tf: str, bar_start_ms: int, klines: list[dict]) -> None:
        """Issue #270: seed a trade-based TF with closed klines of its CURRENT
        calendar bar and pin the bar start, so the first replayed/live trade
        continues that bar instead of mixing a rolling window into it."""
        if tf not in self._trade_calcs:
            return
        calc = self._trade_calcs[tf]
        calc.seed_from_klines([k for k in klines if k.get('high', 0) > 0 and k.get('low', 0) > 0
                               and k.get('close', 0) > 0 and k.get('volume', 0) > 0])
        self._bar_starts[tf] = int(bar_start_ms)
        calc._bar_start_ms = int(bar_start_ms)

    def seed_naked_history(self, by_category: dict[str, list[dict]]) -> None:
        """Seed naked VPOC lists (oldest first) reconstructed before the replay
        start; the tracker then continues live (caps re-applied)."""
        for category, vpocs in by_category.items():
            for v in vpocs:
                self._naked.add(v["price"], v["timeframe"], v["date_formed"], v.get("volume", 0.0))

    def seed_trade_based(self, tf: str, klines: list[dict]) -> None:
        """Pre-carga un perfil trade-based desde klines históricos.

        Args:
            tf: Timeframe ("4h", "1D", "1W").
            klines: Lista de klines con high, low, close, volume.
        """
        if tf in self._trade_calcs:
            self._trade_calcs[tf].seed_from_klines(
                [k for k in klines if k.get('high', 0) > 0 and k.get('low', 0) > 0
                 and k.get('close', 0) > 0 and k.get('volume', 0) > 0]
            )
            logger.info("VP %s pre-cargado con %d klines", tf, len(klines))

    # ─── Indicadores ─────────────────────────────────────────────────────────

    def advance_publication_taps(self) -> None:
        """Advance the same cooldown state as an eager throttled publication."""
        price = self._current_price
        now_s = self._current_ts_ms / 1000 if self._current_ts_ms else 0.0
        for tf in ("4h", "1D", "1W"):
            vp = self._trade_calcs[tf].compute(include_profile=False)
            if vp:
                for level in ("vpoc", "vah", "val"):
                    if abs(price - vp[level]) <= _TAP_TOLERANCE:
                        self._tap.check_tap(f"{level}_{tf}", price, vp[level], _TAP_TOLERANCE, now_s)
        self._naked.check_naked_vpoc_tap(price, now_s, self._tap)

    def get_indicators(self) -> dict:
        """Retorna todos los indicadores del Volume Profile.

        Para cada TF: vpoc, vah, val, position, tap.
        Para naked VPOCs: listas por categoría, taps y nearest.
        """
        result: dict = {}
        price = self._current_price
        now_s = self._current_ts_ms / 1000 if self._current_ts_ms else 0.0

        # ── Trade-based timeframes (4h, 1D, 1W) ───────────────────────────────
        for tf in ("4h", "1D", "1W"):
            calc = self._trade_calcs[tf]
            vp, hvn, lvn, shape, bias = calc.publish(price)
            if vp:
                result[f"vpoc_{tf}"] = round(vp["vpoc"], 2)
                result[f"vah_{tf}"] = round(vp["vah"], 2)
                result[f"val_{tf}"] = round(vp["val"], 2)

                # Distance-to-VPOC/VAH + nearest HVN/LVN (P1a enrichment)
                result[f"price_vs_vpoc_{tf}_pct"] = _pct_diff(price, vp["vpoc"])
                result[f"price_vs_vah_{tf}_pct"] = _pct_diff(price, vp["vah"])
                result[f"hvn_nearest_{tf}"] = hvn
                result[f"lvn_nearest_{tf}"] = lvn

                # Position indicators
                result[f"vpoc_{tf}_position"] = self._position(price, vp["vpoc"])
                result[f"vah_{tf}_position"] = self._position(price, vp["vah"])
                result[f"val_{tf}_position"] = self._position(price, vp["val"])

                # Value area state
                result[f"value_area_state_{tf}"] = self._value_area_state(price, vp["vah"], vp["val"])

                # Profile shape + bias (p2c) — trade-TF-only, screening-tier.
                result[f"profile_shape_{tf}"] = shape
                result[f"profile_bias_{tf}"] = bias

                # Tap indicators
                result[f"vpoc_{tf}_tap"] = self._tap.is_active(f"vpoc_{tf}", now_s)
                result[f"vah_{tf}_tap"] = self._tap.is_active(f"vah_{tf}", now_s)
                result[f"val_{tf}_tap"] = self._tap.is_active(f"val_{tf}", now_s)

                # Check for new taps
                if abs(price - vp["vpoc"]) <= _TAP_TOLERANCE:
                    self._tap.check_tap(f"vpoc_{tf}", price, vp["vpoc"], _TAP_TOLERANCE, now_s)
                if abs(price - vp["vah"]) <= _TAP_TOLERANCE:
                    self._tap.check_tap(f"vah_{tf}", price, vp["vah"], _TAP_TOLERANCE, now_s)
                if abs(price - vp["val"]) <= _TAP_TOLERANCE:
                    self._tap.check_tap(f"val_{tf}", price, vp["val"], _TAP_TOLERANCE, now_s)

        # ── Kline-based timeframes (1M, 6M, 1Y) ────────────────────────────────
        for tf in ("1M", "6M", "1Y"):
            calc = self._kline_calcs[tf]
            vp, hvn, lvn = calc.publish(price)
            if vp:
                result[f"vpoc_{tf}"] = round(vp["vpoc"], 2)
                result[f"vah_{tf}"] = round(vp["vah"], 2)
                result[f"val_{tf}"] = round(vp["val"], 2)

                # Distance-to-VPOC/VAH + nearest HVN/LVN (P1a enrichment)
                result[f"price_vs_vpoc_{tf}_pct"] = _pct_diff(price, vp["vpoc"])
                result[f"price_vs_vah_{tf}_pct"] = _pct_diff(price, vp["vah"])
                result[f"hvn_nearest_{tf}"] = hvn
                result[f"lvn_nearest_{tf}"] = lvn

                # Position indicators
                result[f"vpoc_{tf}_position"] = self._position(price, vp["vpoc"])
                result[f"vah_{tf}_position"] = self._position(price, vp["vah"])
                result[f"val_{tf}_position"] = self._position(price, vp["val"])

                # Value area state
                result[f"value_area_state_{tf}"] = self._value_area_state(price, vp["vah"], vp["val"])

                # Tap indicators
                result[f"vpoc_{tf}_tap"] = self._tap.is_active(f"vpoc_{tf}", now_s)
                result[f"vah_{tf}_tap"] = self._tap.is_active(f"vah_{tf}", now_s)
                result[f"val_{tf}_tap"] = self._tap.is_active(f"val_{tf}", now_s)

        # ── Naked VPOCs ───────────────────────────────────────────────────────
        naked_by_cat = self._naked.get_all_by_category()
        # B2 fix: internal storage splits "4h" and "daily" (1D) into
        # independent FIFOs (each with its own cap, so one TF's eviction
        # pressure never touches the other's naked VPOCs) — but the
        # PUBLIC "naked_vpocs_daily" output key is unchanged and still
        # folds both together, sorted chronologically by date_formed to
        # match the pre-fix single-FIFO ordering.
        _daily_merged = sorted(
            naked_by_cat.get("daily", []) + naked_by_cat.get("4h", []),
            key=lambda v: v["date_formed"],
        )
        result["naked_vpocs_daily"] = [
            {**v, "age_days": self._calc_age_days(v["date_formed"])}
            for v in _daily_merged
        ]
        result["naked_vpocs_weekly"] = [
            {**v, "age_days": self._calc_age_days(v["date_formed"])}
            for v in naked_by_cat.get("weekly", [])
        ]
        result["naked_vpocs_monthly"] = [
            {**v, "age_days": self._calc_age_days(v["date_formed"])}
            for v in naked_by_cat.get("monthly", [])
        ]

        # Naked VPOC taps
        naked_taps = self._naked.check_naked_vpoc_tap(price, now_s, self._tap)
        result.update(naked_taps)

        # Nearest naked VPOC — pasar sim-time para age_days correcto en backtest
        nearest_now_s = self._current_ts_ms / 1000.0 if self._current_ts_ms > 0 else None
        nearest = self._naked.get_nearest(price, now_ts_s=nearest_now_s)
        result["naked_vpoc_nearest"] = nearest

        return result

    def _position(self, price: float, level: float) -> str | None:
        """Determina si el precio está ARRIBA o ABAJO de un nivel.

        Returns:
            "ABOVE" si price > level,
            "BELOW" si price < level,
            None si price == level o price es 0.
        """
        if price == 0 or level == 0:
            return None
        if price > level:
            return "ABOVE"
        if price < level:
            return "BELOW"
        return None

    def _value_area_state(self, price: float, vah: float, val: float) -> str | None:
        """Determina el estado del precio respecto a la Value Area (VAH/VAL).

        Returns:
            "ABOVE_VA" si price > vah,
            "BELOW_VA" si price < val,
            "INSIDE_VA" si val <= price <= vah,
            None si price es 0.
        """
        if price == 0:
            return None
        if price > vah:
            return "ABOVE_VA"
        if price < val:
            return "BELOW_VA"
        return "INSIDE_VA"

    def _calc_age_days(self, date_formed: str) -> int:
        """Calcula la edad en días desde la fecha de formación.

        FIDELITY: usa el timestamp del último trade procesado (sim-time en
        backtest, wall-time en live cuando wall ≡ sim) en lugar de
        datetime.now(). Antes, en backtest, age_days reportaba la edad
        relativa al wall-clock de cuando se corre el backtest, no a la
        sim-time del backtest, dando edades absurdas (ej: VPOC formado
        en sim 2025-01-01, leído en sim 2025-03-15, daba 500 días si el
        backtest se corría en wall 2026-05).
        """
        if self._current_ts_ms <= 0:
            raise MissingSimTimeError(
                "VolumeProfileCalculator._calc_age_days() requiere "
                "_current_ts_ms > 0 (sim-time del último trade procesado). "
                "El Actor siempre lo inyecta vía update_trade() antes de "
                "llamar este método — recibir <=0 indica un wiring bug."
            )
        try:
            if type(date_formed) is str:
                formed = _parse_date_formed(date_formed)
            else:
                formed = datetime.fromisoformat(date_formed.replace("Z", "+00:00"))
            if self._age_now_ts_ms != self._current_ts_ms:
                self._age_now_dt = datetime.fromtimestamp(self._current_ts_ms / 1000, tz=timezone.utc)
                self._age_now_ts_ms = self._current_ts_ms
            now_dt = self._age_now_dt
            return (now_dt - formed).days
        except (ValueError, TypeError):
            return 0

    def get_vp_levels(self, tf: str) -> dict:
        """Retorna los niveles VPOC/VAH/VAL para un TF dado.

        Útil para el Signal Engine como referencia de entrada/salida.
        """
        if tf in self._trade_calcs:
            vp = self._trade_calcs[tf].compute(include_profile=False)
        elif tf in self._kline_calcs:
            vp = self._kline_calcs[tf].get_current()
        else:
            return {}

        if not vp:
            return {}

        return {
            "vpoc": vp.get("vpoc"),
            "vah": vp.get("vah"),
            "val": vp.get("val"),
        }
