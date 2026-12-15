"""Logging setup that stamps every app log line with the request ID (OBS-01)."""

import logging
from contextvars import ContextVar

# Set by core.middleware for the duration of each request.
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s request_id=%(request_id)s %(message)s"


class RequestIdFilter(logging.Filter):
    """Copy the current request ID onto each log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Add ``record.request_id``.

        Args:
            record: The log record being emitted.

        Returns:
            Always True; this filter only annotates.
        """
        record.request_id = request_id_var.get()
        return True


def configure_logging(level: str) -> None:
    """Send ``homelab_api.*`` logs to stderr with the request ID in every line.

    Safe to call more than once (the app factory runs per test).

    Args:
        level: Log level name, e.g. ``"info"``.
    """
    app_logger = logging.getLogger("homelab_api")
    app_logger.setLevel(level.upper())
    if not any(h.get_name() == "homelab_api" for h in app_logger.handlers):
        handler = logging.StreamHandler()
        handler.set_name("homelab_api")
        handler.addFilter(RequestIdFilter())
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        app_logger.addHandler(handler)
    # Our handler prints these; don't print them a second time through the root logger.
    app_logger.propagate = False
