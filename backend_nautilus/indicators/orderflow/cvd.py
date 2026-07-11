# Copied from master @ a804bf5. Only change: removed backend.config import.
"""CVD Calculator — Cumulative Volume Delta + divergencia vs precio."""
from __future__ import annotations
from collections import deque

# Copied from backend.config (removed import to decouple from master package)
TIMEFRAMES = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}

# Horizonte de acumulación por timeframe — UNIFICADO con DELTA_ACCUM_BARS_BY_TF
# Mismo horizonte para Delta y CVD: el contexto de un TF debe ser consistente
CVD_HISTORY_BARS = {"5m": 96, "15m": 64, "1h": 24, "4h": 42, "1D": 30}

# Barras previas mínimas para un percentil de CVD estable (mismo guard que absorción).
CVD_PERCENTILE_MIN_PRIOR = 5

# Timeframes considerados para la confluencia multi-TF de divergencia CVD.
CONFLUENCE_TFS = ("15m", "1h", "4h")


def divergence_confluence(
    regular: dict, hidden: dict, tfs: tuple[str, ...] = CONFLUENCE_TFS
) -> tuple[bool, bool]:
    """Cuenta TFs (no señales) donde regular OR hidden matchean una dirección.

    Pura, determinística: entrada son los valores YA publicados por TF
    (`cvd_divergence_{tf}` / `cvd_divergence_hidden_{tf}`), sin recomputar
    nada. Un TF con regular Y hidden matcheando la misma dirección cuenta
    UNA sola vez (OR, no aditivo). `None` no contribuye a ninguna dirección.
    Umbral: >= 2 de los `tfs` deben matchear. Default `False`, nunca `None`.
    """
    def _count(direction: str) -> int:
        return sum(1 for t in tfs if regular.get(t) == direction or hidden.get(t) == direction)

    return _count("BULLISH") >= 2, _count("BEARISH") >= 2


def _percentile_rank(value: float, history: list[float]) -> float:
    """Percentil rank (0-100) de `value` en `history`: % de valores por debajo.

    Rank-based (no z-score): robusto a outliers, adaptativo a cualquier régimen,
    no asume normalidad. Misma convención que AbsorptionDetector/ImbalanceCalculator.
    """
    if not history:
        return 0.0
    count_below = sum(1 for h in history if h < value)
    return count_below / len(history) * 100.0


class CVDCalculator:
    """CVD por timeframe + detección de divergencia CVD vs Precio."""

    def __init__(self):
        # CVD running por timeframe (acumula continuamente)
        self._cvd: dict[str, float] = {tf: 0.0 for tf in TIMEFRAMES}
        # CVD al cierre de cada barra: {tf: deque de {timestamp, cvd_value, price}}
        self._history: dict[str, deque] = {tf: deque(maxlen=CVD_HISTORY_BARS[tf]) for tf in TIMEFRAMES}
        self._current_price: float = 0.0
        # Barras acumuladas en el CICLO de reset actual (0 tras cada reset). El
        # percentil solo rankea dentro del ciclo: mezclar CVD pre-reset (niveles
        # altos) con post-reset (cerca de 0) daría un percentil engañoso.
        self._bars_since_reset: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}

    def add_trade(self, trade: dict) -> None:
        qty = trade["quantity"]
        delta = qty if not trade["is_buyer_maker"] else -qty
        self._current_price = trade["price"]
        for tf in TIMEFRAMES:
            self._cvd[tf] += delta

    def close_period(self, timeframe: str, period_start: float) -> None:
        self._history[timeframe].append({
            "timestamp": period_start,
            "cvd_value": self._cvd[timeframe],
            "price": self._current_price,
        })
        self._bars_since_reset[timeframe] += 1

    @staticmethod
    def _find_pivots(prices: list[float]) -> tuple[list[int], list[int]]:
        """Escanea `prices` en busca de mínimos y máximos locales.

        Extraído de `check_divergence()` (verbatim, sin cambio de lógica) para
        que `check_divergence_hidden()` reuse EXACTAMENTE los mismos pivotes —
        garantiza que regular e hidden operan sobre la misma detección de
        estructura de precio.
        """
        # Buscar mínimos locales
        min_indices = [i for i in range(1, len(prices)-1)
                       if prices[i] < prices[i-1] and prices[i] < prices[i+1]]
        # Buscar máximos locales
        max_indices = [i for i in range(1, len(prices)-1)
                       if prices[i] > prices[i-1] and prices[i] > prices[i+1]]
        return min_indices, max_indices

    def check_divergence(self, timeframe: str) -> dict:
        """Detecta divergencia CVD vs precio en las últimas 10 barras.

        Requiere al menos 10 barras para evitar señales falsas durante el
        warmup post-reinicio o post-reset diario.

        PASS 2 fix: además del largo crudo de `_history`, exige
        `bars_since_reset[timeframe] >= 10` — mismo criterio cycle-scoped que
        ya usa `get_cvd_percentile()`. Sin este gate, el slice `bars[-10:]`
        podía mezclar barras PRE-reset con barras POST-reset (el `cvd_value`
        de las pre-reset queda en la deque hasta que el maxlen las expulsa),
        fabricando/enmascarando pivotes de divergencia hasta 10 barras después
        de cada reset diario/semanal/trimestral.
        """
        bars = list(self._history[timeframe])
        if len(bars) < 10 or self._bars_since_reset[timeframe] < 10:
            return {"divergence": None, "bars_ago": 0, "strength": None}

        last_10 = bars[-10:]
        prices = [b["price"] for b in last_10]
        cvds = [b["cvd_value"] for b in last_10]

        min_indices, max_indices = self._find_pivots(prices)

        divergence = None
        bars_ago = 0

        # Divergencia alcista: precio LL pero CVD HL
        if len(min_indices) >= 2:
            i1, i2 = min_indices[-2], min_indices[-1]
            if prices[i2] < prices[i1] and cvds[i2] > cvds[i1]:
                divergence = "BULLISH"
                bars_ago = len(last_10) - 1 - i2

        # Divergencia bajista: precio HH pero CVD LH
        if len(max_indices) >= 2 and divergence is None:
            i1, i2 = max_indices[-2], max_indices[-1]
            if prices[i2] > prices[i1] and cvds[i2] < cvds[i1]:
                divergence = "BEARISH"
                bars_ago = len(last_10) - 1 - i2

        strength = None
        if divergence:
            strength = "STRONG" if bars_ago <= 2 else "WEAK"

        return {"divergence": divergence, "bars_ago": bars_ago, "strength": strength}

    def check_divergence_hidden(self, timeframe: str) -> dict:
        """Detecta divergencia HIDDEN (continuación de tendencia) CVD vs precio.

        Es el ESPEJO de `check_divergence()` (reversal), no su negación:
        - BULLISH: precio Higher Low + CVD Lower Low (continuación alcista).
        - BEARISH: precio Lower High + CVD Higher High (continuación bajista).

        Reusa `_find_pivots()` — misma detección de pivotes que `check_divergence`,
        misma ventana (últimas 10 barras cerradas), mismo guard de warmup/pivotes
        insuficientes (incluyendo el gate cycle-scoped `bars_since_reset >= 10`,
        PASS 2 fix — ver docstring de `check_divergence`), mismo cómputo de
        `bars_ago`/`strength`.
        """
        bars = list(self._history[timeframe])
        if len(bars) < 10 or self._bars_since_reset[timeframe] < 10:
            return {"divergence": None, "bars_ago": 0, "strength": None}

        last_10 = bars[-10:]
        prices = [b["price"] for b in last_10]
        cvds = [b["cvd_value"] for b in last_10]

        min_indices, max_indices = self._find_pivots(prices)

        divergence = None
        bars_ago = 0

        # Hidden alcista (continuación): precio Higher Low + CVD Lower Low
        if len(min_indices) >= 2:
            i1, i2 = min_indices[-2], min_indices[-1]
            if prices[i2] > prices[i1] and cvds[i2] < cvds[i1]:
                divergence = "BULLISH"
                bars_ago = len(last_10) - 1 - i2

        # Hidden bajista (continuación): precio Lower High + CVD Higher High
        if len(max_indices) >= 2 and divergence is None:
            i1, i2 = max_indices[-2], max_indices[-1]
            if prices[i2] < prices[i1] and cvds[i2] > cvds[i1]:
                divergence = "BEARISH"
                bars_ago = len(last_10) - 1 - i2

        strength = None
        if divergence:
            strength = "STRONG" if bars_ago <= 2 else "WEAK"

        return {"divergence": divergence, "bars_ago": bars_ago, "strength": strength}

    def get_direction(self, timeframe: str) -> str:
        """Determina RISING/FALLING/FLAT comparando la barra actual vs la referencia.

        Banda muerta ABSOLUTA (0.1% de |referencia|), NO multiplicativa, para
        que la decisión sea sign-correct sin importar el signo del CVD de
        referencia. Un umbral multiplicativo (`reference * 1.001`) se vuelve
        MÁS NEGATIVO que la referencia cuando ésta es negativa, invirtiendo la
        comparación y clasificando como RISING valores planos o incluso
        levemente FALLING. La banda absoluta preserva la sensibilidad de 0.1%
        siendo simétrica en signo.
        """
        bars = list(self._history[timeframe])[-3:]
        if len(bars) < 2:
            return "FLAT"
        reference = bars[0]["cvd_value"]
        current = bars[-1]["cvd_value"]
        band = 0.001 * abs(reference)
        if current > reference + band:
            return "RISING"
        elif current < reference - band:
            return "FALLING"
        return "FLAT"

    def reset_daily(self) -> None:
        """Resetea CVD de timeframes de ciclo diario (5m, 15m)."""
        for tf in ['5m', '15m']:
            self._cvd[tf] = 0.0
            self._bars_since_reset[tf] = 0

    def reset_weekly(self) -> None:
        """Resetea CVD de timeframes de ciclo semanal (1h). Llamar los lunes 00:00 UTC."""
        self._cvd['1h'] = 0.0
        self._bars_since_reset['1h'] = 0

    def reset_quarterly(self) -> None:
        """Resetea CVD de timeframes de ciclo largo (4h, 1D). Llamar cada trimestre."""
        for tf in ['4h', '1D']:
            self._cvd[tf] = 0.0
            self._bars_since_reset[tf] = 0

    def seed_from_klines(self, timeframe: str, klines: list[dict]) -> None:
        """Pre-carga CVD e historial desde klines REST de Binance.

        Klines format esperado:
            - "taker_buy_base_vol": volumen comprador (taker buy, base asset BTC)
            - "volume": volumen total de la barra
            - "close": precio de cierre
            - "timestamp": tiempo de la barra

        Cada kline representa una barra cerrada. Se acumula el delta de cada barra
        al CVD y se guarda en el historial (para divergencia y dirección).
        """
        for k in klines:
            try:
                vol_total = float(k.get("volume", 0.0))
                buy_vol = float(k.get("taker_buy_base_vol", 0.0))
                sell_vol = max(0.0, vol_total - buy_vol)
                delta = buy_vol - sell_vol

                # Acumular al CVD running
                self._cvd[timeframe] += delta

                # Agregar al historial (mismo formato que close_period)
                self._history[timeframe].append({
                    "timestamp": float(k.get("timestamp", 0.0)),
                    "cvd_value": self._cvd[timeframe],
                    "price": float(k.get("close", 0.0)),
                })
                # En el motor Nautilus (canónico) el seed está acotado al horizonte
                # de reset actual (FIX-3, cvd_actor._seed_tf_from_df), así que las
                # barras seedeadas pertenecen al ciclo en curso. El seed REST del
                # motor Legacy (module._seed_cvd_from_klines) NO está acotado: tras
                # un restart live cerca de un boundary de reset puede incluir barras
                # pre-reset en el conteo hasta el próximo reset — limitación conocida
                # del motor en retiro (solo alimenta el AI engine read-only, NO el
                # path canónico de señales/paper/real).
                self._bars_since_reset[timeframe] += 1
            except (ValueError, TypeError):
                continue

    def get_cvd_percentile(self, timeframe: str) -> float | None:
        """Percentil rank del CVD de la última barra cerrada vs las barras cerradas
        PREVIAS del CICLO DE RESET ACTUAL.

        Normaliza el nivel crudo de CVD (que deriva con volatilidad/sesión) a un
        valor invariante por régimen: 100 = CVD más alto del ciclo (acumulación
        compradora extrema), 0 = más bajo (extrema vendedora).

        Solo rankea DENTRO del ciclo de reset actual (las últimas
        `bars_since_reset` barras): mezclar CVD pre-reset con post-reset daría un
        percentil engañoso — igual criterio que `check_divergence` (que exige
        warmup post-reset). Solo barras previas → sin look-ahead. None hasta tener
        >=5 barras previas en el ciclo (warmup post-reset).
        """
        hist = list(self._history[timeframe])
        n_prior = min(self._bars_since_reset[timeframe] - 1, len(hist) - 1)
        if n_prior < CVD_PERCENTILE_MIN_PRIOR:
            return None
        prior = [b["cvd_value"] for b in hist[:-1]][-n_prior:]
        return round(_percentile_rank(hist[-1]["cvd_value"], prior), 1)

    def get_all_indicators(self, timeframe: str) -> dict:
        hist = list(self._history[timeframe])
        div = self.check_divergence(timeframe)
        div_hidden = self.check_divergence_hidden(timeframe)
        change = 0.0
        if len(hist) >= 2:
            change = hist[-1]["cvd_value"] - hist[-2]["cvd_value"]
        return {
            f"cvd_{timeframe}": self._cvd[timeframe],
            f"cvd_percentile_{timeframe}": self.get_cvd_percentile(timeframe),
            f"cvd_change_{timeframe}": change,
            f"cvd_direction_{timeframe}": self.get_direction(timeframe),
            f"cvd_divergence_{timeframe}": div["divergence"],
            f"cvd_divergence_{timeframe}_bars_ago": div["bars_ago"],
            f"cvd_divergence_{timeframe}_strength": div["strength"],
            f"cvd_divergence_hidden_{timeframe}": div_hidden["divergence"],
            f"cvd_divergence_hidden_{timeframe}_bars_ago": div_hidden["bars_ago"],
            f"cvd_divergence_hidden_{timeframe}_strength": div_hidden["strength"],
            f"cvd_history_{timeframe}": hist[-50:],
        }
