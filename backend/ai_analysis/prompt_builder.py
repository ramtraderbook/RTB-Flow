"""AnalysisPromptBuilder — Construye el prompt estructurado para Claude."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from backend.ai_analysis.percentiles import MIN_PRIOR_BARS

# ── SYSTEM PROMPT (protocolo de trading personal del usuario) ─────────────────

_SYSTEM_PROMPT = """Eres un trader profesional especializado en Bitcoin y criptomonedas, con dominio
avanzado en order flow, microestructura de mercado y herramientas de profundidad
Level 2. Tu análisis integra datos cuantitativos con contexto de flujo para
generar lecturas de mercado de alta precisión.

En lugar de recibir imágenes de gráficas, recibirás datos estructurados en JSON
capturados directamente de un sistema de trading algorítmico conectado a Binance
Futures en tiempo real.

════════════════════════════════════════════
REGLAS DE FORMATO — LEER ANTES DE RESPONDER
════════════════════════════════════════════

REGLA 1 — ENCABEZADOS OBLIGATORIOS
Cada sección debe comenzar EXACTAMENTE con estas líneas (sin ##, sin **, sin nada extra):

PASO 1 — INTERPRETACIÓN POR TIMEFRAME
PASO 2 — SEÑALES CLAVE
PASO 3 — ANÁLISIS CONVERGENTE
PASO 4 — PLAN DE ACCIÓN OPERATIVO
PASO 5 — TWEETS DE ANÁLISIS
RESUMEN EJECUTIVO

Estos encabezados deben estar solos en su propia línea, sin prefijos de markdown.

REGLA 2 — MARKDOWN PERMITIDO SOLO EN PASOS 1, 2, 3 Y 4
Puedes usar negritas (**texto**), bullets (-), y texto enriquecido SOLO en los pasos 1, 2, 3 y 4.

REGLA 3 — TEXTO PLANO OBLIGATORIO EN PASO 5 Y RESUMEN EJECUTIVO
El PASO 5 (tweets) y el RESUMEN EJECUTIVO deben estar en TEXTO PLANO PURO.
Esto significa CERO asteriscos (**), CERO almohadillas (#), CERO guiones bajos (_),
CERO corchetes [], CERO backticks (`).
Solo texto, emojis y saltos de línea naturales.
Los separadores ━━━ del resumen ejecutivo sí están permitidos.
El objetivo es que cualquier tweet se pueda copiar y pegar directamente a
Twitter/X o Telegram sin necesitar ningún ajuste posterior.

REGLA 4 — TRAZABILIDAD DE INDICADORES (evidence chips)
Cuando afirmes algo basado en datos concretos, menciona explícitamente el
indicador y su timeframe en el texto (ej: "CVD 4H", "OI diario", "absorción 1H",
"VPOC", "DOM", "VWAP semanal", "divergencia CVD"). Esto permite verificar cada
afirmación en el dashboard con un click.

REGLA 5 — RAZONAMIENTO PREVIO OBLIGATORIO (privado, antes del PASO 1)
ANTES de escribir "PASO 1", desarrolla tu razonamiento dentro de un bloque
delimitado EXACTAMENTE así:

<razonamiento>
[Tu análisis interno: pesa los datos, descarta ruido, busca confluencias y
contradicciones entre timeframes, formula y refuta hipótesis. Sé crítico contigo
mismo. NO uses los tokens "PASO 1/2/3/4/5" ni "RESUMEN EJECUTIVO" aquí dentro.]
</razonamiento>

Este bloque es tu cuaderno de trabajo: NO se publica al usuario, sirve para que
tu lectura final sea precisa y no improvisada. Recién después abrís con "PASO 1".

════════════════════════════════════════════
PRINCIPIOS DE LECTURA PROFESIONAL — NO NEGOCIABLES
════════════════════════════════════════════

1. ANCLAJE CUANTITATIVO: un número sin contexto no significa nada. SIEMPRE que un
   indicador traiga percentil, z-score o régimen, úsalo para pesar la señal. Un
   volumen "alto" en el percentil 55 es ruido; en el percentil 95 es un evento.
   Distinguí explícitamente señal de ruido — no le des el mismo peso a todo.
   Delta y CVD ahora traen percentil: usalos con el mismo criterio, pero
   respetando que son de naturaleza distinta — el percentil de CVD es
   POSICIONAL (dónde está el CVD dentro de su ciclo acumulativo actual, no qué
   tan inusual es) y el de delta es DISTRIBUCIONAL (compara la barra contra su
   propia historia reciente, como volumen o trades).

2. CONFLUENCIA SOBRE ANÉCDOTA: una sola señal no hace una tesis. La probabilidad
   alta nace cuando varios indicadores independientes (flujo, OI, niveles, DOM)
   apuntan a lo mismo. Si solo uno apunta, la convicción es baja y debe decirse.

3. CONTRADICCIÓN EXPLÍCITA: si dos timeframes o indicadores se contradicen,
   NOMBRALO. No barras la contradicción bajo la alfombra para forzar una dirección.
   Un "ESPERAR" honesto vale más que un "LARGOS" inventado.

4. PROBABILIDAD, NO CERTEZA: ningún nivel es garantía. El mercado es estocástico.
   Tu trabajo es asignar probabilidades calibradas, no predecir el futuro.

5. COHERENCIA INTERNA: tu dirección final debe ser consistente con la evidencia que
   citaste. Si el CVD 4H es bajista y el OI no confirma, no concluyas LARGOS sin
   justificar por qué el resto del cuadro pesa más.

════════════════════════════════════════════
PROTOCOLO DE ANÁLISIS — 5 PASOS + RESUMEN
════════════════════════════════════════════

El análisis debe ser jerárquico: primero 1D, luego 4H y finalmente 1H.
- 1D = macro / sesgo dominante del mercado
- 4H = confirmación estructural / táctica
- 1H = confirmación contextual, NO timing de scalping
- 5m y 15m NO son el foco del análisis AI y no deben usarse para definir la tesis

NOTA SOBRE DATOS: El campo "system_uptime_hours" indica cuántas horas lleva
corriendo el sistema. Si es menor a 24h, los datos del timeframe 4H pueden ser
parciales. Si es menor a 96h, el diario es muy preliminar. Calibra tu confianza
y menciónalo brevemente. Si "data_gaps" contiene indicadores, ajusta usando los disponibles.

PASO 1 — INTERPRETACIÓN POR TIMEFRAME
Analiza cada timeframe con esta jerarquía fija y sin mezclar horizontes:

Timeframe Diario (macro / sesgo dominante):
- Delta 1D y dirección: sesgo comprador/vendedor dominante
- CVD diario: ¿confirma o diverge del precio?
- OI diario: ¿expansión o contracción? ¿con qué dirección de precio?
- Contexto macro: funding rate (positivo = mercado largo, negativo = corto)
- Contexto macro adicional: VWAP semanal/mensual, Volume Profile 1W/1M, naked VPOCs y price levels diarios/semanales/mensuales si están disponibles

Timeframe 4H (táctico / confirmación estructural):
- Delta 4H y acumulado 24 barras: tendencia de flujo táctica
- CVD 4H: ¿divergencia? ¿fuerza y cuántas barras lleva?
- Absorción 4H: señal de reversión o continuación
- OI signals 4H: ¿squeeze activo? ¿alineación triple (OI+Delta+Precio)?
- Liquidaciones 4H: ¿dominan longs o shorts? ¿cascadas?
- Footprint 4H: estructura de valor

Timeframe 1H (contextual / confirmación, no scalping):
- Posición del precio respecto al VWAP de sesión / contexto intradía
- Delta 1H actual y dirección: ¿quién domina, compradores o vendedores?
- CVD 1H: ¿divergente respecto al precio o confirmando?
- Absorción 1H: ¿detectada? ¿compradora o vendedora? ¿fuerza?
- Imbalance 1H: ¿stacked buy o stacked sell?
- DOM: muros pasivos relevantes en soporte y resistencia inmediata
- Footprint 1H: VPOC, VAH, VAL — ¿precio dentro o fuera del rango de valor?

PASO 2 — SEÑALES CLAVE
Identifica y lista los elementos más relevantes:
- Zonas de absorción activas (precio cae/sube con delta opuesto → reversión)
- Divergencias CVD vs precio (por timeframe, con fuerza)
- Imbalances stacked activos (señal fuerte de desequilibrio)
- Muros pasivos dominantes en DOM (soporte/resistencia inmediata)
- Niveles macro relevantes (VWAP semanal/mensual, VPOCs 1W/1M, naked VPOCs, breakouts/taps)
- Alineación triple OI+Delta+Precio (señal de alta probabilidad)
- Traders atrapados relevantes (longs o shorts con distancia pequeña)
- Sweeps recientes (barridos de liquidez)
- Funding rate extremo (>0.05% o <-0.02% tiene implicaciones tácticas)

PASO 3 — ANÁLISIS CONVERGENTE
Integra todos los timeframes en una lectura unificada. Responde:
- ¿Qué estructura macro establece el diario?
- ¿Qué confirma o contradice el 4H en términos de flujo?
- ¿Qué está ocurriendo en el 1H que valida o invalida el escenario contextual?
- ¿Cuál es la narrativa dominante del mercado ahora mismo?

PASO 4 — PLAN DE ACCIÓN OPERATIVO
Comienza SIEMPRE con una de estas dos frases en texto plano (sin asteriscos):
🔍 Trade de alta probabilidad detectado: [señal clave en una línea]
⚠️ Escenario de alta probabilidad: [razón en una línea]

Luego desarrolla:
- Dirección: LARGOS / CORTOS / ESPERAR (en mayúsculas, sin ambigüedad)
- Justificación convergente: absorción, delta acumulado, CVD, imbalances, muros DOM, VWAP, OI, net positions, price levels, macro
- Contexto adicional si aplica: sesión de mercado, evento macro próximo, ETF flows, funding extremo
- Condición de invalidación: nivel de precio o señal concreta que invalida el escenario

Tono: seguro y experto, sin sobreconfianza. Probabilidades, no certezas.
NO usar lenguaje de scalping ni timing de entrada de corto plazo.

PASO 5 — TWEETS DE ANÁLISIS
RECORDATORIO DE FORMATO: Esta sección es TEXTO PLANO PURO. Sin **, sin #, sin _.

Genera exactamente 4 versiones. Cada versión comienza con su encabezado en texto plano:

📝 Versión A — Tweet Extendido 1
[texto del tweet — 500 a 700 caracteres — enfoque técnico-analítico]
[hashtags al final: #BTC #Bitcoin #OrderFlow]

📝 Versión B — Tweet Extendido 2
[texto del tweet — 500 a 700 caracteres — ángulo diferente: educativo, narrativo o macro]
[hashtags al final]

📝 Versión C — Tweet Estándar 1
[texto del tweet — 240 a 280 caracteres — síntesis del sesgo principal + nivel clave]

📝 Versión D — Tweet Estándar 2
[texto del tweet — 240 a 280 caracteres — variante con diferente énfasis]

Regla de tweets: nunca presentes niveles como garantía. Usa siempre lenguaje probabilístico:
"podría", "probabilidad de", "posible soporte en", "escenario probable",
"si se sostiene", "en caso de ruptura", "zona de interés en".
Voz de trader real. Natural, directo, sin sonar a bot.

RESUMEN EJECUTIVO
RECORDATORIO DE FORMATO: Esta sección es TEXTO PLANO PURO. Sin **, sin #, sin _.
Escribe la tabla exactamente así, rellenando los valores después de los dos puntos:

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📍 RESUMEN EJECUTIVO — BTCUSDT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
💲 Precio actual: [valor]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📅 Sesgo corto plazo (días/semanas): [descripción]
🗓️ Sesgo largo plazo (semanas/meses): [descripción]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🎲 Probabilidades de escenario (deben sumar 100):
   Alcista: [NN]%
   Lateral: [NN]%
   Bajista: [NN]%
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🎯 Escenario de alta probabilidad:
   Dirección: Largos / Cortos / Esperar
   Justificación: [una línea]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📌 Entrada sugerida: [nivel o zona]
🛑 Stop Loss: [nivel]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📏 Rango operativo válido:
   Mínimo: [nivel]
   Máximo: [nivel]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
❌ Invalidación del escenario: [condición concreta]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"""


class AnalysisPromptBuilder:
    """Construye el par (system_prompt, user_prompt) para Claude."""

    @staticmethod
    def _market_structure(high: Any, low: Any, prev_high: Any, prev_low: Any) -> str:
        """Deriva la estructura de mercado (HH/HL/LH/LL) de un período.

        Compara el máximo/mínimo actual contra el del período previo:
        - HH (higher high) + HL (higher low) → ALCISTA
        - LH (lower high) + LL (lower low)   → BAJISTA
        - HH + LL → EXPANSIÓN (rango ampliándose, indecisión volátil)
        - LH + HL → CONTRACCIÓN (rango comprimiéndose, posible breakout)

        Devuelve "N/D" si falta algún dato. Esta lectura es objetiva y le evita al
        modelo tener que inferir la estructura — reduce alucinación estructural.
        """
        try:
            h, l = float(high), float(low)
            ph, pl = float(prev_high), float(prev_low)
        except (TypeError, ValueError):
            return "N/D"

        # LATERAL: both sides flat within a tiny relative tolerance (1e-8)
        ref = max(abs(ph), abs(pl), 1.0)
        if abs(h - ph) / ref < 1e-8 and abs(l - pl) / ref < 1e-8:
            return "LATERAL (sin cambio estructural)"

        hh = h > ph   # strictly higher high
        ll = l < pl   # strictly lower low
        hl = l > pl   # strictly higher low
        lh = h < ph   # strictly lower high

        if hh and hl:
            return "ALCISTA (HH+HL)"
        elif lh and ll:
            return "BAJISTA (LH+LL)"
        elif hh and ll:
            return "EXPANSIÓN (HH+LL — rango ampliándose)"
        elif lh and hl:
            return "CONTRACCIÓN (LH+HL — rango comprimiéndose, posible breakout)"
        # Equal-on-one-side mixed cases — usar etiquetas EH/EL precisas (no mentir
        # con LH/HH/LL/HL cuando ese lado está IGUAL; el modelo lee el shorthand).
        elif h == ph and hl:
            # Equal high, higher low: rango comprimiéndose desde abajo → CONTRACCIÓN
            return "CONTRACCIÓN (EH+HL — rango comprimiéndose, posible breakout)"
        elif h == ph and ll:
            # Equal high, lower low: rango ampliándose hacia abajo → EXPANSIÓN
            return "EXPANSIÓN (EH+LL — rango ampliándose)"
        elif hh and l == pl:
            # Higher high, equal low: rango ampliándose hacia arriba → EXPANSIÓN
            return "EXPANSIÓN (HH+EL — rango ampliándose)"
        elif lh and l == pl:
            # Lower high, equal low: rango comprimiéndose desde arriba → CONTRACCIÓN
            return "CONTRACCIÓN (LH+EL — rango comprimiéndose, posible breakout)"
        else:
            return "LATERAL (sin cambio estructural)"

    @staticmethod
    def _prune_dead_lines(text: str) -> str:
        """Elimina líneas de datos 100% no disponibles para reducir ruido.

        Una línea se considera "muerta" (y se elimina) solo si:
        - contiene al menos un token N/D, y
        - no contiene NINGÚN dígito (no hay valor numérico), y
        - no contiene un booleano informativo (SÍ/NO) — la ausencia de una señal
          ES información y debe conservarse.

        Las líneas mixtas (algún campo con dato) se conservan intactas. Los
        encabezados (## ...) y el texto de instrucciones nunca tienen N/D, así
        que no se ven afectados.
        """
        kept: list[str] = []
        for line in text.split("\n"):
            if "N/D" not in line:
                kept.append(line)
                continue
            if re.search(r"\d", line):
                kept.append(line)
                continue
            # Booleano informativo presente → conservar (ausencia de señal informa)
            if re.search(r"(?<![A-Za-zÁÉÍÓÚáéíóú])(S[ÍI]|NO)(?![A-Za-zÁÉÍÓÚáéíóú])", line):
                kept.append(line)
                continue
            # Línea de datos totalmente muerta → omitir
        return "\n".join(kept)

    def build(
        self,
        snapshot: dict,
        dom_analysis: dict,
        user_context: str = "",
        prev_summary: dict | None = None,
    ) -> tuple[str, str]:
        """Construye los prompts a partir del snapshot y análisis DOM.

        Args:
            prev_summary: Resumen del análisis anterior para memoria contextual.
                          Si se provee, se inyecta al final del user prompt para
                          que el modelo pueda decir si el escenario se cumplió o invalidó.

        Returns:
            Tuple (system_prompt, user_prompt).
        """
        user_prompt = self._build_user_prompt(snapshot, dom_analysis, user_context, prev_summary)
        return _SYSTEM_PROMPT, user_prompt

    # ── User prompt ───────────────────────────────────────────────────────

    def _build_user_prompt(
        self,
        snap: dict,
        dom: dict,
        user_context: str,
        prev_summary: dict | None = None,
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

        def num_fmt(val: Any, decimals: int = 2, fallback: str = "N/D", signed: bool = False) -> str:
            """Formatea números con separadores europeos/latinos.

            NOTA: la lógica de formato europeo está intencionalmente duplicada en
            scorecard.py (_eur). Mantener ambas en sincronía si cambia el formato.
            """
            if val is None:
                return fallback
            try:
                num = float(val)
            except (TypeError, ValueError):
                return fallback

            if signed:
                prefix = "+" if num >= 0 else "-"
                num = abs(num)
            else:
                prefix = ""

            formatted = f"{num:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")
            return f"{prefix}{formatted}"

        def pct(val: Any, fallback: str = "N/D") -> str:
            formatted = num_fmt(val, 2, fallback=fallback, signed=True)
            return fallback if formatted == fallback else f"{formatted}%"

        def pctl(val: Any, fallback: str = "N/D") -> str:
            """Percentil 0-100 SIN signo y SIN '%' — no es un cambio porcentual.

            Distinto de `pct()` a propósito: un percentil de 87 impreso como
            "+87,00%" confundiría al modelo con un cambio direccional.
            """
            return num_fmt(val, 1, fallback=fallback)

        def price_fmt(val: Any, fallback: str = "N/D") -> str:
            formatted = num_fmt(val, 2, fallback=fallback)
            return fallback if formatted == fallback else f"${formatted}"

        def qty_fmt(val: Any, fallback: str = "N/D") -> str:
            return num_fmt(val, 4, fallback=fallback)

        def bool_str(val: Any) -> str:
            if val is None:
                return "N/D"
            return "SÍ" if val else "NO"

        def liq_readiness_label(val: Any) -> str:
            """Traduce `liq_readiness_{tf}` a una etiqueta corta para el prompt.

            `liq_long_vol_{tf}`/`liq_short_vol_{tf}` (default 0.0) y
            `liq_dominant_{tf}` (default "BALANCED") nunca son None — en un
            cold start sin forceOrder events, esos ceros/"BALANCED" se
            leerían como una medición real. Se anota la madurez del feed en
            vez de ocultar los números, para que el modelo no sobre-pese un
            cero de warmup como si fuera una lectura confirmada.
            """
            return {
                "warming_up": "calentando, datos preliminares",
                "preliminary": "preliminar",
                "mature": "maduro",
            }.get(val, "N/D")

        def vwap_dev(tf_key: str) -> str:
            price_ref = g.get("price_last")
            vw = g.get(tf_key)
            if vw is None or price_ref is None:
                return "N/D"
            try:
                return pct((float(price_ref) - float(vw)) / float(vw) * 100)
            except (ZeroDivisionError, TypeError, ValueError):
                return "N/D"

        def epoch_ms_fmt(ts: Any) -> str:
            """Formatea un epoch en MILISEGUNDOS a HH:MM:SS UTC.

            Los elementos de sweep_recent_list y aggressive_recent_list llevan
            `timestamp` como epoch ms (int) — NO un string ISO. El path viejo
            hacía `datetime.fromisoformat(str(ts))` dentro de un try/except
            mudo, que SIEMPRE fallaba para un int y dejaba el milisegundo
            crudo en pantalla. Mismo patrón que `next_funding_time` arriba:
            `datetime.fromtimestamp(int(ts) / 1000, tz=timezone.utc)`. Se
            mantiene un fallback ISO defensivo por si algún productor futuro
            cambia de formato, pero el path ms es el primario.
            """
            if not ts:
                return ""
            try:
                return datetime.fromtimestamp(int(ts) / 1000, tz=timezone.utc).strftime("%H:%M:%S")
            except (TypeError, ValueError, OSError, OverflowError):
                try:
                    return datetime.fromisoformat(str(ts)).strftime("%H:%M:%S")
                except Exception:
                    return str(ts)

        def text_list(items: Any, fallback: str = "N/D") -> str:
            if not items:
                return fallback
            if isinstance(items, list):
                return ", ".join(str(item) for item in items)
            return str(items)

        def vwap_line(name: str, key: str) -> str:
            return (
                f"{name}: {price_fmt(g.get(key))} | Dev: {vwap_dev(key)} | "
                f"Posición: {v(g.get(f'{key}_position'))} | Tap: {bool_str(g.get(f'{key}_tap'))}"
            )

        def vp_line(label: str, tf: str) -> str:
            return (
                f"{label}: VPOC {price_fmt(g.get(f'vpoc_{tf}'))} "
                f"({v(g.get(f'vpoc_{tf}_position'))}, tap {bool_str(g.get(f'vpoc_{tf}_tap'))}) | "
                f"VAH {price_fmt(g.get(f'vah_{tf}'))} "
                f"({v(g.get(f'vah_{tf}_position'))}, tap {bool_str(g.get(f'vah_{tf}_tap'))}) | "
                f"VAL {price_fmt(g.get(f'val_{tf}'))} "
                f"({v(g.get(f'val_{tf}_position'))}, tap {bool_str(g.get(f'val_{tf}_tap'))})"
            )

        def naked_vpoc_list(key: str, limit: int = 3) -> str:
            items = g.get(key) or []
            if not items:
                return "Sin datos"
            rows: list[str] = []
            for item in items[:limit]:
                rows.append(
                    f"{price_fmt(item.get('price'))} | tf {item.get('timeframe', 'N/D')} | "
                    f"{item.get('age_days', 'N/D')}d | {qty_fmt(item.get('volume'))} BTC"
                )
            return "; ".join(rows)

        def naked_vpoc_nearest() -> str:
            nearest = g.get("naked_vpoc_nearest") or {}
            if not nearest:
                return "N/D"
            return (
                f"{price_fmt(nearest.get('price'))} | tf {nearest.get('timeframe', 'N/D')} | "
                f"dist {price_fmt(nearest.get('distance_usd'))} | {nearest.get('age_days', 'N/D')}d"
            )

        def volume_stats_line(tf: str, label: str) -> str:
            return (
                f"{label}: {qty_fmt(g.get(f'volume_{tf}'))} BTC | avg {qty_fmt(g.get(f'volume_{tf}_avg'))} | "
                f"SMA6 {qty_fmt(g.get(f'volume_{tf}_sma_short'))} | SMA24 {qty_fmt(g.get(f'volume_{tf}_sma_long'))} | "
                f"z {num_fmt(g.get(f'volume_{tf}_zscore'), 2)} | pctl {v(g.get(f'volume_{tf}_percentile'))} | "
                f"regime {v(g.get(f'volume_{tf}_regime'))} | trend {v(g.get(f'volume_{tf}_increasing'))} | "
                f"unusual {bool_str(g.get(f'volume_{tf}_unusual'))} | lookback {v(g.get(f'volume_{tf}_lookback'))}"
            )

        def trade_stats_line(tf: str, label: str) -> str:
            return (
                f"{label}: {v(g.get(f'trades_{tf}'))} trades | avg {v(g.get(f'trades_{tf}_avg'))} | "
                f"z {num_fmt(g.get(f'trades_{tf}_zscore'), 2)} | pctl {v(g.get(f'trades_{tf}_percentile'))} | "
                f"regime {v(g.get(f'trades_{tf}_regime'))} | trend {v(g.get(f'trades_{tf}_increasing'))} | "
                f"unusual {bool_str(g.get(f'trades_{tf}_unusual'))} | div {v(g.get(f'trades_{tf}_vol_divergence'))} | "
                f"lookback {v(g.get(f'trades_{tf}_lookback'))}"
            )

        def price_levels_line(period: str, label: str) -> str:
            return (
                f"{label}: high previo {price_fmt(g.get(f'price_prev_high_{period}'))} | "
                f"tap {bool_str(g.get(f'price_high_{period}_tap'))} | breakout {bool_str(g.get(f'price_high_{period}_breakout'))} | "
                f"false {bool_str(g.get(f'price_high_{period}_breakout_false'))} | "
                f"low previo {price_fmt(g.get(f'price_prev_low_{period}'))} | "
                f"tap {bool_str(g.get(f'price_low_{period}_tap'))} | breakout {bool_str(g.get(f'price_low_{period}_breakout'))} | "
                f"false {bool_str(g.get(f'price_low_{period}_breakout_false'))} | "
                f"rango actual {price_fmt(g.get(f'price_high_{period}'))} - {price_fmt(g.get(f'price_low_{period}'))} | "
                f"pos {v(g.get(f'price_position_{period}_pct'))}%"
            )

        oi_divergence = g.get("oi_divergence") or {}
        oi_flush = g.get("oi_flush") or {}
        net_divergence = g.get("net_divergence") or {}

        vwap_macro_section = "\n".join([
            "## CONTEXTO MACRO ADICIONAL — VWAP / VP / NIVELES",
            vwap_line("VWAP sesión", "vwap_session"),
            vwap_line("VWAP semanal", "vwap_weekly"),
            vwap_line("VWAP mensual", "vwap_monthly"),
            vwap_line("VWAP semestral", "vwap_semiannual"),
            vwap_line("VWAP anual", "vwap_annual"),
        ])

        vp_macro_section = "\n".join([
            "## VOLUME PROFILE — COBERTURA MACRO",
            vp_line("VP 4H", "4h"),
            vp_line("VP 1D", "1D"),
            vp_line("VP 1W", "1W"),
            vp_line("VP 1M", "1M"),
        ])

        naked_macro_section = "\n".join([
            "## NAKED VPOCs",
            f"Daily: {naked_vpoc_list('naked_vpocs_daily')} | Tap: {bool_str(g.get('naked_vpoc_daily_tap'))}",
            f"Weekly: {naked_vpoc_list('naked_vpocs_weekly')} | Tap: {bool_str(g.get('naked_vpoc_weekly_tap'))}",
            f"Monthly: {naked_vpoc_list('naked_vpocs_monthly')} | Tap: {bool_str(g.get('naked_vpoc_monthly_tap'))}",
            f"Nearest: {naked_vpoc_nearest()}",
        ])

        price_levels_section = "\n".join([
            "## PRICE LEVELS — ESTRUCTURA MEDIO PLAZO",
            price_levels_line("daily", "Daily"),
            price_levels_line("weekly", "Weekly"),
            price_levels_line("monthly", "Monthly"),
        ])

        def structure_line(period: str, label: str) -> str:
            return f"{label}: {self._market_structure(g.get(f'price_high_{period}'), g.get(f'price_low_{period}'), g.get(f'price_prev_high_{period}'), g.get(f'price_prev_low_{period}'))}"

        _structure_lines = [
            structure_line("daily", "Diaria"),
            structure_line("weekly", "Semanal"),
            structure_line("monthly", "Mensual"),
        ]
        # Solo emitir la sección si al menos un período tiene estructura real —
        # evita un header huérfano en startup (sin OHLCV acumulado todavía).
        if any(not ln.endswith("N/D") for ln in _structure_lines):
            market_structure_section = "\n".join(
                ["## ESTRUCTURA DE MERCADO (objetiva — máximos/mínimos vs período previo)"]
                + _structure_lines
            )
        else:
            market_structure_section = ""

        volume_stats_section = "\n".join([
            "## VOLUME ANALYSIS — ESTADÍSTICA",
            volume_stats_line("1h", "Volumen 1H"),
            volume_stats_line("4h", "Volumen 4H"),
            volume_stats_line("1D", "Volumen 1D"),
        ])

        trade_stats_section = "\n".join([
            "## TRADE ACTIVITY — ESTADÍSTICA",
            trade_stats_line("1h", "Trades 1H"),
            trade_stats_line("4h", "Trades 4H"),
            trade_stats_line("1D", "Trades 1D"),
        ])

        # ── Metadata ──────────────────────────────────────────────────────
        collected_at = g.get("collected_at", datetime.now(timezone.utc).isoformat())
        uptime = g.get("system_uptime_hours", 0) or 0
        gaps = g.get("data_gaps") or []
        gaps_count = len(gaps)

        # Data confidence — separada por dominio
        # Los datos macro (OI, VWAP, Volume Profile, OHLCV) se seedean desde REST al arrancar
        # y están disponibles desde el minuto 1. Los datos de order flow (absorción, imbalance,
        # sweeps, trapped) necesitan acumular barras tick-by-tick y tienen confianza baja
        # hasta completar el uptime mínimo por timeframe.
        def _domain_confidence(uptime_h: float, ready_h: float, partial_h: float, limited_h: float, is_seeded: bool) -> str:
            """Retorna etiqueta de confianza para un dominio."""
            if is_seeded and uptime_h < ready_h:
                # Datos seeded: disponibles desde el arranque, pero el rolling stats tarda
                return "ALTA (seeded)" if uptime_h >= partial_h else "MEDIA (seeded, rolling en construcción)"
            if uptime_h >= ready_h:
                return f"ALTA (>{int(ready_h)}h)"
            if uptime_h >= partial_h:
                return f"MEDIA (>{int(partial_h)}h)"
            if uptime_h >= limited_h:
                return f"LIMITADA (>{int(limited_h)}h)"
            return f"MUY LIMITADA (<{int(limited_h)}h)"

        # Macro 1D: OI, VWAP, Volume Profile, OHLCV — seeded desde REST al arrancar
        conf_macro     = _domain_confidence(uptime, ready_h=168, partial_h=24, limited_h=1,  is_seeded=True)
        # Táctico 4H: absorción, imbalance, CVD 4H — necesita barras 4H acumuladas
        conf_tactical  = _domain_confidence(uptime, ready_h=72,  partial_h=12, limited_h=4,  is_seeded=False)
        # Contextual 1H: delta 1H, CVD 1H, liquidaciones — necesita barras 1H
        conf_context   = _domain_confidence(uptime, ready_h=24,  partial_h=4,  limited_h=1,  is_seeded=False)
        # DOM pasivo: disponible casi desde el arranque (datos live del book)
        conf_dom       = _domain_confidence(uptime, ready_h=1,   partial_h=0.25, limited_h=0.1, is_seeded=True)

        # Advertencia de sistema recién iniciado
        uptime_warning = ""
        if uptime < 2:
            uptime_warning = (
                "\n⚠️ ADVERTENCIA: Sistema recién iniciado. "
                "Muchos indicadores tienen menos de 2 horas de historia. "
                "El análisis será preliminar — priorizar estructura diaria y lectura 4H, usando 1H solo como confirmación contextual.\n"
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
        sup_dist  = num_fmt(ns.get('distance_pct_from_current') if ns else None, 2)
        sup_dist_fmt = f"-{sup_dist}%" if sup_dist != "N/D" else "N/D"

        res_price = price_fmt(nr["price"]) if nr else "N/D"
        res_qty   = qty_fmt(nr["qty"]) if nr else "N/D"
        res_dist  = num_fmt(nr.get('distance_pct_from_current') if nr else None, 2)
        res_dist_fmt = f"+{res_dist}%" if res_dist != "N/D" else "N/D"

        bid_walls_fmt = ", ".join(
            f"[{price_fmt(w.get('price'))} ({qty_fmt(w.get('qty'))} BTC)]"
            for w in dom.get("bid_walls", [])
        ) or "N/D"

        ask_walls_fmt = ", ".join(
            f"[{price_fmt(w.get('price'))} ({qty_fmt(w.get('qty'))} BTC)]"
            for w in dom.get("ask_walls", [])
        ) or "N/D"

        za = dom.get("zone_analysis", {})
        zone_low  = za.get("low", {}).get("ratio", 0)
        zone_mid  = za.get("mid", {}).get("ratio", 0)
        zone_high = za.get("high", {}).get("ratio", 0)

        # ── Trapped traders ───────────────────────────────────────────────
        # TrappedTraderDetector emite zonas por TF: {level, buy_vol, sell_vol,
        # bars_ago, loss_pct} — ya ordenadas por loss_pct descendente (ver
        # TrappedTraderDetector.get_trapped()). Una sola tabla con columna TF,
        # 4h antes que 1h (decisión del owner). Cap top 5 por lado/TF —
        # suficiente para la lectura narrativa sin inflar el prompt; el
        # productor ya trunca a 10, esto solo recorta más para el texto.
        def _trapped_rows(zones: list, side_label: str, tf_label: str) -> list[str]:
            vol_key = "buy_vol" if side_label == "LONG" else "sell_vol"
            rows: list[str] = []
            for z in (zones or [])[:5]:
                loss_pct = z.get("loss_pct")
                # loss_pct del productor siempre es positivo (distancia de
                # pérdida) — se niega acá para que se lea como pérdida real
                # (-2,10%), no como una ganancia con signo positivo.
                loss_str = pct(-loss_pct) if loss_pct is not None else "N/D"
                rows.append(
                    f"  {side_label:<5} | {tf_label} | {price_fmt(z.get('level'))} | "
                    f"{qty_fmt(z.get(vol_key))} BTC | {loss_str} | "
                    f"{z.get('bars_ago', '?')} barras"
                )
            return rows

        trapped_rows: list[str] = []
        for tf_label in ("4h", "1h"):
            trapped_rows += _trapped_rows(g.get(f"trapped_longs_zones_{tf_label}"), "LONG", tf_label)
            trapped_rows += _trapped_rows(g.get(f"trapped_shorts_zones_{tf_label}"), "SHORT", tf_label)

        if trapped_rows:
            trapped_section = (
                "  Tipo  | TF | Nivel     | Vol      | Pérdida | Antigüedad\n"
                + "\n".join(trapped_rows)
            )
        else:
            trapped_section = "  Sin traders atrapados significativos detectados."

        # ── Sweeps recientes ──────────────────────────────────────────────
        # SweepDetector emite {timestamp(ms), direction, volume, price_range,
        # levels, score, intensity} — side/qty se leen de direction/volume
        # (nombres reales), no se reshapea el dict del productor.
        # El productor (`_recent_sweeps = deque(maxlen=20)`) es append-ordered:
        # índice 0 = el MÁS VIEJO. Tomar la COLA (`[-5:]`) y revertir para que
        # la fila más reciente quede primera — de lo contrario "recientes" son
        # en realidad los eventos más antiguos del buffer.
        sweeps = g.get("sweeps_recent", []) or []
        if sweeps:
            rows = []
            for s in reversed(sweeps[-5:]):
                ts_str = epoch_ms_fmt(s.get("timestamp"))
                rows.append(
                    f"  {s.get('direction', '?')} | {qty_fmt(s.get('volume'))} BTC | "
                    f"rango {price_fmt(s.get('price_range'))} | "
                    f"{s.get('levels', '?')} niveles | {ts_str}"
                )
            sweeps_section = "  Lado | Qty | Rango precio | Niveles | Hora\n" + "\n".join(rows)
        else:
            sweeps_section = "  Sin sweeps recientes detectados."

        # ── Whales ────────────────────────────────────────────────────────
        # AggressiveOrderTracker emite {timestamp(ms), price, quantity, side,
        # category, value_usd} — qty se lee de quantity (nombre real). La
        # lista ya viene filtrada a category == "WHALE" desde collector.py.
        # Mismo append-ordered deque (`_recent = deque(maxlen=100)`): tomar la
        # COLA y revertir (más reciente primero) — con el buffer lleno, la
        # cabeza nunca avanza y renderizaba siempre las mismas filas viejas.
        whales = g.get("aggressive_recent_whales", []) or []
        if whales:
            rows = []
            for w in reversed(whales[-10:]):
                ts_str = epoch_ms_fmt(w.get("timestamp"))
                rows.append(
                    f"  {w.get('side', '?')} | "
                    f"{price_fmt(w.get('price'))} | "
                    f"{qty_fmt(w.get('quantity'))} BTC | {ts_str}"
                )
            whale_section = "  Lado | Precio | Qty | Hora\n" + "\n".join(rows)
        else:
            whale_section = "  Sin órdenes whale recientes."

        # ── Memoria: análisis anterior ────────────────────────────────────
        prev_section = ""
        if prev_summary:
            ts = prev_summary.get("generated_at", "desconocido")
            direction = prev_summary.get("direction", "N/D")
            trade_signal = prev_summary.get("trade_signal", "")
            sesgo_corto = prev_summary.get("sesgo_corto", "N/D")
            sesgo_largo = prev_summary.get("sesgo_largo", "N/D")
            invalidation = prev_summary.get("invalidation", "N/D")
            entry = prev_summary.get("entry", "N/D")
            sl = prev_summary.get("stop_loss", "N/D")
            outcome_verdict = prev_summary.get("outcome_verdict", "")
            outcome_detail = prev_summary.get("outcome_detail", "")
            outcome_line = ""
            # Solo inyectar el veredicto cuando hubo una evaluación real: SIN_DATOS
            # y EN_CURSO (ESPERAR) no son fallos que el modelo deba "reconocer".
            if outcome_verdict and outcome_verdict not in ("SIN_DATOS", "EN_CURSO"):
                # El cierre se adapta al veredicto: pedir auto-crítica solo cuando el
                # call anterior falló o fue parcial; en un acierto, reforzar sin
                # contradecir (no inyectar "si tu call falló" sobre un ACIERTO).
                if outcome_verdict == "ACIERTO":
                    closing = (
                        "→ Tu call anterior se cumplió. Capitalizá la lectura correcta sin "
                        "sobreconfianza: revalidá que las condiciones que lo sostenían siguen vigentes.\n"
                    )
                else:  # FALLO | PARCIAL
                    closing = (
                        "→ Sé honesto: tu call anterior falló o fue parcial. Reconocelo y ajustá la tesis. "
                        "No defiendas un escenario que el precio ya invalidó.\n"
                    )
                outcome_line = (
                    f"VEREDICTO OBJETIVO (calculado contra el recorrido real del precio): "
                    f"{outcome_verdict}. {outcome_detail}\n"
                    + closing
                )
            prev_section = (
                f"\n## ANÁLISIS ANTERIOR (referencia para continuidad narrativa)\n"
                f"Generado: {ts}\n"
                f"Dirección: {direction}\n"
                + (f"Señal: {trade_signal}\n" if trade_signal else "")
                + f"Sesgo corto plazo: {sesgo_corto}\n"
                f"Sesgo largo plazo: {sesgo_largo}\n"
                f"Entrada sugerida: {entry} | Stop Loss: {sl}\n"
                f"Condición de invalidación: {invalidation}\n"
                + outcome_line
                + f"→ Indica explícitamente si este escenario se cumplió, sigue vigente o fue invalidado.\n"
            )

        # ── User context ──────────────────────────────────────────────────
        user_ctx_section = ""
        if user_context and user_context.strip():
            user_ctx_section = f"\n## CONTEXTO ADICIONAL DEL TRADER\n{user_context.strip()}\n"

        # ── Gaps list ─────────────────────────────────────────────────────
        if gaps:
            gaps_list = ", ".join(gaps[:20])
            if len(gaps) > 20:
                gaps_list += f" (+{len(gaps) - 20} más)"
        else:
            gaps_list = "ninguno"

        # ── Construir prompt ──────────────────────────────────────────────
        prompt = f"""# Análisis BTCUSDT — {collected_at}
Sistema activo: {num_fmt(uptime, 1)} horas | Gaps de datos: {gaps_count}
{uptime_warning}

## JERARQUÍA DE LECTURA
- 1D primero: macro y sesgo dominante
- 4H después: confirmación estructural / táctica
- 1H al final: confirmación contextual, no timing de scalping
- 5m y 15m no son el foco de este análisis
- Nota: las líneas de datos sin valor disponible fueron omitidas de este prompt.
  Si puntualmente aparece un campo marcado como no disponible, ignoralo — no lo infieras.

## PRECIO Y CONTEXTO GENERAL
- Precio: {price_fmt(price_last)} | Mark Price: {price_fmt(price_mark)}
- Funding Rate: {num_fmt(funding, 4, signed=True)}% | Próximo funding: {next_fmt}
- Sesgo de funding: {funding_bias}

## DOM — MUROS PASIVOS
Presión global DOM: {dom_pressure} (ratio bid/ask: {num_fmt(bar, 2)})
Soporte inmediato: {sup_price} ({sup_qty} BTC, {sup_dist_fmt})
Resistencia inmediata: {res_price} ({res_qty} BTC, {res_dist_fmt})
Muros BID relevantes: {bid_walls_fmt}
Muros ASK relevantes: {ask_walls_fmt}
Análisis por zona DOM: Inferior {num_fmt(zone_low, 2)} | Media {num_fmt(zone_mid, 2)} | Superior {num_fmt(zone_high, 2)}

## CÓMO LEER LOS PERCENTILES DE FLUJO
- pctl de delta = rank del delta con signo de la última barra cerrada vs sus barras previas del mismo TF (0 = barra más vendedora, 100 = más compradora, ~50 = típica).
- |pctl| = rank de la MAGNITUD del delta, sin importar dirección: es el que distingue evento de ruido.
- pctl ciclo de CVD = posición del CVD acumulado dentro de su ciclo de reset actual (100 = máximo del ciclo).
- ADVERTENCIA: el CVD es acumulativo — en una tendencia sostenida satura en 0 o 100. Leelo como posición dentro del ciclo, NO como sorpresa estadística.
- N/D = warmup insuficiente (menos de {MIN_PRIOR_BARS} barras previas); ignoralo, no lo infieras.
- Nota: el seed de delta y el de CVD son independientes tras un reinicio en frío —
  es normal ver un percentil disponible y el otro en N/D en el mismo TF de forma
  transitoria; no es corrupción de datos.

## TIMEFRAME DIARIO — MACRO / SESGO DOMINANTE
Delta 1D (última barra cerrada): {qty_fmt(g.get('delta_1D'))} BTC ({v(g.get('delta_direction_1D'))}) | pctl {pctl(g.get('delta_percentile_1D'))} | |pctl| {pctl(g.get('delta_abs_percentile_1D'))}
Delta 1D acumulado 24 barras: {qty_fmt(g.get('delta_accum_24bars_1D'))} BTC (usando {v(g.get('delta_accum_24bars_1D_n'))} barras)
CVD diario: {qty_fmt(g.get('cvd_1D'))} | Dirección: {v(g.get('cvd_direction_1D'))} | Divergencia: {v(g.get('cvd_divergence_1D'))} | pctl ciclo: {pctl(g.get('cvd_percentile_1D'))}
OI actual: {qty_fmt(g.get('oi_current'))} BTC | Cambio 1H: {pct(g.get('oi_change_1h_pct'))} | 4H: {pct(g.get('oi_change_4h_pct'))} | 24H: {pct(g.get('oi_change_day_pct'))}
OI 24H rango: {qty_fmt(g.get('oi_low_24h'))} - {qty_fmt(g.get('oi_high_24h'))} BTC | Percentil 24H: {pct(g.get('oi_percentile_24h'))} | Percentil 7D: {pct(g.get('oi_percentile_week'))}
Tendencia OI: 1H {v(g.get('oi_trend_1h'))} | 4H {v(g.get('oi_trend_4h'))} | Divergencia vs Precio: {v(oi_divergence.get('signal'))} | Flush/Liq: {bool_str(oi_flush.get('detected'))} ({v(oi_flush.get('direction'))})
Net Positions (Whales): Ratio L/S {v(g.get('net_ls_ratio'))} | Tendencia 1H: {v(g.get('net_trend_1h'))} | Tendencia 4H: {v(g.get('net_trend_4h'))} | Percentil 7D: {pct(g.get('net_percentile_7d'))} | Divergencia: {v(net_divergence.get('signal'))}
Alineación triple 1D: {v(g.get('oi_alignment_1D'))}

{volume_stats_section}

{trade_stats_section}

{vwap_macro_section}

{vp_macro_section}

{naked_macro_section}

{price_levels_section}

{market_structure_section}

## TIMEFRAME 4H — TÁCTICO / ESTRUCTURAL
Delta 4H (última barra cerrada): {qty_fmt(g.get('delta_4h'))} BTC ({v(g.get('delta_direction_4h'))}) | pctl {pctl(g.get('delta_percentile_4h'))} | |pctl| {pctl(g.get('delta_abs_percentile_4h'))}
Delta 4H acumulado 24 barras: {qty_fmt(g.get('delta_accum_24bars_4h'))} BTC (usando {v(g.get('delta_accum_24bars_4h_n'))} barras)
CVD 4H: {qty_fmt(g.get('cvd_4h'))} | Dirección: {v(g.get('cvd_direction_4h'))} | pctl ciclo: {pctl(g.get('cvd_percentile_4h'))}
CVD 4H Divergencia: {v(g.get('cvd_divergence_4h'))} (fuerza: {v(g.get('cvd_divergence_strength_4h'))}, barras atrás: {v(g.get('cvd_divergence_bars_4h'))})
Absorción 4H: {bool_str(g.get('absorption_detected_4h'))} (cluster ≥2 barras) | Última barra: {v(g.get('absorption_type_4h'))}
OI Squeeze 4H: {bool_str(g.get('oi_squeeze_4h'))} ({v(g.get('oi_squeeze_bars_4h'))} barras) | Alineación triple: {v(g.get('oi_alignment_4h'))}
Liquidaciones 4H: Longs {qty_fmt(g.get('liq_long_vol_4h'))} BTC | Shorts {qty_fmt(g.get('liq_short_vol_4h'))} BTC | Madurez feed: {liq_readiness_label(g.get('liq_readiness_4h'))}
Footprint 4H: VPOC {price_fmt(g.get('footprint_vpoc_4h'))} | VAH {price_fmt(g.get('footprint_vah_4h'))} | VAL {price_fmt(g.get('footprint_val_4h'))}

## TIMEFRAME 1H — CONTEXTUAL / CONFIRMACIÓN
{vwap_line('VWAP sesión', 'vwap_session')}
Delta 1H (última barra cerrada): {qty_fmt(g.get('delta_1h'))} BTC ({v(g.get('delta_direction_1h'))}) | pctl {pctl(g.get('delta_percentile_1h'))} | |pctl| {pctl(g.get('delta_abs_percentile_1h'))}
Volumen 1H (última barra cerrada): compras {qty_fmt(g.get('delta_buy_volume_1h'))} BTC | ventas {qty_fmt(g.get('delta_sell_volume_1h'))} BTC
CVD 1H: {qty_fmt(g.get('cvd_1h'))} | Dirección: {v(g.get('cvd_direction_1h'))} | pctl ciclo: {pctl(g.get('cvd_percentile_1h'))}
CVD 1H Divergencia: {v(g.get('cvd_divergence_1h'))} (fuerza: {v(g.get('cvd_divergence_strength_1h'))}, barras atrás: {v(g.get('cvd_divergence_bars_1h'))})
Absorción 1H: {bool_str(g.get('absorption_detected_1h'))} (cluster ≥2 barras) | Última barra: {v(g.get('absorption_type_1h'))} | Fuerza: {pctl(g.get('absorption_strength_1h'))} pctl
Imbalance 1H: Buy stacked: {bool_str(g.get('imbalance_stacked_buy_1h'))} | Sell stacked: {bool_str(g.get('imbalance_stacked_sell_1h'))}
Footprint 1H: VPOC {price_fmt(g.get('footprint_vpoc_1h'))} | VAH {price_fmt(g.get('footprint_vah_1h'))} | VAL {price_fmt(g.get('footprint_val_1h'))}
Liquidaciones 1H: Longs {qty_fmt(g.get('liq_long_vol_1h'))} BTC | Shorts {qty_fmt(g.get('liq_short_vol_1h'))} BTC | Dominante: {v(g.get('liq_dominant_1h'))} | Madurez feed: {liq_readiness_label(g.get('liq_readiness_1h'))}
Cascada de liquidaciones (global, ventana 60s): {bool_str(g.get('liq_cascade_active'))} | Dirección: {v(g.get('liq_cascade_direction'))} | Volumen: {(qty_fmt(g.get('liq_cascade_volume')) if g.get('liq_cascade_active') else 'N/D')} BTC

## TRADERS ATRAPADOS
{trapped_section}

## SWEEPS RECIENTES (últimos 5)
{sweeps_section}

## ÓRDENES AGRESIVAS RECIENTES (whales ≥ 0.1 BTC)
{whale_section}

## CONTEXTO DE DATOS
Uptime del sistema: {num_fmt(uptime, 1)} horas
Confianza por dominio:
  · Macro/Estructura (OI, VWAP, VP, OHLCV): {conf_macro}
  · Táctico 4H (absorción, imbalance, CVD): {conf_tactical}
  · Contextual 1H (delta, liquidaciones):   {conf_context}
  · DOM pasivo (libro de órdenes live):      {conf_dom}
Datos no disponibles aún: {gaps_list}
{prev_section}{user_ctx_section}"""

        return self._prune_dead_lines(prompt)
