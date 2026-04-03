"""AnalysisResponseParser — Parsea la respuesta de Claude en secciones estructuradas."""

from __future__ import annotations

import re
from datetime import datetime, timezone


class AnalysisResponseParser:
    """Parsea el texto completo de Claude en secciones para el frontend.

    Si alguna sección no se detecta, retorna string vacío para ese campo.
    El raw completo siempre está disponible como fallback.
    """

    def parse(self, raw_text: str) -> dict:
        """Parsea la respuesta completa y retorna dict estructurado.

        Args:
            raw_text: Texto completo de la respuesta de Claude.

        Returns:
            Dict con sections, tweets, executive y raw.
        """
        sections = self._extract_sections(raw_text)
        tweets = self._extract_tweets(sections.get("step5", ""))
        executive = self._extract_executive(sections.get("step4", ""), sections.get("summary", ""))

        return {
            "raw": raw_text,
            "sections": sections,
            "tweets": tweets,
            "executive": executive,
            "parsed_at": datetime.now(timezone.utc).isoformat(),
        }

    # ── Extracción de secciones ───────────────────────────────────────────

    def _extract_sections(self, text: str) -> dict:
        """Divide el texto en los 6 bloques principales."""
        # Patrones de encabezados (flexibles, insensibles a case)
        markers = [
            ("step1", r"PASO\s*1"),
            ("step2", r"PASO\s*2"),
            ("step3", r"PASO\s*3"),
            ("step4", r"PASO\s*4"),
            ("step5", r"PASO\s*5"),
            ("summary", r"RESUMEN\s*EJECUTIVO"),
        ]

        positions: list[tuple[str, int]] = []
        for key, pattern in markers:
            m = re.search(pattern, text, re.IGNORECASE)
            if m:
                positions.append((key, m.start()))

        # Ordenar por posición
        positions.sort(key=lambda x: x[1])

        sections: dict[str, str] = {k: "" for k, _ in markers}
        for i, (key, start) in enumerate(positions):
            end = positions[i + 1][1] if i + 1 < len(positions) else len(text)
            sections[key] = text[start:end].strip()

        return sections

    def _extract_tweets(self, step5_text: str) -> dict:
        """Extrae los 4 tweets del bloque PASO 5."""
        if not step5_text:
            return {"a": "", "b": "", "c": "", "d": ""}

        tweet_markers = [
            ("a", r"Versión\s*A"),
            ("b", r"Versión\s*B"),
            ("c", r"Versión\s*C"),
            ("d", r"Versión\s*D"),
        ]

        positions: list[tuple[str, int]] = []
        for key, pattern in tweet_markers:
            m = re.search(pattern, step5_text, re.IGNORECASE)
            if m:
                positions.append((key, m.start()))

        positions.sort(key=lambda x: x[1])

        tweets: dict[str, str] = {"a": "", "b": "", "c": "", "d": ""}
        for i, (key, start) in enumerate(positions):
            end = positions[i + 1][1] if i + 1 < len(positions) else len(step5_text)
            raw = step5_text[start:end].strip()
            # Quitar el encabezado de la versión
            raw = re.sub(r"^Versión\s*[A-D][^\n]*\n?", "", raw, flags=re.IGNORECASE).strip()
            tweets[key] = raw

        return tweets

    def _extract_executive(self, step4_text: str, summary_text: str) -> dict:
        """Extrae campos clave del PASO 4 y del RESUMEN EJECUTIVO."""
        exec_data: dict[str, str] = {
            "trade_signal": "",
            "direction": "",
            "entry": "",
            "stop_loss": "",
            "range_min": "",
            "range_max": "",
            "sesgo_corto": "",
            "sesgo_largo": "",
            "invalidation": "",
        }

        # ── Desde PASO 4: trade_signal y dirección ────────────────────────
        if step4_text:
            # Buscar la línea con 🔍 o ⚠️
            signal_m = re.search(r"[🔍⚠️].+", step4_text)
            if signal_m:
                exec_data["trade_signal"] = signal_m.group(0).strip()

            # Dirección
            dir_m = re.search(r"\b(LARGOS|CORTOS|ESPERAR)\b", step4_text, re.IGNORECASE)
            if dir_m:
                exec_data["direction"] = dir_m.group(1).upper()

            # Invalidación del escenario
            inv_m = re.search(
                r"(?:condici[oó]n\s+de\s+invalidaci[oó]n|invalidaci[oó]n)[^\n]*\n(.+?)(?:\n\n|\Z)",
                step4_text, re.IGNORECASE | re.DOTALL
            )
            if inv_m:
                exec_data["invalidation"] = inv_m.group(1).strip()[:300]

        # ── Desde RESUMEN EJECUTIVO ───────────────────────────────────────
        if summary_text:
            def _line_after(pattern: str, txt: str) -> str:
                """Extrae el texto después de un patrón en la misma línea."""
                m = re.search(pattern + r"[:\s]*(.+)", txt, re.IGNORECASE)
                return m.group(1).strip() if m else ""

            exec_data["sesgo_corto"] = _line_after(r"Sesgo\s+corto\s+plazo", summary_text)
            exec_data["sesgo_largo"] = _line_after(r"Sesgo\s+largo\s+plazo", summary_text)
            exec_data["entry"] = _line_after(r"Entrada\s+sugerida", summary_text)
            exec_data["stop_loss"] = _line_after(r"Stop\s+Loss", summary_text)
            exec_data["range_min"] = _line_after(r"M[íi]nimo", summary_text)
            exec_data["range_max"] = _line_after(r"M[áa]ximo", summary_text)

            # Invalidación del resumen (sobreescribe si más completa)
            inv_sum = _line_after(r"Invalidaci[oó]n\s+del\s+escenario", summary_text)
            if inv_sum:
                exec_data["invalidation"] = inv_sum

            # Dirección del resumen (más específica)
            dir_sum = re.search(r"Direcci[oó]n[:\s]*\[?(LARGOS|CORTOS|ESPERAR)\]?", summary_text, re.IGNORECASE)
            if dir_sum:
                exec_data["direction"] = dir_sum.group(1).upper()

            # trade_signal del resumen
            signal_sum = re.search(r"Escenario\s+de\s+alta\s+probabilidad[:\s]*(.+)", summary_text, re.IGNORECASE)
            if signal_sum and not exec_data["trade_signal"]:
                exec_data["trade_signal"] = signal_sum.group(1).strip()

        return exec_data
