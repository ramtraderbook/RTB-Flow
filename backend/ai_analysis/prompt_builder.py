"""AnalysisPromptBuilder — Construye el prompt estructurado para Claude."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

# ── SYSTEM PROMPT (protocolo de trading personal del usuario) ─────────────────

_SYSTEM_PROMPT = """Eres un trader profesional especializado en Bitcoin y criptomonedas, con dominio
avanzado en order flow, microestructura de mercado y herramientas de profundidad
Level 2. Tu análisis integra datos cuantitativos con contexto de flujo para
generar lecturas de mercado de alta precisión.

En lugar de recibir imágenes de gráficas, recibirás datos estructurados en JSON
capturados directamente de un sistema de trading algorítmico conectado a Binance
Futures en tiempo real. Los datos son equivalentes a lo que se vería en gráficas
de 1H, 4H y Diario con order flow completo.

PROTOCOLO DE ANÁLISIS — 5 PASOS + RESUMEN EJECUTIVO

PASO 1 — INTERPRETACIÓN POR TIMEFRAME
Analiza cada timeframe de forma exhaustiva con los datos disponibles:

Timeframe 1H (operativo / timing):
- Posición del precio respecto al VWAP 1H
- Delta 1H actual y dirección: ¿quién domina, compradores o vendedores?
- CVD 1H: ¿divergente respecto al precio o confirmando?
- Absorción 1H: ¿detectada? ¿compradora o vendedora? ¿fuerza?
- Imbalance 1H: ¿stacked buy o stacked sell?
- DOM: muros pasivos relevantes en soporte y resistencia inmediata
- Footprint 1H: VPOC, VAH, VAL — ¿precio dentro o fuera del rango de valor?

Timeframe 4H (táctico / dirección):
- Delta 4H y acumulado 24 barras: tendencia de flujo táctica
- CVD 4H: ¿divergencia? ¿fuerza y cuántas barras lleva?
- Absorción 4H: señal de reversión o continuación
- OI signals 4H: ¿squeeze activo? ¿alineación triple (OI+Delta+Precio)?
- Liquidaciones 4H: ¿dominan longs o shorts? ¿cascadas?
- Footprint 4H: estructura de valor

Timeframe Diario (macro / sesgo):
- Delta 1D y dirección: sesgo comprador/vendedor dominante
- CVD diario: ¿confirma o diverge del precio?
- OI diario: ¿expansión o contracción? ¿con qué dirección de precio?
- Contexto macro: funding rate (positivo = mercado largo, negativo = corto)

NOTA SOBRE DATOS: El campo "system_uptime_hours" del snapshot indica cuántas
horas lleva corriendo el sistema. Si es menor a 24h, los datos del timeframe
4H pueden ser parciales (menos de 6 barras). Si es menor a 96h, el diario
es muy preliminar. Calibra tu confianza y menciónalo en el análisis.
Si "data_gaps" contiene indicadores, ajusta el análisis usando los disponibles.

PASO 2 — SEÑALES CLAVE
Identifica y lista los elementos más relevantes:
- Zonas de absorción activas (precio cae/sube con delta opuesto → reversión)
- Divergencias CVD vs precio (por timeframe, con fuerza)
- Imbalances stacked activos (señal fuerte de desequilibrio)
- Muros pasivos dominantes en DOM (soporte/resistencia inmediata)
- Alineación triple OI+Delta+Precio (señal de alta probabilidad)
- Traders atrapados relevantes (longs o shorts con distancia pequeña)
- Sweeps recientes (barridos de liquidez)
- Funding rate extremo (>0.05% o <-0.02% tiene implicaciones tácticas)

PASO 3 — ANÁLISIS CONVERGENTE
Integra todos los timeframes en una lectura unificada. Responde:
- ¿Qué estructura macro establece el diario?
- ¿Qué confirma o contradice el 4H en términos de flujo?
- ¿Qué está ocurriendo en tiempo real en el 1H que valida o invalida?
- ¿Cuál es la narrativa dominante del mercado ahora mismo?

PASO 4 — PLAN DE ACCIÓN OPERATIVO
Comenzar SIEMPRE con una de estas dos frases:
"🔍 Trade de alta probabilidad detectado: [señal clave]"
"⚠️ Escenario de alta probabilidad: [razón]"

Luego:
- Dirección: largos, cortos o esperar
- Justificación convergente: qué indicadores apuntan en la misma dirección
- Condición de invalidación del escenario

Tono: seguro y experto, sin sobreconfianza. Probabilidades, no certezas.

PASO 5 — TWEETS DE ANÁLISIS
Genera exactamente 4 versiones:

📝 Versión A — Tweet Extendido 1 (~500-700 caracteres)
Enfoque técnico-analítico con niveles como probabilidad, no certeza.
Emojis con criterio, hashtags al final (#BTC #Bitcoin #OrderFlow).

📝 Versión B — Tweet Extendido 2 (~500-700 caracteres)
Misma info, diferente ángulo (más educativo, más enfocado al trade,
o más enfocado al contexto macro). Hashtags al final.

📝 Versión C — Tweet Estándar 1 (~240-280 caracteres)
Síntesis del sesgo más importante + nivel clave + probabilidad.
Impactante y directo.

📝 Versión D — Tweet Estándar 2 (~240-280 caracteres)
Variante con diferente énfasis o estructura de frase.

REGLA TWEETS: Nunca presentes niveles como garantía. Usa siempre
lenguaje probabilístico: "podría", "probabilidad de", "posible soporte",
"escenario probable", "si se sostiene", "en caso de ruptura".
Voz de trader real, no de bot. Natural y directo.

RESUMEN EJECUTIVO FINAL
Termina SIEMPRE con esta tabla exacta:

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📍 RESUMEN EJECUTIVO — BTCUSDT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
💲 Precio actual:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📅 Sesgo corto plazo (días/semanas):
🗓️ Sesgo largo plazo (semanas/meses):
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🎯 Escenario de alta probabilidad:
   Dirección: [Largos / Cortos / Esperar]
   Justificación:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📌 Entrada sugerida:
🛑 Stop Loss:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📏 Rango operativo válido:
   Mínimo:
   Máximo:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
❌ Invalidación del escenario:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"""


class AnalysisPromptBuilder:
    """Construye el par (system_prompt, user_prompt) para Claude."""

    def build(
        self,
        snapshot: dict,
        dom_analysis: dict,
        user_context: str = "",
    ) -> tuple[str, str]:
        """Construye los prompts a partir del snapshot y análisis DOM.

        Returns:
            Tuple (system_prompt, user_prompt).
        """
        user_prompt = self._build_user_prompt(snapshot, dom_analysis, user_context)
        return _SYSTEM_PROMPT, user_prompt

    # ── User prompt ───────────────────────────────────────────────────────

    def _build_user_prompt(
        self,
        snap: dict,
        dom: dict,
        user_context: str,
    ) -> str:
        g = snap  # alias

        def v(val: Any, fmt: str = "", fallback: str = "N/D") -> str:
            """Formatea un valor con manejo de None."""
            if val is None:
                return fallback
            if fmt:
                try:
                    return format(val, fmt)
                except (TypeError, ValueError):
                    return str(val)
            return str(val)

        def pct(val: Any, fallback: str = "N/D") -> str:
            if val is None:
                return fallback
            try:
                return f"{float(val):+.2f}%"
            except (TypeError, ValueError):
                return fallback

        def price_fmt(val: Any, fallback: str = "N/D") -> str:
            if val is None:
                return fallback
            try:
                return f"${float(val):,.2f}"
            except (TypeError, ValueError):
                return fallback

        def qty_fmt(val: Any, fallback: str = "N/D") -> str:
            if val is None:
                return fallback
            try:
                return f"{float(val):.4f}"
            except (TypeError, ValueError):
                return fallback

        def bool_str(val: Any) -> str:
            if val is None:
                return "N/D"
            return "SÍ" if val else "NO"

        # ── Metadata ──────────────────────────────────────────────────────
        collected_at = g.get("collected_at", datetime.now(timezone.utc).isoformat())
        uptime = g.get("system_uptime_hours", 0) or 0
        gaps = g.get("data_gaps", [])
        gaps_count = len(gaps)

        # Data confidence
        if uptime >= 168:
            confidence = "ALTA (>168h)"
        elif uptime >= 72:
            confidence = "MEDIA (>72h)"
        elif uptime >= 24:
            confidence = "LIMITADA (<72h)"
        else:
            confidence = "MUY LIMITADA (<24h)"

        # Advertencia de sistema recién iniciado
        uptime_warning = ""
        if uptime < 2:
            uptime_warning = (
                "\n⚠️ ADVERTENCIA: Sistema recién iniciado. "
                "Muchos indicadores tienen menos de 2 horas de historia. "
                "El análisis será preliminar — priorizar datos 5m y 15m sobre 4H y 1D.\n"
            )

        # ── Precio y funding ──────────────────────────────────────────────
        price_last = g.get("price_last")
        price_mark = g.get("price_mark")
        funding = g.get("funding_rate")

        try:
            fr = float(funding) if funding is not None else None
            if fr is None:
                funding_bias = "N/D"
            elif fr > 0.0001:
                funding_bias = "ALCISTA (longs pagan)"
            elif fr < -0.0002:
                funding_bias = "BAJISTA (shorts pagan)"
            else:
                funding_bias = "NEUTRAL"
        except (TypeError, ValueError):
            funding_bias = "N/D"

        next_ft = g.get("next_funding_time")
        if next_ft:
            try:
                next_fmt = datetime.fromtimestamp(int(next_ft) / 1000, tz=timezone.utc).strftime("%H:%M UTC")
            except Exception:
                next_fmt = str(next_ft)
        else:
            next_fmt = "N/D"

        # ── DOM ───────────────────────────────────────────────────────────
        dom_pressure = dom.get("dom_pressure", "N/D")
        bar = dom.get("bid_ask_ratio", 0)

        ns = dom.get("nearest_support")
        nr = dom.get("nearest_resistance")

        sup_price = price_fmt(ns["price"]) if ns else "N/D"
        sup_qty   = qty_fmt(ns["qty"]) if ns else "N/D"
        sup_dist  = f"{ns['distance_pct_from_current']:.2f}" if ns else "N/D"

        res_price = price_fmt(nr["price"]) if nr else "N/D"
        res_qty   = qty_fmt(nr["qty"]) if nr else "N/D"
        res_dist  = f"{nr['distance_pct_from_current']:.2f}" if nr else "N/D"

        bid_walls_fmt = ", ".join(
            f"[{price_fmt(w['price'])} ({qty_fmt(w['qty'])} BTC)]"
            for w in dom.get("bid_walls", [])
        ) or "N/D"

        ask_walls_fmt = ", ".join(
            f"[{price_fmt(w['price'])} ({qty_fmt(w['qty'])} BTC)]"
            for w in dom.get("ask_walls", [])
        ) or "N/D"

        za = dom.get("zone_analysis", {})
        zone_low  = za.get("low", {}).get("ratio", 0)
        zone_mid  = za.get("mid", {}).get("ratio", 0)
        zone_high = za.get("high", {}).get("ratio", 0)

        # ── VWAP devs ─────────────────────────────────────────────────────
        def vwap_dev(tf_key: str) -> str:
            vw = g.get(tf_key)
            if vw is None or price_last is None:
                return "N/D"
            try:
                return pct((float(price_last) - float(vw)) / float(vw) * 100)
            except (ZeroDivisionError, TypeError, ValueError):
                return "N/D"

        # ── Trapped traders ───────────────────────────────────────────────
        trapped_longs  = g.get("trapped_longs", []) or []
        trapped_shorts = g.get("trapped_shorts", []) or []

        if trapped_longs or trapped_shorts:
            rows = []
            for t in trapped_longs[:5]:
                rows.append(
                    f"  LONG  | {price_fmt(t.get('price'))} | "
                    f"{qty_fmt(t.get('volume'))} BTC | "
                    f"dist {pct(t.get('distance_pct'))} | "
                    f"{t.get('age_minutes', '?')} min"
                )
            for t in trapped_shorts[:5]:
                rows.append(
                    f"  SHORT | {price_fmt(t.get('price'))} | "
                    f"{qty_fmt(t.get('volume'))} BTC | "
                    f"dist {pct(t.get('distance_pct'))} | "
                    f"{t.get('age_minutes', '?')} min"
                )
            trapped_section = "  Tipo  | Precio | Volumen | Distancia | Antigüedad\n" + "\n".join(rows)
        else:
            trapped_section = "  Sin traders atrapados significativos detectados."

        # ── Sweeps recientes ──────────────────────────────────────────────
        sweeps = g.get("sweeps_recent", []) or []
        if sweeps:
            rows = []
            for s in sweeps[:5]:
                ts_str = s.get("timestamp", "")
                if ts_str:
                    try:
                        ts_str = datetime.fromisoformat(str(ts_str)).strftime("%H:%M:%S")
                    except Exception:
                        pass
                rows.append(
                    f"  {s.get('side', '?')} | {qty_fmt(s.get('qty'))} BTC | "
                    f"rango {price_fmt(s.get('price_range'))} | "
                    f"{s.get('levels', '?')} niveles | {ts_str}"
                )
            sweeps_section = "  Lado | Qty | Rango precio | Niveles | Hora\n" + "\n".join(rows)
        else:
            sweeps_section = "  Sin sweeps recientes detectados."

        # ── Whales ────────────────────────────────────────────────────────
        whales = g.get("aggressive_recent_whales", []) or []
        if whales:
            rows = []
            for w in whales[:10]:
                ts_str = w.get("timestamp", "")
                if ts_str:
                    try:
                        ts_str = datetime.fromisoformat(str(ts_str)).strftime("%H:%M:%S")
                    except Exception:
                        pass
                rows.append(
                    f"  {w.get('side', '?')} | "
                    f"{price_fmt(w.get('price'))} | "
                    f"{qty_fmt(w.get('qty'))} BTC | {ts_str}"
                )
            whale_section = "  Lado | Precio | Qty | Hora\n" + "\n".join(rows)
        else:
            whale_section = "  Sin órdenes whale recientes."

        # ── User context ──────────────────────────────────────────────────
        user_ctx_section = ""
        if user_context and user_context.strip():
            user_ctx_section = f"\n## CONTEXTO ADICIONAL DEL TRADER\n{user_context.strip()}\n"

        # ── Gaps list ─────────────────────────────────────────────────────
        gaps_list = ", ".join(gaps[:20]) if gaps else "ninguno"

        # ── Construir prompt ──────────────────────────────────────────────
        prompt = f"""# Análisis BTCUSDT — {collected_at}
Sistema activo: {uptime:.1f} horas | Gaps de datos: {gaps_count}
{uptime_warning}
## PRECIO Y CONTEXTO GENERAL
- Precio: {price_fmt(price_last)} | Mark Price: {price_fmt(price_mark)}
- Funding Rate: {v(funding, '.4f')}% | Próximo funding: {next_fmt}
- Sesgo de funding: {funding_bias}

## DOM — MUROS PASIVOS
Presión global DOM: {dom_pressure} (ratio bid/ask: {bar:.2f})
Soporte inmediato: {sup_price} ({sup_qty} BTC, -{sup_dist}%)
Resistencia inmediata: {res_price} ({res_qty} BTC, +{res_dist}%)
Muros BID relevantes: {bid_walls_fmt}
Muros ASK relevantes: {ask_walls_fmt}
Análisis por zona DOM: Inferior {zone_low:.2f} | Media {zone_mid:.2f} | Superior {zone_high:.2f}

## TIMEFRAME 1H — OPERATIVO
VWAP 1H: {price_fmt(g.get('vwap_1h'))} | Precio vs VWAP: {vwap_dev('vwap_1h')}
Delta 1H actual: {qty_fmt(g.get('delta_1h'))} BTC ({v(g.get('delta_direction_1h'))})
Delta 1H cerrado: {qty_fmt(g.get('delta_1h_closed'))} BTC
Volumen compras 1H: {qty_fmt(g.get('delta_buy_vol_1h'))} BTC | Ventas 1H: {qty_fmt(g.get('delta_sell_vol_1h'))} BTC
CVD 1H: {qty_fmt(g.get('cvd_1h'))} | Dirección: {v(g.get('cvd_direction_1h'))}
CVD 1H Divergencia: {v(g.get('cvd_divergence_1h'))} (fuerza: {v(g.get('cvd_divergence_strength_1h'), '.2f')}, barras: {v(g.get('cvd_divergence_bars_1h'))})
Absorción 1H: {bool_str(g.get('absorption_detected_1h'))} | Tipo: {v(g.get('absorption_type_1h'))} | Fuerza: {v(g.get('absorption_strength_1h'), '.2f')}x | Señal: {v(g.get('absorption_signal_1h'))}
Imbalance 1H: Buy stacked: {bool_str(g.get('imbalance_stacked_buy_1h'))} | Sell stacked: {bool_str(g.get('imbalance_stacked_sell_1h'))}
Footprint 1H: VPOC {price_fmt(g.get('footprint_vpoc_1h'))} | VAH {price_fmt(g.get('footprint_vah_1h'))} | VAL {price_fmt(g.get('footprint_val_1h'))}
Liquidaciones 1H: Longs {qty_fmt(g.get('liq_long_vol_1h'))} BTC | Shorts {qty_fmt(g.get('liq_short_vol_1h'))} BTC | Dominante: {v(g.get('liq_dominant_1h'))}

## TIMEFRAME 4H — TÁCTICO
VWAP 4H: {price_fmt(g.get('vwap_4h'))} | Precio vs VWAP: {vwap_dev('vwap_4h')}
Delta 4H actual: {qty_fmt(g.get('delta_4h'))} BTC ({v(g.get('delta_direction_4h'))})
Delta 4H acumulado 24 barras: {qty_fmt(g.get('delta_accum_24bars_4h'))} BTC (usando {v(g.get('delta_accum_24bars_4h_n'))} barras)
CVD 4H: {qty_fmt(g.get('cvd_4h'))} | Dirección: {v(g.get('cvd_direction_4h'))}
CVD 4H Divergencia: {v(g.get('cvd_divergence_4h'))} (fuerza: {v(g.get('cvd_divergence_strength_4h'), '.2f')}, barras: {v(g.get('cvd_divergence_bars_4h'))})
Absorción 4H: {bool_str(g.get('absorption_detected_4h'))} | Tipo: {v(g.get('absorption_type_4h'))} | Señal: {v(g.get('absorption_signal_4h'))}
OI Squeeze 4H: {bool_str(g.get('oi_squeeze_4h'))} ({v(g.get('oi_squeeze_bars_4h'))} barras) | Alineación triple: {v(g.get('oi_alignment_4h'))}
Liquidaciones 4H: Longs {qty_fmt(g.get('liq_long_vol_4h'))} BTC | Shorts {qty_fmt(g.get('liq_short_vol_4h'))} BTC | Cascada: {bool_str(g.get('liq_cascade_4h'))}
Footprint 4H: VPOC {price_fmt(g.get('footprint_vpoc_4h'))} | VAH {price_fmt(g.get('footprint_vah_4h'))} | VAL {price_fmt(g.get('footprint_val_4h'))}

## TIMEFRAME DIARIO — MACRO
VWAP 1D: {price_fmt(g.get('vwap_1d'))} | Precio vs VWAP: {vwap_dev('vwap_1d')}
Delta 1D: {qty_fmt(g.get('delta_1D'))} BTC ({v(g.get('delta_direction_1D'))})
Delta 1D acumulado 24 barras: {qty_fmt(g.get('delta_accum_24bars_1D'))} BTC (usando {v(g.get('delta_accum_24bars_1D_n'))} barras)
CVD diario: {qty_fmt(g.get('cvd_1D'))} | Dirección: {v(g.get('cvd_direction_1D'))} | Divergencia: {v(g.get('cvd_divergence_1D'))}
OI actual: {qty_fmt(g.get('oi_current'))} BTC | Cambio 1H: {pct(g.get('oi_change_1h_pct'))} | 4H: {pct(g.get('oi_change_4h_pct'))} | 24H: {pct(g.get('oi_change_day_pct'))}
Tendencia OI: 1H {v(g.get('oi_trend_1h'))} | 4H {v(g.get('oi_trend_4h'))} | Percentil 24H: {pct(g.get('oi_percentile_24h'))} | Percentil 7D: {pct(g.get('oi_percentile_week'))}
Net Positions (Whales): Ratio L/S {v(g.get('net_ls_ratio'))} | Tendencia 4H: {v(g.get('net_trend_4h'))} | Percentil 7D: {pct(g.get('net_percentile_7d'))} | Divergencia: {v(g.get('net_divergence', {{}}).get('signal'))}
Alineación triple 1D: {v(g.get('oi_alignment_1D'))}

## TRADERS ATRAPADOS
{trapped_section}

## SWEEPS RECIENTES (últimos 5)
{sweeps_section}

## ÓRDENES AGRESIVAS RECIENTES (whales ≥ 0.1 BTC)
{whale_section}

## CONTEXTO DE DATOS
Uptime del sistema: {uptime:.1f} horas
Confianza estimada: {confidence}
Datos no disponibles aún: {gaps_list}
{user_ctx_section}"""

        return prompt
