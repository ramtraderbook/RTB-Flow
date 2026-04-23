"""Configuración centralizada de logging con timestamps."""

import logging
import sys
from datetime import datetime, timezone


class UTCFormatter(logging.Formatter):
    """Formateador que usa UTC para todos los timestamps."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " UTC"

    def format(self, record: logging.LogRecord) -> str:
        record.asctime = self.formatTime(record)
        return super().format(record)


def get_logger(name: str) -> logging.Logger:
    """Retorna un logger configurado con formato timestamp UTC.

    Args:
        name: Nombre del módulo (usar __name__).

    Returns:
        Logger listo para usar.
    """
    logger = logging.getLogger(name)

    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = UTCFormatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        # Respetar un nivel configurado previamente (ej: worker que silencia
        # loggers antes de importar módulos). Solo aplicar INFO si el logger
        # aún está en NOTSET.
        if logger.level in (logging.NOTSET, 0):
            logger.setLevel(logging.INFO)
        logger.propagate = False

    return logger


def configure_noisy_loggers() -> None:
    """Silencia loggers de librerías externas que generan spam en el terminal.

    Llamar una vez al arrancar el backend (en main.py lifespan).

    - websockets.legacy.protocol: emite "socket.send() raised exception" cada vez
      que el backend intenta enviar a un cliente WS ya cerrado. El ConnectionManager
      ya maneja esto vía zombie detection — el log de la librería es redundante y
      llena el terminal durante desconexiones masivas.
    """
    # ERROR → WARNING: seguimos viendo errores reales pero no el spam de send()
    logging.getLogger("websockets.legacy.protocol").setLevel(logging.WARNING)
    # El keepalive ping timeout ya lo logueamos nosotros en ws_manager.py
    logging.getLogger("websockets.legacy.client").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)
