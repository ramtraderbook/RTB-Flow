"""PassiveLevelTracker — detecta y rastrea niveles pasivos persistentes en el orderbook.

Algoritmo:
- Agrupa niveles del book por bucket fijo (TIGHT $50/±1%, MEDIUM $100/±3%, WIDE $250/±10%).
- Calcula z-score robusto por lado usando mediana + MAD (1.4826 * mad).
- Candidatos: z >= 2.0. Elegibles para publicación: persistencia >= 30s.
- Filtro anti-spoofing: reaparición después de > WALL_REAPPEAR_WINDOW (3s) resetea first_seen.
- Top-10 por lado, ordenados por z-score descendente.

Tracked Walls (v2):
  Un wall "TRACKED" es un bucket que alguna vez cumplió z >= Z_THRESHOLD durante
  MIN_PERSISTENCE_S segundos. Una vez TRACKED, persiste aunque su z-score baje
  momentáneamente, hasta que:
    - qty=0 por más de TRACKED_MAX_ABSENCE_S (90 s) → drop
    - qty < 20% del peak por más de TRACKED_MAX_REDUCED_S (3 min) → drop

Bandas de color (para frontend PR3):
  2.0 <= z < 3.0  → sin highlight
  3.0 <= z < 4.0  → amber rgba(245,158,11,0.18)
  4.0 <= z < 5.0  → orange rgba(249,115,22,0.22)
  z >= 5.0        → red rgba(239,68,68,0.28)

No hereda de BaseIndicatorModule — sigue patrón WallDetector.
"""
from __future__ import annotations

import statistics
import time
from dataclasses import dataclass, field
from typing import Optional

# ── Constantes ─────────────────────────────────────────────────────────────────

PRESETS: dict[str, tuple[float, float]] = {
    "TIGHT":  ( 50.0,  1.0),  # micro-walls cerca del precio (alta resolución)
    "MEDIUM": (100.0,  3.0),  # walls intradía (zona operativa típica)
    "WIDE":   (250.0, 10.0),  # análisis de profundidad institucional
}

# Bandas de distancia (en %) por preset — el z-score se calcula DENTRO de cada
# banda independientemente, para que walls lejanos no compitan con la masa de
# market making cerca del precio. Los upper bounds son exclusivos del nivel siguiente.
PRESET_BANDS: dict[str, list[float]] = {
    "TIGHT":  [1.0],                # 1 banda: [0, 1%]
    "MEDIUM": [1.0, 3.0],           # 2 bandas: [0, 1%], [1%, 3%]
    "WIDE":   [1.0, 3.0, 10.0],     # 3 bandas: [0, 1%], [1%, 3%], [3%, 10%]
}

MIN_BAND_POPULATION = 2  # mínimo de buckets en banda para computar z-score (sino → z=0)

Z_THRESHOLD = 2.0          # z mínimo para ser candidato
MIN_PERSISTENCE_S = 30.0   # segundos mínimos para ser elegible
WALL_REAPPEAR_WINDOW = 3.0 # segundos: reaparición rápida reutiliza first_seen
STALE_BUCKET_TTL = 60.0    # segundos: cuánto conservar buckets fuera de ventana
MAD_EPSILON = 0.01         # BTC: evita div/0 cuando el libro es homogéneo
MAX_BUCKETS_PER_SIDE = 200 # deque cap — evicción por z mínimo

# ── Constantes Tracked Walls ───────────────────────────────────────────────────

TRACKED_MAX_ABSENCE_S = 90.0       # qty=0 por más de 90s → drop (Opción B)
TRACKED_MIN_PCT_OF_PEAK = 0.20     # qty < 20% del peak → entra a "reducido"
TRACKED_MAX_REDUCED_S = 180.0      # 3 min reducido por debajo del 20% → drop

# ── Constantes Peak Decay ──────────────────────────────────────────────────────

PEAK_DECAY_AFTER_S = 14400.0       # 4 horas sin tocar el peak → decay suave


# ── Dataclass ──────────────────────────────────────────────────────────────────

@dataclass
class BucketInfo:
    """Información de un bucket (precio agrupado) en el orderbook pasivo."""
    bucket_price: float
    qty: float
    side: str                  # "bid" | "ask"
    first_seen: float          # epoch s
    last_seen: float           # epoch s
    peak_qty: float
    zscore: float = 0.0
    # ── Tracked Walls (v2) ──────────────────────────────────────────────────
    tracked: bool = False              # ¿alguna vez calificó como wall importante?
    tracked_since: float = 0.0        # timestamp cuando se volvió tracked
    prev_qty: float = 0.0             # para computar trend
    qty_zero_since: float = 0.0       # cuando empezó qty=0 (0.0 = no está en cero)
    qty_reduced_since: float = 0.0    # cuando bajó del 20% del peak (0.0 = no está reducido)
    # ── Peak Decay (v4) ─────────────────────────────────────────────────────
    peak_seen_at: float = 0.0         # timestamp del último update del peak


# ── Tracker principal ──────────────────────────────────────────────────────────

class PassiveLevelTracker:
    """Rastrea niveles pasivos del orderbook con z-score MAD y filtro anti-spoofing."""

    def __init__(self, preset: str = "MEDIUM") -> None:
        from backend.utils.logger import get_logger
        self._logger = get_logger("indicators.depth.passive_level_tracker")

        self._preset = preset
        self._bucket_size, self._window_pct = PRESETS[preset]
        self._current_price: float = 0.0

        # Diccionarios activos de buckets
        self._bid_buckets: dict[float, BucketInfo] = {}
        self._ask_buckets: dict[float, BucketInfo] = {}

        # Tracking de reaparición rápida: "side:bucket_price" -> timestamp de remoción
        self._recently_removed: dict[str, float] = {}

        # Indicadores para IndicatorRegistry — inicializados en 0.0 (SCN-9):
        # garantiza que las 8 keys existan desde el primer ciclo del scheduler,
        # antes de que llegue el primer book update. Evita que consumers reciban
        # None y rompan comparaciones tipo `passive_wall_zscore_bid > 3.0`.
        self._indicators: dict = {
            "passive_wall_zscore_bid": 0.0,
            "passive_wall_zscore_ask": 0.0,
            "passive_wall_persistence_bid_h": 0.0,
            "passive_wall_persistence_ask_h": 0.0,
            "passive_wall_price_bid": 0.0,
            "passive_wall_price_ask": 0.0,
            "passive_wall_count_bid": 0,
            "passive_wall_count_ask": 0,
        }

    # ── API pública ────────────────────────────────────────────────────────────

    def set_preset(self, preset: str) -> None:
        """Cambia preset en runtime (lo dispara HTTP/WS del frontend)."""
        if preset not in PRESETS:
            self._logger.warning("Preset desconocido: %s — ignorado", preset)
            return
        if preset == self._preset:
            return
        self._preset = preset
        self._bucket_size, self._window_pct = PRESETS[preset]
        # Reconstruir desde cero — el bucketing distinto invalida los buckets viejos
        self._bid_buckets.clear()
        self._ask_buckets.clear()
        self._recently_removed.clear()
        self._logger.info("PassiveLevelTracker: preset cambiado a %s — buckets reconstruidos", preset)

    def set_price(self, price: float) -> None:
        """Recibe precio actual desde DepthModule.process_trade_sync."""
        self._current_price = price

    def on_book_changes(self, changes, bids: dict, asks: dict) -> None:
        """Listener registrado en BookTracker — igual signatura que WallDetector."""
        if self._current_price <= 0:
            return
        now = time.time()
        self._update_buckets(bids, asks, now)
        self._compute_zscores()
        self._apply_peak_decay(now)
        self._update_tracking_state(now)
        self._enforce_cap()
        self._clean_stale(now)
        self._update_indicators(now)

    def get_top_levels(self, n: int = 10) -> dict:
        """Payload para WS: top-N bids y asks filtrados.

        Un bucket es elegible si:
        - Es TRACKED (alguna vez cumplió z>=2.0 durante 30s), O
        - Cumple z >= Z_THRESHOLD AND persistencia >= MIN_PERSISTENCE_S (comportamiento original)
        """
        now = time.time()

        def eligible(b: BucketInfo) -> bool:
            if b.tracked:
                return True
            return b.zscore >= Z_THRESHOLD and (now - b.first_seen) >= MIN_PERSISTENCE_S

        bids_eligible = [b for b in self._bid_buckets.values() if eligible(b)]
        asks_eligible = [b for b in self._ask_buckets.values() if eligible(b)]

        bids_top = sorted(bids_eligible, key=lambda b: b.zscore, reverse=True)[:n]
        asks_top = sorted(asks_eligible, key=lambda b: b.zscore, reverse=True)[:n]

        return {
            "bids": [self._serialize(b, now) for b in bids_top],
            "asks": [self._serialize(b, now) for b in asks_top],
        }

    def get_indicators(self) -> dict:
        """Claves para IndicatorRegistry (consumidas por DepthModule._publish_indicators)."""
        return dict(self._indicators)

    def restore_first_seen(self, rows: list[dict]) -> None:
        """Popula _first_seen desde resultado de query SQLite al arranque (PR2).

        Cada row debe tener: side, bucket_price, first_seen_s (epoch s).
        """
        restored = 0
        for row in rows:
            side = row.get("side")
            bucket_price = row.get("bucket_price")
            first_seen_s = row.get("first_seen_s")
            if not (side and bucket_price is not None and first_seen_s is not None):
                continue
            buckets = self._bid_buckets if side == "bid" else self._ask_buckets
            if bucket_price in buckets:
                # Solo restaurar si es más antiguo que el first_seen actual
                if first_seen_s < buckets[bucket_price].first_seen:
                    buckets[bucket_price].first_seen = first_seen_s
                    restored += 1
            else:
                # Crear bucket pre-poblado; qty=0 hasta que llegue el snapshot live
                buckets[bucket_price] = BucketInfo(
                    bucket_price=bucket_price,
                    qty=0.0,
                    side=side,
                    first_seen=first_seen_s,
                    last_seen=first_seen_s,
                    peak_qty=0.0,
                    zscore=0.0,
                )
                restored += 1
        if restored:
            self._logger.info(
                "PassiveLevelTracker: restaurados %d buckets históricos desde SQLite",
                restored,
            )

    async def restore_from_sqlite(self, db_path: str) -> None:
        """Restaura first_seen histórico desde depth_history.db al arranque.

        Se ejecuta una sola vez en background task (asyncio.create_task).
        No bloquea el event loop: la query usa aiosqlite, que internamente delega
        las operaciones de I/O SQLite a un thread pool propio; no bloquea el event loop.
        """
        import asyncio
        from backend.recorder.depth_recorder import DepthRecorder

        recorder = DepthRecorder(db_path=db_path)
        bucket_size = self._bucket_size
        win_low, win_high = self._window_bounds()

        # Si no hay precio aún, esperar hasta tenerlo (máx 30s)
        waited = 0
        while self._current_price <= 0 and waited < 30:
            await asyncio.sleep(1)
            waited += 1
            win_low, win_high = self._window_bounds()

        if self._current_price <= 0:
            self._logger.warning(
                "PassiveLevelTracker: no hay precio disponible para restore SQLite — skip"
            )
            return

        try:
            rows = await recorder.query_passive_levels_history(
                bucket_size=bucket_size,
                win_low=win_low,
                win_high=win_high,
            )
            self.restore_first_seen(rows)
            self._logger.info(
                "PassiveLevelTracker: restore SQLite completado — %d rows procesadas (preset=%s)",
                len(rows),
                self._preset,
            )
        except Exception as exc:
            self._logger.warning("PassiveLevelTracker: restore SQLite falló: %s", exc)

    # ── Lógica interna — Bucketing ─────────────────────────────────────────────

    def _bucket_price(self, price: float) -> float:
        """Floor-bucket al múltiplo más cercano del bucket_size."""
        return round(price / self._bucket_size) * self._bucket_size

    def _window_bounds(self) -> tuple[float, float]:
        mid = self._current_price
        pct = self._window_pct / 100.0
        return mid * (1 - pct), mid * (1 + pct)

    def _update_buckets(self, bids: dict, asks: dict, now: float) -> None:
        """Agrega qtys por bucket dentro de la ventana y actualiza tracking."""
        win_low, win_high = self._window_bounds()

        # ── Bids ──
        raw_bid_buckets: dict[float, float] = {}
        for price, qty in bids.items():
            bp = self._bucket_price(price)
            if win_low <= bp <= win_high:
                raw_bid_buckets[bp] = raw_bid_buckets.get(bp, 0.0) + qty

        self._merge_into_side(raw_bid_buckets, self._bid_buckets, "bid", now)

        # Eliminar bids que desaparecieron del snapshot
        current_bid_bps = set(raw_bid_buckets.keys())
        for bp in list(self._bid_buckets.keys()):
            if bp not in current_bid_bps and self._bid_buckets[bp].qty > 0:
                self._mark_removed("bid", bp, now)

        # ── Asks ──
        raw_ask_buckets: dict[float, float] = {}
        for price, qty in asks.items():
            bp = self._bucket_price(price)
            if win_low <= bp <= win_high:
                raw_ask_buckets[bp] = raw_ask_buckets.get(bp, 0.0) + qty

        self._merge_into_side(raw_ask_buckets, self._ask_buckets, "ask", now)

        current_ask_bps = set(raw_ask_buckets.keys())
        for bp in list(self._ask_buckets.keys()):
            if bp not in current_ask_bps and self._ask_buckets[bp].qty > 0:
                self._mark_removed("ask", bp, now)

        # Limpiar recently_removed stale (> 10s)
        cutoff = now - 10.0
        self._recently_removed = {
            k: v for k, v in self._recently_removed.items() if v > cutoff
        }

    def _merge_into_side(
        self,
        raw: dict[float, float],
        buckets: dict[float, BucketInfo],
        side: str,
        now: float,
    ) -> None:
        """Actualiza o crea BucketInfo para cada bucket del snapshot."""
        for bp, qty in raw.items():
            key = f"{side}:{bp}"
            if bp in buckets and buckets[bp].qty > 0:
                # Bucket activo — actualizar en lugar de recrear
                b = buckets[bp]
                b.prev_qty = b.qty   # guardar antes de actualizar para trend
                b.qty = qty
                b.last_seen = now
                if qty > b.peak_qty:  # peak_qty solo crece, nunca decrece
                    b.peak_qty = qty
                    b.peak_seen_at = now  # actualizar peak_seen_at solo cuando el peak crece
            else:
                # Bucket nuevo o fue marcado como removido (qty=0)
                # Determinar si es reaparición rápida (anti-flicker)
                removed_at = self._recently_removed.get(key)
                if removed_at is not None and (now - removed_at) < WALL_REAPPEAR_WINDOW:
                    # Anti-flicker: conservar first_seen original
                    if bp in buckets:
                        # Reutilizar bucket existente (conserva tracked, peak_qty, etc.)
                        b = buckets[bp]
                        b.prev_qty = b.qty
                        b.qty = qty
                        b.last_seen = now
                        if qty > b.peak_qty:
                            b.peak_qty = qty
                            b.peak_seen_at = now
                        self._recently_removed.pop(key, None)
                        continue
                    else:
                        first_seen = now
                    self._recently_removed.pop(key, None)
                else:
                    # Reaparición tardía o bucket completamente nuevo → resetear
                    first_seen = now
                    self._recently_removed.pop(key, None)
                buckets[bp] = BucketInfo(
                    bucket_price=bp, qty=qty, side=side,
                    first_seen=first_seen, last_seen=now, peak_qty=qty,
                    prev_qty=qty, peak_seen_at=now,
                )

    def _apply_peak_decay(self, now: float) -> None:
        """Decay del peak si lleva >4h sin tocarse — evita peaks fantasma."""
        for buckets in (self._bid_buckets, self._ask_buckets):
            for b in buckets.values():
                if b.peak_seen_at == 0.0:
                    continue  # bucket reciente, sin peak histórico aún
                if now - b.peak_seen_at > PEAK_DECAY_AFTER_S:
                    # Decay suave: peak baja a max(qty * 1.5, qty actual)
                    new_peak = max(b.qty * 1.5, b.qty)
                    if new_peak < b.peak_qty:
                        b.peak_qty = new_peak
                        b.peak_seen_at = now

    def _enforce_cap(self) -> None:
        """Aplica MAX_BUCKETS_PER_SIDE evictando los de z mínimo.

        Se ejecuta DESPUÉS de _compute_zscores para que la evicción priorice
        preservar walls importantes (z alto). Buckets TRACKED están protegidos
        del cap — solo se evictan no-tracked.
        """
        for buckets in (self._bid_buckets, self._ask_buckets):
            if len(buckets) <= MAX_BUCKETS_PER_SIDE:
                continue
            non_tracked = [(bp, b) for bp, b in buckets.items() if not b.tracked]
            tracked_count = len(buckets) - len(non_tracked)
            target_evict = len(buckets) - MAX_BUCKETS_PER_SIDE
            if tracked_count >= MAX_BUCKETS_PER_SIDE:
                continue  # Todos los slots los ocupan TRACKED — no evictar
            sorted_non_tracked = sorted(non_tracked, key=lambda kv: kv[1].zscore)
            for bp, _ in sorted_non_tracked[:target_evict]:
                del buckets[bp]

    def _mark_removed(self, side: str, bp: float, now: float) -> None:
        """Registra remoción para anti-flicker; si pasa WALL_REAPPEAR_WINDOW, borra."""
        key = f"{side}:{bp}"
        self._recently_removed[key] = now
        # Marcar qty=0 para que no aparezca como eligible pero conservar first_seen
        if bp in (self._bid_buckets if side == "bid" else self._ask_buckets):
            b = (self._bid_buckets if side == "bid" else self._ask_buckets)[bp]
            b.prev_qty = b.qty
            b.qty = 0.0

    # ── Lógica interna — Z-score MAD ──────────────────────────────────────────

    def _compute_zscores(self) -> None:
        """Calcula z-score MAD POR BANDA de distancia al precio.

        Cada banda tiene su propia población — un wall lejos del precio compite
        solo con sus pares de banda, no con la masa de market making cercano.
        Esto evita que walls institucionales en zonas profundas se descarten
        por el efecto-aplastamiento del z-score global.
        """
        if self._current_price <= 0:
            return
        self._compute_side_zscores(self._bid_buckets)
        self._compute_side_zscores(self._ask_buckets)

    def _band_index(self, bucket_price: float) -> int:
        """Devuelve el índice de banda (0..N-1) según la distancia al precio actual."""
        bands = PRESET_BANDS[self._preset]
        distance_pct = abs(bucket_price - self._current_price) / self._current_price * 100.0
        for i, upper in enumerate(bands):
            if distance_pct <= upper:
                return i
        return len(bands) - 1  # fallback: última banda (no debería pasar si está en ventana)

    def _stats(self, buckets_list: list[BucketInfo]) -> tuple[float, float]:
        """Devuelve (median, sigma_eq) para una lista de buckets activos."""
        qtys = [b.qty for b in buckets_list]
        median = statistics.median(qtys)
        mad = statistics.median([abs(q - median) for q in qtys])
        sigma_eq = max(1.4826 * mad, MAD_EPSILON)
        return median, sigma_eq

    def _compute_side_zscores(self, buckets: dict[float, BucketInfo]) -> None:
        """Z-score robusto MAD por banda — buckets compiten solo con sus pares de banda.

        Cuando una banda es esparsa (< MIN_BAND_POPULATION buckets), aplicamos
        un fallback que prioriza preservar la sensibilidad a walls institucionales
        en zonas profundas (Opción C — "outer pool" en lugar de global directo):

        1. Para WIDE (3 bandas): si banda 1 o 2 es esparsa, fallback a pool de
           bandas externas (1 ∪ 2 sin banda 0). Esto evita que la masa de market
           making cercano (band 0) aplaste el wall solitario en zona profunda.
        2. Para MEDIUM/TIGHT (1-2 bandas): no hay "outer pool" — fallback a stats
           globales del lado (comportamiento original).
        3. Si el outer pool queda esparso también: fallback final a global del lado.
        """
        active = [b for b in buckets.values() if b.qty > 0]
        if not active:
            for b in buckets.values():
                b.zscore = 0.0
            return

        # Inactivos → z=0
        for b in buckets.values():
            if b.qty <= 0:
                b.zscore = 0.0

        # Stats globales del lado (fallback final)
        global_median, global_sigma = self._stats(active)

        # Agrupar por banda
        bands_buckets: dict[int, list[BucketInfo]] = {}
        for b in active:
            idx = self._band_index(b.bucket_price)
            bands_buckets.setdefault(idx, []).append(b)

        bands_count = len(PRESET_BANDS[self._preset])

        # Pre-computar stats del "outer pool" (bandas 1+, excluyendo band 0) para WIDE.
        # Solo se usa si hay >=3 bandas Y el pool tiene población suficiente.
        outer_pool_stats: tuple[float, float] | None = None
        if bands_count >= 3:
            outer_pool = [b for b in active if self._band_index(b.bucket_price) >= 1]
            if len(outer_pool) >= MIN_BAND_POPULATION:
                outer_pool_stats = self._stats(outer_pool)

        # Computar z-score MAD por banda (o fallback inteligente si esparsa)
        for band_idx, band_buckets in bands_buckets.items():
            if len(band_buckets) >= MIN_BAND_POPULATION:
                # Banda con población suficiente → stats propias
                median, sigma_eq = self._stats(band_buckets)
            elif outer_pool_stats is not None and band_idx >= 1:
                # Banda esparsa exterior en WIDE → usar outer pool (excluye band 0)
                median, sigma_eq = outer_pool_stats
            else:
                # Sin outer pool (TIGHT/MEDIUM) o banda 0 esparsa → fallback global
                median, sigma_eq = global_median, global_sigma

            for b in band_buckets:
                b.zscore = (b.qty - median) / sigma_eq

        # Buckets con qty=0 → z=0
        for b in buckets.values():
            if b.qty <= 0:
                b.zscore = 0.0

    # ── Lógica interna — Tracked Walls ────────────────────────────────────────

    def _update_tracking_state(self, now: float) -> None:
        """Actualiza el estado TRACKED de todos los buckets.

        Un bucket se convierte en TRACKED cuando cumple:
          - zscore >= Z_THRESHOLD
          - (now - first_seen) >= MIN_PERSISTENCE_S
          - tracked == False (primera vez)
        Una vez TRACKED, permanece hasta que _clean_stale lo elimine.
        """
        for buckets in (self._bid_buckets, self._ask_buckets):
            for b in buckets.values():
                if not b.tracked:
                    if b.zscore >= Z_THRESHOLD and (now - b.first_seen) >= MIN_PERSISTENCE_S:
                        b.tracked = True
                        b.tracked_since = now

    # ── Lógica interna — limpieza ──────────────────────────────────────────────

    def _clean_stale(self, now: float) -> None:
        """Purga buckets stale según su estado TRACKED o no.

        - TRACKED: permanece hasta que qty=0 >5min O qty<20% peak >3min
        - No TRACKED: comportamiento original (STALE_BUCKET_TTL si qty=0)
        """
        for buckets in (self._bid_buckets, self._ask_buckets):
            for bp in list(buckets.keys()):
                b = buckets[bp]
                if b.tracked:
                    # Lógica de eliminación especial para TRACKED walls
                    if b.qty <= 0:
                        # Setear qty_zero_since si aún no está en cero
                        if b.qty_zero_since == 0.0:
                            b.qty_zero_since = now
                        elif now - b.qty_zero_since > TRACKED_MAX_ABSENCE_S:
                            del buckets[bp]
                            continue
                    else:
                        # qty > 0 → resetear contador de ausencia
                        b.qty_zero_since = 0.0

                        # Verificar si qty está por debajo del 20% del peak
                        if b.peak_qty > 0 and b.qty < b.peak_qty * TRACKED_MIN_PCT_OF_PEAK:
                            if b.qty_reduced_since == 0.0:
                                b.qty_reduced_since = now
                            elif now - b.qty_reduced_since > TRACKED_MAX_REDUCED_S:
                                del buckets[bp]
                                continue
                        else:
                            # qty >= 20% del peak → resetear contador de reducción
                            b.qty_reduced_since = 0.0
                else:
                    # Comportamiento original para no-TRACKED
                    cutoff = now - STALE_BUCKET_TTL
                    if b.qty <= 0 and b.last_seen < cutoff:
                        del buckets[bp]

    def _purge_out_of_window(self) -> None:
        """Elimina buckets que caen fuera de la nueva ventana tras cambio de preset."""
        if self._current_price <= 0:
            return
        win_low, win_high = self._window_bounds()
        for buckets in (self._bid_buckets, self._ask_buckets):
            for bp in list(buckets.keys()):
                if not (win_low <= bp <= win_high):
                    del buckets[bp]

    # ── Indicadores ──────────────────────────────────────────────────────────

    def _update_indicators(self, now: float) -> None:
        """Actualiza el dict de indicadores para IndicatorRegistry."""
        def eligible(b: BucketInfo) -> bool:
            if b.tracked:
                return True
            return b.zscore >= Z_THRESHOLD and (now - b.first_seen) >= MIN_PERSISTENCE_S

        bids_eligible = sorted(
            [b for b in self._bid_buckets.values() if eligible(b)],
            key=lambda b: b.zscore, reverse=True
        )
        asks_eligible = sorted(
            [b for b in self._ask_buckets.values() if eligible(b)],
            key=lambda b: b.zscore, reverse=True
        )

        top_bid = bids_eligible[0] if bids_eligible else None
        top_ask = asks_eligible[0] if asks_eligible else None

        self._indicators = {
            # 4 keys principales (spec FR-7)
            "passive_wall_zscore_bid": top_bid.zscore if top_bid else 0.0,
            "passive_wall_zscore_ask": top_ask.zscore if top_ask else 0.0,
            "passive_wall_persistence_bid_h": ((now - top_bid.first_seen) / 3600.0) if top_bid else 0.0,
            "passive_wall_persistence_ask_h": ((now - top_ask.first_seen) / 3600.0) if top_ask else 0.0,
            # 4 keys extras (design section 5)
            "passive_wall_price_bid": top_bid.bucket_price if top_bid else 0.0,
            "passive_wall_price_ask": top_ask.bucket_price if top_ask else 0.0,
            "passive_wall_count_bid": len(bids_eligible),
            "passive_wall_count_ask": len(asks_eligible),
        }

    # ── Serialización ─────────────────────────────────────────────────────────

    def _serialize(self, b: BucketInfo, now: float) -> dict:
        """Serializa un bucket al formato del payload WS/REST.

        Campos:
          price, qty, peak_qty, pct_remaining, trend (+1/0/-1), zscore,
          persistence_seconds, first_seen_ts, tracked, max_qty (alias de peak_qty)
        """
        # Trend: +1 si qty creció >5% vs prev_qty, -1 si cayó >5%, 0 si estable
        if b.prev_qty > 0:
            ratio = b.qty / b.prev_qty
            if ratio > 1.05:
                trend = 1
            elif ratio < 0.95:
                trend = -1
            else:
                trend = 0
        else:
            trend = 0

        pct_remaining = (b.qty / b.peak_qty) if b.peak_qty > 0 else 1.0
        peak_age = (now - b.peak_seen_at) if b.peak_seen_at > 0 else 0.0

        return {
            "price": b.bucket_price,
            "qty": b.qty,
            "peak_qty": b.peak_qty,
            "peak_age_seconds": round(peak_age, 1),
            "pct_remaining": round(pct_remaining, 4),
            "trend": trend,
            "zscore": round(b.zscore, 4),
            "persistence_seconds": round(now - b.first_seen, 1),
            "first_seen_ts": int(b.first_seen * 1000),
            "tracked": b.tracked,
            "max_qty": b.peak_qty,  # alias para retrocompatibilidad con tests existentes
        }
