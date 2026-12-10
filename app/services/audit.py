from typing import Any
import uuid

from fastapi import Request
from sqlalchemy.orm import Session

from app.models.audit import AuditLog


def record_audit_log(
    db: Session,
    *,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    actor_user_id: uuid.UUID | None = None,
    request: Request | None = None,
    metadata: dict[str, Any] | None = None,
) -> AuditLog:
    """Create an immutable audit log entry inside the current DB session."""
    ip_address: str | None = None
    user_agent: str | None = None
    if request is not None:
        ip_address = request.client.host if request.client else None
        raw_ua = request.headers.get("user-agent")
        user_agent = raw_ua[:255] if raw_ua else None

    entry = AuditLog(
        actor_user_id=actor_user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        ip_address=ip_address,
        user_agent=user_agent,
        metadata_json=metadata,
    )
    db.add(entry)
    return entry
