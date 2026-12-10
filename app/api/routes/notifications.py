from datetime import UTC, datetime
from typing import Any
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_verified_email
from app.models.notification import Notification
from app.models.user import User

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("")
def list_notifications(
    unread_only: bool = False,
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(Notification).where(Notification.user_id == current_user.id)
    if unread_only:
        stmt = stmt.where(Notification.is_read.is_(False))

    items = list(
        db.scalars(stmt.order_by(Notification.created_at.desc()).offset(offset).limit(limit))
    )
    unread_count = int(
        db.scalar(
            select(func.count(Notification.id)).where(
                Notification.user_id == current_user.id, Notification.is_read.is_(False)
            )
        )
        or 0
    )
    return {
        "unread_count": unread_count,
        "items": [
            {
                "id": str(n.id),
                "category": n.category,
                "title": n.title,
                "body": n.body,
                "is_read": n.is_read,
                "read_at": n.read_at.isoformat() if n.read_at else None,
                "metadata": n.metadata_json,
                "created_at": n.created_at.isoformat(),
            }
            for n in items
        ],
    }


@router.post("/{notification_id}/read")
def mark_notification_read(
    notification_id: uuid.UUID,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    notif = db.scalar(
        select(Notification).where(
            Notification.id == notification_id, Notification.user_id == current_user.id
        )
    )
    if notif is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found.")
    if not notif.is_read:
        notif.is_read = True
        notif.read_at = datetime.now(UTC)
        db.commit()
    return {"status": "read"}


@router.post("/read-all")
def mark_all_notifications_read(
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    unread = list(
        db.scalars(
            select(Notification).where(
                Notification.user_id == current_user.id, Notification.is_read.is_(False)
            )
        )
    )
    now = datetime.now(UTC)
    for n in unread:
        n.is_read = True
        n.read_at = now
    db.commit()
    return {"marked_read": len(unread)}
