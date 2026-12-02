"""FootprintCalculator — Volume Profile por periodo (footprint de cada barra)."""
from __future__ import annotations
import logging
import math
from dataclasses import dataclass
from collections import defaultdict, deque
from datetime import datetime, timezone

from backend_nautilus.indicators.errors import MissingSimTimeError

TIMEFRAMES: dict[str, int] = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}

logger = logging.getLogger(__name__)

TICK_SIZE = 10.0  # $10 bins


@dataclass
class _ActiveBar:
    """Barra viva controlada por el agregador."""

    tf: str
    period_start_ms: int
    period_end_ms: int
    fp: defaultdict
    awaiting: bool = True
    last_trade_ts_ms: int = 0


class NakedVPOCTracker:
    """Rastrea VPOCs no visitados (naked) por timeframe.

    Un VPOC naked es un nivel de alto volumen que el precio no ha vuelto
    a tocar desde que se formó. Son zonas gravitacionales — el precio tiende
    a regresar a ellas.
    """

    # Tolerancia por TF para marcar un VPOC como visitado.
    # TFs cortos usan tolerancia estrecha (1 bin de $10 en 5m) para evitar
    # que un roce de scalping cancele VPOCs de TF largo que el AI Module necesita.
    _TOLERANCE_BY_TF: dict[str, float] = {
        "5m":  0.0001,   # 0.01% → ~$9 en $90k (≈1 bin)
        "15m": 0.0003,   # 0.03% → ~$27 en $90k (≈3 bins)
        "1h":  0.0003,   # 0.03% → ~$27 en $90k
        "4h":  0.0005,   # 0.05% → ~$45 en $90k
        "1D":  0.0005,   # 0.05% → ~$45 en $90k
    }

    def __init__(self, max_history: int = 50, touch_tolerance_pct: float = 0.05) -> None:
        self.max_history = max_history
        self.touch_tolerance = touch_tolerance_pct / 100  # fallback si TF no está en _TOLERANCE_BY_TF
        self._vpocs: dict[str, list] = {tf: [] for tf in TIMEFRAMES}

    def _get_tolerance(self, timeframe: str) -> float:
        return self._TOLERANCE_BY_TF.get(timeframe, self.touch_tolerance)

    def add_vpoc(
        self,
        timeframe: str,
        vpoc_price: float,
        vpoc_volume: float,
        bar_close_time: datetime,
    ) -> None:
        """Registra el VPOC de una barra recién cerrada."""
        if timeframe not in self._vpocs:
            return
        # No duplicar si ya existe uno muy cercano naked (usa tolerancia del TF)
        tol = self._get_tolerance(timeframe)
        for existing in self._vpocs[timeframe]:
            if not existing["visited"]:
                if abs(existing["price"] - vpoc_price) / vpoc_price < tol:
                    return
        self._vpocs[timeframe].append({
            "price": vpoc_price,
            "volume": vpoc_volume,
            "bar_close_time": bar_close_time,
            "timeframe": timeframe,
            "visited": False,
            "visited_at": None,
            "bars_ago": 0,
        })
        # Gestionar límite: priorizar eliminar los más antiguos visitados
        naked = [v for v in self._vpocs[timeframe] if not v["visited"]]
        visited = [v for v in self._vpocs[timeframe] if v["visited"]]
        if len(naked) > self.max_history:
            naked = naked[-self.max_history:]
        self._vpocs[timeframe] = naked + visited[-10:]

    def check_price(
        self,
        current_price: float,
        timeframe: str | None = None,
        now_ts_ms: int | None = None,
    ) -> list[dict]:
        """Verifica si el precio actual toca algún VPOC naked.

        Cada TF usa su propia tolerancia — evita que un toque de scalping en 5m
        cancele un VPOC de 1D que el AI Module necesita para contexto macro.
        Si se pasa timeframe, solo evalúa ese TF.

        Args:
            current_price: precio actual.
            timeframe: si se pasa, solo evalúa ese TF.
            now_ts_ms: sim-time del momento del check (en ms). El Actor siempre
                lo inyecta desde tick.ts_event/bar (backtest y live). Si None o
                <= 0, lanza MissingSimTimeError (fail-loud, fidelity).

        Retorna lista de VPOCs recién visitados.
        """
        if now_ts_ms is None or now_ts_ms <= 0:
            raise MissingSimTimeError(
                "NakedVPOCTracker.check_price() requiere now_ts_ms (sim-time) "
                "> 0. El Actor siempre lo inyecta desde tick.ts_event/bar — "
                "recibir None/0 indica un wiring bug."
            )
        now_dt = datetime.fromtimestamp(now_ts_ms / 1000.0, tz=timezone.utc)
        newly_visited = []
        tfs = [timeframe] if timeframe else list(self._vpocs.keys())
        for tf in tfs:
            tol = self._get_tolerance(tf)
            for vpoc in self._vpocs.get(tf, []):
                if vpoc["visited"]:
                    continue
                if abs(vpoc["price"] - current_price) / vpoc["price"] <= tol:
                    vpoc["visited"] = True
                    vpoc["visited_at"] = now_dt
                    newly_visited.append(vpoc.copy())
        return newly_visited

    def increment_bars(self, timeframe: str) -> None:
        """Incrementa bars_ago para todos los VPOCs naked del timeframe."""
        for vpoc in self._vpocs.get(timeframe, []):
            if not vpoc["visited"]:
                vpoc["bars_ago"] += 1

    def get_naked_vpocs(
        self,
        timeframe: str | None = None,
        max_distance_pct: float = 5.0,
        current_price: float = 0.0,
    ) -> list[dict]:
        """Retorna VPOCs naked, opcionalmente filtrados por TF y distancia."""
        results = []
        tfs = [timeframe] if timeframe else list(TIMEFRAMES.keys())
        for tf in tfs:
            for vpoc in self._vpocs.get(tf, []):
                if vpoc["visited"]:
                    continue
                item = vpoc.copy()
                if current_price > 0:
                    distance_pct = (vpoc["price"] - current_price) / current_price * 100
                    item["distance_pct"] = round(distance_pct, 4)
                    item["direction"] = "ABOVE" if distance_pct > 0 else "BELOW"
                    if max_distance_pct and abs(distance_pct) > max_distance_pct:
                        continue
                results.append(item)
        if current_price > 0:
            results.sort(key=lambda x: abs(x.get("distance_pct", 999)))
        return results

    def get_summary(self, current_price: float) -> dict:
        """Resumen de naked VPOCs dentro del 3% del precio, por timeframe."""
        summary = {}
        for tf in TIMEFRAMES:
            naked = self.get_naked_vpocs(tf, max_distance_pct=3.0, current_price=current_price)
            above = [v for v in naked if v.get("direction") == "ABOVE"]
            below = [v for v in naked if v.get("direction") == "BELOW"]
            summary[tf] = {
                "count_above": len(above),
                "count_below": len(below),
                "nearest_above": above[0] if above else None,
                "nearest_below": below[0] if below else None,
            }
        return summary


class FootprintCalculator:
    """Construye el footprint (volume profile) por cada barra/periodo."""

    def __init__(self):
        # Barra viva por timeframe, controlada por el agregador.
        self._active: dict[str, _ActiveBar | None] = {tf: None for tf in TIMEFRAMES}
        # Per-timeframe deferred trades; included in calculator checkpoints.
        self._pending_by_tf: dict[str, deque] = {}
        self._pending_count = 0
        self._pending_sequence = 0
        self._pending_cap_warned = False
        self._rolled_closed: dict[str, dict[int, dict]] = {tf: {} for tf in TIMEFRAMES}
        # Historial de footprints cerrados
        self._history: dict[str, deque] = {tf: deque(maxlen=20) for tf in TIMEFRAMES}
        self._live_state: dict[str, str] = {tf: "AWAITING_TRADES" for tf in TIMEFRAMES}
        # Naked VPOC tracker
        self.naked_vpoc_tracker = NakedVPOCTracker(max_history=50, touch_tolerance_pct=0.05)
        self._check_counter: int = 0
        self._seeded_from_klines: dict[str, bool] = {tf: False for tf in TIMEFRAMES}

    def _new_bucket(self) -> defaultdict:
        return defaultdict(lambda: {"buy_vol": 0.0, "sell_vol": 0.0, "trade_count": 0})

    def _price_level(self, price: float) -> float:
        return math.floor(price / TICK_SIZE) * TICK_SIZE

    def _period_bounds(self, timeframe: str, ts_s: float) -> tuple[float, float]:
        """Devuelve inicio y fin alineados del periodo vivo."""
        duration_s = float(TIMEFRAMES.get(timeframe, 0))
        if duration_s <= 0:
            return 0.0, 0.0
        start_s = math.floor(ts_s / duration_s) * duration_s
        return start_s, start_s + duration_s

    def open_period(self, timeframe: str, period_start_ms: int) -> None:
        """Abre explícitamente la barra viva del timeframe.

        El agregador es la autoridad del cambio de periodo; esta clase solo
        materializa la barra ya decidida.
        """
        duration_s = float(TIMEFRAMES.get(timeframe, 0))
        if duration_s <= 0:
            return

        period_start_ms = int(period_start_ms)
        period_end_ms = period_start_ms + int(duration_s * 1000)
        current = self._active.get(timeframe)

        if current and current.period_start_ms == period_start_ms:
            return

        if current and current.period_start_ms != period_start_ms:
            logger.error(
                "Footprint open_period desalineado [%s]: actual=%d nuevo=%d",
                timeframe,
                current.period_start_ms,
                period_start_ms,
            )

        self._active[timeframe] = _ActiveBar(
            tf=timeframe,
            period_start_ms=period_start_ms,
            period_end_ms=period_end_ms,
            fp=self._new_bucket(),
        )
        self._live_state[timeframe] = "AWAITING_TRADES"

    def _build_profile(self, fp: dict) -> dict:
        """Construye un perfil enriquecido a partir del bucket actual o cerrado."""
        if not fp:
            return {
                "timestamp": 0.0,
                "vpoc": 0.0,
                "vah": 0.0,
                "val": 0.0,
                "profile": [],
                "single_prints": [],
                "poc_delta": 0.0,
                "high_vol_nodes": [],
                "low_vol_nodes": [],
                "total_buy": 0.0,
                "total_sell": 0.0,
                "total_vol": 0.0,
            }

        profile = [
            {
                "price": level,
                "buy_vol": data["buy_vol"],
                "sell_vol": data["sell_vol"],
                "total_vol": data["buy_vol"] + data["sell_vol"],
                "trade_count": data["trade_count"],
            }
            for level, data in fp.items()
        ]
        profile.sort(key=lambda x: x["price"])

        total_buy = sum(p["buy_vol"] for p in profile)
        total_sell = sum(p["sell_vol"] for p in profile)
        total_vol = sum(p["total_vol"] for p in profile)
        if total_vol == 0:
            return {
                "timestamp": 0.0,
                "vpoc": 0.0,
                "vah": 0.0,
                "val": 0.0,
                "profile": profile,
                "single_prints": [],
                "poc_delta": 0.0,
                "high_vol_nodes": [],
                "low_vol_nodes": [],
                "total_buy": total_buy,
                "total_sell": total_sell,
                "total_vol": total_vol,
            }

        # VPOC: nivel con más volumen
        vpoc_entry = max(profile, key=lambda x: x["total_vol"])
        vpoc = vpoc_entry["price"]
        poc_delta = vpoc_entry["buy_vol"] - vpoc_entry["sell_vol"]

        # Value Area (70%)
        target = total_vol * 0.70
        va_vol = vpoc_entry["total_vol"]
        vpoc_idx = profile.index(vpoc_entry)
        lo, hi = vpoc_idx, vpoc_idx

        while va_vol < target and (lo > 0 or hi < len(profile) - 1):
            down_vol = profile[lo - 1]["total_vol"] if lo > 0 else 0
            up_vol = profile[hi + 1]["total_vol"] if hi < len(profile) - 1 else 0
            if down_vol >= up_vol and lo > 0:
                lo -= 1
                va_vol += down_vol
            elif hi < len(profile) - 1:
                hi += 1
                va_vol += up_vol
            else:
                lo -= 1
                va_vol += down_vol

        val = profile[lo]["price"]
        vah = profile[hi]["price"]

        # Single prints: gaps en el perfil
        all_prices = sorted(fp.keys())
        single_prints = []
        for i in range(1, len(all_prices)):
            if all_prices[i] - all_prices[i - 1] > TICK_SIZE * 1.5:
                single_prints.append({"from": all_prices[i - 1], "to": all_prices[i]})

        # High/low volume nodes
        avg_vol = total_vol / len(profile)
        high_vol_nodes = [p["price"] for p in profile if p["total_vol"] > avg_vol * 2]
        low_vol_nodes = [p["price"] for p in profile if 0 < p["total_vol"] < avg_vol * 0.5]

        enriched_profile = []
        for p in profile:
            share_pct = (p["total_vol"] / total_vol * 100) if total_vol > 0 else 0.0
            buy_pct = (p["buy_vol"] / p["total_vol"] * 100) if p["total_vol"] > 0 else 0.0
            sell_pct = (p["sell_vol"] / p["total_vol"] * 100) if p["total_vol"] > 0 else 0.0
            delta = p["buy_vol"] - p["sell_vol"]
            enriched_profile.append({
                **p,
                "delta": delta,
                "buy_pct": buy_pct,
                "sell_pct": sell_pct,
                "share_pct": share_pct,
                "dominant_side": "BUY" if delta > 0 else "SELL" if delta < 0 else "NEUTRAL",
                "is_vpoc": p["price"] == vpoc,
            })

        return {
            "timestamp": 0.0,
            "vpoc": vpoc,
            "vah": vah,
            "val": val,
            "profile": enriched_profile,
            "single_prints": single_prints,
            "poc_delta": poc_delta,
            "high_vol_nodes": high_vol_nodes[:10],
            "low_vol_nodes": low_vol_nodes[:10],
            "total_buy": total_buy,
            "total_sell": total_sell,
            "total_vol": total_vol,
        }

    def _sync_live_period(self, timeframe: str, trade_ts_s: float) -> None:
        """Validador pasivo del bucket vivo.

        Se mantiene por compatibilidad interna, pero ya no mueve periodos.
        """
        if trade_ts_s <= 0:
            return

        bar = self._active.get(timeframe)
        if bar is None:
            logger.error("Trade fuera de un periodo abierto [%s] ts=%.3f", timeframe, trade_ts_s)
            return

        trade_ts_ms = int(trade_ts_s * 1000)
        if not (bar.period_start_ms <= trade_ts_ms <= bar.period_end_ms):
            logger.error(
                "Trade ts %d fuera del periodo activo [%s] (%d-%d)",
                trade_ts_ms,
                timeframe,
                bar.period_start_ms,
                bar.period_end_ms,
            )
            return

        bar.last_trade_ts_ms = trade_ts_ms

    def _roll_to(self, tf: str, target: int) -> None:
        """Close overdue periods without publication and retain their results."""
        bar = self._active.get(tf)
        while bar is not None and bar.period_start_ms < target:
            start, end = bar.period_start_ms, bar.period_end_ms
            self._rolled_closed[tf][start] = self.close_period(tf, start)
            self.open_period(tf, end)
            self._ingest_pending(tf)
            bar = self._active[tf]

    def _expire_pending(self, end_ms: int) -> None:
        """Discard copies whose covering timeframe bar missed the 5m deadline."""
        for tf in list(self._pending_by_tf):
            pending = self._pending_by_tf[tf]
            eligible = [trade for trade in pending if trade['timestamp'] <= end_ms]
            if eligible:
                duration = TIMEFRAMES[tf] * 1000
                self._roll_to(tf, max((trade['timestamp'] - 1) // duration * duration for trade in eligible))
            pending = self._pending_by_tf.get(tf)
            if not pending:
                continue
            remaining = deque()
            bar = self._active[tf]
            for trade in pending:
                if trade['timestamp'] <= end_ms:
                    self._pending_count -= 1
                    logger.error(
                        "Trade ts %d fuera del periodo activo [%s] (%d-%d) — descartado",
                        trade['timestamp'], tf, bar.period_start_ms, bar.period_end_ms,
                    )
                else:
                    remaining.append(trade)
            if remaining:
                self._pending_by_tf[tf] = remaining
            else:
                del self._pending_by_tf[tf]

    def _ingest_pending(self, timeframe: str) -> None:
        pending = self._pending_by_tf.get(timeframe)
        if not pending:
            return
        bar = self._active[timeframe]
        remaining = deque()
        for trade in pending:
            ts = trade['timestamp']
            if ts > bar.period_end_ms:
                remaining.append(trade)
                continue
            self._pending_count -= 1
            if ts <= bar.period_start_ms:
                logger.error(
                    "Trade ts %d fuera del periodo activo [%s] (%d-%d) — descartado",
                    ts, timeframe, bar.period_start_ms, bar.period_end_ms,
                )
                continue
            self._ingest_bar(timeframe, bar, ts, self._price_level(trade['price']),
                             trade['quantity'], trade['is_buyer_maker'])
        if remaining:
            self._pending_by_tf[timeframe] = remaining
        else:
            del self._pending_by_tf[timeframe]

    def _ingest_bar(self, tf, bar, trade_ts_ms, level, qty, is_buyer_maker):
        slot = bar.fp[level]
        if not is_buyer_maker:
            slot['buy_vol'] += qty
        else:
            slot['sell_vol'] += qty
        slot['trade_count'] += 1
        bar.last_trade_ts_ms = trade_ts_ms
        bar.awaiting = False
        self._live_state[tf] = 'ACTIVE'

    def add_trade(self, trade: dict) -> None:
        try:
            raw_ts_ms = float(trade.get("timestamp", 0.0) or 0.0)
            price = float(trade.get("price", 0.0) or 0.0)
            qty = float(trade.get("quantity", 0.0) or 0.0)
        except (TypeError, ValueError):
            return
        if raw_ts_ms <= 0 or price <= 0 or qty <= 0:
            return
        trade_ts_ms = int(raw_ts_ms)
        for tf, duration_s in TIMEFRAMES.items():
            bar = self._active.get(tf)
            duration_ms = duration_s * 1000
            if bar is not None and trade_ts_ms > bar.period_end_ms + duration_ms + 300_000:
                self._roll_to(tf, (trade_ts_ms - 1) // duration_ms * duration_ms)
        level = self._price_level(price)
        is_buyer_maker = bool(trade.get("is_buyer_maker", False))
        normalized = None
        for tf in TIMEFRAMES:
            bar = self._active.get(tf)
            if bar is None:
                logger.error("Trade recibido sin periodo abierto [%s] ts=%d", tf, trade_ts_ms)
                continue
            if trade_ts_ms > bar.period_end_ms:
                if normalized is None:
                    needed = sum(1 for active in self._active.values()
                                 if active is not None and trade_ts_ms > active.period_end_ms)
                    while self._pending_count + needed > 50_000:
                        if not self._pending_cap_warned:
                            logger.warning("Footprint pending trade cap reached; discarding oldest copies")
                            self._pending_cap_warned = True
                        sequence = min(q[0]['_sequence'] for q in self._pending_by_tf.values())
                        for old_tf in list(self._pending_by_tf):
                            q = self._pending_by_tf[old_tf]
                            if q[0]['_sequence'] == sequence:
                                oldest = q.popleft()
                                self._pending_count -= 1
                                old_bar = self._active[old_tf]
                                logger.error(
                                    "Trade ts %d fuera del periodo activo [%s] (%d-%d) — descartado",
                                    oldest['timestamp'], old_tf, old_bar.period_start_ms, old_bar.period_end_ms,
                                )
                                if not q:
                                    del self._pending_by_tf[old_tf]
                    self._pending_sequence += 1
                    normalized = {'timestamp': trade_ts_ms, 'price': price, 'quantity': qty,
                                  'is_buyer_maker': is_buyer_maker, '_sequence': self._pending_sequence}
                if tf not in self._pending_by_tf:
                    self._pending_by_tf[tf] = deque()
                self._pending_by_tf[tf].append(normalized)
                self._pending_count += 1
                continue
            if trade_ts_ms < bar.period_start_ms:
                logger.error(
                    "Trade ts %d fuera del periodo activo [%s] (%d-%d) — descartado",
                    trade_ts_ms, tf, bar.period_start_ms, bar.period_end_ms,
                )
                continue
            self._ingest_bar(tf, bar, trade_ts_ms, level, qty, is_buyer_maker)

        # Verificar si el precio toca algún VPOC naked (throttled: cada 10 trades)
        self._check_counter += 1
        if self._check_counter >= 10:
            self._check_counter = 0
            newly_visited = self.naked_vpoc_tracker.check_price(price, now_ts_ms=trade_ts_ms)
            for vpoc in newly_visited:
                # DEBUG (no INFO): en trade-aware se dispara cientos de veces por segundo
                # y mata performance en backtest. En live el throttle de 10 trades alcanza.
                logger.debug("VPOC visitado: %s $%.0f", vpoc["timeframe"], vpoc["price"])

    def seed_live_bar_from_klines(self, timeframe: str, klines_1m: list[dict]) -> int:
        """Siembra el bucket vivo del TF con klines 1m del periodo actual.

        Distribuye el volumen de cada kline proporcionalmente sobre bins de
        $10 entre low y high. La fracción comprador/vendedor sale de
        taker_buy_base_vol / volume.

        klines_1m: lista de dicts con keys 'low', 'high', 'volume',
                   'taker_buy_base_vol'. Solo klines cerradas dentro del
                   periodo activo del TF.

        Idempotente: si ya está seeded, no hace nada y retorna 0.
        Retorna número de klines efectivamente aplicadas.
        """
        if self._seeded_from_klines.get(timeframe, False):
            return 0
        bar = self._active.get(timeframe)
        if bar is None:
            return 0

        applied = 0
        for k in klines_1m:
            try:
                low = float(k.get("low", 0.0))
                high = float(k.get("high", 0.0))
                volume = float(k.get("volume", 0.0))
                taker_buy = float(k.get("taker_buy_base_vol", 0.0))
            except (TypeError, ValueError):
                continue
            if volume <= 0 or low <= 0 or high < low:
                continue

            low_bin = math.floor(low / TICK_SIZE) * TICK_SIZE
            high_bin = math.floor(high / TICK_SIZE) * TICK_SIZE
            n_bins = int(round((high_bin - low_bin) / TICK_SIZE)) + 1
            if n_bins <= 0:
                continue

            vol_per_bin = volume / n_bins
            buy_frac = taker_buy / volume if volume > 0 else 0.0
            if buy_frac < 0.0:
                buy_frac = 0.0
            elif buy_frac > 1.0:
                buy_frac = 1.0

            for i in range(n_bins):
                bin_price = low_bin + i * TICK_SIZE
                slot = bar.fp[bin_price]
                slot["buy_vol"] += vol_per_bin * buy_frac
                slot["sell_vol"] += vol_per_bin * (1.0 - buy_frac)
                # NO incrementamos trade_count: son datos sintéticos.
            applied += 1

        self._seeded_from_klines[timeframe] = True
        return applied

    def close_period(self, timeframe: str, period_start: float) -> dict:
        bar = self._active.get(timeframe)
        period_start_ms = int(period_start)

        if bar is None:
            # En backtest fast (klines 1m sin aggTrades reales), el footprint
            # nunca tiene barra activa porque no se procesan trades tick-a-tick.
            # Esto es esperado en fast — bajamos a DEBUG para no spamear ~80K
            # líneas por backtest de 190d (5m + 15m + 1h + 4h cierres).
            # En live/precise/full sí indica un bug real, pero el flujo de datos
            # garantiza que siempre haya barra activa, así que el ruido en log
            # ya no aporta señal útil — se mantiene en DEBUG por si hace falta.
            logger.debug("close_period sin barra activa [%s] start=%d", timeframe, period_start_ms)
            return {}

        if bar.period_start_ms != period_start_ms:
            logger.error(
                "close_period desalineado [%s]: activo=%d recibido=%d; se conserva la barra viva",
                timeframe,
                bar.period_start_ms,
                period_start_ms,
            )
            return {}

        fp = dict(bar.fp)

        result = self._build_profile(fp)
        result["timestamp"] = period_start_ms
        self._history[timeframe].append(result)
        self._active[timeframe] = None
        self._live_state[timeframe] = "AWAITING_TRADES"

        # Registrar el VPOC cerrado en el tracker
        vpoc_price = result.get("vpoc", 0.0)
        if vpoc_price > 0:
            vpoc_volume = 0.0
            for p in result.get("profile", []):
                if p["price"] == vpoc_price:
                    vpoc_volume = p["total_vol"]
                    break
            # FIDELITY: bar_close_time = sim-time del cierre de barra
            # (period_start + duración del TF). Antes usaba datetime.now()
            # que en backtest era wall-clock del momento del backtest, no
            # la sim-time del bar close. Eso rompía cualquier age-of-VPOC
            # downstream (por ej. naked VPOC age en days).
            tf_duration_ms = int(TIMEFRAMES.get(timeframe, 0)) * 1000
            bar_close_ts_ms = period_start_ms + tf_duration_ms
            bar_close_time = datetime.fromtimestamp(
                bar_close_ts_ms / 1000.0, tz=timezone.utc
            )
            self.naked_vpoc_tracker.add_vpoc(
                timeframe=timeframe,
                vpoc_price=vpoc_price,
                vpoc_volume=vpoc_volume,
                bar_close_time=bar_close_time,
            )
            self.naked_vpoc_tracker.increment_bars(timeframe)

        return result

    def get_live_scalars(self, timeframe: str) -> dict:
        """Scalars del footprint vivo, TODOS desde un solo `_build_profile`.

        Devuelve VPOC, POC-delta, VAH/VAL y nodos derivados del MISMO profile.
        Esto garantiza dos cosas:

        1. **Consistencia mutua**: la value area se expande desde el VPOC, así que
           siempre vale `val <= vpoc <= vah` en las keys live. Computar el VPOC por
           separado (p.ej. `max` en orden de inserción) podía elegir un nivel
           distinto en empates de volumen y dejar el VPOC fuera de la banda.
        2. **Fidelidad byte-idéntica al cierre**: `close_period` publica todos
           estos valores desde el mismo `_build_profile`, por lo que el valor
           intrabar coincide con el que publicaría el cierre en este instante.

        Mismo guard de <5 bins que la barra joven (VPOC/VA no representativos).
        """
        bar = self._active.get(timeframe)
        fp = dict(bar.fp) if bar and bar.fp else {}
        if len(fp) < 5:
            return {
                f"footprint_vpoc_live_{timeframe}": 0.0,
                f"footprint_poc_delta_live_{timeframe}": 0.0,
                f"footprint_vah_live_{timeframe}": 0.0,
                f"footprint_val_live_{timeframe}": 0.0,
                f"footprint_single_prints_live_{timeframe}": [],
                f"footprint_high_vol_nodes_live_{timeframe}": [],
                f"footprint_low_vol_nodes_live_{timeframe}": [],
            }

        prof = self._build_profile(fp)
        return {
            f"footprint_vpoc_live_{timeframe}": prof["vpoc"],
            f"footprint_poc_delta_live_{timeframe}": prof["poc_delta"],
            f"footprint_vah_live_{timeframe}": prof["vah"],
            f"footprint_val_live_{timeframe}": prof["val"],
            f"footprint_single_prints_live_{timeframe}": prof["single_prints"],
            f"footprint_high_vol_nodes_live_{timeframe}": prof["high_vol_nodes"],
            f"footprint_low_vol_nodes_live_{timeframe}": prof["low_vol_nodes"],
        }

    def get_live_indicators(self, timeframe: str) -> dict:
        """Indicadores del footprint vivo para visualización en tiempo real."""
        bar = self._active.get(timeframe)
        fp = dict(bar.fp) if bar and bar.fp else {}
        live = self._build_profile(fp) if fp else {
            "timestamp": 0.0,
            "vpoc": 0.0,
            "poc_delta": 0.0,
            "profile": [],
            "total_buy": 0.0,
            "total_sell": 0.0,
            "total_vol": 0.0,
        }

        profile = live.get("profile", []) if live else []
        vpoc = live.get("vpoc", 0.0) if live else 0.0
        poc_delta = live.get("poc_delta", 0.0) if live else 0.0

        period_start_s = (bar.period_start_ms / 1000.0) if bar else 0.0
        period_end_s = (bar.period_end_ms / 1000.0) if bar else 0.0

        duration_s = max(0.0, period_end_s - period_start_s)
        last_trade_ts_s = (bar.last_trade_ts_ms / 1000.0) if bar and bar.last_trade_ts_ms > 0 else 0.0
        effective_ts_s = last_trade_ts_s if (period_start_s > 0 and last_trade_ts_s >= period_start_s) else period_start_s
        elapsed_s = max(0.0, effective_ts_s - period_start_s) if period_start_s > 0 else 0.0
        remaining_s = max(0.0, period_end_s - effective_ts_s) if period_end_s > 0 else 0.0
        progress_pct = min(100.0, max(0.0, (elapsed_s / duration_s) * 100)) if duration_s > 0 else 0.0

        total_buy = live.get("total_buy", 0.0)
        total_sell = live.get("total_sell", 0.0)
        total_vol = live.get("total_vol", 0.0)

        return {
            f"footprint_live_profile_{timeframe}": profile,
            f"footprint_live_vpoc_{timeframe}": vpoc,
            f"footprint_live_poc_delta_{timeframe}": poc_delta,
            f"footprint_live_state_{timeframe}": "AWAITING_TRADES" if (bar is None or bar.awaiting) else "ACTIVE",
            f"footprint_live_start_ts_{timeframe}": int(period_start_s * 1000) if period_start_s > 0 else None,
            f"footprint_live_end_ts_{timeframe}": int(period_end_s * 1000) if period_end_s > 0 else None,
            f"footprint_live_elapsed_s_{timeframe}": round(elapsed_s, 1),
            f"footprint_live_remaining_s_{timeframe}": round(remaining_s, 1),
            f"footprint_live_progress_pct_{timeframe}": round(progress_pct, 1),
            f"footprint_live_duration_s_{timeframe}": round(duration_s, 1),
            f"footprint_live_trade_count_{timeframe}": int(sum(p.get("trade_count", 0) for p in profile)),
            f"footprint_live_total_buy_{timeframe}": round(total_buy, 6),
            f"footprint_live_total_sell_{timeframe}": round(total_sell, 6),
            f"footprint_live_total_vol_{timeframe}": round(total_vol, 6),
            f"footprint_live_last_trade_ts_{timeframe}": int(last_trade_ts_s * 1000) if (period_start_s > 0 and last_trade_ts_s >= period_start_s) else None,
            f"footprint_live_levels_{timeframe}": len(profile),
            f"footprint_live_seeded_{timeframe}": bool(self._seeded_from_klines.get(timeframe, False)),
        }

    def get_all_indicators(self, timeframe: str, closed: dict | None = None) -> dict:
        hist = list(self._history[timeframe])
        last = closed if closed is not None else (hist[-1] if hist else {})
        return {
            f"footprint_vpoc_{timeframe}": last.get("vpoc", 0.0),
            f"footprint_vah_{timeframe}": last.get("vah", 0.0),
            f"footprint_val_{timeframe}": last.get("val", 0.0),
            f"footprint_profile_{timeframe}": last.get("profile", []),
            f"footprint_single_prints_{timeframe}": last.get("single_prints", []),
            f"footprint_poc_delta_{timeframe}": last.get("poc_delta", 0.0),
            f"footprint_high_vol_nodes_{timeframe}": last.get("high_vol_nodes", []),
            f"footprint_low_vol_nodes_{timeframe}": last.get("low_vol_nodes", []),
        }
