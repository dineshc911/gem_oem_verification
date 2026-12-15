import re
import uuid

from .exceptions import AppError

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def new_id() -> str:
    return str(uuid.uuid4())


def is_uuid(v: str) -> bool:
    return bool(_UUID.match(v or ""))


def safe_id(v: str) -> str:
    """Reject anything that is not a UUID so ids can never act as path segments."""
    if not is_uuid(v):
        raise AppError("Invalid identifier", code="invalid_id", status_code=422)
    return v


def mask(value: str | None, keep: int = 4) -> str | None:
    if not value:
        return value
    return "*" * max(0, len(value) - keep) + value[-keep:]
