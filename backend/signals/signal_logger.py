"""Log detallado de cada señal generada."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.signals.models import Signal
    from backend.utils.write_queue import WriteQueue

logger = get_logger("signals.signal_logger")


class SignalLogger:
    """Log estructurado de señales a consola y archivo."""

    def __init__(self, log_dir: str = "logs/signals", write_queue: WriteQueue | None = None) -> None:
        self.log_dir = log_dir
        self._write_queue = write_queue
        self._backtest_mode: bool = False
        os.makedirs(log_dir, exist_ok=True)

    def log_signal(self, signal: "Signal") -> None:
        """Loguea una señal con formato detallado."""
        if self._backtest_mode:
            return
        try:
            text = self._format_signal(signal)
            logger.info(text)
            self._schedule_file_write(text, signal.timestamp)
        except Exception as exc:
            logger.warning("Error al loguear señal: %s", exc)

    def _format_signal(self, signal: "Signal") -> str:
        ts = datetime.fromtimestamp(signal.timestamp / 1000, tz=timezone.utc)
        ts_str = ts.strftime("%Y-%m-%d %H:%M:%S UTC")

        ev = signal.evaluation
        lines = [
            "",
            f"[SEÑAL] {ts_str}",
            f"Estrategia: {signal.strategy_name}",
            f"Tipo: {signal.type.value} | Conv: {signal.convergence_score} | Modo: {signal.market_mode}",
        ]

        if ev:
            # Required conditions
            req_met = ev.required_met if ev.required_met else {}
            req_total = len(req_met)
            req_passed = sum(req_met.values()) if req_met else 0
            lines.append(f"Required ({req_passed}/{req_total}):")
            for desc, met in req_met.items():
                icon = "OK" if met else "XX"
                lines.append(f"  {icon} {desc}")

            # Optional conditions
            opt_met = ev.optional_met if ev.optional_met else {}
            opt_total = len(opt_met)
            opt_passed = ev.optional_passed if ev.optional_passed is not None else 0
            opt_required = ev.optional_required if ev.optional_required is not None else opt_total
            lines.append(f"Optional ({opt_passed}/{opt_total}, min {opt_required}):")
            for desc, met in opt_met.items():
                icon = "OK" if met else "XX"
                lines.append(f"  {icon} {desc}")

            lines.append(f"Convergence: {ev.convergence_score}")

        if signal.entry_price:
            lines.append(f"Niveles:")
            lines.append(f"  Entry:  ${signal.entry_price:,.2f}")
        if signal.stop_loss:
            sl_pct = abs(signal.stop_loss - signal.entry_price) / signal.entry_price * 100
            lines.append(f"  Stop:   ${signal.stop_loss:,.2f} ({sl_pct:.2f}%)")
        if signal.take_profit:
            tp_pct = abs(signal.take_profit - signal.entry_price) / signal.entry_price * 100
            lines.append(f"  TP1:    ${signal.take_profit:,.2f} ({tp_pct:.2f}%)")
        if signal.take_profit_2:
            tp2_pct = abs(signal.take_profit_2 - signal.entry_price) / signal.entry_price * 100
            lines.append(f"  TP2:    ${signal.take_profit_2:,.2f} ({tp2_pct:.2f}%)")
        if signal.risk_reward:
            lines.append(f"  R:R:    {signal.risk_reward:.1f}:1")
        if signal.position_size_pct:
            lines.append(f"  Size:   {signal.position_size_pct:.1f}% capital")

        if ev:
            lines.append(f"Razón: {ev.reason}")

        lines.append("")
        return "\n".join(lines)

    def _schedule_file_write(self, text: str, timestamp: float) -> None:
        if self._write_queue:
            def write_entry() -> None:
                self._write_to_file(text, timestamp)

            enqueued = self._write_queue.enqueue(
                write_entry,
                description="signal_log",
                allow_drop=False,
            )
            if not enqueued:
                logger.warning("WriteQueue llena para log de señal — escribiendo directo")
                self._write_to_file(text, timestamp)
            return
        self._write_to_file(text, timestamp)

    def _write_to_file(self, text: str, timestamp: float) -> None:
        try:
            dt = datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc)
            filename = os.path.join(
                self.log_dir, f"signals_{dt.strftime('%Y-%m-%d')}.log"
            )
            with open(filename, "a", encoding="utf-8") as f:
                f.write(text)
        except Exception as exc:
            logger.warning("No se pudo escribir log de señal: %s", exc)
