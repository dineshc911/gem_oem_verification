"""Structured JSON logging. Redacts anything that looks like an API key."""
import json
import logging
import re
import sys
from datetime import datetime, timezone

_SECRET = re.compile(r"(tvly-[A-Za-z0-9_-]+|AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9_-]{16,})")


def redact(text: str) -> str:
    return _SECRET.sub("[REDACTED]", text)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {"ts": datetime.now(timezone.utc).isoformat(), "level": record.levelname,
                   "logger": record.name, "msg": redact(record.getMessage())}
        extra = getattr(record, "ctx", None)
        if extra:
            payload.update(json.loads(redact(json.dumps(extra, default=str))))
        return json.dumps(payload, default=str)


def get_logger(name: str = "gem", level: str = "INFO") -> logging.Logger:
    log = logging.getLogger(name)
    if not log.handlers:
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(JsonFormatter())
        log.addHandler(h)
        log.propagate = False
    log.setLevel(level)
    return log
