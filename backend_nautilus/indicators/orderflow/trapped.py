"""TrappedTraderDetector — Detecta zonas de traders atrapados por timeframe."""
from __future__ import annotations
from collections import deque
import time  # noqa: F401 — referenced by wall-clock-leak parity tests via monkeypatch

from backend_nautilus.indicators.errors import MissingSimTimeError

# Local constants (drop backend.config dependency for Nautilus isolation)
TIMEFRAMES: dict[str, int] = {
    "5m":  300,
    "15m": 900,
    "1h":  3600,
    "4h":  14400,
    "1D":  86400,
}

# Lookback unificado — mismo mapa que Delta/CVD/Absorption/Sweep/Imbalance
TRAPPED_LOOKBACK = {"5m": 96, "15m": 64, "1h": 24, "4h": 42, "1D": 30}

# Binning de precio — $50 por nivel (no cambia por TF — mantiene comparabilidad de volúmenes)
PRICE_BIN = 50.0

# Umbral adaptativo por TF (% del precio) para confirmar trampa
# A $70,000 BTC: 5m=$105, 15m=$140, 1h=$245, 4h=$420, 1D=$700
TRAP_THRESHOLD_PCT = {
    "5m":  0.15,
    "15m": 0.20,
    "1h":  0.35,
    "4h":  0.60,
    "1D":  1.00,
}

# Máximo de barras antes de que una zona expire
MAX_BARS_AGE = {"5m": 96, "15m": 64, "1h": 24, "4h": 42, "1D": 30}

# Historial de snapshots para percentiles (igual que SweepDetector)
TRAPPED_SNAPSHOT_HISTORY = {"5m": 96, "15m": 64, "1h": 24}


def _percentile_rank(value: float, history: list[float]) -> float:
    """Percentil rank-based (0-100). Robusto contra outliers."""
    if not history:
        return 0.0
    return sum(1 for h in history if h < value) / len(history) * 100.0


def _classify_severity(pct: float | None) -> str:
    """Clasifica la severidad basada en percentil histórico."""
    if pct is None:
        return "UNKNOWN"
    if pct >= 90:
        return "EXTREME"
    if pct >= 75:
        return "STRONG"
    if pct >= 50:
        return "NORMAL"
    return "WEAK"


class TrappedTraderDetector:
    """Detecta clusters de traders que compraron/vendieron en niveles donde
    el precio se revirtió, dejándolos en pérdida.

    v2.0: Umbrales adaptativos por TF (% del precio), lookback unificado,
    snapshot history para percentiles, severidad EXTREME/STRONG/NORMAL/WEAK,
    indicadores de dominancia y loss máximo.
    """

    def __init__(self):
        # Buffer del periodo actual: {tf: {price_bin: {buy_vol, sell_vol}}}
        self._period_buf: dict[str, dict] = {tf: {} for tf in TIMEFRAMES}
        # Vol map: almacena niveles significativos por TF con bar_index
        self._vol_map: dict[str, dict] = {tf: {} for tf in TIMEFRAMES}
        # Índice de barra por TF
        self._bar_index: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}
        # Historial de p75 intra-barra
        self._vol_history: dict[str, deque] = {
            tf: deque(maxlen=TRAPPED_LOOKBACK[tf]) for tf in TIMEFRAMES
        }
        # Historial de snapshots para percentiles cross-bar
        self._snap_history: dict[str, deque] = {
            tf: deque(maxlen=TRAPPED_SNAPSHOT_HISTORY[tf]) for tf in TRAPPED_SNAPSHOT_HISTORY
        }
        self._last_snap_ts: dict[str, float] = {tf: 0.0 for tf in TRAPPED_SNAPSHOT_HISTORY}
        self._current_price: float = 0.0

    def _price_bin(self, price: float) -> float:
        """Agrupa precio en bins de $50."""
        import math
        return math.floor(price / PRICE_BIN) * PRICE_BIN

    def add_trade(self, trade: dict) -> None:
        """Acumula volumen agresivo por nivel de precio para todos los TFs."""
        qty = trade["quantity"]
        price = trade["price"]
        self._current_price = price
        level = self._price_bin(price)
        is_buy = not trade["is_buyer_maker"]
        for tf in TIMEFRAMES:
            buf = self._period_buf[tf]
            if level not in buf:
                buf[level] = {"buy_vol": 0.0, "sell_vol": 0.0}
            if is_buy:
                buf[level]["buy_vol"] += qty
            else:
                buf[level]["sell_vol"] += qty

    def close_period(self, timeframe: str) -> None:
        """Cierra el periodo: filtra niveles significativos, expira viejos."""
        buf = self._period_buf[timeframe]
        if not buf:
            self._bar_index[timeframe] += 1
            return

        # Filtro p75 intra-barra (para quedarnos solo con niveles significativos)
        all_vols = [v["buy_vol"] + v["sell_vol"] for v in buf.values()]
        if all_vols:
            sorted_vols = sorted(all_vols)
            p75_idx = int(len(sorted_vols) * 0.75)
            p75 = sorted_vols[min(p75_idx, len(sorted_vols) - 1)]
            self._vol_history[timeframe].append(p75)
        else:
            p75 = 0.0

        max_age = MAX_BARS_AGE[timeframe]
        current_idx = self._bar_index[timeframe]

        for level, vols in buf.items():
            total = vols["buy_vol"] + vols["sell_vol"]
            if total >= p75 and total > 0:
                self._vol_map[timeframe][level] = {
                    "buy_vol": vols["buy_vol"],
                    "sell_vol": vols["sell_vol"],
                    "bar_index": current_idx,
                }

        # Expirar zonas viejas
        to_delete = [
            lvl for lvl, data in self._vol_map[timeframe].items()
            if current_idx - data["bar_index"] > max_age
        ]
        for lvl in to_delete:
            del self._vol_map[timeframe][lvl]

        self._period_buf[timeframe] = {}
        self._bar_index[timeframe] += 1

    def get_trapped(self, timeframe: str) -> dict:
        """Retorna zonas de traders atrapados usando umbral adaptativo por TF."""
        price = self._current_price
        if price <= 0:
            return {"longs": [], "shorts": []}

        threshold_pct = TRAP_THRESHOLD_PCT.get(timeframe, 0.20)
        threshold_usd = price * threshold_pct / 100.0

        longs = []
        shorts = []

        for level, data in self._vol_map[timeframe].items():
            bv = data["buy_vol"]
            sv = data["sell_vol"]
            bars_ago = self._bar_index[timeframe] - data["bar_index"]

            if bv > 0 and level > 0 and price < level - threshold_usd:
                loss_pct = (level - price) / level * 100
                longs.append({
                    "level": level,
                    "buy_vol": round(bv, 4),
                    "sell_vol": round(sv, 4),
                    "bars_ago": bars_ago,
                    "loss_pct": round(loss_pct, 2),
                })

            elif sv > 0 and level > 0 and price > level + threshold_usd:
                loss_pct = (price - level) / level * 100
                shorts.append({
                    "level": level,
                    "buy_vol": round(bv, 4),
                    "sell_vol": round(sv, 4),
                    "bars_ago": bars_ago,
                    "loss_pct": round(loss_pct, 2),
                })

        longs.sort(key=lambda x: x["loss_pct"], reverse=True)
        shorts.sort(key=lambda x: x["loss_pct"], reverse=True)

        return {"longs": longs[:20], "shorts": shorts[:20]}

    def snapshot_window(self, timeframe: str, now_ts_s: float | None = None) -> None:
        """Guarda un snapshot de la ventana al cierre de barra para percentiles.

        Debe llamarse desde on_period_close del módulo para TFs con historial
        de snapshots (5m, 15m, 1h).
        """
        if timeframe not in TRAPPED_SNAPSHOT_HISTORY:
            return
        if now_ts_s is None:
            raise MissingSimTimeError(
                "TrappedTraderDetector.snapshot_window() requiere now_ts_s "
                "(sim-time). El Actor siempre lo inyecta desde bar.ts_event "
                "— recibir None indica un wiring bug."
            )
        now_ts = now_ts_s
        if now_ts - self._last_snap_ts[timeframe] < 10:
            return  # debounce

        trapped = self.get_trapped(timeframe)
        longs = trapped["longs"]
        shorts = trapped["shorts"]
        all_zones = longs + shorts

        total_volume = sum(z["buy_vol"] + z["sell_vol"] for z in all_zones)
        max_loss_pct = max((z["loss_pct"] for z in all_zones), default=0.0)

        self._snap_history[timeframe].append({
            "ts":           now_ts,
            "longs_count":  len(longs),
            "shorts_count": len(shorts),
            "total_count":  len(all_zones),
            "total_volume":  round(total_volume, 4),
            "max_loss_pct":  round(max_loss_pct, 2),
        })
        self._last_snap_ts[timeframe] = now_ts

    def get_percentile_stats(self, timeframe: str) -> dict:
        """Percentiles de la actividad actual vs historial de snapshots."""
        hist = list(self._snap_history.get(timeframe, []))
        if len(hist) < 5:
            return {
                "longs_count_pct":  None,
                "shorts_count_pct": None,
                "volume_pct":       None,
                "severity":         None,
                "bars_history":     len(hist),
            }

        trapped = self.get_trapped(timeframe)
        longs = trapped["longs"]
        shorts = trapped["shorts"]
        total_vol = sum(z["buy_vol"] + z["sell_vol"] for z in longs + shorts)

        hist_longs   = [b["longs_count"]  for b in hist]
        hist_shorts  = [b["shorts_count"] for b in hist]
        hist_volumes = [b["total_volume"] for b in hist]

        longs_pct  = _percentile_rank(len(longs),  hist_longs)
        shorts_pct = _percentile_rank(len(shorts), hist_shorts)
        vol_pct    = _percentile_rank(total_vol,   hist_volumes)

        # Severidad basada en el mayor de los percentiles (el más urgente)
        max_pct  = max(longs_pct, shorts_pct, vol_pct)
        severity = _classify_severity(max_pct)

        return {
            "longs_count_pct":  round(longs_pct, 1),
            "shorts_count_pct": round(shorts_pct, 1),
            "volume_pct":       round(vol_pct, 1),
            "severity":         severity,
            "bars_history":     len(hist),
        }

    def get_all_indicators(self, timeframe: str) -> dict:
        """Retorna todos los indicadores de trapped traders para un TF."""
        trapped = self.get_trapped(timeframe)
        longs   = trapped["longs"]
        shorts  = trapped["shorts"]

        longs_vol  = round(sum(z["buy_vol"]  for z in longs),  4)
        shorts_vol = round(sum(z["sell_vol"] for z in shorts), 4)

        all_zones  = longs + shorts
        max_loss   = max((z["loss_pct"] for z in all_zones), default=0.0)
        total_vol  = longs_vol + shorts_vol

        # Dominant: qué lado tiene más presión atrapada
        if len(longs) > len(shorts) * 1.3:
            dominant = "LONGS"   # longs trapped → bearish pressure (forced sellers)
        elif len(shorts) > len(longs) * 1.3:
            dominant = "SHORTS"  # shorts trapped → bullish pressure (forced buyers)
        else:
            dominant = "BALANCED"

        pct_stats = self.get_percentile_stats(timeframe)

        return {
            # Indicadores originales (preservados para compatibilidad)
            f"trapped_longs_active_{timeframe}":    len(longs) > 0,
            f"trapped_longs_count_{timeframe}":     len(longs),
            f"trapped_longs_volume_{timeframe}":    longs_vol,
            f"trapped_longs_zones_{timeframe}":     longs[:10],
            f"trapped_longs_nearest_{timeframe}":   longs[0] if longs else None,
            f"trapped_shorts_active_{timeframe}":   len(shorts) > 0,
            f"trapped_shorts_count_{timeframe}":    len(shorts),
            f"trapped_shorts_volume_{timeframe}":   shorts_vol,
            f"trapped_shorts_zones_{timeframe}":    shorts[:10],
            f"trapped_shorts_nearest_{timeframe}":  shorts[0] if shorts else None,
            # Nuevos indicadores v2.0
            f"trapped_longs_count_pct_{timeframe}":  pct_stats["longs_count_pct"],
            f"trapped_shorts_count_pct_{timeframe}": pct_stats["shorts_count_pct"],
            f"trapped_volume_pct_{timeframe}":       pct_stats["volume_pct"],
            f"trapped_severity_{timeframe}":         pct_stats["severity"],
            f"trapped_dominant_{timeframe}":         dominant,
            f"trapped_max_loss_pct_{timeframe}":     round(max_loss, 2),
        }