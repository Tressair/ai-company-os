import re
from typing import Any

from sqlalchemy.orm import Session

from .models import AuditLog

_SECRET_KEY = re.compile(r"(token|secret|password|passwd|api_?key|authorization|credential)", re.I)
# The key prefixes must start a token: "task-launched" or "risk-assessment" are words, not keys.
_SECRET_VALUE = re.compile(r"((?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{8,}|(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{8,}"
                           r"|(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{8,}|Bearer\s+\S+)")
MASK = "***"


def redact(value: Any) -> Any:
    """Remove anything that looks like a credential before it is stored or logged."""
    if isinstance(value, dict):
        return {k: (MASK if _SECRET_KEY.search(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub(MASK, value)
    return value


def record(db: Session, actor: str, action: str, target: str = "", details: dict | None = None) -> None:
    db.add(AuditLog(actor=actor, action=action, target=target, details=redact(details or {})))


_ASSIGNMENT = re.compile(r"(?im)^[ \t]*[A-Z][A-Z0-9_]*(KEY|TOKEN|SECRET|PASSWORD)[ \t]*=[ \t]*\S")


def looks_secret(text: str) -> bool:
    """True if text seems to contain a credential (key-like value or NAME_KEY=value line)."""
    return bool(_SECRET_VALUE.search(text) or _ASSIGNMENT.search(text))
