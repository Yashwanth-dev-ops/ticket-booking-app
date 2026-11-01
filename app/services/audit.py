"""Audit log: a permanent record of important actions."""

from fastapi import Request
from sqlalchemy.orm import Session

from app.models import AuditLog, User


def client_ip(request: Request | None) -> str:
    if request is None or request.client is None:
        return ""
    return request.client.host


def record(
    db: Session,
    actor: User | None,
    action: str,
    target: str,
    details: str = "",
    request: Request | None = None,
) -> None:
    """Add an audit entry. It is saved together with the caller's transaction."""
    db.add(
        AuditLog(
            actor_id=actor.id if actor else None,
            action=action,
            target=target,
            details=details[:500],
            ip_address=client_ip(request),
        )
    )
