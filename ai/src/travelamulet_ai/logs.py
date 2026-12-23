"""JSON logs on stdout, with the field names the Go API uses."""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any, TextIO

from opentelemetry import trace

from travelamulet_ai.settings import Settings

# What every LogRecord has. Anything else on a record came in through `extra`.
_STANDARD_FIELDS = frozenset(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "color_message",  # uvicorn repeats its message here with terminal colours.
}


class JSONFormatter(logging.Formatter):
    def __init__(self, service: str, env: str) -> None:
        super().__init__()
        self._service = service
        self._env = env

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": "WARN" if record.levelno == logging.WARNING else record.levelname,
            "msg": record.getMessage(),
            "service": self._service,
            "env": self._env,
        }

        span = trace.get_current_span().get_span_context()
        if span.is_valid:
            line["trace_id"] = trace.format_trace_id(span.trace_id)
            line["span_id"] = trace.format_span_id(span.span_id)

        for key, value in vars(record).items():
            if key not in _STANDARD_FIELDS and key not in line:
                line[key] = value

        if record.exc_info:
            line["error"] = self.formatException(record.exc_info)

        return json.dumps(line, default=str)


def setup_logging(settings: Settings, stream: TextIO = sys.stdout) -> None:
    """Send every logger, the server's own included, to one stream as JSON."""
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JSONFormatter(settings.service_name, settings.app_env))
    logging.basicConfig(level=settings.log_level, handlers=[handler], force=True)
    # The app logs its own request line; see RequestLogMiddleware.
    logging.getLogger("uvicorn.access").disabled = True
